"""Authenticated, read-only routes for optional source adapters."""
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app.sources.access import COOKIE, TTL

router = APIRouter(prefix="/api", tags=["source media"])


def adapters(request: Request):
    return request.app.state.runtime.services.source_adapters


@router.get("/source-session/status")
def session_status(request: Request):
    sources = adapters(request)
    return JSONResponse({"configured": bool(sources.photokit),
                         "authenticated": bool(sources.access and sources.access.allowed(request))},
                        headers={"Cache-Control": "private, no-store"})


@router.post("/source-session")
def login(request: Request):
    sources = adapters(request)
    if not sources.access:
        raise HTTPException(404, "PhotoKit source not configured")
    token = sources.access.login(request)
    response = JSONResponse({"authenticated": True}, headers={"Cache-Control": "private, no-store"})
    response.set_cookie(COOKIE, token, max_age=TTL, secure=True, httponly=True, samesite="strict", path="/")
    return response


@router.delete("/source-session")
def logout(request: Request):
    sources = adapters(request)
    if sources.access:
        sources.access.logout(request)
    response = JSONResponse({"authenticated": False}, headers={"Cache-Control": "private, no-store"})
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    return response


def require_source(request, source):
    if source != "apple_photos":
        raise HTTPException(404, "Source not found")
    return adapters(request).require_photokit(request)


@router.get("/source-media/{source}")
def publications(request: Request, source: str, cursor: str | None = None, limit: int = 50, query: str = ""):
    adapter = require_source(request, source)
    page = adapter.page(cursor=cursor, limit=limit, query=query)
    return JSONResponse({"media": [adapter.row(item) for item in page.items], "next_cursor": page.next_cursor},
                        headers={"Cache-Control": "private, no-store"})


@router.api_route("/source-media/{source}/{asset_id}/video", methods=["GET", "HEAD"])
def video(request: Request, source: str, asset_id: str, revision: str):
    return require_source(request, source).video(request, asset_id, revision)


@router.get("/source-media/{source}/{asset_id}/artwork")
def artwork(request: Request, source: str, asset_id: str, revision: str):
    return require_source(request, source).artwork(asset_id, revision)
