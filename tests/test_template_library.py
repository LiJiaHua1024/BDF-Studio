import json
import os
import re
import subprocess
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

import bdf_studio.core.templates as template_module
from bdf_studio.core.models import AudioClip, Project, Track, TrackType, UnisonVoice, VideoClip
from bdf_studio.core.project_store import ProjectStore
from bdf_studio.core.templates import (
    TEMPLATE_ASSET_URI_PREFIX,
    TEMPLATE_PACKAGE_SUFFIX,
    LocalTemplateLibrary,
)


def write_wav(path: Path, frequency=440.0):
    sr = 22050
    t = np.arange(sr // 2) / sr
    sf.write(str(path), 0.2 * np.sin(2 * np.pi * frequency * t), sr, subtype="PCM_24")
    return path


def make_project(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    source = write_wav(tmp_path / "source.wav")
    render = write_wav(tmp_path / "render.wav", 660.0)
    reference = write_wav(tmp_path / "reference.wav", 330.0)
    video = tmp_path / "video.mp4"
    video.write_bytes(b"bdf_studio-test-video")
    project = Project(title="Template Source")
    track = Track(name="Audio", type=TrackType.AUDIO, reference_voice_path=str(reference), render_path=str(render))
    track.unison_voices.append(UnisonVoice(reference_voice_path=str(reference)))
    track.clips.append(AudioClip(path=str(source), start_ticks=480, duration_ticks=480, warp_source={"path": str(source), "visible_seconds": 0.5}))
    project.tracks.append(track)
    project.video_track.clip = VideoClip(path=str(video), start_ticks=0, duration_ticks=960, duration_seconds=1.0)
    return project, source, reference


def test_template_save_list_instantiate_independent_assets(tmp_path):
    project, source, reference = make_project(tmp_path)
    store = ProjectStore(tmp_path / "projects")
    library = LocalTemplateLibrary(tmp_path / "templates", tmp_path / "instances")

    metadata = library.save_template(project, "My Template", "  local   template  ", ["pop", "pop", "中文"])
    assert metadata["name"] == "My Template"
    assert metadata["description"] == "local template"
    assert metadata["tags"] == ["pop", "中文"]
    assert metadata["asset_count"] >= 3
    listed = library.list_templates("pop")[0]
    assert listed["id"] == metadata["id"]
    assert "assets" not in listed
    assert library.list_templates("missing") == []

    source.write_bytes(b"corrupt original after save")
    reference.unlink()
    instance = library.instantiate(metadata["id"], store, "Instance Title")
    assert instance.id != project.id
    assert instance.title == "Instance Title"
    assert instance.metadata["template_instance_of"] == metadata["id"]
    clip_path = Path(instance.tracks[0].clips[0].path)
    assert clip_path.is_file()
    assert clip_path != source
    assert instance.tracks[0].clips[0].warp_source["path"] == str(clip_path)
    assert Path(instance.tracks[0].reference_voice_path).is_file()
    assert Path(instance.tracks[0].unison_voices[0].reference_voice_path).is_file()
    assert Path(instance.video_track.clip.path).is_file()
    assert store.get(instance.id).title == "Instance Title"

    # Deleting the template must not affect already instantiated independent assets.
    assert library.delete_template(metadata["id"])
    assert clip_path.is_file()
    assert not library.delete_template(metadata["id"])
    instance_root = clip_path.parent.parent
    library.cleanup_instance_assets(instance.id)
    assert not instance_root.exists()


def test_template_validation_integrity_and_missing_media(tmp_path):
    project, source, _ = make_project(tmp_path)
    store = ProjectStore(tmp_path / "projects")
    library = LocalTemplateLibrary(tmp_path / "templates", tmp_path / "instances")
    with pytest.raises(ValueError, match="name"):
        library.save_template(project, " ")
    with pytest.raises(ValueError, match="description"):
        library.save_template(project, "x", "x" * 501)

    metadata = library.save_template(project, "Integrity")
    asset = tmp_path / "templates" / metadata["id"] / "assets" / metadata["assets"][0]["asset"]
    asset.write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="integrity"):
        library.instantiate(metadata["id"], store)
    assert not (tmp_path / "instances").exists() or not any((tmp_path / "instances").iterdir())
    (tmp_path / "templates" / metadata["id"] / "template.json").write_text("not json", encoding="utf-8")
    assert library.delete_template(metadata["id"]), "corrupt templates must remain deletable as the remediation path"

    relative_project = Project(title="Relative")
    relative_project.tracks.append(Track(name="Audio", type=TrackType.AUDIO, clips=[AudioClip(path="relative.wav", start_ticks=0, duration_ticks=1)]))
    with pytest.raises(ValueError, match="absolute durable"):
        library.save_template(relative_project, "Relative")

    source.unlink()
    with pytest.raises(ValueError, match="required project media is missing"):
        library.save_template(project, "Missing")


def test_template_api_cli_and_mcp(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module

    store = ProjectStore(tmp_path / "api-projects")
    library = LocalTemplateLibrary(tmp_path / "api-templates", tmp_path / "api-instances")
    monkeypatch.setattr(app_module, "store", store)
    monkeypatch.setattr(app_module, "template_library", library)
    client = TestClient(app_module.app)
    project, source, _ = make_project(tmp_path / "api")
    store.save(project)

    before = len(library.list_templates())
    response = client.post(f"/api/projects/{project.id}/templates", json={"name": "API Template", "description": "local", "tags": ["api"], "unknown": True})
    assert response.status_code == 422
    assert len(library.list_templates()) == before
    response = client.post(f"/api/projects/{project.id}/templates", json={"name": "API Template", "description": "local", "tags": ["api"]})
    assert response.status_code == 200, response.text
    metadata = response.json()
    assert metadata["local_only"] is True
    assert client.get("/api/templates", params={"query": "api"}).json()[0]["id"] == metadata["id"]
    response = client.post(f"/api/templates/{metadata['id']}/instantiate", json={"title": "API Instance", "extra": 1})
    assert response.status_code == 422
    response = client.post(f"/api/templates/{metadata['id']}/instantiate", json={"title": "API Instance"})
    assert response.status_code == 200, response.text
    instance = response.json()
    assert instance["id"] != project.id
    assert Path(instance["tracks"][0]["clips"][0]["path"]).is_file()

    monkeypatch.setattr(app_module, "TEMPLATE_EXPORTS", tmp_path / "api-template-exports")
    (tmp_path / "api-template-exports").mkdir()
    download = client.get(f"/api/templates/{metadata['id']}/export")
    assert download.status_code == 200, download.text
    assert "bdf-template.zip" in download.headers.get("content-disposition", "")
    package_bytes = download.content
    upload = client.post("/api/templates/import", files={"file": ("browser.bdf-template.zip", package_bytes, "application/zip")})
    assert upload.status_code == 200, upload.text
    assert upload.json()["imported_from_package"] is True
    wrong_name = client.post("/api/templates/import", files={"file": ("browser.zip", package_bytes, "application/zip")})
    assert wrong_name.status_code == 422

    # CLI uses the same core library and exposes machine-readable JSON.
    import os
    import subprocess
    import sys
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "cli-data")
    store.create("CLI Source")
    # Reuse the already validated template id only to prove CLI list/instantiate behavior against isolated CLI data.
    cli_library = LocalTemplateLibrary(tmp_path / "cli-data" / "templates", tmp_path / "cli-data" / "template_instances")
    cli_metadata = cli_library.save_template(project, "CLI Template", tags=["cli"])
    listed = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "list-templates", "--query", "cli"], cwd=Path(__file__).resolve().parent.parent, env=env, encoding="utf-8", capture_output=True)
    assert listed.returncode == 0, listed.stderr
    assert json.loads(listed.stdout)[0]["id"] == cli_metadata["id"]
    instantiated = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "instantiate-template", cli_metadata["id"], "--title", "CLI Instance"], cwd=Path(__file__).resolve().parent.parent, env=env, encoding="utf-8", capture_output=True)
    assert instantiated.returncode == 0, instantiated.stderr
    cli_instance = json.loads(instantiated.stdout)
    assert cli_instance["title"] == "CLI Instance"
    package_target = tmp_path / "cli-package.bdf-template.zip"
    exported = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "export-template", cli_metadata["id"], str(package_target)], cwd=Path(__file__).resolve().parent.parent, env=env, encoding="utf-8", capture_output=True)
    assert exported.returncode == 0, exported.stderr
    assert json.loads(exported.stdout)["file_name"] == package_target.name
    assert package_target.is_file()
    imported = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "import-template", str(package_target)], cwd=Path(__file__).resolve().parent.parent, env=env, encoding="utf-8", capture_output=True)
    assert imported.returncode == 0, imported.stderr
    imported_metadata = json.loads(imported.stdout)
    assert imported_metadata["imported_from_package"] is True
    builtin_list = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "list-builtin-templates"], cwd=Path(__file__).resolve().parent.parent, env=env, encoding="utf-8", capture_output=True)
    assert builtin_list.returncode == 0, builtin_list.stderr
    assert len(json.loads(builtin_list.stdout)) == 4
    builtin_created = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "create-builtin-template", "pop-ballad-4x4", "--title", "CLI Ballad"], cwd=Path(__file__).resolve().parent.parent, env=env, encoding="utf-8", capture_output=True)
    assert builtin_created.returncode == 0, builtin_created.stderr
    assert json.loads(builtin_created.stdout)["metadata"]["builtin_template_id"] == "pop-ballad-4x4"

    deleted = subprocess.run([sys.executable, "-m", "bdf_studio.cli", "delete-template", cli_metadata["id"]], cwd=Path(__file__).resolve().parent.parent, env=env, encoding="utf-8", capture_output=True)
    assert deleted.returncode == 0, deleted.stderr
    assert json.loads(deleted.stdout)["ok"] is True
    assert Path(cli_instance["tracks"][0]["clips"][0]["path"]).is_file()


