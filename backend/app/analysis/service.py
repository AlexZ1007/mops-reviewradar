"""Analysis jobs (story #12) and the sentiment run (story #13).

Starting a job only records it (`queued`); `run_sentiment_job` does the work in a FastAPI background
task with its own session. Reads: any member. Starting: owners and analysts (`analysis.run`).
"""
import logging
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.analysis.classifiers import ClassifierLoadError, Prediction, SentimentClassifier
from app.auth.dependencies import ProjectContext
from app.db import SessionFactory
from app.models import (
    AnalysisJob,
    AuditLog,
    JobStatus,
    JobType,
    Project,
    Review,
    ReviewSentiment,
)
from app.notifications.service import notify
from app.schemas import AnalysisStart

log = logging.getLogger(__name__)

BATCH_SIZE = 32
ACTIVE = (JobStatus.queued, JobStatus.running)
INTERRUPTED = "Interrupted by server restart"
MAX_ERROR_CHARS = 500


def _audit(db: Session, ctx: ProjectContext, action: str, job_id: int, **details) -> None:
    db.add(
        AuditLog(
            project_id=ctx.project.id,
            actor_id=ctx.user.id,
            action=action,
            target_type="analysis_job",
            target_id=job_id,
            details=details or None,
        )
    )


def _scope(project_id: int, reanalyze: bool):
    """Reviews a run processes: those without a sentiment, or all of them when re-analyzing."""
    stmt = select(Review).where(Review.project_id == project_id)
    if not reanalyze:
        stmt = stmt.where(~select(ReviewSentiment.review_id).where(ReviewSentiment.review_id == Review.id).exists())
    return stmt


def start_job(db: Session, ctx: ProjectContext, data: AnalysisStart, classifier: SentimentClassifier) -> AnalysisJob:
    if data.type != JobType.sentiment:
        raise HTTPException(422, f"Analysis type '{data.type.value}' is not supported yet")
    active = db.scalar(
        select(AnalysisJob.id).where(
            AnalysisJob.project_id == ctx.project.id, AnalysisJob.type == data.type, AnalysisJob.status.in_(ACTIVE)
        )
    )
    if active is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "An analysis is already running for this project")
    total = db.scalar(select(func.count()).select_from(_scope(ctx.project.id, data.reanalyze).subquery())) or 0
    if total == 0:
        raise HTTPException(422, "No reviews to analyze")

    job = AnalysisJob(
        project_id=ctx.project.id,
        started_by=ctx.user.id,
        type=data.type,
        status=JobStatus.queued,
        model_name=classifier.model_name,
        total_items=total,
    )
    db.add(job)
    try:
        db.flush()
        _audit(db, ctx, "analysis.started", job.id, type=data.type.value, reanalyze=data.reanalyze, total_items=total)
        db.commit()
    except IntegrityError:  # lost a race against ux_analysis_jobs_active
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "An analysis is already running for this project")
    db.refresh(job)
    return job


def list_jobs(db: Session, ctx: ProjectContext, limit: int = 20, offset: int = 0) -> list[AnalysisJob]:
    stmt = select(AnalysisJob).where(AnalysisJob.project_id == ctx.project.id)
    return list(db.scalars(stmt.order_by(AnalysisJob.id.desc()).limit(limit).offset(offset)))


def get_job(db: Session, ctx: ProjectContext, job_id: int) -> AnalysisJob:
    job = db.get(AnalysisJob, job_id)
    # A job of another project is reported as missing, never as forbidden.
    if job is None or job.project_id != ctx.project.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Analysis not found")
    return job


# Running a job ---------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(UTC)


def _classify(
    classifier: SentimentClassifier, batch: list[Review]
) -> list[Prediction | None]:
    """Predictions for a batch; None for a review the model fails on. A load failure propagates."""
    texts = [r.content for r in batch]
    ratings = [r.rating for r in batch]
    try:
        return list(classifier.classify(texts, ratings))
    except ClassifierLoadError:
        raise
    except Exception:
        log.warning("Batch of %d failed, retrying one by one", len(batch), exc_info=True)
    results: list[Prediction | None] = []
    for text, rating in zip(texts, ratings):
        try:
            results.append(classifier.classify([text], [rating])[0])
        except ClassifierLoadError:
            raise
        except Exception:
            results.append(None)
    return results


