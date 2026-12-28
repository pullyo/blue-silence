"""Constrained natural-language proposals for explicitly selected HWPX documents."""
import json
import os
import re
from pathlib import Path
import subprocess
import unicodedata

from . import real_document as doc

MAX_INPUT = 8000
CONFIG = Path(__file__).resolve().parents[1] / ".env.document-model.json"


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("모델 제안에 중복 키가 있습니다.")
        result[key] = value
    return result


def parse_proposal(raw, entries):
    if len(raw.encode("utf-8")) > 8192:
        raise ValueError("모델 출력 상한을 초과했습니다.")
    wrapped = re.fullmatch(r"```json[ \t]*\r?\n(.*?)\r?\n```", raw.strip(), flags=re.DOTALL)
    if wrapped:
        raw = wrapped.group(1)
    data = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise ValueError("모델 제안 형식 오류")
    if set(data) == {"clarify"}:
        value = data["clarify"]
        if not isinstance(value, str) or not value.strip() or len(value) > 300 or any(unicodedata.category(c).startswith("C") for c in value):
            raise ValueError("모델이 명확한 수정 계획을 제안하지 못했습니다.")
        raise ValueError("추가 확인 필요: " + value)
    if set(data) != {"changes"} or not isinstance(data["changes"], list) or not 1 <= len(data["changes"]) <= 8:
        raise ValueError("모델 제안 범위를 확인할 수 없습니다.")
    indexed = {e["id"]:e["text"] for e in entries}
    pairs = []
    for item in data["changes"]:
        if not isinstance(item, dict) or set(item) != {"id","value"}:
            raise ValueError("허용되지 않은 제안 필드")
        index, value = item["id"], item["value"]
        if type(index) is not int or index not in indexed or not isinstance(value, str):
            raise ValueError("문서에 없는 수정 대상")
        pairs.append((indexed[index], value))
    doc.replacements(pairs)
    return pairs


def document_entries(parts):
    # Layout hints come from the real template, not model guesses.
    heights = {}
    header = parts.get("Contents/header.xml")
    if header:
        for node in doc.tree(header).iter():
            if node.tag.endswith("}charPr"):
                height = node.get("height", "")
                if height.isdigit():
                    heights[node.get("id")] = int(height) / 100
    items = {}
    for name, data in parts.items():
        if not doc.SECTION.fullmatch(name):
            continue
        section = doc.tree(data)
        table_index = 0
        def walk(node, location, font=None):
            nonlocal table_index
            tag = node.tag.rsplit("}", 1)[-1]
            if tag == "tbl":
                table_index += 1
                location = {"table":table_index}
            elif tag == "tc":
                addr = next((n for n in node if n.tag.endswith("}cellAddr")), None)
                if addr is not None:
                    location = location | {"row":addr.get("rowAddr"), "col":addr.get("colAddr")}
            elif tag == "run":
                font = heights.get(node.get("charPrIDRef"))
            if node.tag == doc.TEXT and not len(node) and node.text:
                pos = location | ({"pt":font} if font is not None else {})
                entry = items.setdefault(node.text, {"id":len(items)+1,"text":node.text,"occurrences":0,"positions":[]})
                entry["occurrences"] += 1
                entry["positions"].append(pos)
            for child in node:
                walk(child, location, font)
        walk(section, {})
    return list(items.values())


def build_payload(request, entries, skill):
    from .skill_registry import guidance
    payload = doc.canonical({"request": request, "document_text": entries, "skill_guidance": guidance(skill)})
    if len(payload) > MAX_INPUT:
        raise ValueError("문서와 스킬이 8000바이트 탐색 범위를 초과했습니다.")
    return payload


def propose(source, request, output_dir, *, skill=None, config=None):
    if not isinstance(request,str) or not request.strip() or len(request.encode("utf-8")) > 1500 or any(unicodedata.category(c).startswith("C") for c in request):
        raise ValueError("자연어 요청은 1500 UTF-8 바이트 이내로 입력하세요.")
    original = doc.source_bytes(source)
    _, parts = doc.read_package(original)
    entries = document_entries(parts)
    from .skill_registry import select_skill
    payload = build_payload(request, entries, skill if skill is not None else select_skill("document"))
    try:
        if config is None:
            config = json.loads(CONFIG.read_text(encoding="utf-8"))
        python = Path(config["python"])
        model = Path(config["model"])
        if not python.is_absolute() or not python.is_file() or not model.is_absolute() or not model.is_dir():
            raise ValueError("로컬 모델 실행 경로를 확인하세요.")
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("로컬 AI 설정 파일이 필요합니다.") from exc
    env = {k:os.environ[k] for k in ("HOME","PATH","LANG","TMPDIR") if k in os.environ}
    env.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    driver = Path(__file__).with_name("document_advisor_mlx.py")
    try:
        result = subprocess.run([str(python), "-I", "-B", str(driver), str(model)],
                                input=payload, capture_output=True, env=env, timeout=120, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("로컬 AI 응답 시간 초과") from exc
    if result.returncode != 0:
        raise ValueError("로컬 AI 실행 실패 (종료 코드: " + str(result.returncode) + ")")
    try:
        pairs = parse_proposal(result.stdout.decode("utf-8"), entries)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("로컬 AI가 유효한 JSON 계획을 반환하지 않았습니다.") from exc
    plan = doc.preview(source, pairs, output_dir)
    if plan["source_sha256"] != doc.digest(original):
        raise ValueError("STALE_OBSERVATION")
    return plan
