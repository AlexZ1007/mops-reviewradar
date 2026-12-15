import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.analysis.router import router as analysis_router
from app.analysis.service import fail_interrupted_jobs
from app.db import get_session_factory

from app.auth.router import router as auth_router
from app.categories.router import router as categories_router
from app.dashboard.router import router as dashboard_router
from app.imports.router import router as imports_router
from app.invitations.router import router as invitations_router
from app.issues.router import router as issues_router
from app.notifications.router import router as notifications_router
from app.projects.router import router as projects_router
from app.reviews.router import router as reviews_router

log = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    # Analysis jobs that were running when the server stopped will never finish. Honors a test override
    # of the session factory, so tests never reach for the real database.
    factory = app.dependency_overrides.get(get_session_factory, get_session_factory)()
    try:
        count = fail_interrupted_jobs(factory)
        if count:
            log.warning("Marked %d interrupted analysis job(s) as failed", count)
    except Exception:  # the API can still serve requests; the database error will show up there
        log.exception("Could not check for interrupted analysis jobs")
    yield


app = FastAPI(title="ReviewRadar API", lifespan=lifespan)
app.include_router(auth_router)
app.include_router(projects_router)
app.include_router(categories_router)
app.include_router(reviews_router)
app.include_router(imports_router)
app.include_router(analysis_router)
app.include_router(dashboard_router)
app.include_router(issues_router)
app.include_router(invitations_router)
app.include_router(notifications_router)


@app.get("/health", tags=["meta"])
def health() -> dict[str, str]:
    return {"status": "ok"}
