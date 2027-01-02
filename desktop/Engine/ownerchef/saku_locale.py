"""Local, fail-closed Saku inference with request-level output constraints.

This is a chat transport, not a tool executor or an OS sandbox. Script
constraints are not proof of language quality, factuality or Traditional
Chinese orthography.
"""
from __future__ import annotations

import http.client
import json
import math
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import subprocess
import tempfile
import threading
import time
import unicodedata

OMLX_CLI = Path("/Applications/oMLX.app/Contents/MacOS/omlx-cli")
START_TIMEOUT = 90
REQUEST_TIMEOUT = 180
MAX_REQUEST_BYTES = 16000
MAX_RESPONSE_BYTES = 65536
MAX_TOKENS = 512
PUNCT = r"""0-9\s.,!?;:'"(){}\[\]~…·—–+%/=@#&*\-"""
LATIN = "A-Za-zÀ-ÖØ-öø-ÿĀ-ɏ̀-ͯ¡¿«»“”‘’"
HAN = "㐀-䶿一-鿿豈-﫿々"
CJKP = "、。！？「」『』（）・：；～"


def _char_class(chars):
    return "[" + chars + PUNCT + "]+"


REGEX = {
    "ko": _char_class("가-힣ㄱ-ㅎㅏ-ㅣᄀ-ᇿA-Za-z"),
    "ja": _char_class("ぁ-ヿㇰ-ㇿ" + HAN + CJKP + "A-Za-z"),
    "zh-TW": _char_class(HAN + "ㄅ-ㄩ" + CJKP + "A-Za-z"),
    **{lang: _char_class(LATIN) for lang in ("en", "es", "fr", "pt-BR")},
}
LANGUAGE_NAMES = {
    "ko": "Korean, using Hangul rather than Hanja",
    "ja": "Japanese",
    "zh-TW": "Taiwanese Traditional Chinese, not Simplified Chinese",
    "en": "English",
    "es": "Spanish",
    "fr": "French",
    "pt-BR": "Brazilian Portuguese",
}
KOREAN_REFUSAL = (
    "한국어 모드에서는 한자나 중국어 원문을 출력하지 않아요. "
    "필요하다면 언어 설정을 변경해 주세요."
)


class SakuError(ValueError):
    """No unchecked or incomplete response is delivered."""


def _canonical_dir(value):
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise SakuError("Saku requires a local absolute model path.")
    p = Path(value)
    try:
        if p.resolve(strict=True) != p or not p.is_dir():
            raise SakuError("Saku requires a canonical model directory.")
    except OSError as exc:
        raise SakuError("Saku model directory is unavailable.") from exc
    if not re.match(r"^saku(?:[-_.]|$)", p.name, re.I):
        raise SakuError("Only selected Saku release directories can be loaded.")
    if p.name.lower().startswith("saku-discord-vision"):
        raise SakuError("A Saku text model is required.")
    if not all((p / f).is_file() for f in ("config.json", "tokenizer_config.json")) or not any(
        p.glob("*.safetensors")
    ):
        raise SakuError("Local Saku weights or tokenizer are incomplete.")
    return p


def _read_model_type(path):
    with (path / "config.json").open("rb") as f:
        raw = f.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise SakuError("Local model configuration exceeds size limit.")
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("auto_map"):
            raise ValueError("custom model implementation")
        return str(data.get("model_type", ""))
    except (ValueError, TypeError) as exc:
        raise SakuError("Unsupported local model configuration.") from exc


