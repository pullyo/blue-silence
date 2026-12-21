"""Cake phase 1: metadata and bounded source views of fixed synthetic trees only.

No filesystem access, execution, model calls or SQLite writes.
Optional integration uses fixed synthetic card scope; an index is not authority.
"""
from dataclasses import dataclass
import hashlib
import time

from .contracts import BASE, EDITABLE, Budget, Rejected, canonical, digest, identifier

VERSION = "cake-fixture/v1"
MAX_SOURCE_BYTES = 65536
MAX_QUERY_BYTES = 8000
ROLES = {
    "storage.txt": ("storage", "synthetic storage data", ()),
    "screen.txt": ("screen", "synthetic screen data", ()),
    "summary.txt": ("summary", "synthetic summary data", ("storage.txt", "screen.txt")),
}
END_REASONS = frozenset(("SUFFICIENT_CONTEXT", "BUDGET_EXHAUSTED",
                         "NO_NEW_EVIDENCE", "INVALID_REQUEST",
                         "STALE_SNAPSHOT", "INCOMPLETE_INDEX"))


def _hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _snapshot(tree):
    if not isinstance(tree, dict) or tree.keys() != BASE.keys():
        raise Rejected("Cake requires the fixed synthetic tree")
    for text in tree.values():
        if not isinstance(text, str):
            raise Rejected("Cake requires text fixture content")
        try:
            if len(text.encode("utf-8")) > MAX_SOURCE_BYTES:
                raise Rejected("synthetic file too large")
        except UnicodeError as exc:
            raise Rejected("invalid fixture UTF-8") from exc
    return digest(tree)


@dataclass(frozen=True)
class MapEntry:
    path: str
    content_sha256: str
    group: str
    role: str
    line_count: int
    links: tuple[str, ...]


@dataclass(frozen=True)
class MapIndex:
    snapshot_sha256: str
    permitted_paths: tuple[str, ...]
    entries: tuple[MapEntry, ...]
    reused: int
    reindexed: int
    version: str = VERSION

    def source_ref(self, path):
        for entry in self.entries:
            if entry.path == path and path in self.permitted_paths:
                return digest([self.version, self.snapshot_sha256, path, entry.content_sha256])
        raise Rejected("source outside card scope")


def build_map(tree, permitted_paths, previous_index=None):
    """Index only predeclared synthetic writable-card paths, never arbitrary files."""
    snapshot = _snapshot(tree)
    if not isinstance(permitted_paths, (list, tuple, set, frozenset)):
        raise Rejected("invalid Cake scope")
    paths = tuple(permitted_paths)
    if (not paths or not all(isinstance(p, str) and p in EDITABLE for p in paths)
            or len(set(paths)) != len(paths)):
        raise Rejected("invalid Cake scope")
    paths = tuple(sorted(paths))
    old = {}
    if (isinstance(previous_index, MapIndex) and previous_index.version == VERSION
            and previous_index.permitted_paths == paths):
        old = {e.path: e for e in previous_index.entries}
    entries = []
    reused = 0
    for path in paths:
        group, role, links = ROLES[path]
        links = tuple(sorted(x for x in links if x in paths))
        content_hash = _hash(tree[path])
        prior = old.get(path)
        if (prior is not None and prior.content_sha256 == content_hash
                and prior.group == group and prior.role == role and prior.links == links):
            reused += 1
            entries.append(prior)
        else:
            entries.append(MapEntry(path, content_hash, group, role,
                                    len(tree[path].splitlines()), links))
    return MapIndex(snapshot, paths, tuple(entries), reused, len(entries)-reused)


