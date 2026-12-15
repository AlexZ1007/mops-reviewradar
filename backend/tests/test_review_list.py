"""Browse, search and filter the reviews of a project, and export the result as CSV."""
import csv
import io
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from app.models import AuditLog, Review, ReviewSentiment, ReviewSource, SentimentLabel
from app.reviews import service as review_service
from app.reviews.hashing import content_hash


@pytest.fixture
def owner(make_user):
    return make_user("owner@x.io")


@pytest.fixture
def project(client, owner, auth):
    r = client.post("/projects", json={"name": "App"}, headers=auth(owner))
    assert r.status_code == 201
    return r.json()


@pytest.fixture
def url(project):
    return f"/projects/{project['id']}/reviews"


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
def seed(db, project):
    """Inserts a review (and optionally its sentiment) directly, so each test controls every field."""

    def _seed(
        content, *, rating=None, author=None, source=ReviewSource.manual, category_id=None, reviewed_at=None,
        label=None, predicted=None, confidence=0.9, corrected=False, target=None,
    ):
        review = Review(
            project_id=(target or project)["id"], source=source, content=content, content_hash=content_hash(content),
            rating=rating, author=author, category_id=category_id, reviewed_at=reviewed_at,
        )
        db.add(review)
        db.flush()
        if label is not None:
            db.add(
                ReviewSentiment(
                    review_id=review.id, predicted_label=predicted or label, confidence=confidence,
                    final_label=label, is_corrected=corrected,
                )
            )
        db.commit()
        return review.id

    return _seed


@pytest.fixture
def get(client, owner, auth, url):
    def _get(query="", user=None):
        return client.get(f"{url}{'?' + query if query else ''}", headers=auth(user or owner))

    return _get


def ids(response):
    assert response.status_code == 200, response.text
    return [r["id"] for r in response.json()]


def day(year, month, d):
    return datetime(year, month, d, 12, 0, tzinfo=UTC)


# Browse (pagination) ---------------------------------------------------------------------

def test_total_is_in_a_header_and_ignores_the_page(get, seed):
    made = [seed(f"review {n}") for n in range(5)]
    r = get("limit=2")
    assert [x["id"] for x in r.json()] == [made[4], made[3]]  # newest first
    assert r.headers["X-Total-Count"] == "5"


def test_pages_follow_each_other_without_gaps(get, seed):
    made = [seed(f"review {n}") for n in range(5)]
    pages = [ids(get(f"limit=2&offset={offset}")) for offset in (0, 2, 4)]
    assert pages == [[made[4], made[3]], [made[2], made[1]], [made[0]]]
    assert get("limit=2&offset=6").headers["X-Total-Count"] == "5"
    assert ids(get("limit=2&offset=6")) == []


def test_empty_project_has_total_zero(get):
    r = get()
    assert r.json() == [] and r.headers["X-Total-Count"] == "0"


@pytest.mark.parametrize("query", ["limit=0", "limit=201", "offset=-1", "limit=abc"])
def test_bad_page_values_are_rejected(get, query):
    assert get(query).status_code == 422


def test_reviews_of_other_projects_are_never_listed_or_counted(client, owner, auth, get, seed):
    other = client.post("/projects", json={"name": "Other"}, headers=auth(owner)).json()
    mine = seed("mine")
    seed("theirs", target=other)
    r = get()
    assert ids(r) == [mine] and r.headers["X-Total-Count"] == "1"


def test_every_member_can_browse_and_strangers_cannot(get, seed, member, make_user):
    seed("hello")
    for role in ("owner", "analyst", "product_manager", "viewer"):
        user = member(f"{role}@x.io", role) if role != "owner" else None
        assert get(user=user).status_code == 200
    assert get(user=make_user("stranger@x.io")).status_code == 404


# Search ----------------------------------------------------------------------------------

