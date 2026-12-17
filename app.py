import io
from urllib.parse import urlencode

import polars as pl
import streamlit as st

from data import load_school_districts_df, most_recent_year

st.set_page_config(
    page_title="School districts dash",
    layout="wide",
    initial_sidebar_state="collapsed",
    page_icon="🏫",
)

ID_COLS = ["Name", "City", "State"]
ENR_NOW = f"Enrollment, {most_recent_year}"

MEASURES = [
    "Enrollment",
    "Teacher FTEs",
    "Pupil teacher ratio",
    "Total staff FTEs",
    "Operational schools",
    "Operational charter schools",
    "Operational non-charter schools",
]
HORIZONS = ["1y", "5y", "10y"]
EXTRA_COLS = ["LEA ID", "District type", "Markets", "County", "Metro area"]
# Calculations shown for each comparison year: label -> (widget key, column suffix)
CALCULATIONS = {
    "Past value": ("calc_past", " ago"),
    "Change": ("calc_change", " change"),
    "% change": ("calc_pct", " % change"),
}

# NCES LEA type -> (short label, description)
DISTRICT_TYPES = {
    "Regular public school district that is not a component of a supervisory union": (
        "Regular",
        "A standard local school district.",
    ),
    "Regular public school district that is a component of a supervisory union": (
        "Regular (union member)",
        "A regular district that shares administration with others through a supervisory union.",
    ),
    "Supervisory union": (
        "Supervisory union",
        "An administrative body serving a group of member districts.",
    ),
    "Service agency": (
        "Service agency",
        "A regional agency providing shared services, such as special education, to districts.",
    ),
    "State operated agency": (
        "State agency",
        "Schools run directly by the state, such as schools for the deaf or juvenile justice.",
    ),
    "Federal operated agency": (
        "Federal agency",
        "Schools run by a federal agency, such as the Department of Defense or Bureau of Indian Education.",
    ),
    "Independent charter district": (
        "Charter",
        "A charter school or network that is its own district.",
    ),
    "Other local education agency": (
        "Other",
        "A local education agency that fits none of the other types.",
    ),
    "Specialized public school district": (
        "Specialized",
        "A district serving a special population, such as career-technical or special education.",
    ),
}
TYPE_LABELS = [label for label, _ in DISTRICT_TYPES.values()]
TYPE_HELP = "\n".join(
    f"- **{label}:** {desc}" for label, desc in DISTRICT_TYPES.values()
)
REGULAR_TYPES = ["Regular", "Regular (union member)"]

CHARTER_TYPES = ["Charter"]

SORT_VALUES = {
    "Current": "",
    "Past": " ago",
    "Change": " change",
    "% change": " % change",
}
ORDERS = ["Descending", "Ascending"]

DIRECTIONS = ["Any", "Up", "Down"]
RULE_SLOTS = 2


def view(topics, horizons, sort, rules, rule_horizon):
    return {
        "topics": topics,
        "horizons": horizons,
        "sort": sort,
        "rules": rules + [("Teacher FTEs", "Any")] * (RULE_SLOTS - len(rules)),
        "rule_horizon": rule_horizon,
    }


# Predefined views, adapted from the ranked tables in the original dashboard.
# Each view's row filter is shown and editable in the Conditions card.
VIEWS = {
    "Custom": None,
    "Enrollment decliners": view(
        ["Enrollment"],
        ["10y"],
        ("Enrollment", "Change", "10y", "Ascending"),
        [("Enrollment", "Down")],
        "10y",
    ),
    "Enrollment gainers": view(
        ["Enrollment"],
        ["10y"],
        ("Enrollment", "Change", "10y", "Descending"),
        [("Enrollment", "Up")],
        "10y",
    ),
    "Teacher declines": view(
        ["Enrollment", "Teacher FTEs"],
        ["5y"],
        ("Teacher FTEs", "Change", "5y", "Ascending"),
        [("Teacher FTEs", "Down")],
        "5y",
    ),
    "Enrollment up, teachers down": view(
        ["Enrollment", "Teacher FTEs"],
        ["5y"],
        ("Teacher FTEs", "Change", "5y", "Ascending"),
        [("Enrollment", "Up"), ("Teacher FTEs", "Down")],
        "5y",
    ),
    "School decliners": view(
        ["Operational schools", "Enrollment"],
        ["10y"],
        ("Operational schools", "Change", "10y", "Ascending"),
        [("Operational schools", "Down")],
        "10y",
    ),
    "School gainers": view(
        ["Operational schools", "Enrollment"],
        ["10y"],
        ("Operational schools", "Change", "10y", "Descending"),
        [("Operational schools", "Up")],
        "10y",
    ),
}


