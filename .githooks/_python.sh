#!/bin/sh
# Shared by the hooks: find a working Python 3 and put it in $PY.
PY=""
for candidate in python python3 py; do
    if command -v "$candidate" >/dev/null 2>&1 \
        && "$candidate" -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)" >/dev/null 2>&1; then
        PY="$candidate"
        break
    fi
done
if [ -z "$PY" ]; then
    echo "public guard: no Python 3.9+ found, so the checks cannot run. Refusing to continue." >&2
    exit 1
fi
