"""Bounded local routing, snapshot-bound history and fresh project creation."""

import json
import keyword
import os
from pathlib import Path
import re
import subprocess
import tempfile
from .real_document import canonical, digest


def create(root, spec):
    """Generate an unimplemented function per contract and independent tests."""
    root = Path(root).expanduser()
    if not isinstance(spec, dict) or not 1 <= len(spec) <= 32:
        raise ValueError("use 1 to 32 function contracts")
    tests = [
        "import unittest",
        "from app import " + ", ".join(spec),
        "",
        "class Examples(unittest.TestCase):",
    ]
    files = {"app/__init__.py": ""}
    for name, pairs in spec.items():
        if (
            not re.fullmatch("[a-z][a-z0-9_]{0,47}", name)
            or keyword.iskeyword(name)
            or name == "unittest"
        ):
            raise ValueError("invalid function name")
        if type(pairs) != list or not 1 <= len(pairs) <= 32:
            raise ValueError("use 1 to 32 integer examples per function")
        seen = set()
        for i, pair in enumerate(pairs):
            if (
                type(pair) != list
                or len(pair) != 2
                or any(type(v) != int or v.bit_length() > 63 for v in pair)
                or pair[0] in seen
            ):
                raise ValueError("expected unique integer inputs with integer outputs")
            x, y = pair
            seen.add(x)
            tests.extend(
                [
                    f"    def test_{name}_{i}(self):",
                    f"        self.assertEqual({name}.{name}({x}),{y})",
                ]
            )
        examples = "; ".join(f"{name}({x}) = {y}" for x, y in pairs)
        files[f"app/{name}.py"] = (
            f'def {name}(x):\n    """Given one integer x, return one integer. {examples}"""\n    raise NotImplementedError\n'
        )
    files["tests/test_examples.py"] = "\n".join(tests) + "\n"
    root.mkdir(mode=0o700)
    for name, text in files.items():
        p = root / name
        p.parent.mkdir(exist_ok=True)
        with p.open("x", encoding="utf8") as f:
            f.write(text)
    env = dict(
        PATH=os.environ["PATH"], GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1"
    )
    for cmd in (["init", "--quiet", "--template="], ["add", "--force", "app", "tests"]):
        subprocess.run(
            ["git", *cmd], cwd=root, env=env, check=True, capture_output=True
        )
    return dict(
        root=str(root.resolve()),
        files=sorted(files),
        targets=sorted(
            p for p in files if p.startswith("app/") and not p.endswith("__init__.py")
        ),
        tests=len(tests) // 2 - 2,
    )


def memory_file(folder, project, plan, ids):
    folder = Path(folder).expanduser().resolve()
    if folder.is_relative_to(project.root):
        raise ValueError("choose memory outside the project")
    folder.mkdir(exist_ok=True, mode=0o700)
    key = digest(
        canonical(
            [str(project.root), plan["snapshot_sha256"], plan["targets"], sorted(ids)]
        )
    )
    return folder / (key + ".json")


def recall(path, ids, targets):
    if not path.exists():
        return None
    if path.is_symlink() or path.stat().st_size > 65536:
        raise ValueError("INVALID_HISTORY")
    stored = json.loads(path.read_bytes())
    failures = set(stored["failed_tests"])
    return dict(
        previously_accepted=stored["accepted"] is True,
        failed_tests=sorted(t for t in ids if digest(t.encode()) in failures)[:8],
        shared_targets=sorted(targets),
        trust="advisory; recheck every edit and test",
    )


def remember(path, row):
    failures = {
        digest(d["test"].encode()) for p in row["proofs"] for d in p["diagnostics"]
    }
    body = dict(
        accepted=row["status"] == "ACCEPTED", failed_tests=sorted(failures)[:64]
    )
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(canonical(body))
    os.replace(f.name, path)


def route(policy, minimum):
    if (
        not isinstance(policy, dict)
        or set(policy) not in ({"profiles", "limit"}, {"profiles", "limit", "escalation"})
        or ("escalation" in policy and type(policy["escalation"]) is not bool)
        or type(policy["limit"]) != int
        or policy["limit"] < 0
    ):
        raise ValueError("invalid routing budget")
    choices = policy["profiles"]
    if type(choices) != list or not 1 <= len(choices) <= 3:
        raise ValueError("invalid model profiles")
    for p in choices:
        if (
            not isinstance(p, dict)
            or p.keys() != {"name", "quality", "price"}
            or p["name"] not in ("code", "reasoning", "codex")
            or type(p["quality"]) != int
            or p["quality"] not in ((1, 2, 3) if policy.get("escalation") else (1, 2))
            or type(p["price"]) != int
            or p["price"] < 0
        ):
            raise ValueError("invalid model profile")
    if len(set(p["name"] for p in choices)) != len(choices):
        raise ValueError("duplicate model profile")
    return min(
        (p for p in choices if p["quality"] >= minimum),
        key=lambda p: (p["price"], -p["quality"], p["name"] == "codex"),
        default=None,
    )