# Shown under each option in the View expander
VIEW_DESCRIPTIONS = {
    "Custom": "Set your own conditions, columns and sort.",
    "Enrollment decliners": "Districts that lost students over 10 years, biggest losses first.",
    "Enrollment gainers": "Districts that added students over 10 years, biggest gains first.",
    "Teacher declines": "Districts that lost teachers (FTEs) over 5 years, biggest losses first.",
    "Enrollment up, teachers down": "Districts that added students but lost teachers over 5 years, biggest teacher losses first.",
    "School decliners": "Districts with fewer operational schools than 10 years ago, biggest drops first.",
    "School gainers": "Districts with more operational schools than 10 years ago, biggest increases first.",
}


def apply_view():
    selected = VIEWS[st.session_state.view]
    if selected is None:
        return
    st.session_state.topics = selected["topics"]
    for h in HORIZONS:
        st.session_state[f"h_{h}"] = h in selected["horizons"]
    (
        st.session_state.sort_measure,
        st.session_state.sort_value,
        st.session_state.sort_horizon,
        st.session_state.order,
    ) = selected["sort"]
    st.session_state.rule_horizon = selected["rule_horizon"]
    for i, (measure, direction) in enumerate(selected["rules"]):
        st.session_state[f"rule_{i}_measure"] = measure
        st.session_state[f"rule_{i}_direction"] = direction


def to_custom():
    st.session_state.view = "Custom"


def number_format(col: str) -> str:
    if "% change" in col:
        return "percent"
    if col.startswith("Pupil teacher ratio"):
        return "%.1f"
    return "localized"


# Topics that can be added up across districts -> how a total is described
TOTAL_NOUNS = {
    "Enrollment": "students",
    "Teacher FTEs": "teacher FTEs",
    "Total staff FTEs": "staff FTEs",
    "Operational schools": "schools",
    "Operational charter schools": "charter schools",
    "Operational non-charter schools": "non-charter schools",
}


def compact(value: float) -> str:
    for size, suffix in ((1e6, "M"), (1e3, "K")):
        if abs(value) >= size:
            return f"{value / size:.1f}{suffix}"
    return f"{value:,.0f}"


def like_for_like(frame: pl.DataFrame, col: str, past_col: str) -> tuple[float, float]:
    """Current and past totals over districts that reported in both years."""
    both = frame.filter(pl.col(col).is_not_null() & pl.col(past_col).is_not_null())
    return float(both[col].sum()), float(both[past_col].sum())


def fmt_change(change: float, points: bool = False) -> str:
    return f"{change:+.1f} pts" if points else f"{change:+.1%}"


def delta_badge(change: float, horizon: str, points: bool = False) -> str:
    if abs(change) < (0.05 if points else 0.0005):
        return f":gray-badge[:material/remove: flat vs {horizon}]"
    color, arrow = (
        ("green", "arrow_upward") if change > 0 else ("red", "arrow_downward")
    )
    return (
        f":{color}-badge[:material/{arrow}: {fmt_change(change, points)} vs {horizon}]"
    )


