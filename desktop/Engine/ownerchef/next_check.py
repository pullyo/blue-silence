"""Explicit local verification of trusted Next projects. A copy is not a sandbox."""
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import tempfile
import time

from . import codex_sol, studio_tasks
from .next_verify_integrity import dependency_manifest, digest as manifest_digest, hash_file, stage_inventory, generated_next_env


def overlay(candidate, stage, *, mission=False):
    if candidate.is_symlink() or not candidate.is_dir():
        raise ValueError("NEXT_CANDIDATE_DIRECTORY_REQUIRED")
    files = {}
    for path in candidate.rglob("*"):
        rel = path.relative_to(candidate)
        if path.is_symlink() or any(part.startswith(".") for part in rel.parts):
            raise ValueError("NEXT_SOURCE_ONLY")
        if path.is_dir():
            continue
        if mission:
            from .next_mission import allowed
            permitted = allowed(rel.as_posix())
        else:
            permitted = rel.parts[0] == "src" and path.suffix in (".tsx", ".ts", ".css")
        if (not path.is_file() or not permitted
                or studio_tasks.test_file(rel.as_posix()) or any(p in ("tests", "test", "node_modules") for p in rel.parts)
                or path.stat().st_size > 262144 or len(files) >= (128 if mission else 32)):
            raise ValueError("NEXT_SOURCE_ONLY")
        files[rel] = path.read_bytes()
        files[rel].decode("utf8")
    if not files:
        raise ValueError("NEXT_EMPTY_CANDIDATE")
    for rel, content in files.items():
        dest = stage / rel
        if dest.resolve() != stage.resolve() / rel:
            raise ValueError("NEXT_SOURCE_ONLY")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(content)
    return {str(rel): hashlib.sha256(data).hexdigest() for rel, data in files.items()}


def summary(stage, ids, raw):
    seen = set()
    result = dict(complete=False, tests=0, passed=0, failed_files=[], passed_files=[], assertion_failed_files=[])
    for line in raw.splitlines():
        try:
            row = json.loads(line)
            path = Path(row["file"]).resolve().relative_to(stage.resolve()).as_posix()
            c = row["counts"]
            metrics = ("tests", "skipped", "todo", "cancelled", "passed", "failed")
            if any(type(c[k]) is not int or c[k] < 0 for k in metrics) or type(row["ok"]) is not bool:
                return result
            if (path not in ids or path in seen or c["tests"] < 1 or c["skipped"] or c["todo"]
                    or c["cancelled"] or c["passed"] + c["failed"] != c["tests"]):
                return result
        except (ValueError, TypeError, KeyError, OSError):
            return result
        seen.add(path)
        result["tests"] += c["tests"]
        result["passed"] += c["passed"]
        if c["failed"] or not row["ok"]:
            result["failed_files"].append(path)
            if row.get("assertions") is True:
                result["assertion_failed_files"].append(path)
        else:
            result["passed_files"].append(path)
    result["complete"] = bool(ids) and seen == set(ids)
    return result


SOURCE_ROOTS = ("package.json", "package-lock.json", "tsconfig.json", "next.config.ts", "next-env.d.ts",
                "src", "public", "scripts", "supabase/migrations", "database/v2", "tests", "deploy", "compose.yaml",
                "Dockerfile", ".dockerignore", ".gitignore", ".env.example")

def staged_paths(root):
    for name in SOURCE_ROOTS:
        source = root / name
        if source.is_symlink() or source.resolve()!=source:
            raise ValueError("NEXT_SYMLINK")
        if not source.exists():
            continue
        for p in ([source] if not source.is_dir() else [source, *source.rglob("*")]):
            if p.is_symlink():
                raise ValueError("NEXT_SYMLINK")
            if p.is_dir():
                continue
            if not p.is_file() or p.name.startswith(".env") and p.name != ".env.example" or p.suffix in (".key", ".pem"):
                raise ValueError("NEXT_UNEXPECTED_FILE")
            yield p

def project_fingerprint(root):
    count=0;size=0;entries={}
    for p in staged_paths(root):
        count+=1;size+=p.stat().st_size
        if count>12000 or size>512*1024*1024:
            raise ValueError("NEXT_PROJECT_SNAPSHOT_LIMIT")
        h=hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda:f.read(1024*1024),b""):
                h.update(chunk)
        entries[p.relative_to(root).as_posix()]=h.hexdigest()
    return hashlib.sha256(json.dumps(entries,sort_keys=True,separators=(",",":")).encode()).hexdigest()

def stage_project(root, stage):
    # Same source boundaries are hashed for resumable mission workflows.
    for p in staged_paths(root):
        dest = stage / p.relative_to(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dest)
    deps = root / "node_modules"
    if not deps.is_dir() or deps.is_symlink():
        raise ValueError("NEXT_LOCAL_DEPENDENCIES_REQUIRED")
    shutil.copytree(deps, stage / "node_modules", symlinks=True)


