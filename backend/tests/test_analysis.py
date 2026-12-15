"""Stories #12 and #13: start an analysis, reviews get classified by sentiment."""
from contextlib import nullcontext

import pytest
from sqlalchemy import func, select

from app.analysis import service as analysis_service
from app.analysis.classifiers import ClassifierLoadError, Prediction, get_classifier
from app.main import app
from app.models import (
    AnalysisJob,
    AuditLog,
    JobStatus,
    JobType,
    Notification,
    Review,
    ReviewSentiment,
    SentimentLabel,
)


class FakeClassifier:
    """"bad" -> negative, "good" -> positive, anything else neutral; "boom" raises, like a model failure."""

    model_name = "fake-v1"

    def __init__(self):
        self.calls = []

    def classify(self, texts, ratings=None):
        self.calls.append(list(texts))
        if any("boom" in t for t in texts):
            raise RuntimeError("model exploded")
        return [
            Prediction(
                SentimentLabel.negative if "bad" in t else SentimentLabel.positive if "good" in t else SentimentLabel.neutral,
                0.9,
            )
            for t in texts
        ]


class BrokenModel(FakeClassifier):
    def classify(self, texts, ratings=None):
        raise ClassifierLoadError("Could not load model fake-v1: no network")


@pytest.fixture
def classifier():
    fake = FakeClassifier()
    app.dependency_overrides[get_classifier] = lambda: fake  # `client` clears the overrides after each test
    return fake


@pytest.fixture
def use_classifier(client):
    def _use(fake):
        app.dependency_overrides[get_classifier] = lambda: fake
        return fake

    return _use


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
    return f"/projects/{project['id']}/analyses"


@pytest.fixture
def member(client, make_user, auth, owner, project):
    def _member(email, role):
        user = make_user(email)
        r = client.post(
            f"/projects/{project['id']}/invitations", json={"email": email, "role": role}, headers=auth(owner)
        )
        assert r.status_code == 201
        assert client.post(f"/invitations/{r.json()['id']}/accept", headers=auth(user)).status_code == 200
        return user

    return _member


@pytest.fixture
def add(client, owner, auth, project):
    def _add(content, rating=None, target=None):
        r = client.post(
            f"/projects/{(target or project)['id']}/reviews",
            json={"content": content, "rating": rating},
            headers=auth(owner),
        )
        assert r.status_code == 201
        return r.json()["id"]

    return _add


@pytest.fixture
def start(client, owner, auth, url, classifier):
    def _start(user=None, **body):
        return client.post(url, json=body, headers=auth(user or owner))

    return _start


def sentiments(db):
    db.expire_all()
    return {s.review_id: s for s in db.scalars(select(ReviewSentiment))}


# Start -------------------------------------------------------------------------------------

def test_owner_starts_analysis_and_every_review_gets_a_sentiment(start, add, db, project, owner, client, auth, url):
    ids = [add("good app"), add("bad app"), add("it exists")]
    r = start()
    assert r.status_code == 202
    body = r.json()
    assert (body["status"], body["type"], body["total_items"]) == ("queued", "sentiment", 3)  # the answer comes first
    assert body["model_name"] == "fake-v1" and body["started_by"] == str(owner.id)

    job = client.get(f"{url}/{body['id']}", headers=auth(owner)).json()  # the background task has finished
    assert job["status"] == "completed"
    assert job["processed_items"] == job["total_items"] == 3
    assert job["failed_items"] == 0 and job["error_message"] is None
    assert job["started_at"] and job["finished_at"]
    found = sentiments(db)
    assert set(found) == set(ids)
    assert [found[i].final_label.value for i in ids] == ["positive", "negative", "neutral"]
    assert all(s.job_id == body["id"] and s.final_label == s.predicted_label and not s.is_corrected for s in found.values())


def test_analyst_can_start(start, add, member, client, auth, url):
    add("good")
    analyst = member("analyst@x.io", "analyst")
    r = start(analyst)
    assert r.status_code == 202
    assert client.get(f"{url}/{r.json()['id']}", headers=auth(analyst)).json()["status"] == "completed"


def test_body_is_optional(client, owner, auth, url, add, classifier):
    add("good")
    assert client.post(url, headers=auth(owner)).status_code == 202


