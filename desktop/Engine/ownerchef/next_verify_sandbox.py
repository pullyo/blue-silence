"""Optional restricted macOS Node execution.

The caller must provide a freshly created private temp directory and stage,
a preflight-verified Node executable, and a sanitized environment without
secrets or inherited descriptors. This is a narrow Seatbelt profile, not a
VM, a denial-of-service sandbox, or a promise that hostile code is safe.
No unsandboxed fallback is provided.
"""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile


SANDBOX = Path("/usr/bin/sandbox-exec")


def available():
    """Platform/binary availability only; actual enforcement must be probed."""
    return sys.platform == "darwin" and SANDBOX.is_file() and os.access(SANDBOX, os.X_OK)


def _resolved_directory(value):
    original = Path(value)
    if not original.is_absolute() or original.is_symlink():
        raise ValueError("NEXT_SANDBOX_DIRECTORY")
    result = original.resolve(strict=True)
    if result != original or not result.is_dir():
        raise ValueError("NEXT_SANDBOX_DIRECTORY")
    return result


def _rule(kind, path):
    # JSON escapes quotes, backslashes and control characters; rejects NULs,
    # which would be invalid arguments even when interpreted literally.
    value = str(path)
    if any(ord(c) < 32 or ord(c) > 126 for c in value):
        raise ValueError("NEXT_SANDBOX_PATH_UNSUPPORTED")
    return "(" + kind + " " + json.dumps(value) + ")"


def command(argv, stage, private_tmp, node):
    """Return an argv restricted to the selected runtime and staging roots.

    Call with sanitized env, close_fds=True, cwd=stage and bounded I/O/time.
    A nonzero exit must be treated as failure, including sandbox_apply errors.
    The browser profile is intentionally unsupported; no extra executable or
    network permission is granted. Arbitrary shell/child executable requests
    remain denied.
    """
    if not available():
        raise ValueError("NEXT_SANDBOX_UNAVAILABLE")
    stage = _resolved_directory(stage)
    private_tmp = _resolved_directory(private_tmp)
    info = private_tmp.stat()
    temp_base = Path(tempfile.gettempdir()).resolve(strict=True)
    home = Path.home().resolve()
    if (stage.parent != private_tmp or not private_tmp.is_relative_to(temp_base)
            or private_tmp == temp_base or private_tmp == home or home.is_relative_to(private_tmp)
            or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("NEXT_SANDBOX_PRIVATE_TEMP_REQUIRED")
    executable = Path(node)
    if (not executable.is_absolute() or executable.resolve(strict=True) != executable
            or executable.name != "node" or not executable.is_file()
            or not os.access(executable, os.X_OK)
            or not argv or Path(argv[0]) != executable
            or executable.is_relative_to(private_tmp)):
        raise ValueError("NEXT_SANDBOX_NODE_INVALID")
    # Only narrow read-only system and runtime locations; deliberately never
    # grant /System (which contains the Data volume), /Users, /private/var,
    # developer home caches, or arbitrary dynamic library install prefixes.
    reporter = Path(__file__).with_name("studio_reporter.mjs").resolve(strict=True)
    readable = [
        ("literal", "/"), ("literal", executable), ("literal", reporter),
        ("subpath", "/System/Library"), ("subpath", "/usr/lib"),
        ("subpath", "/usr/share"), ("subpath", "/private/var/db/timezone"),
        ("literal", "/private/etc/localtime"), ("literal", "/dev/null"),
        ("literal", "/dev/random"), ("literal", "/dev/urandom"),
        ("subpath", private_tmp),
    ]
    reads = "".join(_rule(kind, path) for kind, path in readable)
    writes = _rule("subpath", private_tmp) + _rule("literal", "/dev/null")
    # realpath() resolves each ancestor. Grant stat on known ancestors only,
    # not global metadata or directory data for unrelated private paths.
    ancestors = {parent for path in (executable, reporter, stage, private_tmp)
                 for parent in path.parents}
    metadata = "".join(_rule("literal", path) for path in sorted(ancestors))
    profile = (
        "(version 1)(deny default)"
        "(allow process-exec " + _rule("literal", executable) + ")"
        "(allow process-fork)(allow signal (target self))(allow sysctl-read)"
        "(allow file-read* " + reads + ")"
        "(allow file-read-metadata " + metadata + ")"
        "(allow file-write* " + writes + ")"
        "(deny network*)"
    )
    return [str(SANDBOX), "-p", profile, *map(str, argv)]
