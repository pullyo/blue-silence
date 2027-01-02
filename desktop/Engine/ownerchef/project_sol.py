"""Schedule and verify bounded Codex proposals inside the project copy workflow."""
from contextlib import nullcontext
import json
import re
import unicodedata

from . import codex_sol as sol, project_cake as cake, project_scope
from .agent_runtime import parse_selection
from .mcp_bridge import _decode
from .native_scheduler import BACKEND, NativeScheduler, SchedulerError, Ticket, WorkerBatchError, run_batch
from .real_document import canonical, digest

MAX_SOURCE = project_scope.MAX_WINDOW
MAX_INDEPENDENT_FILES = 3
LEGACY_PARALLEL = 'python-legacy-parallel'
SEQUENTIAL = 'python-sequential'
_SHA = re.compile(r'[0-9a-f]{64}')
_SECRET = re.compile(
    r'-----BEGIN [A-Z ]*PRIVATE KEY-----|\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{16,}'
    r'|github_pat_[A-Za-z0-9_]{16,}|(?:AKIA|ASIA)[A-Z0-9]{16})\b'
    r'|\b(?:password|passwd|api[_-]?key|access[_-]?token|secret)\s*["\']?\s*[:=]\s*["\'][^"\'\r\n]+',
    re.IGNORECASE,
)
NOTICE = ('External transfer to OpenAI via Codex CLI (gpt-6.2-sol, existing ChatGPT login). '
          'Review the exact source and goal below for private data or secrets. A malformed or timed-out '
          'worker can receive the same packet once more. A separate Codex session receives the goal and '
          'exact proposed diff. If contract review was explicitly selected, the reviewer also receives only '
          'the exact signature and docstring prefixes from these already shown scoped worker excerpts. '
          'Type YES to authorize these transfers for this request.')


def consent_lines(packets):
    packets = tuple(packets)
    yield NOTICE
    if len(packets) == MAX_INDEPENDENT_FILES:
        yield ('Three independent files: at most three concurrent worker calls, six total '
               'worker attempts, and one independent review. Copy and test approvals remain separate.')
    for packet in packets:
        # Preserve readable language while rendering invisible controls and
        # directional overrides as literal JSON escapes in the approval preview.
        rendered = json.dumps(_decode(packet), ensure_ascii=False, indent=2)
        escaped = ''.join(
            json.dumps(c, ensure_ascii=True)[1:-1]
            if c != '\n' and (unicodedata.category(c).startswith('C') or c in '\u2028\u2029')
            else c for c in rendered)
        yield from escaped.split('\n')


def _check_packet(data):
    if len(data) > sol.MAX_PACKET:
        raise ValueError('CODEX_INPUT_LIMIT')
    decoded = _decode(data)
    pending = [decoded]
    while pending:
        value = pending.pop()
        if isinstance(value, str):
            _scan(value)
        elif isinstance(value, dict):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    _scan(data.decode())


def _scan(text):
    if _SECRET.search(text):
        raise ValueError('CODEX_POTENTIAL_SECRET')


def worker_packet(path, source, goal, scope=None, *, dependency_context=False, files=None):
    if scope is None and len(source) > MAX_SOURCE:
        scope = project_scope.select(path, source, goal, required=True)
    excerpt = project_scope.window(source, scope) if scope else source
    text = excerpt.decode('utf-8')
    _scan(text)
    packet = {'path': path, 'source': text, 'goal': goal}
    if scope:
        packet['scope'] = scope
    from .project_dependencies import build, context_version, pack_lean
    version=context_version(dependency_context)
    if version is not None:
        packet['dependency_context'] = build(path, source, scope, goal, files or {})
        # Preserve the original privacy and size gate even in packed mode.
        _check_packet(canonical(packet))
        if version=='v2':
            packet['dependency_context']=pack_lean(packet['dependency_context'])
    raw = canonical(packet)
    if version is not None:
        _check_packet(raw)
    return raw


