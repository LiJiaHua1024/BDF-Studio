import concurrent.futures
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent


def unused_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def start_server(tmp_path: Path, port: int):
    data = tmp_path / "data"
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(data)
    env["BDF_STUDIO_PORT"] = str(port)
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    server = subprocess.Popen(
        [sys.executable, "-m", "bdf_studio.server.app"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 12
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=0.4).status_code == 200:
                return server, base
        except Exception:
            time.sleep(0.08)
    server.terminate()
    raise RuntimeError("server did not start")


def stop_server(server: subprocess.Popen) -> None:
    server.terminate()
    try:
        server.wait(timeout=5)
    except subprocess.TimeoutExpired:
        server.kill()
        server.wait(timeout=5)


def create_project(base: str) -> tuple[str, str]:
    response = httpx.post(f"{base}/api/projects", json={"title": "mutation concurrency"}, timeout=4)
    assert response.status_code == 200, response.text
    project = response.json()
    return project["id"], project["tracks"][0]["id"]


def post_note(base: str, project_id: str, track_id: str, index: int, start_ticks: int | None = None, barrier: threading.Barrier | None = None):
    payload = {
        "start_ticks": index * 120 if start_ticks is None else start_ticks,
        "duration_ticks": 60,
        "pitch": 60 + (index % 12),
        "velocity": 90,
        "lyric": "啊",
    }
    if barrier is not None:
        barrier.wait(timeout=8)
    response = httpx.post(f"{base}/api/projects/{project_id}/tracks/{track_id}/notes", json=payload, timeout=10)
    return index, response.status_code, response.text


def note_count(base: str, project_id: str) -> int:
    project = httpx.get(f"{base}/api/projects/{project_id}", timeout=4).json()
    return len(project["tracks"][0]["notes"])


def test_simultaneous_independent_project_note_mutations_all_persist(tmp_path):
    port = unused_port()
    server, base = start_server(tmp_path, port)
    try:
        project_id, track_id = create_project(base)
        count = 12
        barrier = threading.Barrier(count)
        with concurrent.futures.ThreadPoolExecutor(max_workers=count) as pool:
            results = list(pool.map(lambda index: post_note(base, project_id, track_id, index, barrier=barrier), range(count)))
        assert all(status == 200 for _, status, _ in results), results
        assert len({json.loads(text)["id"] for _, _, text in results}) == count
        assert note_count(base, project_id) == count
    finally:
        stop_server(server)


def test_simultaneous_conflicting_note_mutations_keep_truthful_422(tmp_path):
    port = unused_port()
    server, base = start_server(tmp_path, port)
    try:
        project_id, track_id = create_project(base)
        barrier = threading.Barrier(2)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda index: post_note(base, project_id, track_id, index, start_ticks=0, barrier=barrier), range(2)))
        statuses = sorted(status for _, status, _ in results)
        assert statuses == [200, 422], results
        assert note_count(base, project_id) == 1
    finally:
        stop_server(server)


def test_project_mutation_serialization_scope_is_method_and_path_bounded():
    from bdf_studio.server.app import should_serialize_project_mutation

    assert should_serialize_project_mutation("POST", "/api/projects/project_x/tracks/track_y/notes") is True
    assert should_serialize_project_mutation("PUT", "/api/projects/project_x") is True
    assert should_serialize_project_mutation("PATCH", "/api/projects/project_x/organization") is True
    assert should_serialize_project_mutation("DELETE", "/api/projects/project_x") is True
    assert should_serialize_project_mutation("GET", "/api/projects/project_x") is False
    assert should_serialize_project_mutation("GET", "/api/projects") is False
    assert should_serialize_project_mutation("POST", "/api/projects") is False, "creation has no pre-existing project writer to serialize against"
    assert should_serialize_project_mutation("POST", "/api/handoff/scan") is False
    assert should_serialize_project_mutation("POST", "/api/projects/project_x/render/vocal") is False, "long-running render engines must not be held inside the mutation lock"
