"""U.S. public school district enrollment and staffing trends (FY26 vs 1, 5 and 10 years earlier).

Run with: uv run streamlit run app.py
Source: RESEARCH_DIVISION.NCES_CCD.SCHOOL_DISTRICTS (NCES Common Core of Data, LEA universe survey).
"""

import os
import re

import altair as alt
import polars as pl
import streamlit as st

SOURCE_TABLE = "RESEARCH_DIVISION.NCES_CCD.SCHOOL_DISTRICTS"
CONNECTION_NAME = os.environ.get("SNOWFLAKE_CONNECTION_NAME", "default")

# FY26 is the 2025-26 school year; each horizon is a fixed school year before it.
CURRENT_YEAR = "2025-2026"
HORIZONS = {1: "2024-2025", 5: "2020-2021", 10: "2015-2016"}
YEAR_LABELS = {"NOW": "2025-26", "1Y": "2024-25", "5Y": "2020-21", "10Y": "2015-16"}

TYPE_LABELS = {
    "1": "Regular",
    "2": "Regular (supervisory union)",
    "7": "Independent charter",
}
REGULAR_TYPES = ["Regular", "Regular (supervisory union)"]
CHARTER_TYPE = "Independent charter"
TYPE_COLORS = ["#4c78a8", "#72b7b2", "#f58518"]  # same order as TYPE_LABELS

# metric key -> source column
METRICS = {
    "ENR": "TOTAL_STUDENT_COUNT",
    "TCH": "TEACHER_FTE",
    "FTE": "TOTAL_FTE",
    "PTR": "STUDENT_TEACHER_RATIO",
}

st.set_page_config(page_title="School District Enrollment & Staffing", layout="wide")


# ---------------------------------------------------------------- name cleanup

ACRONYMS = {
    "ISD",
    "CISD",
    "MISD",
    "USD",
    "CUSD",
    "JUSD",
    "UHSD",
    "UESD",
    "CSD",
    "SD",
    "UFSD",
    "CCSD",
    "PSD",
    "ESD",
    "HSD",
    "SAU",
    "RSU",
    "MSAD",
    "KIPP",
    "STEM",
    "II",
    "III",
    "IV",
    "VI",
    "VII",
    "VIII",
    "IX",
    "XI",
    "XII",
}
SMALL_WORDS = {"of", "the", "and", "at", "in", "for", "on", "a", "an", "to", "by"}


def _fix_word(word: str, first: bool) -> str:
    lower = word.lower()
    if lower.upper() in ACRONYMS:
        return lower.upper()
    if any(ch.isdigit() for ch in word):
        return word.upper()  # e.g. "12j" -> "12J"
    if lower in SMALL_WORDS and not first:
        return lower
    if lower.startswith("mc") and len(lower) > 2:
        return "Mc" + lower[2:].capitalize()
    if len(lower) > 2 and lower[1] == "'":
        return lower[0].upper() + "'" + lower[2:].capitalize()  # O'Neill
    return lower[0].upper() + lower[1:]


def title_case(name: str | None) -> str | None:
    if not name:
        return name
    pos = {"i": 0}

    def repl(m: re.Match) -> str:
        out = _fix_word(m.group(0), pos["i"] == 0)
        pos["i"] += 1
        return out

    return re.sub(r"[A-Za-z0-9']+", repl, name)


# ---------------------------------------------------------------- data


