from fastapi import APIRouter, BackgroundTasks, Depends, Query, status
from sqlalchemy.orm import Session

from app.analysis import service
from app.analysis.classifiers import SentimentClassifier, get_classifier
from app.auth.dependencies import ProjectContext, require_permission
from app.db import SessionFactory, get_db, get_session_factory
from app.schemas import AnalysisJobOut, AnalysisStart

router = APIRouter(prefix="/projects/{project_id}/analyses", tags=["analysis"])


@router.post("", response_model=AnalysisJobOut, status_code=status.HTTP_202_ACCEPTED)
def start_analysis(
    background: BackgroundTasks,
    data: AnalysisStart | None = None,
    ctx: ProjectContext = Depends(require_permission("analysis.run")),
    db: Session = Depends(get_db),
    classifier: SentimentClassifier = Depends(get_classifier),
    session_factory: SessionFactory = Depends(get_session_factory),
):
    """Records the job and returns it at once; the reviews are classified in the background."""
    data = data or AnalysisStart()
    job = service.start_job(db, ctx, data, classifier)
    background.add_task(service.run_sentiment_job, job.id, session_factory, classifier, data.reanalyze)
    return job


@router.get("", response_model=list[AnalysisJobOut])
def list_analyses(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    ctx: ProjectContext = Depends(require_permission("project.read")),
    db: Session = Depends(get_db),
):
    return service.list_jobs(db, ctx, limit, offset)


@router.get("/{job_id}", response_model=AnalysisJobOut)
def get_analysis(
    job_id: int,
    ctx: ProjectContext = Depends(require_permission("project.read")),
    db: Session = Depends(get_db),
):
    return service.get_job(db, ctx, job_id)


@router.post("/{job_id}/retry", response_model=AnalysisJobOut, status_code=status.HTTP_202_ACCEPTED)
def retry_analysis(
    job_id: int,
    background: BackgroundTasks,
    ctx: ProjectContext = Depends(require_permission("analysis.run")),
    db: Session = Depends(get_db),
    classifier: SentimentClassifier = Depends(get_classifier),
    session_factory: SessionFactory = Depends(get_session_factory),
):
    """Story #17: runs a failed analysis again for the reviews it left without a result."""
    job = service.retry_job(db, ctx, job_id, classifier)
    background.add_task(service.run_sentiment_job, job.id, session_factory, classifier)
    return job
