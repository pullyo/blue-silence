"""Resolve a named Python definition locally and bind a bounded edit window."""
import ast
from itertools import accumulate
import re

from . import file_tools
from .real_document import digest

MAX_WINDOW = 4096
MAX_PYTHON = 1024 * 1024
_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _definitions(data):
    try:
        tree = ast.parse(data.decode("utf-8"))
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise ValueError("FUNCTION_PARSE_FAILED") from exc
    stack = [(tree, "")]
    while stack:
        node, prefix = stack.pop()
        if isinstance(node, (*_DEFS, ast.ClassDef)):
            name = prefix + node.name
            if isinstance(node, _DEFS):
                yield name, node
            prefix = name + "."
        stack.extend((child, prefix) for child in ast.iter_child_nodes(node))


def _match(definitions, selector):
    name, sep, anchor = selector.partition("@")
    if not all(part.isidentifier() for part in name.split(".")) or (
            sep and not re.fullmatch(r"[1-9][0-9]{0,7}", anchor)):
        raise ValueError("Use --function NAME or Class.method@LINE")
    hits = [(key, node) for key, node in definitions if name in (key, node.name)]
    if not hits:
        raise ValueError("FUNCTION_NOT_FOUND: " + name)
    if len(hits) != 1:
        raise ValueError("FUNCTION_AMBIGUOUS: " + ", ".join(k for k, _ in hits[:6]))
    key, node = hits[0]
    line = int(anchor) if anchor else None
    if line is not None and not node.lineno <= line <= node.end_lineno:
        raise ValueError("FUNCTION_LINE_OUTSIDE_SCOPE")
    return key, node, line


def _bounds(data, node):
    # AST columns are byte offsets in UTF-8. Preserve CRLF, indentation and
    # any trailing comment outside the definition's last token.
    offsets = list(accumulate(map(len, data.splitlines(keepends=True)), initial=0))
    return offsets, offsets[node.end_lineno - 1] + node.end_col_offset


def select(path, data, goal, selector=None, *, required=False):
    if selector is None and len(data) <= MAX_WINDOW:
        return None
    if not path.endswith(".py"):
        if selector is not None or required:
            raise ValueError("CODEX_SOURCE_LIMIT: function selection requires Python")
        return None
    definitions = list(_definitions(data))
    if selector is None:
        names = {alias for key, node in definitions for alias in (key, node.name)}
        tokens = re.findall(r'[^\W\d]\w*(?:\.[^\W\d]\w*)*(?:@\d+)?', goal.replace(path, " "))
        matches = set()
        for token in tokens:
            if token.partition("@")[0] in names:
                matches.add(token)
                continue
            # Korean particles are often attached directly to a code identifier.
            bare = re.sub(r"(?:에서|으로|에게|을|를|의|에|은|는|이|가|도|만)$", "", token)
            if bare.partition("@")[0] in names:
                matches.add(bare)
        if not matches:
            if required or len(data) > file_tools.MAX_FILE:
                raise ValueError(f"FUNCTION_REQUIRED: {path} · specify a function or Class.method")
            return None
        if len(matches) != 1:
            raise ValueError("FUNCTION_AMBIGUOUS: specify one --function per file")
        selector = matches.pop()
    name, node, line = _match(definitions, selector)
    offsets, end = _bounds(data, node)
    first, last = node.lineno, node.end_lineno
    if end - offsets[first-1] > MAX_WINDOW:
        if line is None:
            raise ValueError(f"FUNCTION_WINDOW_REQUIRED: {name}@LINE ({first}-{last})")
        first = last = line
        while True:
            previous = first, last
            if first > node.lineno and min(end, offsets[last]) - offsets[first-2] <= MAX_WINDOW:
                first -= 1
            if last < node.end_lineno and min(end, offsets[last+1]) - offsets[first-1] <= MAX_WINDOW:
                last += 1
            if previous == (first, last):
                break
    start, stop = offsets[first-1], min(end, offsets[last])
    if not 0 < stop - start <= MAX_WINDOW:
        raise ValueError("FUNCTION_LINE_TOO_LONG")
    return {"name": name, "anchor": line, "first": first, "last": last,
            "definition_first": node.lineno, "definition_last": node.end_lineno,
            "start": start, "stop": stop, "end": end, "sha256": digest(data[start:stop])}


def selector(scope):
    return scope["name"] + (f"@{scope['anchor']}" if scope["anchor"] else "")


def window(data, scope):
    part = data[scope["start"]:scope["stop"]]
    if len(part) > MAX_WINDOW or digest(part) != scope["sha256"]:
        raise ValueError("STALE_FUNCTION_WINDOW")
    return part


def expected(path, data, args, scope):
    """Independently reconstruct the bytes and reject edits escaping the definition."""
    if select(path, data, "", selector(scope)) != scope:
        raise ValueError("FUNCTION_SCOPE_MISMATCH")
    part = window(data, scope)
    old, new = args["before"].encode(), args["after"].encode()
    index = part.find(old)
    if not old or old == new or index < 0 or part.find(old, index+1) >= 0:
        raise ValueError("FUNCTION_MATCH_NOT_UNIQUE")
    pos = scope["start"] + index
    candidate = data[:pos] + new + data[pos+len(old):]
    if len(candidate) > MAX_PYTHON:
        raise ValueError("FUNCTION_OUTPUT_LIMIT")
    file_tools.decode(new)
    try:
        compile(candidate.decode("utf-8"), "<blusil-function>", "exec", dont_inherit=True)
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise ValueError("FILE_SYNTAX_INVALID") from exc
    _, node, _ = _match(list(_definitions(candidate)), scope["name"])
    _, end = _bounds(candidate, node)
    if node.lineno != scope["definition_first"] or end != scope["end"] + len(new) - len(old):
        raise ValueError("FUNCTION_BOUNDARY_CHANGED")
    return candidate, "python-compile-only"


def replace(data, args, scope):
    fragment = file_tools.replace(window(data, scope), args)
    return data[:scope["start"]] + fragment + data[scope["stop"]:]