def test_many_reviews_are_processed_in_batches(start, add, client, owner, auth, url, classifier):
    for i in range(analysis_service.BATCH_SIZE * 2 + 5):
        add(f"good review {i}")
    job = client.get(f"{url}/{start().json()['id']}", headers=auth(owner)).json()
    assert job["processed_items"] == job["total_items"] == 69
    assert [len(c) for c in classifier.calls] == [32, 32, 5]


def test_viewer_and_product_manager_cannot_start(start, add, member, db):
    add("good")
    for email, role in (("v@x.io", "viewer"), ("pm@x.io", "product_manager")):
        assert start(member(email, role)).status_code == 403
    assert db.scalars(select(AnalysisJob)).all() == []


def test_non_member_gets_404(start, make_user):
    assert start(make_user("stranger@x.io")).status_code == 404


def test_archived_project_cannot_start_but_can_be_read(start, add, client, owner, auth, project, url):
    add("good")
    assert client.delete(f"/projects/{project['id']}", headers=auth(owner)).status_code == 204
    assert start().status_code == 409  # archived projects answer 409 to every write
    assert client.get(url, headers=auth(owner)).status_code == 200


def test_unsupported_type_is_rejected(start, add):
    add("good")
    assert start(type="embedding").status_code == 422
    assert start(type="nonsense").status_code == 422


def test_second_start_while_a_job_is_active_gives_409(start, add, db, project):
    add("good")
    db.add(AnalysisJob(project_id=project["id"], type=JobType.sentiment, status=JobStatus.running, model_name="m"))
    db.commit()
    r = start()
    assert r.status_code == 409
    assert len(db.scalars(select(AnalysisJob)).all()) == 1


def test_a_queued_job_also_blocks(start, add, db, project):
    add("good")
    db.add(AnalysisJob(project_id=project["id"], type=JobType.sentiment, status=JobStatus.queued, model_name="m"))
    db.commit()
    assert start().status_code == 409


def test_an_active_job_of_another_project_does_not_block(start, add, db, client, owner, auth):
    add("good")
    other = client.post("/projects", json={"name": "Other"}, headers=auth(owner)).json()
    db.add(AnalysisJob(project_id=other["id"], type=JobType.sentiment, status=JobStatus.running, model_name="m"))
    db.commit()
    assert start().status_code == 202


def test_finished_job_does_not_block_a_new_one(start, add):
    add("good")
    assert start().status_code == 202
    add("bad")
    assert start().status_code == 202


# Scope: unanalyzed only / re-analyze -------------------------------------------------------

def test_nothing_to_analyze_gives_422_and_reanalyze_processes_everything(start, add, client, owner, auth, url, db):
    assert start().status_code == 422  # no reviews at all
    add("good one")
    add("bad one")
    assert start().status_code == 202
    again = start()
    assert again.status_code == 422 and "No reviews to analyze" in again.json()["detail"]

    r = start(reanalyze=True)
    assert r.status_code == 202 and r.json()["total_items"] == 2
    job = client.get(f"{url}/{r.json()['id']}", headers=auth(owner)).json()
    assert job["status"] == "completed" and job["processed_items"] == 2
    assert {s.job_id for s in sentiments(db).values()} == {r.json()["id"]}


def test_a_new_run_only_processes_reviews_without_sentiment(start, add, client, owner, auth, url, classifier):
    add("good one")
    start()
    classifier.calls.clear()
    add("bad one")
    job = client.get(f"{url}/{start().json()['id']}", headers=auth(owner)).json()
    assert job["total_items"] == 1
    assert classifier.calls == [["bad one"]]


def test_reanalyze_keeps_the_corrected_label(start, add, db):
    rid = add("good one")
    start()
    row = db.get(ReviewSentiment, rid)
    row.final_label, row.is_corrected = SentimentLabel.negative, True  # a person disagreed
    db.commit()
    first_job = row.job_id

    second = start(reanalyze=True).json()["id"]
    row = sentiments(db)[rid]
    assert row.predicted_label == SentimentLabel.positive  # refreshed
    assert row.final_label == SentimentLabel.negative and row.is_corrected  # kept
    assert row.job_id == second != first_job


