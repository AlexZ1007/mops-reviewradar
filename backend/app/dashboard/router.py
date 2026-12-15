from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.auth.dependencies import ProjectContext, require_permission
from app.dashboard import service
from app.db import get_db
from app.models import ReviewSource
from app.schemas import SentimentDistributionOut, TrendsOut

router = APIRouter(prefix="/projects/{project_id}/dashboard", tags=["dashboard"])


def filters(
    date_from: date | None = Query(default=None, description="First day included (review date, UTC)"),
    date_to: date | None = Query(default=None, description="Last day included (review date, UTC)"),
    category_id: int | None = Query(default=None),
    source: ReviewSource | None = Query(default=None),
) -> service.Filters:
    return service.Filters(date_from, date_to, category_id, source)


@router.get("/sentiment", response_model=SentimentDistributionOut)
def sentiment_distribution(
    f: service.Filters = Depends(filters),
    ctx: ProjectContext = Depends(require_permission("project.read")),
    db: Session = Depends(get_db),
):
    """Story #18: counts and shares of positive, neutral and negative reviews."""
    return service.sentiment_distribution(db, ctx, f)


@router.get("/trends", response_model=TrendsOut)
def feedback_trends(
    period: Literal["day", "week"] = Query(default="week"),
    f: service.Filters = Depends(filters),
    ctx: ProjectContext = Depends(require_permission("project.read")),
    db: Session = Depends(get_db),
):
    """Story #19: reviews and their sentiment per day or week."""
    return service.feedback_trends(db, ctx, f, period)
