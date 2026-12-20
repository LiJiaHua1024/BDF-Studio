#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv
fi
if ! .venv/bin/python -c 'import fastapi, uvicorn, bdf_studio.server.app' 2>/dev/null || [ ! -x .venv/bin/bdf-server ]; then
  if [ "${BDF_STUDIO_INSTALL_DEV:-${OPENACE_INSTALL_DEV:-0}}" = "1" ]; then
    .venv/bin/pip install -e '.[dev]'
  else
    .venv/bin/pip install -e .
  fi
fi
if [ ! -f frontend/dist/index.html ]; then
  if [ ! -d frontend/node_modules ]; then
    (cd frontend && npm install)
  fi
  (cd frontend && npm run build)
fi
exec .venv/bin/bdf-server "$@"
