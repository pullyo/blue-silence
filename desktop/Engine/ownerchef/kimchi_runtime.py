"""Durable, advisory-only Kimchi Master integration for the fixed fixture lane.

Existing attempts/checks are the journal; only controller-validated, committed
checks can become candidates. No model-provided text, policy changes or tools.
"""
import json
import time
from pathlib import Path

from . import kimchi, workspace
from .contracts import BASE, canonical, digest, identifier

SCHEMA = """
CREATE TABLE IF NOT EXISTS kimchi_memories (
 memory_id TEXT NOT NULL, version INTEGER NOT NULL, scope_digest TEXT NOT NULL,
 source_check INTEGER NOT NULL REFERENCES checks(seq), status TEXT NOT NULL,
 approved_at INTEGER, expires_at INTEGER, PRIMARY KEY(memory_id,version)
);
CREATE TABLE IF NOT EXISTS kimchi_reviews (
 seq INTEGER PRIMARY KEY, memory_id TEXT NOT NULL, version INTEGER NOT NULL,
 decision TEXT NOT NULL, reason TEXT NOT NULL, at INTEGER NOT NULL,
 FOREIGN KEY(memory_id,version) REFERENCES kimchi_memories(memory_id,version)
);
CREATE TABLE IF NOT EXISTS kimchi_reuses (
 memory_id TEXT NOT NULL, version INTEGER NOT NULL, job TEXT NOT NULL REFERENCES jobs(id),
 attempt_seq INTEGER NOT NULL REFERENCES attempts(seq), recall_sha256 TEXT NOT NULL,
 check_seq INTEGER REFERENCES checks(seq), outcome TEXT,
 PRIMARY KEY(memory_id,version,attempt_seq),
 FOREIGN KEY(memory_id,version) REFERENCES kimchi_memories(memory_id,version)
);
"""
CLAIM_KEY = 'fixture.ready-evidence'
CLAIM = '합성 검수 영수증과 스냅샷의 일치를 확인한 기록.'
ACTIVE = ('ACTIVE_CANDIDATE', 'MATURE_ADVISORY')
MAX_AGE = 30 * 24 * 3600


def scope_digest(spec):
    # Job identity changes between uses; the actual contract, baseline and
    # trusted fixture/approval implementation must remain identical.
    here = Path(__file__).parent
    policy = {name: digest((here / name).read_bytes().hex()) for name in
              ('contracts.py', 'verifier.py', 'worker.py', 'approval_gate.py', 'controller.py')}
    return digest({'contract': {k: v for k,v in spec.items() if k != 'id'},
                   'base': BASE, 'policy': policy, 'memory_schema': 'kimchi-runtime/v1'})


def _source(db, root, seq, scope):
    check = db.execute('SELECT * FROM checks WHERE seq=?', (seq,)).fetchone()
    if check is None:
        raise ValueError('missing verification evidence')
    job = db.execute('SELECT * FROM jobs WHERE id=?', (check['job'],)).fetchone()
    blob = db.execute('SELECT tree FROM snapshots WHERE hash=?', (check['snapshot_hash'],)).fetchone()
    if not job or not blob or job['status'] != 'VERIFIED' or job['snapshot_hash'] != check['snapshot_hash']:
        raise ValueError('source is no longer verified')
    identifier(job['id'])
    spec, tree, receipt = json.loads(job['spec']), json.loads(blob['tree']), json.loads(check['receipt'])
    if (digest(spec) != job['spec_hash'] or spec['id'] != job['id'] or scope_digest(spec) != scope
            or digest(tree) != check['snapshot_hash'] or job['verification'] != canonical(receipt)
            or digest(workspace.scan(root / ('result-' + job['id'] + '-' + check['snapshot_hash']))) != check['snapshot_hash']):
        raise ValueError('memory evidence changed')
    # Same authoritative, read-only gate as status/handoff; it includes all
    # attempt receipt seals and consumed exact-call bindings. Import locally
    # because Controller imports this module during initialization.
    from .controller import Controller
    if Controller(db,root).verified_receipt(job,tree)!=receipt:
        raise ValueError('memory evidence did not pass')
    return check


def _valid(db, root, item):
    try:
        _source(db, root, item['source_check'], item['scope_digest'])
        return True
    except (ValueError, OSError, KeyError, TypeError, UnicodeError):
        return False


def _latest(db, scope=None):
    sql = ('SELECT m.* FROM kimchi_memories m WHERE version=(SELECT MAX(version) FROM kimchi_memories '
           'WHERE memory_id=m.memory_id)')
    return db.execute(sql + (' AND m.scope_digest=?' if scope is not None else '') + ' ORDER BY memory_id',
                      (scope,) if scope is not None else ()).fetchall()


