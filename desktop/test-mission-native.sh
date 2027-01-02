#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
D="$(mktemp -d "${TMPDIR:-/tmp}/blusil-mission-native.XXXXXX")"
trap 'rm -rf "$D"' EXIT
mkdir -p "$D/web/src" "$D/web/tests"
FIXTURE="${BLUSIL_NATIVE_FIXTURE:-}"
NODE="${BLUSIL_NATIVE_NODE:-}"
if [[ -z "$FIXTURE" || -z "$NODE" ]]; then
  echo "BLOCKED: set BLUSIL_NATIVE_FIXTURE to a trusted synthetic Next.js project and BLUSIL_NATIVE_NODE to an approved Node 24 executable" >&2
  exit 1
fi
if [[ ! -d "$FIXTURE/node_modules" || ! -x "$NODE" ]]; then echo "BLOCKED: synthetic dependencies or trusted Node missing" >&2; exit 1; fi
for name in package.json package-lock.json tsconfig.json; do
  test -f "$FIXTURE/$name" || { echo "BLOCKED: missing $name" >&2; exit 1; }
  cp "$FIXTURE/$name" "$D/web/$name"
done
# APFS clone only, so no large second copy or network installation is needed.
cp -cR "$FIXTURE/node_modules" "$D/web/node_modules"
printf 'node_modules/\n' > "$D/web/.gitignore"
printf 'export const value = 0;\n' > "$D/web/src/a.ts"
printf 'import {test} from "node:test";\nimport assert from "node:assert/strict";\nimport {value} from "../src/a.ts";\ntest("value",()=>assert.equal(value,1));\n' > "$D/web/tests/a.test.ts"
git -C "$D/web" init -q
git -C "$D/web" add src tests package.json package-lock.json tsconfig.json .gitignore
git -C "$D/web" -c user.name=Synthetic -c user.email=fixture@example.invalid commit -qm 'Synthetic mission fixture'
export STUDIO_TEST_ENGINE="$PWD/Engine"
swiftc -O -parse-as-library Sources/Integration.swift Tests/MissionGraphTest.swift -o "$D/mission-graph-test"
"$D/mission-graph-test" "$D" "$PWD/Engine/blusil" "$NODE"
test -z "$(git -C "$D/web" status --porcelain)"
