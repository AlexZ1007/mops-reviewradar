"""Reviews of a project: import a CSV file, add a review by hand, browse, search and filter them, fix a sentiment
label, export the result, and see past analyses and imports."""
from datetime import date
from html import escape
from urllib.parse import urlencode

import streamlit as st

import api_client
import ui

WRITERS = ("owner", "analyst")  # same roles as the API's `reviews.write` permission
ANALYZERS = ("owner", "analyst")  # same roles as the API's `analysis.run` permission
CORRECTORS = ("owner", "analyst")  # same roles as the API's `sentiments.correct` permission
EXPORTERS = ("owner", "analyst", "product_manager")  # same roles as the API's `results.export` permission
PAGE_SIZE = 20
EXPORT_LIMIT = 50_000  # the API refuses to export more than this at once
SENTIMENTS = [None, "positive", "neutral", "negative"]
SOURCES = [None, "csv", "manual"]
SOURCE_LABELS = {"csv": "From a CSV file", "manual": "Added by hand"}
SORTS = {
    "newest": "Newest first", "oldest": "Oldest first",
    "rating_high": "Highest rating first", "rating_low": "Lowest rating first",
}
ACTIVE_JOB = ("queued", "running")
JOB_LABELS = {"queued": "Queued", "running": "Running", "completed": "Completed", "failed": "Failed"}
RATINGS = [None, 5, 4, 3, 2, 1]
EXAMPLE_CSV = 'content,rating,author,date,external_id\n"Great app, very easy to use!",5,Maria,2026-11-01,r-1\n'

ui.page("Reviews")
ui.top_bar("projects")


def filter_params() -> dict:
    """The filters the person has chosen, as API parameters. Unused filters are left out."""
    s = st.session_state
    params = {}
    if (s.get("flt_q") or "").strip():
        params["q"] = s["flt_q"].strip()
    if s.get("sentiment_filter"):
        params["sentiment"] = s["sentiment_filter"]
    if s.get("flt_source"):
        params["source"] = s["flt_source"]
    if s.get("flt_category"):
        params["category_id"] = s["flt_category"]
    if s.get("flt_corrected"):
        params["corrected"] = "true"
    low, high = s.get("flt_rating", (1, 5))
    if (low, high) != (1, 5):  # the full range means "any rating", unrated reviews included
        params["rating_min"], params["rating_max"] = low, high
    if s.get("flt_from"):
        params["date_from"] = s["flt_from"].isoformat()
    if s.get("flt_to"):
        params["date_to"] = s["flt_to"].isoformat()
    return params


def filter_query() -> str:
    """Filters and sort order as a query string (without the page)."""
    return urlencode({**filter_params(), "sort": st.session_state.get("flt_sort", "newest")})


def first_page() -> None:
    st.session_state.page = 1  # a new search or filter starts from the first page


def go_to_page(number: int) -> None:
    st.session_state.page = number


def clear_filters() -> None:
    for key in ("flt_q", "sentiment_filter", "flt_source", "flt_category", "flt_corrected", "flt_rating", "flt_from", "flt_to"):
        st.session_state.pop(key, None)  # a widget without a stored value is drawn with its default
    st.session_state.page = 1

project_id = st.session_state.get("project_id")
if project_id is None:
    st.html("<div class='rr-empty'><div class='rr-title'>No project selected</div>"
            "<div class='rr-sub'>Choose a project from your list.</div></div>")
    st.page_link("pages/1_Projects.py", label="Go to projects", icon=":material/arrow_back:")
    st.stop()

try:
    project = api_client.get(f"/projects/{project_id}")
    page = max(int(st.session_state.get("page", 1)), 1)
    query = filter_query()
    reviews, total = api_client.get_page(
        f"/projects/{project_id}/reviews?{query}&limit={PAGE_SIZE}&offset={(page - 1) * PAGE_SIZE}"
    )
    jobs = api_client.get(f"/projects/{project_id}/analyses?limit=10")
    imports = api_client.get(f"/projects/{project_id}/imports")
    categories = api_client.get(f"/projects/{project_id}/categories")
except api_client.ApiError as e:
    st.error(e.detail)
    st.page_link("pages/1_Projects.py", label="Back to projects", icon=":material/arrow_back:")
    st.stop()

archived = project["archived_at"] is not None
can_write = project["my_role"] in WRITERS and not archived
can_analyze = project["my_role"] in ANALYZERS and not archived
category_names = {c["id"]: c["name"] for c in categories}

