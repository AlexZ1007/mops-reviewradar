"""Issues of a project: raise one from feedback (story #21), move its status and assignee (story #22)."""
from html import escape

import streamlit as st

import api_client
import ui
from roles import label

WRITERS = ("owner", "product_manager")  # same roles as the API's `issues.write` permission
STATUSES = ["open", "in_progress", "resolved", "closed"]
STATUS_LABELS = {"open": "Open", "in_progress": "In progress", "resolved": "Resolved", "closed": "Closed"}
PICKABLE = 200  # reviews offered when raising an issue
SENTIMENTS = [None, "negative", "neutral", "positive"]

ui.page("Issues")
ui.top_bar("projects")

project_id = st.session_state.get("project_id")
if project_id is None:
    st.html("<div class='rr-empty'><div class='rr-title'>No project selected</div>"
            "<div class='rr-sub'>Choose a project from your list.</div></div>")
    st.page_link("pages/1_Projects.py", label="Go to projects", icon=":material/arrow_back:")
    st.stop()

try:
    project = api_client.get(f"/projects/{project_id}")
    members = api_client.get(f"/projects/{project_id}/members")
    issues = api_client.get(f"/projects/{project_id}/issues?limit=200")
except api_client.ApiError as e:
    st.error(e.detail)
    st.page_link("pages/1_Projects.py", label="Back to projects", icon=":material/arrow_back:")
    st.stop()

me = ui.me()
archived = project["archived_at"] is not None
can_write = project["my_role"] in WRITERS and not archived
member_names = {m["user_id"]: m["full_name"] or m["email"] for m in members}


def status_badge(status: str) -> str:
    return ui.badge(STATUS_LABELS[status], status)


def person(p: dict | None) -> str:
    return escape(p["name"]) if p else "Unassigned"


def snippet(text: str, size: int = 90) -> str:
    text = " ".join(text.split())
    return text if len(text) <= size else text[: size - 1] + "…"


def save(issue_id: int, changes: dict, message: str) -> None:
    try:
        api_client.patch(f"/projects/{project_id}/issues/{issue_id}", changes)
    except api_client.ApiError as e:
        st.error(e.detail)
    else:
        st.session_state.flash = message
        st.rerun()


@st.dialog("New issue", width="large")
def new_issue_dialog() -> None:
    """Story #21: pick the feedback the issue comes from, then name it."""
    sentiment = st.segmented_control(
        "Show reviews", SENTIMENTS, default="negative", key="issue_pick_sentiment",
        format_func=lambda v: "All" if v is None else v.title(),
    )
    query = f"/projects/{project_id}/reviews?limit={PICKABLE}" + (f"&sentiment={sentiment}" if sentiment else "")
    try:
        reviews = api_client.get(query)
    except api_client.ApiError as e:
        st.error(e.detail)
        return
    options = {r["id"]: r for r in reviews}
    with st.form("new_issue", border=False):
        picked = st.multiselect(
            "Feedback", list(options), key="issue_reviews", placeholder="Pick the reviews that show the problem",
            format_func=lambda i: f"#{i} · {snippet(options[i]['content'])}",
            help=f"The latest {PICKABLE} reviews. Linked reviews stay attached to the issue.",
        )
        title = st.text_input("Title", max_chars=200, placeholder="Login crashes on Android")
        description = st.text_area("Description", max_chars=5000, height=100, placeholder="Optional")
        assignee = st.selectbox("Assignee", [None, *member_names], format_func=lambda u: "Unassigned" if u is None else member_names[u])
        if st.form_submit_button("Create issue", type="primary", width="stretch"):
            if not picked:
                st.warning("Pick at least one review.")
                return
            if not title.strip():
                st.warning("Give the issue a title.")
                return
            payload = {"title": title, "description": description or None, "review_ids": picked, "assignee_id": assignee}
            try:
                created = api_client.post(f"/projects/{project_id}/issues", payload)
            except api_client.ApiError as e:
                st.error(e.detail)
            else:
                st.session_state.flash = f"Issue #{created['id']} created"
                st.rerun()
    if not reviews:
        st.caption("No reviews here. Pick another sentiment, or add reviews first.")


