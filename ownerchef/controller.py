"""Single SQLite writer; dependency-ready cards run on disposable Git copies."""
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import subprocess
from pathlib import Path
import time

from . import chef, verifier, worker, workspace
from .contracts import BASE, Budget, Rejected, canonical, digest, identifier

BATCH_SIZE = 2

class Controller:
    def __init__(self, db, root, progress=None):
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

    def attempt_rows(self, id):
        return self.db.execute("SELECT * FROM attempts WHERE job=? ORDER BY seq", (id,)).fetchall()

    def start(self, spec):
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
        return self.resume(id)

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

    def status(self, id=None):
        if id is None:
            return [self.status(r["id"]) for r in self.db.execute("SELECT id FROM jobs ORDER BY id").fetchall()]
        row = self.job(id)
        if row["status"] in {"READY_TO_VERIFY", "VERIFIED"}:
            try:
                self.frozen(row)
            except (Rejected, OSError, UnicodeError) as exc:
                with self.db:
                    self.state(id,"BLOCKED",str(exc),clear=True)
                row = self.job(id)
        attempt_log = []
        for a in self.attempt_rows(id):
            receipt = json.loads(a["receipt"]) if a["receipt"] else {"outcome":"NO_RECEIPT"}
            receipt.pop("patch",None)
            attempt_log.append(receipt | {"card":a["card"],"attempt":a["n"],"key":a["key"]})
        h = row["snapshot_hash"]
        return {"id":id,"status":row["status"],"reason":row["reason"],"snapshot_hash":h,
                "result":str(self.artifact(id,h)) if h else None,
                "total_tokens":sum(a.get("tokens",0) for a in attempt_log),
                "attempts":len(attempt_log),"attempt_log":attempt_log,
                "verification":json.loads(row["verification"]) if row["verification"] else None,
                "last_check":json.loads(row["last_check"]) if row["last_check"] else None,
                "os_sandbox_verified":False}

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

    def resume(self, id):
        row = self.job(id)
        if row["status"] not in {"QUEUED", "RUNNING"}:
            return self.status(id)
        if any(a["receipt"] is None for a in self.attempt_rows(id)):
            with self.db:
                self.state(id,"BLOCKED","unfinished execution intent; no automatic replay")
            return self.status(id)
        cards = json.loads(row["spec"])["cards"]
        self.progress("plan", (cards, json.loads(row["done"])))
        while True:
            row = self.job(id)
            done = set(json.loads(row["done"]))
            tree = json.loads(row["tree"])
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
            ready = [c for c in cards if c["id"] not in done and set(c["requires"]) <= done][:BATCH_SIZE]
            if not ready:
                with self.db:
                    self.state(id,"BLOCKED","no dependency-ready card")
                return self.status(id)
            if not self.batch(row, ready, tree, done):
                return self.status(id)

    def batch(self, row, ready, tree, done):
        id = row["id"]
        entries = []
        previous = self.attempt_rows(id)
        now = time.time()
        feedback = json.loads(row["last_check"]) if row["last_check"] else None
        for c in ready:
            history = [p for p in previous if p["card"] == c["id"]]
            past = [json.loads(p["receipt"]) for p in history]
            attempt = len(history) + 1
            started = json.loads(history[0]["intent"])["start"] if history else now
            deadline = started + c["max_seconds"]
            allowance = c["max_tokens"] - sum(p.get("tokens",0) for p in past)
            call_limit = 12 - sum(p.get("calls",0) for p in past)
            if attempt > c["max_attempts"] or allowance <= 0 or call_limit <= 0 or now >= deadline:
                with self.db:
                    self.state(id,"BLOCKED","budget exhausted for " + c["id"])
                return False
            entries.append((c,attempt,{"start":started,"deadline":deadline,"allowance":allowance,
                                       "call_limit":call_limit,"input_hash":digest(tree)}))
        planned = []
        with self.db:
            self.state(id,"RUNNING")
            for c,n,intent in entries:
                key = digest([row["spec_hash"],c["id"],n,intent["input_hash"]])
                seq = self.db.execute("INSERT INTO attempts(job,card,n,key,intent) VALUES(?,?,?,?,?)",
                                      (id,c["id"],n,key,canonical(intent))).lastrowid
                planned.append((seq,c,n,intent))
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
                    results.append((seq,c,{"outcome":"BLOCKED","reason":str(exc)}))
                except subprocess.CalledProcessError:
                    # An external Git failure has no accepted proposal.
                    results.append((seq,c,{"outcome":"BLOCKED","reason":"synthetic Git command failed"}))
            if pending:
                self.progress("batch", [item[1]["id"] for item in pending])
            jobs = {pool.submit(worker.run,c,tree,wt,link,intent["allowance"],
                     intent["deadline"],n,feedback,intent["call_limit"]):(seq,c)
                    for seq,c,wt,link,n,intent in pending}
            for future in as_completed(jobs):
                seq,c = jobs[future]
                result = future.result()
                results.append((seq,c,result))
                self.progress("card", (c["id"],result["outcome"]))
        results.sort(key=lambda x:x[0])
        issues = [r for _,_,r in results if r["outcome"] != "PROPOSED"]
        owner = {}
        conflict = None
        for _,c,r in results:
            for p in r.get("patch",{}):
                if p in owner:
                    conflict = "parallel write conflict: " + p
                owner[p] = c["id"]
        with self.db:
            for seq,c,r in results:
                self.db.execute("UPDATE attempts SET receipt=? WHERE seq=?", (canonical(r),seq))
            if issues:
                first = next((r for r in issues if r["outcome"] == "REJECTED"),issues[0])
                self.state(id,first["outcome"],first["reason"],clear=True)
            elif conflict:
                self.state(id,"BLOCKED",conflict,clear=True)
            else:
                for _,c,r in results:
                    tree.update(r["patch"])
                    done.add(c["id"])
                self.db.execute("UPDATE jobs SET tree=?,done=? WHERE id=?",
                                (canonical(tree),canonical(sorted(done)),id))
        if os.environ.get("OWNER_CHEF_FIXTURE_CRASH") == "after-receipt":
            os._exit(86)
        return not issues and conflict is None

    def verify(self, id):
        current = self.status(id)
        if current["status"] != "READY_TO_VERIFY":
            return current
        row = self.job(id)
        cards = json.loads(row["spec"])["cards"]
        try:
            self.progress("verify", id)
            receipt = verifier.verify(self.frozen(row), row["snapshot_hash"], cards)
            self.frozen(row)
        except (ValueError, OSError) as exc:
            with self.db:
                self.state(id,"BLOCKED",str(exc),clear=True)
            return self.status(id)
        retry = False
        with self.db:
            self.db.execute("INSERT INTO checks(job,snapshot_hash,receipt) VALUES(?,?,?)",
                            (id,row["snapshot_hash"],canonical(receipt)))
            self.db.execute("UPDATE jobs SET last_check=? WHERE id=?", (canonical(receipt),id))
            if not receipt["exit_code"]:
                self.db.execute("UPDATE jobs SET verification=?,status='VERIFIED',reason=NULL WHERE id=?",
                                (canonical(receipt),id))
            elif row["repairs"] == 0:
                invalid = {c["id"] for c in cards if set(c["allow_files"]) & set(receipt["failed_paths"])}
                while (new := {c["id"] for c in cards if set(c["requires"]) & invalid} - invalid):
                    invalid |= new
                done = set(json.loads(row["done"])) - invalid
                self.db.execute("UPDATE jobs SET done=?,status='QUEUED',repairs=1,snapshot_hash=NULL,"
                                "verification=NULL WHERE id=?", (canonical(sorted(done)),id))
                retry = True
            else:
                self.state(id,"FAILED","verification failed after one repair",clear=True)
        return self.resume(id) if retry else self.status(id)
