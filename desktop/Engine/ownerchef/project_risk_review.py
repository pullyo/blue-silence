"""Conservative local classification; never a security guarantee or execution grant.

Oracle IDs are supplied by the operator before the worker runs, not by a model.
The operator must independently validate the suite's relevance and adequacy.
"""
import ast
import hashlib
import json
import math
import re
from .real_document import canonical, digest

SENSITIVE = re.compile(r'config|guard|auth|credential|secret|token|password|permission|security|access|policy|pay|bill|money|delete|remove|network|socket|http|exec|eval|admin|role|privilege|encrypt|decrypt|sign|verify|receipt|session|user|account|upload|download|file|path|database|storage|persist', re.I)
# No attribute dispatch, calls, iteration, global reads, container mutation,
# closures, imports, exceptions, asynchronous effects, decorators or defaults.
ALLOWED = (ast.Return, ast.Assign, ast.Name, ast.Load, ast.Store, ast.Constant,
           ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp, ast.If,
           ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod,
           ast.UAdd, ast.USub, ast.Not, ast.And, ast.Or, ast.Eq, ast.NotEq,
           ast.Lt, ast.LtE, ast.Gt, ast.GtE)

def fingerprint(names):
    return hashlib.sha256(json.dumps(sorted(names)).encode()).hexdigest()

def inventory(files):
    return digest(canonical({p:digest(data) for p,data in files.items()
                             if p.startswith('tests/')}))

def oracle(files, snapshot, path, scope, ids):
    if ids is None:
        return None
    if (type(ids) not in (tuple,list) or not 1<=len(ids)<=4096
            or any(type(x) is not str or not re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*){2,}',x) for x in ids)
            or len(set(ids))!=len(ids)):
        raise ValueError('RISK_ORACLE_IDS_INVALID')
    return {'version':'v1','snapshot_sha256':snapshot,'test_inventory_sha256':inventory(files),
            'path':path,'scope_sha256':digest(canonical(scope)), 'suite_sha256':fingerprint(ids),
            'omitted_sha256':fingerprint([]),'count':len(ids),'test_ids':sorted(ids),
            'authority':'operator_predeclared_independent_oracle',
            'literal_contract':_target_oracle(files,path,scope,ids)}

def _guard(node):
    """Permit only exact runtime primitive guards, not annotations or isinstance."""
    if not isinstance(node,ast.FunctionDef): return None
    a=node.args
    if (a.vararg or a.kwarg or a.kwonlyargs or a.defaults or a.kw_defaults
            or any(x.annotation for x in a.posonlyargs+a.args)):
        return None
    args=[x.arg for x in a.posonlyargs+a.args]
    if any(x in ('type','int','float','bool') for x in args): return None
    if not args: return {}
    first=node.body[0]
    if (not isinstance(first,ast.If) or first.orelse or len(first.body)!=1
            or not isinstance(first.body[0],ast.Return)
            or first.body[0].value is not None and not (
                isinstance(first.body[0].value,ast.Constant) and first.body[0].value.value is None)):
        return None
    terms=first.test.values if isinstance(first.test,ast.BoolOp) and isinstance(first.test.op,ast.Or) else [first.test]
    guard={}
    for term in terms:
        if (not isinstance(term,ast.Compare) or len(term.ops)!=1 or not isinstance(term.ops[0],ast.IsNot)
            or len(term.comparators)!=1 or not isinstance(term.comparators[0],ast.Name)
            or term.comparators[0].id not in ('int','float','bool')
            or not isinstance(term.left,ast.Call) or not isinstance(term.left.func,ast.Name)
            or term.left.func.id!='type' or len(term.left.args)!=1 or term.left.keywords
            or not isinstance(term.left.args[0],ast.Name)):
            return None
        name=term.left.args[0].id
        if name not in args or name in guard: return None
        guard[name]=term.comparators[0].id
    return guard if set(guard)==set(args) else None

