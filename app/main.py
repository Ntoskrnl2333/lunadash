"""FastAPI application assembly."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .api import auth, files, lunaconn, metrics, peers, servers, setup, ssh, users
from .config import settings
from .core.mock_agent import MockAgent
from .db import init_db
from .lchp.runtime import runtime
from .security import vault

_mock_thread: MockAgent | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _mock_thread
    init_db()
    # Auto-unlock when the operator configured the master password via env.
    if not vault.exists() and settings.master_password_env:
        vault.init(settings.master_password_env)
    if vault.exists() and not vault.unlocked() and settings.master_password_env:
        vault.unlock(settings.master_password_env)
    _mock_thread = MockAgent()
    _mock_thread.start()
    await runtime.start()
    yield
    await runtime.stop()
    if _mock_thread is not None:
        _mock_thread.stop()


def create_app() -> FastAPI:
    # API docs enumerate every admin route and request model, so they are opt-in.
    docs = os.environ.get("LUNADASH_DOCS", "0") not in ("0", "false", "False")
    app = FastAPI(
        title="lunadash",
        version="0.1.0",
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    app.include_router(setup.router, prefix="/api")
    app.include_router(auth.router, prefix="/api")
    app.include_router(users.router, prefix="/api")
    app.include_router(servers.router, prefix="/api")
    app.include_router(metrics.router, prefix="/api")
    app.include_router(peers.router, prefix="/api")
    app.include_router(files.router, prefix="/api")
    app.include_router(lunaconn.router)
    app.include_router(ssh.router)

    @app.get("/api/health")
    def health() -> dict:
        return {"ok": True, "vault_locked": not vault.unlocked()}

    static_dir = settings.static_dir
    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(str(static_dir / "index.html"))

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=settings.host, port=settings.port, reload=False)