def _pivot_sql() -> str:
    years = {"NOW": CURRENT_YEAR} | {f"{h}Y": y for h, y in HORIZONS.items()}
    year_list = ", ".join(f"'{y}'" for y in years.values())
    cols = []
    for key, src in METRICS.items():
        cast = "INT" if key == "ENR" else "FLOAT"
        for suffix, year in years.items():
            cols.append(
                f"    MAX(IFF(SCHOOL_YEAR = '{year}', {src}, NULL))::{cast} AS {key}_{suffix}"
            )
    return f"""SELECT
    LEA_ID,
    MAX(IFF(SCHOOL_YEAR = '{CURRENT_YEAR}', NAME, NULL)) AS NAME,
    MAX(IFF(SCHOOL_YEAR = '{CURRENT_YEAR}', CITY, NULL)) AS CITY,
    MAX(IFF(SCHOOL_YEAR = '{CURRENT_YEAR}', STATE, NULL)) AS STATE,
    MAX(IFF(SCHOOL_YEAR = '{CURRENT_YEAR}', LEA_TYPE_CODE, NULL)) AS TYPE_CODE,
{",\n".join(cols)}
FROM {SOURCE_TABLE}
WHERE
    SCHOOL_YEAR IN ({year_list})
GROUP BY
    LEA_ID
HAVING
    MAX(IFF(SCHOOL_YEAR = '{CURRENT_YEAR}', LEA_TYPE_CODE, NULL)) IN ('1', '2', '7')"""


@st.cache_data(ttl=24 * 3600, show_spinner="Loading district data from Snowflake...")
def load_districts() -> pl.DataFrame:
    """One row per FY26 district with each metric at the four time points.

    Identifiers and district type come from the current year; a district missing
    from an earlier year has nulls for that year.
    """
    conn = st.connection(CONNECTION_NAME, type="snowflake")
    df = pl.from_pandas(conn.query(_pivot_sql(), ttl=24 * 3600))
    df = df.with_columns(
        pl.col("NAME").map_elements(title_case, return_dtype=pl.String),
        pl.col("TYPE_CODE").replace_strict(TYPE_LABELS).alias("TYPE"),
    )
    return add_changes(df)


def add_changes(df: pl.DataFrame) -> pl.DataFrame:
    """Absolute and % change vs each horizon, computed against that horizon's own value."""
    exprs = []
    for key in METRICS:
        for h in HORIZONS:
            then = pl.col(f"{key}_{h}Y")
            chg = pl.col(f"{key}_NOW") - then
            exprs.append(chg.alias(f"{key}_CHG_{h}Y"))
            exprs.append(
                pl.when(then > 0)
                .then(chg / then)
                .otherwise(None)
                .alias(f"{key}_PCT_{h}Y")
            )
    return df.with_columns(exprs)


# ---------------------------------------------------------------- formatting helpers


def fmt_millions(v: float) -> str:
    return f"{v / 1e6:,.2f}M"


def fmt_count(v: float) -> str:
    return f"{v:,.0f}"


def delta_line(label: str, now: float, then: float | None, fmt) -> str:
    if then is None or then == 0:
        return f"vs {label}: n/a"
    chg = now - then
    pct = chg / then
    color = "green" if chg > 0 else "red" if chg < 0 else "gray"
    sign = "+" if chg > 0 else "-" if chg < 0 else ""
    return f":{color}[{sign}{fmt(abs(chg))} ({pct:+.1%})] vs {label}"


def type_badges(df: pl.DataFrame) -> pl.DataFrame:
    """Wrap TYPE in a one-item list so it renders as a colored badge."""
    return df.with_columns(pl.concat_list(pl.col("TYPE")).alias("TYPE"))


def column_config(df: pl.DataFrame) -> dict:
    cfg = {
        "NAME": st.column_config.TextColumn("District", pinned=True),
        "CITY": st.column_config.TextColumn("City"),
        "STATE": st.column_config.TextColumn("State"),
        "TYPE": st.column_config.MultiselectColumn(
            "Type", options=list(TYPE_LABELS.values()), color=TYPE_COLORS
        ),
    }
    names = {"ENR": "Enrollment", "TCH": "Teacher FTE"}
    for col in df.columns:
        m = re.fullmatch(r"(ENR|TCH)_(NOW|1Y|5Y|10Y|CHG_\d+Y|PCT_\d+Y)", col)
        if not m:
            continue
        key, part = m.groups()
        base = names[key]
        num_fmt = "localized" if key == "ENR" else "%.1f"
        if part == "NOW":
            cfg[col] = st.column_config.NumberColumn(
                f"{base} {YEAR_LABELS['NOW']}", format=num_fmt
            )
        elif part in YEAR_LABELS:
            cfg[col] = st.column_config.NumberColumn(
                f"{base} {YEAR_LABELS[part]}", format=num_fmt
            )
        elif part.startswith("CHG"):
            h = part.split("_")[1]
            cfg[col] = st.column_config.NumberColumn(
                f"{base} chg {h.lower()}", format=num_fmt
            )
        else:
            h = part.split("_")[1]
            cfg[col] = st.column_config.NumberColumn(
                f"{base} % chg {h.lower()}", format="percent"
            )
    return cfg


