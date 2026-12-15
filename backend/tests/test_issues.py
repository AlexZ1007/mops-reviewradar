"""Stories #21 (create an issue from feedback) and #22 (update issue status and assignee)."""
import pytest
from sqlalchemy import select

from app.models import AuditLog, Notification


@pytest.fixture
def owner(make_user):
    return make_user("owner@x.io", full_name="Olivia")


@pytest.fixture
def project(client, owner, auth):
    r = client.post("/projects", json={"name": "App"}, headers=auth(owner))
    assert r.status_code == 201
    return r.json()


@pytest.fixture
def url(project):
    return f"/projects/{project['id']}/issues"


@pytest.fixture
def member(client, make_user, auth, owner, project):
    def _member(role, email=None):
        user = make_user(email or f"{role}@x.io", full_name=role.title())
        r = client.post(f"/projects/{project['id']}/invitations", json={"email": user.email, "role": role},
                        headers=auth(owner))
        assert client.post(f"/invitations/{r.json()['id']}/accept", headers=auth(user)).status_code == 200
        return user

    return _member


@pytest.fixture
def review(client, owner, auth, project):
    counter = iter(range(10_000))

    def _review(target=None):
        r = client.post(f"/projects/{(target or project)['id']}/reviews",
                        json={"content": f"The app crashes on login ({next(counter)})"}, headers=auth(owner))
        assert r.status_code == 201
        return r.json()["id"]

    return _review


@pytest.fixture
def create(client, owner, auth, url, review):
    def _create(user=None, **body):
        body.setdefault("title", "Login crashes")
        if "review_ids" not in body:
            body["review_ids"] = [review()]
        return client.post(url, json=body, headers=auth(user or owner))

    return _create


def audit(db, action):
    return list(db.scalars(select(AuditLog).where(AuditLog.action == action)))


# Create (#21) ------------------------------------------------------------------------------

def test_create_issue_from_reviews_keeps_the_links(create, review, client, owner, auth, url):
    ids = [review(), review(), review()]
    r = create(title="  Login   crashes ", description=" On Android 14 ", review_ids=ids)
    assert r.status_code == 201
    issue = r.json()
    assert issue["title"] == "Login crashes" and issue["description"] == "On Android 14"
    assert issue["status"] == "open" and issue["assignee"] is None
    assert issue["created_by"]["email"] == "owner@x.io" and issue["created_by"]["name"] == "Olivia"
    assert issue["review_count"] == 3 and [rv["id"] for rv in issue["reviews"]] == sorted(ids)
    assert issue["allowed_statuses"] == ["in_progress", "resolved", "closed"]
    again = client.get(f"{url}/{issue['id']}", headers=auth(owner)).json()
    assert [rv["id"] for rv in again["reviews"]] == sorted(ids)


def test_repeated_review_ids_are_linked_once(create, review):
    rid = review()
    assert create(review_ids=[rid, rid, rid]).json()["review_count"] == 1


def test_a_review_can_belong_to_several_issues(create, review, client, owner, auth, url):
    rid = review()
    create(title="One", review_ids=[rid])
    create(title="Two", review_ids=[rid])
    listed = client.get(url, params={"review_id": rid}, headers=auth(owner)).json()
    assert [i["title"] for i in listed] == ["Two", "One"]


@pytest.mark.parametrize("body, message", [
    ({"title": "   "}, "Title cannot be empty"),
    ({"title": "x" * 201}, "at most 200"),
    ({"review_ids": []}, "at least 1"),
    ({"description": "x" * 5001}, "at most 5000"),
])
def test_incomplete_or_invalid_input_is_rejected(create, body, message):
    r = create(**body)
    assert r.status_code == 422 and message in str(r.json()["detail"])


def test_missing_title_or_reviews_is_rejected(client, owner, auth, url, review):
    assert client.post(url, json={"review_ids": [review()]}, headers=auth(owner)).status_code == 422
    assert client.post(url, json={"title": "No feedback"}, headers=auth(owner)).status_code == 422


def test_reviews_of_another_project_are_reported_missing(create, review, client, owner, auth):
    other = client.post("/projects", json={"name": "Other"}, headers=auth(owner)).json()
    foreign = review(target=other)
    r = create(review_ids=[review(), foreign, 9999])
    assert r.status_code == 422 and r.json()["detail"] == f"Reviews not found in this project: {foreign}, 9999"


