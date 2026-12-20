from __future__ import annotations

import builtins
from pathlib import Path

from .models import Project, Track
from .platform_utils import safe_project_id


def normalize_project_tags(values) -> list[str]:
    if isinstance(values, str):
        values = values.split(",")
    tags = []
    for raw in values or []:
        tag = str(raw).strip()[:32]
        if tag and tag not in tags:
            tags.append(tag)
        if len(tags) >= 12:
            break
    return tags


def normalize_project_folders(values) -> list[str]:
    if isinstance(values, str):
        values = values.split(",")
    folders = []
    for raw in values or []:
        folder = str(raw).strip()[:48]
        if folder and folder not in folders:
            folders.append(folder)
        if len(folders) >= 8:
            break
    return folders


class CorruptProjectError(ValueError):
    def __init__(self, project_id: str, file_name: str):
        self.project_id = project_id
        self.file_name = file_name
        super().__init__(f"stored project file is unreadable or invalid: {file_name}")


class ProjectStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def path_for(self, project_id: str) -> Path:
        safe = safe_project_id(project_id)
        root = self.root.resolve()
        candidate = (root / f"{safe}.bdfproj").resolve()
        if not candidate.is_relative_to(root):
            raise ValueError("Invalid project id")
        return candidate

    def create(self, title: str = "Untitled BDF Studio Project") -> Project:
        project = Project(title=title)
        project.add_track(Track(name="Lead Vocal", color="#7367ff"))
        self.save(project)
        return project

    def save(self, project: Project) -> Project:
        project.touch()
        project.save(self.path_for(project.id))
        return project

    def get(self, project_id: str) -> Project:
        path = self.path_for(project_id)
        if not path.exists():
            raise KeyError(f"project not found: {project_id}")
        try:
            return Project.load(path)
        except Exception as exc:
            raise CorruptProjectError(project_id, path.name) from exc

    @staticmethod
    def corrupt_project_summary(path: Path) -> dict:
        project_id = path.name[: -len(".bdfproj")] if path.name.endswith(".bdfproj") else path.stem
        try:
            updated_at = path.stat().st_mtime
        except OSError:
            updated_at = 0
        return {
            "id": project_id,
            "title": project_id,
            "bpm": None,
            "track_count": 0,
            "updated_at": updated_at,
            "pinned": False,
            "tags": [],
            "folders": [],
            "corrupt": True,
            "openable": False,
            "file_name": path.name,
            "error": f"stored project file is unreadable or invalid: {path.name}",
        }

    def list(self) -> builtins.list[dict]:
        projects = []
        for path in self.root.glob("*.bdfproj"):
            try:
                if not path.exists():
                    continue
                project = Project.load(path)
                metadata = project.metadata or {}
                tags = normalize_project_tags(metadata.get("tags", []))
                projects.append(
                    {
                        "id": project.id,
                        "title": project.title,
                        "bpm": project.bpm,
                        "track_count": len(project.tracks),
                        "updated_at": project.updated_at,
                        "pinned": bool(metadata.get("pinned")),
                        "tags": tags,
                        "folders": normalize_project_folders(metadata.get("folders", [])),
                    }
                )
            except Exception:
                projects.append(self.corrupt_project_summary(path))
                continue
        projects.sort(key=lambda item: (not item["pinned"], -(item["updated_at"] or 0)))
        return projects

    def delete(self, project_id: str) -> bool:
        path = self.path_for(project_id)
        if path.exists():
            path.unlink()
            return True
        return False