@st.dialog("Issue", width="large")
def issue_dialog(issue_id: int) -> None:
    """Story #22: status along the allowed transitions, assignee; and the linked feedback."""
    try:
        issue = api_client.get(f"/projects/{project_id}/issues/{issue_id}")
    except api_client.ApiError as e:
        st.error(e.detail)
        return
    st.html(
        f"<div class='rr-title'>{escape(issue['title'])}</div>"
        f"<div class='rr-sub'>{status_badge(issue['status'])} · #{issue['id']} · raised by "
        f"{person(issue['created_by'])} {ui.ago(issue['created_at'])}</div>"
    )
    if issue["description"]:
        st.html(f"<div class='rr-line' style='white-space:pre-wrap;margin-top:.5rem'>{escape(issue['description'])}</div>")

    is_assignee = issue["assignee"] is not None and issue["assignee"]["id"] == me["id"]
    if can_write or (is_assignee and not archived):
        with st.form(f"edit_issue_{issue_id}", border=False):
            left, right = st.columns(2)
            choices = [issue["status"], *issue["allowed_statuses"]]
            new_status = left.selectbox("Status", choices, format_func=STATUS_LABELS.get)
            current = issue["assignee"]["id"] if issue["assignee"] else None
            people = [None, *member_names] + ([current] if current and current not in member_names else [])
            new_assignee = right.selectbox(
                "Assignee", people, index=people.index(current), disabled=not can_write,
                format_func=lambda u: "Unassigned" if u is None else member_names.get(u) or person(issue["assignee"]),
                help=None if can_write else "Only owners and product managers reassign issues",
            )
            if st.form_submit_button("Save", type="primary"):
                changes = {}
                if new_status != issue["status"]:
                    changes["status"] = new_status
                if can_write and new_assignee != current:
                    changes["assignee_id"] = new_assignee
                if changes:
                    save(issue_id, changes, "Issue updated")
                else:
                    st.info("Nothing changed.")
    else:
        st.html(f"<div class='rr-sub'>Assignee: <b>{person(issue['assignee'])}</b></div>")
        st.caption("Owners, product managers and the assignee can change this issue.")

    st.html(f"<div class='rr-section' style='margin-top:1.25rem'>Feedback · {issue['review_count']}</div>")
    for r in issue["reviews"]:
        tag = ui.badge(r["sentiment"]["label"].title(), r["sentiment"]["label"]) if r.get("sentiment") else ""
        st.html(
            f"<div style='border-bottom:1px solid var(--rule);padding:.5rem 0'>"
            f"<div style='float:right;margin-left:1rem'>{tag}</div>"
            f"<div class='rr-line' style='white-space:pre-wrap'>{escape(r['content'])}</div>"
            f"<div class='rr-sub'>#{r['id']}" + (f" · {escape(r['author'])}" if r["author"] else "") + "</div></div>"
        )


# Head ------------------------------------------------------------------------------------------
ui.flash()
st.page_link("pages/2_Project.py", label=project["name"], icon=":material/arrow_back:")
left, right = st.columns([3, 1.3], vertical_alignment="bottom")
open_count = sum(1 for i in issues if i["status"] in ("open", "in_progress"))
with left:
    if archived:
        meta = "<b style='color:var(--pencil)'>Archived</b> · issues can no longer change"
    elif can_write:
        meta = f"<span class='rr-num'>{open_count}</span> still open. Raise an issue from the feedback that shows a problem."
    else:
        meta = (f"Your role: <b>{escape(label(project['my_role']))}</b> · owners and product managers raise issues;"
                " you can move the status of issues assigned to you")
    ui.head("Issues", meta)
if can_write:
    with right:
        if st.button("New issue", type="primary", icon=":material/add:", width="stretch"):
            new_issue_dialog()

# Filters -------------------------------------------------------------------------------------
with st.container(horizontal=True, vertical_alignment="center"):
    shown = st.segmented_control(
        "Status", ["active", *STATUSES, "all"], default="active", key="issue_status_filter",
        format_func=lambda s: {"active": "Open & in progress", "all": "All"}.get(s, STATUS_LABELS.get(s, s)),
        label_visibility="collapsed",
    ) or "active"
    mine = st.toggle("Assigned to me", key="issue_mine")

visible = [
    i for i in issues
    if (shown == "all" or (shown == "active" and i["status"] in ("open", "in_progress")) or i["status"] == shown)
    and (not mine or (i["assignee"] and i["assignee"]["id"] == me["id"]))
]

if not visible:
    if issues:
        st.html("<div class='rr-empty'><div class='rr-title'>No issues here</div>"
                "<div class='rr-sub'>Pick another status, or turn off <b>Assigned to me</b>.</div></div>")
    else:
        hint = ("Use <b>New issue</b> and pick the reviews that show the problem." if can_write
                else "Owners and product managers raise issues from the reviews.")
        st.html(f"<div class='rr-empty'><div class='rr-title'>No issues yet</div><div class='rr-sub'>{hint}</div></div>")

for i in visible:
    with st.container(key=f"rr-row-issue-{i['id']}"):
        info, side = st.columns([5, 1.6], vertical_alignment="center")
        with info:
            with st.container(key=f"rr-open-issue-{i['id']}"):
                if st.button(i["title"], key=f"open_issue_{i['id']}", type="tertiary"):
                    issue_dialog(i["id"])
            reviews = f"{i['review_count']} review{'s' if i['review_count'] != 1 else ''}"
            st.html(f"<div class='rr-sub'>#{i['id']} · {reviews} · {person(i['assignee'])} · updated {ui.ago(i['updated_at'])}</div>")
        side.html(f"<div style='text-align:right'>{status_badge(i['status'])}</div>")