@pytest.mark.asyncio
async def test_template_mcp_tool(tmp_path):
    pytest.importorskip("mcp")
    import os
    import sys

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "mcp-data")
    params = StdioServerParameters(command=sys.executable, args=["-m", "bdf_studio.mcp_server", "--transport", "stdio", "--legacy-tools"], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            assert {"save_project_template", "list_project_templates", "instantiate_project_template", "delete_project_template", "export_project_template", "import_project_template", "list_builtin_project_templates", "create_builtin_project_template"}.issubset({tool.name for tool in tools.tools})
            created = await session.call_tool("create_project", {"title": "MCP Template Source"})
            project = json.loads(created.content[0].text)
            saved = await session.call_tool("save_project_template", {"project_id": project["id"], "name": "MCP Template", "description": "local", "tags": "mcp"})
            metadata = json.loads(saved.content[0].text)
            instantiated = await session.call_tool("instantiate_project_template", {"template_id": metadata["id"], "title": "MCP Instance"})
            instance = json.loads(instantiated.content[0].text)
            assert instance["title"] == "MCP Instance"
            assert instance["id"] != project["id"]
            listed = await session.call_tool("list_project_templates", {"query": "mcp"})
            assert json.loads(listed.content[0].text)[0]["id"] == metadata["id"]
            package_path = tmp_path / "mcp.bdf-template.zip"
            exported = await session.call_tool("export_project_template", {"template_id": metadata["id"], "target_path": str(package_path)})
            assert json.loads(exported.content[0].text)["file_name"] == package_path.name
            imported = await session.call_tool("import_project_template", {"package_path": str(package_path)})
            assert json.loads(imported.content[0].text)["imported_from_package"] is True
            builtin_catalog = await session.call_tool("list_builtin_project_templates", {})
            assert len(json.loads(builtin_catalog.content[0].text)) == 4
            builtin_created = await session.call_tool("create_builtin_project_template", {"template_id": "satb-a-cappella", "title": "MCP Choir"})
            builtin_project = json.loads(builtin_created.content[0].text)
            assert builtin_project["title"] == "MCP Choir"
            assert len(builtin_project["tracks"]) == 4


def test_template_package_roundtrip_is_portable_and_voice_manifest_safe(tmp_path):
    project, source, reference = make_project(tmp_path / "roundtrip")
    project.tracks[0].voice_id = "voice_custom"
    project.tracks[0].unison_voices[0].voice_id = "voice_custom"
    unrelated_secret = tmp_path / "roundtrip" / "unrelated-secret.txt"
    unrelated_secret.write_text("must not be packaged merely because metadata mentions it", encoding="utf-8")
    project.metadata["job_provenance"] = {
        "existing_unrelated_path": str(unrelated_secret),
        "missing_unrelated_path": str(tmp_path / "roundtrip" / "missing-input.wav"),
    }
    library = LocalTemplateLibrary(tmp_path / "roundtrip-templates", tmp_path / "roundtrip-instances")
    metadata = library.save_template(
        project,
        "Portable Template",
        "round trip",
        ["portable"],
        voice_profiles=[{
            "id": "voice_custom",
            "name": "Alice Custom Voice",
            "origin": "custom",
            "native_language": "zh",
            "license_label": "user-owned reference",
            "tags": ["lead", "mandarin"],
        }],
    )
    assert metadata["schema_version"] == 2
    assert all("source_path" not in item for item in metadata["assets"])
    voices = metadata["voice_references"]
    assert len(voices) == 1
    assert voices[0]["voice_id"] == "voice_custom"
    assert voices[0]["name"] == "Alice Custom Voice"
    assert voices[0]["native_language"] == "zh"
    assert voices[0]["license_label"] == "user-owned reference"
    assert voices[0]["reference_asset"] in {item["asset"] for item in metadata["assets"]}
    assert voices[0]["reference_sha256"]
    assert "reference_voice_path" not in voices[0]
    assert {use["role"] for use in voices[0]["uses"]} == {"track", "unison"}

    stored_text = (tmp_path / "roundtrip-templates" / metadata["id"] / "project.bdfproj").read_text(encoding="utf-8")
    assert TEMPLATE_ASSET_URI_PREFIX in stored_text
    assert str(source) not in stored_text
    assert str(reference) not in stored_text
    assert str(unrelated_secret) not in stored_text
    assert "unrelated-secret.txt" not in {item["asset"] for item in metadata["assets"]}
    stored_payload = json.loads(stored_text)
    assert stored_payload["metadata"]["job_provenance"]["existing_unrelated_path"] == ""
    assert stored_payload["metadata"]["job_provenance"]["missing_unrelated_path"] == ""

    package = tmp_path / "portable.bdf-template.zip"
    result = library.export_template(metadata["id"], package)
    assert result["file_name"] == package.name
    assert result["bytes"] == package.stat().st_size
    with zipfile.ZipFile(package) as archive:
        names = set(archive.namelist())
        assert {"bdf-template.json", "template.json", "project.bdfproj"}.issubset(names)
        exported_project = archive.read("project.bdfproj").decode("utf-8")
        exported_metadata = archive.read("template.json").decode("utf-8")
    assert str(tmp_path) not in exported_project
    assert str(tmp_path) not in exported_metadata
    assert TEMPLATE_ASSET_URI_PREFIX in exported_project

    imported_library = LocalTemplateLibrary(tmp_path / "imported-templates", tmp_path / "imported-instances")
    imported = imported_library.import_template(package)
    assert imported["imported_from_package"] is True
    assert imported["asset_count"] == metadata["asset_count"]
    assert imported["voice_references"][0]["name"] == "Alice Custom Voice"

    # The exporting machine's paths may now vanish; package asset URIs still remap correctly.
    source.unlink()
    reference.unlink()
    imported_store = ProjectStore(tmp_path / "imported-projects")
    instance = imported_library.instantiate(imported["id"], imported_store, "Imported Instance")
    assert instance.title == "Imported Instance"
    assert Path(instance.tracks[0].reference_voice_path).is_file()
    assert Path(instance.tracks[0].clips[0].path).is_file()
    assert instance.tracks[0].clips[0].warp_source["path"] == instance.tracks[0].clips[0].path

    with pytest.raises(ValueError, match=r"\.bdf-template\.zip"):
        library.export_template(metadata["id"], tmp_path / "wrong.zip")


def test_template_asset_names_are_validated_cross_platform():
    assert template_module._valid_asset_name("000-abcdef123456-source audio.wav")
    for value in ("", ".", "..", "CON.wav", "con.wav", "aux", "name:.wav", "trailing.", "trailing ", "bad\x00name.wav", "a/b.wav", "a\\b.wav"):
        assert not template_module._valid_asset_name(value), value


def test_legacy_v1_template_instantiates_and_exports_as_portable_package(tmp_path):
    project, source, _reference = make_project(tmp_path / "legacy")
    store = ProjectStore(tmp_path / "legacy-projects")
    library = LocalTemplateLibrary(tmp_path / "legacy-templates", tmp_path / "legacy-instances")
    metadata = library.save_template(project, "Legacy Converted")
    template_dir = tmp_path / "legacy-templates" / metadata["id"]
    project_path = template_dir / "project.bdfproj"
    payload = json.loads(project_path.read_text(encoding="utf-8"))
    assets = metadata["assets"]

    def legacy_rewrite(value):
        if isinstance(value, str) and value.startswith(TEMPLATE_ASSET_URI_PREFIX):
            asset_name = value[len(TEMPLATE_ASSET_URI_PREFIX):]
            return str(template_dir / "assets" / asset_name)
        if isinstance(value, list):
            return [legacy_rewrite(item) for item in value]
        if isinstance(value, dict):
            return {key: legacy_rewrite(item) for key, item in value.items()}
        return value

    project_path.write_text(json.dumps(legacy_rewrite(payload), ensure_ascii=False), encoding="utf-8")
    metadata_path = template_dir / "template.json"
    legacy_metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    legacy_metadata["schema_version"] = 1
    for index, item in enumerate(legacy_metadata["assets"]):
        item["source_path"] = str(template_dir / "assets" / item["asset"]) + f"#{index}"
    metadata_path.write_text(json.dumps(legacy_metadata, ensure_ascii=False), encoding="utf-8")

    instance = library.instantiate(metadata["id"], store, "Legacy Instance")
    assert Path(instance.tracks[0].clips[0].path).is_file()
    source.unlink()

    package = tmp_path / "legacy.bdf-template.zip"
    library.export_template(metadata["id"], package)
    imported_library = LocalTemplateLibrary(tmp_path / "legacy-imported-templates", tmp_path / "legacy-imported-instances")
    imported = imported_library.import_template(package)
    imported_instance = imported_library.instantiate(imported["id"], ProjectStore(tmp_path / "legacy-imported-projects"))
    assert Path(imported_instance.tracks[0].clips[0].path).is_file()
    assert imported["schema_version"] == 2
    assert len(assets) == imported["asset_count"]


def _rewrite_package_member(source: Path, target: Path, member_name: str, data: bytes) -> None:
    with zipfile.ZipFile(source) as zin, zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        replaced = False
        for info in zin.infolist():
            payload = data if info.filename == member_name else zin.read(info.filename)
            replaced = replaced or info.filename == member_name
            zout.writestr(info.filename, payload)
        assert replaced


def test_template_package_rejects_malicious_or_corrupt_members_without_partial_import(tmp_path, monkeypatch):
    project, _source, _reference = make_project(tmp_path / "security")
    library = LocalTemplateLibrary(tmp_path / "security-templates", tmp_path / "security-instances")
    metadata = library.save_template(project, "Package Security")
    valid = tmp_path / "valid.bdf-template.zip"
    library.export_template(metadata["id"], valid)
    import_root = tmp_path / "import-security-templates"

    traversal = tmp_path / "traversal.bdf-template.zip"
    with zipfile.ZipFile(traversal, "w") as archive:
        archive.writestr("../evil", "bad")
    importer = LocalTemplateLibrary(import_root, tmp_path / "import-security-instances")
    with pytest.raises(ValueError, match="unsafe|unexpected"):
        importer.import_template(traversal)

    symlink = tmp_path / "symlink.bdf-template.zip"
    with zipfile.ZipFile(symlink, "w") as archive:
        info = zipfile.ZipInfo("assets/evil.wav")
        info.external_attr = 0o120777 << 16
        archive.writestr(info, b"bad")
    with pytest.raises(ValueError, match="member type|unexpected"):
        importer.import_template(symlink)

    duplicate = tmp_path / "duplicate.bdf-template.zip"
    with zipfile.ZipFile(duplicate, "w") as archive:
        archive.writestr("template.json", b"{}")
        archive.writestr("template.json", b"{}")
    with pytest.raises(ValueError, match="duplicate"):
        importer.import_template(duplicate)

    corrupt = tmp_path / "corrupt.bdf-template.zip"
    first_asset = metadata["assets"][0]["asset"]
    _rewrite_package_member(valid, corrupt, f"assets/{first_asset}", b"corrupted")
    with pytest.raises(ValueError, match="integrity"):
        importer.import_template(corrupt)

    with zipfile.ZipFile(valid) as archive:
        valid_metadata = json.loads(archive.read("template.json").decode("utf-8"))
        valid_manifest = json.loads(archive.read("bdf-template.json").decode("utf-8"))
    bad_voice_metadata = dict(valid_metadata)
    bad_voice_metadata["voice_references"] = [dict(valid_metadata["voice_references"][0], license_label="x" * 241)]
    bad_voice = tmp_path / "bad-voice.bdf-template.zip"
    _rewrite_package_member(valid, bad_voice, "template.json", json.dumps(bad_voice_metadata).encode("utf-8"))
    with pytest.raises(ValueError, match="voice license"):
        importer.import_template(bad_voice)

    bad_identity_manifest = dict(valid_manifest, name="Wrong Identity")
    bad_identity = tmp_path / "bad-identity.bdf-template.zip"
    _rewrite_package_member(valid, bad_identity, "bdf-template.json", json.dumps(bad_identity_manifest).encode("utf-8"))
    with pytest.raises(ValueError, match="manifest identity"):
        importer.import_template(bad_identity)

    monkeypatch.setattr(template_module, "MAX_TEMPLATE_PACKAGE_UNCOMPRESSED_BYTES", 128)
    with pytest.raises(ValueError, match="too large"):
        importer.import_template(valid)

    assert not any(path.is_dir() and not path.name.startswith(".") for path in import_root.iterdir())
    assert not list(import_root.glob(".import-*"))
    assert valid.name.endswith(TEMPLATE_PACKAGE_SUFFIX)


def test_builtin_project_template_api_catalog_and_creation(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module

    store = ProjectStore(tmp_path / "builtin-projects")
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)

    catalog = client.get("/api/builtin-project-templates")
    assert catalog.status_code == 200
    items = catalog.json()
    assert len(items) == 4
    assert {item["id"] for item in items} == {"pop-ballad-4x4", "guofeng-pentatonic", "electronic-four-floor", "satb-a-cappella"}
    assert all(item["license_label"] and item["provenance"] == "bdf-builtin-original" for item in items)
    assert all(item["name_zh"] and item["description_zh"] for item in items)

    for item in items:
        response = client.post(f"/api/projects/builtin-templates/{item['id']}", json={"title": item["name"]})
        assert response.status_code == 200, response.text
        project = response.json()
        assert project["metadata"]["builtin_template_id"] == item["id"]
        assert project["metadata"]["template_license"] == item["license_label"]
        assert len(project["tracks"]) == item["track_count"]
        assert project["bpm"] == item["bpm"]
        assert project["chord_track"]["clips"], item["id"]
        assert store.get(project["id"]).title == item["name"]
    missing = client.post("/api/projects/builtin-templates/not-a-template", json={})
    assert missing.status_code == 404


def test_builtin_template_locale_purifies_track_and_clip_names(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    import bdf_studio.server.app as app_module
    from bdf_studio.core.builtin_templates import (
        build_builtin_project_template,
        builtin_project_template_catalog,
    )

    template_ids = ("pop-ballad-4x4", "guofeng-pentatonic", "electronic-four-floor", "satb-a-cappella")
    expected_zh_tracks = {
        "pop-ballad-4x4": ["引导人声", "钢琴和声", "低音"],
        "guofeng-pentatonic": ["人声引导", "笛声旋律", "低音弦"],
        "electronic-four-floor": ["四踩鼓组", "合成低音", "和弦切分"],
        "satb-a-cappella": ["高音声部", "中音声部", "次中音声部", "低音声部"],
    }
    expected_en_tracks = {
        "pop-ballad-4x4": ["Lead Vocal", "Piano Chords", "Round Bass"],
        "guofeng-pentatonic": ["Vocal Guide", "Dizi Lead", "Low Strings"],
        "electronic-four-floor": ["Four-floor Drums", "Synth Bass", "Chord Stabs"],
        "satb-a-cappella": ["Soprano", "Alto", "Tenor", "Bass"],
    }

    def clip_names(project) -> list[str]:
        names = []
        for track in project.tracks:
            for clip in list(track.vocal_clips) + list(track.midi_clips):
                names.append(clip.name)
        return names

    def assert_pure_zh(project) -> None:
        for track in project.tracks:
            assert not re.search(r"[A-Za-z]", track.name), track.name
        for name in clip_names(project):
            assert not re.search(r"[A-Za-z]", name), name

    def assert_pure_en(project) -> None:
        for track in project.tracks:
            assert not re.search(r"[\u4e00-\u9fff]", track.name), track.name
        for name in clip_names(project):
            assert not re.search(r"[\u4e00-\u9fff]", name), name

    catalog = {item["id"]: item for item in builtin_project_template_catalog()}
    for template_id in template_ids:
        zh_project = build_builtin_project_template(template_id, None, "zh-CN")
        assert zh_project.title == catalog[template_id]["name_zh"]
        assert [track.name for track in zh_project.tracks] == expected_zh_tracks[template_id]
        assert zh_project.metadata["builtin_template_id"] == template_id
        assert_pure_zh(zh_project)

        en_project = build_builtin_project_template(template_id, None, "en")
        default_project = build_builtin_project_template(template_id, None)
        for candidate in (en_project, default_project):
            assert candidate.title == catalog[template_id]["name"]
            assert [track.name for track in candidate.tracks] == expected_en_tracks[template_id]
            assert_pure_en(candidate)

    # Explicit titles still win regardless of locale.
    assert build_builtin_project_template("guofeng-pentatonic", "自定义标题", "zh-CN").title == "自定义标题"

    # HTTP API: optional locale field, strict extra-field rejection and backward compatibility.
    store = ProjectStore(tmp_path / "locale-projects")
    monkeypatch.setattr(app_module, "store", store)
    client = TestClient(app_module.app)
    zh_response = client.post("/api/projects/builtin-templates/guofeng-pentatonic", json={"title": None, "locale": "zh-CN"})
    assert zh_response.status_code == 200, zh_response.text
    zh_payload = zh_response.json()
    assert zh_payload["title"] == "国风五声编配"
    assert [track["name"] for track in zh_payload["tracks"]] == expected_zh_tracks["guofeng-pentatonic"]
    assert [clip["name"] for clip in zh_payload["tracks"][0]["vocal_clips"]] == ["五声引导"]
    en_response = client.post("/api/projects/builtin-templates/guofeng-pentatonic", json={})
    assert en_response.status_code == 200, en_response.text
    en_payload = en_response.json()
    assert en_payload["title"] == "Chinese Pentatonic Arrangement"
    assert [track["name"] for track in en_payload["tracks"]] == expected_en_tracks["guofeng-pentatonic"]
    rejected = client.post("/api/projects/builtin-templates/guofeng-pentatonic", json={"locale": "zh-CN", "unknown": True})
    assert rejected.status_code == 422

    # CLI accepts the optional --locale flag and emits localized names.
    env = os.environ.copy()
    env["BDF_STUDIO_DATA_DIR"] = str(tmp_path / "cli-locale-data")
    created = subprocess.run(
        [sys.executable, "-m", "bdf_studio.cli", "create-builtin-template", "guofeng-pentatonic", "--locale", "zh-CN"],
        cwd=Path(__file__).resolve().parent.parent,
        env=env,
        encoding="utf-8",
        capture_output=True,
    )
    assert created.returncode == 0, created.stderr
    cli_payload = json.loads(created.stdout)
    assert cli_payload["title"] == "国风五声编配"
    assert [track["name"] for track in cli_payload["tracks"]] == expected_zh_tracks["guofeng-pentatonic"]
