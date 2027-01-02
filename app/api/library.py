"""Aggregate library endpoints.

Example:
    curl "http://localhost:8787/api/library?scope=all"
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.runtime import get_runtime
from app.runtime.types import AppRuntime
from app.services.library_service import build_library_snapshot


router = APIRouter(prefix="/api/library", tags=["library"])


@router.get("")
def get_library_snapshot(
    request: Request,
    source: str | None = Query(default=None, description="Optional source name"),
    scope: str = Query(default="all", description="Snapshot scope: 'all' or 'project'."),
    project: str | None = Query(default=None, description="Required when scope=project"),
    runtime: AppRuntime = Depends(get_runtime),
):
    """Return the Explorer aggregate snapshot in a single request."""

    try:
        service = runtime.services.library_service
        if service is not None:
            adapters = runtime.services.source_adapters
            remote = adapters.visible_photokit(request) if adapters else None
            if adapters and adapters.photokit and source == adapters.photokit.name:
                remote = adapters.require_photokit(request)
            return service.get_snapshot(source_name=source, scope=scope, project_name=project, remote=remote)
        return build_library_snapshot(source_name=source, scope=scope, project_name=project)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