def prepare(project, files, paths, goal, independent, scopes=None, *, dependency_context=False):
    if (not 1 <= len(paths) <= MAX_INDEPENDENT_FILES or len(set(paths)) != len(paths)
        or any(path not in files for path in paths)):
        raise ValueError('Codex Sol requires one or two distinct tracked files, or three independent tracked files')
    if len(paths) == MAX_INDEPENDENT_FILES and independent is not True:
        raise ValueError('CODEX_THREE_FILES_REQUIRE_INDEPENDENCE')
    # A detected edge, including through an indexed intermediary, defers the
    # whole request. Absence of a static edge says nothing about runtime coupling.
    if len(paths) >= 2:
        links = project.links if files is project.files else cake._graph(files)[1]
        for start in paths:
            targets = set(paths) - {start}
            waiting = list(links[start])
            seen = {start}
            while waiting:
                node = waiting.pop()
                if node in targets:
                    raise ValueError('CODEX_DEPENDENCY_DEFERRED: select one file at a time')
                if node not in seen:
                    seen.add(node)
                    waiting.extend(links[node])
    _scan(goal)
    packets = {path: worker_packet(path, files[path], goal, (scopes or {}).get(path), dependency_context=dependency_context, files=files) for path in sorted(paths)}
    for packet in packets.values():
        _check_packet(packet)
    return packets, independent is True and len(paths) >= 2


def _candidate(plan, changes):
    return {'goal': plan['request'], 'source_snapshot_sha256': plan['snapshot_sha256'],
            'repair': plan.get('repair'), 'changes': changes}


def _review_packet(plan, changes):
    candidate = _candidate(plan, changes)
    tag = digest(canonical(candidate))
    diff = [{key: change[key] for key in ('path', 'before', 'after', 'scope') if key in change} for change in changes]
    body = {'goal': plan['request'], 'changes': diff, 'candidate_sha256': tag}
    if 'review_contracts' in plan:
        body['contracts'] = plan['review_contracts']
    packet = canonical(body)
    return packet, tag


def _hash(value):
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _receipt_ok(receipt, input_hash, *, complete):
    return sol.receipt_ok(receipt, input_hash, complete=complete)


def _attempt(send, role, packet):
    try:
        message, receipt = send(role, packet)
    except sol.Failure as exc:
        return None, exc.receipt, str(exc), exc.retryable
    if (not _receipt_ok(receipt, digest(packet), complete=True)
        or not isinstance(message, str) or digest(message.encode()) != receipt['output_sha256']):
        return None, None, 'CODEX_RECEIPT_MISMATCH', False
    return message, receipt, None, False


def _worker(send, path, packet, files):
    from .project_work import _change
    message, receipt, reason, retryable = _attempt(send, 'worker', packet)
    change = None
    if reason is None:
        try:
            selected = parse_selection(message)
        except (ValueError, RecursionError):
            reason, retryable = 'CODEX_MALFORMED_PROPOSAL', True
        else:
            if 'clarify' in selected:
                reason = 'CODEX_CLARIFICATION_REQUIRED'
            elif len(selected['calls']) != 1:
                reason = 'CODEX_ONE_REPLACEMENT_REQUIRED'
            else:
                call = selected['calls'][0]
                args = call['arguments']
                if call['tool'] != 'project.replace' or args.get('path') != path:
                    reason = 'CODEX_SCOPE_DENIED'
                else:
                    try:
                        change = _change(files, args, _decode(packet).get('scope'))
                    except (ValueError, RecursionError):
                        reason, retryable = 'CODEX_INVALID_REPLACEMENT', True
                    else:
                        if _SECRET.search(change['after']):
                            change, reason = None, 'CODEX_POTENTIAL_SECRET'
    return change, {'reason': reason, 'receipt': receipt}, retryable


def _overlap(receipts):
    # Time during which every selected worker was active; for two this is
    # exactly the historic overlap definition.
    if not 2 <= len(receipts) <= MAX_INDEPENDENT_FILES or any(r is None for r in receipts):
        return 0
    return max(0, min(r['ended_ns'] for r in receipts) - max(r['started_ns'] for r in receipts))


def _completion(change, retry):
    if change is not None:
        return 'S'
    return 'R' if retry else 'F'


