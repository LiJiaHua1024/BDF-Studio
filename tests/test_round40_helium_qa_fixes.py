"""Wave 40 Helium QA regression tests."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

import bdf_studio.cli as cli
from bdf_studio.core.models import RenderJobStatus, RenderMode
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.server.render_service import RenderService


def test_w40_cli_server_cancel_job_raises_on_timeout_and_returns_none_on_conn_refused(monkeypatch):
    def raise_timeout(req, timeout=1.0):
        raise TimeoutError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", raise_timeout)
    with pytest.raises(SystemExit, match="timed out"):
        cli.server_cancel_job("job_timeout")

    def raise_url_timeout(req, timeout=1.0):
        raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr(urllib.request, "urlopen", raise_url_timeout)
    with pytest.raises(SystemExit, match="timed out"):
        cli.server_cancel_job("job_url_timeout")

    def raise_conn_refused(req, timeout=1.0):
        raise urllib.error.URLError(ConnectionRefusedError("connection refused"))

    monkeypatch.setattr(urllib.request, "urlopen", raise_conn_refused)
    assert cli.server_cancel_job("job_offline") is None


def test_w40_cli_cmd_cancel_render_job_uses_atomic_cancel_offline_job(tmp_path: Path, monkeypatch, capsys):
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cli, "DATA", tmp_path)
    monkeypatch.setattr(cli, "server_cancel_job", lambda job_id: None)

    store = ProjectStore(tmp_path / "projects")
    writer = RenderService(store, tmp_path / "renders")
    project = store.create("w40 cli cancel")
    queued = writer.create_job(project.id, mode=RenderMode.SVS_SCORE, track_id=project.tracks[0].id)
    raced = writer.create_job(project.id, mode=RenderMode.SVS_SCORE, track_id=project.tracks[0].id)

    # Simulate a stale in-memory service snapshot that still sees `raced` as queued
    # while another process has already marked it `running` on disk.
    stale_service = RenderService(store, tmp_path / "renders")
    assert stale_service.jobs[raced.id].status == RenderJobStatus.QUEUED
    writer.jobs[raced.id].status = RenderJobStatus.RUNNING
    writer.jobs[raced.id].message = "running on live server"
    writer._persist_jobs()
    monkeypatch.setattr(cli, "services", lambda: (store, stale_service))

    with pytest.raises(SystemExit, match="running render job is owned by another live process"):
        cli.cmd_cancel_render_job(SimpleNamespace(job=raced.id))

    with pytest.raises(SystemExit, match="render job not found"):
        cli.cmd_cancel_render_job(SimpleNamespace(job="job_does_not_exist"))

    cli.cmd_cancel_render_job(SimpleNamespace(job=queued.id))
    payload = json.loads(capsys.readouterr().out)
    assert payload["id"] == queued.id
    assert payload["status"] == "canceled"

    reloaded = RenderService(store, tmp_path / "renders")
    assert reloaded.jobs[raced.id].status == RenderJobStatus.RUNNING
    assert reloaded.jobs[queued.id].status == RenderJobStatus.CANCELED
