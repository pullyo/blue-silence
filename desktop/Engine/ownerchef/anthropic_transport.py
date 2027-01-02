"""Anthropic Messages API: one explicitly approved, answer-only request.

No automatic credential lookup, project context, tools, API proxy, fallback,
redirect, or retries. The caller supplies a trusted confirmation callback and
credential resolver; this is not a CLI adapter or an execution authority.
"""
from dataclasses import dataclass
import http.client
import ipaddress
import json
import queue
import re
import socket
import ssl
import threading
import time
import unicodedata
from uuid import uuid4

from .intent_router import validate_request
from .model_transport import (
    LANGUAGES, ROLES, MAX_ANSWER, MAX_REQUEST, MAX_RESPONSE, ANSWER_TIMEOUT,
    TransportFailure, _canonical, _sha, decode_json, read_json_body,
)

HOST = "api.anthropic.com"
PORT = 443
PATH = "/v1/messages"
VERSION = "2026-10-21"
ENDPOINT = f"https://{HOST}:{PORT}{PATH}"
CREDENTIAL_ENV = "ANTHROPIC_API_KEY"
MAX_TOKENS = 768
# Allow canonical native IDs, not provider prefixes or pre-4.6 moving aliases.
_MODEL = re.compile(r"claude-[a-z][a-z0-9]{0,31}-([0-9]+)(?:-([0-9]+))?(?:-([0-9]{8}))?")
_KEY = re.compile(r"sk-ant-api[0-9]{2}-[A-Za-z0-9_-]{8,500}")
_V6_UNICAST = ipaddress.IPv6Network("2000::/3")
_V6_EXCLUDED = tuple(ipaddress.IPv6Network(network) for network in (
    "2002::/16", "2001::/32", "64:ff9b::/96", "64:ff9b:1::/48",
))
_RESPONSE_FIELDS = frozenset({
    "id", "type", "role", "model", "content", "stop_reason", "stop_sequence",
    "stop_details", "container", "diagnostics", "usage",
})
_USAGE_FIELDS = frozenset({
    "input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens",
    "cache_creation", "output_tokens_details", "server_tool_use", "inference_geo",
    "service_tier", "speed",
})


@dataclass(frozen=True, slots=True)
class AnthropicProfile:
    role: str
    model: str
    credential_env: str = CREDENTIAL_ENV

    def __post_init__(self):
        if type(self.role) is not str or self.role not in ROLES:
            raise ValueError("Only specialist roles are supported.")
        match = _MODEL.fullmatch(self.model) if type(self.model) is str and len(self.model) <= 128 else None
        if not match or self.credential_env != CREDENTIAL_ENV:
            raise ValueError("Use a native Anthropic model ID and ANTHROPIC_API_KEY.")
        major, minor, dated = match.groups()
        if (int(major), int(minor or 0)) < (4, 6) and not dated:
            raise ValueError("An older model requires its dated canonical ID.")

    @property
    def endpoint(self):
        return ENDPOINT

    def metadata(self):
        return {"backend": "anthropic-api", "role": self.role, "model": self.model,
                "endpoint": ENDPOINT, "api_version": VERSION, "credential_env": CREDENTIAL_ENV}


@dataclass(frozen=True, slots=True)
class AnthropicAnswerRequest:
    profile: AnthropicProfile
    request: str
    language: str

    def __post_init__(self):
        if type(self.profile) is not AnthropicProfile or type(self.language) is not str or self.language not in LANGUAGES:
            raise ValueError("Invalid Anthropic answer profile or language.")
        validate_request(self.request)
        from .project_sol import _SECRET
        if _SECRET.search(self.request):
            raise ValueError("Potential credential in request; do not send secrets.")
        if len(self.body()) > MAX_REQUEST:
            raise ValueError("Anthropic answer exceeds request byte limit.")

    def body(self):
        system = (f"You are a Blue Silence {ROLES[self.profile.role]}. Reply in "
                  f"{LANGUAGES[self.language]}, unless the task specifically needs another language. "
                  "Answer only with useful text, examples or code. No tools, project files, memory or "
                  "skills are available. Do not claim to read, write, run, verify or send files or commands. "
                  "Be honest about uncertainty.")
        return _canonical({"model": self.profile.model, "system": system,
                           "messages": [{"role": "user", "content": self.request}],
                           "max_tokens": MAX_TOKENS, "stream": False})


@dataclass(frozen=True, slots=True)
class AnthropicReceipt:
    backend: str
    role: str
    model: str
    endpoint: str
    api_version: str
    profile_sha256: str
    invocation_id: str
    request_sha256: str
    response_sha256: str
    output_sha256: str
    started_ns: int
    ended_ns: int
    usage: dict[str, int]


