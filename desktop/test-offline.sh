#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
CLI="${1:-../blusil}"
CLI="$(cd "$(dirname "$CLI")" && pwd)/$(basename "$CLI")"
test -x "$CLI"
test "$(basename "$CLI")" = blusil
D="$(mktemp -d "${TMPDIR:-/tmp}/blusil-desktop-test.XXXXXX")"
trap 'rm -rf "$D"' EXIT
mkdir -p "$D/repo"
printf 'def add(a,b):\n    return a-b\n' > "$D/repo/calc.py"
printf 'def label(value):\n    return str(value)\n' > "$D/repo/label.py"
printf 'from calc import add\ndef total(a,b):\n    return add(a,b)\n' > "$D/repo/total.py"
git -C "$D/repo" init -q
git -C "$D/repo" add calc.py label.py total.py
git -C "$D/repo" -c user.name=Synthetic -c user.email=fixture@example.invalid commit -qm 'Synthetic desktop assignment fixture'
swiftc -O -parse-as-library Sources/Integration.swift Tests/GraphTest.swift -o "$D/graph-test"
"$D/graph-test" "$D" "$CLI"
test -z "$(git -C "$D/repo" status --porcelain)"