def show_table(
    df: pl.DataFrame, columns: list[str], key: str, top_n: int, file_name: str
):
    """Sortable top-N table plus a CSV download of the full ranked list."""
    full = df.select(columns)
    shown = type_badges(full.head(top_n))
    st.dataframe(
        shown,
        column_config=column_config(shown),
        hide_index=True,
        width="stretch",
        key=f"tbl-{key}",
    )
    st.download_button(
        f"Download CSV ({full.height:,} districts)",
        full.write_csv().encode("utf-8"),
        file_name=file_name,
        mime="text/csv",
        key=f"dl-{key}",
    )


def bar_chart(df: pl.DataFrame, field: str, title: str, is_pct: bool):
    data = df.select("NAME", "STATE", "TYPE", field).with_columns(
        (pl.col("NAME") + ", " + pl.col("STATE")).alias("LABEL")
    )
    axis_fmt = ".0%" if is_pct else ",.0f"
    chart = (
        alt.Chart(data.to_pandas())
        .mark_bar()
        .encode(
            x=alt.X(f"{field}:Q", title=title, axis=alt.Axis(format=axis_fmt)),
            y=alt.Y("LABEL:N", sort=None, title=None),
            color=alt.Color(
                "TYPE:N",
                title="District type",
                scale=alt.Scale(domain=list(TYPE_LABELS.values()), range=TYPE_COLORS),
            ),
            tooltip=[
                alt.Tooltip("NAME:N", title="District"),
                alt.Tooltip("STATE:N", title="State"),
                alt.Tooltip("TYPE:N", title="Type"),
                alt.Tooltip(
                    f"{field}:Q", title=title, format=".1%" if is_pct else ",.0f"
                ),
            ],
        )
        .properties(height=max(240, 22 * data.height))
    )
    st.altair_chart(chart, width="stretch")


# ---------------------------------------------------------------- sidebar

df_all = load_districts()

with st.sidebar:
    st.header("Filters")
    states = st.multiselect(
        "State", sorted(df_all["STATE"].drop_nulls().unique()), placeholder="All states"
    )
    types = st.multiselect(
        "District type", list(TYPE_LABELS.values()), default=list(TYPE_LABELS.values())
    )
    separate = st.toggle(
        "Rank regular districts and charters separately",
        value=True,
        help="When on, each ranked view has a Regular / Charter switch.",
    )
    min_ranked = st.number_input(
        "Min current enrollment (ranked views)", min_value=0, value=5000, step=500
    )
    min_summary = st.number_input(
        "Min current enrollment (summary totals)", min_value=0, value=500, step=100
    )
    top_n = st.number_input("Top N", min_value=5, max_value=200, value=20, step=5)
    horizon = st.segmented_control(
        "Comparison horizon (bar charts)",
        options=[1, 5, 10],
        default=10,
        required=True,
        format_func=lambda h: f"{h} yr",
    )
    st.caption(
        f"FY26 = {YEAR_LABELS['NOW']} school year; compared with "
        f"{YEAR_LABELS['1Y']}, {YEAR_LABELS['5Y']} and {YEAR_LABELS['10Y']}. "
        "Source: NCES Common Core of Data."
    )

df = df_all
if states:
    df = df.filter(pl.col("STATE").is_in(states))
df = df.filter(pl.col("TYPE").is_in(types))


