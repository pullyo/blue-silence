"""Bounded, read-only Python declaration context from the same indexed snapshot.

These snippets are data, never additional edit authority. No import execution,
filesystem traversal, dynamic resolution, or transitive source expansion.
"""
import ast
import re
from pathlib import PurePosixPath
from .real_document import canonical, digest

MAX_CONTEXT=2200
MAX_DECLARATION=320
MAX_DECLARATIONS=8


def _names(node):
    if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)):
        return {node.name}
    if isinstance(node,(ast.Import,ast.ImportFrom)):
        return {a.asname or (a.name.split('.')[0] if isinstance(node,ast.Import) else a.name)
                for a in node.names if a.name!='*'}
    if isinstance(node,(ast.Assign,ast.AnnAssign)):
        targets=node.targets if isinstance(node,ast.Assign) else [node.target]
        return {n.id for t in targets for n in ast.walk(t) if isinstance(n,ast.Name) and isinstance(n.ctx,ast.Store)}
    return set()


def _relative_candidates(path,node):
    if not isinstance(node,ast.ImportFrom) or not node.level:return []
    parts=list(PurePosixPath(path).parent.parts)
    if node.level>len(parts):return []
    base=parts[:len(parts)-node.level+1]
    if node.module:
        module=base+node.module.split('.')
        return ['/'.join(module)+'.py','/'.join(module+['__init__.py'])]
    return [x for a in node.names if a.name!='*' for x in
            ('/'.join(base+[a.name])+'.py','/'.join(base+[a.name,'__init__.py']))]


def _declaration(text,node):
    if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
        prefix='async def ' if isinstance(node,ast.AsyncFunctionDef) else 'def '
        return prefix+node.name+'('+ast.unparse(node.args)+')'+(' -> '+ast.unparse(node.returns) if node.returns else '')
    if isinstance(node,ast.ClassDef):
        return 'class '+node.name
    return ast.get_source_segment(text,node) or ''


def build(path,source,scope,goal,files):
    if not scope or not path.endswith('.py') or files.get(path)!=source:
        raise ValueError('DEPENDENCY_CONTEXT_SCOPE')
    text=source.decode('utf-8'); tree=ast.parse(text)
    target=[n for n in ast.walk(tree) if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and
            n.lineno==scope['definition_first'] and n.end_lineno==scope['definition_last']]
    if len(target)!=1:raise ValueError('DEPENDENCY_CONTEXT_SCOPE')
    target=target[0]; goal_names=set(re.findall(r'[^\W\d]\w*',goal));
    relevant=goal_names | {n.id for n in ast.walk(target) if isinstance(n,ast.Name)} | {n.attr for n in ast.walk(target) if isinstance(n,ast.Attribute)}
    module=set().union(*(_names(n) for n in tree.body))
    ctx={'version':'v1','notice':'Read-only declarations. Use only definitely bound names; add a local import if needed. Incomplete static index is not proof that a name is available. Never edit dependency files.','module_bindings':[],'bindings_complete':True,'declarations':[],'omitted':0}
    # Module-level inventory records names only, not unrelated values.
    for name in sorted(module,key=lambda n:(n not in relevant,n)):
        ctx['module_bindings'].append(name)
        if len(canonical(ctx))>1050:
            ctx['module_bindings'].pop();ctx['bindings_complete']=False;break
    if any(isinstance(n,ast.ImportFrom) and any(a.name=='*' for a in n.names) for n in ast.walk(tree)) or any(isinstance(n,(ast.If,ast.Try,ast.With,ast.For,ast.While)) for n in tree.body):
        ctx['bindings_complete']=False
    selected=[]; seen=set()
    def add(p,raw,node,kind):
        declaration=_declaration(raw.decode('utf-8'),node)
        key=(p,declaration)
        if not declaration or key in seen:return
        seen.add(key)
        if len(declaration.encode())>MAX_DECLARATION:
            ctx['omitted']+=1;return
        selected.append({'path':p,'source_sha256':digest(raw),'kind':kind,'line':node.lineno,'text':declaration})
    top_imports=[n for n in tree.body if isinstance(n,(ast.Import,ast.ImportFrom))]
    nested=[n for n in ast.walk(tree) if isinstance(n,(ast.Import,ast.ImportFrom)) and n not in top_imports]
    imports=[]
    for n in top_imports+nested:
        imported=_names(n); module_parts=set((n.module or '').split('.')) if isinstance(n,ast.ImportFrom) else set()
        if imported & relevant or module_parts & goal_names:
            add(path,source,n,'module_import' if n in top_imports else 'local_import_example')
            imports.append(n)
    for n in tree.body:
        if n is target or isinstance(n,(ast.Import,ast.ImportFrom)):continue
        if _names(n)&relevant:add(path,source,n,'module_declaration')
    # Only modules read from already indexed relative imports, only exports
    # explicitly relevant to the task. No other files are inspected.
    for n in imports:
        for dep in _relative_candidates(path,n):
            raw=files.get(dep)
            if raw is None:continue
            if len(raw)>1024*1024:ctx['omitted']+=1;continue
            try:dep_tree=ast.parse(raw.decode('utf-8'))
            except (SyntaxError,UnicodeError,ValueError,RecursionError):ctx['omitted']+=1;continue
            for decl in dep_tree.body:
                if _names(decl)&relevant and not isinstance(decl,(ast.Import,ast.ImportFrom)):
                    add(dep,raw,decl,'related_export')
            break
    # Prioritize imported declarations relevant to goal first, then nearby
    # helpers. Preserve exact byte-bound hashes and never silently overflow.
    selected.sort(key=lambda r:(0 if r['kind']=='related_export' and any(re.search(r'\b'+re.escape(x)+r'\b',r['text']) for x in goal_names if len(x)>2) else 1 if r['kind'] in ('module_import','local_import_example') else 2,r['path'],r['line']))
    for entry in selected:
        if len(ctx['declarations'])>=MAX_DECLARATIONS:
            ctx['omitted']+=1;continue
        ctx['declarations'].append(entry)
        if len(canonical(ctx))>MAX_CONTEXT-24:
            ctx['declarations'].pop();ctx['omitted']+=1
    if len(canonical(ctx))>MAX_CONTEXT:raise ValueError('DEPENDENCY_CONTEXT_LIMIT')
    return ctx


