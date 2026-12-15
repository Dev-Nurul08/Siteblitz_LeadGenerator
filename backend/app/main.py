"""
SiteBlitz Lead Intelligence OS — FastAPI Application.

Main entry point for the backend API server.
"""

import sys
from contextlib import asynccontextmanager

# Log lines must never fail a request. On Windows, stdout redirected to a file or pipe uses the ANSI
# code page (cp1252), and structlog printing a city like "Wrocław" raised UnicodeEncodeError, which
# failed the whole discovery job (city test, 2026-11-08). UTF-8 with a replacement fallback instead.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="backslashreplace")

from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.app.api.router import api_v1_router
from backend.app.auth import AuthMiddleware, AuthState, default_auth_dir
from backend.app.config import get_settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan — startup and shutdown events."""
    # Register default source adapters
    from backend.app.engines.discovery.registry import SourceAdapterRegistry
    from backend.app.engines.discovery.osm import OSMAdapter
    from backend.app.engines.discovery.csv_import import CSVImportAdapter
    from backend.app.engines.discovery.wikidata import WikidataAdapter
    from backend.app.engines.discovery.overture import OvertureAdapter
    from backend.app.engines.discovery.combined import CombinedAdapter
    from backend.app.database import get_async_engine, Base
    import backend.app.models.source  # ensure models are loaded
    import backend.app.models.business
    import backend.app.models.opportunity
    import backend.app.models.contact
    import backend.app.models.compliance
    import backend.app.models.campaign
    import backend.app.models.lead_radar
    import backend.app.models.intelligence
    import backend.app.models.eligibility
    import backend.app.models.sending
    import backend.app.models.outreach_batch
    import backend.app.models.replies

    SourceAdapterRegistry.register("openstreetmap", OSMAdapter)
    SourceAdapterRegistry.register("csv_import", CSVImportAdapter)
    SourceAdapterRegistry.register("wikidata", WikidataAdapter)
    SourceAdapterRegistry.register("overture", OvertureAdapter)
    SourceAdapterRegistry.register("all_sources", CombinedAdapter)

    # Initialize tables if needed
    engine = get_async_engine()
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    except Exception as e:
        import structlog
        structlog.get_logger(__name__).warning("table_init_failed", error=str(e))

    yield

    # Cleanup
    await engine.dispose()


def create_app(
    require_auth: Optional[bool] = None,
    auth_dir: Optional[str] = None,
    frontend_dist: Optional[str] = None,
) -> FastAPI:
    """Create and configure the FastAPI application.

    The arguments override the settings AUTH_REQUIRED, AUTH_DIR and FRONTEND_DIST (launcher and tests).
    """
    settings = get_settings()
    require_auth = settings.AUTH_REQUIRED if require_auth is None else require_auth
    auth_dir = auth_dir or settings.AUTH_DIR
    frontend_dist = frontend_dist or settings.FRONTEND_DIST

    app = FastAPI(
        title=settings.APP_NAME,
        version=settings.APP_VERSION,
        description=(
            "Internal sales intelligence and customer acquisition platform. "
            "Discovers businesses, identifies digital-service opportunities, "
            "and manages personalized outreach campaigns."
        ),
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=lifespan,
    )

    # Owner sign-in. An unsigned request never reaches a route. Added before CORS, so CORS
    # stays the outer layer: preflight requests and the 401 answers keep their CORS headers.
    app.state.auth = None
    if require_auth:
        app.state.auth = AuthState(
            auth_dir or default_auth_dir(),
            session_days=settings.AUTH_SESSION_DAYS,
            cookie_secure=settings.AUTH_COOKIE_SECURE,
        )
        app.add_middleware(AuthMiddleware, auth=app.state.auth)

    # CORS
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # API routes
    app.include_router(api_v1_router)

    # Health check
    @app.get("/health")
    async def health_check():
        return {
            "status": "healthy",
            "app": settings.APP_NAME,
            "version": settings.APP_VERSION,
        }

    if frontend_dist:
        _mount_frontend(app, Path(frontend_dist))

    return app


def _mount_frontend(app: FastAPI, dist: Path) -> None:
    """Serve the built frontend (vite build) at /. Hash routes (#/find ...) mean every page is index.html."""
    dist = dist.resolve()
    index = dist / "index.html"
    if not index.is_file():
        raise RuntimeError(f"No built frontend at {dist} - run `npm run build` in frontend/ first")
    if (dist / "assets").is_dir():
        # File names carry a content hash, so browsers may keep them for a year.
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def frontend_file(path: str):
        if path == "api" or path.startswith("api/"):
            # An unknown API path stays a JSON 404, not the page.
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        candidate = (dist / path).resolve()
        if path and candidate.is_file() and dist in candidate.parents:
            return FileResponse(candidate)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})


# Application instance
app = create_app()