def _note(db, item, decision, reason, now):
    db.execute('INSERT INTO kimchi_reviews(memory_id,version,decision,reason,at) VALUES(?,?,?,?,?)',
               (item['memory_id'], item['version'], decision, reason, now))


def _status(db, item, state, reason, now):
    db.execute('UPDATE kimchi_memories SET status=?,approved_at=NULL,expires_at=NULL WHERE memory_id=? AND version=?',
               (state, item['memory_id'], item['version']))
    _note(db, item, state, reason, now)


def _approved(item, now):
    return (item['status'] in ACTIVE and item['approved_at'] is not None and item['expires_at'] is not None
            and item['approved_at'] <= now < item['expires_at'])


def _successes(db, root, item):
    valid_jobs = set()
    for row in db.execute("SELECT DISTINCT job,check_seq FROM kimchi_reuses WHERE memory_id=? AND version=? AND outcome='PASS'",
                          (item['memory_id'], item['version'])):
        try:
            check = _source(db, root, row['check_seq'], item['scope_digest'])
            if check['job'] == row['job']:
                valid_jobs.add(row['job'])
        except (ValueError, OSError, KeyError, TypeError, UnicodeError):
            continue
    return len(valid_jobs)


def record_check(db, root, row, check_seq, receipt):
    """Inside the same transaction as the controller's independently checked receipt."""
    now = int(time.time())
    scope = scope_digest(json.loads(row['spec']))
    for item in _latest(db, scope):
        pending = db.execute('SELECT 1 FROM kimchi_reuses WHERE memory_id=? AND version=? AND job=? AND outcome IS NULL',
                             (item['memory_id'], item['version'], row['id'])).fetchone()
        if not pending:
            continue
        outcome = 'FAIL' if receipt['exit_code'] else 'PASS' if _approved(item, now) and _valid(db, root, item) else 'UNKNOWN'
        db.execute('UPDATE kimchi_reuses SET check_seq=?,outcome=? WHERE memory_id=? AND version=? AND job=? AND outcome IS NULL',
                   (check_seq,outcome,item['memory_id'],item['version'],row['id']))
        if outcome == 'FAIL' and item['status'] in ACTIVE:
            _status(db, item, 'NEEDS_RECHECK', 'REUSE_FAILED', now)
    if receipt['exit_code']:
        return
    memory_id = scope[:32]
    if db.execute('SELECT 1 FROM kimchi_memories WHERE memory_id=?', (memory_id,)).fetchone():
        return
    # Bind the existing pure lifecycle rule to the actual check, not a supplied claim.
    check = _source(db, root, check_seq, scope)
    lifecycle = kimchi.Kimchi()
    ref = 'check-' + str(check_seq)
    lifecycle.record_event(kimchi.Event(row['id'], ref, 'VERIFY', scope, 'PASS', check['snapshot_hash'], receipt['snapshot_hash']))
    decision = lifecycle.review_candidate(memory_id, 1, scope, CLAIM_KEY, [ref])
    if decision.decision != 'KEEP':
        return
    db.execute('INSERT INTO kimchi_memories(memory_id,version,scope_digest,source_check,status) VALUES(?,?,?,?,?)',
               (memory_id,1,scope,check_seq,'ACTIVE_CANDIDATE'))
    _note(db, {'memory_id':memory_id,'version':1}, decision.decision, decision.reason, now)


def recall(db, root, row):
    """Only approved, independently revalidated bounded advisory data."""
    scope = scope_digest(json.loads(row['spec']))
    now = int(time.time())
    items = []
    for item in _latest(db, scope):
        if item['status'] not in ACTIVE:
            continue
        if not _valid(db, root, item):
            _status(db, item, 'NEEDS_RECHECK', 'EVIDENCE_CHANGED', now)
            continue
        if not _approved(item, now):
            if item['expires_at'] is not None and now >= item['expires_at']:
                _status(db, item, 'NEEDS_RECHECK', 'EXPIRED', now)
            continue
        check = db.execute('SELECT job FROM checks WHERE seq=?', (item['source_check'],)).fetchone()
        if check['job'] == row['id']:
            continue
        items.append({'memory_id':item['memory_id'], 'version':item['version'], 'scope_digest':scope,
                      'claim':CLAIM, 'evidence_ref':'check-' + str(item['source_check'])})
    pack = {'trust':'untrusted_advisory', 'execution_authority':False, 'items':items[:3], 'omitted':max(0,len(items)-3)}
    while len(canonical(pack).encode('utf-8')) > 2048 and pack['items']:
        pack['items'].pop(); pack['omitted'] += 1
    return pack if pack['items'] else None


def record_use(db, job, seq, pack):
    for item in pack['items']:
        db.execute('INSERT OR IGNORE INTO kimchi_reuses(memory_id,version,job,attempt_seq,recall_sha256) VALUES(?,?,?,?,?)',
                   (item['memory_id'],item['version'],job,seq,digest(pack)))