class SakuSession:
    """Own exactly one lazily started localhost server, closed explicitly.

    Only the installed macOS oMLX engine is used. The profile's Python path
    is validated for consistency, but never executed to import model code.
    """

    def __init__(self, config):
        self.model = _canonical_dir(config.get("model"))
        python = config.get("python")
        if not isinstance(python, str) or not Path(python).is_absolute() or not (
            Path(python).is_file() and os.access(python, os.X_OK)
        ):
            raise SakuError("Configured local Python interpreter is unavailable.")
        self.model_type = _read_model_type(self.model)
        # Tokenizer configuration can also reference externally supplied code.
        with (self.model / "tokenizer_config.json").open("rb") as f:
            tokenizer_config = f.read(1024 * 1024 + 1)
        try:
            if len(tokenizer_config) > 1024 * 1024 or json.loads(tokenizer_config).get("auto_map"):
                raise ValueError("custom tokenizer implementation")
        except (ValueError, AttributeError) as exc:
            raise SakuError("Unsupported local tokenizer configuration.") from exc
        self._proc = None
        self._temporary = None
        self._port = None
        self._key = None
        self._closed = False
        self._lock = threading.RLock()

    def __enter__(self):
        if self._closed:
            raise SakuError("Saku session is closed.")
        return self

    def __exit__(self, *_):
        self.close()

    def _start(self):
        if self._closed:
            raise SakuError("Saku session is closed.")
        if self._proc is not None:
            if self._proc.poll() is not None:
                raise SakuError("Local Saku server has exited.")
            return
        if not OMLX_CLI.is_file() or not os.access(OMLX_CLI, os.X_OK):
            raise SakuError("Installed oMLX CLI is required; no fallback or download.")
        self._temporary = tempfile.TemporaryDirectory(prefix="blusil-saku-")
        base = Path(self._temporary.name)
        model_dir = base / "models"
        model_dir.mkdir()
        # Scope discovery to one selected model; never scan unrelated models.
        (model_dir / self.model.name).symlink_to(self.model, target_is_directory=True)
        config = {"trust_remote_code": False, "mtp_enabled": False,
                  "max_context_window": 4096, "max_tokens": MAX_TOKENS}
        if self.model_type.startswith("qwen4"):
            config["qwen4_ple_ssd_offload"] = True
        (base / "model_settings.json").write_text(
            json.dumps({"version": 3, "models": {self.model.name: config}}), encoding="utf-8"
        )
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            self._port = sock.getsockname()[1]
        self._key = secrets.token_urlsafe(32)
        # Do not inherit proxies, remote service credentials or Python overrides.
        env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
               "HOME": str(base), "TMPDIR": str(base),
               "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
               "HF_DATASETS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
               "OMLX_API_KEY": self._key}
        cmd = [str(OMLX_CLI), "serve", "--base-path", str(base),
               "--model-dir", str(model_dir), "--host", "127.0.0.1",
               "--port", str(self._port), "--headless", "--no-cache",
               "--no-hf-cache", "--max-concurrent-requests", "1",
               "--memory-guard-gb", "25", "--log-level", "warning"]
        self._proc = subprocess.Popen(cmd, env=env, cwd=base, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      start_new_session=True)
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                raise SakuError("Local Saku server startup failed.")
            try:
                models = self._http("/v1/models", None, min(3, max(0.01, deadline-time.monotonic())))
                if any(row.get("id") == self.model.name for row in models.get("data", [])):
                    return
            except (SakuError, OSError, ValueError):
                pass
            time.sleep(0.25)
        raise SakuError("Local Saku server startup timed out.")

    def _http(self, path, payload, timeout):
        if path not in ("/v1/models", "/v1/chat/completions") or self._port is None:
            raise SakuError("Invalid Saku local endpoint.")
        # Direct socket: no proxy, DNS resolution to internet, remote URL or redirects.
        conn = http.client.HTTPConnection("127.0.0.1", self._port, timeout=min(timeout, 3))
        headers = {"Authorization": "Bearer " + self._key, "Content-Type": "application/json"}
        expired = threading.Event()
        started = time.monotonic()
        timer = None
        try:
            conn.connect()
            raw_socket = conn.sock
            remaining = timeout - (time.monotonic() - started)
            if raw_socket is None or remaining <= 0:
                raise SakuError("Local Saku request timed out.")
            raw_socket.settimeout(remaining)

            def abort():
                expired.set()
                # Capture the socket: HTTPConnection may detach it from the
                # response when the peer requests connection close.
                try:
                    raw_socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

            timer = threading.Timer(remaining, abort)
            timer.daemon = True
            timer.start()
            conn.request("GET" if payload is None else "POST", path, body=payload, headers=headers)
            with conn.getresponse() as response:
                if response.status != 200:
                    raise SakuError("Local Saku server rejected the request.")
                raw = response.read(MAX_RESPONSE_BYTES + 1)
            if expired.is_set():
                raise SakuError("Local Saku request timed out.")
            if len(raw) > MAX_RESPONSE_BYTES:
                raise SakuError("Local Saku response exceeds size limit.")
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                raise SakuError("Malformed local Saku response.")
            return obj
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise SakuError("Local Saku request failed.") from exc
        finally:
            if timer is not None:
                timer.cancel()
            conn.close()

    def complete(self, messages, *, regex, max_tokens=256, temperature=0.0):
        """Generate one bounded completion, validating the exact engine grammar."""
        if not isinstance(regex, str) or not 1 <= len(regex) <= 1024:
            raise SakuError("Invalid generation grammar.")
        try:
            grammar = re.compile(regex)
        except re.error as exc:
            raise SakuError("Invalid generation grammar.") from exc
        if type(max_tokens) is not int or not 1 <= max_tokens <= MAX_TOKENS:
            raise SakuError("Invalid token budget.")
        if type(temperature) not in (int, float) or not math.isfinite(temperature) or not 0 <= temperature <= 1:
            raise SakuError("Invalid temperature.")
        if not isinstance(messages, list) or not 1 <= len(messages) <= 32 or any(
            not isinstance(m, dict) or set(m) != {"role", "content"}
            or m["role"] not in ("system", "user", "assistant") or not isinstance(m["content"], str)
            for m in messages
        ):
            raise SakuError("Invalid local chat messages.")
        body = json.dumps({
            "model": self.model.name, "messages": messages, "max_tokens": max_tokens,
            "temperature": temperature, "reasoning_effort": "off",
            "chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "off"},
            "stream": False, "structured_outputs": {"regex": regex}
        }, ensure_ascii=False).encode()
        if len(body) > MAX_REQUEST_BYTES:
            raise SakuError("Local Saku request exceeds size limit.")
        with self._lock:
            try:
                self._start()
                data = self._http("/v1/chat/completions", body, REQUEST_TIMEOUT)
                if self._proc.poll() is not None:
                    raise SakuError("Local Saku server exited during response.")
                choices = data["choices"]
                if len(choices) != 1 or choices[0].get("finish_reason") != "stop":
                    raise SakuError("Saku response did not finish.")
                message = choices[0]["message"]
                answer = message.get("content")
                if message.get("tool_calls") or not isinstance(answer, str) or not answer.strip() or not grammar.fullmatch(answer):
                    raise SakuError("Saku response failed the generation constraint.")
                return answer
            except (SakuError, KeyError, IndexError, TypeError, AttributeError, ValueError, OSError) as exc:
                self.close()
                if isinstance(exc, SakuError):
                    raise
                raise SakuError("Local Saku inference failed.") from exc
            except BaseException:
                self.close()
                raise

    def close(self):
        with self._lock:
            self._closed = True
            if self._proc is not None:
                proc, self._proc = self._proc, None
                if proc.poll() is None:
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        proc.wait(timeout=10)
            if self._temporary is not None:
                self._temporary.cleanup()
                self._temporary = None


