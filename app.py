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
# States offered in the State filter: the 50 states, DC and Puerto Rico. Districts in
# other territories and military school systems stay in the table but can't be picked.
STATE_FILTER_CODES = [
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID",
    "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO",
    "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA",
    "PR", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY",
]  # fmt: skip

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
        "Regular (part of supervisory union)",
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
REGULAR_TYPES = ["Regular", "Regular (part of supervisory union)"]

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
    # The default view; DEFAULTS below matches it, so Restore to defaults returns here
    "Largest districts": view(
        ["Enrollment"],
        ["10y"],
        ("Enrollment", "Current", "10y", "Descending"),
        [("Enrollment", "Any")],
        "10y",
    ),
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
        ["10y"],
        ("Teacher FTEs", "Change", "10y", "Ascending"),
        [("Teacher FTEs", "Down")],
        "10y",
    ),
    "Enrollment up, teachers down": view(
        ["Enrollment", "Teacher FTEs"],
        ["10y"],
        ("Teacher FTEs", "Change", "10y", "Ascending"),
        [("Enrollment", "Up"), ("Teacher FTEs", "Down")],
        "10y",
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
    "Largest districts": "Districts ranked by current enrollment, largest first.",
    "Enrollment decliners": "Districts that lost students over 10 years, biggest losses first.",
    "Enrollment gainers": "Districts that added students over 10 years, biggest gains first.",
    "Teacher declines": "Districts that lost teachers (FTEs) over 10 years, biggest losses first.",
    "Enrollment up, teachers down": "Districts that added students but lost teachers over 10 years, biggest teacher losses first.",
    "School decliners": "Districts with fewer operational schools than 10 years ago, biggest drops first.",
    "School gainers": "Districts with more operational schools than 10 years ago, biggest increases first.",
}


def view_settings(name: str | None) -> dict:
    """The settings a predefined view applies; empty when no view is selected."""
    selected = VIEWS.get(name)
    if selected is None:
        return {}
    settings = {
        "topics": selected["topics"],
        **{f"h_{h}": h in selected["horizons"] for h in HORIZONS},
        "rule_horizon": selected["rule_horizon"],
    }
    measure, value, horizon, settings["order"] = selected["sort"]
    settings["sort_by"] = (
        f"{measure}, {most_recent_year}"
        if value == "Current"
        else f"{measure}, {horizon}{SORT_VALUES[value]}"
    )
    for i, (measure, direction) in enumerate(selected["rules"]):
        settings[f"rule_{i}_measure"] = measure
        settings[f"rule_{i}_direction"] = direction
    return settings


def apply_view():
    for key, value in view_settings(st.session_state.view).items():
        st.session_state[key] = value


def to_custom():
    # A hand-changed setting no longer matches any predefined view
    st.session_state.view = None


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
    tiles: list[tuple[str, str | None]] = []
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
    "view": "Largest districts",
    "topics": ["Enrollment"],
    "h_1y": False,
    "h_5y": False,
    "h_10y": True,
    "sort_by": ENR_NOW,
    "order": "Descending",
    "rule_horizon": "10y",
    **{f"rule_{i}_measure": m for i, m in enumerate(["Enrollment", "Teacher FTEs"])},
    **{f"rule_{i}_direction": "Any" for i in range(RULE_SLOTS)},
    "search": "",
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


def summarize(items: list[str], noun: str, limit: int = 2) -> str:
    if len(items) <= limit:
        return ", ".join(items)
    return f"{len(items)} {noun}"


def horizon_label(h: str) -> str:
    n = h.removesuffix("y")
    return f"{n} year" if n == "1" else f"{n} years"


# A view stays selected only while every setting it controls still matches it; a link
# with hand-changed settings would otherwise reopen with the default view selected
shown_view = current("view") if current("view") in VIEWS else DEFAULTS["view"]
matching_view = (
    shown_view
    if all(current(k) == v for k, v in view_settings(shown_view).items())
    else None
)
if current("view") != matching_view:
    st.session_state.view = matching_view


def restore_defaults():
    # Bound params equal to their widget's default are dropped, which clears the URL
    for key, value in DEFAULTS.items():
        st.session_state[key] = value