def total_tiles(
    frame: pl.DataFrame, measures: list[str], horizons: list[str]
) -> list[tuple[str, str | None]]:
    """One tile per topic: the current total, a badge for the longest horizon
    checked, and a tooltip with the change over 1, 5 and 10 years."""
    tiles: list[tuple[str, str | None]] = [(f"**{frame.height:,}** districts", None)]
    for m in measures:
        now_col = f"{m}, {most_recent_year}"
        points = m == "Pupil teacher ratio"
        # horizon -> (relative change, or points for the ratio; tooltip text)
        changes: dict[str, tuple[float, str]] = {}
        mean = frame[now_col].mean()
        average = (
            f"{float(mean):,.0f}"
            if mean is not None and mean >= 100
            else (f"{float(mean):,.1f}" if mean is not None else "—")
        )
        if m in TOTAL_NOUNS:
            value = f"**{compact(float(frame[now_col].sum()))}** {TOTAL_NOUNS[m]}"
            average += f" {TOTAL_NOUNS[m]}"
            for h in HORIZONS:
                now, past = like_for_like(frame, now_col, f"{m}, {h} ago")
                if past:
                    diff = now - past
                    sign = "+" if diff >= 0 else "-"
                    changes[h] = (
                        now / past - 1,
                        f"{now / past - 1:+.1%} ({sign}{compact(abs(diff))})",
                    )
        elif points:
            # Combined ratio: total students per total teacher FTE
            def ratio(year_suffix: str) -> float | None:
                enr, tch = like_for_like(
                    frame,
                    f"Enrollment, {year_suffix}",
                    f"Teacher FTEs, {year_suffix}",
                )
                return enr / tch if tch else None

            current = ratio(most_recent_year)
            if current is None:
                continue
            value = f"**{current:.1f}** students per teacher"
            for h in HORIZONS:
                if (past := ratio(f"{h} ago")) is not None:
                    changes[h] = (
                        current - past,
                        fmt_change(current - past, points=True),
                    )
        else:
            continue
        shown_h = next((h for h in reversed(horizons) if h in changes), None)
        badge = (
            f"  \n{delta_badge(changes[shown_h][0], shown_h, points)}"
            if shown_h
            else ""
        )
        tooltip = "  \n".join(
            [f"vs {horizon_label(h)} ago: {text}" for h, (_, text) in changes.items()]
            + [f"Average per district: {average}"]
        )
        tiles.append((value + badge, tooltip))
    return tiles


def flatten_lists(frame: pl.DataFrame) -> pl.DataFrame:
    """CSV and Excel can't hold list columns, so join them into text."""
    return frame.with_columns(
        pl.col(c).list.join("; ")
        for c, dtype in frame.schema.items()
        if isinstance(dtype, pl.List)
    )


def to_excel(frame: pl.DataFrame) -> bytes:
    buffer = io.BytesIO()
    flatten_lists(frame).write_excel(buffer, worksheet="School districts", autofit=True)
    return buffer.getvalue()


def options(frame: pl.DataFrame, col: str) -> list[str]:
    return sorted(frame[col].drop_nulls().unique().to_list())


DEFAULTS = {
    "view": "Custom",
    "topics": ["Enrollment"],
    "h_1y": False,
    "h_5y": True,
    "h_10y": False,
    "sort_measure": "Enrollment",
    "sort_value": "Change",
    "sort_horizon": "5y",
    "order": "Descending",
    "rule_horizon": "5y",
    **{f"rule_{i}_measure": m for i, m in enumerate(["Enrollment", "Teacher FTEs"])},
    **{f"rule_{i}_direction": "Any" for i in range(RULE_SLOTS)},
    "markets": [],
    "states": [],
    "metros": [],
    "counties": [],
    "district_types": REGULAR_TYPES + CHARTER_TYPES,
    "districts": [],
    "min_enrollment": 1_000,
    **{f"show_{c}": c == "District type" for c in EXTRA_COLS},
    **{key: True for key, _ in CALCULATIONS.values()},
}


def current(key: str):
    """A bound widget's value before it renders: Session State, then the URL, then its default."""
    default = DEFAULTS[key]
    if key in st.session_state:
        return st.session_state[key]
    if key not in st.query_params:
        return default
    if isinstance(default, list):
        return st.query_params.get_all(key)
    value = st.query_params[key]
    if isinstance(default, bool):
        return value == "true"
    if isinstance(default, int):
        return int(value) if value.isdigit() else default
    return value


def bound(widget, label, *args, key: str, **kwargs):
    """Render a widget synced to the URL, taking its default from DEFAULTS.

    current(), restore_defaults() and URL loading all read the same DEFAULTS entry.
    """
    default = DEFAULTS[key]
    if widget in (st.radio, st.selectbox):
        kwargs["index"] = list(args[0]).index(default)
    elif widget is st.multiselect:
        kwargs["default"] = default
    else:
        kwargs["value"] = default
    return widget(label, *args, key=key, bind="query-params", **kwargs)


