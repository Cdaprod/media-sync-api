"""Read-only Explorer adapter for the existing filesystem registry."""
from pathlib import Path
from typing import Any

from app.api.media import _build_download_url, _build_stream_url, _is_thumbable_media, _validate_relative_media_path
from app.api.projects import _bootstrap_existing_projects, is_visible_project_dir
from app.storage.index import load_index
from app.storage.paths import is_temporary_path, is_thumbnail_path, project_path, validate_project_name

def _build_thumbnail_url(project: str, sha256: str, source: str | None) -> str:
    source_query = f"?source={source}" if source else ""
    return f"/thumbnails/{project}/{sha256}.jpg{source_query}"


def _source_payload(source) -> dict[str, Any]:
    return {
        "name": source.name,
        "root": str(source.root),
        "type": source.type,
        "enabled": source.enabled,
        "accessible": source.accessible,
        "instructions": f"Use ?source={source.name} on project endpoints to target this root.",
    }


def _iter_project_rows(source, project_name=None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    project_rows: list[dict[str, Any]] = []
    asset_rows: list[dict[str, Any]] = []
    if not source.enabled or not source.accessible:
        return project_rows, asset_rows
    if project_name is None:
        _bootstrap_existing_projects(source.root)
        paths = sorted(source.root.iterdir(), key=lambda item: item.name)
    else:
        paths = [project_path(source.root, validate_project_name(project_name))]
    for project_dir in paths:
        if not is_visible_project_dir(project_dir):
            continue
        index_exists = (project_dir / "index.json").exists()
        project_rows.append(
            {
                "name": project_dir.name,
                "source": source.name,
                "source_accessible": source.accessible,
                "index_exists": index_exists,
                "upload_url": f"/api/projects/{project_dir.name}/upload?source={source.name}",
                "instructions": "Uploads land in ingest/originals; use /public/index.html for the adapter UI.",
            }
        )
        if not index_exists:
            continue
        index = load_index(project_dir)
        for entry in index.get("files", []):
            relative_path = entry.get("relative_path")
            if not isinstance(relative_path, str):
                continue
            try:
                safe_relative = _validate_relative_media_path(relative_path)
            except ValueError:
                continue
            relative_obj = Path(safe_relative)
            if is_thumbnail_path(relative_obj) or is_temporary_path(relative_obj):
                continue
            item = dict(entry)
            item["relative_path"] = safe_relative
            item["project_name"] = project_dir.name
            item["project_source"] = source.name
            item["source"] = source.name
            item["stream_url"] = _build_stream_url(project_dir.name, safe_relative, source.name)
            item["download_url"] = _build_download_url(project_dir.name, safe_relative, source.name)
            sha256 = item.get("sha256")
            if isinstance(sha256, str) and _is_thumbable_media(relative_obj):
                thumb_url = _build_thumbnail_url(project_dir.name, sha256, source.name)
                item["thumb_url"] = thumb_url
                item["thumbnail_url"] = thumb_url
            asset_rows.append(item)
    return project_rows, asset_rows



class FilesystemAdapter:
    def __init__(self, source):
        self.source = source
        self.name = source.name

    def snapshot(self, project=None):
        return _iter_project_rows(self.source, project)

    def source_payload(self):
        return _source_payload(self.source)