def preflight(root, required_tests=(), node=None, *, diagnostic=False, expected_toolchain_sha256=None):
    """Read-only verification readiness. READY is not a successful project test."""
    root = Path(root).resolve(strict=True)
    source_sha = project_fingerprint(root)
    try:
        package = json.loads((root / "package.json").read_text(encoding="utf8"))
        if package["scripts"].get("test") != "node --test tests/*.test.ts":
            raise ValueError("NEXT_TEST_PROFILE_UNSUPPORTED")
    except (OSError, KeyError, TypeError, AttributeError, json.JSONDecodeError) as exc:
        raise ValueError("NEXT_TEST_PROFILE_UNSUPPORTED") from exc
    if not (root / "tsconfig.json").is_file():
        raise ValueError("NEXT_TSCONFIG_REQUIRED")
    ids = sorted(p.relative_to(root).as_posix() for p in (root / "tests").glob("*.test.ts") if p.is_file())
    if not ids:
        raise ValueError("NEXT_TESTS_REQUIRED")
    if any(not isinstance(p, str) or p not in ids for p in required_tests):
        raise ValueError("NEXT_REQUIRED_TEST_MISSING")
    selected = node or shutil.which("node")
    if not selected:
        raise ValueError("NODE_REQUIRED")
    selected_path = Path(selected)
    if not selected_path.is_absolute() or selected_path.name != "node" or not selected_path.is_file() or not os.access(selected_path,os.X_OK):
        raise ValueError("NODE_EXECUTABLE_INVALID")
    executable = selected_path.resolve(strict=True)
    if executable.name != "node":
        raise ValueError("NODE_EXECUTABLE_INVALID")
    deps_sha = dependency_manifest(root)
    for path in ("typescript/bin/tsc", "next/dist/bin/next"):
        if not (root / "node_modules" / path).is_file():
            raise ValueError("NEXT_LOCAL_DEPENDENCIES_REQUIRED")
    for section in ("dependencies", "devDependencies"):
        declarations = package.get(section, {})
        if not isinstance(declarations, dict):
            raise ValueError("NEXT_TEST_PROFILE_UNSUPPORTED")
        for name in declarations:
            if not isinstance(name, str) or not re.fullmatch(r"(?:@[A-Za-z0-9_.-]+/)?[A-Za-z0-9_.-]+", name) or any(p in (".", "..") for p in name.split("/")):
                raise ValueError("NEXT_TEST_PROFILE_UNSUPPORTED")
            if not (root / "node_modules" / name / "package.json").is_file():
                raise ValueError("NEXT_LOCAL_DEPENDENCIES_REQUIRED")
    tool_sha = hash_file(executable)
    if expected_toolchain_sha256 is not None and tool_sha != expected_toolchain_sha256:
        raise ValueError("NODE_TOOLCHAIN_CHANGED")
    env = dict(PATH=str(executable.parent)+os.pathsep+os.defpath, LANG="en_US.UTF-8")
    try:
        code, out, _ = codex_sol._process([str(executable), "--version"], cwd=root, env=env, timeout=10, limit=1024)
        version = out.decode("utf8").strip()
    except (codex_sol.Failure, OSError, UnicodeError) as exc:
        raise ValueError("NODE_VERSION_UNAVAILABLE") from exc
    if hash_file(executable) != tool_sha:
        raise ValueError("NODE_TOOLCHAIN_CHANGED")
    if code != 0 or not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?", version):
        raise ValueError("NODE_VERSION_UNAVAILABLE")
    if not version.startswith("v24.") and not diagnostic:
        raise ValueError("NODE_24_REQUIRED")
    return dict(status="READY", node=version, executable=str(executable), inventory=ids,
                source_sha256=source_sha, dependency_sha256=deps_sha,
                project_sha256=manifest_digest({"source":source_sha,"dependencies":deps_sha}),
                toolchain_sha256=tool_sha)