df = load_school_districts_df().with_columns(
    pl.col("LEA Type")
    .replace_strict({k: v[0] for k, v in DISTRICT_TYPES.items()}, default=None)
    .alias("District type")
)

with (
    st.container(horizontal=True, horizontal_alignment="center"),
    st.container(width=800),
):
    st.title("U.S. public school districts", width="content")
    st.markdown(
        "This app provides enrolllment, employment and operational schools demographics for public school districts, including independent charter districts.",
        # width="content",
    )

    st.markdown(
        "**Quick start**: Select a predefined view or create your own view by clicking on the options below."
    )


def summarize(items: list[str], noun: str, limit: int = 2) -> str:
    if len(items) <= limit:
        return ", ".join(items)
    return f"{len(items)} {noun}"


def horizon_label(h: str) -> str:
    n = h.removesuffix("y")
    return f"{n} year" if n == "1" else f"{n} years"


# Expander labels summarize the current settings, read from Session State
# because the labels are drawn before the widgets inside them
rule_summary = [
    f"{current(f'rule_{i}_measure')} {current(f'rule_{i}_direction').lower()}"
    for i in range(RULE_SLOTS)
    if current(f"rule_{i}_direction") != "Any"
]
filter_summary = [
    summarize(current("markets"), "markets", 1),
    summarize(current("states"), "states"),
    summarize(current("metros"), "metro areas", 1),
    summarize(current("counties"), "counties", 1),
    summarize(current("district_types"), "district types"),
    summarize(current("districts"), "districts", 1),
    f"{current('min_enrollment'):,}+ students" if current("min_enrollment") else "",
]
shown_horizons = [h for h in HORIZONS if current(f"h_{h}")]
shown_calcs = [label for label, (key, _) in CALCULATIONS.items() if current(key)]
column_summary = [
    summarize(current("topics"), "topics") or "Enrollment",
    "vs " + ", ".join(shown_horizons) if shown_horizons else "current year only",
    (
        ""
        if not shown_horizons or len(shown_calcs) == len(CALCULATIONS)
        else ", ".join(c.lower() for c in shown_calcs) or "no calculations"
    ),
    *[
        c if c.isupper() or c.startswith("LEA") else c.lower()
        for c in EXTRA_COLS
        if current(f"show_{c}")
    ],
]
sort_summary = (
    f"{current('sort_measure')}, "
    + (
        "current"
        if current("sort_value") == "Current"
        else f"{current('sort_horizon')} {current('sort_value').lower()}"
    )
    + (" ↓" if current("order") == "Descending" else " ↑")
)


def restore_defaults():
    # Bound params equal to their widget's default are dropped, which clears the URL
    for key, value in DEFAULTS.items():
        st.session_state[key] = value


# Two columns of expanders, each stacking independently
left, right = st.columns(2)

with left.expander(
    f"**View:** {current('view')}",
    key="exp_view",
    icon=":material/bookmark:",
):
    view_name = bound(
        st.radio,
        "Predefined view",
        list(VIEWS),
        captions=[VIEW_DESCRIPTIONS[v] for v in VIEWS],
        key="view",
        on_change=apply_view,
        label_visibility="collapsed",
    )

with left.expander(
    (
        f"**Conditions:** {' and '.join(rule_summary)} over {horizon_label(current('rule_horizon'))}"
        if rule_summary
        else "**Conditions:** none"
    ),
    key="exp_conditions",
    icon=":material/rule:",
):
    rule_horizon = bound(
        st.radio,
        "Change over",
        HORIZONS,
        horizontal=True,
        key="rule_horizon",
        on_change=to_custom,
    )
    rules = []
    for i in range(RULE_SLOTS):
        with st.container(horizontal=True, vertical_alignment="bottom"):
            measure = bound(
                st.selectbox,
                f"Metric {i + 1}",
                MEASURES,
                key=f"rule_{i}_measure",
                on_change=to_custom,
            )
            rule_direction = bound(
                st.radio,
                f"Direction {i + 1}",
                DIRECTIONS,
                horizontal=True,
                key=f"rule_{i}_direction",
                on_change=to_custom,
                label_visibility="collapsed",
            )
        if rule_direction != "Any":
            rules.append((measure, rule_direction))