def group_picker(key: str) -> pl.DataFrame:
    """Apply the Regular/Charter split for a ranked view when separation is on."""
    if not separate:
        return df
    group = st.segmented_control(
        "District group",
        ["Regular districts", "Independent charters"],
        default="Regular districts",
        required=True,
        key=f"grp-{key}",
    )
    wanted = REGULAR_TYPES if group == "Regular districts" else [CHARTER_TYPE]
    return df.filter(pl.col("TYPE").is_in(wanted))


ID_COLS = ["NAME", "CITY", "STATE", "TYPE"]
ENR_COLS = (
    ID_COLS
    + ["ENR_NOW", "ENR_1Y", "ENR_5Y", "ENR_10Y"]
    + [f"ENR_{kind}_{h}Y" for h in HORIZONS for kind in ("CHG", "PCT")]
)

# ---------------------------------------------------------------- page

st.title("U.S. Public School District Enrollment & Staffing")
st.caption(
    "FY26 (2025-26) compared with 1, 5 and 10 years earlier. All changes are computed "
    "in the dashboard from each year's reported values; % change uses the comparison "
    "year as its base."
)

tabs = st.tabs(
    [
        "Summary",
        "Enrollment decliners",
        "Enrollment gainers",
        "Teacher declines",
        "Enrollment up, teachers down",
    ]
)

# ---- View 1: summary callouts
with tabs[0]:
    summary = df.filter(pl.col("ENR_NOW") >= min_summary)
    sections = [
        ("Regular Districts", REGULAR_TYPES, True),
        ("Independent Charters", [CHARTER_TYPE], False),
    ]
    for title, sect_types, staff_in_millions in sections:
        part = summary.filter(pl.col("TYPE").is_in(sect_types))
        st.subheader(title)
        st.caption(
            f"{part.height:,} districts with at least {min_summary:,} students in FY26. "
            "Earlier-year totals sum the same districts; districts not reporting in a year "
            "are omitted from that year's total."
        )
        if part.height == 0:
            st.info("No districts match the current filters.")
            continue
        cards = [
            ("Total students", "ENR", fmt_millions),
            (
                "Total teachers (FTE)",
                "TCH",
                fmt_millions if staff_in_millions else fmt_count,
            ),
            (
                "Total staff (FTE)",
                "FTE",
                fmt_millions if staff_in_millions else fmt_count,
            ),
        ]
        for col, (label, key, fmt) in zip(st.columns(3), cards):
            totals = {s: part[f"{key}_{s}"].sum() for s in ("NOW", "1Y", "5Y", "10Y")}
            with col, st.container(border=True):
                st.metric(
                    label,
                    fmt(totals["NOW"]),
                    chart_data=[
                        totals["10Y"],
                        totals["5Y"],
                        totals["1Y"],
                        totals["NOW"],
                    ],
                    chart_type="line",
                    help="Sparkline: 2015-16, 2020-21, 2024-25, 2025-26",
                )
                for h in HORIZONS:
                    st.markdown(
                        delta_line(
                            f"{YEAR_LABELS[f'{h}Y']} ({h}y)",
                            totals["NOW"],
                            totals[f"{h}Y"],
                            fmt,
                        )
                    )
    st.caption(
        f"Ranking rule: none (totals). Minimum current enrollment: {min_summary:,}. "
        "Students shown in millions; charter staff shown as raw FTE counts."
    )


