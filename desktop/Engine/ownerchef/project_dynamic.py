"""Bounded, deterministic project DAG preview. This module grants no execution authority."""

import ast
import hmac
from pathlib import Path, PurePosixPath
import re
import unicodedata

from . import file_tools, project_cake, project_scope
from .intent_router import validate_request
from .real_document import canonical, digest

SCHEMA = 'project-dynamic-plan/v1'
SCHEMA_V2 = 'project-dynamic-plan/v2'
MIN_CARDS = 3
MAX_CARDS = 8
MAX_RELATED_TESTS = 8
MAX_PREVIEW_BYTES = 65536
_SHA = re.compile(r'[0-9a-f]{64}')
_UNKNOWN = (
    'UNKNOWN_RUNTIME_DEPENDENCIES',
    'UNKNOWN_UNINDEXED_FILES_OR_ASSETS',
)
_UNKNOWN_EXTRA = ('UNPARSED_INDEXED_PYTHON', 'TRUNCATED_RELATED_TEST_PREVIEW')
_CONFLICTS = (
    'STATIC_DEPENDENCY_CYCLE', 'SOURCE_PARSE_ERROR', 'SOURCE_SCOPE_UNRESOLVED',
    'INCOMPLETE_TEST_INVENTORY', 'READ_ONLY_REQUEST', 'GUIDE_BLOCKED',
    'DECLARED_DEPENDENCY_CYCLE', 'AMBIGUOUS_LOCAL_MODULE',
)
_FIELDS = {
    'schema', 'root', 'snapshot_sha256', 'request_sha256', 'status',
    'confirm_targets', 'execution_authority', 'worker_capacity', 'cards',
    'graph', 'conflicts', 'unknowns', 'preview_sha256',
}
_CARD_FIELDS = {
    'card_id', 'path', 'write_scope', 'source_sha256', 'scope', 'depends_on',
    'related_tests', 'status', 'execution_authority',
}
_SCOPE_FIELDS = {
    'name', 'anchor', 'first', 'last', 'definition_first', 'definition_last',
    'start', 'stop', 'end', 'sha256',
}


def _hash(value):
    return type(value) is str and _SHA.fullmatch(value) is not None


def _editable(path):
    from .project_guide import is_test
    return (type(path) is str and project_cake._safe_path(path)
            and path.endswith('.py') and not is_test(path.casefold()))


def _test_path(path):
    from .project_guide import is_test
    return type(path) is str and project_cake._safe_path(path) and is_test(path.casefold())


def _dependencies(project, paths):
    from .project_guide import trace
    indexes = {path: i for i, path in enumerate(paths)}
    return tuple(
        tuple(sorted(indexes[p] for p in trace(project.links, [path])
                     if p != path and p in indexes))
        for path in paths
    )


def _write_key(path):
    return unicodedata.normalize('NFC',path).casefold()


def _check_normalized_paths(project):
    paths=list(project.files)+list(project.support_files)
    if len({_write_key(p) for p in paths})!=len(paths):
        raise ValueError('DYNAMIC_NORMALIZED_PATH_CONFLICT')


def _declared(paths,values):
    if not isinstance(values,(tuple,list)) or len(values)>MAX_CARDS*(MAX_CARDS-1):
        raise ValueError('DYNAMIC_DEPENDENCY_DECLARATION')
    pairs=[]
    for value in values:
        if type(value) is not str or value.count('=')!=1:
            raise ValueError('DYNAMIC_DEPENDENCY_DECLARATION')
        a,b=value.split('=')
        if a not in paths or b not in paths or a==b:
            raise ValueError('DYNAMIC_DEPENDENCY_DECLARATION')
        pairs.append((a,b))
    if len(set(pairs))!=len(pairs):
        raise ValueError('DYNAMIC_DEPENDENCY_DECLARATION')
    return sorted(f'{a}={b}' for a,b in pairs)


def _union_graph(paths,static,declarations):
    indexes={p:i for i,p in enumerate(paths)}
    deps=[set(row) for row in static]
    for value in declarations:
        a,b=value.split('=')
        deps[indexes[a]].add(indexes[b])
    result=[]
    for i in range(len(deps)):
        seen=set();queue=list(deps[i])
        while queue:
            d=queue.pop()
            if d not in seen:
                seen.add(d);queue.extend(deps[d]-seen)
        result.append(tuple(sorted(seen-{i})))
    return tuple(result)