def test_create_with_an_assignee_notifies_them(create, member, db):
    analyst = member("analyst")
    r = create(assignee_id=str(analyst.id))
    assert r.status_code == 201 and r.json()["assignee"]["email"] == "analyst@x.io"
    note = db.scalars(select(Notification).where(Notification.user_id == analyst.id,
                                                 Notification.type == "issue.assigned")).one()
    assert note.payload["issue_id"] == r.json()["id"] and note.payload["actor_name"] == "Olivia"


def test_assignee_must_be_a_project_member(create, make_user):
    stranger = make_user("stranger@x.io")
    r = create(assignee_id=str(stranger.id))
    assert r.status_code == 422 and "member of this project" in r.json()["detail"]


def test_who_can_create(create, member):
    assert create(member("product_manager")).status_code == 201
    assert create(member("analyst")).status_code == 403
    assert create(member("viewer")).status_code == 403


def test_non_member_and_archived_project(create, make_user, client, owner, auth, project, review):
    rid = review()
    assert create(make_user("stranger@x.io"), review_ids=[rid]).status_code == 404
    client.delete(f"/projects/{project['id']}", headers=auth(owner))
    assert create(review_ids=[rid]).status_code == 409


def test_create_is_audited(create, db):
    issue = create().json()
    entry = audit(db, "issue.created")[0]
    assert entry.target_id == issue["id"] and entry.details["review_ids"] == [issue["reviews"][0]["id"]]


# Read ------------------------------------------------------------------------------------

def test_every_member_reads_issues_newest_first(create, member, client, auth, url):
    create(title="First")
    create(title="Second")
    viewer = member("viewer")
    listed = client.get(url, headers=auth(viewer)).json()
    assert [i["title"] for i in listed] == ["Second", "First"]
    assert listed[0]["review_count"] == 1 and "reviews" not in listed[0]


def test_list_filters_by_status_and_assignee(create, member, client, owner, auth, url):
    pm = member("product_manager")
    a = create(title="A", assignee_id=str(pm.id)).json()
    create(title="B")
    client.patch(f"{url}/{a['id']}", json={"status": "in_progress"}, headers=auth(owner))
    assert [i["title"] for i in client.get(url, params={"status": "in_progress"}, headers=auth(owner)).json()] == ["A"]
    assert [i["title"] for i in client.get(url, params={"status": "open"}, headers=auth(owner)).json()] == ["B"]
    assert [i["title"] for i in client.get(url, params={"assignee_id": str(pm.id)}, headers=auth(owner)).json()] == ["A"]
    assert client.get(url, params={"status": "done"}, headers=auth(owner)).status_code == 422


def test_issue_of_another_project_is_404(create, client, owner, auth):
    issue = create().json()
    other = client.post("/projects", json={"name": "Other"}, headers=auth(owner)).json()
    other_url = f"/projects/{other['id']}/issues/{issue['id']}"
    assert client.get(other_url, headers=auth(owner)).status_code == 404
    assert client.patch(other_url, json={"status": "closed"}, headers=auth(owner)).status_code == 404


def test_non_member_cannot_read(create, make_user, client, auth, url):
    issue = create().json()
    stranger = make_user("stranger@x.io")
    assert client.get(url, headers=auth(stranger)).status_code == 404
    assert client.get(f"{url}/{issue['id']}", headers=auth(stranger)).status_code == 404


# Status and assignee (#22) -----------------------------------------------------------------

@pytest.fixture
def patch(client, owner, auth, url):
    def _patch(issue_id, user=None, **body):
        return client.patch(f"{url}/{issue_id}", json=body, headers=auth(user or owner))

    return _patch


def test_status_moves_through_the_workflow(create, patch):
    issue = create().json()["id"]
    for new, allowed in [
        ("in_progress", ["open", "resolved", "closed"]),
        ("resolved", ["open", "in_progress", "closed"]),
        ("closed", ["open"]),
        ("open", ["in_progress", "resolved", "closed"]),  # reopened
    ]:
        r = patch(issue, status=new)
        assert r.status_code == 200 and r.json()["status"] == new and r.json()["allowed_statuses"] == allowed


def test_closed_issue_can_only_be_reopened(create, patch):
    issue = create().json()["id"]
    patch(issue, status="closed")
    for target in ("in_progress", "resolved"):
        r = patch(issue, status=target)
        assert r.status_code == 422 and "cannot go from 'closed'" in r.json()["detail"]


