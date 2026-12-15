"""Reviews of a project.

Reads (browse, search, filter): any member. Adding: owners and analysts (`reviews.write`).
Export: owners, analysts and product managers (`results.export`). Correcting a sentiment: owners and
analysts (`sentiments.correct`).
"""
import csv
import io
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import Enum

from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.dependencies import ProjectContext
from app.imports.reports import safe_cell
from app.models import (
    AuditLog,
    Category,
    Review,
    ReviewSentiment,
    ReviewSource,
    SentimentCorrection,
    SentimentLabel,
)
from app.reviews.hashing import content_hash
from app.schemas import ReviewCreate, SentimentCorrect

DUPLICATE = "A review with the same content already exists in this project"
MAX_EXPORT_ROWS = 50_000
EXPORT_COLUMNS = [
    "id", "reviewed_at", "rating", "author", "source", "category", "sentiment", "predicted_sentiment",
    "confidence", "corrected", "content",
]


class ReviewSort(str, Enum):
    newest = "newest"
    oldest = "oldest"
    rating_high = "rating_high"
    rating_low = "rating_low"


@dataclass
class ReviewFilters:
    """What the list and the export are narrowed to. Every field is optional; all given ones must match."""

    q: str | None = None  # text in the review or in the author's name
    rating_min: int | None = None
    rating_max: int | None = None
    source: ReviewSource | None = None
    category_id: int | None = None
    sentiment: SentimentLabel | None = None  # the final label (the model's, or a person's correction)
    corrected: bool | None = None  # True: only corrected labels. False: everything else, analyzed or not
    date_from: date | None = None  # of the review (`reviewed_at`), both ends included
    date_to: date | None = None
    sort: ReviewSort = ReviewSort.newest


def _audit(db: Session, ctx: ProjectContext, action: str, review_id: int, **details) -> None:
    db.add(
        AuditLog(
            project_id=ctx.project.id,
            actor_id=ctx.user.id,
            action=action,
            target_type="review",
            target_id=review_id,
            details=details or None,
        )
    )


def is_duplicate(db: Session, project_id: int, digest: str) -> bool:
    """Is there already a review with this content hash in the project?"""
    return db.scalar(select(Review.id).where(Review.project_id == project_id, Review.content_hash == digest)) is not None


def _matching(project_id: int, f: ReviewFilters):
    """The reviews of the project that match every filter, not yet sorted."""
    stmt = (
        select(Review)
        .outerjoin(ReviewSentiment, ReviewSentiment.review_id == Review.id)
        .where(Review.project_id == project_id)
    )
    if f.q:
        stmt = stmt.where(or_(Review.content.icontains(f.q, autoescape=True), Review.author.icontains(f.q, autoescape=True)))
    if f.rating_min is not None:
        stmt = stmt.where(Review.rating >= f.rating_min)  # a review without rating never matches
    if f.rating_max is not None:
        stmt = stmt.where(Review.rating <= f.rating_max)
    if f.source is not None:
        stmt = stmt.where(Review.source == f.source)
    if f.category_id is not None:
        stmt = stmt.where(Review.category_id == f.category_id)
    if f.sentiment is not None:
        stmt = stmt.where(ReviewSentiment.final_label == f.sentiment)
    if f.corrected is True:
        stmt = stmt.where(ReviewSentiment.is_corrected.is_(True))
    elif f.corrected is False:
        stmt = stmt.where(or_(ReviewSentiment.review_id.is_(None), ReviewSentiment.is_corrected.is_(False)))
    if f.date_from is not None:
        stmt = stmt.where(Review.reviewed_at >= datetime.combine(f.date_from, time.min, tzinfo=UTC))
    if f.date_to is not None:  # up to the end of that day
        stmt = stmt.where(Review.reviewed_at < datetime.combine(f.date_to + timedelta(days=1), time.min, tzinfo=UTC))
    return stmt


def _ordered(stmt, sort: ReviewSort):
    """The id is always the last key, so pages never skip or repeat a review."""
    match sort:
        case ReviewSort.oldest:
            return stmt.order_by(Review.id.asc())
        case ReviewSort.rating_high:
            return stmt.order_by(Review.rating.desc().nulls_last(), Review.id.desc())
        case ReviewSort.rating_low:
            return stmt.order_by(Review.rating.asc().nulls_last(), Review.id.desc())
        case _:
            return stmt.order_by(Review.id.desc())


