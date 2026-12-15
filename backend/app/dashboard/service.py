"""Project dashboard: sentiment distribution (story #18) and feedback trends over time (story #19).

Both read the reviews of one project through the same filters. A review is dated by `reviewed_at` (when the
customer wrote it) and, when the file did not say, by `created_at` (when it was added). Dates are UTC days.
The label is the final one (a person's correction wins over the model).

Aggregation runs in Python over (date, label, rating) tuples: projects hold thousands of reviews, not millions,
and it keeps the bucketing identical on Postgres and on the SQLite test database.
"""
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.dependencies import ProjectContext
from app.models import Category, Review, ReviewSentiment, ReviewSource, SentimentLabel

LABELS = [SentimentLabel.positive, SentimentLabel.neutral, SentimentLabel.negative]
MAX_BUCKETS = {"day": 366, "week": 260}


@dataclass(frozen=True)
class Filters:
    date_from: date | None = None
    date_to: date | None = None
    category_id: int | None = None
    source: ReviewSource | None = None


@dataclass(frozen=True)
class Row:
    day: date
    label: SentimentLabel | None
    rating: int | None


def _day(review_date: datetime | None, created: datetime) -> date:
    when = review_date or created
    if when.tzinfo is not None:
        when = when.astimezone(UTC)
    return when.date()


def _rows(db: Session, ctx: ProjectContext, f: Filters) -> list[Row]:
    if f.date_from and f.date_to and f.date_from > f.date_to:
        raise HTTPException(422, "The start date must not be after the end date")
    if f.category_id is not None:
        category = db.get(Category, f.category_id)
        if category is None or category.project_id != ctx.project.id:
            raise HTTPException(422, "Category not found in this project")
    stmt = (
        select(Review.reviewed_at, Review.created_at, Review.rating, ReviewSentiment.final_label)
        .outerjoin(ReviewSentiment, ReviewSentiment.review_id == Review.id)
        .where(Review.project_id == ctx.project.id)
    )
    if f.category_id is not None:
        stmt = stmt.where(Review.category_id == f.category_id)
    if f.source is not None:
        stmt = stmt.where(Review.source == f.source)
    rows = [Row(_day(reviewed, created), label, rating) for reviewed, created, rating, label in db.execute(stmt)]
    # Dates are filtered here, on the same day the review is counted under.
    return [r for r in rows if (f.date_from is None or r.day >= f.date_from) and (f.date_to is None or r.day <= f.date_to)]


def _counts(rows: Iterable[Row]) -> dict:
    counts = {label.value: 0 for label in LABELS}
    total = unanalyzed = rated = rating_sum = 0
    for r in rows:
        total += 1
        if r.label is None:
            unanalyzed += 1
        else:
            counts[SentimentLabel(r.label).value] += 1
        if r.rating is not None:
            rated += 1
            rating_sum += r.rating
    return {
        "total": total,
        "analyzed": total - unanalyzed,
        "unanalyzed": unanalyzed,
        "counts": counts,
        "average_rating": round(rating_sum / rated, 2) if rated else None,
    }


def sentiment_distribution(db: Session, ctx: ProjectContext, f: Filters) -> dict:
    """Story #18: how many reviews are positive, neutral and negative, and the share of each among the analyzed."""
    result = _counts(_rows(db, ctx, f))
    analyzed = result["analyzed"]
    result["percentages"] = {
        label: round(100 * n / analyzed, 1) if analyzed else 0.0 for label, n in result["counts"].items()
    }
    return result


def _bucket_start(day: date, period: str) -> date:
    return day - timedelta(days=day.weekday()) if period == "week" else day  # weeks start on Monday


def feedback_trends(db: Session, ctx: ProjectContext, f: Filters, period: str) -> dict:
    """Story #19: reviews per day or week with their sentiment, every period in the range included.

    The range is the requested one; an open end is taken from the reviews themselves. Periods without
    reviews are returned with zero counts and no average rating, so a chart shows the gap.
    """
    rows = _rows(db, ctx, f)
    days = [r.day for r in rows]
    start = f.date_from or (min(days) if days else None)
    end = f.date_to or (max(days) if days else None)
    if start is None or end is None:  # no reviews and an open range: nothing to draw
        return {"period": period, "date_from": f.date_from, "date_to": f.date_to, "buckets": []}

    first, last = _bucket_start(start, period), _bucket_start(end, period)
    step = timedelta(days=7 if period == "week" else 1)
    if (last - first) // step + 1 > MAX_BUCKETS[period]:
        raise HTTPException(
            422, f"Too many {period}s to show ({MAX_BUCKETS[period]} at most): pick a shorter range or a longer period"
        )

    grouped: dict[date, list[Row]] = {}
    for r in rows:
        grouped.setdefault(_bucket_start(r.day, period), []).append(r)
    buckets = []
    current = first
    while current <= last:
        buckets.append({"start": current, **_counts(grouped.get(current, []))})
        current += step
    return {"period": period, "date_from": start, "date_to": end, "buckets": buckets}