def test_reanalyze_updates_final_label_of_uncorrected_reviews(start, add, db, classifier):
    rid = add("an ordinary review")
    start()
    assert sentiments(db)[rid].final_label == SentimentLabel.neutral
    db.get(Review, rid).content = "now it is good"
    db.commit()
    start(reanalyze=True)
    row = sentiments(db)[rid]
    assert (row.predicted_label, row.final_label) == (SentimentLabel.positive, SentimentLabel.positive)


# Failures ----------------------------------------------------------------------------------

def test_one_failing_review_is_counted_and_skipped(start, add, client, owner, auth, url, db):
    ok1, bad, ok2 = add("good one"), add("boom"), add("bad one")
    job = client.get(f"{url}/{start().json()['id']}", headers=auth(owner)).json()
    assert job["status"] == "completed"
    assert (job["total_items"], job["processed_items"], job["failed_items"]) == (3, 3, 1)
    assert set(sentiments(db)) == {ok1, ok2} and bad not in sentiments(db)


def test_job_fails_when_every_review_fails(start, add, client, owner, auth, url, db):
    add("boom 1"), add("boom 2")
    job = client.get(f"{url}/{start().json()['id']}", headers=auth(owner)).json()
    assert job["status"] == "failed"
    assert job["failed_items"] == 2 and "failed to classify" in job["error_message"]
    assert sentiments(db) == {} and job["finished_at"]


def test_job_fails_when_the_model_cannot_load(start, add, use_classifier, client, owner, auth, url):
    add("good")
    use_classifier(BrokenModel())
    job = client.get(f"{url}/{start().json()['id']}", headers=auth(owner)).json()
    assert job["status"] == "failed"
    assert "Could not load model" in job["error_message"]


def test_unexpected_error_marks_job_failed_never_running(start, add, monkeypatch, client, owner, auth, url):
    add("good")

    def explode(*args, **kwargs):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(analysis_service, "_store", explode)
    job = client.get(f"{url}/{start().json()['id']}", headers=auth(owner)).json()
    assert job["status"] == "failed" and "disk on fire" in job["error_message"]
    assert start().status_code == 202  # nothing is left active


def test_run_ignores_a_job_that_is_not_queued(db, project):
    job = AnalysisJob(project_id=project["id"], type=JobType.sentiment, status=JobStatus.completed, model_name="m")
    db.add(job)
    db.commit()
    analysis_service.run_sentiment_job(job.id, lambda: nullcontext(db), FakeClassifier())
    analysis_service.run_sentiment_job(9999, lambda: nullcontext(db), FakeClassifier())
    assert db.get(AnalysisJob, job.id).status == JobStatus.completed


# Reading jobs ------------------------------------------------------------------------------

def test_all_members_read_jobs_newest_first(start, add, member, client, auth, url):
    add("good")
    first = start().json()["id"]
    add("bad")
    second = start().json()["id"]
    for email, role in (("v@x.io", "viewer"), ("pm@x.io", "product_manager")):
        user = member(email, role)
        listed = client.get(url, headers=auth(user))
        assert [j["id"] for j in listed.json()] == [second, first]
        assert client.get(f"{url}/{first}", headers=auth(user)).status_code == 200
    assert len(client.get(f"{url}?limit=1&offset=1", headers=auth(user)).json()) == 1


def test_job_of_another_project_is_404(start, add, client, owner, auth, db, project, url):
    other = client.post("/projects", json={"name": "Other"}, headers=auth(owner)).json()
    foreign = AnalysisJob(project_id=other["id"], type=JobType.sentiment, model_name="m")
    db.add(foreign)
    db.commit()
    assert client.get(f"{url}/{foreign.id}", headers=auth(owner)).status_code == 404
    assert client.get(f"{url}/9999", headers=auth(owner)).status_code == 404


def test_non_member_cannot_read_jobs(client, make_user, auth, url):
    assert client.get(url, headers=auth(make_user("stranger@x.io"))).status_code == 404


# Reviews list ------------------------------------------------------------------------------

