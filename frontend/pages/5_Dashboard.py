"""Project dashboard: sentiment distribution (story #18) and feedback trends over time (story #19)."""
from datetime import date, timedelta
from html import escape

import altair as alt
import streamlit as st

import api_client
import ui

LABELS = ["positive", "neutral", "negative"]
# Same hues as the sentiment badges (ui.py): green, graphite, editor's red pencil.
COLORS = {"positive": "#2e7d4f", "neutral": "#9a948e", "negative": ui.PENCIL, "not analyzed": "#e7e4e0"}
SOURCES = {None: "All sources", "csv": "From CSV files", "manual": "Added by hand"}
RANGES = {"Last 30 days": 30, "Last 90 days": 90, "Last 12 months": 365, "All time": None, "Custom": "custom"}

ui.page("Dashboard")
ui.top_bar("projects")

project_id = st.session_state.get("project_id")
if project_id is None:
    st.html("<div class='rr-empty'><div class='rr-title'>No project selected</div>"
            "<div class='rr-sub'>Choose a project from your list.</div></div>")
    st.page_link("pages/1_Projects.py", label="Go to projects", icon=":material/arrow_back:")
    st.stop()

try:
    project = api_client.get(f"/projects/{project_id}")
    categories = api_client.get(f"/projects/{project_id}/categories")
except api_client.ApiError as e:
    st.error(e.detail)
    st.page_link("pages/1_Projects.py", label="Back to projects", icon=":material/arrow_back:")
    st.stop()
category_names = {c["id"]: c["name"] for c in categories}

st.page_link("pages/2_Project.py", label=project["name"], icon=":material/arrow_back:")
ui.head("Dashboard", "How customers feel, and how that changes over time. Labels corrected by a person count as corrected.")

# Filters -----------------------------------------------------------------------------------
with st.container(horizontal=True, vertical_alignment="bottom"):
    span = st.selectbox("Period", list(RANGES), index=1, key="dash_range")
    category_id = st.selectbox("Category", [None, *category_names], key="dash_category",
                               format_func=lambda c: "All categories" if c is None else category_names[c])
    source = st.selectbox("Source", list(SOURCES), key="dash_source", format_func=SOURCES.get)

today = date.today()
date_from = date_to = None
if RANGES[span] == "custom":
    picked = st.date_input("Dates", value=(today - timedelta(days=30), today), max_value=today, key="dash_dates")
    if len(picked) == 2:
        date_from, date_to = picked
    else:
        st.caption("Pick the last day too.")
        st.stop()
elif RANGES[span] is not None:
    date_from, date_to = today - timedelta(days=RANGES[span] - 1), today

params = {k: v for k, v in {
    "date_from": date_from.isoformat() if date_from else None,
    "date_to": date_to.isoformat() if date_to else None,
    "category_id": category_id,
    "source": source,
}.items() if v is not None}
query = "&".join(f"{k}={v}" for k, v in params.items())

try:
    dist = api_client.get(f"/projects/{project_id}/dashboard/sentiment?{query}")
except api_client.ApiError as e:
    st.error(e.detail)
    st.stop()

# Sentiment distribution (#18) --------------------------------------------------------------
ui.section("Sentiment")
if dist["total"] == 0:
    st.html("<div class='rr-empty'><div class='rr-title'>No reviews here</div>"
            "<div class='rr-sub'>Nothing matches these filters. Pick a longer period or another category.</div></div>")
    st.stop()

cols = st.columns(4)
for col, label in zip(cols, LABELS):
    col.metric(label.title(), dist["counts"][label], f"{dist['percentages'][label]:g}%", delta_color="off",
               delta_arrow="off", border=True)
cols[3].metric("Average rating", f"{dist['average_rating']:.2f}" if dist["average_rating"] is not None else "—",
               border=True)

if dist["analyzed"]:
    bar = alt.Chart(alt.Data(values=[
        {"label": label, "count": dist["counts"][label], "share": dist["percentages"][label], "order": i}
        for i, label in enumerate(LABELS)
    ])).mark_bar(height=28).encode(
        x=alt.X("count:Q", stack="normalize", axis=alt.Axis(format="%", title=None, grid=False)),
        color=alt.Color("label:N", scale=alt.Scale(domain=LABELS, range=[COLORS[l] for l in LABELS]),
                        legend=alt.Legend(title=None, orient="bottom")),
        order="order:Q",
        tooltip=[alt.Tooltip("label:N", title="Sentiment"), alt.Tooltip("count:Q", title="Reviews"),
                 alt.Tooltip("share:Q", title="Share (%)")],
    ).properties(height=70)
    st.altair_chart(bar, width="stretch")