def _check(args):
    root = Path(args.root).resolve(strict=True)
    if not args.trust_project:
        raise ValueError("NEXT_TRUST_REQUIRED")
    isolation = getattr(args, "isolation", "TRUSTED_HOST")
    if isolation not in {"TRUSTED_HOST", "MAC_RESTRICTED"}:
        raise ValueError("NEXT_ISOLATION_MODE")
    if isolation == "MAC_RESTRICTED":
        from . import next_verify_sandbox
        if args.browser:
            raise ValueError("NEXT_SANDBOX_BROWSER_UNSUPPORTED")
        if not next_verify_sandbox.available():
            raise ValueError("NEXT_SANDBOX_UNAVAILABLE")
    readiness = preflight(root, getattr(args, "required_tests", ()), getattr(args,"node",None), diagnostic=args.diagnostic,
                          expected_toolchain_sha256=getattr(args,"expected_toolchain_sha256",None))
    node = readiness["executable"]
    with tempfile.TemporaryDirectory(prefix="blusil-next-") as temp:
        stage = Path(temp).resolve() / "app"
        env = dict(PATH=os.path.dirname(node)+os.pathsep+os.defpath, HOME=temp, TMPDIR=temp,
                   NEXT_TELEMETRY_DISABLED="1", LANG="en_US.UTF-8")
        def run(*argv):
            if hash_file(Path(node)) != readiness["toolchain_sha256"]:
                raise ValueError("NODE_TOOLCHAIN_CHANGED")
            command = [node,*argv]
            if isolation == "MAC_RESTRICTED":
                command = next_verify_sandbox.command(command, stage, Path(temp).resolve(), node)
            return codex_sol._process(command,cwd=stage,env=env,timeout=180,limit=524288)

        stage_project(root, stage)
        if (project_fingerprint(stage) != readiness["source_sha256"] or
                dependency_manifest(stage) != readiness["dependency_sha256"]):
            raise ValueError("NEXT_STAGE_INTEGRITY")
        changes = overlay(Path(args.candidate),stage,mission=getattr(args,"mission",False)) if args.candidate else {}
        manifest = stage_inventory(stage)
        ids = readiness["inventory"]
        report = dict(node=readiness["node"], preflight=readiness, changes=changes, checks={}, status="BLOCKED",
                      stage_sha256=manifest_digest(manifest), integrity="PENDING", isolation=isolation)
        reporter = Path(__file__).with_name("studio_reporter.mjs").resolve()
        checks = [
            ("types", ["node_modules/typescript/bin/tsc","--noEmit"]),
            ("tests", ["--test","--test-reporter="+str(reporter),*ids]),
            ("build", ["node_modules/next/dist/bin/next","build"]),
        ]
        if (stage/"tests/rebuild-entry.mjs").exists():
            checks.append(("entry",["tests/rebuild-entry.mjs"]))
        if args.browser:
            if not (stage/"tests/composer-features-browser.mjs").is_file():
                raise ValueError("NEXT_BROWSER_TEST_REQUIRED")
            checks.append(("browser",["tests/composer-features-browser.mjs"]))
        for name, command in checks:
            if name in ("entry", "browser") and not report["checks"]["build"]["ok"]:
                report["checks"][name] = dict(ok=False,reason="BUILD_REQUIRED")
                continue
            if name == "browser":
                cache = "Library/Caches" if os.uname().sysname == "Darwin" else ".cache"
                env["PLAYWRIGHT_BROWSERS_PATH"] = str(Path.home()/cache/"ms-playwright")
            started = time.monotonic()
            if name == "build" and (stage/".next").exists():
                report["reason"]="NEXT_UNEXPECTED_PREBUILD_OUTPUT"
                report["integrity"]="FAILED"
                report["checks"]["tests"].update(ok=False,complete=False,assertion_failed_files=[])
                return report
            code, out, err = run(*command)
            item = dict(ok=code==0, exit=code, seconds=round(time.monotonic()-started,3))
            if name == "tests":
                item.update(summary(stage, ids, out))
                item["ok"] = item["ok"] and item["complete"] and not item["failed_files"]
            if name == "build":
                item["ok"] = item["ok"] and (stage/".next/BUILD_ID").is_file()
            if not item["ok"]:
                item["output_sha256"] = hashlib.sha256(out+b'\0'+err).hexdigest()
            report["checks"][name] = item
            try:
                after = stage_inventory(stage)
                # Next build may replace its standard, generated declaration file only.
                if name == "build" and after.get("next-env.d.ts") != manifest.get("next-env.d.ts"):
                    if generated_next_env(stage / "next-env.d.ts"):
                        manifest["next-env.d.ts"] = after["next-env.d.ts"]
                intact = after == manifest and dependency_manifest(stage) == readiness["dependency_sha256"]
                cache_file = stage / "tsconfig.tsbuildinfo"
                if cache_file.is_file() and not cache_file.is_symlink():
                    cache_file.unlink()
            except (ValueError, OSError, UnicodeError):
                intact = False
            if not intact:
                report["reason"] = "NEXT_STAGE_INTEGRITY"
                report["integrity"] = "FAILED"
                item.update(ok=False,reason="NEXT_STAGE_INTEGRITY")
                if "tests" in report["checks"]:
                    report["checks"]["tests"].update(ok=False, complete=False, assertion_failed_files=[])
                return report
        try:
            final = preflight(root, getattr(args,"required_tests",()), node, diagnostic=args.diagnostic,
                              expected_toolchain_sha256=readiness["toolchain_sha256"])
        except (ValueError, OSError):
            final = None
        if final != readiness:
            report["reason"] = "NEXT_ORIGINAL_OR_TOOLCHAIN_CHANGED"
            report["integrity"] = "FAILED"
            if "tests" in report["checks"]:
                report["checks"]["tests"].update(ok=False,complete=False,assertion_failed_files=[])
            return report
        report["integrity"] = "VERIFIED"
        report["stage_final_sha256"] = manifest_digest(manifest)
        if all(c["ok"] for c in report["checks"].values()):
            report["status"] = "DIAGNOSTIC" if args.diagnostic else "PASSED"
        elif isolation == "MAC_RESTRICTED":
            report["reason"] = "NEXT_RESTRICTED_CHECK_FAILED"
        return report


def check(args):
    # Unsupported profile and integrity conditions fail closed without a successful receipt.
    try:
        return _check(args)
    except ValueError as exc:
        return dict(status="BLOCKED", reason=str(exc), checks={})
