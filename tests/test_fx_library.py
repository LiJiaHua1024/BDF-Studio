import json
import os
import subprocess
import sys

import pytest

from bdf_studio.core.fx_library import (
    apply_chain_to_project,
    delete_user_chain,
    library_payload,
    library_root,
    list_user_chains,
    load_state,
    premade_chain_presets,
    record_effect_use,
    rename_user_chain,
    save_user_chain,
    set_effect_like,
)
from bdf_studio.core.models import EffectInstance, Project, Track


def test_fx_library_state_chain_crud_and_application_are_validated_and_persistent(tmp_path):
    root = library_root(tmp_path)
    payload = library_payload(root)
    assert len(payload["effects"]) == 6
    assert {chain["id"] for chain in payload["chains"]} == {chain["id"] for chain in premade_chain_presets()}
    assert payload["truth"]

    effect = EffectInstance(type="little_compressor")
    effect.little_compressor.threshold_db = -31
    chain = save_user_chain(root, "Lead chain", [effect.model_dump(mode="json")])
    assert chain["effects"][0]["little_compressor"]["threshold_db"] == -31
    assert list_user_chains(root)[0]["name"] == "Lead chain"
    renamed = rename_user_chain(root, chain["id"], "Renamed chain")
    assert renamed["name"] == "Renamed chain"

    set_effect_like(root, "eq3", True)
    record_effect_use(root, "little_limiter")
    state = load_state(root)
    assert state["likes"] == ["eq3"]
    assert state["recent"][0]["key"] == "little_limiter"

    project = Project(title="FX")
    track = project.add_track(Track(name="Lead"))
    existing = EffectInstance(type="eq3")
    track.effects.append(existing)
    additions = apply_chain_to_project(project, track.id, chain["id"], root)
    assert len(track.effects) == 2
    assert additions[0].id != chain["effects"][0]["id"]
    assert additions[0].little_compressor.threshold_db == -31

    with pytest.raises(ValueError, match="1-24"):
        save_user_chain(root, "empty", [])
    with pytest.raises(ValueError, match="premade"):
        delete_user_chain(root, "openace_vocal_cleanup")
    delete_user_chain(root, chain["id"])
    assert list_user_chains(root) == []


def test_fx_library_http_cli_and_mcp_atoms_roundtrip(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.mcp_server as mcp_server
    import bdf_studio.server.app as app_module
    from bdf_studio.core.project_store import ProjectStore

    http_store = ProjectStore(tmp_path / "http-projects")
    monkeypatch.setattr(app_module, "store", http_store)
    monkeypatch.setattr(app_module, "DATA", tmp_path / "http-data")
    project = http_store.create("FX library HTTP")
    track = project.tracks[0]
    client = TestClient(app_module.app)
    created = client.post(f"/api/projects/{project.id}/tracks/{track.id}/effects", json={"type": "little_reverb"})
    assert created.status_code == 200, created.text
    effect = created.json()
    saved = client.post("/api/fx-library/chains", json={"name": "HTTP chain", "effects": [effect]})
    assert saved.status_code == 200, saved.text
    chain_id = saved.json()["id"]
    assert client.put("/api/fx-library/likes/little_reverb", json={"liked": True}).status_code == 200
    assert client.post("/api/fx-library/recent/little_reverb").status_code == 200
    listing = client.get("/api/fx-library")
    assert listing.status_code == 200
    body = listing.json()
    assert "little_reverb" in body["likes"]
    assert body["recent"][0]["key"] == "little_reverb"
    assert any(item["id"] == chain_id and item["name"] == "HTTP chain" for item in body["chains"])
    applied = client.post(f"/api/projects/{project.id}/apply-fx-chain/{chain_id}", json={"target": "master"})
    assert applied.status_code == 200, applied.text
    applied_effect = applied.json()["effects"][0]
    assert applied_effect["id"] != effect["id"]
    assert http_store.get(project.id).master_effects[0].type == "little_reverb"
    renamed = client.patch(f"/api/fx-library/chains/{chain_id}", json={"name": "HTTP renamed"})
    assert renamed.status_code == 200 and renamed.json()["name"] == "HTTP renamed"
    assert client.delete(f"/api/fx-library/chains/{chain_id}").status_code == 200

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "cli-data")
    env["BDF_STUDIO_CI_SYNTH_FIXTURE"] = "1"
    def cli(*args):
        result = subprocess.run([sys.executable, "-m", "bdf_studio.cli", *args], cwd=os.getcwd(), env=env, encoding="utf-8", capture_output=True)
        assert result.returncode == 0, result.stderr + result.stdout
        return json.loads(result.stdout)
    cli_project = cli("create-project", "--title", "FX chain CLI")
    cli_track = cli_project["tracks"][0]
    cli_effect = cli("add-effect", cli_project["id"], cli_track["id"], "--type", "little_deesser")
    cli_chain = cli("save-fx-chain", cli_project["id"], cli_track["id"], "CLI chain", "--effect-ids", cli_effect["id"])
    assert cli_chain["effects"][0]["type"] == "little_deesser"
    cli_applied = cli("apply-fx-chain", cli_project["id"], "master", cli_chain["id"])
    assert cli_applied["effects"][0]["id"] != cli_effect["id"]
    cli_listing = cli("list-fx-library")
    assert any(item["id"] == cli_chain["id"] for item in cli_listing["chains"])
    cli_liked = cli("like-fx", "little_deesser")
    assert "little_deesser" in cli_liked["likes"]
    cli_renamed = cli("rename-fx-chain", cli_chain["id"], "CLI renamed")
    assert cli_renamed["name"] == "CLI renamed"
    assert cli("delete-fx-chain", cli_chain["id"])["deleted"] is True

    mcp_store = ProjectStore(tmp_path / "mcp-projects")
    monkeypatch.setattr(mcp_server, "store", mcp_store)
    monkeypatch.setattr(mcp_server, "DATA", tmp_path / "mcp-data")
    mcp_project = mcp_store.create("FX chain MCP")
    mcp_track = mcp_project.tracks[0]
    mcp_effect = json.loads(mcp_server.add_effect(mcp_project.id, mcp_track.id, "vocal_eq"))
    mcp_chain = json.loads(mcp_server.save_fx_chain(mcp_project.id, mcp_track.id, "MCP chain", [mcp_effect["id"]]))
    assert mcp_chain["effects"][0]["type"] == "vocal_eq"
    mcp_applied = json.loads(mcp_server.apply_fx_chain(mcp_project.id, "master", mcp_chain["id"]))
    assert mcp_applied["effects"][0]["id"] != mcp_effect["id"]
    mcp_listing = json.loads(mcp_server.list_fx_library())
    assert any(item["id"] == mcp_chain["id"] for item in mcp_listing["chains"])
    assert json.loads(mcp_server.rename_fx_chain(mcp_chain["id"], "MCP renamed"))["name"] == "MCP renamed"
    assert json.loads(mcp_server.delete_fx_chain(mcp_chain["id"]))["deleted"] is True
