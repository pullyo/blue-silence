"""Read-only document pilot plans; never grant execution authority.

Only three synthetic template fields are supported. A separate, human-invoked
document adapter is responsible for editing copies and verifying the output.
"""
import re
import unicodedata

from .contracts import digest

FIELDS = {
    "notice": ("행사 일시", "2027년 3월 12일"),
    "plan": ("행사 장소", "가상학교 강당"),
    "report": ("참여 인원", "20명"),
}

def preview(kind, value, source_hash):
    if not isinstance(kind, str) or kind not in FIELDS:
        raise ValueError("unsupported synthetic document")
    if (not isinstance(value, str) or not value.strip() or len(value) > 40
            or any(unicodedata.category(c).startswith("C") for c in value)):
        raise ValueError("invalid field value")
    if not isinstance(source_hash, str) or re.fullmatch(r"[0-9a-f]{64}", source_hash) is None:
        raise ValueError("invalid source hash")
    field, old = FIELDS[kind]
    if value == old:
        raise ValueError("no change")
    body = {"schema": "document-preview/v1", "template": kind, "field": field,
            "previous": old, "value": value, "source_sha256": source_hash,
            "review_required": True, "execution_authority": False}
    return body | {"plan_digest": digest(body)}

def validate_preview(plan):
    if not isinstance(plan, dict):
        raise ValueError("invalid plan")
    try:
        rebuilt = preview(plan["template"], plan["value"], plan["source_sha256"])
    except (KeyError, TypeError) as exc:
        raise ValueError("incomplete plan") from exc
    if plan != rebuilt:
        raise ValueError("plan mismatch")
    return rebuilt

def parse_advice(raw, kind, source_hash):
    """A model can propose one value; all other commands/fields are invalid."""
    import json

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate proposal field")
            result[key] = value
        return result
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > 512:
        raise ValueError("invalid proposal length")
    data = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(data, dict) or set(data) != {"value"}:
        raise ValueError("invalid proposal schema")
    return preview(kind, data["value"], source_hash)