# Clear the "Add review" form after a review was added (widget values can only be set before they are drawn).
if st.session_state.pop("reset_review_form", False):
    st.session_state.review_content = ""
    st.session_state.review_author = ""
    st.session_state.review_rating = None
    st.session_state.review_date = None
    st.session_state.review_category = None


def rating_text(rating: int) -> str:
    return "★" * rating + "☆" * (5 - rating)


def sentiment_badge(sentiment: dict | None) -> str:
    if sentiment is None:
        return "<span class='rr-muted' title='Not analyzed yet'>—</span>"
    label = sentiment["label"]
    tip = f"{int(round(sentiment['confidence'] * 100))}% confident"
    if sentiment["is_corrected"]:
        tip += f" · corrected from {sentiment['predicted_label']}"
    return ui.badge(label.title(), label, tip)


def job_summary(job: dict) -> str:
    parts = [f"{job['processed_items']} / {job['total_items']} reviews"]
    if job["failed_items"]:
        parts.append(f"<b style='color:var(--pencil)'>{job['failed_items']}</b> could not be classified")
    parts.append(f"model {escape(job['model_name'])}")
    parts.append(ui.ago(job["created_at"]))
    return " · ".join(parts)


def start_analysis(reanalyze: bool) -> None:
    try:
        api_client.post(f"/projects/{project_id}/analyses", {"type": "sentiment", "reanalyze": reanalyze})
    except api_client.ApiError as e:
        st.session_state.analysis_error = e.detail  # e.g. "No reviews to analyze"
    else:
        st.session_state.analysis_error = None


def analysis_panel() -> None:
    """Latest job with progress; while it runs this block refreshes itself every 2 seconds."""
    try:
        recent = api_client.get(f"/projects/{project_id}/analyses?limit=1")
    except api_client.ApiError as e:
        st.error(e.detail)
        return
    latest = recent[0] if recent else None
    active = latest is not None and latest["status"] in ACTIVE_JOB
    if st.session_state.get("analysis_was_active") and not active:
        st.session_state.analysis_was_active = False
        st.rerun()  # the job just finished: reload the page so the review labels show up
    st.session_state.analysis_was_active = active

    st.html("<div class='rr-title'>Sentiment analysis</div>")
    if latest is None:
        st.html("<div class='rr-sub'>Not run yet. Reviews are classified as positive, neutral or negative.</div>")
    else:
        st.html(
            f"<div class='rr-sub'>{ui.badge(JOB_LABELS[latest['status']], latest['status'])} "
            f"{job_summary(latest)}</div>"
        )
        if active:
            total = max(latest["total_items"], 1)
            st.progress(min(latest["processed_items"] / total, 1.0), text=f"{latest['processed_items']} of {latest['total_items']}")
        if latest["status"] == "failed" and latest["error_message"]:
            st.error(latest["error_message"])
    if can_analyze:
        again = st.checkbox("Re-analyze all reviews", key="reanalyze", disabled=active,
                            help="Also classify reviews that already have a label. Corrected labels are kept.")
        if st.button("Run sentiment analysis", type="primary", icon=":material/play_arrow:", disabled=active):
            start_analysis(again)
            st.rerun()
    if error := st.session_state.pop("analysis_error", None):  # shown once, then cleared
        st.warning(error)


def problems_table(errors: list[dict]) -> None:
    st.dataframe(
        [{"Row": e["row_number"], "Column": e["field"] or "", "Problem": e["message"]} for e in errors],
        hide_index=True, width="stretch",
    )


def result_summary(result: dict) -> str:
    parts = [f"<b>{result['imported_rows']}</b> imported"]
    if result["duplicate_rows"]:
        parts.append(f"<b>{result['duplicate_rows']}</b> skipped as duplicates")
    if result["invalid_rows"]:
        parts.append(f"<b style='color:var(--pencil)'>{result['invalid_rows']}</b> with problems")
    return " · ".join(parts)


@st.dialog("Rows that could not be imported", width="large")
def problems_dialog(import_id: int) -> None:
    try:
        detail = api_client.get(f"/projects/{project_id}/imports/{import_id}")
    except api_client.ApiError as e:
        st.error(e.detail)
        return
    problems_table(detail["errors"])
    try:
        report = api_client.download(f"/projects/{project_id}/imports/{import_id}/errors.csv")
    except api_client.ApiError as e:
        st.error(e.detail)
    else:
        st.download_button(
            "Download as CSV", report, f"import-{import_id}-problems.csv", "text/csv", icon=":material/download:",
        )
    if detail["invalid_rows"] > len({e["row_number"] for e in detail["errors"]}):
        st.caption("Only the first problems are listed. Fix these and import the file again to see the rest.")


