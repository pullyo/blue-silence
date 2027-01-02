#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1
bash build.sh
A="$PWD/build/Blue Silence Studio.app"
codesign --verify --deep --strict "$A"
export STUDIO_TEST_ENGINE="$A/Contents/Resources/Engine"
bash test-offline.sh "$STUDIO_TEST_ENGINE/blusil"
PYTHONPATH="$STUDIO_TEST_ENGINE" python3 -m unittest discover -s Tests -v