def _pure(node):
    if not isinstance(node,ast.FunctionDef) or node.decorator_list or node.returns or node.type_comment or getattr(node,'type_params',[]):
        return False
    guard=_guard(node)
    if guard is None: return False
    args=node.args
    locals_={a.arg for a in args.posonlyargs+args.args}
    body=node.body[1:] if guard else node.body
    for stmt in body:
        for part in ast.walk(stmt):
            if not isinstance(part,ALLOWED):
                return False
            if isinstance(part,ast.Name):
                if SENSITIVE.search(part.id) or part.id.startswith('__') or part.id in ('type','int','float','bool'):
                    return False
                if isinstance(part.ctx,ast.Store):
                    locals_.add(part.id)
            if isinstance(part,ast.Constant) and type(part.value) not in (int,float,bool,type(None)):
                return False
    return bool(body) and all(n.id in locals_ for stmt in body for n in ast.walk(stmt) if isinstance(n,ast.Name))

def classify(path, original, candidate, scope):
    reasons=[]
    if (not path.endswith('.py') or path.startswith('tests/') or SENSITIVE.search(path)
            or not scope or '.' in scope['name'] or SENSITIVE.search(scope['name'])):
        return ['RISK_SCOPE_OR_SENSITIVE_NAME']
    try:
        a,b=ast.parse(original),ast.parse(candidate)
        old=[i for i in a.body if isinstance(i,ast.FunctionDef) and i.name==scope['name']]
        new=[i for i in b.body if isinstance(i,ast.FunctionDef) and i.name==scope['name']]
        # Unknown module initialization and decorators elsewhere could change
        # the actual target. Deliberately restrict eligibility to tiny modules.
        def safe_module(tree):
            return all(isinstance(i,ast.FunctionDef) and i.name not in ("type","int","float","bool") and _pure(i)
                       or isinstance(i,ast.Expr) and isinstance(i.value,ast.Constant)
                       and type(i.value.value) is str for i in tree.body)
        if len(old)!=1 or len(new)!=1 or not safe_module(a) or not safe_module(b):
            return ['RISK_FUNCTION_SHAPE']
        x,y=old[0],new[0]
        if ast.dump(x.args)!=ast.dump(y.args) or not _pure(x) or not _pure(y) or _guard(x)!=_guard(y):
            return ['RISK_NOT_PURE_LOCAL']
        # Explicitly verify no AST-level change outside the named function.
        if [ast.dump(i) for i in a.body if i is not x]!=[ast.dump(i) for i in b.body if i is not y]:
            return ['RISK_OUTSIDE_FUNCTION']
    except (ValueError,SyntaxError,RecursionError,TypeError,KeyError):
        return ['RISK_UNCERTAIN']
    return reasons

def _literal(node):
    if (not isinstance(node,ast.Constant) or type(node.value) not in (int,float,bool,type(None))
            or type(node.value) is float and not math.isfinite(node.value)):
        return None
    return {'type':type(node.value).__name__,'value':node.value}

