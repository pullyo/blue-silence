"""In-memory synthetic preview input validation, separate from Cake fixture execution.

Aliases are identifiers, not filesystem paths to open. The caller supplies an
approved alias set, text records and an expected snapshot digest. That is a
consistency contract, not authentication or an authorization to access files.
No AST parsing, imports, filesystem access, dependency discovery or model calls
are performed here. This interface is not wired into the controller.
"""

import hashlib
import re

from .contracts import Budget, Rejected, canonical, digest, pathname


VERSION = "cake-preview-input/v1"
MAX_RECORDS = 32
MAX_SOURCE_BYTES = 4096
MAX_INPUT_BYTES = 65536
AST_CATEGORIES = frozenset(("function_defs", "class_defs", "assignments", "imports",
                            "other_nodes"))
MAX_AST_COUNT = 4096


def _sha256(value):
    return type(value) is str and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _alias(value):
    if type(value) is not str:
        raise Rejected("invalid synthetic preview alias")
    try:
        return pathname(value)
    except ValueError as exc:
        raise Rejected("invalid synthetic preview alias") from exc


def _ast_counts(value):
    # Caller claims coarse counts only. No names, paths, relationships or code.
    if (type(value) is not dict or not value or not value.keys() <= AST_CATEGORIES
            or any(type(n) is not int or not 0 <= n <= MAX_AST_COUNT for n in value.values())):
        raise Rejected("invalid caller structural counts")
    return dict(value)


def load_preview(records, *, approved_aliases, expected_snapshot_sha256,
                 max_bytes=MAX_INPUT_BYTES):
    """Return bounded metadata for an exact synthetic alias set.

    Snapshot = digest([VERSION, sorted(approved_aliases), sorted(alias/hash
    pairs)]). An optional ast_counts object adds a third field (its canonical
    digest) to that record's pair. Counts are unverified caller claims, never
    interpreted as dependencies or independently established facts. Hashes are
    SHA-256 of UTF-8 source text. Budget measures the canonical JSON input
    envelope, including text and any counts (not actual model tokens).
    """
    if type(max_bytes) is not int or not 1 <= max_bytes <= MAX_INPUT_BYTES:
        raise Rejected("invalid preview input budget")
    if not _sha256(expected_snapshot_sha256):
        raise Rejected("invalid expected snapshot digest")
    if type(approved_aliases) not in (list, tuple) or not 1 <= len(approved_aliases) <= MAX_RECORDS:
        raise Rejected("invalid approved preview scope")
    aliases = sorted(_alias(x) for x in approved_aliases)
    if len({a.casefold() for a in aliases}) != len(aliases):
        raise Rejected("duplicate approved preview alias")
    if type(records) not in (list, tuple) or len(records) != len(aliases):
        raise Rejected("incomplete or excessive synthetic preview records")
    entries = {}
    serialized_records = []
    raw_bytes = 0
    for row in records:
        required = {"alias", "text", "content_sha256"}
        if type(row) is not dict or not required <= row.keys() <= required | {"ast_counts"}:
            raise Rejected("invalid synthetic preview record shape")
        alias = _alias(row["alias"])
        if alias not in aliases or alias in entries:
            raise Rejected("synthetic alias outside scope or duplicated")
        text, content_hash = row["text"], row["content_sha256"]
        if type(text) is not str or not _sha256(content_hash):
            raise Rejected("invalid synthetic preview record")
        if len(text) > MAX_SOURCE_BYTES:
            raise Budget("synthetic preview source byte budget exceeded")
        try:
            source = text.encode("utf-8")
        except UnicodeError as exc:
            raise Rejected("invalid synthetic preview UTF-8") from exc
        if len(source) > MAX_SOURCE_BYTES or raw_bytes + len(source) > max_bytes:
            raise Budget("synthetic preview source byte budget exceeded")
        raw_bytes += len(source)
        if hashlib.sha256(source).hexdigest() != content_hash:
            raise Rejected("stale synthetic preview content")
        entries[alias] = {"alias": alias, "content_sha256": content_hash,
                          "source_bytes": len(source), "line_count": len(text.splitlines()),
                          "metadata_status": "UNKNOWN"}
        record = {"alias": alias, "text": text, "content_sha256": content_hash}
        if "ast_counts" in row:
            counts = _ast_counts(row["ast_counts"])
            entries[alias].update(metadata_status="UNVERIFIED_CALLER", ast_counts=counts,
                                  metadata_sha256=digest(counts))
            record["ast_counts"] = counts
        serialized_records.append(record)
    observed = digest([VERSION, aliases, [
        [a, entries[a]["content_sha256"]] +
        ([entries[a]["metadata_sha256"]] if "metadata_sha256" in entries[a] else [])
        for a in aliases]])
    if observed != expected_snapshot_sha256:
        raise Rejected("stale synthetic preview snapshot")
    envelope = [VERSION, aliases, expected_snapshot_sha256,
                sorted(serialized_records, key=lambda r: r["alias"])]
    units = len(canonical(envelope).encode("utf-8"))
    if units > max_bytes:
        raise Budget("synthetic preview serialized input budget exceeded")
    return {"schema_version": VERSION, "mode": "PREVIEW_ONLY",
            "source_kind": "caller_supplied_synthetic", "snapshot_sha256": observed,
            "coverage_status": "SUPPLIED_ALIASES_ONLY", "dependency_status": "UNKNOWN",
            "execution_authority": False, "os_sandbox_verified": False,
            "raw_source_bytes": raw_bytes, "serialized_input_bytes": units,
            "entries": [entries[a] for a in aliases]}