def count_reviews(db: Session, ctx: ProjectContext, filters: ReviewFilters) -> int:
    return db.scalar(select(func.count()).select_from(_matching(ctx.project.id, filters).subquery())) or 0


def list_reviews(
    db: Session, ctx: ProjectContext, filters: ReviewFilters | None = None, limit: int = 50, offset: int = 0
) -> tuple[list[Review], int]:
    """One page of the matching reviews, and how many match in all (for the page numbers)."""
    filters = filters or ReviewFilters()
    page = _ordered(_matching(ctx.project.id, filters), filters.sort).limit(limit).offset(offset)
    return list(db.scalars(page)), count_reviews(db, ctx, filters)


def _cell(value) -> str:
    return "" if value is None else str(value)


def export_reviews(db: Session, ctx: ProjectContext, filters: ReviewFilters) -> bytes:
    """All matching reviews (no paging) with their sentiment, as a CSV an Excel user can open."""
    total = count_reviews(db, ctx, filters)
    if total > MAX_EXPORT_ROWS:
        raise HTTPException(422, f"{total:,} reviews match, more than the {MAX_EXPORT_ROWS:,} an export can hold. Narrow the filters.")
    category_names = {c.id: c.name for c in db.scalars(select(Category).where(Category.project_id == ctx.project.id))}

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(EXPORT_COLUMNS)
    for review in db.scalars(_ordered(_matching(ctx.project.id, filters), filters.sort)):
        sentiment = review.sentiment
        writer.writerow(
            [
                review.id,
                review.reviewed_at.date().isoformat() if review.reviewed_at else "",
                _cell(review.rating),
                safe_cell(review.author or ""),
                review.source.value,
                safe_cell(category_names.get(review.category_id, "")),
                sentiment.final_label.value if sentiment else "",
                sentiment.predicted_label.value if sentiment else "",
                f"{round(sentiment.confidence, 3):g}" if sentiment else "",
                "yes" if sentiment and sentiment.is_corrected else "no",
                safe_cell(review.content),
            ]
        )
    _audit(db, ctx, "reviews.exported", ctx.project.id, count=total)
    db.commit()
    return b"\xef\xbb\xbf" + out.getvalue().encode("utf-8")  # the BOM lets Excel read the text as UTF-8


def correct_sentiment(db: Session, ctx: ProjectContext, review_id: int, data: SentimentCorrect) -> Review:
    """A person sets the label that counts. The model's own label stays, and every change is logged."""
    review = db.get(Review, review_id)
    # A review of another project is reported as missing, never as forbidden.
    if review is None or review.project_id != ctx.project.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Review not found")
    row = db.get(ReviewSentiment, review_id, with_for_update=True)  # two people correcting at once: one waits
    if row is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This review has not been analyzed yet")
    if row.final_label == data.label:
        raise HTTPException(status.HTTP_409_CONFLICT, f"The review is already labelled {data.label.value}")

    old = row.final_label
    row.final_label = data.label
    row.is_corrected = data.label != row.predicted_label  # back to the model's label: not a correction any more
    db.add(
        SentimentCorrection(
            review_id=review_id, corrected_by=ctx.user.id, old_label=old, new_label=data.label, reason=data.reason
        )
    )
    _audit(db, ctx, "sentiment.corrected", review_id, old=old.value, new=data.label.value)
    db.commit()
    db.refresh(review)
    return review


def create_manual_review(db: Session, ctx: ProjectContext, data: ReviewCreate) -> Review:
    if data.category_id is not None:
        category = db.get(Category, data.category_id)
        # A category of another project is reported as missing, never revealed.
        if category is None or category.project_id != ctx.project.id:
            raise HTTPException(422, "Category not found in this project")

    digest = content_hash(data.content)
    if is_duplicate(db, ctx.project.id, digest):
        raise HTTPException(status.HTTP_409_CONFLICT, DUPLICATE)

    review = Review(
        project_id=ctx.project.id,
        category_id=data.category_id,
        created_by=ctx.user.id,
        source=ReviewSource.manual,
        author=data.author,
        rating=data.rating,
        content=data.content,
        content_hash=digest,
        reviewed_at=data.reviewed_at,
    )
    db.add(review)
    try:
        db.flush()
        _audit(db, ctx, "review.created", review.id, source=ReviewSource.manual.value)
        db.commit()
    except IntegrityError:  # lost a race against the unique (project_id, content_hash) constraint
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, DUPLICATE)
    db.refresh(review)
    return review
