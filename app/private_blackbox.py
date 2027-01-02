"""Private-only ASGI entry point for a separately commissioned TLS listener."""
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.api.blackbox_objects import redact_private_access_logs, router
from app.api.blackbox_files import router as files_router
from app.blackbox_telemetry import BlackBoxTelemetry

redact_private_access_logs()
app = FastAPI(title="Private representation origin", docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(router)
app.include_router(files_router)
app.add_middleware(BlackBoxTelemetry)


@app.middleware("http")
async def private_response_headers(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.exception_handler(OSError)
async def storage_error(request, exc):
    return JSONResponse({"detail": "Private storage unavailable"}, status_code=503,
                        headers={"Cache-Control": "private, no-store"})
