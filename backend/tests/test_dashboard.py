"""Stories #18 and #19: sentiment distribution and feedback trends on the project dashboard."""
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import select

from app.models import Review, ReviewSentiment, SentimentLabel


@pytest.fixture
def owner(make_user):
    return make_user("owner@x.io")


@pytest.fixture
def project(client, owner, auth):
    r = client.post("/projects", json={"name": "App"}, headers=auth(owner))
    assert r.status_code == 201
    return r.json()


@pytest.fixture
def base(project):
    return f"/projects/{project['id']}/dashboard"


@pytest.fixture
def get(client, owner, auth, base):
    def _get(path, user=None, **params):
        return client.get(f"{base}/{path}", params=params, headers=auth(user or owner))

    return _get


@pytest.fixture
def add(client, owner, auth, project, db):
    """Adds a review; `label` gives it a final sentiment directly, as if an analysis had run."""
    counter = iter(range(10_000))

    def _add(label=None, *, day=None, rating=None, category_id=None, corrected_from=None, target=None):
        r = client.post(
            f"/projects/{(target or project)['id']}/reviews",
            json={
                "content": f"review {next(counter)}",
                "rating": rating,
                "reviewed_at": f"{day}T12:00:00Z" if day else None,
                "category_id": category_id,
            },
            headers=auth(owner),
        )
        assert r.status_code == 201
        if label:
            db.add(ReviewSentiment(
                review_id=r.json()["id"], predicted_label=SentimentLabel(corrected_from or label), confidence=0.9,
                final_label=SentimentLabel(label), is_corrected=corrected_from is not None,
            ))
            db.commit()
        return r.json()["id"]

    return _add


@pytest.fixture
def member(client, make_user, auth, owner, project):
    def _member(role):
        user = make_user(f"{role}@x.io")
        r = client.post(f"/projects/{project['id']}/invitations", json={"email": user.email, "role": role},
                        headers=auth(owner))
        assert client.post(f"/invitations/{r.json()['id']}/accept", headers=auth(user)).status_code == 200
        return user

    return _member


# Sentiment distribution (#18) --------------------------------------------------------------

def test_distribution_counts_each_label_and_shares_of_the_analyzed(add, get):
    for label in ["positive"] * 3 + ["neutral"] + ["negative"] * 2:
        add(label, rating=4)
    add(None, rating=1)  # not analyzed yet
    body = get("sentiment").json()
    assert body["counts"] == {"positive": 3, "neutral": 1, "negative": 2}
    assert (body["total"], body["analyzed"], body["unanalyzed"]) == (7, 6, 1)
    assert body["percentages"] == {"positive": 50.0, "neutral": 16.7, "negative": 33.3}
    assert body["average_rating"] == round((6 * 4 + 1) / 7, 2)


def test_distribution_uses_the_corrected_label(add, get):
    add("negative", corrected_from="positive")
    assert get("sentiment").json()["counts"] == {"positive": 0, "neutral": 0, "negative": 1}


def test_empty_project_has_zero_counts(get):
    body = get("sentiment").json()
    assert body["total"] == 0 and body["counts"] == {"positive": 0, "neutral": 0, "negative": 0}
    assert body["percentages"] == {"positive": 0.0, "neutral": 0.0, "negative": 0.0}
    assert body["average_rating"] is None


def test_distribution_filters_by_date_range_inclusive(add, get):
    add("positive", day="2026-11-01")
    add("negative", day="2026-11-15")
    add("neutral", day="2026-11-30")
    body = get("sentiment", date_from="2026-11-01", date_to="2026-11-15").json()
    assert body["counts"] == {"positive": 1, "neutral": 0, "negative": 1}
    assert get("sentiment", date_from="2026-11-16").json()["counts"]["neutral"] == 1
    assert get("sentiment", date_to="2026-10-31").json()["total"] == 0


def test_review_without_a_date_counts_on_the_day_it_was_added(add, get, db):
    review_id = add("positive")
    db.get(Review, review_id).created_at = datetime(2026, 3, 4, 23, 30, tzinfo=UTC)
    db.commit()
    assert get("sentiment", date_from="2026-03-04", date_to="2026-03-04").json()["total"] == 1
    assert get("sentiment", date_from="2026-03-05").json()["total"] == 0


def test_distribution_filters_by_category(client, owner, auth, project, add, get):
    cat = client.post(f"/projects/{project['id']}/categories", json={"name": "Billing"}, headers=auth(owner)).json()
    add("negative", category_id=cat["id"])
    add("positive")
    assert get("sentiment", category_id=cat["id"]).json()["counts"] == {"positive": 0, "neutral": 0, "negative": 1}


def test_category_of_another_project_is_rejected(client, owner, auth, get):
    other = client.post("/projects", json={"name": "Other"}, headers=auth(owner)).json()
    cat = client.post(f"/projects/{other['id']}/categories", json={"name": "X"}, headers=auth(owner)).json()
    assert get("sentiment", category_id=cat["id"]).status_code == 422
    assert get("sentiment", category_id=9999).status_code == 422


