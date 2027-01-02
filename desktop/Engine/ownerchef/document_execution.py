"""Real, narrowly scoped HWPX tasks. Model proposes; only this controller writes.

The existing synthetic controller remains unchanged. Both controllers share its
state lock and SQLite database; workers receive immutable document bytes, not
paths, tools, database connections or authority to perform external actions.
"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from . import real_document as doc
from .approval_gate import APPROVAL_TTL, approval_matches
from .tool_registry import builtin_registry

EDIT_TOOL = "document.replace"

BATCH_SIZE = 2
MAX_CARDS = 8
SCHEMA = """
CREATE TABLE IF NOT EXISTS document_jobs (
 id TEXT PRIMARY KEY, plan TEXT NOT NULL, status TEXT NOT NULL, reason TEXT,
 approval TEXT NOT NULL, expires_at REAL NOT NULL, consumed_at REAL,
 verification TEXT
);
CREATE TABLE IF NOT EXISTS document_job_skills (
 job TEXT PRIMARY KEY REFERENCES document_jobs(id), metadata TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS document_cards (
 job TEXT NOT NULL REFERENCES document_jobs(id), ordinal INTEGER NOT NULL,
 status TEXT NOT NULL, intent TEXT, receipt TEXT, PRIMARY KEY(job, ordinal)
);
"""


def _json(value):
    return doc.canonical(value).decode('utf-8')


def _card_plan(plan, index):
    change = plan['changes'][index]
    body = {key: value for key, value in plan.items() if key != 'digest'}
    body.update(changes=[change], matches=change['matches'])
    return body | {'digest': doc.digest(doc.canonical(body))}


def _tool_args(change):
    return {"before": change["before"], "after": change["after"]}


def _worker(original, change, binding):
    """One-shot registered tool, permitted only for this exact card."""
    return builtin_registry().invoke(EDIT_TOOL, _tool_args(change), original,
                                     allowed={EDIT_TOOL}, binding=binding)


class DocumentController:
    def __init__(self, db, root, progress=None):
        self.db, self.root = db, root
        self.progress = progress or (lambda kind, payload: None)
        # Schema is initialized by store.connect, under its single-writer lock.

    def _job(self, job_id):
        row = self.db.execute('SELECT * FROM document_jobs WHERE id=?', (job_id,)).fetchone()
        if row is None:
            raise ValueError('unknown document job')
        return row

    def _cards(self, job_id):
        return self.db.execute('SELECT * FROM document_cards WHERE job=? ORDER BY ordinal', (job_id,)).fetchall()

    def _block(self, job_id, reason):
        with self.db:
            self.db.execute("UPDATE document_jobs SET status='BLOCKED', reason=?, verification=NULL WHERE id=?", (reason, job_id))
            self.db.execute("UPDATE document_cards SET status='BLOCKED' WHERE job=? AND status='RUNNING'", (job_id,))
        return self.status(job_id)

    def create(self, plan, *, skill=None):
        if not isinstance(plan, dict) or not 1 <= len(plan.get('changes', [])) <= MAX_CARDS:
            raise ValueError('one to eight document cards are required')
        try:
            source = Path(plan['source'])
            output = Path(plan['output_dir'])
            pairs = [(c['before'], c['after']) for c in plan['changes']]
            if not output.is_dir() or doc.preview(source, pairs, output) != plan:
                raise ValueError('STALE_OBSERVATION')
        except (KeyError, TypeError) as exc:
            raise ValueError('invalid document plan') from exc
        from .skill_registry import Skill
        if skill is not None and not isinstance(skill, Skill):
            raise ValueError("invalid skill")
        metadata = skill.metadata() if skill is not None else None
        job_id = 'doc-' + uuid4().hex
        approval = doc.digest(doc.canonical([job_id, plan['digest'], metadata, uuid4().hex]))
        with self.db:
            self.db.execute('INSERT INTO document_jobs(id,plan,status,approval,expires_at) VALUES(?,?,?,?,?)',
                            (job_id, _json(plan), 'WAITING_APPROVAL', approval, time.time() + APPROVAL_TTL))
            if metadata is not None:
                self.db.execute('INSERT INTO document_job_skills(job,metadata) VALUES(?,?)',(job_id,_json(metadata)))
            self.db.executemany('INSERT INTO document_cards(job,ordinal,status) VALUES(?,?,?)',
                                [(job_id, i, 'QUEUED') for i in range(len(pairs))])
        return self.status(job_id)

    def status(self, job_id, *, _persist_invalid=False):
        row = self._job(job_id)
        verification = json.loads(row['verification']) if row['verification'] else None
        if row['status'] == 'VERIFIED_STRUCTURE':
            try:
                if not verification or doc.digest(doc.source_bytes(Path(verification['document']))) != verification['output_sha256']:
                    raise ValueError('artifact mismatch')
                if json.loads(Path(verification['receipt']).read_text(encoding='utf-8')) != verification:
                    raise ValueError('receipt mismatch')
            except (OSError, ValueError, KeyError, TypeError):
                if _persist_invalid:
                    return self._block(job_id, 'ARTIFACT_MISMATCH')
                row=dict(row) | {'status':'BLOCKED','reason':'ARTIFACT_MISMATCH'}
                verification=None
        plan = json.loads(row['plan'])
        skill_row = self.db.execute('SELECT metadata FROM document_job_skills WHERE job=?',(job_id,)).fetchone()
        return {'id': job_id, 'skill': json.loads(skill_row[0]) if skill_row else None, 'mode': 'REAL_HWPX', 'status': row['status'], 'reason': row['reason'],
                'approval': row['approval'] if row['status'] == 'WAITING_APPROVAL' else None,
                'source_name': Path(plan['source']).name,
                'consumed': row['consumed_at'] is not None, 'source_sha256': plan['source_sha256'],
                'plan_digest': plan['digest'], 'verification': verification,
                'os_sandbox_verified': False, 'execution_authority': False,
                'cards': [{'id': 'edit-' + str(c['ordinal'] + 1), 'status': c['status'],
                           'change': plan['changes'][c['ordinal']], 'tool': EDIT_TOOL,
                           'intent': json.loads(c['intent']) if c['intent'] else None,
                           'receipt': json.loads(c['receipt']) if c['receipt'] else None}
                          for c in self._cards(job_id)]}

    def _view(self, job_id, phase):
        # Render-only snapshot after durable transitions; never send approval secrets.
        data = self.status(job_id)
        data.pop("approval", None)
        data["cards"] = [{key: value for key, value in c.items() if key != "intent"}
                         for c in data["cards"]]
        self.progress("document_state", (phase, data))

    def run(self, job_id, approval, *, one_batch=False):
        row = self._job(job_id)
        if (row['status'] != 'WAITING_APPROVAL' or row['consumed_at'] is not None or
                not approval_matches(approval,row['approval']) or time.time() >= row['expires_at']):
            raise ValueError('approval missing, expired, mismatched or already consumed')
        return self._execute(job_id, first=True, one_batch=one_batch)

    def cancel(self, job_id):
        row = self._job(job_id)
        if row["status"] not in {"WAITING_APPROVAL", "PAUSED"}:
            raise ValueError("only pending or safely paused document jobs can be cancelled")
        with self.db:
            self.db.execute("UPDATE document_jobs SET status='CANCELLED',reason='USER_CANCELLED' WHERE id=?", (job_id,))
            self.db.execute("UPDATE document_cards SET status='CANCELLED' WHERE job=? AND status='QUEUED'", (job_id,))
        return self.status(job_id)

    def resume(self, job_id, *, one_batch=False):
        row = self._job(job_id)
        if row['status'] in {'RUNNING', 'VERIFYING'}:
            return self._block(job_id, 'UNRECEIPTED_EXECUTION')
        if row['status'] != 'PAUSED' or row['consumed_at'] is None:
            raise ValueError('only an approved, safely paused job can resume')
        return self._execute(job_id, first=False, one_batch=one_batch)

    def _execute(self, job_id, *, first, one_batch):
        row = self._job(job_id)
        plan = json.loads(row['plan'])
        source, output = Path(plan['source']), Path(plan['output_dir'])
        pairs = [(c['before'], c['after']) for c in plan['changes']]
        try:
            original = doc.source_bytes(source)
            if doc.digest(original) != plan['source_sha256'] or doc.preview(source, pairs, output) != plan:
                return self._block(job_id, 'STALE_OBSERVATION')
        except (ValueError, OSError):
            return self._block(job_id, 'STALE_OBSERVATION')
        self.progress('plan', ([{'id': 'edit-' + str(i+1), 'goal': 'HWPX text edit'} for i in range(len(pairs))], {'edit-' + str(c['ordinal']+1) for c in self._cards(job_id) if c['status']=='VERIFIED'}))
        self._view(job_id, 'PLAN')
        first_batch = first
        try:
            while True:
                cards = self._cards(job_id)
                if any(c['status'] not in {'QUEUED', 'VERIFIED'} for c in cards):
                    return self._block(job_id, 'UNRECEIPTED_EXECUTION')
                pending = [c['ordinal'] for c in cards if c['status'] == 'QUEUED'][:BATCH_SIZE]
                if not pending:
                    break
                if doc.source_bytes(source) != original:
                    return self._block(job_id, 'STALE_OBSERVATION')
                bindings = {i: builtin_registry().bind(EDIT_TOOL, _tool_args(plan["changes"][i]), original) for i in pending}
                with self.db:
                    if first_batch:
                        if time.time() >= row["expires_at"]:
                            return self._block(job_id, "APPROVAL_EXPIRED")
                        self.db.execute('UPDATE document_jobs SET consumed_at=? WHERE id=?', (time.time(), job_id))
                        first_batch = False
                    self.db.execute("UPDATE document_jobs SET status='RUNNING' WHERE id=?", (job_id,))
                    for i in pending:
                        intent = {'observation_id': uuid4().hex, 'base_state_hash': plan['source_sha256'],
                                  'approval_id': row['approval'], 'args_sha256': _card_plan(plan, i)['digest'],
                                  'tool': EDIT_TOOL, 'tool_call_sha256': bindings[i]}
                        self.db.execute("UPDATE document_cards SET status='RUNNING',intent=? WHERE job=? AND ordinal=?", (_json(intent),job_id,i))
                self.progress('batch', ['edit-' + str(i+1) for i in pending])
                self._view(job_id, 'RUNNING')
                with ThreadPoolExecutor(max_workers=BATCH_SIZE) as pool:
                    futures = {i:pool.submit(_worker, original, plan['changes'][i], bindings[i]) for i in pending}
                    receipts = {}
                    for i in pending:
                        # Independent controller verifies bytes, not worker assertions.
                        proof = doc.verify(original, futures[i].result(), _card_plan(plan, i))
                        receipts[i] = proof | {'outcome':'VERIFIED', 'change':plan['changes'][i], 'tool':EDIT_TOOL, 'tool_call_sha256':bindings[i]}
                if doc.source_bytes(source) != original:
                    return self._block(job_id, 'STALE_OBSERVATION')
                with self.db:
                    for i in pending:
                        self.db.execute("UPDATE document_cards SET status='VERIFIED',receipt=? WHERE job=? AND ordinal=?", (_json(receipts[i]),job_id,i))
                    self.db.execute("UPDATE document_jobs SET status='PAUSED' WHERE id=?", (job_id,))
                for i in pending:
                    self.progress('card', ('edit-' + str(i+1), 'PROPOSED'))
                self._view(job_id, 'CHECKPOINT')
                if one_batch and any(c['status'] == 'QUEUED' for c in self._cards(job_id)):
                    return self.status(job_id)
            # Rebind every durable receipt to its exact approved card before merge.
            merged = []
            for c in self._cards(job_id):
                i = c['ordinal']
                receipt = json.loads(c['receipt']) if c['receipt'] else {}
                intent = json.loads(c['intent']) if c['intent'] else {}
                card_plan = _card_plan(plan, i)
                if (c['status'] != 'VERIFIED' or receipt.get('outcome') != 'VERIFIED' or
                    receipt.get('plan_digest') != card_plan['digest'] or receipt.get('source_sha256') != plan['source_sha256'] or
                    receipt.get('change') != plan['changes'][i] or intent.get('args_sha256') != card_plan['digest'] or
                    intent.get('tool') != EDIT_TOOL or receipt.get('tool') != EDIT_TOOL or
                    intent.get('tool_call_sha256') != builtin_registry().bind(EDIT_TOOL, _tool_args(plan['changes'][i]), original) or
                    receipt.get('tool_call_sha256') != intent.get('tool_call_sha256') or
                    intent.get('approval_id') != row['approval'] or intent.get('base_state_hash') != plan['source_sha256'] or
                    not intent.get('observation_id') or receipt.get('status') != 'VERIFIED_STRUCTURE' or
                    not isinstance(receipt.get('output_sha256'), str) or len(receipt['output_sha256']) != 64 or
                    receipt.get('verified_matches') != card_plan['matches']):
                    return self._block(job_id, 'INVALID_CARD_RECEIPT')
                merged.append((receipt['change']['before'], receipt['change']['after']))
            with self.db:
                self.db.execute("UPDATE document_jobs SET status='VERIFYING' WHERE id=?", (job_id,))
            self._view(job_id, 'INTEGRATING')
            def phase_changed(phase):
                if phase == "verify":
                    self.progress('verify', None)
                    self._view(job_id, 'VERIFYING')
            evidence = doc.apply(source, merged, output, plan['digest'], phase_changed)
            # Reopen the persisted bytes and independently compare against the original.
            reopened = doc.verify(original, doc.source_bytes(Path(evidence['document'])), plan)
            if any(evidence[key] != value for key, value in reopened.items()):
                return self._block(job_id, 'ARTIFACT_MISMATCH')
            with self.db:
                self.db.execute("UPDATE document_jobs SET status='VERIFIED_STRUCTURE',verification=? WHERE id=?", (_json(evidence),job_id))
            return self.status(job_id)
        except (ValueError, OSError, sqlite3.Error, RuntimeError):
            return self._block(job_id, 'DOCUMENT_EXECUTION_FAILED')


def configure(parser):
    sub = parser.add_subparsers(dest='document_action', required=True)
    plan = sub.add_parser('plan', help='create a real document job, without editing')
    plan.add_argument('source', type=Path)
    plan.add_argument('--output-dir', type=Path, required=True)
    mode = plan.add_mutually_exclusive_group(required=True)
    mode.add_argument('--request')
    plan.add_argument('--skill-file',type=Path,help='optional explicitly selected SKILL.md guidance')
    mode.add_argument('--replace', nargs=2, action='append', metavar=('OLD','NEW'))
    execute = sub.add_parser('run', help='consume the exact one-time job approval')
    execute.add_argument('id')
    execute.add_argument('--approval', required=True)
    execute.add_argument('--one-batch', action='store_true')
    resume = sub.add_parser('resume', help='resume only a safe recorded batch boundary')
    resume.add_argument('id')
    resume.add_argument('--one-batch', action='store_true')
    sub.add_parser('status').add_argument('id')
    sub.add_parser('cancel').add_argument('id')


def cli(args):
    from .store import state_root, locked, connect
    from .visual.loading import LoadingMotion
    job_plan = None
    skill = None
    if args.document_action == 'plan':
        source, output = args.source.expanduser().resolve(), args.output_dir.expanduser().resolve()
        if args.request is not None:
            from .document_advisor import propose
            from .skill_registry import select_skill, load_skill
            skill = load_skill(args.skill_file) if args.skill_file else select_skill("document")
            from .setup_wizard import local_config_for
            job_plan = propose(source, args.request, output, skill=skill,
                               config=local_config_for(args.state,'document'))
        else:
            if args.skill_file:
                raise ValueError("--skill-file requires --request")
            job_plan = doc.preview(source, args.replace, output)
    root = state_root(args.state, create=args.document_action == 'plan')
    motion = LoadingMotion()
    readonly = args.document_action == 'status'
    with locked(root, read_only=readonly), connect(root, read_only=readonly) as db:
        ctl = DocumentController(db, root, progress=motion.event)
        if args.document_action == 'plan':
            return ctl.create(job_plan, skill=skill)
        if args.document_action == 'status':
            return ctl.status(args.id)
        if args.document_action == 'cancel':
            return ctl.cancel(args.id)
        with motion.running('document'):
            if args.document_action == 'run':
                result = ctl.run(args.id, args.approval, one_batch=args.one_batch)
            else:
                result = ctl.resume(args.id, one_batch=args.one_batch)
            motion.finish(result)
            return result