def test_reviews_list_includes_sentiment_and_filters_on_it(start, add, client, owner, auth, project, db):
    good, bad, plain = add("good one"), add("bad one"), add("meh")
    reviews_url = f"/projects/{project['id']}/reviews"
    assert all(r["sentiment"] is None for r in client.get(reviews_url, headers=auth(owner)).json())

    start()
    by_id = {r["id"]: r for r in client.get(reviews_url, headers=auth(owner)).json()}
    assert by_id[good]["sentiment"] == {
        "label": "positive", "predicted_label": "positive", "confidence": 0.9, "is_corrected": False,
    }
    assert by_id[bad]["sentiment"]["label"] == "negative"

    negative = client.get(f"{reviews_url}?sentiment=negative", headers=auth(owner)).json()
    assert [r["id"] for r in negative] == [bad]
    assert [r["id"] for r in client.get(f"{reviews_url}?sentiment=neutral", headers=auth(owner)).json()] == [plain]
    assert client.get(f"{reviews_url}?sentiment=happy", headers=auth(owner)).status_code == 422

    row = db.get(ReviewSentiment, bad)  # the filter uses the final label, not the predicted one
    row.final_label, row.is_corrected = SentimentLabel.positive, True
    db.commit()
    shown = {r["id"]: r["sentiment"] for r in client.get(f"{reviews_url}?sentiment=positive", headers=auth(owner)).json()}
    assert set(shown) == {good, bad}
    assert shown[bad]["label"] == "positive" and shown[bad]["predicted_label"] == "negative" and shown[bad]["is_corrected"]


def test_unanalyzed_reviews_of_a_new_project_are_not_in_a_filtered_list(client, owner, auth, add, project):
    add("good")
    assert client.get(f"/projects/{project['id']}/reviews?sentiment=positive", headers=auth(owner)).json() == []


# Notifications, audit, restart -------------------------------------------------------------

def test_starter_is_notified_when_the_job_completes(start, add, db, owner, project):
    add("good")
    job_id = start().json()["id"]
    n = db.scalars(select(Notification).where(Notification.user_id == owner.id)).one()
    assert (n.type, n.project_id) == ("analysis.completed", project["id"])
    assert n.payload["job_id"] == job_id and n.payload["project_name"] == "App"
    assert n.payload["processed_items"] == 1 and n.payload["failed_items"] == 0


def test_starter_is_notified_when_the_job_fails(start, add, db, owner):
    add("boom")
    start()
    n = db.scalars(select(Notification).where(Notification.user_id == owner.id)).one()
    assert n.type == "analysis.failed" and "failed to classify" in n.payload["error_message"]


def test_only_the_starter_is_notified(start, add, member, db, owner):
    add("good")
    analyst = member("analyst@x.io", "analyst")
    start(analyst)
    notified = {n.user_id for n in db.scalars(select(Notification).where(Notification.type == "analysis.completed"))}
    assert notified == {analyst.id}


def test_start_is_audited(start, add, db, owner, project):
    add("good")
    job_id = start(reanalyze=True).json()["id"]
    row = db.scalars(select(AuditLog).where(AuditLog.action == "analysis.started")).one()
    assert (row.actor_id, row.project_id, row.target_type, row.target_id) == (owner.id, project["id"], "analysis_job", job_id)
    assert row.details["reanalyze"] is True and row.details["total_items"] == 1


def test_interrupted_jobs_are_marked_failed(db, project):
    states = [JobStatus.queued, JobStatus.running, JobStatus.completed, JobStatus.failed]
    jobs = [AnalysisJob(project_id=project["id"], type=JobType.sentiment, status=s, model_name="m") for s in states]
    db.add_all(jobs)
    db.commit()
    # one job per state is enough: the DB-level unique index (Postgres) is not part of the SQLite schema
    assert analysis_service.fail_interrupted_jobs(lambda: nullcontext(db)) == 2
    db.expire_all()
    assert [j.status for j in jobs] == [JobStatus.failed] * 2 + [JobStatus.completed, JobStatus.failed]
    assert jobs[0].error_message == "Interrupted by server restart" and jobs[0].finished_at
    assert jobs[2].error_message is None
    assert analysis_service.fail_interrupted_jobs(lambda: nullcontext(db)) == 0


def test_startup_hook_survives_a_broken_database(monkeypatch):
    from fastapi.testclient import TestClient

    def boom(factory):
        raise RuntimeError("database is down")

    monkeypatch.setattr("app.main.fail_interrupted_jobs", boom)
    with TestClient(app) as c:  # must start anyway
        assert c.get("/health").json() == {"status": "ok"}