def _ambiguous(project,paths):
    """Lexically visible ambiguous local imports, not runtime resolution."""
    from .project_guide import trace
    modules={}
    for path in project.files:
        if path.endswith('.py'):
            modules.setdefault(project_cake._module(path),[]).append(path)
    duplicate={name:files for name,files in modules.items() if len(files)>1}
    if not duplicate:return []
    reachable={p:set(trace(project.links,[p])) for p in paths}
    affected=set()
    for path,source in project.files.items():
        if not path.endswith('.py'):continue
        try:tree=ast.parse(source)
        except (ValueError,SyntaxError,RecursionError):continue
        current=project_cake._module(path)
        package=current if path.endswith('/__init__.py') else current.rpartition('.')[0]
        names=[]
        for node in ast.walk(tree):
            if isinstance(node,ast.Import):
                names.extend(a.name for a in node.names)
            elif isinstance(node,ast.ImportFrom):
                if node.level:
                    parts=package.split('.') if package else []
                    if node.level>len(parts):continue
                    base='.'.join(parts[:len(parts)-node.level+1])
                    module='.'.join(x for x in (base,node.module) if x)
                else:module=node.module or ''
                if module:
                    names.append(module)
                    names.extend(module+'.'+a.name for a in node.names if a.name!='*')
        for name in set(names)&duplicate.keys():
            targets=set(duplicate[name])
            if targets.intersection(paths) or any(path in reachable[p] for p in paths):
                affected.update(targets.intersection(paths))
                affected.update(p for p in paths if path in reachable[p])
    return sorted(affected)


def _related(project, paths):
    """Reverse static import closure + exact filename hint, never measured coverage."""
    from .project_guide import trace
    reverse = {path: [] for path in project.files}
    for path, edges in project.links.items():
        for target in edges:
            reverse[target].append(path)
    tests = sorted(path for path in project.files if _test_path(path))
    matches = []
    for path in paths:
        impacted = trace(reverse, [path])
        stem = PurePosixPath(path).stem.casefold()
        matches.append(sorted(test for test in tests if test in impacted
                              or PurePosixPath(test).stem.casefold() in {f'test_{stem}', f'{stem}_test'}))
    return matches


def _unknowns(project, related):
    result = list(_UNKNOWN)
    for path, source in project.files.items():
        if path.endswith('.py'):
            try:
                ast.parse(source)
            except (ValueError, SyntaxError, RecursionError):
                result.append('UNPARSED_INDEXED_PYTHON')
                break
    if any(len(tests) > MAX_RELATED_TESTS for tests in related):
        result.append('TRUNCATED_RELATED_TEST_PREVIEW')
    return result


def _waves(graph):
    pending = set(range(len(graph)))
    waves = []
    while pending:
        ready = tuple(sorted(i for i in pending if pending.isdisjoint(graph[i])))
        if not ready:
            break
        waves.append(ready)
        pending.difference_update(ready)
    return waves, pending


def _max_capacity(graph):
    return min(MAX_CARDS, max(map(len, _waves(graph)[0]), default=1))


def _binds(paths, bindings):
    if bindings is None:
        return {}
    if not isinstance(bindings, (tuple, list)) or len(bindings) > len(paths):
        raise ValueError('DYNAMIC_FUNCTION_BINDING')
    result = {}
    for binding in bindings:
        if type(binding) is not str:
            raise ValueError('DYNAMIC_FUNCTION_BINDING')
        path, sep, target = binding.rpartition('=')
        if not sep or path not in paths or path in result or not target:
            raise ValueError('DYNAMIC_FUNCTION_BINDING')
        result[path] = target
    return result