def test_search_matches_content_ignoring_case(get, seed):
    a, _ = seed("The Checkout is SLOW"), seed("Great design")
    assert ids(get("q=checkout")) == [a]


def test_search_also_matches_the_author(get, seed):
    a = seed("fine", author="Maria Popescu")
    seed("fine too", author="Ion")
    assert ids(get("q=popescu")) == [a]


def test_search_keeps_diacritics_exact(get, seed):
    a = seed("Aplicația este foarte bună")
    seed("Aplicatia este foarte buna")
    assert ids(get("q=bună")) == [a]


def test_search_treats_percent_and_underscore_as_plain_characters(get, seed):
    a = seed("Got 50% off")
    seed("Got 50 percent off")
    b = seed("snake_case names")
    seed("snakeXcase names")
    assert ids(get("q=50%25")) == [a]
    assert ids(get("q=e_c")) == [b]


def test_search_ignores_surrounding_spaces_and_blank_search(get, seed):
    a = seed("find me")
    b = seed("other")
    assert ids(get("q=%20%20find%20")) == [a]
    assert set(ids(get("q=%20%20"))) == {a, b}


def test_search_with_no_match_gives_an_empty_page_and_total_zero(get, seed):
    seed("hello")
    r = get("q=zzz")
    assert r.json() == [] and r.headers["X-Total-Count"] == "0"


def test_search_text_is_limited(get):
    assert get("q=" + "x" * 201).status_code == 422
    assert get("q=" + "x" * 200).status_code == 200


# Filters ---------------------------------------------------------------------------------

def test_filter_by_rating_range(get, seed):
    r1, r3, r5, none = seed("a", rating=1), seed("b", rating=3), seed("c", rating=5), seed("d")
    assert set(ids(get("rating_min=3"))) == {r3, r5}
    assert set(ids(get("rating_max=3"))) == {r1, r3}
    assert ids(get("rating_min=3&rating_max=3")) == [r3]
    assert none not in ids(get("rating_min=1")) + ids(get("rating_max=5"))  # unrated reviews have no rating to match


def test_rating_range_must_make_sense(get):
    assert get("rating_min=4&rating_max=2").status_code == 422
    assert get("rating_min=0").status_code == 422
    assert get("rating_max=6").status_code == 422


def test_filter_by_source(get, seed):
    manual = seed("typed")
    csv_one = seed("imported", source=ReviewSource.csv)
    assert ids(get("source=csv")) == [csv_one]
    assert ids(get("source=manual")) == [manual]
    assert get("source=email").status_code == 422


def test_filter_by_category(client, owner, auth, project, get, seed):
    billing = client.post(f"/projects/{project['id']}/categories", json={"name": "Billing"}, headers=auth(owner)).json()
    a = seed("charged twice", category_id=billing["id"])
    seed("no category")
    assert ids(get(f"category_id={billing['id']}")) == [a]
    assert ids(get("category_id=999999")) == []  # a category of nobody's: nothing matches, and nothing leaks


def test_filter_by_sentiment_uses_the_final_label(get, seed):
    pos = seed("good", label=SentimentLabel.positive)
    flipped = seed("bad but corrected", label=SentimentLabel.positive, predicted=SentimentLabel.negative, corrected=True)
    seed("bad", label=SentimentLabel.negative)
    seed("not analyzed")
    assert set(ids(get("sentiment=positive"))) == {pos, flipped}


def test_filter_by_corrected(get, seed):
    corrected = seed("a", label=SentimentLabel.positive, predicted=SentimentLabel.negative, corrected=True)
    plain = seed("b", label=SentimentLabel.neutral)
    unanalyzed = seed("c")
    assert ids(get("corrected=true")) == [corrected]
    assert set(ids(get("corrected=false"))) == {plain, unanalyzed}  # "not corrected" includes unanalyzed reviews


