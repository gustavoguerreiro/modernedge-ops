"""HTTP API consumed by the React interface.

Started by uvicorn (see backend/Dockerfile). Importing `settings` here makes
the process fail at startup, with the name of the missing variable, when the
configuration is incomplete, instead of failing later mid-run.
"""

from fastapi import FastAPI

from app.config import settings
from app.views.chat_routes import router as chat_router
from app.views.kpi_routes import router as kpi_router
from app.views.review_routes import router as review_router
from app.views.routes import router as views_router

app = FastAPI(title="ModernEdge Operations Platform")
app.include_router(views_router)
app.include_router(kpi_router)
app.include_router(review_router)
app.include_router(chat_router)


@app.get("/api/health")
def health() -> dict:
    """Liveness check. Also reports whether payroll writes are disabled."""
    return {"status": "ok", "payroll_dry_run": settings.payroll_dry_run}