def _collect_workers(proof, worker, parallel, scheduler, ensure_current, cancel):
    paths = [card['path'] for card in proof['cards']]

    def dispatch(scheduler):
        try:
            if scheduler is None:
                return run_batch([Ticket(i,1) for i in range(len(paths))],
                                 lambda index:worker(paths[index]),cancel=cancel)
            return scheduler.run_ready(lambda index: worker(paths[index]), cancel=cancel)
        except WorkerBatchError as exc:
            # Preserve validated receipts from the completed siblings. This
            # remains a fatal batch: execute() blocks the entire proposal.
            for ticket, (_, attempt, _) in exc.results.items():
                proof['cards'][ticket.index]['attempts'].append(attempt)
            for ticket in exc.failed:
                proof['cards'][ticket.index]['attempts'].append(
                    {'reason': 'CODEX_SCHEDULER_WORKER_ERROR', 'receipt': None})
            for ticket in exc.pending:
                proof['cards'][ticket.index]['attempts'].append(
                    {'reason': 'CODEX_SCHEDULER_WORKER_INCOMPLETE', 'receipt': None})
            raise

    if scheduler is not None:
        proof['scheduler_backend'] = BACKEND
        results = dispatch(scheduler)
        first = {path: results[Ticket(index, 1)] for index, path in enumerate(paths)}
        # Retain every first attempt even if a later selective retry aborts.
        for card in proof['cards']:
            card['attempts'].append(first[card['path']][1])
    elif parallel:
        proof['scheduler_backend'] = LEGACY_PARALLEL
        results = dispatch(None)
        first = {path:results[Ticket(index,1)] for index,path in enumerate(paths)}
        for card in proof['cards']:
            card['attempts'].append(first[card['path']][1])
    else:
        proof['scheduler_backend'] = SEQUENTIAL
        first = {}

    threads = set()
    changes = []
    failure = None
    for index, card in enumerate(proof['cards']):
        path = card['path']
        if failure and not parallel:
            break
        change, attempt, retry = first[path] if parallel else worker(path)
        if not parallel:
            card['attempts'].append(attempt)
        ticket = Ticket(index, 1)
        if retry and not failure:
            try:
                ensure_current()
            except (ValueError, OSError):
                failure = 'CODEX_PROJECT_EVIDENCE_CHANGED'
            else:
                if scheduler is None:
                    change, attempt, retry = worker(path)
                else:
                    scheduler.complete(ticket, 'R')
                    ticket = Ticket(index, 2)
                    change, attempt, retry = dispatch(scheduler)[ticket]
                card['attempts'].append(attempt)
        if scheduler is not None:
            scheduler.complete(ticket, _completion(change, ticket.attempt == 2 and retry))
        for entry in card['attempts']:
            receipt = entry['receipt']
            thread = receipt and receipt.get('thread_id')
            if thread and thread in threads:
                failure = 'CODEX_THREAD_REUSED'
            if thread:
                threads.add(thread)
        if change is None:
            failure = failure or attempt['reason']
        else:
            changes.append(change)
    if scheduler is not None:
        scheduler.finish()
    return changes, threads, failure


