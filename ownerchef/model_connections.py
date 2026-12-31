"""Connection checks, explicit synthetic probes and consented loopback specialist answers."""
from __future__ import annotations

from dataclasses import asdict
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import threading
import time

from . import setup_wizard as setup
from . import anthropic_transport, model_transport, codex_sol
from .model_transport import MODEL_ID as MODEL_ID, valid_model_id, valid_port

MAX_RESPONSE = 65536
MAX_MODELS = 128
TIMEOUT = 2


def discover_local(port):
    """GET one fixed loopback route, no DNS, proxies, redirects or credentials."""
    port = valid_port(port)
    base = {"endpoint": f"http://127.0.0.1:{port}", "generation_verified": False}
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=TIMEOUT)
    timer = None
    deadline = time.monotonic() + TIMEOUT
    try:
        conn.connect()
        sock = conn.sock
        remaining = deadline - time.monotonic()
        if sock is None or remaining <= 0:
            raise OSError("No socket or deadline exceeded")
        # Bound total connect/request/read time even for a server dripping bytes.
        expired_event = threading.Event()
        def expired():
            expired_event.set()
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        timer = threading.Timer(remaining, expired)
        timer.daemon = True
        timer.start()
        conn.request("GET", "/v1/models", headers={"Accept": "application/json", "Accept-Encoding": "identity"})
        with conn.getresponse() as response:
            if expired_event.is_set() or time.monotonic() >= deadline:
                raise ValueError("Local endpoint exceeded deadline")
            if response.status in (401, 403):
                return base | {"status": "AUTH_REQUIRED"}
            if response.status != 200:
                return base | {"status": "UNAVAILABLE", "reason": "LOCAL_ENDPOINT_HTTP_STATUS"}
            raw = model_transport.read_json_body(response,max_bytes=MAX_RESPONSE,require_content_type=False)
            if expired_event.is_set() or time.monotonic() >= deadline:
                raise ValueError("Local endpoint exceeded deadline")
        value = model_transport.decode_json(raw)
        rows = value.get("data") if isinstance(value, dict) else None
        if not isinstance(rows, list) or len(rows) > MAX_MODELS:
            raise ValueError("Unexpected model list")
        models = [valid_model_id(row.get("id")) if isinstance(row, dict) else valid_model_id(None) for row in rows]
        if len(set(models)) != len(models):
            raise ValueError("Duplicate model IDs")
    except (OSError, http.client.HTTPException, ValueError, UnicodeError, RecursionError):
        return base | {"status": "UNAVAILABLE", "reason": "LOCAL_ENDPOINT_PROBE_FAILED"}
    finally:
        if timer is not None:
            timer.cancel()
            timer.join()
        conn.close()
    return base | {"status": "CONNECTED", "models": models}


def _executable(path):
    try:
        return bool(path and Path(path).is_absolute() and Path(path).is_file() and os.access(path, os.X_OK))
    except (OSError, ValueError, TypeError):
        return False


def _configured_cli(row, command):
    selected = row.get("executable")
    detected = shutil.which(command)
    if not _executable(selected):
        return "UNBOUND" if _executable(detected) else "NOT_INSTALLED"
    # Do not execute a path merely because a settings file calls it Codex.
    # Probe only a configured binary matching the installed command on PATH.
    try:
        if not _executable(detected) or Path(selected).resolve(strict=True) != Path(detected).resolve(strict=True):
            return "UNVERIFIED_PATH"
    except (OSError, ValueError):
        return "UNVERIFIED_PATH"
    return "INSTALLED"


def _probe_codex(executable, *, sol):
    """Use the existing bounded official CLI transport. Never emit raw auth output."""
    from . import codex_sol
    try:
        transport = codex_sol.CodexTransport(executable)
        if sol:
            transport.authenticate()
            return "LOCAL_LOGIN_CONFIRMED"
        with tempfile.TemporaryDirectory(prefix="blusil-codex-status-", dir="/tmp") as directory:
            code, out, err = codex_sol._process([str(transport.executable), "login", "status"],
                                                cwd=directory, env=transport.env, timeout=10, limit=8192)
        lines = [line.strip() for line in (out + b"\n" + err).splitlines()
                 if line.strip().startswith((b"Logged in", b"Not logged in"))]
        if code == 0 and lines == [b"Logged in using ChatGPT"]:
            return "LOCAL_LOGIN_CONFIRMED"
        if code != 0 and lines == [b"Not logged in"]:
            return "LOGIN_REQUIRED"
    except codex_sol.Failure as exc:
        if sol and str(exc) == "CODEX_CHATGPT_LOGIN_REQUIRED":
            return "LOGIN_REQUIRED_OR_UNCONFIRMED"
    except (OSError, ValueError):
        pass
    return "UNVERIFIED"


