"""Explicit, bounded answer-only transport for an OpenAI-compatible loopback model.

A response is untrusted text, not a tool proposal, independent verification, or
execution authority. The controller must obtain consent for the exact request
before calling this transport. No API keys, arbitrary hosts or fallback.
"""
from dataclasses import dataclass
import hashlib
import http.client
import json
import re
import socket
import threading
import time
import unicodedata
from uuid import uuid4

from .document_advisor import unique
from .intent_router import validate_request

MAX_RESPONSE = 65536
MAX_REQUEST = 8000
MAX_ANSWER = 8192
ANSWER_TIMEOUT = 90
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,255}")
ROLES = {"chat":"conversation assistant", "code":"coding assistant", "document":"document writing assistant",
         "reasoning":"analysis and reasoning assistant"}
LANGUAGES = {"ko":"Korean", "en":"English", "ja":"Japanese",
             "zh-TW":"Taiwan Traditional Chinese", "es":"Spanish",
             "fr":"French", "pt-BR":"Brazilian Portuguese"}


def valid_port(port):
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Invalid loopback port (1–65535).")
    return port


def valid_model_id(model):
    if not isinstance(model, str) or not MODEL_ID.fullmatch(model):
        raise ValueError("Invalid local endpoint model ID.")
    return model


def _canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("ascii")


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True, slots=True)
class LoopbackProfile:
    role: str
    port: int
    model: str

    def __post_init__(self):
        if not isinstance(self.role,str) or self.role not in ROLES:
            raise ValueError("Unsupported loopback answer role.")
        valid_port(self.port)
        valid_model_id(self.model)

    @property
    def endpoint(self):
        return f"http://127.0.0.1:{self.port}"

    def metadata(self):
        return {"backend":"local-endpoint", "role":self.role, "port":self.port,
                "model":self.model, "endpoint":self.endpoint}


@dataclass(frozen=True, slots=True)
class AnswerRequest:
    profile: LoopbackProfile
    request: str
    language: str

    def __post_init__(self):
        if (not isinstance(self.profile, LoopbackProfile) or not isinstance(self.language,str)
                or self.language not in LANGUAGES):
            raise ValueError("Invalid loopback answer profile or language.")
        validate_request(self.request)
        # Use the existing common-pattern credential screen. This is only a
        # heuristic; the exact consent preview is still required.
        from .project_sol import _SECRET
        if _SECRET.search(self.request):
            raise ValueError("Potential credential in request; do not send secrets to a model.")
        if len(self.body()) > MAX_REQUEST:
            raise ValueError("Local answer request exceeds byte limit.")

    def body(self):
        role, language = ROLES[self.profile.role], LANGUAGES[self.language]
        system = (f"You are a Blue Silence {role}. Reply in {language}, unless the task specifically needs "
                  "another language. This is answer-only: no tools, project files, skills, or memory are "
                  "available. Give useful concise text, examples or code, but do not claim to read, modify, "
                  "test, execute, verify or send files or commands. Be honest about uncertainty.")
        return _canonical({"model":self.profile.model,
                           "messages":[{"role":"system","content":system},
                                       {"role":"user","content":self.request}],
                           "temperature":0.3, "max_tokens":768, "stream":False})


@dataclass(frozen=True, slots=True)
class AnswerReceipt:
    backend: str
    role: str
    model: str
    endpoint: str
    profile_sha256: str
    invocation_id: str
    request_sha256: str
    response_sha256: str
    output_sha256: str
    started_ns: int
    ended_ns: int
    usage: dict[str, int] | None


@dataclass(frozen=True, slots=True)
class AnswerResponse:
    text: str
    receipt: AnswerReceipt


class TransportFailure(ValueError):
    """Generic status only; never expose a remote error body or address override."""


def preview_lines(profile, body):
    yield (f"Answer-only transfer to {profile.endpoint} · POST /v1/chat/completions · "
           f"model {profile.model} · specialist {profile.role}.")
    yield ("Loopback may be a proxy to a remote service; review the exact payload below for "
           "private data, possible external transfer or cost. No project files, tools, or credentials. "
           "Command-line request text may already be visible in shell history or process arguments; do not enter secrets. "
           "YES authorizes one GET /v1/models preflight and at most one POST of this payload; no fallback.")
    rendered = json.dumps(json.loads(body), ensure_ascii=False, indent=2)
    escaped = ''.join(json.dumps(c, ensure_ascii=True)[1:-1]
                      if c != '\n' and (unicodedata.category(c).startswith('C') or c in '\u2028\u2029')
                      else c for c in rendered)
    yield from escaped.split('\n')