def execute(plan, project, files, packets, parallel, executable, send, ensure_current):
    """Return only all-accepted, independently reviewed changes, or a blocked receipt."""
    proof = {'model': sol.MODEL, 'schedule': 'parallel' if parallel else 'sequential',
             'consent_sha256': digest(canonical([digest(x) for x in packets.values()])),
             'cards': [{'path': path, 'input_sha256': digest(packet), 'attempts': []}
                       for path, packet in packets.items()],
             'review': None, 'overlap_ns': 0, 'accepted_overlap_ns': 0}

    def worker(path):
        return _worker(send, path, packets[path], files)

    def cancel():
        if isinstance(send, sol.CodexTransport):
            send.cancelled.set()

    if send is None:
        try:
            from .model_connections import _configured_cli
            if _configured_cli({"executable":executable},"codex")!="INSTALLED":
                raise sol.Failure("CODEX_EXECUTABLE_UNVERIFIED")
            send = sol.CodexTransport(executable, source=project.root)
            send.authenticate()
        except (ValueError, OSError) as exc:
            return [], proof, str(exc) if isinstance(exc, sol.Failure) else 'CODEX_CLI_UNAVAILABLE'
    ensure_current()
    scheduler = None
    try:
        if parallel:
            scheduler = NativeScheduler.local([() for _ in packets], len(packets))
        with scheduler if scheduler is not None else nullcontext():
            changes, threads, failure = _collect_workers(proof, worker, parallel, scheduler,
                                                         ensure_current, cancel)
    except SchedulerError as exc:
        failure = str(exc)
    except KeyboardInterrupt:
        if scheduler is not None:
            cancel()
        raise
    cards = [card for card in proof['cards'] if card['attempts']]
    proof['overlap_ns'] = _overlap([c['attempts'][0]['receipt'] for c in cards])
    if failure:
        return [], proof, failure

    proof['accepted_overlap_ns'] = _overlap([c['attempts'][-1]['receipt'] for c in cards])
    if plan.get('verification_first') == 'v1':
        from .project_preflight import analyze
        proof['preflight'] = []
        for change in changes:
            path = change['path']
            candidate, _ = project_scope.expected(path, files[path], change, change['scope'])
            preflight = analyze(files[path], candidate)
            proof['preflight'].append({'path':path, **preflight})
            if preflight['new_unbound']:
                if 'risk_review' in plan: proof['blocked_candidate']=changes
                return [], proof, 'CODEX_UNRESOLVED_GLOBAL'
            if preflight['uncertain'] or preflight['new_risk_signals']:
                if 'risk_review' in plan: proof['blocked_candidate']=changes
                return [], proof, 'CODEX_PREFLIGHT_REVIEW_REQUIRED'
        try:
            ensure_current()
        except (ValueError, OSError):
            return [], proof, 'CODEX_PROJECT_EVIDENCE_CHANGED'
        return changes, proof, None
    packet, tag = _review_packet(plan, changes)
    try:
        _check_packet(packet)
    except ValueError as exc:
        return [], proof, str(exc)
    try:
        ensure_current()
    except (ValueError, OSError):
        return [], proof, 'CODEX_PROJECT_EVIDENCE_CHANGED'
    message, receipt, reason, _ = _attempt(send, 'review', packet)
    proof['review'] = {'receipt': receipt, 'candidate_sha256': tag, 'verdict': None}
    if reason is not None:
        return [], proof, reason
    assert receipt is not None  # _attempt validates the receipt before returning success.
    if receipt['thread_id'] in threads:
        return [], proof, 'CODEX_THREAD_REUSED'
    try:
        verdict = _decode(message)
    except (ValueError, RecursionError):
        return [], proof, 'CODEX_MALFORMED_REVIEW'
    if type(verdict) is not dict or verdict.get('verdict') not in ('PASS', 'FAIL'):
        return [], proof, 'CODEX_MALFORMED_REVIEW'
    fields = {'candidate_sha256', 'verdict'}
    # Legacy FAIL remains blocked; newer reviewers may add only a fixed code.
    if verdict['verdict'] == 'FAIL' and set(verdict) in (fields | {'reason_code'},
                                                        fields | {'reason_code', 'affected_path'}):
        if (type(verdict['reason_code']) is not str
            or verdict['reason_code'] not in ('LOGIC_ERROR', 'REQUIREMENT_MISMATCH', 'SCOPE_CONFLICT',
                                             'MISSING_CONTEXT', 'REGRESSION_RISK', 'SAFETY_RISK', 'OTHER')
            or (verdict.get('affected_path') is not None
                and (type(verdict['affected_path']) is not str or verdict['affected_path'] not in packets))):
            return [], proof, 'CODEX_MALFORMED_REVIEW'
    elif set(verdict) != fields:
        return [], proof, 'CODEX_MALFORMED_REVIEW'
    if verdict['candidate_sha256'] != tag:
        return [], proof, 'CODEX_REVIEW_BINDING_MISMATCH'
    proof['review']['verdict'] = verdict['verdict']
    if verdict['verdict'] == 'FAIL':
        proof['review']['reason_code'] = verdict.get('reason_code', 'UNSPECIFIED')
        if 'affected_path' in verdict:
            proof['review']['affected_path'] = verdict['affected_path']
        return [], proof, 'CODEX_REVIEW_REJECTED'
    try:
        ensure_current()
    except (ValueError, OSError):
        return [], proof, 'CODEX_PROJECT_EVIDENCE_CHANGED'
    return changes, proof, None