def test_startup_hook_marks_interrupted_jobs(db, project):
    from fastapi.testclient import TestClient

    from app.db import get_session_factory

    job = AnalysisJob(project_id=project["id"], type=JobType.sentiment, status=JobStatus.running, model_name="m")
    db.add(job)
    db.commit()
    app.dependency_overrides[get_session_factory] = lambda: (lambda: nullcontext(db))
    try:
        with TestClient(app):
            pass
    finally:
        app.dependency_overrides.clear()
    db.refresh(job)
    assert job.status == JobStatus.failed


# Retry of a failed analysis (story #17) ----------------------------------------------------

class HealedClassifier(FakeClassifier):
    """The model works again: "boom" no longer raises."""

    def classify(self, texts, ratings=None):
        return super().classify([t.replace("boom", "good") for t in texts], ratings)


def retry(client, auth, url, job_id, user):
    return client.post(f"{url}/{job_id}/retry", headers=auth(user))


def test_failed_job_is_marked_retryable(start, add, client, owner, auth, url, use_classifier):
    add("good")
    use_classifier(BrokenModel())
    job = client.get(f"{url}/{start().json()['id']}", headers=auth(owner)).json()
    assert job["status"] == "failed" and job["can_retry"] is True
    assert client.get(url, headers=auth(owner)).json()[0]["can_retry"] is True


def test_retry_of_a_failed_job_processes_every_review_it_missed(start, add, client, owner, auth, url, db, use_classifier):
    ids = [add("good"), add("bad")]
    use_classifier(BrokenModel())
    failed = start().json()["id"]
    use_classifier(HealedClassifier())
    r = retry(client, auth, url, failed, owner)
    assert r.status_code == 202
    assert r.json()["retry_of"] == failed and r.json()["total_items"] == 2
    job = client.get(f"{url}/{r.json()['id']}", headers=auth(owner)).json()
    assert job["status"] == "completed" and job["processed_items"] == 2 and job["can_retry"] is False
    assert set(sentiments(db)) == set(ids)
    assert all(s.job_id == job["id"] for s in sentiments(db).values())


def test_retry_only_processes_reviews_that_failed(start, add, client, owner, auth, url, db, use_classifier):
    ok, broken = add("good one"), add("boom")
    first = client.get(f"{url}/{start().json()['id']}", headers=auth(owner)).json()
    assert first["status"] == "completed" and first["failed_items"] == 1 and first["can_retry"] is True
    healed = use_classifier(HealedClassifier())
    r = retry(client, auth, url, first["id"], owner)
    assert r.status_code == 202 and r.json()["total_items"] == 1
    assert healed.calls == [["good"]]  # only the review that failed was sent to the model
    rows = sentiments(db)
    assert set(rows) == {ok, broken}
    assert rows[ok].job_id == first["id"] and rows[broken].job_id == r.json()["id"]
    assert db.scalar(select(func.count()).select_from(ReviewSentiment)) == 2  # no duplicate rows


def test_retry_of_a_reanalysis_skips_what_it_already_did(start, add, client, owner, auth, url, db, use_classifier):
    first_ok, later = add("good"), add("boom")
    use_classifier(HealedClassifier())
    start()  # both reviews get a sentiment
    use_classifier(FakeClassifier())
    second = client.get(f"{url}/{start(reanalyze=True).json()['id']}", headers=auth(owner)).json()
    assert second["failed_items"] == 1 and second["reanalyze"] is True
    healed = use_classifier(HealedClassifier())
    r = retry(client, auth, url, second["id"], owner)
    assert r.status_code == 202 and r.json()["reanalyze"] is True and r.json()["total_items"] == 1
    assert healed.calls == [["good"]]  # the "boom" review, not the one the re-analysis already redid
    assert sentiments(db)[first_ok].job_id == second["id"]
    assert sentiments(db)[later].job_id == r.json()["id"]


