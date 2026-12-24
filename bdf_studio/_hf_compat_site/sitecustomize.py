"""Automatic huggingface-hub>=2.0 compatibility shim for external engine subprocesses."""
from __future__ import annotations

try:
    from bdf_studio.engines.downloader import ensure_huggingface_hub_compat

    ensure_huggingface_hub_compat()
except Exception:
    pass