@dataclass(frozen=True, slots=True)
class AnthropicResponse:
    text: str
    receipt: AnthropicReceipt


def preview_lines(profile, body):
    yield f"External answer-only request: POST {ENDPOINT} · API {VERSION} · model {profile.model} · {profile.role}."
    yield (f"YES authorizes exactly one paid-provider API request using the runtime "
           f"{CREDENTIAL_ENV} credential, never shown here. Provider retention/billing policies apply. "
           "No tools, project files, memory, fallback, retries or verification authority. "
           "Request text may appear in shell history/process arguments; do not enter secrets. "
           "Review the exact JSON payload (no key) below.")
    # ASCII-only canonical serialization avoids hidden terminal controls.
    yield from json.dumps(json.loads(body), ensure_ascii=True, indent=2).splitlines()


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TransportFailure("GENERATION_UNAVAILABLE")
    return remaining


def _resolve_target(deadline):
    """Bound DNS wait separately: an abandoned worker cannot connect or send."""
    result = queue.Queue(maxsize=1)

    def resolve():
        try:
            result.put(socket.getaddrinfo(HOST, PORT, type=socket.SOCK_STREAM))
        except OSError:
            result.put(None)

    threading.Thread(target=resolve, daemon=True).start()
    try:
        rows = result.get(timeout=_remaining(deadline))
    except queue.Empty:
        raise TransportFailure("GENERATION_UNAVAILABLE") from None
    for family, kind, proto, _, addr in rows or []:
        if family not in (socket.AF_INET, socket.AF_INET6) or kind != socket.SOCK_STREAM or addr[1] != PORT:
            continue
        try:
            ip = ipaddress.ip_address(addr[0])
        except ValueError:
            continue
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            continue
        if family == socket.AF_INET:
            if ip.version != 4 or len(addr) != 2:
                continue
        elif (ip.version != 6 or len(addr) != 4 or addr[2:] != (0, 0)
              or ip.scope_id is not None or ip.is_site_local or ip.ipv4_mapped is not None
              or ip not in _V6_UNICAST or any(ip in network for network in _V6_EXCLUDED)):
            continue
        # Rebuild the numeric sockaddr; never pass a DNS-supplied hostname.
        numeric = (str(ip), PORT) if ip.version == 4 else (str(ip), PORT, 0, 0)
        return family, kind, proto, numeric
    raise TransportFailure("GENERATION_UNAVAILABLE")


def _tls_context():
    # SSLContext directly, so SSLKEYLOGFILE does not opt us into key logging.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, deadline):
        super().__init__(HOST, PORT, timeout=_remaining(deadline), context=_tls_context())
        self.deadline = deadline
        self.timer = None
        self.expired = threading.Event()

    def connect(self):
        family, kind, proto, addr = _resolve_target(self.deadline)
        raw = socket.socket(family, kind, proto)
        tls = None
        try:
            raw.settimeout(_remaining(self.deadline))
            raw.connect(addr)
            raw.settimeout(_remaining(self.deadline))
            tls = self._context.wrap_socket(raw, server_hostname=HOST, do_handshake_on_connect=False)
            self.sock = tls

            def abort():
                self.expired.set()
                try:
                    tls.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            self.timer = threading.Timer(_remaining(self.deadline), abort)
            self.timer.daemon = True
            self.timer.start()
            tls.do_handshake()
            _remaining(self.deadline)
        except BaseException:
            if tls is not None:
                tls.close()
            raw.close()
            raise

    def finish(self):
        # http.client may close its connection before a close-delimited body
        # is consumed. Keep the deadline watchdog armed until body completion.
        if self.timer is not None:
            self.timer.cancel()
            self.timer.join()
            self.timer = None
        super().close()


def _post(body, credential):
    conn = None
    deadline = time.monotonic() + ANSWER_TIMEOUT
    try:
        conn = _PinnedHTTPSConnection(deadline)
        conn.request("POST", PATH, body=body,
                     headers={"x-api-key": credential, "anthropic-version": VERSION,
                              "Content-Type": "application/json", "Accept": "application/json",
                              "Accept-Encoding": "identity"})
        with conn.getresponse() as response:
            _remaining(deadline)
            if response.status in (401, 403):
                raise TransportFailure("AUTH_REQUIRED")
            if response.status != 200:
                raise TransportFailure("GENERATION_UNAVAILABLE")
            raw = read_json_body(response, max_bytes=MAX_RESPONSE)
            _remaining(deadline)
            return raw
    except TransportFailure:
        raise
    except (OSError, http.client.HTTPException, ValueError, OverflowError):
        raise TransportFailure("GENERATION_UNAVAILABLE") from None
    finally:
        if conn is not None:
            conn.finish()