def _store(db: Session, batch: list[Review], predictions: list[Prediction | None], job_id: int) -> int:
    """Saves the predictions (a corrected label keeps its final_label). Returns how many reviews failed."""
    existing = {
        s.review_id: s
        for s in db.scalars(select(ReviewSentiment).where(ReviewSentiment.review_id.in_([r.id for r in batch])))
    }
    failed = 0
    for review, prediction in zip(batch, predictions):
        if prediction is None:
            failed += 1
            continue
        row = existing.get(review.id)
        if row is None:
            db.add(
                ReviewSentiment(
                    review_id=review.id,
                    job_id=job_id,
                    predicted_label=prediction.label,
                    confidence=prediction.confidence,
                    final_label=prediction.label,
                    is_corrected=False,
                )
            )
        else:
            row.job_id = job_id
            row.predicted_label = prediction.label
            row.confidence = prediction.confidence
            if not row.is_corrected:
                row.final_label = prediction.label
    return failed


def _finish(db: Session, job: AnalysisJob, error: str | None) -> None:
    """Marks the job finished (failed if `error`), then tells the user who started it."""
    job.status = JobStatus.failed if error else JobStatus.completed
    job.error_message = error[:MAX_ERROR_CHARS] if error else None
    job.finished_at = _now()
    if job.started_by is not None:
        project = db.get(Project, job.project_id)
        notify(
            db,
            job.started_by,
            "analysis.failed" if error else "analysis.completed",
            project_id=job.project_id,
            project_name=project.name if project else "",
            job_id=job.id,
            job_type=job.type.value,
            processed_items=job.processed_items,
            failed_items=job.failed_items,
            error_message=job.error_message,
        )
    db.commit()


def run_sentiment_job(
    job_id: int, session_factory: SessionFactory, classifier: SentimentClassifier, reanalyze: bool = False
) -> None:
    """Background task: classifies the job's reviews in batches, committing progress after each one.

    A review the model fails on is counted in `failed_items` and skipped. The job ends `failed` if the
    model cannot load, every review fails or anything unexpected happens; it is never left `running`.
    """
    try:
        with session_factory() as db:
            try:
                _run(db, job_id, classifier, reanalyze)
            except Exception as e:
                log.exception("Analysis job %s failed", job_id)
                db.rollback()
                job = db.get(AnalysisJob, job_id)
                if job is not None and job.status in ACTIVE:
                    _finish(db, job, f"{type(e).__name__}: {e}" if str(e) else type(e).__name__)
    except Exception:  # not even the session could be used
        log.exception("Analysis job %s could not be recorded as failed", job_id)


def _run(db: Session, job_id: int, classifier: SentimentClassifier, reanalyze: bool) -> None:
    job = db.get(AnalysisJob, job_id)
    if job is None or job.status != JobStatus.queued:
        return
    job.status = JobStatus.running
    job.started_at = _now()
    db.commit()

    ids = list(db.scalars(_scope(job.project_id, reanalyze).with_only_columns(Review.id).order_by(Review.id)))
    job.total_items = len(ids)
    for start in range(0, len(ids), BATCH_SIZE):
        chunk = ids[start : start + BATCH_SIZE]
        batch = list(db.scalars(select(Review).where(Review.id.in_(chunk)).order_by(Review.id)))
        failed = _store(db, batch, _classify(classifier, batch), job.id)
        job.processed_items += len(chunk)
        job.failed_items += failed
        db.commit()  # progress is visible to GET while the job runs

    if job.total_items and job.failed_items == job.total_items:
        _finish(db, job, f"Every review failed to classify ({job.total_items})")
    else:
        _finish(db, job, None)


def fail_interrupted_jobs(session_factory: SessionFactory) -> int:
    """Jobs still queued/running when the server starts lost their background task: mark them failed."""
    with session_factory() as db:
        result = db.execute(
            update(AnalysisJob)
            .where(AnalysisJob.status.in_(ACTIVE))
            .values(status=JobStatus.failed, error_message=INTERRUPTED, finished_at=_now())
        )
        db.commit()
        return result.rowcount or 0
