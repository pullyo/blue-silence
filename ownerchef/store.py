"""Trusted local state. SQLite WAL with synchronous durable writes."""
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
 id TEXT PRIMARY KEY, spec TEXT NOT NULL, spec_hash TEXT NOT NULL UNIQUE,
 status TEXT NOT NULL, reason TEXT, tree TEXT NOT NULL, done TEXT NOT NULL,
 snapshot_hash TEXT, verification TEXT, last_check TEXT, repairs INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS attempts (
 seq INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id), card TEXT NOT NULL,
 n INTEGER NOT NULL, key TEXT NOT NULL UNIQUE, intent TEXT NOT NULL,
 receipt TEXT, UNIQUE(job,card,n)
);
CREATE TABLE IF NOT EXISTS snapshots (hash TEXT PRIMARY KEY, tree TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS checks (
 seq INTEGER PRIMARY KEY, job TEXT NOT NULL REFERENCES jobs(id),
 snapshot_hash TEXT NOT NULL REFERENCES snapshots(hash), receipt TEXT NOT NULL
);
"""

def state_root(path):
    path = Path(path).expanduser().absolute()
    try:
        path.mkdir(mode=0o700)
        with (path / ".owner-chef-state").open("x", encoding="utf-8") as out:
            out.write("synthetic-owner-chef-v1\n")
    except FileExistsError:
        pass
    marker = path / ".owner-chef-state"
    if path.is_symlink() or marker.is_symlink() or not marker.is_file() or marker.stat().st_size > 100:
        raise ValueError("state must be a new directory or an Owner-Chef state directory")
    if marker.read_text() != "synthetic-owner-chef-v1\n":
        raise ValueError("incompatible state")
    return path.resolve()

@contextmanager
def locked(root):
    fd = os.open(root / ".controller.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("an active controller owns this state") from exc
        yield
    finally:
        os.close(fd)

@contextmanager
def connect(root):
    path = root / "chef.sqlite3"
    if path.is_symlink():
        raise ValueError("state database cannot be a symbolic link")
    db = sqlite3.connect(path, timeout=2)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA foreign_keys=ON")
        db.executescript(SCHEMA)
        yield db
    finally:
        db.close()