def report(db, root):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='kimchi_memories'").fetchone():
        return {'items':[], 'execution_authority':False}
    now = int(time.time())
    items = []
    for item in _latest(db):
        valid = _valid(db, root, item)
        effective = item['status']
        if effective in ACTIVE and (not valid or item['expires_at'] is not None and now >= item['expires_at']):
            effective = 'NEEDS_RECHECK'
        history = [dict(r) for r in db.execute('SELECT version,decision,reason,at FROM kimchi_reviews WHERE memory_id=? ORDER BY seq',
                                              (item['memory_id'],))]
        items.append({'memory_id':item['memory_id'],'version':item['version'],'scope_digest':item['scope_digest'],
                      'source_check':item['source_check'],'claim':CLAIM,'decision':'KEEP','status':effective,
                      'approved':valid and _approved(item,now),'expires_at':item['expires_at'],
                      'independent_verified_reuses':_successes(db,root,item),'history':history,'execution_authority':False})
    return {'items':items,'execution_authority':False}


def review(db, root, action, memory_id, version, scope, *, source_job=None):
    item = next((m for m in _latest(db) if m['memory_id']==memory_id and m['version']==version and m['scope_digest']==scope),None)
    if item is None:
        raise ValueError('memory version or scope mismatch')
    now = int(time.time())
    if action == 'approve':
        if item['status'] not in ACTIVE or not _valid(db,root,item) or (item['expires_at'] is not None and now >= item['expires_at']):
            raise ValueError('memory requires recheck')
        if not _approved(item,now):
            db.execute('UPDATE kimchi_memories SET approved_at=?,expires_at=? WHERE memory_id=? AND version=?',
                       (now,now+MAX_AGE,memory_id,version))
            _note(db,item,'APPROVED','EXPLICIT_USER_REVIEW',now)
    elif action == 'mature':
        if not _approved(item,now) or not _valid(db,root,item) or _successes(db,root,item)<2:
            raise ValueError('insufficient approved independent reuse')
        if item['status'] != 'MATURE_ADVISORY':
            db.execute("UPDATE kimchi_memories SET status='MATURE_ADVISORY' WHERE memory_id=? AND version=?",(memory_id,version))
            _note(db,item,'MATURE_ADVISORY','EXPLICIT_MATURITY_REVIEW',now)
    elif action == 'revoke':
        if item['status'] in ACTIVE:
            _status(db,item,'NEEDS_RECHECK','REVOKED',now)
    elif action == 'recheck':
        stale = item['status'] == 'NEEDS_RECHECK' or (item['status'] in ACTIVE and
                 (not _valid(db,root,item) or item['expires_at'] is not None and now >= item['expires_at']))
        if not stale:
            raise ValueError('memory is not awaiting recheck')
        identifier(source_job)
        previous = db.execute('SELECT job FROM checks WHERE seq=?', (item['source_check'],)).fetchone()
        if not previous or source_job == previous['job']:
            raise ValueError('recheck requires a different independently verified job')
        fresh = db.execute('SELECT seq FROM checks WHERE job=? ORDER BY seq DESC LIMIT 1', (source_job,)).fetchone()
        if fresh is None:
            raise ValueError('missing new verification evidence')
        _source(db,root,fresh['seq'],scope)
        _status(db,item,'RETIRED','NEW_VERSION',now)
        db.execute('INSERT INTO kimchi_memories(memory_id,version,scope_digest,source_check,status) VALUES(?,?,?,?,?)',
                   (memory_id,version+1,scope,fresh['seq'],'ACTIVE_CANDIDATE'))
        _note(db,{'memory_id':memory_id,'version':version+1},'KEEP','EVIDENCE_BOUND',now)
    elif action == 'retire':
        if item['status'] != 'NEEDS_RECHECK':
            raise ValueError('revoke or recheck first')
        _status(db,item,'RETIRED','EXPLICIT_RETIREMENT',now)
    else:
        raise ValueError('unknown memory action')
    return report(db,root)


def configure(parser):
    sub = parser.add_subparsers(dest='memory_action', required=True)
    sub.add_parser('list', help='read-only evidence and review history')
    for action in ('approve','mature','revoke','retire','recheck'):
        p = sub.add_parser(action)
        p.add_argument('memory_id'); p.add_argument('--version',type=int,required=True); p.add_argument('--scope',required=True)
        if action == 'recheck':
            p.add_argument('--source-job', required=True)


def cli(args):
    from .handoff import read_database
    from .store import connect, locked, state_root
    if args.memory_action == 'list':
        with read_database(args.state) as (db,root):
            return report(db,root)
    root = state_root(args.state,create=False)
    with locked(root), connect(root) as db, db:
        return review(db,root,args.memory_action,args.memory_id,args.version,args.scope,source_job=getattr(args,"source_job",None))
