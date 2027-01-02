"""Opt-in deterministic insufficiency gate (never a correctness verdict).

Uses AST and symbol tables only. No imports, target execution, external
lookups, or confidence scores. Historical preflight and v2 wire bytes stay
unchanged. A non-held item still requires its ordinary reviewer.
"""
import ast
import builtins
from pathlib import PurePosixPath
import symtable
import textwrap

from . import project_dependencies as deps
from .project_preflight import _DYNAMIC, _SPECIAL
from .real_document import canonical, digest

VERSION='deterministic-review-gate-v1'
_CONTROL=(ast.If,ast.For,ast.AsyncFor,ast.While,ast.With,ast.AsyncWith,ast.Try,ast.Match)
if hasattr(ast,'TryStar'):
    _CONTROL+= (ast.TryStar,)
_NESTED=(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef,ast.Lambda)
_BUILTINS=frozenset(dir(builtins))|_SPECIAL


def _functions(tree):
    found={}
    def walk(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child,(ast.FunctionDef,ast.AsyncFunctionDef,ast.ClassDef)):
                name=prefix+child.name
                if isinstance(child,(ast.FunctionDef,ast.AsyncFunctionDef)):
                    if name in found: raise ValueError('duplicate function scope')
                    found[name]=child
                walk(child,name+'.')
            else:
                walk(child,prefix)
    walk(tree,'')
    return found


def _scope(text,tree,name):
    node=_functions(tree)[name]
    raw=ast.get_source_segment(text,node)
    if not raw: raise ValueError('missing source segment')
    return node, textwrap.dedent(raw)


def _global_refs(source):
    top=symtable.symtable(source,'<scoped-review>','exec')
    refs={s.get_name() for s in top.get_symbols() if s.is_referenced() and not s.is_assigned()}
    pending=list(top.get_children())
    while pending:
        table=pending.pop()
        refs.update(s.get_name() for s in table.get_symbols() if s.is_global() and s.is_referenced())
        pending.extend(table.get_children())
    return refs


def _binding_names(node):
    names=deps._names(node)
    if isinstance(node,ast.NamedExpr):
        names|={n.id for n in ast.walk(node.target) if isinstance(n,ast.Name)}
    elif isinstance(node,(ast.For,ast.AsyncFor)):
        names|={n.id for n in ast.walk(node.target) if isinstance(n,ast.Name) and isinstance(n.ctx,ast.Store)}
    elif isinstance(node,(ast.With,ast.AsyncWith)):
        names|={n.id for item in node.items if item.optional_vars is not None
                for n in ast.walk(item.optional_vars) if isinstance(n,ast.Name) and isinstance(n.ctx,ast.Store)}
    elif isinstance(node,ast.ExceptHandler) and node.name:
        names.add(node.name)
    elif isinstance(node,(ast.MatchAs,ast.MatchStar)) and node.name:
        names.add(node.name)
    elif isinstance(node,ast.MatchMapping) and node.rest:
        names.add(node.rest)
    return names


def _conditional_module(tree):
    conditional=set()
    def walk(node,inside=False):
        if inside:
            conditional.update(_binding_names(node))
        if isinstance(node,_NESTED): return
        for child in ast.iter_child_nodes(node):
            walk(child,inside or isinstance(node,_CONTROL))
    for node in tree.body: walk(node)
    return conditional


def _dynamic_module(tree, target):
    def scan(node):
        if isinstance(node,(ast.ImportFrom,)) and any(a.name=='*' for a in node.names):return True
        if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id in _DYNAMIC:return True
        if isinstance(node,_NESTED) and node is not target:
            # Do not taint unrelated function definitions, though defaults and
            # decorators are evaluated as their definitions are created.
            if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
                return any(scan(x) for x in node.decorator_list+node.args.defaults+
                           [v for v in node.args.kw_defaults if v is not None])
            return False
        return any(scan(child) for child in ast.iter_child_nodes(node))
    return scan(tree) or scan(target)


