"""Read-only conservative symbol preflight for exact scoped Python candidates.
Does not execute or import project code and cannot prove runtime safety.
"""
import ast
import builtins
import symtable
from .real_document import digest

_SPECIAL={'__name__','__file__','__package__','__doc__','__spec__','__loader__','__cached__','__annotations__','__builtins__'}
_DYNAMIC={'exec','eval','globals','locals','vars','__import__','setattr','delattr'}
_RISK_CALLS=_DYNAMIC|{'open','compile','system','popen','Popen','run','check_output','check_call','call','unlink','remove','rmdir','rmtree','rename','replace','chmod','chown','write','write_text','write_bytes','connect','send','sendall','urlopen','request','load','loads','dump','dumps','pickle','kill','killpg','fork','spawn','start'}
_RISK_IMPORTS={'os','subprocess','socket','urllib','requests','http','ctypes','pickle','marshal','importlib','shutil','pathlib','multiprocessing'}


def _snapshot(data):
    text=data.decode('utf-8');tree=ast.parse(text);symbol=symtable.symtable(text,'<candidate>','exec')
    bound={s.get_name() for s in symbol.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}
    known=bound|set(dir(builtins))|_SPECIAL
    globals_=set()
    work=list(symbol.get_children())
    while work:
        table=work.pop();work.extend(table.get_children())
        globals_.update(s.get_name() for s in table.get_symbols() if s.is_global() and s.is_referenced())
    uncertain=any(isinstance(n,ast.ImportFrom) and any(a.name=='*' for a in n.names) for n in ast.walk(tree))
    # Binding introduced by conditional code or dynamic namespace mutation
    # is never a deterministic proof of availability.
    uncertain |= any(isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id in _DYNAMIC for n in ast.walk(tree))
    uncertain |= any(isinstance(n,(ast.If,ast.Try,ast.For,ast.While,ast.With,ast.Match)) and any(isinstance(c,(ast.Import,ast.ImportFrom,ast.FunctionDef,ast.ClassDef,ast.Assign,ast.AnnAssign)) for c in ast.iter_child_nodes(n)) for n in tree.body)
    risks=set()
    for n in ast.walk(tree):
        if isinstance(n,ast.Call):
            name=n.func.id if isinstance(n.func,ast.Name) else n.func.attr if isinstance(n.func,ast.Attribute) else None
            if name in _RISK_CALLS:risks.add('call:'+name)
        if isinstance(n,ast.Import):
            risks.update('import:'+a.name.split('.')[0] for a in n.names if a.name.split('.')[0] in _RISK_IMPORTS)
        elif isinstance(n,ast.ImportFrom) and n.level==0 and n.module and n.module.split('.')[0] in _RISK_IMPORTS:
            risks.add('import:'+n.module.split('.')[0])
    return globals_-known,bool(uncertain),risks


def analyze(original,candidate):
    old,old_uncertain,old_risk=_snapshot(original); new,new_uncertain,new_risk=_snapshot(candidate)
    uncertain=old_uncertain or new_uncertain
    return {'source_sha256':digest(original),'candidate_sha256':digest(candidate),'new_unbound':sorted(new-old) if not uncertain else [],'uncertain':uncertain,'new_risk_signals':sorted(new_risk-old_risk)}