def _parse(raw, profile, credential):
    try:
        value = decode_json(raw)
        if (type(value) is not dict or not set(value) <= _RESPONSE_FIELDS
                or not isinstance(value.get("id"), str) or not re.fullmatch(r"msg_[A-Za-z0-9_]{1,128}", value["id"])
                or value.get("type") != "message" or value.get("role") != "assistant"
                or value.get("model") != profile.model or value.get("stop_reason") != "end_turn"
                or value.get("stop_sequence") is not None or value.get("stop_details") is not None
                or any(value.get(k) is not None for k in ("container", "diagnostics"))):
            raise ValueError()
        blocks = value.get("content")
        if type(blocks) is not list or not 1 <= len(blocks) <= 32:
            raise ValueError()
        texts = []
        for block in blocks:
            if (type(block) is not dict or not set(block) <= {"type", "text", "citations"}
                    or block.get("type") != "text" or block.get("citations") not in (None, [])
                    or type(block.get("text")) is not str):
                raise ValueError()
            texts.append(block["text"])
        text = "\n".join(texts)
        if (not text.strip() or credential in text or len(text.encode("utf-8")) > MAX_ANSWER
                or any(unicodedata.category(c).startswith("C") and c not in "\n\t" for c in text)):
            raise ValueError()
        usage = value.get("usage")
        if type(usage) is not dict or not set(usage) <= _USAGE_FIELDS:
            raise ValueError()
        required = {"input_tokens", "output_tokens"}
        optional = {"cache_creation_input_tokens", "cache_read_input_tokens"}
        keys = required | (optional & usage.keys())
        if not required <= usage.keys() or any(type(usage[k]) is not int or not 0 <= usage[k] < 10**9 for k in keys):
            raise ValueError()
        # The selected schema recognizes only documented, passive token/count
        # reports and provider labels. Unexpected fields need a new review.
        for name, allowed, max_value in (
            ("server_tool_use", {"web_search_requests", "web_fetch_requests"}, 0),
            ("output_tokens_details", {"thinking_tokens"}, MAX_TOKENS),
            ("cache_creation", {"ephemeral_1h_input_tokens", "ephemeral_5m_input_tokens"}, 10**9 - 1),
        ):
            metadata = usage.get(name)
            if metadata is not None and (type(metadata) is not dict or not set(metadata) <= allowed
                    or any(type(v) is not int or not 0 <= v <= max_value for v in metadata.values())):
                raise ValueError()
        for name in ("inference_geo", "service_tier", "speed"):
            label = usage.get(name)
            if label is not None and (type(label) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", label)):
                raise ValueError()
        if usage["output_tokens"] > MAX_TOKENS:
            raise ValueError()
        return text, {k: usage[k] for k in sorted(keys)}
    except (ValueError, UnicodeError, RecursionError):
        raise TransportFailure("GENERATION_UNVERIFIED") from None


def complete(prepared, confirm, credential_resolver):
    """Preview exact immutable request; obtain one YES before resolving a key.

    The trusted controller must implement genuine user interaction in confirm;
    merely supplying a programmatic YES does not prove user authorization.
    """
    if type(prepared) is not AnthropicAnswerRequest:
        raise ValueError("An explicit Anthropic answer request is required.")
    profile = prepared.profile
    body = prepared.body()
    if confirm(profile, body) != "YES":
        raise TransportFailure("CANCELLED")
    try:
        key = credential_resolver(CREDENTIAL_ENV)
    except Exception:
        raise TransportFailure("AUTH_REQUIRED") from None
    if type(key) is not str or not _KEY.fullmatch(key):
        raise TransportFailure("AUTH_REQUIRED")
    started = time.monotonic_ns()
    raw = _post(body, key)
    ended = time.monotonic_ns()
    text, usage = _parse(raw, profile, key)
    if ended <= started:
        raise TransportFailure("GENERATION_UNVERIFIED")
    receipt = AnthropicReceipt("anthropic-api", profile.role, profile.model, ENDPOINT, VERSION,
                               _sha(_canonical(profile.metadata())), str(uuid4()), _sha(body), _sha(raw),
                               _sha(text.encode("utf-8")), started, ended, usage)
    return AnthropicResponse(text, receipt)
