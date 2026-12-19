"""Deliberately limited fixture Git runner. A worktree is not an OS sandbox."""
import os
from pathlib import Path
import shutil
import stat
import subprocess
import time

from .contracts import BASE, EDITABLE, Budget, Rejected, pathname

def git(root, deadline, *args):
    remaining = deadline - time.time()
    if remaining <= 0:
        raise Budget("time budget exceeded")
    executable = shutil.which("git", path=os.defpath + ":/opt/homebrew/bin:/usr/local/bin")
    if not executable:
        raise ValueError("Git executable is required")
    env = {"PATH":os.defpath, "HOME":str(root), "GIT_CONFIG_NOSYSTEM":"1",
           "GIT_CONFIG_GLOBAL":os.devnull, "GIT_TERMINAL_PROMPT":"0",
           "GIT_AUTHOR_NAME":"Synthetic", "GIT_AUTHOR_EMAIL":"fixture@example.invalid",
           "GIT_COMMITTER_NAME":"Synthetic", "GIT_COMMITTER_EMAIL":"fixture@example.invalid"}
    try:
        return subprocess.run([executable, "-c", "core.hooksPath=" + os.devnull,
                               "-c", "commit.gpgsign=false", *args], cwd=root, env=env,
                              check=True, capture_output=True, timeout=min(remaining, 15)).stdout
    except subprocess.TimeoutExpired as exc:
        raise Budget("Git timeout") from exc

def materialize(root, tree):
    root.mkdir(exist_ok=False, mode=0o700)
    for name, value in tree.items():
        p = root / pathname(name)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("x", encoding="utf-8", newline="") as f:
            f.write(value)

def scan(root, gitlink=None):
    if root.is_symlink() or not root.is_dir():
        raise Rejected("snapshot directory is missing or not regular")
    out = {}
    count = 0
    def visit(folder):
        nonlocal count
        for p in sorted(folder.iterdir()):
            count += 1
            if count > 40:
                raise Rejected("fixture tree too large")
            name = p.relative_to(root).as_posix()
            m = p.lstat()
            if name == ".git" and gitlink is not None:
                if not stat.S_ISREG(m.st_mode) or m.st_nlink != 1 or m.st_size > 4096 or p.read_bytes() != gitlink:
                    raise Rejected("worktree metadata changed")
                continue
            try:
                pathname(name)
            except ValueError as exc:
                raise Rejected("invalid snapshot path: " + name) from exc
            if stat.S_ISDIR(m.st_mode):
                visit(p)
            elif (stat.S_ISREG(m.st_mode) and m.st_nlink == 1 and not m.st_mode & 0o111
                  and m.st_size <= 4096):
                out[name] = p.read_bytes().decode("utf-8")
            else:
                raise Rejected("unsupported fixture entry: " + name)
    visit(root)
    if gitlink is not None and not (root / ".git").exists():
        raise Rejected("missing worktree metadata")
    return out

def worktree(root, base, seq, deadline):
    origin = root / "fixture-git"
    if not origin.exists():
        materialize(origin, BASE)
        git(origin, deadline, "init", "--quiet", "--template=")
        git(origin, deadline, "add", "--", ".")
        git(origin, deadline, "commit", "--quiet", "-m", "synthetic baseline")
    wt = root / ("attempt-" + str(seq))
    git(origin, deadline, "worktree", "add", "--quiet", "--detach", str(wt), "HEAD")
    link = (wt / ".git").read_bytes()
    if scan(wt, link) != BASE:
        raise Rejected("synthetic baseline changed")
    for name in EDITABLE:
        if base[name] != BASE[name]:
            (wt / name).write_text(base[name], encoding="utf-8")
    if scan(wt, link) != base:
        raise Rejected("worktree differs from supplied snapshot")
    return wt, link

def changes(base, after, card):
    changed = {p for p in base.keys() | after.keys() if base.get(p) != after.get(p)}
    protected = set(card["forbid_files"]) | (base.keys() - EDITABLE)
    if changed & protected or changed - set(card["allow_files"]):
        raise Rejected("change outside card scope or protected fixture")
    if any(name not in after for name in changed):
        raise Rejected("fixture deletes are prohibited")
    return {name:after[name] for name in sorted(changed)}
