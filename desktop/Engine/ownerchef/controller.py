"""Single SQLite writer; dependency-ready cards run on disposable Git copies."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
import sqlite3
import subprocess
from pathlib import Path
import time
import uuid

from . import cake, chef, kimchi_runtime, orchestration, quality, verifier, worker, workspace
from .contracts import BASE, Budget, Rejected, canonical, digest, identifier

from .approval_gate import APPROVAL_TTL, action_binding, authorize_action, notify_lease
from .context_filter import filter_output
from .resume_block import block_bytes, build_resume_block
from .store import recent_context_refs, record_context_compaction, search_context
from .search_ledger import SearchLedger

BATCH_SIZE = 2

class Controller:
    def __init__(self, db, root, progress=None, *, run_worker=None, context_demo=False, channel_available=True, action_policy=None,
                 interrupt_requested=None):
        self.context_demo = context_demo
        self.search_ledger = SearchLedger()
        self.channel_available = channel_available
        self.action_policy = action_policy
        self.interrupt_requested = interrupt_requested or (lambda: False)
        self.run_worker = run_worker or worker.run
        self.db, self.root = db, root
        self.progress = progress or (lambda kind, payload: None)

    def job(self, id):
        identifier(id)
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (id,)).fetchone()
        if row is None:
            raise ValueError("unknown job: " + id)
        return row

    def state(self, id, status, reason=None, clear=False):
        self.db.execute("UPDATE jobs SET status=?, reason=?, verification=CASE WHEN ? THEN NULL "
                        "ELSE verification END WHERE id=?", (status, reason, clear, id))

    def search_context_for_card(self, job_id, card_id, turn_id, query, limit=5):
        """Bound local archive queries in the trusted synthetic card/turn scope."""
        identifier(card_id)
        identifier(turn_id)
        row = self.job(job_id)
        spec = json.loads(row["spec"])
        if digest(spec) != row["spec_hash"] or spec["id"] != job_id:
            raise ValueError("search contract does not match the job")
        if card_id not in {card["id"] for card in spec["cards"]}:
            raise ValueError("unknown card")
        return self.search_ledger.run((job_id, turn_id), card_id, search_context,
                                      self.db, job_id, query, limit=limit)

    def attempt_rows(self, id):
        return self.db.execute("SELECT * FROM attempts WHERE job=? ORDER BY seq", (id,)).fetchall()

    def start(self, spec, *, one_batch=False):
        with Path(spec).open("rb") as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError("task spec exceeds 64 KiB")
        spec = chef.plan(json.loads(raw))
        id = spec["id"]
        h = digest(spec)
        existing = self.db.execute("SELECT spec_hash FROM jobs WHERE id=?", (id,)).fetchone()
        if existing is not None:
            if existing["spec_hash"] != h:
                raise ValueError("same job ID has different spec")
            return self.status(id)
        with self.db:
            self.db.execute("INSERT INTO jobs(id,spec,spec_hash,status,tree,done) VALUES(?,?,?,?,?,?)",
                            (id,canonical(spec),h,"QUEUED",canonical(BASE),"[]"))
            self.db.execute("INSERT INTO attempt_receipt_seal_jobs(job,version) VALUES(?,1)",(id,))
        return self.resume(id, one_batch=one_batch)

    def artifact(self, id, h):
        return self.root / ("result-" + id + "-" + h)

    def frozen(self, row):
        h = row["snapshot_hash"]
        blob = self.db.execute("SELECT tree FROM snapshots WHERE hash=?", (h,)).fetchone()
        if blob is None:
            raise Rejected("frozen snapshot missing")
        tree = json.loads(blob["tree"])
        if digest(tree) != h or digest(workspace.scan(self.artifact(row["id"],h))) != h:
            raise Rejected("frozen snapshot does not match the current artifact")
        return tree

    def _require_completed_receipts(self, row, attempts):
        if any(not a["receipt"] for a in attempts):
            raise Rejected("unfinished execution intent; no automatic replay")
        proposed = {a["card"] for a in attempts
                    if json.loads(a["receipt"]).get("outcome") == "PROPOSED"}
        if not set(json.loads(row["done"])).issubset(proposed):
            raise Rejected("completed card lacks execution evidence")
        try:
            verifier.validate_attempt_seals(self.db, row, attempts)
        except ValueError as exc:
            raise Rejected(str(exc)) from exc

    def verified_receipt(self, row, tree):
        """Apply the same recorded-evidence check to status and read-only handoff."""
        self._require_completed_receipts(row, self.attempt_rows(row["id"]))
        spec = json.loads(row["spec"])
        if digest(spec) != row["spec_hash"] or spec["id"] != row["id"]:
            raise Rejected("verification contract does not match the job")
        verifier.validate_action_bindings(self.db, row["id"], spec)
        receipt = json.loads(row["verification"] or "null")
        verifier.validate_receipt(receipt, tree, row["snapshot_hash"])
        recorded = self.db.execute(
            "SELECT 1 FROM checks WHERE job=? AND snapshot_hash=? AND receipt=? LIMIT 1",
            (row["id"], row["snapshot_hash"], row["verification"]),
        ).fetchone()
        if receipt["exit_code"] != 0 or recorded is None:
            raise Rejected("no matching successful verifier receipt")
        expected = verifier.verify(tree, row["snapshot_hash"], spec["cards"])
        if any(receipt.get(k) != v for k, v in expected.items()):
            raise Rejected("stored verifier receipt does not match fixture checks")
        return receipt

    def status(self, id=None, *, _persist_invalid=False):
        if id is None:
            return [self.status(r["id"], _persist_invalid=_persist_invalid) for r in self.db.execute("SELECT id FROM jobs ORDER BY id").fetchall()]
        row = self.job(id)
        if row["status"] in {"READY_TO_VERIFY", "VERIFIED"}:
            try:
                tree = self.frozen(row)
                if row["status"] == "VERIFIED":
                    self.verified_receipt(row, tree)
                else:
                    self._require_completed_receipts(row, self.attempt_rows(id))
            except (ValueError, OSError) as exc:
                if _persist_invalid:
                    with self.db:
                        self.state(id,"BLOCKED",str(exc),clear=True)
                    row = self.job(id)
                else:
                    # An invalid receipt cannot confer effective success, but
                    # a query must not overwrite the recorded state/evidence.
                    row = dict(row) | {"status": "BLOCKED", "reason": str(exc),
                                       "verification": None}
        attempt_log = []
        for a in self.attempt_rows(id):
            receipt = json.loads(a["receipt"]) if a["receipt"] else {"outcome":"NO_RECEIPT"}
            receipt.pop("patch",None)
            intent = json.loads(a["intent"])
            receipt.update({k: intent[k] for k in ("observation_id", "base_state_hash",
                                                    "approval_id", "args_sha256") if k in intent})
            if intent.get("approval_id") is not None:
                grant = self.db.execute("SELECT consumed_at FROM exact_approvals "
                                        "WHERE id=? AND attempt_seq=?", (intent["approval_id"],a["seq"])).fetchone()
                receipt["consumed"] = grant is not None and grant["consumed_at"] is not None
            attempt_log.append(receipt | {"card":a["card"],"attempt":a["n"],"key":a["key"]})
        bookmark = self.build_resume_block(id, row=row, attempt_log=attempt_log)
        h = row["snapshot_hash"]
        wakes = self.db.execute("SELECT calls FROM planner_wakes WHERE job=?", (id,)).fetchone()
        return {"id":id,"status":row["status"],"reason":row["reason"],"snapshot_hash":h,
                "planner_wakes":wakes[0] if wakes else 0,
                "quality":quality.report(self.db, row),
                "resume_block":bookmark, "resume_block_bytes":block_bytes(bookmark),
                "result":str(self.artifact(id,h)) if h else None,
                "total_tokens":sum(a.get("tokens",0) for a in attempt_log),
                "attempts":len(attempt_log),"attempt_log":attempt_log,
                "approvals":[self._approval_summary(a) for a in self.db.execute(
                    "SELECT * FROM exact_approvals WHERE job=? ORDER BY rowid", (id,))],
                "verification":json.loads(row["verification"]) if row["verification"] else None,
                "last_check":json.loads(row["last_check"]) if row["last_check"] else None,
                "os_sandbox_verified":False}

    def build_resume_block(self, id, *, row=None, attempt_log=None):
        if row is None:
            row = self.job(id)
        if attempt_log is None:
            attempt_log = [{"card": a["card"],
                            "outcome": json.loads(a["receipt"])["outcome"] if a["receipt"] else "NO_RECEIPT"}
                           for a in self.attempt_rows(id)]
        refs = recent_context_refs(self.db, id)
        total = (self.db.execute("SELECT count(*) FROM context_entries WHERE job=?", (id,)).fetchone()[0]
                 if refs else 0)
        return build_resume_block(id, row["status"], [c["id"] for c in json.loads(row["spec"])["cards"]],
                                  set(json.loads(row["done"])),
                                  {a["card"]: a["outcome"] for a in attempt_log}, refs,
                                  omitted_refs=max(0, total - len(refs)))

    def inspect(self, id=None):
        if id is None:
            latest = self.db.execute("SELECT id FROM jobs ORDER BY rowid DESC LIMIT 1").fetchone()
            if latest is None:
                return None
            id = latest["id"]
        current = self.status(id)
        row = self.job(id)
        cards = json.loads(row["spec"])["cards"]
        saved = self.db.execute("SELECT tree FROM snapshots WHERE hash=?",
                                (row["snapshot_hash"],)).fetchone()
        # These are frozen changes, not a claim about the current working artifact.
        tree = json.loads(saved["tree"]) if saved is not None else BASE
        changed = sorted(k for k in BASE.keys() | tree.keys() if BASE.get(k) != tree.get(k))
        return current | {"goals": list(dict.fromkeys(c["goal"] for c in cards)),
                          "changed_files": changed}

    @staticmethod
    def _approval_summary(record):
        return {"approval_id":record["id"],"task_id":record["job"],"card_id":record["card"],
                "args_sha256":record["args_sha256"],"observation_id":record["observation_id"],
                "base_state_hash":record["base_state_hash"],"approved":record["approved_at"] is not None,
                "consumed":record["consumed_at"] is not None,"consumed_at":record["consumed_at"]}

    def _approval(self, id, approval_id, *, usable=False):
        identifier(approval_id)
        grant = self.db.execute("SELECT * FROM exact_approvals WHERE id=? AND job=?",
                                (approval_id,id)).fetchone()
        if grant is None:
            raise ValueError("unknown approval for this job")
        if grant["consumed_at"] is not None:
            raise ValueError("approval already consumed")
        if usable and grant["approved_at"] is None:
            raise ValueError("exact call is not approved")
        return grant

    def _feedback(self, row, card):
        check = ({"trust":"untrusted","source":"previous_verifier_output",
                  "data":json.loads(row["last_check"])} if row["last_check"] else None)
        traces = orchestration.Traces(self.db, row["id"])
        excerpts = []
        for card_id in [card["id"], *card["requires"]]:
            matches = traces.search_traces("PROVIDER_UNAVAILABLE", 1, card_id=card_id)
            if matches:
                cut = traces.get_trace_excerpt(matches[0]["trace_id"], (1,2))
                if cut:
                    excerpts.append(cut)
            if len(excerpts) == 2:
                break
        feedback = {"verification": check, "traces": excerpts} if excerpts or check else {}
        # Only controller-generated, explicitly requested synthetic outputs can be linked here.
        if card["requires"]:
            for attempt in reversed(self.attempt_rows(row["id"])):
                if attempt["card"] in card["requires"] and attempt["receipt"]:
                    summary = json.loads(attempt["receipt"]).get("context_output")
                    if summary is not None:
                        feedback |= {"synthetic_output": {"trust": "untrusted", "data": summary}}
                        break
        if card.get("cake_context") is True:
            feedback["cake_scope"] = cake.card_scope(json.loads(row["tree"]), card, row["id"])
        return feedback or None

    @staticmethod
    def _action_args(row, card, attempt, tree, provider, feedback, allowance, call_limit):
        # Absolute execution deadline and disposable Git paths are runner-derived;
        # the approved call pins the duration policy and all data it will see.
        return {"action":"synthetic-worker/v1","task_id":row["id"],"contract_sha256":row["spec_hash"],
                "card":card,"attempt":attempt,"input_tree_sha256":digest(tree),"provider":provider,
                "feedback_sha256":digest(feedback),"token_allowance":allowance,"call_limit":call_limit}

    def _preview_approval(self, id, card_id):
        row = self.job(id)
        identifier(card_id)
        if row["status"] not in {"QUEUED","RUNNING","WAITING_APPROVAL"}:
            raise ValueError("job is not eligible for an approval")
        attempts = self.attempt_rows(id)
        self._require_completed_receipts(row, attempts)
        spec = json.loads(row["spec"])
        if digest(spec) != row["spec_hash"] or spec["id"] != id:
            raise ValueError("approval contract does not match the job")
        matches = {c["id"]:c for c in chef.ready_cards(spec["cards"], set(json.loads(row["done"])))
                   if c.get("requires_approval")}
        if card_id not in matches:
            raise ValueError("approval requires a dependency-ready gated card")
        card = matches[card_id]
        history = [a for a in attempts if a["card"] == card_id]
        attempt, _, _, budget, calls = self._remaining_budget(card, history, time.time())
        routing = orchestration.Providers(self.db,id,spec.get("provider_chain",["mock"]),
                                          spec.get("rotate",False))
        provider = routing.next(advance=False)
        if provider is None:
            raise ValueError("no mock provider available to approve")
        tree = json.loads(row["tree"])
        base_hash = workspace.observation_hash(self.root, id, tree, create=True)
        args = self._action_args(row, card, attempt, tree, provider, self._feedback(row, card), budget, calls)
        return args, base_hash

    def _action_gate(self, args, grant=None, *, reserved_seq=None):
        card = args["card"]
        run_id = args["task_id"]
        proof = None
        if grant is not None:
            lease = self.db.execute("SELECT status,expires_at FROM notification_leases WHERE id=?",
                                    (grant["id"],)).fetchone()
            ownership = (grant["consumed_at"] is None if reserved_seq is None else
                         grant["consumed_at"] is not None and grant["attempt_seq"] == reserved_seq)
            proof = {"binding": action_binding(args["action"], card["allow_files"], run_id),
                     "approved": grant["approved_at"] is not None and ownership
                                 and grant["job"] == run_id and grant["card"] == card["id"]
                                 and grant["arguments"] == canonical(args) and grant["args_sha256"] == digest(args)
                                 and lease is not None and lease["status"] == "DELIVERED",
                     # Execution consumes only the reservation of this exact recorded attempt.
                     "consumed": not ownership, "expires_at": lease["expires_at"] if lease else None}
        policy = {"allow_files": card["allow_files"], "forbid_files": card["forbid_files"],
                  "requires_approval": card.get("requires_approval", False)}
        decision = authorize_action(args["action"], card["allow_files"], run_id, proof, policy)
        if decision["decision"] == "ALLOW" and self.action_policy is not None:
            # An injected policy can only further restrict the built-in contract.
            decision = authorize_action(args["action"], card["allow_files"], run_id, proof, self.action_policy)
        return decision

    def approval_request(self, id, card_id):
        self.db.execute("BEGIN IMMEDIATE")
        with self.db:
            lease = notify_lease(id, self.channel_available, self.job(id)["status"])
            if lease["decision"] == "DENY":
                if lease["reason"] == "NO_CHANNEL" and self.job(id)["status"] in {"QUEUED","RUNNING","WAITING_APPROVAL"}:
                    self.state(id, "BLOCKED", "NO_CHANNEL")
                return lease
            args, base_hash = self._preview_approval(id, card_id)
            token = uuid.uuid4().hex
            obs = uuid.uuid4().hex
            self.db.execute("INSERT INTO exact_approvals(id,job,card,arguments,args_sha256,"
                            "observation_id,base_state_hash) VALUES(?,?,?,?,?,?,?)",
                            (token,id,card_id,canonical(args),digest(args),obs,base_hash))
            self.db.execute("INSERT INTO notification_leases(id,job,status,expires_at) VALUES(?,?,?,?)",
                            (token,id,lease["state"],time.time()+APPROVAL_TTL))
            record = self._approval(id, token)
        return self._approval_summary(record) | {"arguments":args, "notification_lease":lease}

    def approve(self, id, approval_id):
        self.db.execute("BEGIN IMMEDIATE")
        with self.db:
            grant = self._approval(id, approval_id)
            lease = self.db.execute("SELECT status,expires_at FROM notification_leases WHERE id=?",
                                    (approval_id,)).fetchone()
            if lease is None or lease["status"] == "CANCELLED" or lease["expires_at"] <= time.time():
                raise ValueError("approval lease unavailable or expired")
            args, base_hash = self._preview_approval(id, grant["card"])
            if base_hash != grant["base_state_hash"]:
                raise ValueError("STALE_OBSERVATION")
            if grant["arguments"] != canonical(args) or grant["args_sha256"] != digest(args):
                raise ValueError("approved call arguments do not match")
            self.db.execute("UPDATE exact_approvals SET approved_at=coalesce(approved_at,?) WHERE id=?",
                            (time.time(),approval_id))
            self.db.execute("UPDATE notification_leases SET status='DELIVERED' WHERE id=?", (approval_id,))
            record = self._approval(id, approval_id)
        return self._approval_summary(record) | {"arguments":args}

    def _pause_if_requested(self, id):
        # Only the controller writes state, at a committed batch boundary.
        if not self.interrupt_requested():
            return False
        with self.db:
            self.state(id, "PAUSED", "OPERATOR_PAUSED")
        return True

    def resume(self, id, *, one_batch=False, approval_id=None, prefer=None):
        row = self.job(id)
        if approval_id is not None:
            self._approval(id, approval_id, usable=True)
            if row["status"] not in {"QUEUED", "RUNNING", "WAITING_APPROVAL", "PAUSED"}:
                raise ValueError("job is not eligible for this approval")
        if row["status"] not in {"QUEUED", "RUNNING", "WAITING_APPROVAL", "PAUSED"}:
            return self.status(id, _persist_invalid=True)
        try:
            self._require_completed_receipts(row, self.attempt_rows(id))
        except Rejected as exc:
            with self.db:
                self.state(id,"BLOCKED",str(exc),clear=True)
            return self.status(id)
        cards = json.loads(row["spec"])["cards"]
        if prefer is not None:
            identifier(prefer)
            if approval_id is not None:
                raise ValueError("preference and exact approval must be separate")
            eligible = chef.ready_cards(cards, set(json.loads(row["done"])))
            if not any(c["id"] == prefer and not c.get("requires_approval") for c in eligible):
                raise ValueError("preferred card must be pending, dependency-ready and not approval-gated")
        self.progress("plan", (cards, json.loads(row["done"])))
        while True:
            row = self.job(id)
            done = set(json.loads(row["done"]))
            tree = json.loads(row["tree"])
            if self._pause_if_requested(id):
                return self.status(id)
            ready, _ = orchestration.wake(self.db, row, cards, chef.ready_cards)
            if len(done) == len(cards):
                h = digest(tree)
                try:
                    art = self.artifact(id,h)
                    if not art.exists():
                        workspace.materialize(art,tree)
                    if workspace.scan(art) != tree:
                        raise Rejected("existing result differs from snapshot")
                except (Rejected, OSError, UnicodeError) as exc:
                    with self.db:
                        self.state(id,"BLOCKED",str(exc),clear=True)
                    return self.status(id)
                with self.db:
                    self.db.execute("INSERT OR IGNORE INTO snapshots VALUES(?,?)", (h,canonical(tree)))
                    self.db.execute("UPDATE jobs SET snapshot_hash=?,status='READY_TO_VERIFY',reason=NULL "
                                    "WHERE id=?", (h,id))
                return self.status(id)
            if approval_id is not None:
                approval = self._approval(id, approval_id, usable=True)
                ready = [c for c in ready if c["id"] == approval["card"] and c.get("requires_approval")]
                if not ready:
                    raise ValueError("approved card is not dependency-ready")
            elif ready:
                ready = [c for c in ready if not c.get("requires_approval")]
                if not ready:
                    with self.db:
                        if self.channel_available is True:
                            self.state(id,"WAITING_APPROVAL","exact-call approval required")
                        else:
                            self.state(id,"BLOCKED","NO_CHANNEL")
                    return self.status(id)
            if prefer is not None:
                ready = sorted(ready, key=lambda c: c["id"] != prefer)
                prefer = None
            ready = ready[:BATCH_SIZE]
            if not ready:
                with self.db:
                    self.state(id,"BLOCKED","no dependency-ready card")
                return self.status(id)
            if not self.batch(row, ready, tree, done, approval_id=approval_id):
                return self.status(id)
            approval_id = None
            if self._pause_if_requested(id):
                return self.status(id)
            if one_batch and len(done) < len(cards):
                return self.status(id)

    def batch(self, row, ready, tree, done, *, approval_id=None):
        planned, routing = self._prepare_batch(row, ready, tree, approval_id)
        if not planned:
            return False
        id = row["id"]
        traces = orchestration.Traces(self.db, id)
        results = self._execute_batch(row, planned, tree)
        results, issues, conflict = self._check_batch(planned, tree, results)
        return self._commit_batch(row, tree, done, results, issues, conflict, routing, traces, planned)

    @staticmethod
    def _remaining_budget(card, history, now):
        """Read the same remaining bounds for preview, recovery and dispatch."""
        if any(not a["receipt"] for a in history):
            raise Rejected("unfinished execution intent; no automatic replay")
        receipts = [json.loads(a["receipt"]) for a in history]
        attempt = len(history) + 1
        started = json.loads(history[0]["intent"])["start"] if history else now
        deadline = started + card["max_seconds"]
        allowance = card["max_tokens"] - sum(r.get("tokens", 0) for r in receipts)
        calls = 12 - sum(r.get("calls", 0) for r in receipts)
        if attempt > card["max_attempts"] or allowance <= 0 or calls <= 0 or now >= deadline:
            raise Budget("budget exhausted for " + card["id"])
        return attempt, started, deadline, allowance, calls

    def _preflight_repair(self, job_id, cards, invalid):
        """Stop before any replay if a known dependent cannot be retried."""
        previous = self.attempt_rows(job_id)
        now = time.time()
        for card in cards:
            if card["id"] in invalid:
                history = [a for a in previous if a["card"] == card["id"]]
                self._remaining_budget(card, history, now)
        # This is only an early rejection check. Every actual execution still
        # revalidates budgets, scope, observation and any exact-call approval.

    def _prepare_batch(self, row, ready, tree, approval_id=None):
        id = row["id"]
        entries = []
        previous = self.attempt_rows(id)
        now = time.time()
        config = json.loads(row["spec"])
        routing = orchestration.Providers(self.db, id, config.get("provider_chain", ["mock"]),
                                          config.get("rotate", False))
        try:
            base_hash = workspace.observation_hash(self.root, id, tree, create=True)
        except (OSError, ValueError):
            with self.db:
                self.state(id,"BLOCKED","STALE_OBSERVATION",clear=True)
            return [], routing
        approval = self._approval(id, approval_id, usable=True) if approval_id is not None else None
        for c in ready:
            history = [p for p in previous if p["card"] == c["id"]]
            try:
                attempt, started, deadline, allowance, call_limit = self._remaining_budget(c, history, now)
            except (Budget, Rejected) as exc:
                with self.db:
                    self.state(id, "BLOCKED", str(exc))
                return [], routing
            entries.append((c,attempt,{"start":started,"deadline":deadline,"allowance":allowance,
                                       "call_limit":call_limit,"input_hash":digest(tree)}))
        planned = []
        self.db.execute("BEGIN IMMEDIATE")
        with self.db:
            for c,n,intent in entries:
                provider = routing.next()
                if provider is None:
                    break
                intent["provider"] = provider
                intent["feedback"] = self._feedback(row, c)
                # Memory never changes the approved call or Cake's accounting.
                # If the complete context cannot fit, omit the advisory pack.
                if not c.get("requires_approval") and not c.get("cake_context"):
                    recall = kimchi_runtime.recall(self.db, self.root, row)
                    if recall:
                        feedback = (intent["feedback"] or {}) | {"kimchi_recall":recall}
                        try:
                            packer = worker.ContextPacker(c, intent["allowance"], intent["deadline"], feedback, intent["call_limit"])
                            worker._pack_fixture(packer, tree, (c["allow_files"][0], 1, 1))
                        except Budget:
                            pass
                        else:
                            intent["feedback"] = feedback
                args = self._action_args(row, c, n, tree, provider, intent["feedback"],
                                         intent["allowance"], intent["call_limit"])
                intent.update(observation_id=uuid.uuid4().hex, base_state_hash=base_hash,
                              args_sha256=digest(args))
                if c.get("requires_approval"):
                    if approval is None or approval["card"] != c["id"]:
                        raise ValueError("exact-call approval required")
                    if approval["base_state_hash"] != base_hash:
                        self.state(id,"BLOCKED","STALE_OBSERVATION",clear=True)
                        return [], routing
                    if approval["args_sha256"] != digest(args) or approval["arguments"] != canonical(args):
                        raise ValueError("approved call arguments do not match")
                    intent.update(observation_id=approval["observation_id"], approval_id=approval["id"])
                if c.get("requires_approval"):
                    decision = self._action_gate(args, approval)
                    if decision["decision"] != "ALLOW":
                        self.state(id,"BLOCKED",decision["reason"],clear=True)
                        return [], routing
                key = digest([row["spec_hash"],c["id"],n,intent["input_hash"]])
                seq = self.db.execute("INSERT INTO attempts(job,card,n,key,intent) VALUES(?,?,?,?,?)",
                                      (id,c["id"],n,key,canonical(intent))).lastrowid
                if "approval_id" in intent:
                    used = self.db.execute(
                        "UPDATE exact_approvals SET consumed_at=?,attempt_seq=? WHERE id=? "
                        "AND job=? AND card=? AND args_sha256=? AND observation_id=? AND base_state_hash=? "
                        "AND approved_at IS NOT NULL AND consumed_at IS NULL",
                        (time.time(),seq,intent["approval_id"],id,c["id"],intent["args_sha256"],
                         intent["observation_id"],base_hash))
                    if used.rowcount != 1:
                        raise ValueError("approval already consumed or no longer valid")
                orchestration.edge(self.db,id,"goal","card:"+c["id"],"spawns",c["id"])
                orchestration.edge(self.db,id,"card:"+c["id"],f"intent:{seq}","spawns",c["id"])
                planned.append((seq,c,n,intent))
            if not planned:
                self.state(id,"RUNNING","all mock providers cooling down; run resume later")
                return [], routing
            self.state(id,"RUNNING")
        return planned, routing

    def _execute_batch(self, row, planned, tree):
        id = row["id"]
        results = []
        root = self.root / ("work-" + id)
        root.mkdir(mode=0o700, exist_ok=True)
        if root.is_symlink():
            raise Rejected("invalid work directory")
        with ThreadPoolExecutor(max_workers=BATCH_SIZE) as pool:
            pending = []
            # Git metadata is prepared sequentially; only ready worker execution overlaps.
            for seq,c,n,intent in planned:
                try:
                    wt,link = workspace.worktree(root,tree,seq,intent["deadline"])
                    pending.append((seq,c,wt,link,n,intent))
                except (Rejected, Budget, OSError, UnicodeError, ValueError) as exc:
                    results.append((seq,c,{"outcome":"BLOCKED","reason":str(exc),
                                           "tokens":0,"calls":0}))
                except subprocess.CalledProcessError:
                    # An external Git failure has no accepted proposal.
                    results.append((seq,c,{"outcome":"BLOCKED","reason":"synthetic Git command failed",
                                           "tokens":0,"calls":0}))
            try:
                base_hash = workspace.observation_hash(self.root, id, tree)
                stale = any(intent["base_state_hash"] != base_hash for _,_,_,intent in planned)
            except (ValueError, OSError):
                stale = True
            if stale:
                return [(seq,c,{"outcome":"BLOCKED","reason":"STALE_OBSERVATION","tokens":0,"calls":0})
                        for seq,c,_,_ in planned]
            if pending:
                self.progress("batch", [item[1]["id"] for item in pending])
            jobs = {}
            for seq,c,wt,link,n,intent in pending:
                feedback = intent["feedback"]
                args = self._action_args(row, c, n, tree, intent["provider"], feedback,
                                         intent["allowance"], intent["call_limit"])
                try:
                    persisted = self.db.execute("SELECT intent FROM attempts WHERE seq=? AND job=? AND card=?",
                                                (seq,id,c["id"])).fetchone()
                    grant = None
                    if "approval_id" in intent:
                        grant = self.db.execute("SELECT * FROM exact_approvals WHERE id=? AND attempt_seq=? "
                                                "AND observation_id=? AND base_state_hash=?",
                                                (intent["approval_id"],seq,intent["observation_id"],
                                                 intent["base_state_hash"])).fetchone()
                    decision = (self._action_gate(args, grant, reserved_seq=seq) if persisted is not None and
                                persisted["intent"] == canonical(intent) and intent["args_sha256"] == digest(args)
                                else {"decision": "DENY", "reason": "EXECUTION_INTENT_MISMATCH"})
                except (sqlite3.Error, ValueError, TypeError, KeyError):
                    decision = {"decision": "DENY", "reason": "POLICY_UNAVAILABLE"}
                if decision["decision"] != "ALLOW":
                    results.append((seq,c,{"outcome":"BLOCKED","reason":decision["reason"],"tokens":0,"calls":0}))
                    continue
                future = pool.submit(self.run_worker,c,tree,wt,link,intent["allowance"],
                                     intent["deadline"],n,feedback,intent["call_limit"],
                                     provider=intent["provider"])
                jobs[future] = (seq,c)
            for future in as_completed(jobs):
                seq,c = jobs[future]
                result = future.result()
                results.append((seq,c,result))
                outcome = result.get("outcome") if isinstance(result, dict) else None
                if outcome not in ("PROPOSED", "PROVIDER_UNAVAILABLE", "BLOCKED", "REJECTED"):
                    outcome = "REJECTED"
                self.progress("card", (c["id"], outcome))
        results.sort(key=lambda x:x[0])
        return results

    def _check_batch(self, planned, tree, results):
        intents = {seq: (n, intent) for seq, _, n, intent in planned}
        checked = []
        issues = []
        claimed = set()
        conflict = None
        for seq, card, raw in results:
            attempt, intent = intents[seq]
            receipt = self._check_receipt(raw, tree, card, intent, attempt=attempt)
            outcome = receipt["outcome"]
            if outcome == "PROPOSED":
                for path in receipt["patch"]:
                    if path in claimed:
                        conflict = "parallel write conflict: " + path
                    claimed.add(path)
            elif outcome != "PROVIDER_UNAVAILABLE":
                issues.append(receipt)
            checked.append((seq, card, receipt | {"provider": intent["provider"]}))
        return checked, issues, conflict

    @staticmethod
    def _check_receipt(raw, tree, card, intent, *, attempt=1):
        if not isinstance(raw, dict) or any(
                type(raw.get(key)) is not int or not 0 <= raw[key] <= intent[limit]
                for key, limit in (("tokens", "allowance"), ("calls", "call_limit"))):
            return {"outcome": "REJECTED", "reason": "invalid execution budget receipt",
                    "tokens": 0, "calls": 0}
        counters = {"tokens": raw["tokens"], "calls": raw["calls"]}

        def reject(reason):
            return counters | {"outcome": "REJECTED", "reason": reason}

        outcome = raw.get("outcome")
        if outcome == "PROPOSED":
            try:
                if card.get("cake_context") is True:
                    expected = worker.expected_cake_accounting(
                        card, tree, intent["feedback"], attempt, intent["allowance"], intent["call_limit"])
                    if (canonical(raw.get("cake_context")) != canonical(expected)
                            or raw["tokens"] != expected["combined_units"]
                            or raw["calls"] != 3):
                        return reject("invalid Cake context evidence")
                elif "cake_context" in raw:
                    return reject("unexpected Cake context evidence")
                pack = (intent.get("feedback") or {}).get("kimchi_recall")
                if pack:
                    packer = worker.ContextPacker(card, intent["allowance"], time.time()+5, intent["feedback"], intent["call_limit"])
                    worker._pack_fixture(packer, tree, (card["allow_files"][0],1,1))
                    if (raw.get("memory_recall_sha256") != digest(pack) or raw["tokens"] != packer.tokens
                            or raw["calls"] != packer.calls):
                        return reject("invalid memory context receipt")
                elif "memory_recall_sha256" in raw:
                    return reject("unexpected memory context receipt")
                patch = raw.get("patch")
                if (not isinstance(patch, dict) or not all(isinstance(k, str) and
                        isinstance(v, str) and len(v.encode("utf-8")) <= 4096
                        for k, v in patch.items()) or workspace.changes(tree, tree | patch, card) != patch):
                    raise Rejected("invalid proposal diff")
            except (Rejected, Budget, UnicodeError, TypeError, ValueError, KeyError) as exc:
                return reject(str(exc))
            return {k: v for k, v in raw.items() if k != "context_output"}
        if outcome == "PROVIDER_UNAVAILABLE":
            failure = raw.get("failure_kind")
            if failure not in ("failed", "429", "provider_budget") or raw.get("patch"):
                return reject("invalid mock provider failure receipt")
            reason = {"failed": "mock provider failed", "429": "mock rate limit",
                      "provider_budget": "mock provider budget exhausted"}[failure]
            return counters | {"outcome": outcome, "failure_kind": failure, "reason": reason}
        if outcome not in ("BLOCKED", "REJECTED") or not isinstance(raw.get("reason"), str):
            return reject("invalid worker outcome")
        return counters | {"outcome": outcome, "reason": raw["reason"]}

    def _commit_batch(self, row, tree, done, results, issues, conflict, routing, traces, planned):
        id = row["id"]
        self.db.execute("BEGIN IMMEDIATE")
        with self.db:
            try:
                current = self.job(id)
                observed = workspace.observation_hash(self.root, id, tree)
                stale = (current["spec_hash"] != row["spec_hash"] or
                         current["tree"] != row["tree"] or current["done"] != row["done"] or
                         any(intent["base_state_hash"] != observed for _,_,_,intent in planned))
            except (OSError, ValueError):
                stale = True
            if stale:
                results = [(seq,c,{"outcome":"BLOCKED","reason":"STALE_OBSERVATION",
                                  "tokens":r["tokens"],"calls":r["calls"],"provider":r["provider"]})
                           for seq,c,r in results]
                issues = [r for _,_,r in results]
            for seq,c,r in results:
                if (self.context_demo and not stale and not issues and conflict is None
                        and c["id"] == "storage" and r["outcome"] == "PROPOSED"):
                    diagnostic = "".join(f"fixture record {n:04}: synthetic storage step complete\n" for n in range(450))
                    diagnostic += "fixture_demo_marker: synthetic diagnostic finished\n"
                    r["context_output"] = filter_output(self.db, id, c["id"], "mock-worker", diagnostic)
                self.db.execute("UPDATE attempts SET receipt=? WHERE seq=?", (canonical(r),seq))
                attempt = self.db.execute("SELECT * FROM attempts WHERE seq=?", (seq,)).fetchone()
                self.db.execute("INSERT INTO attempt_receipt_seals(seq,job,envelope_sha256) VALUES(?,?,?)",
                                (seq,id,verifier.attempt_receipt_seal(attempt,row["spec_hash"])))
                if isinstance(r.get("context_output"), dict):
                    record_context_compaction(self.db, seq, r["context_output"]["stored_ref"], id, c["id"])
                if r["outcome"] == "PROVIDER_UNAVAILABLE":
                    routing.exclude(r["provider"],r["failure_kind"])
                traces.add(seq,c["id"],r["outcome"],orchestration.trace_reason(r))
            if stale:
                self.state(id,"BLOCKED","STALE_OBSERVATION",clear=True)
            elif issues:
                first = next((r for r in issues if r["outcome"] == "REJECTED"),issues[0])
                self.state(id,first["outcome"],first["reason"],clear=True)
            elif conflict:
                self.state(id,"BLOCKED",conflict,clear=True)
            else:
                for seq,c,r in results:
                    if r["outcome"] != "PROPOSED":
                        continue
                    intent = next(item[3] for item in planned if item[0] == seq)
                    pack = (intent.get("feedback") or {}).get("kimchi_recall")
                    if pack:
                        kimchi_runtime.record_use(self.db, id, seq, pack)
                    for path,value in r["patch"].items():
                        orchestration.fact(self.db,id,c["id"],seq,path,value)
                    tree.update(r["patch"])
                    done.add(c["id"])
                self.db.execute("UPDATE jobs SET tree=?,done=? WHERE id=?",
                                (canonical(tree),canonical(sorted(done)),id))
        if os.environ.get("OWNER_CHEF_FIXTURE_CRASH") == "after-receipt":
            os._exit(86)
        return not stale and not issues and conflict is None

    def _cleanup_verified_attempts(self, id):
        # Only after the independent pass and its receipt have committed. A
        # blocked/failed attempt may still be the only local diagnostic evidence.
        attempts = self.attempt_rows(id)
        if any(not attempt["receipt"] for attempt in attempts):
            return
        root = self.root / ("work-" + id)
        for attempt in attempts:
            workspace.remove_receipted_worktree(root, attempt["seq"])

    def verify(self, id, *, repair_loop=False):
        current = self._verify_once(id)
        if repair_loop and current["status"] == "READY_TO_VERIFY":
            # Only a successful repair leaves a new snapshot awaiting verification.
            # Approval, pause and budget boundaries return without another call.
            return self._verify_once(id)
        return current

    def _verify_once(self, id):
        current = self.status(id, _persist_invalid=True)
        if current["status"] != "READY_TO_VERIFY":
            return current
        row = self.job(id)
        spec = json.loads(row["spec"])
        cards = spec["cards"]
        try:
            if digest(spec) != row["spec_hash"] or spec["id"] != id:
                raise Rejected("verification contract does not match the job")
            verifier.validate_action_bindings(self.db, id, spec)
            self.progress("verify", id)
            tree = self.frozen(row)
            receipt = verifier.run(tree, row["snapshot_hash"], cards, cwd=self.artifact(id,row["snapshot_hash"]))
            self.frozen(row)
            verifier.validate_receipt(receipt, tree, row["snapshot_hash"])
            if receipt["failed_paths"] != verifier.verify(tree, row["snapshot_hash"], cards)["failed_paths"]:
                raise Rejected("verification receipt does not match fixture checks")
        except (ValueError, OSError) as exc:
            with self.db:
                self.state(id,"BLOCKED",str(exc),clear=True)
            return self.status(id)
        retry = False
        with self.db:
            check_seq = self.db.execute("INSERT INTO checks(job,snapshot_hash,receipt) VALUES(?,?,?)",
                                         (id,row["snapshot_hash"],canonical(receipt))).lastrowid
            node = f"verification:{check_seq}"
            orchestration.edge(self.db,id,"goal",node,"derived_from")
            if receipt["exit_code"] == 0:
                refs = self.db.execute(
                    "SELECT DISTINCT a.asset_id,a.path,a.content_sha256,g.card_id "
                    "FROM asset_facts a JOIN progress_graph g ON g.asset_id=a.asset_id "
                    "WHERE g.job=? AND g.relation='derived_from'", (id,)).fetchall()
                for ref in refs:
                    value = tree.get(ref["path"])
                    if value is not None and hashlib.sha256(value.encode("utf-8")).hexdigest() == ref["content_sha256"]:
                        orchestration.edge(self.db,id,"fact:"+ref["asset_id"],node,"proves",
                                           ref["card_id"],ref["asset_id"])
            self.db.execute("UPDATE jobs SET last_check=? WHERE id=?", (canonical(receipt),id))
            if not receipt["exit_code"]:
                self.db.execute("UPDATE jobs SET verification=?,status='VERIFIED',reason=NULL WHERE id=?",
                                (canonical(receipt),id))
            elif row["repairs"] == 0:
                try:
                    invalid = verifier.repair_scope(cards, receipt["failed_paths"])
                    self._preflight_repair(id, cards, invalid)
                except ValueError as exc:
                    self.state(id, "BLOCKED", str(exc), clear=True)
                else:
                    done = set(json.loads(row["done"])) - invalid
                    self.db.execute("UPDATE jobs SET done=?,status='QUEUED',repairs=1,snapshot_hash=NULL,"
                                    "verification=NULL WHERE id=?", (canonical(sorted(done)),id))
                    retry = True
            else:
                self.state(id,"FAILED","verification failed after one repair",clear=True)
            kimchi_runtime.record_check(self.db, self.root, row, check_seq, receipt)
        if retry:
            return self.resume(id)
        current = self.status(id)
        if current["status"] == "VERIFIED":
            self._cleanup_verified_attempts(id)
        return current