@st.dialog("Rows skipped as duplicates", width="large")
def duplicates_dialog(rows: list[dict], total: int) -> None:
    def where(d: dict) -> str:
        if d["of_review_id"] is not None:
            return f"Already in the project (review #{d['of_review_id']})"
        return f"Same as row {d['of_row']} of this file"

    st.dataframe(
        [{"Row": d["row_number"], "Review": d["content"], "Why": where(d)} for d in rows],
        hide_index=True, width="stretch",
    )
    if total > len(rows):
        st.caption(f"Only the first {len(rows)} of {total} are listed.")


@st.dialog("Change the sentiment")
def correct_dialog(review: dict) -> None:
    current = review["sentiment"]
    st.html(
        f"<div class='rr-line' style='display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;"
        f"overflow:hidden;white-space:pre-wrap'>{escape(review['content'])}</div>"
        f"<div class='rr-sub'>The model said <b>{current['predicted_label']}</b> "
        f"({int(round(current['confidence'] * 100))}% confident)</div>"
    )
    label = st.radio(
        "Sentiment", SENTIMENTS[1:], index=SENTIMENTS[1:].index(current["label"]), horizontal=True,
        format_func=str.title,
    )
    reason = st.text_input("Why? (optional)", max_chars=500, placeholder="For example: sarcasm, the model missed it")
    if st.button("Save", type="primary", disabled=label == current["label"], width="stretch"):
        try:
            api_client.put(
                f"/projects/{project_id}/reviews/{review['id']}/sentiment",
                {"label": label, "reason": reason.strip() or None},
            )
        except api_client.ApiError as e:
            st.error(e.detail)  # e.g. someone else already changed it
        else:
            st.session_state.flash = "Sentiment updated"
            st.rerun()


def filter_bar() -> None:
    """Search, filters and sort order. Changing any of them goes back to the first page."""
    search, order = st.columns([3, 1.4], vertical_alignment="bottom")
    search.text_input(
        "Search", key="flt_q", placeholder="Search the text or the author", icon=":material/search:",
        max_chars=200, on_change=first_page, label_visibility="collapsed",
    )
    order.selectbox(
        "Sort", list(SORTS), key="flt_sort", format_func=SORTS.get, on_change=first_page, label_visibility="collapsed",
    )
    a, b, c = st.columns(3)
    a.selectbox(
        "Sentiment", SENTIMENTS, key="sentiment_filter", on_change=first_page,
        format_func=lambda v: "All sentiments" if v is None else v.title(), label_visibility="collapsed",
    )
    b.selectbox(
        "Source", SOURCES, key="flt_source", on_change=first_page,
        format_func=lambda v: "All sources" if v is None else SOURCE_LABELS[v], label_visibility="collapsed",
    )
    c.selectbox(
        "Category", [None, *category_names], key="flt_category", on_change=first_page,
        format_func=lambda v: "All categories" if v is None else category_names[v], label_visibility="collapsed",
    )
    with st.expander("More filters", icon=":material/tune:"):
        st.slider("Rating", 1, 5, (1, 5), key="flt_rating", on_change=first_page,
                  help="Moving the range hides reviews that have no rating.")
        d, e = st.columns(2)
        d.date_input("Written from", value=None, key="flt_from", on_change=first_page)
        e.date_input("Written until", value=None, key="flt_to", on_change=first_page)
        st.checkbox("Only labels corrected by a person", key="flt_corrected", on_change=first_page)
    if filter_params():
        st.button("Clear filters", type="tertiary", icon=":material/close:", on_click=clear_filters)