def _function_scope(path, source, request, selector):
    """Resolve a real definition even in a short file (never whole-file scope)."""
    if selector is None:
        definitions = list(project_scope._definitions(source))
        names = {alias for key, node in definitions for alias in (key, node.name)}
        tokens = re.findall(r'[^\W\d]\w*(?:\.[^\W\d]\w*)*(?:@\d+)?',
                            request.replace(path, ' '))
        matches = set()
        for token in tokens:
            if token.partition('@')[0] in names:
                matches.add(token)
            else:
                bare = re.sub(r'(?:에서|으로|에게|을|를|의|에|은|는|이|가|도|만)$', '', token)
                if bare.partition('@')[0] in names:
                    matches.add(bare)
        if len(matches) == 1:
            selector = matches.pop()
        elif not matches and len(definitions) == 1:
            selector = definitions[0][0]
        else:
            raise ValueError('DYNAMIC_FUNCTION_SELECTION_REQUIRED')
    scope = project_scope.select(path, source, request, selector, required=True)
    if scope is None:
        raise ValueError('DYNAMIC_FUNCTION_SELECTION_REQUIRED')
    return scope


def preview(report, request, project, *, worker_capacity=8, file_functions=None, declared_dependencies=None):
    """Return a hash-bound preview of actual selected files. No worker is launched."""
    validate_request(request)
    if type(worker_capacity) is not int or not 1 <= worker_capacity <= MAX_CARDS:
        raise ValueError('DYNAMIC_CAPACITY')
    if (type(report) is not dict or report.get('snapshot_sha256') != project.snapshot_sha256
            or type(report.get('plan')) is not dict
            or report['plan'].get('request_sha256') != digest(request.encode())
            or type(report.get('explicit')) is not bool):
        raise ValueError('DYNAMIC_REPORT_BINDING')
    selected = report.get('targets')
    if (type(selected) is not list or not MIN_CARDS <= len(selected) <= MAX_CARDS
            or any(not _editable(path) or path not in project.files for path in selected)
            or len({_write_key(path) for path in selected}) != len(selected)):
        raise ValueError('DYNAMIC_SCOPE: select 3–8 distinct indexed non-test Python files')
    _check_normalized_paths(project)
    paths = sorted(selected)
    bindings = _binds(paths, file_functions)
    static_graph = _dependencies(project, paths)
    v2=declared_dependencies is not None
    declarations=_declared(paths,declared_dependencies) if v2 else []
    graph=_union_graph(paths,static_graph,declarations) if v2 else static_graph
    related = _related(project, paths)
    _, pending = _waves(graph)
    conflicts = []
    if pending:
        # These are the cycle and its blocked descendants, not a proven
        # runtime cycle. No partial execution is authorized by this preview.
        code='STATIC_DEPENDENCY_CYCLE' if _waves(static_graph)[1] else 'DECLARED_DEPENDENCY_CYCLE'
        conflicts.append({'code':code,'paths': [paths[i] for i in sorted(pending)]})
    ambiguous=_ambiguous(project,paths)
    if ambiguous:
        conflicts.append({'code':'AMBIGUOUS_LOCAL_MODULE','paths':ambiguous})
    if project.coverage.get('omitted_test_python', 0):
        conflicts.append({'code': 'INCOMPLETE_TEST_INVENTORY', 'paths': paths})
    strategy = report['plan'].get('strategy')
    if strategy in ('inspect', 'clarify'):
        conflicts.append({'code': 'READ_ONLY_REQUEST', 'paths': paths})
    elif strategy == 'blocked' and not pending:
        conflicts.append({'code': 'GUIDE_BLOCKED', 'paths': paths})
    cards = []
    for i, path in enumerate(paths):
        source = project.files[path]
        scope = None
        try:
            file_tools.decode(source)
            ast.parse(source)
        except (ValueError, SyntaxError, RecursionError):
            conflicts.append({'code': 'SOURCE_PARSE_ERROR', 'paths': [path]})
        else:
            try:
                scope = _function_scope(path, source, request, bindings.get(path))
            except ValueError:
                conflicts.append({'code': 'SOURCE_SCOPE_UNRESOLVED', 'paths': [path]})
        cards.append({
            'card_id': f'card-{i+1}', 'path': path, 'write_scope': [path],
            'source_sha256': digest(source), 'scope': scope,
            'depends_on': [f'card-{j+1}' for j in graph[i]],
            'related_tests': related[i][:MAX_RELATED_TESTS],
            'status': 'UNCONFIRMED', 'execution_authority': False,
        })
    unknown = _unknowns(project, related)
    body = {
        'schema': SCHEMA_V2 if v2 else SCHEMA, 'root': str(project.root),
        'snapshot_sha256': project.snapshot_sha256,
        'request_sha256': digest(request.encode()),
        'status': 'BLOCKED' if conflicts else 'READY_FOR_APPROVAL',
        'confirm_targets': not report['explicit'], 'execution_authority': False,
        'worker_capacity': min(worker_capacity, _max_capacity(graph)),
        'cards': cards, 'graph': [list(row) for row in graph],
        'conflicts': conflicts, 'unknowns': unknown,
    }
    if v2:
        body.update(static_graph=[list(row) for row in static_graph],declared_dependencies=declarations)
    plan = body | {'preview_sha256': digest(canonical(body))}
    validate_graph(plan, require_ready=False)
    return plan


