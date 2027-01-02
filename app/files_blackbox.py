"""Private filesystem-only listener. It has no canonical object or public routes."""
from fastapi import FastAPI
from app.api.blackbox_files import router
from app.api.blackbox_objects import redact_private_access_logs
from app.blackbox_telemetry import BlackBoxTelemetry

redact_private_access_logs()
app = FastAPI(title="Private BlackBox filesystem source", docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(router)
app.add_middleware(BlackBoxTelemetry)