with left.expander(
    "**Filters:** " + (" · ".join(f for f in filter_summary if f) or "none"),
    key="exp_filters",
    icon=":material/filter_alt:",
):
    selected_markets = bound(
        st.multiselect,
        "Market",
        sorted(df["Markets"].explode().drop_nulls().unique().to_list()),
        key="markets",
        help="Districts in the market's default coverage area, matched by county "
        "(or state, for regional markets). A district can be in more than one market.",
    )
    if selected_markets:
        df = df.filter(
            pl.col("Markets").list.set_intersection(selected_markets).list.len() > 0
        )

    selected_states = bound(st.multiselect, "State", options(df, "State"), key="states")
    if selected_states:
        df = df.filter(pl.col("State").is_in(selected_states))

    selected_metros = bound(
        st.multiselect,
        "Metro area",
        options(df, "Metro area"),
        key="metros",
    )
    if selected_metros:
        df = df.filter(pl.col("Metro area").is_in(selected_metros))

    selected_counties = bound(
        st.multiselect,
        "County",
        options(df, "County"),
        key="counties",
    )
    if selected_counties:
        df = df.filter(pl.col("County").is_in(selected_counties))

    selected_types = bound(
        st.multiselect,
        "District type",
        TYPE_LABELS,
        key="district_types",
        help=TYPE_HELP,
    )
    if selected_types:
        df = df.filter(pl.col("District type").is_in(selected_types))

    selected_districts = bound(
        st.multiselect,
        "District",
        options(df, "Name"),
        key="districts",
    )
    if selected_districts:
        df = df.filter(pl.col("Name").is_in(selected_districts))

    min_enrollment = bound(
        st.number_input,
        f"Minimum enrollment, {most_recent_year}",
        min_value=0,
        step=500,
        key="min_enrollment",
    )
    df = df.filter(pl.col(ENR_NOW) >= min_enrollment)

with right.expander(
    "**Columns:** " + " · ".join(c for c in column_summary if c),
    key="exp_columns",
    icon=":material/view_column:",
):
    topics = bound(
        st.multiselect,
        "Topics",
        MEASURES,
        key="topics",
        on_change=to_custom,
    )
    st.markdown("Compare with")
    with st.container(horizontal=True):
        horizons = [
            h
            for h in HORIZONS
            if bound(
                st.checkbox,
                f"{horizon_label(h)} ago",
                key=f"h_{h}",
                on_change=to_custom,
            )
        ]
    st.markdown("Calculations")
    with st.container(horizontal=True):
        suffixes = [
            suffix
            for label, (key, suffix) in CALCULATIONS.items()
            if bound(
                st.checkbox,
                label,
                key=key,
                disabled=not horizons,
                help=(
                    "Shown for each comparison year checked above."
                    if label == "Past value"
                    else None
                ),
            )
        ]
    st.markdown("Also show")
    with st.container(horizontal=True):
        extra_cols = [c for c in EXTRA_COLS if bound(st.checkbox, c, key=f"show_{c}")]

with right.expander(
    f"**Sort:** {sort_summary}", key="exp_sort", icon=":material/sort:"
):
    sort_measure = bound(
        st.selectbox,
        "Sort by",
        MEASURES,
        key="sort_measure",
        on_change=to_custom,
    )
    sort_value = bound(
        st.radio,
        "Value",
        list(SORT_VALUES),
        horizontal=True,
        key="sort_value",
        on_change=to_custom,
    )
    sort_horizon = bound(
        st.radio,
        "Horizon",
        HORIZONS,
        horizontal=True,
        disabled=sort_value == "Current",
        key="sort_horizon",
        on_change=to_custom,
    )
    order = bound(
        st.radio,
        "Order",
        ORDERS,
        horizontal=True,
        key="order",
        on_change=to_custom,
    )

export_card = right.expander(
    "**Export:** CSV, Excel or link", key="exp_export", icon=":material/download:"
)

sort_by = (
    f"{sort_measure}, {most_recent_year}"
    if sort_value == "Current"
    else f"{sort_measure}, {sort_horizon}{SORT_VALUES[sort_value]}"
)