def test_distribution_filters_by_source(client, owner, auth, project, add, get):
    add("positive")
    csv = "content\nimported one\nimported two\n"
    r = client.post(f"/projects/{project['id']}/imports", files={"file": ("r.csv", csv.encode(), "text/csv")},
                    headers=auth(owner))
    assert r.status_code == 201
    assert get("sentiment", source="csv").json()["total"] == 2
    assert get("sentiment", source="manual").json()["total"] == 1
    assert get("sentiment", source="carrier-pigeon").status_code == 422


def test_reversed_date_range_is_rejected(get):
    r = get("sentiment", date_from="2026-12-01", date_to="2026-11-01")
    assert r.status_code == 422 and "start date" in r.json()["detail"]


def test_only_the_projects_own_reviews_are_counted(client, owner, auth, add, get):
    other = client.post("/projects", json={"name": "Other"}, headers=auth(owner)).json()
    add("positive", target=other)
    add("negative")
    assert get("sentiment").json()["counts"] == {"positive": 0, "neutral": 0, "negative": 1}


def test_every_member_can_read_the_dashboard(add, get, member):
    add("positive")
    for role in ("viewer", "product_manager", "analyst"):
        user = member(role)
        assert get("sentiment", user).status_code == 200
        assert get("trends", user).status_code == 200


def test_non_member_cannot_read_the_dashboard(make_user, get):
    stranger = make_user("stranger@x.io")
    assert get("sentiment", stranger).status_code == 404
    assert get("trends", stranger).status_code == 404


def test_archived_project_can_still_be_read(client, owner, auth, project, add, get):
    add("positive")
    assert client.delete(f"/projects/{project['id']}", headers=auth(owner)).status_code == 204
    assert get("sentiment").json()["total"] == 1


# Trends over time (#19) --------------------------------------------------------------------

def test_daily_trend_includes_days_without_reviews(add, get):
    add("positive", day="2026-11-01", rating=5)
    add("negative", day="2026-11-01", rating=1)
    add("neutral", day="2026-11-04", rating=3)
    body = get("trends", period="day").json()
    assert body["period"] == "day" and (body["date_from"], body["date_to"]) == ("2026-11-01", "2026-11-04")
    assert [b["start"] for b in body["buckets"]] == ["2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04"]
    first, gap, _, last = body["buckets"]
    assert first["counts"] == {"positive": 1, "neutral": 0, "negative": 1} and first["average_rating"] == 3.0
    assert gap["total"] == 0 and gap["counts"] == {"positive": 0, "neutral": 0, "negative": 0}
    assert gap["average_rating"] is None
    assert last["counts"]["neutral"] == 1


def test_weekly_trend_groups_by_monday(add, get):
    add("positive", day="2026-11-02")  # Monday
    add("negative", day="2026-11-08")  # Sunday, same week
    add("neutral", day="2026-11-09")  # next Monday
    body = get("trends").json()  # week is the default
    assert body["period"] == "week"
    assert [(b["start"], b["total"]) for b in body["buckets"]] == [("2026-11-02", 2), ("2026-11-09", 1)]


def test_trend_range_follows_the_requested_dates(add, get):
    add("positive", day="2026-11-03")
    body = get("trends", period="day", date_from="2026-11-01", date_to="2026-11-05").json()
    assert len(body["buckets"]) == 5
    assert [b["total"] for b in body["buckets"]] == [0, 0, 1, 0, 0]


def test_requested_range_without_reviews_is_all_zero(get):
    body = get("trends", period="week", date_from="2026-11-02", date_to="2026-11-22").json()
    assert [b["start"] for b in body["buckets"]] == ["2026-11-02", "2026-11-09", "2026-11-16"]
    assert all(b["total"] == 0 for b in body["buckets"])


def test_trend_of_a_project_without_reviews_is_empty(get):
    body = get("trends").json()
    assert body["buckets"] == [] and body["date_from"] is None


def test_trend_counts_unanalyzed_reviews_separately(add, get):
    add(None, day="2026-11-01")
    add("positive", day="2026-11-01")
    bucket = get("trends", period="day").json()["buckets"][0]
    assert (bucket["total"], bucket["analyzed"], bucket["unanalyzed"]) == (2, 1, 1)


def test_trend_applies_the_same_filters(client, owner, auth, project, add, get):
    cat = client.post(f"/projects/{project['id']}/categories", json={"name": "UI"}, headers=auth(owner)).json()
    add("negative", day="2026-11-01", category_id=cat["id"])
    add("positive", day="2026-11-01")
    bucket = get("trends", period="day", category_id=cat["id"]).json()["buckets"][0]
    assert bucket["counts"] == {"positive": 0, "neutral": 0, "negative": 1}


def test_too_long_a_range_is_rejected(get):
    r = get("trends", period="day", date_from="2025-01-01", date_to="2026-12-31")
    assert r.status_code == 422 and "shorter range" in r.json()["detail"]
    assert get("trends", period="week", date_from="2025-01-01", date_to="2026-12-31").status_code == 200


def test_unknown_period_is_rejected(get):
    assert get("trends", period="month").status_code == 422