def _scope_valid(scope):
    if scope is None:
        return True
    if (type(scope) is not dict or set(scope) != _SCOPE_FIELDS
            or type(scope['name']) is not str
            or not all(x.isidentifier() for x in scope['name'].split('.'))
            or not _hash(scope['sha256'])):
        return False
    nums = ('first', 'last', 'definition_first', 'definition_last', 'start', 'stop', 'end')
    if any(type(scope[key]) is not int for key in nums):
        return False
    anchor = scope['anchor']
    return (1 <= scope['definition_first'] <= scope['first'] <= scope['last'] <= scope['definition_last']
            and 0 <= scope['start'] < scope['stop'] <= scope['end'] <= project_scope.MAX_PYTHON
            and scope['stop'] - scope['start'] <= project_scope.MAX_WINDOW
            and (anchor is None or type(anchor) is int
                 and scope['definition_first'] <= anchor <= scope['definition_last']))


def validate_graph(plan, *, require_ready=True):
    """Validate exact shape, immutable preview hash, bounded task order and DAG."""
    def bad():
        return ValueError('DYNAMIC_GRAPH_INVALID')

    v2=type(plan) is dict and plan.get('schema')==SCHEMA_V2
    fields=_FIELDS|{'static_graph','declared_dependencies'} if v2 else _FIELDS
    if (type(plan) is not dict or set(plan) != fields or plan['schema'] not in (SCHEMA,SCHEMA_V2)
            or plan['execution_authority'] is not False or type(plan['confirm_targets']) is not bool
            or type(plan['root']) is not str or not Path(plan['root']).is_absolute()
            or len(plan['root'].encode('utf-8')) > 4096 or '\x00' in plan['root']
            or any(not _hash(plan[key]) for key in ('snapshot_sha256','request_sha256','preview_sha256'))
            or plan['status'] not in ('READY_FOR_APPROVAL', 'BLOCKED')
            or type(plan['worker_capacity']) is not int or not 1 <= plan['worker_capacity'] <= MAX_CARDS
            or type(plan['cards']) is not list or not MIN_CARDS <= len(plan['cards']) <= MAX_CARDS
            or type(plan['graph']) is not list or len(plan['graph']) != len(plan['cards'])
            or type(plan['unknowns']) is not list or type(plan['conflicts']) is not list):
        raise bad()
    paths, graph = [], []
    for i, (card, row) in enumerate(zip(plan['cards'], plan['graph'], strict=True)):
        if (type(card) is not dict or set(card) != _CARD_FIELDS
                or card['card_id'] != f'card-{i+1}' or not _editable(card['path'])
                or card['write_scope'] != [card['path']] or not _hash(card['source_sha256'])
                or card['status'] != 'UNCONFIRMED' or card['execution_authority'] is not False
                or not _scope_valid(card['scope'])
                or plan['status'] == 'READY_FOR_APPROVAL' and card['scope'] is None
                or type(card['related_tests']) is not list
                or len(card['related_tests']) > MAX_RELATED_TESTS
                or any(not _test_path(path) for path in card['related_tests'])
                or sorted(set(card['related_tests'])) != card['related_tests']
                or type(row) is not list or len(row) > MAX_CARDS-1
                or any(type(j) is not int or j == i or not 0 <= j < len(plan['cards']) for j in row)
                or sorted(set(row)) != row
                or card['depends_on'] != [f'card-{j+1}' for j in row]):
            raise bad()
        paths.append(card['path'])
        graph.append(tuple(row))
    if paths != sorted(paths) or len({_write_key(path) for path in paths}) != len(paths):
        raise bad()
    static_graph=tuple(graph)
    if v2:
        static=plan['static_graph']
        if (type(static) is not list or len(static)!=len(paths)
                or any(type(row) is not list or any(type(j) is not int or j==i or not 0<=j<len(paths) for j in row)
                       or sorted(set(row))!=row for i,row in enumerate(static))):
            raise bad()
        try:declarations=_declared(paths,plan['declared_dependencies'])
        except ValueError as exc:raise bad() from exc
        static_graph=tuple(tuple(row) for row in static)
        if declarations!=plan['declared_dependencies'] or tuple(graph)!=_union_graph(paths,static_graph,declarations):
            raise bad()
    unknown = plan['unknowns']
    if (any(type(x) is not str for x in unknown)
            or unknown[:len(_UNKNOWN)] != list(_UNKNOWN)
            or unknown[len(_UNKNOWN):] != [x for x in _UNKNOWN_EXTRA if x in unknown]
            or len(set(unknown)) != len(unknown)):
        raise bad()
    conflicts = plan['conflicts']
    if len(conflicts) > 2*MAX_CARDS+4:
        raise bad()
    for conflict in conflicts:
        if (type(conflict) is not dict or set(conflict) != {'code', 'paths'}
                or conflict['code'] not in _CONFLICTS
                or type(conflict['paths']) is not list or not conflict['paths']
                or any(type(p) is not str or p not in paths for p in conflict['paths'])
                or conflict['paths'] != sorted(set(conflict['paths']))):
            raise bad()
    _, pending = _waves(graph)
    cycle_code='STATIC_DEPENDENCY_CYCLE' if _waves(static_graph)[1] else 'DECLARED_DEPENDENCY_CYCLE'
    cycle_records=[c for c in conflicts if c['code'] in ('STATIC_DEPENDENCY_CYCLE','DECLARED_DEPENDENCY_CYCLE')]
    expected_cycle=[{'code':cycle_code,'paths':[paths[i] for i in sorted(pending)]}] if pending else []
    if (plan['worker_capacity'] > _max_capacity(graph)
            or (plan['status'] == 'BLOCKED') != bool(conflicts)
            or cycle_records!=expected_cycle):
        raise bad()
    body = {key: value for key, value in plan.items() if key != 'preview_sha256'}
    raw = canonical(body)
    if len(raw) > MAX_PREVIEW_BYTES or not hmac.compare_digest(plan['preview_sha256'], digest(raw)):
        raise bad()
    if require_ready and plan['status'] != 'READY_FOR_APPROVAL':
        raise ValueError('DYNAMIC_GRAPH_BLOCKED')
    return tuple(graph)