def section(title: str, icon: str, how: str):
    """A bordered block inside the custom view expander: an action-word title and how to use it."""
    box = st.container(border=True)
    box.markdown(f":material/{icon}: **{title}**")
    box.caption(how)
    return box


# Capped at 1400px and centered
with (
    st.container(horizontal=True, horizontal_alignment="center"),
    st.container(width=1400),
):

    # ---- Start here: most people only need these two steps
    view_col, location_col = st.columns(2)
    with view_col.container(border=True, height="stretch"):
        st.markdown(":material/bookmark: **Pick a view**")
        view_name = bound(
            st.radio,
            "Start from a predefined view",
            list(VIEWS),
            captions=[VIEW_DESCRIPTIONS[v] for v in VIEWS],
            key="view",
            on_change=apply_view,
            label_visibility="collapsed",
        )

    with location_col.container(border=True, height="stretch"):
        st.markdown(":material/location_on: **Narrow by location**")
        selected_markets = bound(
            st.multiselect,
            "Business Journal market",
            sorted(df["Markets"].explode().drop_nulls().unique().to_list()),
            key="markets",
            placeholder="Any market",
            help="Districts in the market's default coverage area, matched by county "
            "(or state, for regional markets). A district can be in more than one market.",
        )
        if selected_markets:
            df = df.filter(
                pl.col("Markets").list.set_intersection(selected_markets).list.len() > 0
            )

        selected_states = bound(
            st.multiselect,
            "State",
            options(df.filter(pl.col("State").is_in(STATE_FILTER_CODES)), "State name"),
            key="states",
            placeholder="Any state",
        )
        if selected_states:
            df = df.filter(pl.col("State name").is_in(selected_states))

        selected_metros = bound(
            st.multiselect,
            "Metro area (CBSA)",
            options(df, "Metro area"),
            key="metros",
            placeholder="Any metro area",
        )
        if selected_metros:
            df = df.filter(pl.col("Metro area").is_in(selected_metros))

        selected_counties = bound(
            st.multiselect,
            "County",
            options(df, "County"),
            key="counties",
            placeholder="Any county",
        )
        if selected_counties:
            df = df.filter(pl.col("County").is_in(selected_counties))

    # ---- Make a custom view: advanced settings, closed by default
    with st.expander(
        "**Make a custom view**"
        + (
            f" · starting from the {current('view')} view"
            if current("view") in VIEWS
            else " · your own settings (no view selected)"
        ),
        key="exp_customize",
        icon=":material/tune:",
    ):
        # Link and reset sit at the top, ahead of the sections. The link popover is
        # filled in at the end of the script, once every setting has reached the URL.
        with st.container(horizontal=True):
            custom_link_slot = st.popover(
                "Link to this custom view", icon=":material/link:", type="tertiary"
            )
            st.space("stretch")
            st.button(
                "Restore to defaults",
                on_click=restore_defaults,
                key="restore_defaults",
                icon=":material/restart_alt:",
                type="tertiary",
                help="Reset every setting, including location and search, and clear the link.",
            )
        left, right = st.columns(2)

        with left:
            with section(
                "Filter districts",
                "filter_alt",
                "Pick district types, specific districts or a minimum size.",
            ):
                selected_types = bound(
                    st.multiselect,
                    "Types of districts to include",
                    TYPE_LABELS,
                    key="district_types",
                    placeholder="All district types",
                    help=TYPE_HELP,
                )
                if selected_types:
                    df = df.filter(pl.col("District type").is_in(selected_types))

                selected_districts = bound(
                    st.multiselect,
                    "Only these districts",
                    options(df, "Name"),
                    key="districts",
                    placeholder="All districts",
                )
                if selected_districts:
                    df = df.filter(pl.col("Name").is_in(selected_districts))

                min_enrollment = bound(
                    st.number_input,
                    f"At least this many students in {most_recent_year}",
                    min_value=0,
                    step=500,
                    key="min_enrollment",
                )
                df = df.filter(pl.col(ENR_NOW) >= min_enrollment)

            with (
                left,
                section(
                    "Show only districts that changed",
                    "rule",
                    "Set a metric to Up or Down to keep only districts that moved that way, "
                    "for example enrollment up and teachers down.",
                ),
            ):
                rule_horizon = bound(
                    st.radio,
                    "Measure the change over",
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
                            f"Condition {i + 1}: metric",
                            MEASURES,
                            key=f"rule_{i}_measure",
                            on_change=to_custom,
                        )
                        rule_direction = bound(
                            st.radio,
                            f"Condition {i + 1}: direction",
                            DIRECTIONS,
                            horizontal=True,
                            key=f"rule_{i}_direction",
                            on_change=to_custom,
                            label_visibility="collapsed",
                        )
                    if rule_direction != "Any":
                        rules.append((measure, rule_direction))

        with right:
            with section(
                "Choose what columns the table shows",
                "view_column",
                "Add topics, pick which past years to compare with, and which "
                "calculations and extra columns to show.",
            ):
                topics = bound(
                    st.multiselect,
                    "Topics to show",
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
                    extra_cols = [
                        c for c in EXTRA_COLS if bound(st.checkbox, c, key=f"show_{c}")
                    ]

            with (
                right,
                section(
                    "Sort the table",
                    "sort",
                    "Pick any column in the table to rank by, and which way.",
                ),
            ):
                # Group columns by topic; current enrollment is always shown for context
                metric_cols = [ENR_NOW]
                for m in topics:
                    metric_cols += [f"{m}, {most_recent_year}"] + [
                        f"{m}, {h}{s}" for h in horizons for s in suffixes
                    ]
                metric_cols = list(dict.fromkeys(metric_cols))
                # A column that's no longer shown can't be sorted on; fall back to enrollment
                if current("sort_by") not in metric_cols:
                    st.session_state.sort_by = ENR_NOW
                sort_by = bound(
                    st.selectbox,
                    "Sort districts by",
                    metric_cols,
                    key="sort_by",
                    on_change=to_custom,
                )
                order = bound(
                    st.radio,
                    "Sort order",
                    ORDERS,
                    horizontal=True,
                    key="order",
                    on_change=to_custom,
                )

    if any(col for col in metric_cols if "fte" in col.lower()):

        st.warning(
            "Staffing data is supressed in the data source due to data quality concerns for Tennessee districts for school years 2025-26 (most recent) and 2024-25 (1 year ago); New Mexico districts for school year 2025-26 (most recent); Illinois districts in school year 2020-21 (5 years ago); Utah in school years 2020-21 (5 years ago) and 2015-16 (10 years ago); Wyoming in school year 2015-16 (10 years ago).",
            title="Some staffing data (Total FTEs and Teacher FTEs) supressed.",
            icon=":material/warning:",
        )

    # The summary sentence and totals share the settings' width and left edge. They're
    # filled in after the search box below, so they include its filter.
    overview_slot = st.container()

view = VIEWS.get(view_name)
rule_cols = [f"{m}, {rule_horizon} change" for m, _ in rules]
for (_, rule_direction), col in zip(rules, rule_cols):
    df = df.filter(pl.col(col) > 0 if rule_direction == "Up" else pl.col(col) < 0)

# Search row and table come after the summary and totals (see overview_slot)
with st.container(horizontal=True, vertical_alignment="bottom"):
    search = bound(
        st.text_input,
        "Search by district name",
        key="search",
        type="search",
        live="300ms",
        icon=":material/search:",
        placeholder="Search by district name",
        label_visibility="collapsed",
        width=420,
    )
    st.space("stretch")
    actions_slot = st.container(horizontal=True, width="content")
if search:
    df = df.filter(
        pl.col("Name").str.to_lowercase().str.contains(search.lower(), literal=True)
    )

# Sort before selecting, so the sort column doesn't have to be shown
df = df.sort(sort_by, descending=order == "Descending", nulls_last=True)
shown = df.select(ID_COLS + extra_cols + metric_cols)

shown_flat = shown  # district type is still plain text here, for export

if "District type" in extra_cols:
    shown = shown.with_columns(pl.concat_list("District type"))


def join_names(items: list[str], noun: str, limit: int = 4) -> str:
    """ "A", "A and B", "A, B and C"; a count once the list gets long."""
    if len(items) > limit:
        return f"{len(items)} {noun}"
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


def sort_phrase() -> str:
    measure_name, part = sort_by.split(", ", 1)
    measure = lower_first(measure_name)
    descending = order == "Descending"
    if part == most_recent_year:
        return (
            f"{'highest' if descending else 'lowest'} {measure} in {most_recent_year}"
        )
    horizon, kind = part.split(" ", 1)
    if kind == "ago":
        return (
            f"{'highest' if descending else 'lowest'} {measure} "
            f"{horizon_label(horizon)} ago"
        )
    pct = "% " if kind == "% change" else ""
    direction = "increase" if descending else "decrease"
    return f"largest {pct}{direction} in {measure} over {horizon_label(horizon)}"


def describe_settings(n_districts: int) -> str:
    """Every filter, condition and sort that shapes the table, as one sentence."""
    # Both kinds of regular district read as just "regular"; only one of them is spelled out
    standalone, union_member = REGULAR_TYPES
    has_standalone = standalone in selected_types
    has_union_member = union_member in selected_types
    kinds = (["regular"] if has_standalone or has_union_member else []) + [
        t.lower() for t in selected_types if t not in REGULAR_TYPES
    ]
    plural = "s" if n_districts != 1 else ""
    if len(kinds) > 4:
        text = f"Showing **{n_districts:,} district{plural}** of {len(kinds)} types"
    else:
        kind = f"{join_names(kinds, 'types')} " if kinds else ""
        text = f"Showing **{n_districts:,} {kind}district{plural}**"
    if has_standalone and not has_union_member:
        text += " (excluding those that are part of a supervisory union)"
    elif has_union_member and not has_standalone:
        text += (
            " that are part of a supervisory union"
            if len(kinds) == 1
            else " (regular ones only where part of a supervisory union)"
        )
    if min_enrollment:
        text += f" with **{min_enrollment:,}+ students**"
    # Broadest place first; each later one narrows the one before it.
    # (article, bolded place) so "the" stays outside the bold
    places = []
    if selected_states:
        places.append(("", join_names(selected_states, "states")))
    if selected_markets:
        areas = "coverage area" if len(selected_markets) == 1 else "coverage areas"
        places.append(("the ", f"{join_names(selected_markets, 'markets')} {areas}"))
    if selected_metros:
        areas = "metro area" if len(selected_metros) == 1 else "metro areas"
        places.append(("the ", f"{join_names(selected_metros, 'metro areas')} {areas}"))
    if selected_counties:
        places.append(("", join_names(selected_counties, "counties")))
    for i, (article, place) in enumerate(places):
        text += f"{' in' if i == 0 else ', within'} {article}**{place}**"
    if selected_districts:
        text += f" (**{summarize(selected_districts, 'selected districts', 2)}**)"
    if search:
        escaped = "".join(f"\\{c}" if c in "\\*_`[]<>#~|" else c for c in search)
        text += f' with names matching "**{escaped}**"'
    if rules:
        moves = " and ".join(
            f"{lower_first(m)} {'rose' if d == 'Up' else 'fell'}" for m, d in rules
        )
        text += f", where **{moves} over {horizon_label(rule_horizon)}**"
    return text + f", sorted by **{sort_phrase()}**."


# The settings summary gets a row of its own
with overview_slot:
    st.markdown(describe_settings(shown.height))
    st.caption(
        "Statistics and table reflect the current selection. "
        "Hover on :material/help: for more statistics."
    )
share_query = urlencode(
    [(k, v) for k in st.query_params for v in st.query_params.get_all(k)]
)
base_url = st.context.url or ""
share_url = f"{base_url}?{share_query}" if share_query else base_url

with (
    actions_slot,
    st.popover("Download or share", icon=":material/download:", type="tertiary"),
):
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
        else shown_flat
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
    st.caption("Copy a link to this view, with the current filters, columns and sort")
    st.code(share_url, language=None, wrap_lines=True)

with custom_link_slot:
    st.caption("Copy this link to share every setting below and your location")
    st.code(share_url, language=None, wrap_lines=True)
# A tile for the district count and every topic, selected topics first
tiles = total_tiles(
    df, list(dict.fromkeys(["Enrollment", *topics, *MEASURES])), horizons
)
with (
    overview_slot,
    st.container(horizontal=True, wrap=False, gap="small"),
):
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