def verify(plan):
    """Revalidate the sealed successful receipts and their exact review binding."""
    proof = plan['codex_sol']
    cards = proof['cards']
    if 'review_contracts' in plan:
        from .project_review_contracts import verify_shape
        verify_shape(plan['review_contracts'], cards)
    threads = [receipt['thread_id'] for card in cards for attempt in card['attempts']
               if (receipt := attempt['receipt']) and receipt['thread_id']]
    review = proof['review']
    packet, tag = _review_packet(plan, plan['changes'])
    verification_first = plan.get('verification_first') == 'v1'
    if verification_first:
        checks=proof.get('preflight')
        if (review is not None or len(cards)!=1 or proof['schedule']!='sequential' or 'review_contracts' in plan
                or plan.get('dependency_context_version') not in ('v1','v2') or not isinstance(checks,list) or len(checks)!=1
                or checks[0].get('path')!=cards[0]['path'] or checks[0].get('source_sha256')!=plan['changes'][0]['source_sha256']
                or checks[0].get('candidate_sha256')!=plan['changes'][0]['output_sha256']
                or checks[0].get('new_unbound')!=[] or checks[0].get('uncertain') is not False or checks[0].get('new_risk_signals')!=[]):
            raise ValueError('CODEX_PREFLIGHT_BINDING')
    elif 'verification_first' in plan or 'preflight' in proof:
        raise ValueError('CODEX_PREFLIGHT_BINDING')
    backends = (BACKEND, LEGACY_PARALLEL) if proof['schedule'] == 'parallel' else (SEQUENTIAL,)
    if (proof['model'] != sol.MODEL or proof['schedule'] not in {'parallel', 'sequential'}
        or 'scheduler_backend' in proof and proof['scheduler_backend'] not in backends
        or not 1 <= len(cards) <= MAX_INDEPENDENT_FILES
        or proof['schedule'] == 'parallel' and len(cards) < 2
        or len(cards) == MAX_INDEPENDENT_FILES and (
            proof['schedule'] != 'parallel' or proof.get('scheduler_backend') not in (BACKEND, LEGACY_PARALLEL)
            or 'review_contracts' in plan or plan.get('repair') is not None)
        or [c['path'] for c in cards] != plan['write_scope'] or len(set(plan['write_scope'])) != len(cards)
        or [c['path'] for c in plan['changes']] != plan['write_scope']
        or proof['consent_sha256'] != digest(canonical([c['input_sha256'] for c in cards]))
        or any(not 1 <= len(c['attempts']) <= 2 or c['attempts'][-1]['reason'] is not None
               or not _receipt_ok(c['attempts'][-1]['receipt'], c['input_sha256'], complete=True)
               or any(a['reason'] is None or a['receipt'] is not None
                      and not _receipt_ok(a['receipt'], c['input_sha256'], complete=False)
                      for a in c['attempts'][:-1]) for c in cards)
        or not verification_first and (review['candidate_sha256'] != tag or review['verdict'] != 'PASS' or 'reason_code' in review or 'affected_path' in review
        or not _receipt_ok(review['receipt'], digest(packet), complete=True))
        or (proof['schedule'] == 'sequential' and proof['overlap_ns'] != 0)
        or proof['overlap_ns'] != _overlap([c['attempts'][0]['receipt'] for c in cards])
        or proof['accepted_overlap_ns'] != _overlap([c['attempts'][-1]['receipt'] for c in cards])
        or not verification_first and (review['receipt']['started_ns'] < max(c['attempts'][-1]['receipt']['ended_ns'] for c in cards)
        or len(set(threads + [review['receipt']['thread_id']])) != len(threads) + 1)
        or verification_first and len(set(threads)) != len(threads)):
        raise ValueError('CODEX_RECEIPT_MISMATCH')
