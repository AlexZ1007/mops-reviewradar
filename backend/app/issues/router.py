import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.auth.dependencies import ProjectContext, require_permission
from app.db import get_db
from app.issues import service
from app.models import IssueStatus
from app.schemas import IssueCreate, IssueDetailOut, IssueOut, IssueUpdate

router = APIRouter(prefix="/projects/{project_id}/issues", tags=["issues"])


@router.post("", response_model=IssueDetailOut, status_code=status.HTTP_201_CREATED)
def create_issue(
    data: IssueCreate,
    ctx: ProjectContext = Depends(require_permission("issues.write")),
    db: Session = Depends(get_db),
):
    """Story #21: an issue raised from one or more reviews of the project."""
    return service.create_issue(db, ctx, data)


@router.get("", response_model=list[IssueOut])
def list_issues(
    status_filter: IssueStatus | None = Query(default=None, alias="status"),
    assignee_id: uuid.UUID | None = Query(default=None),
    review_id: int | None = Query(default=None, description="Only issues raised from this review"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: ProjectContext = Depends(require_permission("project.read")),
    db: Session = Depends(get_db),
):
    return service.list_issues(db, ctx, status_filter, assignee_id, review_id, limit, offset)


@router.get("/{issue_id}", response_model=IssueDetailOut)
def get_issue(
    issue_id: int,
    ctx: ProjectContext = Depends(require_permission("project.read")),
    db: Session = Depends(get_db),
):
    return service.get_issue(db, ctx, issue_id)


@router.patch("/{issue_id}", response_model=IssueDetailOut)
def update_issue(
    issue_id: int,
    data: IssueUpdate,
    # project.read here: the assignee may change the status whatever their role; the service checks the rest.
    ctx: ProjectContext = Depends(require_permission("project.read")),
    db: Session = Depends(get_db),
):
    """Story #22: change the status (along the allowed transitions), the assignee, the title or the description."""
    return service.update_issue(db, ctx, issue_id, data)