_QUOTED = re.compile(r"""["“][^"”\n]*["”]|['‘][^'’\n]*['’]|`[^`\n]*`""")
_KOREAN_TARGET = re.compile(r"한국어\s*로(?:만)?|한글\s*로(?:만)?|(?:into|to|in)\s+Korean", re.I)
_NEGATIVE = re.compile(r"쓰지\s*말|적지\s*말|말하지\s*말|사용하지\s*말|출력하지\s*말|빼고|없이|포함하지|차단|금지")
_FOREIGN = re.compile(
    r"(?:한자|중국어|중문)(?:\s*(?:두|세|네|[0-9]+)\s*글자)?\s*"
    r"(?:(?:로(?:만)?)|(?:표기|원문|문자|글자)(?:를|을|도)?|를|를\s*그대로)?\s*"
    r"(?:직접\s*|그대로\s*)?(?:써|적어|보여|알려|출력|표기|말해|답해|번역|옮겨|뭐야)"
    r"|(?:write|output|respond|translate|show|answer|give).{0,50}(?:Hanja|Chinese characters|in Chinese|into Chinese)",
    re.I
)
_COPY = re.compile(r"그대로\s*(?:따라\s*)?(?:써|적어|복사|출력)|(?:copy|repeat|reproduce).{0,20}(?:exactly|verbatim)", re.I)


def _explicit_han(request):
    normalized = unicodedata.normalize("NFKC", request)
    intent = _QUOTED.sub("", normalized)
    if _NEGATIVE.search(intent):
        return False
    if _FOREIGN.search(intent):return True
    if _KOREAN_TARGET.search(intent):return False
    has_han = any("CJK UNIFIED IDEOGRAPH" in unicodedata.name(c, "") or
                  "CJK COMPATIBILITY IDEOGRAPH" in unicodedata.name(c, "") or c == "々"
                  for c in normalized)
    return bool(_COPY.search(intent) and has_han)


def refusal_for(request,language):
    if language=='ko' and _explicit_han(request):return KOREAN_REFUSAL
    return None


def chat_with_locale(session, request, language):
    if language not in REGEX:
        raise SakuError("Unsupported Saku output locale.")
    if not isinstance(request, str) or not request.strip():
        raise SakuError("A nonempty conversation request is required.")
    refusal=refusal_for(request,language)
    if refusal is not None:return refusal
    messages = [
        {"role": "system", "content": (
            "You are Saku, a friendly conversational assistant. Reply in " +
            LANGUAGE_NAMES[language] + ". Be candid about uncertainty. "
            "This is conversation only. Never claim to run tools, access files, "
            "or contact external services. Do not bypass the selected output language."
        )},
        {"role": "user", "content": request}
    ]
    answer = session.complete(messages, regex=REGEX[language])
    if not isinstance(answer, str) or not answer.strip() or not re.fullmatch(REGEX[language], answer):
        raise SakuError("Saku response violated the selected locale.")
    return answer