def test_a_retry_that_fails_can_be_retried_again(start, add, client, owner, auth, url, db, use_classifier):
    add("good"), add("bad")
    use_classifier(BrokenModel())
    first = start().json()["id"]
    second = retry(client, auth, url, first, owner).json()["id"]
    assert client.get(f"{url}/{second}", headers=auth(owner)).json()["status"] == "failed"
    assert retry(client, auth, url, first, owner).status_code == 409  # superseded by its retry
    use_classifier(HealedClassifier())
    third = retry(client, auth, url, second, owner)
    assert third.status_code == 202 and third.json()["total_items"] == 2
    assert len(sentiments(db)) == 2


def test_successful_job_cannot_be_retried(start, add, client, owner, auth, url):
    add("good")
    job = start().json()["id"]
    assert client.get(f"{url}/{job}", headers=auth(owner)).json()["can_retry"] is False
    r = retry(client, auth, url, job, owner)
    assert r.status_code == 409 and "nothing to retry" in r.json()["detail"]


def test_active_job_cannot_be_retried(start, add, client, owner, auth, url, db, project):
    add("good")
    job = AnalysisJob(project_id=project["id"], type=JobType.sentiment, status=JobStatus.running, model_name="m")
    db.add(job)
    db.commit()
    r = retry(client, auth, url, job.id, owner)
    assert r.status_code == 409 and "still running" in r.json()["detail"]


def test_older_failed_job_cannot_be_retried_after_a_newer_run(start, add, client, owner, auth, url, use_classifier):
    add("good")
    use_classifier(BrokenModel())
    old = start().json()["id"]
    use_classifier(FakeClassifier())
    start()
    assert client.get(f"{url}/{old}", headers=auth(owner)).json()["can_retry"] is False
    r = retry(client, auth, url, old, owner)
    assert r.status_code == 409 and "newer analysis" in r.json()["detail"]


def test_retry_with_nothing_left_gives_422(start, add, client, owner, auth, url, db, use_classifier):
    review = add("good")
    use_classifier(BrokenModel())
    failed = start().json()["id"]
    db.add(ReviewSentiment(review_id=review, predicted_label=SentimentLabel.positive, confidence=1.0,
                           final_label=SentimentLabel.positive, is_corrected=False))
    db.commit()
    r = retry(client, auth, url, failed, owner)
    assert r.status_code == 422 and "nothing to retry" in r.json()["detail"]
    assert client.get(url, headers=auth(owner)).json()[0]["id"] == failed  # no job was left behind


def test_interrupted_job_can_be_retried(add, client, owner, auth, url, db, project, classifier):
    add("good")
    db.add(AnalysisJob(project_id=project["id"], type=JobType.sentiment, status=JobStatus.running, model_name="m"))
    db.commit()
    analysis_service.fail_interrupted_jobs(lambda: nullcontext(db))
    job = client.get(url, headers=auth(owner)).json()[0]
    assert job["status"] == "failed" and job["can_retry"] is True
    assert retry(client, auth, url, job["id"], owner).status_code == 202


def test_who_can_retry(start, add, member, client, auth, url, owner, use_classifier):
    add("good")
    use_classifier(BrokenModel())
    failed = start().json()["id"]
    for role in ("viewer", "product_manager"):
        assert retry(client, auth, url, failed, member(f"{role}@x.io", role)).status_code == 403
    use_classifier(HealedClassifier())
    assert retry(client, auth, url, failed, member("analyst@x.io", "analyst")).status_code == 202


def test_retry_of_another_projects_job_is_404(start, add, client, owner, auth, url, db, use_classifier):
    add("good")
    use_classifier(BrokenModel())
    failed = start().json()["id"]
    other = client.post("/projects", json={"name": "Other"}, headers=auth(owner)).json()
    assert retry(client, auth, f"/projects/{other['id']}/analyses", failed, owner).status_code == 404
    assert retry(client, auth, url, 9999, owner).status_code == 404


def test_retry_is_audited_and_notifies_the_user(start, add, client, owner, auth, url, db, use_classifier):
    add("good")
    use_classifier(BrokenModel())
    failed = start().json()["id"]
    use_classifier(HealedClassifier())
    new = retry(client, auth, url, failed, owner).json()["id"]
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "analysis.retried")).one()
    assert entry.target_id == new and entry.details["retry_of"] == failed
    kinds = [n.type for n in db.scalars(select(Notification).where(Notification.user_id == owner.id))]
    assert kinds.count("analysis.completed") == 1 and kinds.count("analysis.failed") == 1