def _local_conditional(function):
    """Find conditional-only local bindings subsequently read outside that arm.

    This intentionally does not claim complete Python definite-assignment
    analysis. Independent branch bodies receive different paths. A load
    syntactically after an earlier same-arm binding is not held for that fact.
    """
    findings=set()
    def inspect(fn):
        bound={}
        loads=[]
        args=fn.args
        for arg in args.posonlyargs+args.args+args.kwonlyargs+([args.vararg] if args.vararg else [])+([args.kwarg] if args.kwarg else []):
            bound.setdefault(arg.arg,[]).append(((),-1))
        def remember(name,branch,node):
            bound.setdefault(name,[]).append((branch,getattr(node,'lineno',0)))
        def walk(node,branch):
            if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
                remember(node.name,branch,node)
                inspect(node)
                return
            if isinstance(node,(ast.Lambda,ast.ClassDef)): return
            for name in _binding_names(node):
                # Loop/context manager targets are conditional on entry.
                targetbranch=branch+((id(node),'body',-1),) if isinstance(node,(ast.For,ast.AsyncFor,ast.With,ast.AsyncWith)) else branch
                remember(name,targetbranch,node)
            if isinstance(node,ast.Name) and isinstance(node.ctx,ast.Load):
                loads.append((node.id,branch,node.lineno))
            for field,val in ast.iter_fields(node):
                children=val if isinstance(val,list) else [val]
                for idx,child in enumerate(children):
                    if not isinstance(child,ast.AST):continue
                    nextbranch=branch
                    if isinstance(node,_CONTROL) and field in ('body','orelse','finalbody','handlers','cases'):
                        nextbranch=branch+((id(node),field,idx if field in ('handlers','cases') else -1),)
                    elif isinstance(node,(ast.ExceptHandler,ast.match_case)) and field=='body':
                        nextbranch=branch
                    walk(child,nextbranch)
        for stmt in fn.body:walk(stmt,())
        for name,branch,line in loads:
            entries=bound.get(name,[])
            if any(path for path,_ in entries) and not any(before<=line and branch[:len(path)]==path for path,before in entries):
                findings.add(name)
    inspect(function)
    return findings


def _project_helper(path,name,node,files):
    if isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)):
        return path,name
    if isinstance(node,ast.ImportFrom):
        aliases=[a for a in node.names if (a.asname or a.name)==name]
        if len(aliases)!=1 or aliases[0].name=='*':return None
        if node.level:
            candidates=deps._relative_candidates(path,node)
        elif node.module:
            module=node.module.replace('.','/')
            candidates=[module+'.py',module+'/__init__.py']
        else:return None
        selected=[p for p in candidates if p in files]
        if len(selected)==1:
            return selected[0],aliases[0].name
    return None


def _qualified_project_calls(path,node,old_tree,new_tree,old_text,original,refs,ctx,files):
    """Resolve only exact indexed local-module import evidence and direct calls.

    This recognizes import-module.attribute(...) without assuming that a
    same-named external package resolves at runtime. A matching tracked
    module is enough to require its body; no import is ever executed.
    """
    if ctx is None:
        return []
    old_imports=[n for n in old_tree.body if isinstance(n,(ast.Import,ast.ImportFrom))]
    current=[n for n in new_tree.body if isinstance(n,(ast.Import,ast.ImportFrom))]
    declarations=ctx['declarations']
    modules={}
    for binding in old_imports:
        if not any(ast.dump(binding)==ast.dump(n) for n in current):continue
        excerpt=ast.get_source_segment(old_text,binding)
        if not any(d.get('kind')=='module_import' and d.get('path')==path
                   and d.get('source_sha256')==digest(original) and d.get('line')==binding.lineno
                   and d.get('text')==excerpt for d in declarations):
            continue
        for alias in binding.names:
            if alias.name=='*':continue
            if isinstance(binding,ast.Import):
                parts=alias.name.split('.')
                prefix=(alias.asname,) if alias.asname else tuple(parts)
                module='/'.join(parts)
                candidates=[module+'.py',module+'/__init__.py']
            else:
                prefix=(alias.asname or alias.name,)
                if binding.level:
                    base=list(PurePosixPath(path).parent.parts)
                    if binding.level>len(base):continue
                    base=base[:len(base)-binding.level+1]
                else:base=[]
                if binding.module:base+=binding.module.split('.')
                module='/'.join(base+alias.name.split('.'))
                candidates=[module+'.py',module+'/__init__.py']
            matches=[key for key in candidates if key in files and key!=path]
            # Avoid assuming a local resolution when a binding is shadowed,
            # reassigned, ambiguous or absent from the exact source context.
            if len(matches)==1 and prefix[0] in refs:
                definitions=[n for n in new_tree.body if prefix[0] in _binding_names(n)]
                if len(definitions)==1 and ast.dump(definitions[0])==ast.dump(binding):
                    modules[prefix]=matches[0]
    results=[]
    def inspect(child):
        if child is not node and isinstance(child,_NESTED):return
        if isinstance(child,ast.Call) and isinstance(child.func,ast.Attribute):
            parts=[];expr=child.func
            while isinstance(expr,ast.Attribute):
                parts.insert(0,expr.attr);expr=expr.value
            if isinstance(expr,ast.Name):
                parts.insert(0,expr.id)
                target=modules.get(tuple(parts[:-1]))
                if target is not None:
                    results.append(('.'.join(parts),target,parts[-1]))
        for nested in ast.iter_child_nodes(child):inspect(nested)
    inspect(node)
    return results



