"""Analysts and owners correct the sentiment a model gave to a review; every correction is logged."""
import pytest
from sqlalchemy import select

from app.models import AuditLog, Review, ReviewSentiment, SentimentCorrection, SentimentLabel
from app.reviews.hashing import content_hash

POS, NEU, NEG = SentimentLabel.positive, SentimentLabel.neutral, SentimentLabel.negative


@pytest.fixture
def owner(make_user):
    return make_user("owner@x.io")


@pytest.fixture
def project(client, owner, auth):
    r = client.post("/projects", json={"name": "App"}, headers=auth(owner))
    assert r.status_code == 201
    return r.json()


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
def make_review(db, project):
    """A review with a model-given sentiment (`label`), or none at all when `label` is None."""

    def _make(content="slow app", label=NEG, target=None):
        review = Review(
            project_id=(target or project)["id"], source="manual", content=content, content_hash=content_hash(content)
        )
        db.add(review)
        db.flush()
        if label is not None:
            db.add(ReviewSentiment(review_id=review.id, predicted_label=label, confidence=0.8, final_label=label))
        db.commit()
        return review.id

    return _make


@pytest.fixture
def correct(client, owner, auth, project):
    def _correct(review_id, label="positive", user=None, target=None, **extra):
        return client.put(
            f"/projects/{(target or project)['id']}/reviews/{review_id}/sentiment",
            json={"label": label, **extra},
            headers=auth(user or owner),
        )

    return _correct


def current(db, review_id):
    db.expire_all()
    return db.get(ReviewSentiment, review_id)


def log_of(db, review_id):
    db.expire_all()
    return list(
        db.scalars(
            select(SentimentCorrection).where(SentimentCorrection.review_id == review_id).order_by(SentimentCorrection.id)
        )
    )


# The correction ---------------------------------------------------------------------------

def test_correction_changes_the_label_that_counts_and_keeps_the_prediction(correct, make_review, db):
    review = make_review(label=NEG)
    r = correct(review)
    assert r.status_code == 200
    assert r.json()["sentiment"] == {
        "label": "positive", "predicted_label": "negative", "confidence": 0.8, "is_corrected": True,
    }
    row = current(db, review)
    assert (row.final_label, row.predicted_label, row.is_corrected) == (POS, NEG, True)


def test_correction_is_logged_with_who_what_and_why(correct, make_review, db, owner):
    review = make_review(label=NEG)
    correct(review, reason="  sarcasm: it is praise  ")
    (entry,) = log_of(db, review)
    assert (entry.old_label, entry.new_label) == (NEG, POS)
    assert entry.reason == "sarcasm: it is praise"
    assert entry.corrected_by == owner.id
    assert entry.created_at is not None


def test_reason_is_optional_and_blank_means_none(correct, make_review, db):
    review = make_review()
    correct(review, reason="   ")
    assert log_of(db, review)[0].reason is None


def test_a_second_correction_logs_the_label_it_replaced(correct, make_review, db):
    review = make_review(label=NEG)
    correct(review, "positive")
    correct(review, "neutral")
    first, second = log_of(db, review)
    assert (first.old_label, first.new_label) == (NEG, POS)
    assert (second.old_label, second.new_label) == (POS, NEU)
    assert current(db, review).is_corrected is True


def test_correcting_back_to_the_prediction_is_no_longer_a_correction(correct, make_review, db):
    review = make_review(label=NEG)
    correct(review, "positive")
    r = correct(review, "negative")
    assert r.status_code == 200 and r.json()["sentiment"]["is_corrected"] is False
    row = current(db, review)
    assert (row.final_label, row.is_corrected) == (NEG, False)
    assert len(log_of(db, review)) == 2  # the history keeps both steps


def test_the_list_shows_the_corrected_label(correct, make_review, client, owner, auth, project):
    review = make_review(label=NEG)
    correct(review)
    shown = client.get(f"/projects/{project['id']}/reviews?sentiment=positive", headers=auth(owner)).json()
    assert [r["id"] for r in shown] == [review]
    assert shown[0]["sentiment"]["predicted_label"] == "negative"


def test_correction_is_audited(correct, make_review, db, project, owner):
    review = make_review(label=NEG)
    correct(review)
    db.expire_all()
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "sentiment.corrected")).one()
    assert (entry.project_id, entry.actor_id, entry.target_type, entry.target_id) == (
        project["id"], owner.id, "review", review,
    )
    assert entry.details == {"old": "negative", "new": "positive"}


# Things that are refused -----------------------------------------------------------------

def test_same_label_is_a_conflict_and_logs_nothing(correct, make_review, db):
    review = make_review(label=NEG)
    r = correct(review, "negative")
    assert r.status_code == 409 and "already" in r.json()["detail"].lower()
    assert log_of(db, review) == []


def test_a_review_without_sentiment_cannot_be_corrected(correct, make_review, db):
    review = make_review(label=None)
    r = correct(review)
    assert r.status_code == 409 and "analyz" in r.json()["detail"].lower()
    assert db.scalars(select(SentimentCorrection)).first() is None


@pytest.mark.parametrize("body", [{}, {"label": "happy"}, {"label": None}, {"label": "positive", "reason": "x" * 501}])
def test_bad_bodies_are_rejected(client, owner, auth, project, make_review, body):
    review = make_review()
    r = client.put(f"/projects/{project['id']}/reviews/{review}/sentiment", json=body, headers=auth(owner))
    assert r.status_code == 422


def test_unknown_review_is_404(correct):
    assert correct(424242).status_code == 404


def test_a_review_of_another_project_is_404_not_forbidden(client, owner, auth, correct, make_review, db):
    other = client.post("/projects", json={"name": "Other"}, headers=auth(owner)).json()
    foreign = make_review(target=other)
    assert correct(foreign).status_code == 404
    assert current(db, foreign).final_label == NEG  # untouched


def test_owner_and_analyst_may_correct_the_others_may_not(correct, make_review, member, db):
    review = make_review(label=NEG)
    assert correct(review, "positive").status_code == 200
    assert correct(review, "neutral", user=member("analyst@x.io", "analyst")).status_code == 200
    assert correct(review, "positive", user=member("pm@x.io", "product_manager")).status_code == 403
    assert correct(review, "positive", user=member("viewer@x.io", "viewer")).status_code == 403
    assert current(db, review).final_label == NEU


def test_a_stranger_gets_404(correct, make_review, make_user):
    assert correct(make_review(), user=make_user("stranger@x.io")).status_code == 404


def test_archived_projects_cannot_be_changed(client, owner, auth, project, correct, make_review, db):
    review = make_review(label=NEG)
    assert client.delete(f"/projects/{project['id']}", headers=auth(owner)).status_code == 204
    assert correct(review).status_code == 409
    assert current(db, review).final_label == NEG


def test_without_a_token_it_is_401(client, project, make_review):
    review = make_review()
    assert client.put(f"/projects/{project['id']}/reviews/{review}/sentiment", json={"label": "positive"}).status_code == 401