def _target_oracle(files,path,scope,ids):
    """Bind actual literal input and expected-output contract before worker."""
    module=path.removesuffix('.py').replace('/','.')
    fn=scope['name']
    try:
        defs=[n for n in ast.parse(files[path]).body if isinstance(n,ast.FunctionDef) and n.name==fn]
    except (KeyError,ValueError,SyntaxError,RecursionError):
        return []
    if len(defs)!=1 or (guard:=_guard(defs[0])) is None: return []
    arg_names=[x.arg for x in defs[0].args.posonlyargs+defs[0].args.args]
    cases=[]
    for name in ids:
        parts=name.split('.')
        if len(parts)!=3: continue
        source=files.get('tests/'+parts[0]+'.py')
        if source is None: continue
        try:
            tree=ast.parse(source)
        except (ValueError,SyntaxError,RecursionError):
            continue
        imports=[n for n in tree.body if isinstance(n,ast.ImportFrom) and n.level==0 and n.module==module
                   and any(a.name==fn and a.asname is None for a in n.names)]
        if len(imports)!=1: continue
        classes=[n for n in tree.body if isinstance(n,ast.ClassDef) and n.name==parts[1]]
        if len(classes)!=1: continue
        cls=classes[0]
        if (cls.decorator_list or cls.keywords or len(cls.bases)!=1
            or ast.dump(cls.bases[0])!=ast.dump(ast.parse('unittest.TestCase',mode='eval').body)
            or any(not isinstance(m,ast.FunctionDef) or not m.name.startswith('test_') for m in cls.body)):
            continue
        # No module-level monkeypatches or configurable unittest loaders.
        if any(not isinstance(n,ast.ClassDef) and n not in imports and not (
            isinstance(n,ast.Import) and len(n.names)==1 and n.names[0].name=='unittest' and n.names[0].asname is None)
            for n in tree.body): continue
        methods=[n for n in cls.body if isinstance(n,ast.FunctionDef) and n.name==parts[2]]
        if len(methods)!=1 or methods[0].decorator_list: continue
        found=[]
        for stmt in methods[0].body:
            if not isinstance(stmt,ast.Expr) or not isinstance(stmt.value,ast.Call): break
            assertion=stmt.value
            if (not isinstance(assertion.func,ast.Attribute) or assertion.func.attr!='assertEqual'
                or not isinstance(assertion.func.value,ast.Name) or assertion.func.value.id!='self'
                or len(assertion.args)!=2 or assertion.keywords): break
            call,want=assertion.args
            if (not isinstance(call,ast.Call) or not isinstance(call.func,ast.Name) or call.func.id!=fn
                or call.keywords or len(call.args)!=len(arg_names)): break
            values=[_literal(a) for a in call.args]; result=_literal(want)
            if any(v is None or v['type']!=guard[arg] for v,arg in zip(values,arg_names)) or result is None: break
            found.append({'test_id':name,'args':values,'expected':result})
        else:
            cases.extend(found)
    return sorted(cases,key=lambda x:canonical(x))

def decision(plan, proof, original, candidate, all_files, receipt_sha):
    cfg=plan['risk_review']
    change=plan['changes'][0]
    reasons=classify(change['path'],original,candidate,change['scope'])
    o=cfg['oracle']
    if o is None:
        reasons.append('ORACLE_ABSENT')
    else:
        expected=oracle(all_files,plan['snapshot_sha256'],change['path'],change['scope'],o['test_ids'])
        if o!=expected or cfg['test_inventory_sha256']!=inventory(all_files):
            reasons.append('ORACLE_INVENTORY_MISMATCH')
        if not o['literal_contract']:
            reasons.append('ORACLE_TARGET_UNPROVEN')
        if (proof.get('suite_sha256')!=o['suite_sha256'] or proof.get('omitted_sha256')!=o['omitted_sha256']
                or proof.get('reported_tests')!=o['count']):
            reasons.append('ORACLE_SUITE_MISMATCH')
        if (proof.get('passed')!=o['count'] or proof.get('returncode')!=0
                or any(proof.get(k)!=0 for k in ('skipped','failures','errors','expected_failures','unexpected_successes'))):
            reasons.append('ORACLE_INCOMPLETE_PASS')
    return {'version':'v1','verdict':'REVIEW_REQUIRED' if reasons else 'VERIFIED_BY_POLICY',
            'reasons':reasons,'claim_scope':'EXACT_DECLARED_PRIMITIVE_ORACLE_ONLY' if not reasons else 'NO_DETERMINISTIC_VERIFICATION',
            'literal_contract':o['literal_contract'] if not reasons else [],'snapshot_sha256':plan['snapshot_sha256'],
            'source_sha256':digest(original),'candidate_sha256':digest(candidate),
            'oracle_sha256':digest(canonical(o)),'test_receipt_sha256':receipt_sha,
            'plan_sha256':proof['plan_sha256'],'manifest_sha256':proof['manifest_sha256']}