def _covered_helper(helper,where,name,files):
    if not isinstance(helper,dict) or helper.get('path')!=where or helper.get('function')!=name:return False
    raw=files.get(where)
    if not isinstance(raw,bytes) or helper.get('source_sha256')!=digest(raw):return False
    try:
        node,source=_scope(raw.decode(),ast.parse(raw),name)
        body=helper['body']
        return (type(body) is str and source==textwrap.dedent(body)
                and helper.get('body_sha256')==digest(body.encode())
                and helper.get('lines')==[node.lineno,node.end_lineno])
    except (ValueError,KeyError,SyntaxError,UnicodeError,RecursionError):return False


def analyze(path,original,candidate,function,*,dependency_context=None,files=None,helper=None):
    """Local receipt of missing facts in one exact changed Python function."""
    files=dict(files or {})
    files[path]=candidate
    reasons=[]
    new_unresolved=[]
    old_scope_sha256=candidate_scope_sha256=None
    def hold(code,name=None):
        row={'code':code,'name':name}
        if row not in reasons:reasons.append(row)
    try:
        old_text,new_text=original.decode(),candidate.decode()
        old_tree,new_tree=ast.parse(old_text),ast.parse(new_text)
        old_node,old_scope=_scope(old_text,old_tree,function)
        node,scope=_scope(new_text,new_tree,function)
        old_scope_sha256=digest(old_scope.encode())
        candidate_scope_sha256=digest(scope.encode())
        if node.decorator_list:
            hold("DECORATOR_CONTEXT_UNAVAILABLE")
        prev_refs=_global_refs(old_scope)
        refs=_global_refs(scope)
        known=set().union(*(_binding_names(n) for n in new_tree.body if not isinstance(n,_CONTROL)))
        old_known=set().union(*(_binding_names(n) for n in old_tree.body if not isinstance(n,_CONTROL)))
        conditional=_conditional_module(new_tree)
        dynamic=_dynamic_module(new_tree,node)
        unresolved=refs-known-_BUILTINS
        prev_unresolved=prev_refs-old_known-_BUILTINS
        new_unresolved=sorted(unresolved-prev_unresolved)
        for name in sorted(unresolved-conditional):
            hold('POSSIBLE_UNBOUND_NAME' if dynamic else 'UNRESOLVED_NAME',name)
        for name in sorted((conditional&refs)|_local_conditional(node)):
            hold('CONDITIONAL_BINDING',name)
        if dynamic:
            for name in sorted(refs & _BUILTINS - known):
                hold('DYNAMIC_BUILTIN_BINDING',name)
            # Existing global definitions may be overwritten by wildcard/dynamic namespace.
            for name in sorted(refs & known):
                hold('DYNAMIC_MODULE_BINDING',name)
        ctx=None
        if dependency_context is not None:
            ctx=deps.unpack_lean(dependency_context) if dependency_context.get('version')=='v2' else dependency_context
            if (ctx.get('version')!='v1' or type(ctx.get('bindings_complete')) is not bool
                or type(ctx.get('omitted')) is not int or ctx['omitted']<0
                or type(ctx.get('module_bindings')) is not list or type(ctx.get('declarations')) is not list):
                raise ValueError('invalid dependency context')
            bindings=set(ctx['module_bindings'])
            declarations=set()
            for entry in ctx['declarations']:
                if entry.get('path')!=path or entry.get('kind') not in ('module_import','module_declaration'):continue
                try:
                    # Signature-only declarations are parseable by adding a body.
                    text=entry['text']
                    if text.startswith(('def ','async def ','class ')):text+=':\n    pass'
                    for item in ast.parse(text).body:declarations.update(_binding_names(item))
                except SyntaxError:continue
            if not ctx['bindings_complete'] or ctx['omitted']:
                for name in sorted(refs&known):
                    if name not in bindings or name not in declarations:
                        hold('DEPENDENCY_BINDING_EVIDENCE_MISSING',name)
        calls={n.func.id for n in ast.walk(node) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name)}&refs
        for name in sorted(calls):
            definitions=[item for item in new_tree.body if name in _binding_names(item)]
            if len(definitions)!=1:continue
            project=_project_helper(path,name,definitions[0],files)
            if project is not None and not _covered_helper(helper,*project,files):
                hold('PROJECT_HELPER_BODY_MISSING',name)
        for qualified,where,name in _qualified_project_calls(path,node,old_tree,new_tree,old_text,original,refs,ctx,files):
            if not _covered_helper(helper,where,name,files):
                hold('PROJECT_HELPER_BODY_MISSING',qualified)
    except (ValueError,TypeError,KeyError,AttributeError,SyntaxError,UnicodeError,RecursionError):
        hold('SCOPE_ANALYSIS_UNSUPPORTED')
    body={'version':VERSION,'path':path,'function':function,'source_sha256':digest(original),
          'candidate_sha256':digest(candidate),'original_scope_sha256':old_scope_sha256,
          'candidate_scope_sha256':candidate_scope_sha256,
          'dependency_context_sha256':digest(canonical(dependency_context)) if dependency_context is not None else None,
          'helper_sha256':digest(canonical(helper)) if helper is not None else None,
          'new_unresolved':new_unresolved,'hold':bool(reasons),
          'reasons':sorted(reasons,key=lambda row:(row['code'],row['name'] or ''))}
    return body|{'evidence_sha256':digest(canonical(body))}