# Group columns by topic; current enrollment is always shown for context
metric_cols = [ENR_NOW]
for m in topics:
    metric_cols += [f"{m}, {most_recent_year}"] + [
        f"{m}, {h}{s}" for h in horizons for s in suffixes
    ]
metric_cols = list(dict.fromkeys(metric_cols))

view = VIEWS[view_name]
rule_cols = [f"{m}, {rule_horizon} change" for m, _ in rules]
for (_, rule_direction), col in zip(rules, rule_cols):
    df = df.filter(pl.col(col) > 0 if rule_direction == "Up" else pl.col(col) < 0)

# Sort before selecting, so the sort column doesn't have to be shown
df = df.sort(sort_by, descending=order == "Descending", nulls_last=True)
shown = df.select(ID_COLS + extra_cols + metric_cols)

with export_card:
    all_columns = st.checkbox(
        "Include all columns",
        key="export_all",
        help="Export every topic, time horizon and location column, not just the ones in the table.",
    )
    export_df = (
        df.drop("LEA Type").sort(
            sort_by, descending=order == "Descending", nulls_last=True
        )
        if all_columns
        else shown
    )
    file_stem = (
        "school_districts"
        if view is None
        else view_name.lower().replace(", ", "_").replace(" ", "_")
    )
    st.caption(
        f"{export_df.height:,} districts, {export_df.width} columns, with the current filters and sort."
    )
    st.download_button(
        "Download CSV",
        lambda: flatten_lists(export_df).write_csv().encode("utf-8"),
        file_name=f"{file_stem}.csv",
        mime="text/csv",
        on_click="ignore",
        icon=":material/download:",
        width="stretch",
    )
    st.download_button(
        "Download Excel",
        lambda: to_excel(export_df),
        file_name=f"{file_stem}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        on_click="ignore",
        icon=":material/table_view:",
        width="stretch",
    )
    st.caption("Link to this view, with the current filters, columns and sort")
    share_query = urlencode(
        [(k, v) for k in st.query_params for v in st.query_params.get_all(k)]
    )
    base_url = st.context.url or ""
    st.code(
        f"{base_url}?{share_query}" if share_query else base_url,
        language=None,
        wrap_lines=True,
    )

if "District type" in extra_cols:
    shown = shown.with_columns(pl.concat_list("District type"))

with st.container(horizontal=True, vertical_alignment="center"):
    st.caption(
        "Totals are for districts in filter only. "
        "Hover over :material/help: on a total for changes and averages.",
        help="Changes compare only districts that reported in both years. "
        "Students per teacher is total students divided by total teacher FTEs.",
    )
    st.space("stretch")
    st.button(
        "Restore to defaults",
        on_click=restore_defaults,
        key="restore_defaults",
        icon=":material/restart_alt:",
        type="tertiary",
        help="Reset every setting to its default and clear the link.",
    )
# A tile for the district count and every topic, selected topics first
tiles = total_tiles(
    df, list(dict.fromkeys(["Enrollment", *topics, *MEASURES])), horizons
)
with st.container(horizontal=True, wrap=False, gap="small"):
    for tile, details in tiles:
        with st.container(border=True, width="content"):
            st.markdown(tile, help=details)

st.dataframe(
    shown,
    column_config={
        "Name": st.column_config.TextColumn("District", pinned=True),
        "District type": st.column_config.MultiselectColumn(
            "District type", options=TYPE_LABELS, color="auto", help=TYPE_HELP
        ),
        "Markets": st.column_config.ListColumn("Markets"),
        **{
            c: st.column_config.NumberColumn(format=number_format(c))
            for c in metric_cols
        },
    },
    hide_index=True,
    placeholder="—",
    # Column selection disables header sorting, so the sort controls above stay in charge
    on_select=lambda: None,
    selection_mode="single-column",
    key="table",
    alt=f"School districts sorted by {sort_by}",
)

with st.container(horizontal=True):
    st.space("stretch")
    st.markdown(
        "**SOURCE:** [National Center for Education Statistics, Common Core of Data](https://nces.ed.gov/ccd/); "
        "county and metro area assigned from each district's ZIP code.",
        text_alignment="right",
    )