def context_version(value):
    """Accept only the original boolean mode or the explicit lean version."""
    if value is False:return None
    if value is True:return 'v1'
    if type(value) is str and value=='v2':return 'v2'
    raise ValueError('DEPENDENCY_CONTEXT_VERSION')


def pack_lean(ctx):
    """Lossless v1 declaration packing; never select extra source material."""
    sources=[]; indices={}; declarations=[]
    for row in ctx['declarations']:
        key=(row['path'],row['source_sha256'])
        if key not in indices:
            indices[key]=len(sources)
            sources.append({'path':key[0],'source_sha256':key[1]})
        declarations.append([indices[key],row['kind'],row['line'],row['text']])
    packed={**ctx,'version':'v2','sources':sources,
            'declaration_fields':['source_index','kind','line','text'],
            'declarations':declarations}
    # One isolated declaration may cost more to index. Preserve the familiar
    # explicit-row layout in that case, with v2 still bound in consent.
    plain={**ctx,'version':'v2'}
    result=packed if len(canonical(packed))<len(canonical(plain)) else plain
    if len(canonical(result))>MAX_CONTEXT:raise ValueError('DEPENDENCY_CONTEXT_LIMIT')
    return result


def unpack_lean(ctx):
    """Recover the exact v1 semantic representation for offline verification."""
    if ctx['version']!='v2':raise ValueError('DEPENDENCY_CONTEXT_VERSION')
    if 'sources' not in ctx:
        return {**ctx,'version':'v1'}
    if ctx['declaration_fields']!=['source_index','kind','line','text']:
        raise ValueError('DEPENDENCY_CONTEXT_FIELDS')
    out={k:v for k,v in ctx.items() if k not in ('sources','declaration_fields')}
    out['version']='v1';out['declarations']=[]
    for i,kind,line,text in ctx['declarations']:
        if type(i) is not int or not 0<=i<len(ctx['sources']):
            raise ValueError('DEPENDENCY_CONTEXT_INDEX')
        out['declarations'].append({**ctx['sources'][i],'kind':kind,'line':line,'text':text})
    return out