def _profile(role, row, *, probe):
    backend = row["backend"]
    result = {"backend": backend, "adapter": "PENDING", "availability": "UNVERIFIED",
              "authentication": "NOT_APPLICABLE", "connection": "UNVERIFIED", "generation_verified": False,
              "model_support": "UNVERIFIED", "execution_verified": False}
    if backend == "disabled":
        return result | {"adapter": "NONE", "availability": "DISABLED", "model_support": "NOT_APPLICABLE"}
    if backend == "local":
        result["adapter"] = "BUILTIN"
        try:
            config = setup._local_profile(row, role)
        except (OSError, ValueError):
            return result | {"availability": "FILES_UNAVAILABLE"}
        result["model"] = Path(config["model"]).name
        result["availability"] = "FILES_AVAILABLE"
        if role == "chat":
            from .saku_locale import OMLX_CLI, SakuSession
            result["runtime"] = "INSTALLED" if _executable(OMLX_CLI) else "NOT_INSTALLED"
            if probe:
                try:
                    # Constructor checks metadata only. No server start/model load.
                    with SakuSession(config):
                        pass
                    result["local_metadata"] = "CHECKED"
                except (OSError, ValueError, TypeError, AttributeError):
                    result["local_metadata"] = "INVALID"
        else:
            result["runtime"] = "MLX_DEPENDENCIES_UNVERIFIED"
        return result
    if backend in ("codex-sol", "codex-cli", "claude-cli"):
        command = "claude" if backend == "claude-cli" else "codex"
        result["adapter"] = "BUILTIN" if backend == "codex-sol" else "PENDING"
        result["availability"] = _configured_cli(row, command)
        result["authentication"] = "UNVERIFIED"
        if backend == "codex-sol":
            result["model"] = row.get("model",codex_sol.MODEL)
            result["model_support"] = "ADAPTER_SUPPORTED_ACCOUNT_UNVERIFIED"
            result["capability"] = "SCOPED_PROJECT_PROPOSAL_AND_REVIEW"
        else:
            result["model_support"] = "ADAPTER_NOT_IMPLEMENTED"
        if probe and result["availability"] == "INSTALLED":
            if command == "codex":
                result["authentication"] = _probe_codex(row["executable"], sol=backend == "codex-sol")
                if result["authentication"] == "LOCAL_LOGIN_CONFIRMED":
                    result["connection"] = "LOCAL_AUTH_CHECKED"
                    # Sol also checks the transport's required disabled features.
                    result["transport_preflight"] = "PASSED" if backend == "codex-sol" else "PENDING_ADAPTER"
            else:
                result["authentication"] = "LOCAL_STATUS_CHECK_UNSUPPORTED"
        return result
    if backend == "api":
        # Enumerate environment names only: no secret value is fetched or printed.
        present = row["env_key"] in set(os.environ.keys())
        return result | {"availability": "CREDENTIAL_REFERENCE_PRESENT" if present else "CREDENTIAL_REFERENCE_MISSING",
                         "credential_reference_present": present, "authentication": "UNVERIFIED"}
    if backend == "anthropic-api":
        profile = anthropic_transport.AnthropicProfile(role,row["model"],row["env_key"])
        return result | {"adapter":"ANSWER_ONLY", "model":profile.model,
                         "availability":"CONFIGURED_ONLY", "endpoint":profile.endpoint,
                         "authentication":"UNVERIFIED", "credential_env":profile.credential_env,
                         "probe_supported":False, "model_support":"ANSWER_ADAPTER_ACCOUNT_UNVERIFIED"}
    if backend == "local-endpoint":
        result["model"] = row["model"]
        result["adapter"] = "ANSWER_AND_SCOPED_PROPOSAL" if role=="code" else "ANSWER_ONLY"
        result["endpoint"] = f'http://127.0.0.1:{row["port"]}'
        if probe:
            observation = discover_local(row["port"])
            result["availability"] = observation["status"]
            if observation["status"] == "CONNECTED":
                result["connection"] = ("LOCAL_CONNECTED" if row["model"] in observation["models"]
                                        else "MODEL_NOT_FOUND")
                result["model_support"] = "ADVERTISED_GENERATION_UNVERIFIED" if row["model"] in observation["models"] else "MODEL_NOT_FOUND"
            elif observation["status"] == "AUTH_REQUIRED":
                result["authentication"] = "AUTH_REQUIRED"
        return result
    raise ValueError("Unsupported model connection profile")