def validate_current(plan, project):
    """Recompute immutable source, scope and static dependencies against a fresh project."""
    graph = validate_graph(plan)
    paths = [c['path'] for c in plan['cards']]
    _check_normalized_paths(project)
    static_graph=_dependencies(project,paths)
    v2=plan['schema']==SCHEMA_V2
    effective=_union_graph(paths,static_graph,plan['declared_dependencies']) if v2 else static_graph
    if (v2 and plan['static_graph']!=[list(row) for row in static_graph]) or _ambiguous(project,paths):
        raise ValueError('DYNAMIC_STALE_PROJECT')
    if (plan['root'] != str(project.root)
            or not hmac.compare_digest(plan['snapshot_sha256'], project.snapshot_sha256)
            or any(path not in project.files for path in paths)
            or project.coverage.get('omitted_test_python', 0)
            or graph != effective):
        raise ValueError('DYNAMIC_STALE_PROJECT')
    related = _related(project, paths)
    if plan['unknowns'] != _unknowns(project, related):
        raise ValueError('DYNAMIC_STALE_PROJECT')
    for i, card in enumerate(plan['cards']):
        source = project.files[card['path']]
        try:
            file_tools.decode(source)
            ast.parse(source)
            scope = card['scope']
            valid_scope = (scope is not None and
                           project_scope.select(card['path'], source, '',
                                                project_scope.selector(scope)) == scope)
        except (ValueError, SyntaxError, RecursionError):
            raise ValueError('DYNAMIC_STALE_SOURCE') from None
        if (not hmac.compare_digest(card['source_sha256'], digest(source)) or not valid_scope
                or card['related_tests'] != related[i][:MAX_RELATED_TESTS]):
            raise ValueError('DYNAMIC_STALE_SOURCE')
    return graph
