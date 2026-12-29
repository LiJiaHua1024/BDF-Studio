import json
import urllib.request

from bdf_studio.core.service_discovery import (
    clear_loopback_discovery,
    loopback_server_base_url,
    write_loopback_discovery,
)


def test_loopback_server_base_url_honors_bdf_studio_port(monkeypatch, tmp_path):
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BDF_STUDIO_PORT", "8899")
    assert loopback_server_base_url() == "http://127.0.0.1:8899"
    monkeypatch.setenv("BDF_STUDIO_PORT", "invalid")
    assert loopback_server_base_url() == "http://127.0.0.1:8787"


def test_loopback_server_base_url_uses_runtime_discovery_for_cli_port(monkeypatch, tmp_path):
    monkeypatch.delenv("BDF_STUDIO_PORT", raising=False)
    monkeypatch.delenv("BDF_STUDIO_PORT", raising=False)
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path))
    assert write_loopback_discovery("127.0.0.1", 8898) is not None
    assert loopback_server_base_url() == "http://127.0.0.1:8898"
    clear_loopback_discovery()
    assert loopback_server_base_url() == "http://127.0.0.1:8787"


def test_loopback_discovery_ignores_non_loopback_bind(monkeypatch, tmp_path):
    monkeypatch.delenv("BDF_STUDIO_PORT", raising=False)
    monkeypatch.delenv("BDF_STUDIO_PORT", raising=False)
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path))
    assert write_loopback_discovery("192.0.2.10", 8898) is None
    assert loopback_server_base_url() == "http://127.0.0.1:8787"


def test_loopback_discovery_ignores_stale_pid(monkeypatch, tmp_path):
    monkeypatch.delenv("BDF_STUDIO_PORT", raising=False)
    monkeypatch.delenv("BDF_STUDIO_PORT", raising=False)
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path))
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "server.json").write_text(json.dumps({"pid": 99999999, "host": "127.0.0.1", "port": 8898}), encoding="utf-8")
    assert loopback_server_base_url() == "http://127.0.0.1:8787"


def test_cli_and_mcp_cancel_requests_use_bdf_studio_port(monkeypatch, tmp_path):
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path))
    import bdf_studio.cli as cli
    import bdf_studio.mcp_server as mcp

    monkeypatch.setenv("BDF_STUDIO_PORT", "8899")
    urls = []

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"status": "canceled"}).encode("utf-8")

    def fake_urlopen(request, timeout=0):
        urls.append(request.full_url)
        return FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert cli.server_cancel_job("job-test")["status"] == "canceled"
    assert json.loads(mcp.cancel_render_job("job-test"))["status"] == "canceled"
    assert urls == [
        "http://127.0.0.1:8899/api/jobs/job-test/cancel",
        "http://127.0.0.1:8899/api/jobs/job-test/cancel",
    ]


def test_server_run_passes_in_module_app_to_uvicorn_and_clears_bind_target(monkeypatch, tmp_path):
    monkeypatch.setenv("BDF_STUDIO_DATA_DIR", str(tmp_path))
    import bdf_studio.server.app as server_app

    seen = {}

    def fake_uvicorn_run(target, host, port, reload, timeout_keep_alive, **_loop_options):
        seen["target"] = target
        seen["host"] = host
        seen["port"] = port
        seen["reload"] = reload
        seen["timeout_keep_alive"] = timeout_keep_alive
        seen["bind_target_during_run"] = server_app._RUNTIME_BIND_TARGET

    monkeypatch.setattr(server_app.uvicorn, "run", fake_uvicorn_run)
    server_app.run(["--host", "127.0.0.1", "--port", "9123"])
    assert seen["target"] is server_app.app
    assert seen["bind_target_during_run"] == ("127.0.0.1", 9123)
    assert server_app._RUNTIME_BIND_TARGET is None
