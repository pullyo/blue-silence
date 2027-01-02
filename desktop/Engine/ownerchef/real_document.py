"""Explicit, offline edits of user-selected HWPX files; no model execution."""
import argparse
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape
from zipfile import BadZipFile, ZipFile

TEXT = "{http://www.hancom.co.kr/hwpml/2011/paragraph}t"
SECTION = re.compile(r"Contents/section[0-9]+\.xml\Z")
MAX_BYTES = 64 * 1024 * 1024
# Only whole, ordinary hp:t runs are writable. The independent XML verifier
# below refuses any change to a different node, attributes, or structure.
RUN = re.compile(rb"(<hp:t(?:\s+[^<>]*?)?>)([^<>]*)(</hp:t\s*>)")


def digest(data):
    return sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def source_bytes(source):
    if source.suffix.lower() != ".hwpx" or not source.is_file():
        raise ValueError("기존 HWPX 파일을 지정하세요.")
    with source.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("문서 용량 상한 초과")
    return data


def read_package(data):
    try:
        with ZipFile(BytesIO(data)) as z:
            members = z.infolist()
            names = [m.filename for m in members]
            if len(names) != len(set(names)) or len(names) > 2048:
                raise ValueError("중복 또는 과도한 ZIP 항목")
            if sum(m.file_size for m in members) > MAX_BYTES:
                raise ValueError("압축 해제 용량 상한 초과")
            if any(PurePosixPath(n).is_absolute() or ".." in PurePosixPath(n).parts
                   or "\\" in n for n in names):
                raise ValueError("허용되지 않는 패키지 경로")
            parts = {m.filename: z.read(m) for m in members}
    except (BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise ValueError("유효한 HWPX 파일이 아닙니다.") from exc
    if parts.get("mimetype") != b"application/hwp+zip" or not any(SECTION.fullmatch(n) for n in names):
        raise ValueError("지원되는 HWPX 본문이 없습니다.")
    if any(n.startswith("META-INF/") and ("signature" in n.lower() or "encrypt" in n.lower()) for n in names):
        raise ValueError("서명 또는 암호화된 문서는 편집하지 않습니다.")
    return members, parts


def tree(data):
    # Do not process XML declarations containing an external or internal DTD.
    if b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper() or b"\x00" in data:
        raise ValueError("지원하지 않는 XML 인코딩/DTD")
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError("본문 XML 파싱 실패") from exc


def texts(parts):
    return Counter(n.text for name, data in parts.items() if SECTION.fullmatch(name)
                   for n in tree(data).iter(TEXT) if len(n) == 0 and n.text)


def replacements(pairs):
    if not pairs or len(pairs) > 64:
        raise ValueError("1~64개의 수정 항목을 지정하세요.")
    result = {}
    for old, new in pairs:
        if (not old.strip() or not new.strip() or old == new or old in result
                or any(len(v.encode("utf-8")) > 4096 or any(unicodedata.category(c).startswith("C") for c in v)
                       for v in (old,new))):
            raise ValueError("중복, 빈 문자열, 제어 문자는 허용하지 않습니다.")
        result[old] = new
    return result


def preview(source, pairs, output_dir):
    data = source_bytes(source)
    _, parts = read_package(data)
    values = replacements(pairs)
    counts = texts(parts)
    if missing := [old for old in values if not counts[old]]:
        raise ValueError("전체 텍스트 구간을 찾지 못했습니다: " + repr(missing))
    body = {"schema": "hwpx-text-edit/v1", "source": str(source.resolve()),
            "source_sha256": digest(data), "output_dir": str(output_dir.resolve()),
            "changes": [{"before": old, "after": new, "matches": counts[old]} for old,new in values.items()],
            "matches": sum(counts[old] for old in values)}
    return body | {"digest": digest(canonical(body))}


def edit_parts(parts, values):
    changed = {}
    for name, data in parts.items():
        if not SECTION.fullmatch(name):
            continue
        def replace(match):
            # Decode only XML text (entities included), not a tag or an attribute.
            token = tree(b"<t>" + match[2] + b"</t>").text
            if token not in values:
                return match[0]
            return match[1] + escape(values[token]).encode("utf-8") + match[3]
        updated = RUN.sub(replace, data)
        if updated != data:
            changed[name] = updated
    return changed


def verify(original, candidate, plan):
    _, a = read_package(original)
    _, b = read_package(candidate)
    values = {c["before"]: c["after"] for c in plan["changes"]}
    counts = Counter()
    changed = []
    if a.keys() != b.keys():
        raise ValueError("패키지 구성 변경")
    for name in a:
        if not SECTION.fullmatch(name):
            if a[name] != b[name]:
                raise ValueError("허용 범위 외 변경: " + name)
            continue
        def check(old, new):
            if (old.tag, old.attrib, old.tail, len(old)) != (new.tag, new.attrib, new.tail, len(new)):
                raise ValueError("문단/표/서식 구조 불일치")
            expected = old.text
            if old.tag == TEXT and not len(old) and expected in values:
                counts[expected] += 1
                expected = values[expected]
            if new.text != expected:
                raise ValueError("본문 수정 범위 불일치")
            for x, y in zip(old, new):
                check(x, y)
        check(tree(a[name]), tree(b[name]))
        if a[name] != b[name]:
            changed.append(name)
    if counts != Counter({c["before"]: c["matches"] for c in plan["changes"]}):
        raise ValueError("수정 건수 불일치")
    return {"status": "VERIFIED_STRUCTURE", "plan_digest": plan["digest"],
            "source_sha256": digest(original), "output_sha256": digest(candidate),
            "verified_matches": sum(counts.values()), "changed_parts": changed,
            "original_preserved": True, "visual_verification": False,
            "cached_preview_refreshed": False, "execution_authority": False}


def apply(source, pairs, output_dir, approval, phase):
    plan = preview(source, pairs, output_dir)
    from .approval_gate import approval_matches
    if not approval_matches(approval, plan["digest"]):
        raise ValueError("승인 해시가 현재 계획과 다릅니다.")
    if not output_dir.is_dir():
        raise ValueError("출력 폴더가 존재하지 않습니다.")
    original = source_bytes(source)
    if digest(original) != plan["source_sha256"]:
        raise ValueError("STALE_OBSERVATION")
    phase("plan")
    members, parts = read_package(original)
    phase("edit")
    changed = edit_parts(parts, replacements(pairs))
    buf = BytesIO()
    with ZipFile(buf, "w") as z:
        for member in members:
            z.writestr(member, changed.get(member.filename, parts[member.filename]))
    candidate = buf.getvalue()
    phase("verify")
    evidence = verify(original, candidate, plan)
    if source_bytes(source) != original:
        raise ValueError("STALE_OBSERVATION")
    # Publish in a fresh user-selected directory. The original is never opened
    # for writing. A receipt is written only after independent verification.
    job_dir = Path(tempfile.mkdtemp(prefix="blusil-document-", dir=output_dir))
    try:
        document = job_dir / "edited.hwpx"
        receipt = job_dir / "verification.json"
        document.write_bytes(candidate)
        if digest(document.read_bytes()) != evidence["output_sha256"]:
            raise ValueError("저장본 해시 불일치")
        evidence |= {"document": str(document), "receipt": str(receipt)}
        receipt.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    except BaseException:
        shutil.rmtree(job_dir)
        raise
    return evidence


def configure(parser):
    parser.add_argument("source", type=Path)
    parser.add_argument("--replace", nargs=2, metavar=("OLD", "NEW"), action="append")
    parser.add_argument("--request", help="로컬 AI에 자연어 수정 계획 요청")
    parser.add_argument("--list", action="store_true", help="편집 가능한 본문 텍스트와 등장 횟수")
    parser.add_argument("--output-dir", type=Path, default=Path.cwd())
    parser.add_argument("--approve", help="미리 확인한 수정 계획의 SHA-256")


def run(args):
    source, output_dir = args.source.expanduser().resolve(), args.output_dir.expanduser().resolve()
    request = getattr(args, "request", None)
    if request is not None:
        if args.replace or args.approve or args.list:
            raise ValueError("--request는 다른 수정 옵션과 함께 쓸 수 없습니다.")
        from .document_advisor import propose
        from .setup_wizard import local_config_for
        return propose(source, request, output_dir, config=local_config_for(args.state, "document"))
    if args.list:
        if args.replace or args.approve:
            raise ValueError("--list는 수정 옵션과 함께 쓸 수 없습니다.")
        _, parts = read_package(source_bytes(source))
        return {"source": str(source), "text_runs": [{"text": t, "matches": n} for t, n in texts(parts).items()]}
    if not args.replace:
        raise ValueError("--replace OLD NEW 또는 --list를 지정하세요.")
    if not args.approve:
        return preview(source, args.replace, output_dir)
    from .visual.loading import LoadingMotion
    motion = LoadingMotion()
    card = "문서 편집"
    with motion.running("document"):
        def phase(name):
            if name == "plan":
                motion.event("plan", ([{"id": card, "goal": "HWPX 실제 파일 편집"}], set()))
            elif name == "edit":
                motion.event("batch", [card])
            elif name == "verify":
                motion.event("card", (card, "PROPOSED"))
                motion.event("verify")
        try:
            result = apply(source, args.replace, output_dir, args.approve, phase)
        except (ValueError, OSError):
            motion.finish({"status": "FAILED"})
            raise
        motion.finish({"status": "VERIFIED_STRUCTURE", "verification": result})
    return result