def status(state, *, probe=False):
    cfg = setup.load_settings(state)
    supported={"codex-sol":[codex_sol.MODEL]}
    if cfg is None:
        return {"supported_models":supported,"status": "NOT_CONFIGURED", "profiles": {}, "pending_profiles": {}, "execution_authority": False}
    return {"supported_models":supported,"status": "CONFIGURED", "probe": probe, "execution_authority": False,
            "network_enabled": False, "automatic_api_fallback": False,
            "profiles": {role: _profile(role, cfg["models"][role], probe=probe) for role in setup.ROLES},
            "pending_profiles": {role: _profile(role, row, probe=probe)
                                 for role, row in cfg.get("pending_connections", {}).items()}}


def require_codex_profile(state):
    cfg=setup.load_settings(state)
    row=cfg["models"]["code"] if cfg else {}
    if row.get("backend")!="codex-sol" or row.get("model",codex_sol.MODEL)!=codex_sol.MODEL:
        raise ValueError("CODEX_PROFILE_REQUIRED: register supported model explicitly; no fallback")
    if _configured_cli(row,"codex")!="INSTALLED":
        raise ValueError("CODEX_EXECUTABLE_UNVERIFIED: reconnect exact installed CLI")
    return row["executable"]


def connect_codex(state, executable, model, *, activate=False):
    if model!=codex_sol.MODEL:
        raise ValueError("Unsupported Codex model; other coding models are not yet supported")
    row={"backend":"codex-sol","executable":setup._plain(executable,4096),"model":model}
    if _configured_cli(row,"codex")!="INSTALLED":
        raise ValueError("Choose the absolute executable matching installed Codex on PATH")
    cfg=setup.load_settings(state)
    if cfg is None:
        raise ValueError("Run blusil setup before selecting a code profile")
    row["executable"]=str(Path(executable).resolve(strict=True))
    report={"status":"PREVIEW","role":"code","model":model,"executable":row["executable"],
            "previous_backend":cfg["models"]["code"]["backend"],"authentication":"UNVERIFIED",
            "model_support":"ADAPTER_SUPPORTED_ACCOUNT_UNVERIFIED","generation_verified":False,
            "execution_verified":False,"execution_authority":False,"automatic_api_fallback":False}
    if activate:
        if _configured_cli(row,"codex")!="INSTALLED":raise ValueError("Executable changed")
        setup.save_settings(state,cfg|{"models":cfg["models"]|{"code":row}},expected=cfg)
        report["status"]="CONFIGURED"
    return report


def connect_local(state, role, port, model):
    if role not in setup.ROLES:
        raise ValueError("Unsupported loopback connection role.")
    port, model = valid_port(port), valid_model_id(model)
    cfg = setup.load_settings(state)
    if cfg is None:
        raise ValueError("Run blusil setup before registering a specialist connection.")
    observation = discover_local(port)
    if observation["status"] != "CONNECTED" or model not in observation["models"]:
        raise ValueError("Selected local model was not found; settings unchanged.")
    row = {"backend": "local-endpoint", "port": port, "model": model, "status": "pending-adapter"}
    # A discovered endpoint is not an active inference adapter. Keep the
    # existing specialist working until explicit future activation is possible.
    pending = cfg.get("pending_connections", {}) | {role: row}
    setup.save_settings(state, cfg | {"pending_connections": pending}, expected=cfg)
    return {"status": "CONNECTED", "role": role, "model": model, "endpoint": observation["endpoint"],
            "registration": "PENDING_PROFILE_SAVED", "active_profile_preserved": True,
            "adapter": "PENDING", "generation_verified": False, "execution_authority": False}



