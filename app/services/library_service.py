"""Aggregate library snapshot service for Explorer clients."""
from datetime import datetime, timezone
from typing import Any
from fastapi import HTTPException

from app.config import get_settings
from app.sources.filesystem import FilesystemAdapter
from app.storage.paths import validate_project_name
from app.storage.sources import SourceRegistry


def _build_snapshot_from_registry(registry: SourceRegistry, *, source_name=None,
                                  scope="all", project_name=None, remote=None, adapters=None) -> dict[str, Any]:
    if scope not in {"all", "project"}:
        raise ValueError("scope must be 'all' or 'project'")
    if scope == "project" and not project_name:
        raise ValueError("project is required when scope='project'")
    project = validate_project_name(project_name) if scope == "project" else None
    if remote and source_name == remote.name:
        local_sources = []
    else:
        local_sources = ([registry.require(source_name, include_disabled=True)] if source_name or scope == "project"
                         else registry.list_all())
    sources, projects, assets = [], [], []
    for source in local_sources:
        adapter = adapters.filesystem(source) if adapters else FilesystemAdapter(source)
        sources.append(adapter.source_payload())
        rows, items = adapter.snapshot(project)
        projects.extend(rows)
        assets.extend(items)
    if remote and (source_name == remote.name or (not source_name and scope == "all")):
        sources.append({"name": remote.name, "root": None, "type": "apple_photos", "enabled": True,
                        "accessible": remote.available(), "instructions": "Read-only BlackBox publications."})
        try:
            rows, items = remote.snapshot(project)
            projects.extend(rows)
            assets.extend(items)
        except HTTPException as exc:
            if exc.status_code not in (429, 503):
                raise
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "scope": scope,
            "sources": sorted(sources, key=lambda x: x["name"]),
            "projects": sorted(projects, key=lambda x: (x["source"], x["name"])),
            "assets": sorted(assets, key=lambda x: (str(x.get("project_name", "")), str(x.get("relative_path", "")))),
            "jobs": []}


class LibraryService:
    def __init__(self, *, source_registry: SourceRegistry, adapters=None):
        self.source_registry = source_registry
        self.adapters = adapters

    def get_snapshot(self, *, source_name=None, scope="all", project_name=None, remote=None):
        return _build_snapshot_from_registry(self.source_registry, source_name=source_name,
                                             scope=scope, project_name=project_name, remote=remote, adapters=self.adapters)


def build_library_snapshot(source_name=None, scope="all", project_name=None):
    return LibraryService(source_registry=SourceRegistry(get_settings().project_root)).get_snapshot(
        source_name=source_name, scope=scope, project_name=project_name)