def ranked_pair(view: str, base: pl.DataFrame, direction: str, abs_min: int):
    """Abs and % enrollment change tables (10y) plus a bar chart of the selected measure."""
    sign = -1 if direction == "decline" else 1
    moved = base.filter((pl.col("ENR_CHG_10Y") * sign) > 0)

    abs_rank = moved.filter(pl.col("ENR_NOW") >= abs_min).sort(
        "ENR_CHG_10Y", descending=sign > 0, nulls_last=True
    )
    pct_rank = moved.filter(
        pl.col("ENR_NOW") >= min_ranked, pl.col("ENR_PCT_10Y").is_not_null()
    ).sort("ENR_PCT_10Y", descending=sign > 0)
    word = "declines" if sign < 0 else "increases"
    abs_min_txt = (
        f"minimum {abs_min:,} current students" if abs_min else "no enrollment minimum"
    )

    left, right = st.columns(2)
    with left:
        st.markdown(f"**Largest absolute student {word}, 10 years**")
        show_table(abs_rank, ENR_COLS, f"{view}-abs", top_n, f"{view}_abs_10y.csv")
    with right:
        st.markdown(f"**Largest % student {word}, 10 years**")
        show_table(pct_rank, ENR_COLS, f"{view}-pct", top_n, f"{view}_pct_10y.csv")

    measure = st.radio(
        "Bar chart measure",
        ["Absolute change", "% change"],
        horizontal=True,
        key=f"m-{view}",
    )
    is_pct = measure == "% change"
    field = f"ENR_{'PCT' if is_pct else 'CHG'}_{horizon}Y"
    pool = base.filter((pl.col(field) * sign) > 0)
    pool = pool.filter(pl.col("ENR_NOW") >= (min_ranked if is_pct else abs_min))
    bars = pool.sort(field, descending=sign > 0).head(top_n)
    st.markdown(f"**Top {top_n} by {measure.lower()} in enrollment, {horizon} years**")
    bar_chart(
        bars,
        field,
        f"Enrollment {measure.lower()} vs {YEAR_LABELS[f'{horizon}Y']}",
        is_pct,
    )

    st.caption(
        f"Ranking rule: tables rank by 10-year enrollment change ({YEAR_LABELS['10Y']} to "
        f"{YEAR_LABELS['NOW']}), absolute table with {abs_min_txt}, % table with minimum "
        f"{min_ranked:,} current students. The bar chart ranks by the selected measure over the "
        f"sidebar horizon ({horizon} years) with the same minimums. Districts without a value "
        "in the comparison year are excluded."
    )


# ---- View 2: decliners
with tabs[1]:
    ranked_pair("decliners", group_picker("decliners"), "decline", abs_min=min_ranked)

# ---- View 3: gainers
with tabs[2]:
    st.caption(
        "Charter districts are flagged in orange; they appear often among the fastest growers."
    )
    ranked_pair("gainers", group_picker("gainers"), "gain", abs_min=0)

# ---- View 4: teacher staffing declines
with tabs[3]:
    base = group_picker("teachers")
    tch_cols = ID_COLS + [
        "ENR_NOW",
        "TCH_NOW",
        "TCH_1Y",
        "TCH_5Y",
        "TCH_10Y",
        "TCH_CHG_1Y",
        "TCH_PCT_1Y",
        "TCH_CHG_5Y",
        "TCH_PCT_5Y",
    ]
    fell = base.filter(pl.col("TCH_CHG_5Y") < 0)
    abs_rank = fell.sort("TCH_CHG_5Y")
    pct_rank = fell.filter(pl.col("ENR_NOW") >= min_ranked).sort("TCH_PCT_5Y")
    left, right = st.columns(2)
    with left:
        st.markdown("**Largest absolute teacher FTE decreases, 5 years**")
        show_table(abs_rank, tch_cols, "tch-abs", top_n, "teacher_abs_5y.csv")
    with right:
        st.markdown("**Largest % teacher FTE decreases, 5 years**")
        show_table(pct_rank, tch_cols, "tch-pct", top_n, "teacher_pct_5y.csv")
    st.caption(
        f"Ranking rule: 5-year change in teacher FTEs ({YEAR_LABELS['5Y']} to {YEAR_LABELS['NOW']}). "
        f"Absolute table has no enrollment minimum; % table requires at least {min_ranked:,} "
        "current students. This view uses a fixed 5-year horizon."
    )

