"""Bounded, opt-in natural-language objective to a proposed mission specification.

The model receives only the objective and existing allowlisted paths/test names,
not file contents. Proposed mappings are structural evidence, not proof of coverage.
"""
import json
import re
from pathlib import Path

from . import codex_sol, next_check, next_mission, project_sol
from .real_document import canonical, digest

ROLE = 'mission_objective'
MAX_INVENTORY = 2000
TEST_NAME = re.compile(r'tests/[A-Za-z0-9_.-]+\.test\.ts')
REQ_ID = re.compile(r'[A-Za-z0-9_-]{1,40}')


def _bounded(value, limit):
    return type(value) is str and bool(value.strip()) and 0 < len(value.encode()) <= limit


def prepare(root, goal, node=None, preflight=None):
    """Inspect local scope and supported verification readiness; never dispatch."""
    if not _bounded(goal, 1500):
        raise ValueError('MISSION_OBJECTIVE_GOAL')
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError('MISSION_OBJECTIVE_ROOT')
    source = next_check.project_fingerprint(root)
    paths = []
    tests = []
    excluded_large = 0
    for p in next_check.staged_paths(root):
        name = p.relative_to(root).as_posix()
        if next_mission.allowed(name):
            if p.stat().st_size > next_mission.MAX_FILE:
                excluded_large += 1
            else:
                paths.append(name)
        if TEST_NAME.fullmatch(name):
            tests.append(name)
        if len(paths) + len(tests) > MAX_INVENTORY:
            raise ValueError('MISSION_OBJECTIVE_INVENTORY_LIMIT')
    if not paths or not tests:
        raise ValueError('MISSION_OBJECTIVE_NO_SUPPORTED_SCOPE')
    next_mission.unique_paths(set(paths) | set(tests))
    ready = (preflight or next_check.preflight)(root, set(tests), node=node)
    if (type(ready) is not dict or ready.get('status') != 'READY'
            or ready.get('source_sha256') != source or ready.get('inventory') != sorted(tests)
            or next_check.project_fingerprint(root) != source):
        raise ValueError('MISSION_OBJECTIVE_PREFLIGHT_CHANGED')
    packet = canonical(dict(goal=goal, paths=sorted(paths), tests=sorted(tests),
                            excluded_large_files=excluded_large))
    # Same strict size/secret gate as actual mission transfers. Never silently omit entries.
    project_sol._check_packet(packet)
    return dict(status='OBJECTIVE_REVIEW_REQUIRED', packet=packet,
                source_sha256=source, preflight=ready,
                limitation='Allowlisted existing files and test paths only. Paths do not establish semantic coverage.')


def _unique_pairs(pairs):
    row = {}
    for key, value in pairs:
        if key in row:
            raise ValueError('MISSION_OBJECTIVE_DUPLICATE_KEY')
        row[key] = value
    return row


def _parse(answer, packet):
    if not _bounded(answer,codex_sol.MAX_MESSAGE):
        raise ValueError('MISSION_OBJECTIVE_RESPONSE_LIMIT')
    try:
        obj = json.loads(answer,object_pairs_hook=_unique_pairs)
    except json.JSONDecodeError as exc:
        raise ValueError('MISSION_OBJECTIVE_RESPONSE') from exc
    if (type(obj) is not dict or obj.keys() != {'requirements','unresolved'}
            or type(obj['requirements']) is not list
            or len(obj['requirements']) > next_mission.MAX_TASKS
            or type(obj['unresolved']) is not list or len(obj['unresolved']) > 32
            or not all(_bounded(note, 500) for note in obj['unresolved'])
            or len(set(obj['unresolved'])) != len(obj['unresolved'])
            or not (obj['requirements'] or obj['unresolved'])):
        raise ValueError('MISSION_OBJECTIVE_RESPONSE')
    supplied = json.loads(packet)
    known_paths, known_tests = set(supplied['paths']), set(supplied['tests'])
    groups = {}
    tasks = []
    requirements = []
    for r in obj['requirements']:
        if (type(r) is not dict or r.keys() != {'id','acceptance','tests','paths','depends_on'}
                or type(r['id']) is not str or not REQ_ID.fullmatch(r['id']) or r['id'] in groups
                or not _bounded(r['acceptance'],1000)
                or type(r['paths']) is not list or not 1 <= len(r['paths']) <= 24
                or not all(type(p) is str and p in known_paths for p in r['paths'])
                or len(set(r['paths'])) != len(r['paths'])
                or type(r['tests']) is not list or not 1 <= len(r['tests']) <= 32
                or not all(type(p) is str and p in known_tests for p in r['tests'])
                or len(set(r['tests'])) != len(r['tests'])
                or type(r['depends_on']) is not list
                or not all(type(k) is str for k in r['depends_on'])
                or len(set(r['depends_on'])) != len(r['depends_on'])):
            raise ValueError('MISSION_OBJECTIVE_INVALID_SCOPE')
        groups[r['id']] = [f"{r['id']}-{i+1}" for i in range(len(r['paths']))]
        requirements.append({k:r[k] for k in ('id','acceptance','tests')})
    for r in obj['requirements']:
        if not set(r['depends_on']) <= groups.keys():
            raise ValueError('MISSION_OBJECTIVE_UNKNOWN_DEPENDENCY')
        deps = [item for key in r['depends_on'] for item in groups[key]]
        for i,path in enumerate(r['paths']):
            tasks.append(dict(id=groups[r['id']][i], requirement=r['id'], path=path,
                              goal=r['acceptance'], anchor=None, depends_on=deps, context=[]))
    if tasks:
        # Reuse actual mission invariants (cycles, conflicting writers, limits).
        next_mission.validate(dict(goal=supplied['goal'],requirements=requirements,tasks=tasks))
    return obj


def draft(root, goal, model, approve, *, node=None, preflight=None):
    """Propose a specification; exactly one approved model call, never edit/execute."""
    prepared = prepare(root,goal,node=node,preflight=preflight)
    packet = prepared['packet']
    input_sha = digest(packet)
    if approve(ROLE,packet) is not True:
        return dict(status='PAUSED', reason='MISSION_OBJECTIVE_TRANSFER_NOT_APPROVED',
                    input_sha256=input_sha)
    # Approval callback may have taken time or altered the project: rebind exact inventory.
    current = prepare(root,goal,node=node,preflight=preflight)
    if current['packet'] != packet or current['preflight'] != prepared['preflight']:
        raise ValueError('MISSION_OBJECTIVE_STALE_SCOPE')
    answer,receipt = model(ROLE,packet)
    if not codex_sol.receipt_ok(receipt,input_sha,message=answer):
        raise ValueError('MISSION_OBJECTIVE_UNBOUND_RECEIPT')
    obj = _parse(answer,packet)
    if next_check.project_fingerprint(Path(root).resolve(strict=True)) != prepared['source_sha256']:
        raise ValueError('MISSION_OBJECTIVE_STALE_SCOPE')
    unresolved = list(obj['unresolved'])
    if json.loads(packet)['excluded_large_files']:
        unresolved.append('Some source files exceeded the supported file bound and require scope review.')
    return dict(status='SPEC_REVIEW_REQUIRED', suggested_spec=dict(goal=goal,requirements=obj['requirements']),
                unresolved=unresolved, input_sha256=input_sha, receipt=receipt,
                source_sha256=prepared['source_sha256'], limitation=prepared['limitation'])