summary = f"<b>{dist['analyzed']}</b> of <b>{dist['total']}</b> reviews analyzed"
if dist["unanalyzed"]:
    summary += f" · <b style='color:var(--pencil)'>{dist['unanalyzed']}</b> still without a label: run the analysis on the Reviews page"
st.html(f"<div class='rr-sub'>{summary}</div>")

# Trends over time (#19) --------------------------------------------------------------------
ui.section("Over time")
period = st.segmented_control("Group by", ["day", "week"], default="week", key="dash_period",
                              format_func=str.title, label_visibility="collapsed") or "week"
try:
    trends = api_client.get(f"/projects/{project_id}/dashboard/trends?period={period}&{query}")
except api_client.ApiError as e:
    st.warning(e.detail)  # e.g. too many days: pick weeks or a shorter range
    st.stop()

buckets = trends["buckets"]


def tick(day: str) -> str:
    d = date.fromisoformat(day)
    return f"{d:%b} {d.day}"


# One evenly spaced slot per period (an ordinal axis), labelled by its first day, in date order.
order = [tick(b["start"]) for b in buckets]
# The domain lists every period, so periods without reviews keep their (empty) slot on both charts.
x_scale = alt.Scale(type="band", domain=order, paddingInner=0.15, paddingOuter=0.08)
x_axis = alt.X("period:O", title=None, scale=x_scale, axis=alt.Axis(labelAngle=0, labelOverlap=True, ticks=False))
values = []
for b in buckets:
    for label in LABELS + ["not analyzed"]:
        n = b["unanalyzed"] if label == "not analyzed" else b["counts"][label]
        if n:
            values.append({"period": tick(b["start"]), "sentiment": label, "reviews": n, "total": b["total"],
                           "rank": (LABELS + ["not analyzed"]).index(label)})
if not values:  # every period is empty: keep the axis, draw nothing
    values = [{"period": tick(b["start"]), "sentiment": "positive", "reviews": 0, "total": 0, "rank": 0} for b in buckets]
domain = LABELS + (["not analyzed"] if any(b["unanalyzed"] for b in buckets) else [])
period_name = "Week of" if period == "week" else "Day"
bars = alt.Chart(alt.Data(values=values)).mark_bar(cornerRadiusEnd=2).encode(
    x=x_axis,
    y=alt.Y("reviews:Q", title="Reviews", axis=alt.Axis(tickMinStep=1, grid=True)),
    color=alt.Color("sentiment:N", scale=alt.Scale(domain=domain, range=[COLORS[d] for d in domain]),
                    legend=alt.Legend(title=None, orient="bottom")),
    order=alt.Order("rank:Q"),
    tooltip=[alt.Tooltip("period:O", title=period_name), alt.Tooltip("sentiment:N", title="Sentiment"),
             alt.Tooltip("reviews:Q", title="Reviews"), alt.Tooltip("total:Q", title=f"All that {period}")],
).properties(height=280)
st.altair_chart(bars, width="stretch")

rated = [b for b in buckets if b["average_rating"] is not None]
if len(rated) >= 2:
    # Same axis as the bars; periods without a rating leave a gap in the line.
    line = alt.Chart(alt.Data(values=[
        {"period": tick(b["start"]), "rating": b["average_rating"]} for b in buckets
    ])).mark_line(point=alt.OverlayMarkDef(color=ui.PENCIL), color=ui.PENCIL).encode(
        x=alt.X("period:O", title=None, scale=x_scale, bandPosition=0.5,  # centred on the bars above
                axis=alt.Axis(labelAngle=0, labelOverlap=True, ticks=False)),
        y=alt.Y("rating:Q", title="Average rating", scale=alt.Scale(domain=[1, 5]), axis=alt.Axis(tickCount=5)),
        tooltip=[alt.Tooltip("period:O", title=period_name), alt.Tooltip("rating:Q", title="Average rating")],
    ).properties(height=160)
    st.altair_chart(line, width="stretch")

empty = sum(1 for b in buckets if b["total"] == 0)
first, last = trends["date_from"], trends["date_to"]
note = f"{len(buckets)} {period}s from {ui.nice_date(first)} to {ui.nice_date(last)}" if first and last else ""
if empty:
    note += f" · {empty} without reviews"
st.html(f"<div class='rr-sub'>{escape(note)}</div>")