def test_filter_by_date_is_inclusive_at_both_ends(get, seed):
    before, first, middle, last, after = (
        seed("w", reviewed_at=day(2026, 10, 31)),
        seed("x", reviewed_at=day(2026, 11, 1)),
        seed("y", reviewed_at=day(2026, 11, 15)),
        seed("z", reviewed_at=datetime(2026, 11, 30, 23, 59, tzinfo=UTC)),
        seed("v", reviewed_at=day(2026, 12, 1)),
    )
    assert set(ids(get("date_from=2026-11-01&date_to=2026-11-30"))) == {first, middle, last}
    assert set(ids(get("date_from=2026-11-15"))) == {middle, last, after}
    assert set(ids(get("date_to=2026-11-01"))) == {before, first}


def test_reviews_without_a_date_do_not_match_a_date_filter(get, seed):
    seed("undated")
    assert ids(get("date_from=2020-01-01")) == []
    assert ids(get("date_to=2099-01-01")) == []


def test_date_range_must_make_sense(get):
    assert get("date_from=2026-12-01&date_to=2026-11-01").status_code == 422
    assert get("date_from=yesterday").status_code == 422


def test_filters_combine_with_and_and_the_total_follows(get, seed):
    hit = seed("Slow checkout", rating=1, label=SentimentLabel.negative, source=ReviewSource.csv)
    seed("Slow checkout again", rating=5, label=SentimentLabel.negative, source=ReviewSource.csv)
    seed("Slow login", rating=1, label=SentimentLabel.negative, source=ReviewSource.csv)
    seed("Slow checkout typed", rating=1, label=SentimentLabel.negative)
    r = get("q=checkout&rating_max=2&sentiment=negative&source=csv")
    assert ids(r) == [hit] and r.headers["X-Total-Count"] == "1"


def test_total_counts_all_matches_even_when_the_page_is_smaller(get, seed):
    for n in range(4):
        seed(f"slow {n}")
    seed("fast")
    r = get("q=slow&limit=3")
    assert len(r.json()) == 3 and r.headers["X-Total-Count"] == "4"


# Sorting ---------------------------------------------------------------------------------

def test_sort_oldest_first(get, seed):
    a, b, c = seed("a"), seed("b"), seed("c")
    assert ids(get("sort=oldest")) == [a, b, c]
    assert ids(get("sort=newest")) == [c, b, a]


def test_sort_by_rating_puts_unrated_last_either_way(get, seed):
    low, high, mid, none = seed("l", rating=1), seed("h", rating=5), seed("m", rating=3), seed("n")
    assert ids(get("sort=rating_high")) == [high, mid, low, none]
    assert ids(get("sort=rating_low")) == [low, mid, high, none]


def test_equal_ratings_are_ordered_newest_first_so_pages_are_stable(get, seed):
    a, b, c = seed("a", rating=4), seed("b", rating=4), seed("c", rating=4)
    assert ids(get("sort=rating_high")) == [c, b, a]
    assert ids(get("sort=rating_high&limit=1&offset=1")) == [b]


def test_unknown_sort_is_rejected(get):
    assert get("sort=random").status_code == 422


# Export ----------------------------------------------------------------------------------

@pytest.fixture
def export(client, owner, auth, url):
    def _export(query="", user=None):
        return client.get(f"{url}/export.csv{'?' + query if query else ''}", headers=auth(user or owner))

    return _export


def rows_of(response):
    assert response.status_code == 200, response.text
    text = response.content.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text)))


HEADER = [
    "id", "reviewed_at", "rating", "author", "source", "category", "sentiment", "predicted_sentiment",
    "confidence", "corrected", "content",
]


def test_export_is_a_csv_file_excel_can_open(export, seed):
    seed("hello")
    r = export()
    assert r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"] and ".csv" in r.headers["content-disposition"]
    assert r.content.startswith(b"\xef\xbb\xbf")  # the BOM lets Excel read the text as UTF-8


