"""Issues raised from feedback (story #21) and their status and assignee (story #22).

Owners and product managers (`issues.write`) create issues and change anything on them. The member an issue
is assigned to may also move its status, whatever their role: they are the one doing the work.
Every member reads issues.
"""
import uuid

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.auth.dependencies import ProjectContext
from app.models import AuditLog, Issue, IssueStatus, Profile, ProjectMember, Review, issue_reviews
from app.notifications.service import display_name, notify
from app.schemas import IssueCreate, IssueDetailOut, IssueOut, IssuePerson, IssueUpdate, ReviewOut

O, P, R, C = IssueStatus.open, IssueStatus.in_progress, IssueStatus.resolved, IssueStatus.closed

# Where an issue can go from each status. Resolved and closed issues can be reopened.
TRANSITIONS: dict[IssueStatus, set[IssueStatus]] = {
    O: {P, R, C},
    P: {O, R, C},
    R: {O, P, C},
    C: {O},
}


def _audit(db: Session, ctx: ProjectContext, action: str, issue_id: int, **details) -> None:
    db.add(
        AuditLog(
            project_id=ctx.project.id,
            actor_id=ctx.user.id,
            action=action,
            target_type="issue",
            target_id=issue_id,
            details=details or None,
        )
    )


def _person(db: Session, user_id: uuid.UUID | None) -> IssuePerson | None:
    profile = db.get(Profile, user_id) if user_id else None
    if profile is None:
        return None
    return IssuePerson(id=profile.id, name=display_name(profile), email=profile.email)


def _review_counts(db: Session, issue_ids: list[int]) -> dict[int, int]:
    if not issue_ids:
        return {}
    rows = db.execute(
        select(issue_reviews.c.issue_id, func.count())
        .where(issue_reviews.c.issue_id.in_(issue_ids))
        .group_by(issue_reviews.c.issue_id)
    )
    return dict(rows.all())


def _out(db: Session, issue: Issue, count: int) -> IssueOut:
    return IssueOut(
        id=issue.id,
        project_id=issue.project_id,
        title=issue.title,
        description=issue.description,
        status=issue.status,
        assignee=_person(db, issue.assignee_id),
        created_by=_person(db, issue.created_by),
        review_count=count,
        created_at=issue.created_at,
        updated_at=issue.updated_at,
    )


def _detail(db: Session, issue: Issue) -> IssueDetailOut:
    db.refresh(issue)
    base = _out(db, issue, len(issue.reviews))
    return IssueDetailOut(
        **base.model_dump(),
        reviews=[ReviewOut.model_validate(r) for r in issue.reviews],
        allowed_statuses=sorted(TRANSITIONS[issue.status], key=list(IssueStatus).index),
    )


def _check_assignee(db: Session, ctx: ProjectContext, user_id: uuid.UUID) -> None:
    """Only a member of the project can be assigned."""
    if db.get(ProjectMember, (ctx.project.id, user_id)) is None:
        raise HTTPException(422, "The assignee must be a member of this project")


def _notify_assignee(db: Session, ctx: ProjectContext, issue: Issue) -> None:
    if issue.assignee_id is not None and issue.assignee_id != ctx.user.id:  # no need to tell yourself
        notify(
            db,
            issue.assignee_id,
            "issue.assigned",
            project_id=ctx.project.id,
            actor=ctx.user,
            project_name=ctx.project.name,
            issue_id=issue.id,
            issue_title=issue.title,
        )