GENERATION_TIMEOUT = 15
_SMOKE_TOKEN = "BLUSIL_LOCAL_OK"


def _probe_local_generation(port, model):
    """One explicitly requested synthetic POST to an exact loopback model."""
    port, model = valid_port(port), valid_model_id(model)
    body = json.dumps({"model": model, "messages": [{"role": "user",
                     "content": "Reply with exactly this token and nothing else: " + _SMOKE_TOKEN}],
                     "temperature": 0, "max_tokens": 32, "stream": False},
                     ensure_ascii=True, separators=(",", ":")).encode("ascii")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=GENERATION_TIMEOUT)
    timer = None
    deadline = time.monotonic() + GENERATION_TIMEOUT
    try:
        conn.connect()
        sock = conn.sock
        if sock is None:
            raise OSError("No socket")
        expired = threading.Event()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("Generation probe deadline exceeded")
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
                     headers={"Content-Type": "application/json", "Accept": "application/json",
                              "Accept-Encoding": "identity"})
        with conn.getresponse() as response:
            if expired.is_set() or time.monotonic() >= deadline:
                raise ValueError("Generation probe deadline exceeded")
            if response.status in (401, 403):
                return "AUTH_REQUIRED"
            if response.status != 200:
                return "GENERATION_UNAVAILABLE"
            raw = model_transport.read_json_body(response,max_bytes=MAX_RESPONSE,require_content_type=False)
            if expired.is_set() or time.monotonic() >= deadline:
                raise ValueError("Generation probe deadline exceeded")
        result = model_transport.decode_json(raw)
        if not isinstance(result, dict) or result.get("model") != model:
            return "GENERATION_UNVERIFIED"
        choices = result.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            return "GENERATION_UNVERIFIED"
        choice = choices[0]
        message = choice.get("message")
        if (type(choice.get("index")) is not int or choice.get("index") != 0 or choice.get("finish_reason") != "stop"
                or not isinstance(message, dict) or message.get("role") != "assistant"
                or message.get("tool_calls") or message.get("function_call")
                or not isinstance(message.get("content"), str)
                or message["content"].strip() != _SMOKE_TOKEN):
            return "GENERATION_UNVERIFIED"
        return "GENERATION_VERIFIED"
    except (OSError, http.client.HTTPException, ValueError, UnicodeError, RecursionError):
        return "GENERATION_UNAVAILABLE"
    finally:
        if timer is not None:
            timer.cancel()
            timer.join()
        conn.close()


def test_local(state, role):
    """Test only a pending specialist; never save, activate or send project data."""
    if role not in ("code", "document", "reasoning"):
        raise ValueError("Only a pending specialist can be tested.")
    cfg = setup.load_settings(state)
    if cfg is None or role not in cfg.get("pending_connections", {}):
        raise ValueError("Register a pending local endpoint before testing it.")
    row = cfg["pending_connections"][role]
    if row["backend"] != "local-endpoint":
        raise ValueError("Register a pending local endpoint before testing it.")
    port, model = valid_port(row["port"]), valid_model_id(row["model"])
    observation = discover_local(port)
    base = {"role": role, "model": model, "endpoint": f"http://127.0.0.1:{port}",
            "adapter": "PENDING", "generation_verified": False,
            "active_profile_preserved": True, "execution_authority": False,
            "synthetic_test_only": True}
    if observation["status"] != "CONNECTED":
        return base | {"status": observation["status"]}
    if model not in observation["models"]:
        return base | {"status": "MODEL_NOT_FOUND"}
    if setup.load_settings(state) != cfg:
        return base | {"status": "STALE_PROFILE"}
    tested = _probe_local_generation(port, model)
    if setup.load_settings(state) != cfg:
        return base | {"status": "STALE_PROFILE"}
    return base | {"status": tested, "generation_verified": tested == "GENERATION_VERIFIED"}


