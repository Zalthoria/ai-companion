import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import crypto, engine, maintenance
from .config import get_settings
from .db import init_engine
from .routers import characters, chats, system

STATIC = Path(__file__).parent / "static"
# Reachable while locked; everything else under /api needs the passphrase first.
OPEN_PATHS = {"/api/status", "/api/setup", "/api/unlock"}


def configure_logging() -> None:
    # Our modules log sizes/timings only, never message content. Uvicorn's
    # access log shows paths, which contain ids but no content.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_engine()
    tasks = [asyncio.create_task(maintenance.maintenance_loop())]
    if get_settings().proactive_enabled:
        tasks.append(asyncio.create_task(engine.proactive_loop()))
    yield
    for t in tasks:
        t.cancel()


def create_app() -> FastAPI:
    configure_logging()
    app = FastAPI(title="AI Companion", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def require_unlocked(request: Request, call_next):
        path = request.url.path
        if path.startswith("/api/") and path not in OPEN_PATHS and not crypto.is_unlocked():
            return JSONResponse({"detail": "Locked. Enter the passphrase to unlock."}, status_code=423)
        response = await call_next(request)
        if path.startswith("/api/"):
            response.headers["Cache-Control"] = response.headers.get("Cache-Control", "no-store")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.exception_handler(crypto.Locked)
    async def _locked(_: Request, exc: crypto.Locked):
        return JSONResponse({"detail": str(exc)}, status_code=423)

    app.include_router(system.router)
    app.include_router(characters.router)
    app.include_router(chats.router)

    @app.get("/sw.js", include_in_schema=False)
    def sw():
        # Served from the root so its scope covers the whole app.
        return FileResponse(STATIC / "sw.js", media_type="application/javascript", headers={"Cache-Control": "no-cache"})

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest():
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str):
        if path.startswith("api/"):
            return JSONResponse({"detail": "Not found"}, status_code=404)
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    return app


app = create_app()