def create_issue(db: Session, ctx: ProjectContext, data: IssueCreate) -> IssueDetailOut:
    reviews = list(
        db.scalars(select(Review).where(Review.project_id == ctx.project.id, Review.id.in_(data.review_ids)))
    )
    missing = sorted(set(data.review_ids) - {r.id for r in reviews})
    if missing:  # a review of another project is reported as missing, never revealed
        raise HTTPException(422, f"Reviews not found in this project: {', '.join(map(str, missing))}")
    if data.assignee_id is not None:
        _check_assignee(db, ctx, data.assignee_id)

    issue = Issue(
        project_id=ctx.project.id,
        title=data.title,
        description=data.description,
        status=IssueStatus.open,
        assignee_id=data.assignee_id,
        created_by=ctx.user.id,
        reviews=reviews,
    )
    db.add(issue)
    db.flush()
    _audit(db, ctx, "issue.created", issue.id, review_ids=data.review_ids, assignee_id=_str(data.assignee_id))
    _notify_assignee(db, ctx, issue)
    db.commit()
    return _detail(db, issue)


def list_issues(
    db: Session,
    ctx: ProjectContext,
    status_filter: IssueStatus | None = None,
    assignee_id: uuid.UUID | None = None,
    review_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[IssueOut]:
    """Newest first. `review_id` keeps the issues raised from that review."""
    stmt = select(Issue).where(Issue.project_id == ctx.project.id)
    if status_filter is not None:
        stmt = stmt.where(Issue.status == status_filter)
    if assignee_id is not None:
        stmt = stmt.where(Issue.assignee_id == assignee_id)
    if review_id is not None:
        stmt = stmt.where(
            select(issue_reviews.c.issue_id)
            .where(issue_reviews.c.issue_id == Issue.id, issue_reviews.c.review_id == review_id)
            .exists()
        )
    issues = list(db.scalars(stmt.order_by(Issue.id.desc()).limit(limit).offset(offset)))
    counts = _review_counts(db, [i.id for i in issues])
    return [_out(db, i, counts.get(i.id, 0)) for i in issues]


def _find(db: Session, ctx: ProjectContext, issue_id: int) -> Issue:
    issue = db.get(Issue, issue_id)
    if issue is None or issue.project_id != ctx.project.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Issue not found")
    return issue


def get_issue(db: Session, ctx: ProjectContext, issue_id: int) -> IssueDetailOut:
    return _detail(db, _find(db, ctx, issue_id))


def _str(value) -> str | None:
    return None if value is None else str(value)


def update_issue(db: Session, ctx: ProjectContext, issue_id: int, data: IssueUpdate) -> IssueDetailOut:
    """Story #22. Sends back the issue; a change to the same value is a no-op that is not audited."""
    if ctx.project.archived_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Project is archived")
    issue = _find(db, ctx, issue_id)
    sent = data.model_fields_set
    changes: dict[str, dict] = {}

    if "title" in sent and data.title is None:
        raise HTTPException(422, "Title cannot be empty")
    if "status" in sent and data.status is None:
        raise HTTPException(422, "Status cannot be empty")

    may_edit = ctx.can("issues.write")
    is_assignee = issue.assignee_id == ctx.user.id
    wants = {f for f in ("title", "description", "assignee_id") if f in sent and getattr(data, f) != getattr(issue, f)}
    if not may_edit and (wants or not is_assignee):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Only owners and product managers can edit issues; the assignee can change the status",
        )

    if "status" in sent and data.status != issue.status:
        if data.status not in TRANSITIONS[issue.status]:
            raise HTTPException(
                422, f"An issue cannot go from '{issue.status.value}' to '{data.status.value}'"
            )
        changes["status"] = {"from": issue.status.value, "to": data.status.value}
        issue.status = data.status
    if "assignee_id" in wants:
        if data.assignee_id is not None:
            _check_assignee(db, ctx, data.assignee_id)
        changes["assignee_id"] = {"from": _str(issue.assignee_id), "to": _str(data.assignee_id)}
        issue.assignee_id = data.assignee_id
    if "title" in wants:
        changes["title"] = {"from": issue.title, "to": data.title}
        issue.title = data.title
    if "description" in wants:
        changes["description"] = {"changed": True}
        issue.description = data.description

    if changes:
        _audit(db, ctx, "issue.updated", issue.id, **changes)
        if "assignee_id" in changes:
            _notify_assignee(db, ctx, issue)
        db.commit()
    return _detail(db, issue)
