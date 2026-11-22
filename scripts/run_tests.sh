#!/usr/bin/env bash
# Isolated, offline stdlib tests; does not install packages or start a gateway.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${MAX_TEST_PYTHON:-$(command -v python)}"
HERMES_SOURCE="${MAX_HERMES_SOURCE:-}"
if [ -z "$HERMES_SOURCE" ]; then
    HERMES_SOURCE="$("$PYTHON" -c 'from importlib.util import find_spec; from pathlib import Path; s=find_spec("hermes_constants"); print(Path(s.origin).parent if s and s.origin else "")')"
fi
if [ ! -f "$HERMES_SOURCE/hermes_constants.py" ] || [ ! -d "$HERMES_SOURCE/locales" ]; then
    printf '%s\n' 'Set MAX_HERMES_SOURCE to a compatible Hermes source checkout (including locales).' >&2
    exit 2
fi
SCRATCH="${MAX_TEST_SCRATCH:-${TMPDIR:-${XDG_CACHE_HOME:-$HOME/.cache}/hermes}/max-platform-tests}"
mkdir -p "$SCRATCH"
RUN="$(mktemp -d "$SCRATCH/max-plugin-tests.XXXXXXXX")"
trap 'rm -rf -- "$RUN"' EXIT
mkdir -p "$RUN/home" "$RUN/hermes" "$RUN/runtime" "$RUN/tmp" "$RUN/bundled"
cd "$ROOT"
if [ "$#" -eq 0 ]; then
    set -- discover -s tests -v
fi
env -i PATH="$PATH" HOME="$RUN/home" HERMES_HOME="$RUN/hermes" \
    HERMES_RUNTIME_DIR="$RUN/runtime" HERMES_BUNDLED_PLUGINS="$RUN/bundled" \
    HERMES_BUNDLED_LOCALES="$HERMES_SOURCE/locales" \
    TMPDIR="$RUN/tmp" PYTHONPATH="$ROOT:$HERMES_SOURCE" \
    PYTHONDONTWRITEBYTECODE=1 PYTHONHASHSEED=0 TZ=UTC LANG=C.UTF-8 \
    "$PYTHON" -m unittest "$@"