def test_export_has_a_header_and_one_row_per_review(export, client, owner, auth, project, seed):
    billing = client.post(f"/projects/{project['id']}/categories", json={"name": "Billing"}, headers=auth(owner)).json()
    first = seed(
        "Charged twice, again", rating=2, author="Maria", source=ReviewSource.csv, category_id=billing["id"],
        reviewed_at=day(2026, 11, 3), label=SentimentLabel.negative, confidence=0.87,
    )
    second = seed("Plain", label=SentimentLabel.positive, predicted=SentimentLabel.neutral, corrected=True)
    third = seed("Not analyzed yet")
    rows = rows_of(export("sort=oldest"))
    assert rows[0] == HEADER
    assert rows[1] == [str(first), "2026-11-03", "2", "Maria", "csv", "Billing", "negative", "negative", "0.87", "no",
                       "Charged twice, again"]
    assert rows[2] == [str(second), "", "", "", "manual", "", "positive", "neutral", "0.9", "yes", "Plain"]
    assert rows[3] == [str(third), "", "", "", "manual", "", "", "", "", "no", "Not analyzed yet"]
    assert len(rows) == 4


def test_export_follows_the_filters_and_the_sort_but_not_the_page(export, seed):
    for n in range(3):
        seed(f"slow {n}", label=SentimentLabel.negative)
    seed("fast", label=SentimentLabel.positive)
    rows = rows_of(export("sentiment=negative&sort=oldest&limit=1&offset=1"))
    assert [r[-1] for r in rows[1:]] == ["slow 0", "slow 1", "slow 2"]


def test_export_with_no_matches_is_just_the_header(export, seed):
    seed("hello")
    assert rows_of(export("q=zzz")) == [HEADER]


def test_export_keeps_commas_quotes_and_line_breaks_inside_a_cell(export, seed):
    text = 'He said "no", then\nleft'
    seed(text)
    assert rows_of(export())[1][-1] == text


@pytest.mark.parametrize("start", ["=", "+", "-", "@"])
def test_export_defuses_spreadsheet_formulas(export, seed, start):
    seed(f"{start}1+1 in content", author=f"{start}cmd()")
    row = rows_of(export())[1]
    assert row[3] == f"'{start}cmd()"
    assert row[-1] == f"'{start}1+1 in content"


def test_export_allowed_for_owner_analyst_and_product_manager_only(export, seed, member):
    seed("hello")
    assert export().status_code == 200
    assert export(user=member("analyst@x.io", "analyst")).status_code == 200
    assert export(user=member("pm@x.io", "product_manager")).status_code == 200
    assert export(user=member("viewer@x.io", "viewer")).status_code == 403


def test_export_by_a_stranger_gives_404(export, make_user):
    assert export(user=make_user("stranger@x.io")).status_code == 404


def test_export_still_works_on_an_archived_project(client, owner, auth, project, export, seed):
    seed("hello")
    assert client.delete(f"/projects/{project['id']}", headers=auth(owner)).status_code == 204
    assert len(rows_of(export())) == 2


def test_export_never_includes_other_projects(client, owner, auth, export, seed):
    other = client.post("/projects", json={"name": "Other"}, headers=auth(owner)).json()
    seed("mine")
    seed("theirs", target=other)
    assert [r[-1] for r in rows_of(export())[1:]] == ["mine"]


def test_export_refuses_a_huge_result_and_asks_for_filters(export, seed, monkeypatch):
    monkeypatch.setattr(review_service, "MAX_EXPORT_ROWS", 2)
    for n in range(3):
        seed(f"review {n}")
    r = export()
    assert r.status_code == 422 and "narrow" in r.json()["detail"].lower()
    assert len(rows_of(export("q=review 0"))) == 2  # a narrower search fits


def test_export_is_audited(export, db, project, seed):
    seed("a")
    seed("b")
    export("q=a")
    db.expire_all()
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "reviews.exported")).one()
    assert entry.project_id == project["id"]
    assert entry.details["count"] == 1