def read_json_body(response, *, max_bytes, require_content_type=True):
    """Read one unencoded, unambiguously framed, bounded JSON body.

    Legacy discovery/probe endpoints may omit Content-Type; if they declare
    one, it must be application/json. Answer requests require the declaration.
    Strict JSON decoding and the operation's schema are checked separately.
    """
    lengths = response.headers.get_all("Content-Length", [])
    transfers = response.headers.get_all("Transfer-Encoding", [])
    types = response.headers.get_all("Content-Type", [])
    encodings = response.headers.get_all("Content-Encoding", [])
    invalid_encoding = encodings and (len(encodings)!=1 or encodings[0].lower()!="identity")
    invalid_framing = (len(lengths)>1 or len(transfers)>1
                       or transfers and (lengths or transfers[0].lower()!="chunked"))
    invalid_type = ((not types and require_content_type) or len(types)>1
                    or types and types[0].partition(';')[0].strip().lower()!="application/json")
    if invalid_encoding or invalid_framing or invalid_type:
        raise TransportFailure("GENERATION_UNVERIFIED")
    declared = None
    if lengths:
        if not re.fullmatch(r"[0-9]{1,10}", lengths[0]):
            raise TransportFailure("GENERATION_UNVERIFIED")
        declared = int(lengths[0])
        if not 0 < declared <= max_bytes:
            raise TransportFailure("GENERATION_UNVERIFIED")
    raw = response.read(max_bytes + 1)
    if (response.length not in (None, 0) or not 0 < len(raw) <= max_bytes
            or declared is not None and declared != len(raw)):
        raise TransportFailure("GENERATION_UNVERIFIED")
    return raw


def _read_response(profile, body):
    """Only one fixed numeric loopback address, no DNS-configured hosts or proxies."""
    conn = http.client.HTTPConnection("127.0.0.1", profile.port, timeout=ANSWER_TIMEOUT)
    deadline = time.monotonic() + ANSWER_TIMEOUT
    timer = None
    expired = threading.Event()
    try:
        conn.connect()
        sock = conn.sock
        remaining = deadline - time.monotonic()
        if sock is None or remaining <= 0:
            raise TransportFailure("GENERATION_UNAVAILABLE")
        def stop():
            expired.set()
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        timer = threading.Timer(remaining, stop)
        timer.daemon = True
        timer.start()
        conn.request("POST", "/v1/chat/completions", body=body,
                     headers={"Content-Type":"application/json", "Accept":"application/json",
                              "Accept-Encoding":"identity"})
        with conn.getresponse() as response:
            if expired.is_set() or time.monotonic() >= deadline:
                raise TransportFailure("GENERATION_UNAVAILABLE")
            if response.status in (401, 403):
                raise TransportFailure("AUTH_REQUIRED")
            if response.status != 200:
                raise TransportFailure("GENERATION_UNAVAILABLE")
            raw = read_json_body(response,max_bytes=MAX_RESPONSE)
            if expired.is_set() or time.monotonic() >= deadline:
                raise TransportFailure("GENERATION_UNAVAILABLE")
            return raw
    except TransportFailure:
        raise
    except (OSError, http.client.HTTPException, ValueError, OverflowError):
        raise TransportFailure("GENERATION_UNAVAILABLE") from None
    finally:
        if timer is not None:
            timer.cancel()
            timer.join()
        conn.close()


def _reject_constant(_):
    raise ValueError("Invalid JSON constant")


def decode_json(raw):
    return json.loads(raw.decode("utf-8"),object_pairs_hook=unique,parse_constant=_reject_constant)


def _usage(value):
    keys = {"prompt_tokens", "completion_tokens", "total_tokens"}
    if (type(value) is not dict or not keys <= value.keys()
            or any(type(value[k]) is not int or not 0 <= value[k] < 10**9 for k in keys)
            or value["prompt_tokens"] + value["completion_tokens"] != value["total_tokens"]):
        # Some compatible endpoints omit usage or expose only partial metadata.
        return None
    return {key:value[key] for key in sorted(keys)}


def _tool_activity(mapping):
    return (mapping.get("tool_calls") not in (None, []) or mapping.get("function_call") is not None
            or mapping.get("tool_call_id") is not None)


def _parse_answer(raw, profile):
    try:
        value = decode_json(raw)
        if type(value) is not dict or value.get("model") != profile.model or _tool_activity(value):
            raise ValueError("Wrong model")
        choices = value.get("choices")
        if type(choices) is not list or len(choices) != 1 or type(choices[0]) is not dict:
            raise ValueError("One complete choice required")
        choice = choices[0]; message = choice.get("message")
        if (type(choice.get("index")) is not int or choice["index"] != 0 or choice.get("finish_reason") != "stop"
                or _tool_activity(choice) or choice.get("delta") is not None
                or type(message) is not dict or message.get("role") != "assistant" or _tool_activity(message)):
            raise ValueError("Unexpected choice or tool activity")
        text = message.get("content")
        if (not isinstance(text,str) or not text.strip() or len(text.encode("utf-8")) > MAX_ANSWER
                or any(unicodedata.category(c).startswith('C') and c not in '\n\t' for c in text)):
            raise ValueError("Invalid or oversized answer text")
        return text, _usage(value.get("usage"))
    except (ValueError, UnicodeError, RecursionError):
        raise TransportFailure("GENERATION_UNVERIFIED") from None


def complete(prepared):
    """Complete a previously previewed immutable answer request exactly once."""
    if not isinstance(prepared, AnswerRequest):
        raise ValueError("An explicit answer request is required.")
    profile = prepared.profile
    body = prepared.body()
    started = time.monotonic_ns()
    raw = _read_response(profile, body)
    ended = time.monotonic_ns()
    text, usage = _parse_answer(raw, profile)
    if ended <= started:
        raise TransportFailure("GENERATION_UNVERIFIED")
    receipt = AnswerReceipt("local-endpoint",profile.role,profile.model,profile.endpoint,
                            _sha(_canonical(profile.metadata())),str(uuid4()),_sha(body),_sha(raw),
                            _sha(text.encode("utf-8")),started,ended,usage)
    return AnswerResponse(text,receipt)
