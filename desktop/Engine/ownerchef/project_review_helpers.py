"""One explicit direct helper from an already indexed, unchanged Python module.

This is bounded source evidence, not a claim about runtime import resolution.
Never traverse the filesystem, evaluate a project expression, or follow a request
from a reviewer. Only the operator selects a worker-visible declaration.
"""

import ast
import symtable

from . import project_dependencies as deps, project_sol
from .real_document import digest

BUILTINS = frozenset(
    "ValueError TypeError any all abs bool bytes dict enumerate float int "
    "isinstance len list max min range set sorted str sum tuple zip".split()
)
MODULES = {"re", "math", "pathlib", "string"}


def _check(ok):
    if not ok:
        raise ValueError("REVIEW_V2_HELPER_UNRESOLVED")


def _module(raw):
    _check(isinstance(raw, bytes) and len(raw) <= 1024 * 1024)
    text = raw.decode()
    tree = ast.parse(text)
    for n in tree.body:
        if isinstance(n, (ast.ImportFrom, ast.Import)):
            _check(all(a.name != "*" for a in n.names))
        elif isinstance(n, ast.Expr):
            _check(isinstance(n.value, ast.Constant) and type(n.value.value) is str)
        elif isinstance(n, ast.Assign):
            _check(all(isinstance(t, ast.Name) for t in n.targets))
            expr = n.value
            if isinstance(expr, ast.Call):
                _check(
                    isinstance(expr.func, ast.Name)
                    and expr.func.id == "frozenset"
                    and len(expr.args) == 1
                    and not expr.keywords
                    and not any("frozenset" in deps._names(o) for o in tree.body)
                )
                expr = expr.args[0]
            try:
                ast.literal_eval(expr)
            except (ValueError, TypeError) as exc:
                raise ValueError("REVIEW_V2_HELPER_UNRESOLVED") from exc
        elif isinstance(n, ast.ClassDef):
            _check(
                not n.decorator_list
                and not n.keywords
                and len(n.bases) == 1
                and isinstance(n.bases[0], ast.Name)
                and n.bases[0].id == "ValueError"
                and all(isinstance(x, ast.Pass) for x in n.body)
            )
        else:
            _check(
                isinstance(n, ast.FunctionDef)
                and not n.decorator_list
                and all(
                    isinstance(x, ast.Constant)
                    for x in n.args.defaults + n.args.kw_defaults
                    if x is not None
                )
                and not getattr(n, "type_params", ())
                and n.returns is None
                and not any(isinstance(arg, ast.arg) and arg.annotation for arg in ast.walk(n.args))
            )
    _check(not any(isinstance(n, ast.Global) for n in ast.walk(tree)))
    return text, tree.body


def _globals(table):
    found = {s.get_name() for s in table.get_symbols() if s.is_global() and s.is_referenced()}
    for child in table.get_children():
        found.update(_globals(child))
    return found


def _function(text, nodes, name):
    found = [n for n in nodes if name in deps._names(n)]
    _check(len(found) == 1 and isinstance(found[0], ast.FunctionDef))
    node = found[0]
    _check(not any(isinstance(n, (ast.Nonlocal, ast.NamedExpr)) for n in ast.walk(node)))
    source = ast.get_source_segment(text, node)
    _check(source and len(source.encode()) <= 4096)
    # Python 3.14 may put an annotation scope before the function.
    tables = [
        t
        for t in symtable.symtable(source, "<review>", "exec").get_children()
        if t.get_name() == name and t.get_type() == "function"
    ]
    _check(len(tables) == 1)
    return node, source, _globals(tables[0])


def _callsite(raw, ctx, helper, files):
    text, nodes = _module(raw)
    hits = [n for n in nodes if helper in deps._names(n)]
    _check(len(hits) == 1 and isinstance(hits[0], ast.ImportFrom))
    binding = hits[0]
    _check(
        binding.level
        and binding.module
        and sum((a.asname or a.name) == helper for a in binding.names) == 1
        and any(a.name == helper and a.asname is None for a in binding.names)
    )
    paths = [p for p in deps._relative_candidates(ctx["path"], binding) if p in files]
    _check(len(paths) == 1)
    target, _, refs = _function(text, nodes, ctx["function"])
    _check(
        not any(
            isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda))
            for n in ast.walk(target)
            if n is not target
        )
    )
    _check(
        helper in refs
        and any(
            isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == helper
            for n in ast.walk(target)
        )
    )
    return paths[0], ast.get_source_segment(text, binding)


def extract(name, ctx, original, candidate, files, expected):
    try:
        _check(isinstance(name, str) and name.isidentifier() and len(name) <= 100)
        path, binding = _callsite(original, ctx, name, files)
        _check(_callsite(candidate, ctx, name, expected) == (path, binding))
        raw = files[path]
        _check(raw == expected.get(path) and path != ctx["path"])
        text, nodes = _module(raw)
        node, body, refs = _function(text, nodes, name)
        _check(
            not any(
                isinstance(n, (ast.ImportFrom, ast.Import, ast.ClassDef, ast.Lambda))
                or (n is not node and isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)))
                or (isinstance(n, ast.Attribute) and n.attr.startswith("__"))
                for n in ast.walk(node)
            )
        )
        _check(not node.args.defaults and not any(node.args.kw_defaults))
        _check(
            not node.returns
            and not any(isinstance(n, ast.arg) and n.annotation for n in ast.walk(node))
        )
        dep = ctx["dependency_context"]
        if dep["version"] == "v2":
            dep = deps.unpack_lean(dep)
        _check(
            any(
                d["kind"] == "related_export"
                and d["path"] == path
                and d["source_sha256"] == digest(raw)
                and d["line"] == node.lineno
                and d["text"] == deps._declaration(text, node)
                for d in dep["declarations"]
            )
        )
        imports = []
        for key in sorted(refs):
            found = [n for n in nodes if key in deps._names(n)]
            if key in BUILTINS:
                _check(not found)
                continue
            _check(len(found) == 1 and isinstance(found[0], (ast.Import, ast.ImportFrom)))
            n = found[0]
            _check(len(n.names) == 1 and not n.names[0].asname)
            if isinstance(n, ast.Import):
                _check(n.names[0].name in MODULES)
            else:
                _check(not n.level and n.module in MODULES)
            imports.append(ast.get_source_segment(text, n))
        for line in [binding, body, *imports]:
            project_sol._scan(line)
        return {
            "path": path,
            "source_sha256": digest(raw),
            "function": name,
            "lines": [node.lineno, node.end_lineno],
            "body": body,
            "body_sha256": digest(body.encode()),
            "imports": imports,
            "builtin_leaves": sorted(refs & BUILTINS),
            "unchanged_import": binding,
        }
    except (KeyError, IndexError, SyntaxError, RecursionError, UnicodeError, TypeError) as exc:
        raise ValueError("REVIEW_V2_HELPER_UNRESOLVED") from exc
