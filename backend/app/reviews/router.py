from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.auth.dependencies import ProjectContext, require_permission
from app.db import get_db
from app.models import ReviewSource, SentimentLabel
from app.reviews import service
from app.reviews.service import ReviewFilters, ReviewSort
from app.schemas import ReviewCreate, ReviewOut, SentimentCorrect

router = APIRouter(prefix="/projects/{project_id}/reviews", tags=["reviews"])


def review_filters(
    q: str | None = Query(default=None, max_length=200, description="Text in the review or in the author's name"),
    rating_min: int | None = Query(default=None, ge=1, le=5),
    rating_max: int | None = Query(default=None, ge=1, le=5),
    source: ReviewSource | None = None,
    category_id: int | None = None,
    sentiment: SentimentLabel | None = None,
    corrected: bool | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    sort: ReviewSort = ReviewSort.newest,
) -> ReviewFilters:
    if rating_min is not None and rating_max is not None and rating_min > rating_max:
        raise HTTPException(422, "rating_min cannot be higher than rating_max")
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(422, "date_from cannot be later than date_to")
    return ReviewFilters(
        q=(q or "").strip() or None, rating_min=rating_min, rating_max=rating_max, source=source,
        category_id=category_id, sentiment=sentiment, corrected=corrected, date_from=date_from, date_to=date_to,
        sort=sort,
    )


@router.get("", response_model=list[ReviewOut])
def list_reviews(
    response: Response,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    filters: ReviewFilters = Depends(review_filters),
    ctx: ProjectContext = Depends(require_permission("project.read")),
    db: Session = Depends(get_db),
):
    """One page of reviews. The `X-Total-Count` header says how many match in all."""
    reviews, total = service.list_reviews(db, ctx, filters, limit, offset)
    response.headers["X-Total-Count"] = str(total)
    return reviews


@router.get("/export.csv", response_class=Response)
def export_reviews(
    filters: ReviewFilters = Depends(review_filters),
    ctx: ProjectContext = Depends(require_permission("results.export")),
    db: Session = Depends(get_db),
):
    """Every review matching the filters (not just one page) with its sentiment, as a CSV file."""
    return Response(
        service.export_reviews(db, ctx, filters),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="reviews-project-{ctx.project.id}.csv"'},
    )


@router.post("", response_model=ReviewOut, status_code=status.HTTP_201_CREATED)
def create_review(
    data: ReviewCreate,
    ctx: ProjectContext = Depends(require_permission("reviews.write")),
    db: Session = Depends(get_db),
):
    return service.create_manual_review(db, ctx, data)


@router.put("/{review_id}/sentiment", response_model=ReviewOut)
def correct_sentiment(
    review_id: int,
    data: SentimentCorrect,
    ctx: ProjectContext = Depends(require_permission("sentiments.correct")),
    db: Session = Depends(get_db),
):
    """A person sets the sentiment that counts for this review; the model's label is kept."""
    return service.correct_sentiment(db, ctx, review_id, data)