def test_unknown_or_empty_status_is_rejected(create, patch):
    issue = create().json()["id"]
    assert patch(issue, status="done").status_code == 422
    assert patch(issue, status=None).status_code == 422
    assert patch(issue, title=None).status_code == 422


def test_same_status_is_a_no_op_that_is_not_audited(create, patch, db):
    issue = create().json()["id"]
    assert patch(issue, status="open").status_code == 200
    assert audit(db, "issue.updated") == []


def test_status_change_is_audited(create, patch, db):
    issue = create().json()["id"]
    patch(issue, status="resolved")
    entry = audit(db, "issue.updated")[0]
    assert entry.target_id == issue and entry.details == {"status": {"from": "open", "to": "resolved"}}


def test_assign_reassign_and_unassign(create, patch, member, db):
    pm, analyst = member("product_manager"), member("analyst")
    issue = create().json()["id"]
    assert patch(issue, assignee_id=str(pm.id)).json()["assignee"]["email"] == "product_manager@x.io"
    assert patch(issue, assignee_id=str(analyst.id)).json()["assignee"]["name"] == "Analyst"
    assert patch(issue, assignee_id=None).json()["assignee"] is None
    notified = [n.user_id for n in db.scalars(select(Notification).where(Notification.type == "issue.assigned"))]
    assert notified == [pm.id, analyst.id]
    assert [e.details["assignee_id"]["to"] for e in audit(db, "issue.updated")] == [str(pm.id), str(analyst.id), None]


def test_assigning_yourself_sends_no_notification(create, patch, owner, db):
    issue = create().json()["id"]
    assert patch(issue, assignee_id=str(owner.id)).json()["assignee"]["email"] == "owner@x.io"
    assert db.scalars(select(Notification).where(Notification.type == "issue.assigned")).all() == []


def test_cannot_assign_a_non_member(create, patch, make_user):
    issue = create().json()["id"]
    r = patch(issue, assignee_id=str(make_user("stranger@x.io").id))
    assert r.status_code == 422


def test_status_and_assignee_change_together(create, patch, member):
    pm = member("product_manager")
    body = patch(create().json()["id"], status="in_progress", assignee_id=str(pm.id)).json()
    assert body["status"] == "in_progress" and body["assignee"]["email"] == "product_manager@x.io"


def test_title_and_description_can_be_edited(create, patch):
    issue = create(description="old").json()["id"]
    body = patch(issue, title=" New  title ", description="  ").json()
    assert body["title"] == "New title" and body["description"] is None


def test_product_manager_can_update(create, patch, member):
    pm = member("product_manager")
    issue = create().json()["id"]
    assert patch(issue, pm, status="in_progress", assignee_id=str(pm.id)).status_code == 200


def test_assignee_without_write_role_may_change_status_only(create, patch, member):
    analyst = member("analyst")
    issue = create(assignee_id=str(analyst.id)).json()["id"]
    assert patch(issue, analyst, status="in_progress").status_code == 200
    assert patch(issue, analyst, status="resolved").json()["status"] == "resolved"
    assert patch(issue, analyst, assignee_id=None).status_code == 403
    assert patch(issue, analyst, title="Mine now").status_code == 403


def test_other_members_cannot_update(create, patch, member):
    issue = create().json()["id"]
    for role in ("analyst", "viewer"):
        r = patch(issue, member(role), status="closed")
        assert r.status_code == 403 and "the assignee can change the status" in r.json()["detail"]


def test_archived_project_issues_are_read_only(create, patch, client, owner, auth, project, url):
    issue = create().json()["id"]
    client.delete(f"/projects/{project['id']}", headers=auth(owner))
    assert patch(issue, status="closed").status_code == 409
    assert client.get(f"{url}/{issue}", headers=auth(owner)).status_code == 200


def test_issue_survives_removal_of_its_assignee(create, patch, member, client, owner, auth, project, url):
    pm = member("product_manager")
    issue = create(assignee_id=str(pm.id)).json()["id"]
    assert client.delete(f"/projects/{project['id']}/members/{pm.id}", headers=auth(owner)).status_code == 204
    body = client.get(f"{url}/{issue}", headers=auth(owner)).json()
    assert body["assignee"]["email"] == "product_manager@x.io"  # still shown; can be reassigned
    assert patch(issue, assignee_id=None).json()["assignee"] is None