def pager() -> None:
    """"21–40 of 87", with Previous and Next."""
    if not total:
        return
    pages = max(-(-total // PAGE_SIZE), 1)
    if pages == 1:
        st.caption(f"{total} review{'s' if total != 1 else ''}")
        return
    first, last_shown = (page - 1) * PAGE_SIZE + 1, min(page * PAGE_SIZE, total)
    info, prev, nxt = st.columns([4, 1, 1], vertical_alignment="center")
    info.caption(f"{first}–{last_shown} of {total} reviews · page {page} of {pages}")
    prev.button("Previous", key=f"prev_{page}", disabled=page <= 1, on_click=go_to_page, args=(page - 1,),
                type="tertiary", icon=":material/chevron_left:", width="stretch")
    nxt.button("Next", key=f"next_{page}", disabled=page >= pages, on_click=go_to_page, args=(page + 1,),
               type="tertiary", icon=":material/chevron_right:", icon_position="right", width="stretch")


def add_review_form() -> None:
    """Only the text is required."""
    with st.form("add_review", border=False):
        content = st.text_area(
            "Review", key="review_content", height=140, max_chars=10_000, placeholder="What did the customer say?"
        )
        rating = st.selectbox(
            "Rating", RATINGS, key="review_rating", format_func=lambda r: "No rating" if r is None else f"{r} / 5"
        )
        author = st.text_input("Author", key="review_author", max_chars=120, placeholder="Optional")
        written = st.date_input("Date of the review", value=None, key="review_date", max_value=date.today())
        category_id = st.selectbox(
            "Category", [None, *category_names], key="review_category",
            format_func=lambda c: "No category" if c is None else category_names[c],
        )
        if st.form_submit_button("Add review", type="primary", width="stretch"):
            if not content.strip():
                st.warning("Write the review text first.")
                return
            payload = {
                "content": content.strip(),
                "rating": rating,
                "author": author.strip() or None,
                "reviewed_at": written.isoformat() if written else None,
                "category_id": category_id,
            }
            try:
                api_client.post(f"/projects/{project_id}/reviews", payload)
            except api_client.ApiError as e:
                st.error(e.detail)  # e.g. "A review with the same content already exists in this project"
            else:
                st.session_state.reset_review_form = True
                st.session_state.flash = "Review added"
                st.rerun()


# Head ------------------------------------------------------------------------------------
ui.flash()
st.page_link("pages/2_Project.py", label=project["name"], icon=":material/arrow_back:")
left, right = st.columns([3, 1.3], vertical_alignment="bottom")
with left:
    if archived:
        meta = "<b style='color:var(--pencil)'>Archived</b> · reviews can no longer be added"
    elif can_write:
        meta = "Import a CSV file or add a review by hand."
    else:
        meta = f"Your role: <b>{escape(project['my_role'].replace('_', ' ').title())}</b> · only owners and analysts add reviews"
    ui.head("Reviews", meta)
if can_write:
    with right, st.popover("Add review", type="primary", icon=":material/add:", width="stretch"):
        add_review_form()

# The outcome of the last import stays on top, whichever tab is open.
last = st.session_state.get("last_import")
if last:
    with st.container(key="rr-row-mark-last-import"):
        text, act = st.columns([5, 1.4], vertical_alignment="center")
        text.html(
            f"<div class='rr-title'>{escape(last['file_name'])}</div><div class='rr-sub'>{result_summary(last)}</div>"
        )
        with act, st.container(horizontal=True, horizontal_alignment="right"):
            if last["invalid_rows"] and st.button("View problems", key="last_problems", type="tertiary"):
                problems_dialog(last["id"])
            if last.get("duplicates") and st.button("View duplicates", key="last_duplicates", type="tertiary"):
                duplicates_dialog(last["duplicates"], last["duplicate_rows"])
            if st.button("Dismiss", key="last_dismiss", type="tertiary"):
                del st.session_state["last_import"]
                st.rerun()
    if last.get("repeat_of"):
        st.warning(f"This exact file was already imported before (import #{last['repeat_of']}).")
    if last["invalid_rows"]:
        st.caption("The valid rows were imported. Fix the others and upload the file again: reviews already in the project are skipped.")

# Tabs ----------------------------------------------------------------------------------------
tab_names = (["Import CSV"] if can_write else []) + ["Reviews", "Analyses", "History"]
tabs = dict(zip(tab_names, st.tabs(tab_names)))

if can_write:
    with tabs["Import CSV"]:
        st.markdown(
            "One review per row, with a header row. Only **content** is required. Other columns: "
            "**rating** (1 to 5), **author**, **date** (like 2026-11-01) and **external_id**.  \n"
            "The file must be UTF-8 (in Excel: *Save as, CSV UTF-8*), up to 2 MB, separated by commas, "
            "semicolons or tabs. Reviews that are already in the project are skipped."
        )
        st.download_button("Download an example file", EXAMPLE_CSV, "reviews-example.csv", "text/csv", type="tertiary",
                           icon=":material/download:")
        chosen = st.file_uploader("CSV file", type="csv", key=f"csv_file_{st.session_state.get('csv_nonce', 0)}")
        if st.button("Import reviews", type="primary", icon=":material/upload_file:", disabled=chosen is None):
            try:
                result = api_client.upload(f"/projects/{project_id}/imports", chosen.name, chosen.getvalue())
            except api_client.ApiError as e:
                st.error(e.detail)  # the file itself cannot be used; it stays selected so it can be swapped
            else:
                st.session_state.last_import = result
                st.session_state.csv_nonce = st.session_state.get("csv_nonce", 0) + 1  # empties the uploader
                st.session_state.flash = f"Imported {result['imported_rows']} reviews"
                st.rerun()

with tabs["Reviews"]:
    with st.container(key="rr-row-analysis"):
        running = bool(jobs) and jobs[0]["status"] in ACTIVE_JOB
        st.fragment(analysis_panel, run_every=2 if running else None)()
    filter_bar()

    if not reviews and total and page > max(-(-total // PAGE_SIZE), 1):  # this page no longer exists
        st.session_state.page = max(-(-total // PAGE_SIZE), 1)
        st.rerun()
    if not reviews:
        if filter_params():
            st.html("<div class='rr-empty'><div class='rr-title'>No reviews match</div>"
                    "<div class='rr-sub'>Try other words, or clear the filters.</div></div>")
        else:
            hint = "Use <b>Add review</b> or import a CSV file." if can_write else "Nothing has been added yet."
            st.html(f"<div class='rr-empty'><div class='rr-title'>No reviews yet</div><div class='rr-sub'>{hint}</div></div>")
    elif project["my_role"] in EXPORTERS:
        st.download_button(
            f"Export {total} review{'s' if total != 1 else ''} as CSV",
            data=lambda: api_client.download(f"/projects/{project_id}/reviews/export.csv?{query}"),  # fetched on click
            file_name=f"reviews-{project['name'].lower().replace(' ', '-')}.csv", mime="text/csv", type="tertiary",
            icon=":material/download:", disabled=total > EXPORT_LIMIT,
            help="All matching reviews, not only this page. Narrow the filters first." if total > EXPORT_LIMIT
            else "All matching reviews with their sentiment, not only this page.",
        )
    for r in reviews:
        details = []
        if r["rating"]:
            details.append(f"<span aria-label='{r['rating']} out of 5'>{rating_text(r['rating'])}</span>")
        if r["author"]:
            details.append(escape(r["author"]))
        if r["reviewed_at"]:
            details.append(ui.nice_date(r["reviewed_at"]))
        if r["category_id"] in category_names:
            details.append(escape(category_names[r["category_id"]]))
        details.append(SOURCE_LABELS[r["source"]])
        can_correct = project["my_role"] in CORRECTORS and not archived and r["sentiment"] is not None
        with st.container(key=f"rr-row-r-{r['id']}"):
            body, act = st.columns([6, 1.3], vertical_alignment="center") if can_correct else (st.container(), None)
            body.html(
                f"<div style='float:right;margin-left:1rem'>{sentiment_badge(r['sentiment'])}</div>"
                "<div class='rr-line' style='display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;"
                f"overflow:hidden;white-space:pre-wrap'>{escape(r['content'])}</div>"
                f"<div class='rr-sub'>{' · '.join(details)}</div>"
            )
            if act is not None and act.button("Change label", key=f"correct_{r['id']}", type="tertiary"):
                correct_dialog(r)
    pager()

with tabs["Analyses"]:
    if not jobs:
        st.html("<div class='rr-empty'><div class='rr-title'>No analyses yet</div>"
                "<div class='rr-sub'>The last 10 runs are listed here.</div></div>")
    for j in jobs:
        with st.container(key=f"rr-row-j-{j['id']}"):
            st.html(
                f"<div class='rr-line'>{ui.badge(JOB_LABELS[j['status']], j['status'])} <b>Sentiment</b></div>"
                f"<div class='rr-sub'>{job_summary(j)}</div>"
                + (f"<div class='rr-sub' style='color:var(--pencil)'>{escape(j['error_message'])}</div>" if j["error_message"] else "")
            )

with tabs["History"]:
    if not imports:
        st.html("<div class='rr-empty'><div class='rr-title'>No imports yet</div>"
                "<div class='rr-sub'>Every CSV file you import is listed here.</div></div>")
    for i in imports:
        with st.container(key=f"rr-row-i-{i['id']}"):
            info, act = st.columns([5, 1.6], vertical_alignment="center")
            info.html(
                f"<div class='rr-line'><b>{escape(i['file_name'])}</b></div>"
                f"<div class='rr-sub'>{ui.ago(i['created_at'])} · {result_summary(i)}"
                + (f" · same file as import #{i['repeat_of']}" if i.get("repeat_of") else "")
                + "</div>"
            )
            if i["invalid_rows"]:
                with act, st.container(horizontal=True, horizontal_alignment="right"):
                    if st.button("View problems", key=f"problems_{i['id']}", type="tertiary"):
                        problems_dialog(i["id"])