# ---- View 5: enrollment up, teachers down
with tabs[4]:
    base = group_picker("updown")
    eligible = base.filter(
        pl.col("ENR_NOW") >= min_ranked,
        pl.col("ENR_PCT_5Y").is_not_null(),
        pl.col("TCH_PCT_5Y").is_not_null(),
    )
    hits = eligible.filter(pl.col("ENR_CHG_5Y") > 0, pl.col("TCH_CHG_5Y") < 0).sort(
        "TCH_CHG_5Y"
    )
    st.markdown(
        f"**{hits.height:,} districts grew enrollment while losing teachers over 5 years**"
    )
    left, right = st.columns([3, 2])
    with left:
        cols = ID_COLS + [
            "ENR_NOW",
            "ENR_CHG_5Y",
            "ENR_PCT_5Y",
            "TCH_NOW",
            "TCH_5Y",
            "TCH_CHG_5Y",
        ]
        show_table(hits, cols, "updown", top_n, "enrollment_up_teachers_down_5y.csv")
    with right:
        pts = eligible.select(
            "NAME", "STATE", "TYPE", "ENR_PCT_5Y", "TCH_PCT_5Y", "ENR_NOW"
        ).to_pandas()
        if len(pts):
            # Clip axes to the 1st-99th percentile so a few outliers don't flatten the cloud.
            x_lo, x_hi = eligible["ENR_PCT_5Y"].quantile(0.01), eligible[
                "ENR_PCT_5Y"
            ].quantile(0.99)
            y_lo, y_hi = eligible["TCH_PCT_5Y"].quantile(0.01), eligible[
                "TCH_PCT_5Y"
            ].quantile(0.99)
            x_dom = [min(x_lo, -0.05), max(x_hi, 0.05)]
            y_dom = [min(y_lo, -0.05), max(y_hi, 0.05)]
            quadrant = (
                alt.Chart(
                    pl.DataFrame(
                        {"x": [0.0], "x2": [x_dom[1]], "y": [y_dom[0]], "y2": [0.0]}
                    ).to_pandas()
                )
                .mark_rect(color="#e45756", opacity=0.08)
                .encode(x="x:Q", x2="x2", y="y:Q", y2="y2")
            )
            points = (
                alt.Chart(pts)
                .mark_circle(size=28, opacity=0.6)
                .encode(
                    x=alt.X(
                        "ENR_PCT_5Y:Q",
                        title="Enrollment % change, 5y",
                        scale=alt.Scale(domain=x_dom, clamp=True),
                        axis=alt.Axis(format=".0%"),
                    ),
                    y=alt.Y(
                        "TCH_PCT_5Y:Q",
                        title="Teacher FTE % change, 5y",
                        scale=alt.Scale(domain=y_dom, clamp=True),
                        axis=alt.Axis(format=".0%"),
                    ),
                    color=alt.Color(
                        "TYPE:N",
                        title="District type",
                        scale=alt.Scale(
                            domain=list(TYPE_LABELS.values()), range=TYPE_COLORS
                        ),
                    ),
                    tooltip=[
                        alt.Tooltip("NAME:N", title="District"),
                        alt.Tooltip("STATE:N", title="State"),
                        alt.Tooltip("ENR_NOW:Q", title="Enrollment", format=","),
                        alt.Tooltip(
                            "ENR_PCT_5Y:Q", title="Enrollment % chg", format=".1%"
                        ),
                        alt.Tooltip(
                            "TCH_PCT_5Y:Q", title="Teacher % chg", format=".1%"
                        ),
                    ],
                )
            )
            rules = alt.Chart(pl.DataFrame({"z": [0.0]}).to_pandas())
            chart = (
                quadrant
                + points
                + rules.mark_rule(color="gray").encode(x="z:Q")
                + rules.mark_rule(color="gray").encode(y="z:Q")
            )
            st.altair_chart(chart.properties(height=460), width="stretch")
            st.caption(
                "Shaded quadrant: enrollment up, teachers down. Axes clipped to the 1st-99th percentile."
            )
    st.caption(
        f"Ranking rule: districts with enrollment growth and a teacher FTE decline from "
        f"{YEAR_LABELS['5Y']} to {YEAR_LABELS['NOW']}, sorted by largest teacher FTE loss. "
        f"Minimum {min_ranked:,} current students. Fixed 5-year horizon."
    )
