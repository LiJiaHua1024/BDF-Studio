from fastapi.testclient import TestClient

import bdf_studio.server.app as app_module
from bdf_studio.core.project_store import ProjectStore


def test_project_list_preserves_corrupt_file_as_non_openable_entry(tmp_path):
    store = ProjectStore(tmp_path / "projects")
    valid = store.create("valid song")
    corrupt = store.create("important corrupted song")
    corrupt_path = store.path_for(corrupt.id)
    corrupt_path.write_text("{ not valid json", encoding="utf-8")

    entries = store.list()
    valid_ids = {entry["id"] for entry in entries if not entry.get("corrupt")}
    corrupt_entries = [entry for entry in entries if entry.get("corrupt")]
    assert valid.id in valid_ids
    assert len(corrupt_entries) == 1
    entry = corrupt_entries[0]
    assert entry["id"] == corrupt.id
    assert entry["file_name"] == corrupt_path.name
    assert entry["openable"] is False
    assert "unreadable" in entry["error"]


def test_rest_corrupt_project_fetch_is_controlled_and_listing_remains_visible(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    corrupt = store.create("important corrupted song")
    corrupt_path = store.path_for(corrupt.id)
    corrupt_path.write_text("{ not valid json", encoding="utf-8")
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)

    listing = client.get("/api/projects")
    assert listing.status_code == 200
    entries = listing.json()
    row = next((item for item in entries if item["id"] == corrupt.id), None)
    assert row is not None
    assert row["corrupt"] is True
    assert row["openable"] is False

    direct = client.get(f"/api/projects/{corrupt.id}")
    assert direct.status_code == 422
    assert "unreadable" in direct.json()["detail"]
    assert corrupt_path.name in direct.json()["detail"]


def test_rest_corrupt_project_mutation_paths_are_controlled_and_non_destructive(tmp_path, monkeypatch):
    store = ProjectStore(tmp_path / "projects")
    corrupt = store.create("important corrupted song")
    original_payload = corrupt.model_dump(mode="json")
    corrupt_path = store.path_for(corrupt.id)
    corrupt_bytes = b"{ not valid json"
    corrupt_path.write_bytes(corrupt_bytes)
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)

    put = client.put(f"/api/projects/{corrupt.id}", json=original_payload)
    assert put.status_code == 422
    assert "unreadable" in put.json()["detail"]
    assert corrupt_path.read_bytes() == corrupt_bytes

    duplicate = client.post(f"/api/projects/{corrupt.id}/duplicate")
    assert duplicate.status_code == 422
    assert "unreadable" in duplicate.json()["detail"]
    assert corrupt_path.read_bytes() == corrupt_bytes
