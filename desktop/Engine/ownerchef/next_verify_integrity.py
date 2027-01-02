"""Bounded, read-only integrity manifests for trusted local Next verification."""
import hashlib
import json
import os
import stat
from pathlib import Path


def hash_file(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def digest(entries):
    return hashlib.sha256(json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def dependency_manifest(root):
    deps = root / "node_modules"
    if deps.is_symlink() or deps.resolve() != deps or not deps.is_dir():
        raise ValueError("NEXT_LOCAL_DEPENDENCIES_REQUIRED")
    entries = {}
    total = 0
    def walk_error(exc):
        raise ValueError("NEXT_DEPENDENCY_UNREADABLE") from exc
    for directory, dirs, files in os.walk(deps, followlinks=False, onerror=walk_error):
        for name in dirs + files:
            p = Path(directory) / name
            rel = p.relative_to(deps).as_posix()
            info = p.lstat()
            if len(entries) >= 100000:
                raise ValueError("NEXT_DEPENDENCY_SNAPSHOT_LIMIT")
            if stat.S_ISLNK(info.st_mode):
                target = os.readlink(p)
                try:
                    destination = p.resolve(strict=True)
                except (OSError, RuntimeError) as exc:
                    raise ValueError("NEXT_DEPENDENCY_SYMLINK_ESCAPE") from exc
                if Path(target).is_absolute() or not destination.is_relative_to(deps):
                    raise ValueError("NEXT_DEPENDENCY_SYMLINK_ESCAPE")
                entries[rel] = ["link", target]
            elif stat.S_ISDIR(info.st_mode):
                entries[rel] = ["dir", stat.S_IMODE(info.st_mode)]
            elif stat.S_ISREG(info.st_mode):
                total += info.st_size
                if total > 2 * 1024**3:
                    raise ValueError("NEXT_DEPENDENCY_SNAPSHOT_LIMIT")
                entries[rel] = ["file", stat.S_IMODE(info.st_mode), hash_file(p)]
            else:
                raise ValueError("NEXT_DEPENDENCY_UNEXPECTED_FILE")
    return digest(entries)


def stage_inventory(stage):
    """The only excluded paths are build output and TypeScript's known incremental output.

    Source manifests still include next-env.d.ts; a strictly generated Next rewrite is
    handled separately by the verification phase, never ignored globally.
    """
    entries = {}
    total = 0
    for directory, dirs, files in os.walk(stage, followlinks=False, onerror=lambda exc: (_ for _ in ()).throw(exc)):
        base = Path(directory)
        if base == stage:
            dirs[:] = [d for d in dirs if d not in ("node_modules", ".next")]
        for name in dirs + files:
            p = base / name
            rel = p.relative_to(stage).as_posix()
            if rel == "tsconfig.tsbuildinfo" and not p.is_symlink() and p.is_file():
                continue
            if p.is_symlink():
                raise ValueError("NEXT_STAGE_INTEGRITY")
            if len(entries) >= 25000:
                raise ValueError("NEXT_STAGE_INTEGRITY")
            if p.is_file():
                total += p.stat().st_size
                if total > 512 * 1024**2:
                    raise ValueError("NEXT_STAGE_INTEGRITY")
                entries[rel] = ["file", stat.S_IMODE(p.stat().st_mode), hash_file(p)]
            elif p.is_dir():
                entries[rel] = ["dir"]
            else:
                raise ValueError("NEXT_STAGE_INTEGRITY")
    for excluded in ("node_modules", ".next", "tsconfig.tsbuildinfo"):
        if (stage / excluded).is_symlink():
            raise ValueError("NEXT_STAGE_INTEGRITY")
    return entries


def generated_next_env(path):
    """Only permit Next's exact generated directive forms, not arbitrary source text."""
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 4096:
        return False
    lines = [x.strip() for x in path.read_text(encoding="utf8").splitlines() if x.strip()]
    required = ['/// <reference types="next" />', '/// <reference types="next/image-types/global" />']
    optional = {
        'import "./.next/types/routes.d.ts";',
        'import "./.next/types/root-params.d.ts";',
        'import "./.next/dev/types/routes.d.ts";',
        'import "./.next/dev/types/root-params.d.ts";',
        '// NOTE: This file should not be edited',
        '// see https://nextjs.org/docs/app/api-reference/config/typescript for more information.',
    }
    return lines[:2] == required and len(set(lines)) == len(lines) and all(x in optional for x in lines[2:])
