"""Local Python inventory and conservative localization from structured failures."""
import ast
from pathlib import Path

from . import project_cake as cake, project_scope as scope


def implementation(path):
    p = Path(path)
    return (p.suffix == ".py" and not {"test", "tests"}.intersection(p.parts)
            and not p.name.startswith("test") and not p.stem.endswith("_test")
            and p.name != "conftest.py")


def _guarded(node):
    # Only simple, module-level predicates with explicit string checks on
    # every argument. Never call arbitrary functions just because of a name.
    args = node.args
    if (not isinstance(node, ast.FunctionDef) or node.decorator_list or args.vararg
            or args.kwarg or args.kwonlyargs or args.posonlyargs or len(args.args) not in (1, 2)
            or len(node.body) != 1 or not isinstance(node.body[0], ast.Return)):
        return False
    value = node.body[0].value
    if not isinstance(value, ast.BoolOp) or not isinstance(value.op, ast.And):
        return False
    names = [arg.arg for arg in args.args]
    guards = []
    for part in value.values:
        if (isinstance(part, ast.Call) and isinstance(part.func, ast.Name)
                and part.func.id == "isinstance" and len(part.args) == 2
                and isinstance(part.args[0], ast.Name) and isinstance(part.args[1], ast.Name)
                and part.args[1].id == "str"):
            guards.append(part.args[0].id)
    return sorted(guards) == sorted(names)


def scan(project, probes, local_python):
    inventory = {"local_python": local_python, "probe_strings": probes, "probes": [],
                 "python_files": 0, "functions": 0, "parse_errors": []}
    for path, data in project.files.items():
        if not implementation(path):
            continue
        inventory["python_files"] += 1
        try:
            tree = ast.parse(data.decode())
        except (SyntaxError, ValueError, RecursionError):
            inventory["parse_errors"].append(path)
            continue
        inventory["functions"] += sum(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                                      for n in ast.walk(tree))
        if not probes or path.startswith("src/") or Path(path).name == "__init__.py":
            continue
        module = cake._module(path)
        if not all(s.isidentifier() for s in module.split(".")):
            continue
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and _guarded(node):
                item = [path, module, node.name, len(node.args.args)]
                if len(inventory["probes"]) >= 32 or len(node.name) > 100:
                    raise ValueError("too many or oversized probe targets")
                inventory["probes"].append(item)
    return inventory


def _calls(files, path, line):
    """Resolve only unambiguous module imports from the actual assertion."""
    tree = ast.parse(files[path].decode())
    imports = {}
    for n in tree.body:
        if isinstance(n, ast.Import):
            for a in n.names:
                imports.setdefault(a.asname or a.name.split(".")[0], []).append(
                    a.name if a.asname else a.name.split(".")[0])
        if isinstance(n, ast.ImportFrom) and n.module and not n.level:
            for a in n.names:
                imports.setdefault(a.asname or a.name, []).append(n.module + "." + a.name)
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call) or not n.lineno <= line <= n.end_lineno:
            continue
        func, parts = n.func, []
        while isinstance(func, ast.Attribute):
            parts.insert(0, func.attr)
            func = func.value
        if isinstance(func, ast.Name):
            for prefix in imports.get(func.id, ()):
                yield ".".join([prefix, *parts])


def _locate(files, failure):
    for path, line, name in reversed(failure["frames"]):
        if path not in files or not implementation(path):
            continue
        hits = [(path, key, line) for key, node in scope._definitions(files[path])
                if node.name == name and node.lineno <= line <= node.end_lineno]
        if hits:
            return "traceback", hits
    if failure["type"] != "AssertionError":
        return None, []
    for path, line, _ in reversed(failure["frames"]):
        if path not in files or not path.startswith("tests/"):
            continue
        calls = set(_calls(files, path, line))
        hits = []
        for source, data in files.items():
            prefix = cake._module(source) + "."
            if implementation(source) and any(call.startswith(prefix) for call in calls):
                hits.extend((source, key, node.lineno) for key, node in scope._definitions(data)
                            if prefix + key in calls)
        return "assertion", hits
    return None, []


def resolve(files, proof):
    failures = proof.get("diagnostics", [])
    if len(failures) != proof["errors"] + proof["failures"] or proof["unexpected_successes"]:
        raise ValueError("INCOMPLETE_FAILURE_EVIDENCE")
    found = {}
    for failure in failures:
        method, hits = _locate(files, failure)
        if not hits:
            raise ValueError("NO_CONFIDENT_TARGET")
        for path, key, line in hits:
            selected = scope.select(path, files[path], "", f"{key}@{line}")
            if (selected["first"], selected["last"]) == (selected["definition_first"],
                                                        selected["definition_last"]):
                selector = key
            else:
                selector = scope.selector(selected)
            found[path, selector] = method
    if len(found) != 1:
        raise ValueError("AMBIGUOUS_TARGET")
    (path, function), method = next(iter(found.items()))
    return {"path": path, "function": function, "method": method}


def command(inventory):
    import json
    import sys
    runner = Path(__file__).resolve().with_name("project_unittest.py")
    return [sys.executable, "-I", "-B", str(runner), "--discovery", json.dumps(inventory["probes"])]


def rejected(parent, proof):
    """Bind initially exceptional inputs to a fail-closed test across retries."""
    if parent["write_scope"]:
        return parent["improvement"]["rejected_probes"]
    return sorted(f["test"] for f in proof["diagnostics"] if f["test"].startswith("probe."))


def predicate_call(data, name):
    """A direct call on the guarded inputs is part of a predicate's contract."""
    for key, node in scope._definitions(data):
        if key != name or not _guarded(node):
            continue
        call = node.body[0].value.values[-1]
        if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                and isinstance(call.func.value, ast.Name) and not call.keywords
                and all(isinstance(arg, ast.Name) for arg in call.args)
                and [arg.id for arg in call.args] == [arg.arg for arg in node.args.args]):
            return ast.unparse(call)
    return None


def verify_predicate(files, change, required):
    if not required:
        return
    selected = change["scope"]
    data = scope.replace(files[change["path"]], change, selected)
    node = next(n for key, n in scope._definitions(data) if key == selected["name"])
    expected = ast.dump(ast.parse(required, mode="eval").body)
    for statement in ast.walk(node):
        if isinstance(statement, ast.Return) and statement.value:
            value = statement.value
            if isinstance(value, ast.BoolOp) and isinstance(value.op, ast.And):
                value = value.values[-1]
            if ast.dump(value) == expected:
                return
    raise ValueError("PREDICATE_CALL_CHANGED")


def probe_request(call, failures):
    """Use a fixed instruction derived from the error class, never raw log text."""
    api = call.partition("(")[0] if call else "the original predicate"
    if len(api.encode()) > 128:
        api = "the original predicate"
    ascii_only = all(f["type"] in {"TypeError", "UnicodeEncodeError"} and
                     ("non-ascii" in f["detail"].lower() or "'ascii' codec" in f["detail"].lower())
                     for f in failures)
    constraint = "Only ASCII strings are supported. " if ascii_only else ""
    return ("Fix the failing predicate. " + constraint +
            "Reject unsupported inputs and preserve " + api + " for supported inputs.")