class Exploration:
    """Local, bounded test scope. Not persisted or authorized for real execution."""

    def __init__(self, index, *, job_id, card_id, attempt_id, observation_id,
                 budget_bytes=8000, query_limit=6, excerpt_limit=3, seconds=30):
        if not isinstance(index, MapIndex) or index.version != VERSION:
            raise Rejected("invalid Cake index")
        for key in (job_id, card_id, attempt_id, observation_id):
            identifier(key)
        for value, high in ((budget_bytes,96000),(query_limit,6),(excerpt_limit,3),(seconds,300)):
            if type(value) is not int or not 1 <= value <= high:
                raise Rejected("invalid Cake limit")
        self.index = index
        self.job_id, self.card_id = job_id, card_id
        self.attempt_id, self.observation_id = attempt_id, observation_id
        self.budget_bytes, self.query_limit, self.excerpt_limit = budget_bytes, query_limit, excerpt_limit
        self.deadline = time.monotonic()+seconds
        self.queries = self.excerpts = self.used_bytes = self.no_new_count = 0
        self.records = []
        self._seen = set()
        self.closed = False
        self._index_validated = False

    def _begin(self, tree, kind):
        if self.closed:
            raise Rejected("Cake exploration closed")
        if self.queries >= self.query_limit or time.monotonic() >= self.deadline:
            raise Budget("Cake query/time budget exceeded")
        self.queries += 1
        record = {"kind":kind, "status":"rejected", "returned_bytes":0,
                  "snapshot_sha256": self.index.snapshot_sha256}
        self.records.append(record)
        if _snapshot(tree) != self.index.snapshot_sha256:
            record["status"] = "stale"
            raise Rejected("stale Cake snapshot")
        # Re-derive declared metadata to reject fabricated scopes/entries.
        # Pure comparison only; no file I/O and no arbitrary source path.
        if not self._index_validated:
            expected = build_map(tree, self.index.permitted_paths)
            if expected.entries != self.index.entries:
                raise Rejected("Cake map mismatch")
            self._index_validated = True
        return record

    def _deliver(self, payload, record, evidence_ids, limit):
        ids = set(evidence_ids)
        new = ids - self._seen
        streak = 0 if new else self.no_new_count+1
        value = payload | {"no_new_count":streak, "warning":streak>=3}
        units = len(canonical(value).encode("utf-8"))
        if units > limit or units > MAX_QUERY_BYTES or self.used_bytes+units > self.budget_bytes:
            record["status"] = "budget"
            raise Budget("Cake byte budget exceeded")
        self.used_bytes += units
        self._seen.update(ids)
        self.no_new_count = streak
        record.update(status="returned",returned_bytes=units,evidence_ids=sorted(ids),
                      cache_hit=not bool(new))
        return value

    def overview(self, tree):
        record = self._begin(tree, "overview")
        groups = sorted({e.group for e in self.index.entries})
        items = [{"group_id":g,"files":sum(e.group==g for e in self.index.entries)}
                 for g in groups]
        return self._deliver({"level":1,"groups":items,"complete":True,
                              "snapshot_sha256":self.index.snapshot_sha256},
                             record, [digest(["group",g]) for g in groups],2048)

    def graph_map(self, tree):
        """Level 1: bounded node index; edges are fetched only on demand."""
        record = self._begin(tree, "graph_map")
        nodes = []
        for entry in self.index.entries:
            ref = self.index.source_ref(entry.path)
            nodes.append({"path":entry.path,"source_ref":ref,"role":entry.role,
                          "role_basis":"fixture_metadata",
                          "in_degree":sum(entry.path in e.links for e in self.index.entries),
                          "out_degree":len(entry.links)})
        return self._deliver({"level":1,"kind":"graph","nodes":nodes,
                              "edge_count":sum(n["out_degree"] for n in nodes),
                              "snapshot_sha256":self.index.snapshot_sha256,"complete":True},
                             record,[digest(["node",n["source_ref"]]) for n in nodes],2048)

    def neighbors(self, tree, source_ref, *, direction="both", limit=4):
        """Level 2: at most one hop along already declared synthetic relationships."""
        record = self._begin(tree, "neighbors")
        if direction not in ("in","out","both") or type(limit) is not int or not 1<=limit<=4:
            raise Rejected("invalid graph direction or limit")
        source = next((e for e in self.index.entries
                       if self.index.source_ref(e.path)==source_ref),None)
        if source is None:
            raise Rejected("graph node outside card scope")
        record.update(source_ref=source_ref,direction=direction,limit=limit)
        paths = {e.path:e for e in self.index.entries}
        edges = []
        if direction in ("out","both"):
            edges.extend(("out",path) for path in source.links if path in paths)
        if direction in ("in","both"):
            edges.extend(("in",entry.path) for entry in self.index.entries if source.path in entry.links)
        edges.sort()
        selected = edges[:limit]
        values = []
        ids = []
        for side,path in selected:
            ref = self.index.source_ref(path)
            edge = (source_ref,ref) if side=="out" else (ref,source_ref)
            ids.append(digest(["declared_dependency",*edge]))
            values.append({"path":path,"source_ref":ref,"direction":side,
                           "kind":"declared_dependency","basis":"fixture_metadata"})
        return self._deliver({"level":2,"kind":"neighbors","source_ref":source_ref,
                              "direction":direction,"neighbors":values,"has_more":len(edges)>limit,
                              "complete":len(edges)<=limit},
                             record,ids,1024)

    def group(self, tree, group_id):
        record = self._begin(tree, "group")
        entries = [e for e in self.index.entries if e.group==group_id]
        if not entries:
            raise Rejected("unknown or unpermitted Cake group")
        values = [{"path":e.path,"role":e.role,"role_basis":"fixture_metadata",
                   "source_ref":self.index.source_ref(e.path),"line_count":e.line_count,
                   "links":[{"target":x,"kind":"declared"} for x in e.links],
                   "test_refs":[],"content_sha256":e.content_sha256} for e in entries]
        return self._deliver({"level":2,"group_id":group_id,"entries":values,"complete":True},
                             record, [v["source_ref"] for v in values],1024)

    def excerpt(self, tree, source_ref, first, last):
        record = self._begin(tree, "excerpt")
        if self.excerpts >= self.excerpt_limit:
            record["status"] = "budget"
            raise Budget("Cake excerpt budget exceeded")
        entry = next((e for e in self.index.entries if
                      self.index.source_ref(e.path)==source_ref), None)
        if (entry is None or type(first) is not int or type(last) is not int
                or not 1<=first<=last<=entry.line_count or last-first>=32):
            raise Rejected("invalid Cake source reference or range")
        lines = tree[entry.path].splitlines(keepends=True)
        text = "".join(lines[first-1:last])
        receipt = {"source_ref":source_ref,"snapshot_sha256":self.index.snapshot_sha256,
                   "file_content_sha256":entry.content_sha256,
                   "job_id":self.job_id,"card_id":self.card_id,
                   "attempt_id":self.attempt_id,"observation_id":self.observation_id,
                   "path":entry.path,"first_line":first,"last_line":last,
                   "returned_bytes":len(text.encode("utf-8")),
                   "receipt_kind":"source_observed","execution_authority":False}
        evidence_id = digest([source_ref,first,last])
        result = self._deliver({"level":3,"text":text,"text_trust":"untrusted_data",
                                "receipt":receipt,"context_request":[entry.path,first,last]},
                               record,[evidence_id],MAX_QUERY_BYTES)
        self.excerpts += 1
        record["range"] = [first,last]
        record["source_ref"] = source_ref
        return result

    def finish(self, reason):
        if self.closed or reason not in END_REASONS:
            raise Rejected("invalid Cake finish")
        self.closed = True
        return {"status":reason,"scope":"synthetic_only",
                "job_id":self.job_id,"card_id":self.card_id,
                "attempt_id":self.attempt_id,"observation_id":self.observation_id,
                "snapshot_sha256":self.index.snapshot_sha256,
                "queries":self.queries,"excerpts":self.excerpts,"used_bytes":self.used_bytes,
                "execution_authority":False,"os_sandbox_verified":False}


def card_scope(tree, card, job_id):
    """Controller-produced, deterministic scope; pinned by the existing intent hash."""
    identifier(job_id)
    identifier(card["id"])
    index = build_map(tree, card["allow_files"])
    return {"version": VERSION, "job_id": job_id, "card_id": card["id"],
            "snapshot_sha256": index.snapshot_sha256,
            "permitted_paths": list(index.permitted_paths)}


def context_evidence(tree, card):
    """Expected fixed-fixture metadata only; never an execution or verification receipt."""
    index = build_map(tree, card["allow_files"])
    path = card["allow_files"][0]
    return {"version": VERSION, "snapshot_sha256": index.snapshot_sha256,
            "path": path, "source_ref": index.source_ref(path), "expected_queries": 2,
            "execution_authority": False}