def changed(path,original,candidate,files):
    """Analyze changed function scopes for the new optional flow review mode."""
    try:
        old=_functions(ast.parse(original));new=_functions(ast.parse(candidate))
        names=[n for n in sorted(new) if n in old and ast.dump(old[n])!=ast.dump(new[n])]
        if not names:raise ValueError('non-function changes')
        return [analyze(path,original,candidate,n,files=files) for n in names]
    except (ValueError,KeyError,SyntaxError,UnicodeError,RecursionError):
        return [analyze(path,original,candidate,'<unknown>',files=files)]


def flow_hold(candidate_sha256,stage,evidence,*,review_sha256=None,reason='DETERMINISTIC_MISSING_CONTEXT'):
    body={'version':VERSION,'candidate_sha256':candidate_sha256,'stage':stage,
          'guard_evidence':evidence,'guard_sha256':digest(canonical(evidence)),
          'verdict':'HOLD','accepted':False,'reason':reason,'model_verdict':None,
          'model_calls':0,'usage':None,'execution_authority':False}
    if review_sha256 is not None:body['review_sha256']=review_sha256
    return body|{'hold_receipt_sha256':digest(canonical(body))}


def owner_contract_hold(packet,files):
    """A host-replayed explicit counterexample or unchecked contract is HOLD,
    not an invented independent model FAIL or PASS."""
    from . import flow_review
    try:
        count,failures=flow_review._owner_contracts(packet,files)
    except (ValueError,SyntaxError,RecursionError,OverflowError):
        return flow_hold(packet['candidate_sha256'],'PRE_REVIEW',
                         {'contract_checks':None,'counterexamples':[]},
                         review_sha256=packet['review_sha256'],reason='OWNER_CONTRACT_UNCHECKABLE')
    if failures:
        return flow_hold(packet['candidate_sha256'],'PRE_REVIEW',
                         {'contract_checks':count,'counterexamples':failures},
                         review_sha256=packet['review_sha256'],reason='OWNER_CONTRACT_COUNTEREXAMPLE')
    return None