def answer_local(state, role, request, *, confirm):
    """Use a pending loopback specialist only for this explicit answer request."""
    if role not in setup.ROLES:
        raise ValueError("Unsupported loopback answer role.")
    cfg = setup.load_settings(state)
    if cfg is None or role not in cfg.get("pending_connections", {}):
        raise ValueError("Register a pending local endpoint before requesting an answer.")
    row = cfg["pending_connections"][role]
    if row["backend"] != "local-endpoint":
        raise ValueError("Register a pending local endpoint before requesting an answer.")
    profile = model_transport.LoopbackProfile(role,row["port"],row["model"])
    prepared = model_transport.AnswerRequest(profile,request,cfg.get("language","ko"))
    base = {"role":role, "model":profile.model, "endpoint":profile.endpoint,
            "adapter":"ANSWER_ONLY", "generation_verified":False,
            "active_profile_preserved":True, "execution_authority":False}
    # Preview the exact body and the fixed destination before any request.
    if confirm(profile,prepared.body()) != "YES":
        return base | {"status":"CANCELLED"}
    if setup.load_settings(state) != cfg:
        return base | {"status":"STALE_PROFILE"}
    observation = discover_local(profile.port)
    if setup.load_settings(state) != cfg:
        return base | {"status":"STALE_PROFILE"}
    if observation["status"] != "CONNECTED":
        return base | {"status":observation["status"]}
    if profile.model not in observation["models"]:
        return base | {"status":"MODEL_NOT_FOUND"}
    try:
        answer = model_transport.complete(prepared)
    except model_transport.TransportFailure as exc:
        if setup.load_settings(state) != cfg:
            return base | {"status":"STALE_PROFILE"}
        return base | {"status":str(exc)}
    if setup.load_settings(state) != cfg:
        return base | {"status":"STALE_PROFILE"}
    # This is untrusted user-facing text, never a plan, tool call, or proof of
    # correctness. The receipt contains only transfer metadata and hashes.
    return base | {"status":"COMPLETED_ANSWER", "text":answer.text,
                   "output_trust":"untrusted_model_text", "response_validated":True,
                   "receipt":asdict(answer.receipt)}


def connect_anthropic(state, role, model):
    """Register one offline pending profile; do not resolve keys or send requests."""
    profile = anthropic_transport.AnthropicProfile(role,model)
    cfg = setup.load_settings(state)
    if cfg is None:
        raise ValueError("Run blusil setup before registering a specialist connection.")
    row = {"backend":"anthropic-api", "model":profile.model,
           "env_key":profile.credential_env, "status":"pending-adapter"}
    pending = cfg.get("pending_connections", {}) | {role:row}
    setup.save_settings(state,cfg | {"pending_connections":pending},expected=cfg)
    return {"status":"CONFIGURED", "role":role, "model":profile.model, "endpoint":profile.endpoint,
            "registration":"PENDING_PROFILE_SAVED", "active_profile_preserved":True,
            "adapter":"ANSWER_ONLY", "authentication":"UNVERIFIED", "generation_verified":False,
            "execution_authority":False}


def _resolve_anthropic_credential(name):
    # Called only after this request's exact user consent and settings check.
    if name != anthropic_transport.CREDENTIAL_ENV:
        raise ValueError("Invalid credential reference.")
    return os.environ.get(anthropic_transport.CREDENTIAL_ENV)


def answer_anthropic(state, role, request, *, confirm):
    """An explicit answer, not an active provider, verifier, or project task."""
    if role not in ("code","document","reasoning"):
        raise ValueError("Only specialist roles can use an Anthropic answer.")
    cfg = setup.load_settings(state)
    if cfg is None or role not in cfg.get("pending_connections",{}):
        raise ValueError("Register a pending Anthropic profile before requesting an answer.")
    row = cfg["pending_connections"][role]
    if row["backend"] != "anthropic-api":
        raise ValueError("Register a pending Anthropic profile before requesting an answer.")
    profile = anthropic_transport.AnthropicProfile(role,row["model"],row["env_key"])
    prepared = anthropic_transport.AnthropicAnswerRequest(profile,request,cfg.get("language","ko"))
    base = {"role":role, "model":profile.model, "endpoint":profile.endpoint,
            "adapter":"ANSWER_ONLY", "generation_verified":False,
            "active_profile_preserved":True, "execution_authority":False}
    stale = False

    def unchanged():
        nonlocal stale
        try:
            stale = stale or setup.load_settings(state) != cfg
        except (OSError, ValueError):
            stale = True
        if stale:
            raise model_transport.TransportFailure("STALE_PROFILE")

    def approved(p,body):
        decision = confirm(p,body)
        if decision == "YES":
            unchanged()
        return decision

    def resolve(name):
        unchanged()
        key = _resolve_anthropic_credential(name)
        unchanged()
        return key

    try:
        answer = anthropic_transport.complete(prepared,approved,resolve)
        unchanged()
    except model_transport.TransportFailure as exc:
        if not stale and str(exc) != "CANCELLED":
            try:
                unchanged()
            except model_transport.TransportFailure:
                pass
        return base | {"status":"STALE_PROFILE" if stale else str(exc)}
    return base | {"status":"COMPLETED_ANSWER","text":answer.text,
                   "output_trust":"untrusted_model_text","response_validated":True,
                   "receipt":asdict(answer.receipt)}


def _confirm_anthropic_answer(profile,body):
    # Require a visible interactive confirmation channel for metered requests.
    # TTY presence is not authentication or proof of human identity.
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        print("Anthropic answers require an interactive terminal for the transfer preview and YES confirmation.",
              file=sys.stderr)
        return None
    for line in anthropic_transport.preview_lines(profile,body):
        print(line,file=sys.stderr)
    print("Type YES: ",end="",file=sys.stderr,flush=True)
    return sys.stdin.readline(16).removesuffix("\n")


def _confirm_local_answer(profile, body):
    for line in model_transport.preview_lines(profile,body):
        print(line,file=sys.stderr)
    print("Type YES: ",end="",file=sys.stderr,flush=True)
    return sys.stdin.readline(16).removesuffix("\n")


def configure(parser):
    actions = parser.add_subparsers(dest="model_action", required=True)
    check = actions.add_parser("status", help="inspect model connection profiles without sending requests")
    check.add_argument("--probe", action="store_true", help="explicitly check local server and supported CLI login status")
    discovery = actions.add_parser("discover-local", help="GET /v1/models on an explicit 127.0.0.1 port")
    discovery.add_argument("--port", type=int, required=True)
    smoke = actions.add_parser("test-local", help="explicitly send one synthetic generation check to a registered pending specialist")
    smoke.add_argument("role")
    answer = actions.add_parser("answer-local", help="answer-only text from a pending local profile after exact transfer consent")
    answer.add_argument("role")
    answer.add_argument("--request", required=True)
    external = actions.add_parser("answer-anthropic", help="one external Anthropic text answer after exact consent")
    external.add_argument("role")
    external.add_argument("--request", required=True)
    anthro = actions.add_parser("connect-anthropic", help="register a pending Anthropic model offline without changing the active specialist")
    anthro.add_argument("role")
    anthro.add_argument("--model", required=True)
    codex = actions.add_parser("connect-codex", help="preview or explicitly activate supported Codex code profile (no network)")
    codex.add_argument("--executable", required=True)
    codex.add_argument("--model", required=True)
    codex.add_argument("--activate", action="store_true", help="replace active code profile only; no execution consent")
    connection = actions.add_parser("connect-local", help="save a pending loopback connection without replacing the active profile")
    connection.add_argument("role")
    connection.add_argument("--port", type=int, required=True)
    connection.add_argument("--model", required=True)


def cli(args):
    if args.model_action == "status":
        return status(args.state, probe=args.probe)
    if args.model_action == "discover-local":
        return discover_local(args.port)
    if args.model_action == "test-local":
        return test_local(args.state, args.role)
    if args.model_action == "answer-local":
        return answer_local(args.state,args.role,args.request,confirm=_confirm_local_answer)
    if args.model_action == "connect-anthropic":
        return connect_anthropic(args.state,args.role,args.model)
    if args.model_action == "answer-anthropic":
        return answer_anthropic(args.state,args.role,args.request,confirm=_confirm_anthropic_answer)
    if args.model_action == "connect-codex":
        return connect_codex(args.state,args.executable,args.model,activate=args.activate)
    if args.model_action == "connect-local":
        return connect_local(args.state, args.role, args.port, args.model)
    raise ValueError("Unknown model connection command")
