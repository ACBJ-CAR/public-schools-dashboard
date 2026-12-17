import polars as pl
import snowflake.snowpark.functions as F
import streamlit as st
from snowflake.snowpark import Column, Window

# Reads [connections.snowflake] from Streamlit secrets (e.g. on Streamlit Community
# Cloud); locally, with no secrets, it falls back to the default connection in
# ~/.snowflake/connections.toml
session = st.connection("snowflake").session()


SCHOOL_DISTRICT_TABLE = session.table("research_division.nces_ccd.school_districts")
ZIP_COUNTIES_TABLE = session.table("research_division.acbj.zip_counties")
COUNTIES_TABLE = session.table("research_division.acbj.counties")
STATES_TABLE = session.table("research_division.acbj.states")
CBSAS_TABLE = session.table("research_division.acbj.cbsas")
MARKETS_TABLE = session.table("research_division.acbj.markets")
COVERAGE_COMPONENTS_TABLE = session.table(
    "research_division.acbj.coverage_area_components"
)
# The national market covers every state, so it would match every district
NATIONAL_MARKET = "bizjournals"


def zip_geo_df():
    """One row per ZIP: its main county (largest population share) and metro area."""
    zip_partition = Window.partition_by("zip_code").order_by(
        F.col("population_share").desc_nulls_last()
    )
    zip_county = (
        ZIP_COUNTIES_TABLE.with_column("rn", F.row_number().over(zip_partition))
        .filter(F.col("rn") == 1)
        .select("zip_code", "county_fips")
    )
    counties = COUNTIES_TABLE.select(
        "county_fips", "state_fips", "cbsa_code", F.col("name").alias("county_name")
    )
    states = STATES_TABLE.select("state_fips", "postal_code")
    metros = CBSAS_TABLE.filter(F.col("cbsa_type") == "metro").select(
        "cbsa_code", F.col("name").alias("msa_name")
    )
    return (
        zip_county.join(counties, on="county_fips", how="left")
        .join(states, on="state_fips", how="left")
        .join(metros, on="cbsa_code", how="left")
        .select(
            "zip_code",
            "county_fips",
            F.concat_ws(F.lit(", "), "county_name", "postal_code").alias('"County"'),
            F.col("msa_name").alias('"Metro area"'),
        )
    )


def district_markets_df(districts):
    """Markets whose default coverage area includes each district's county or state.

    A district can sit in more than one market, so they come back "|"-separated.
    """
    components = (
        MARKETS_TABLE.join(
            COVERAGE_COMPONENTS_TABLE,
            (F.col("slug") == F.col("market_slug"))
            & (F.col("area_type") == F.col("default_area_type")),
        )
        .filter(F.col("slug") != NATIONAL_MARKET)
        .select(F.col("name").alias("market"), "geo_type", "geo_code")
    )
    return (
        districts.select("lea_id", "county_fips")
        .join(
            components,
            (
                (F.col("geo_type") == "county")
                & (F.col("geo_code") == F.col("county_fips"))
            )
            | (
                (F.col("geo_type") == "state")
                & (F.col("geo_code") == F.substring("county_fips", 1, 2))
            ),
        )
        .group_by("lea_id")
        .agg(
            F.listagg("market", "|", is_distinct=True)
            .within_group("market")
            .alias("markets")
        )
    )


@st.cache_data(scope="global")
def school_years():
    return [
        row["SCHOOL_YEAR"]
        for row in SCHOOL_DISTRICT_TABLE.select("SCHOOL_YEAR")
        .distinct()
        .order_by(F.col("SCHOOL_YEAR").desc_nulls_last())
        .collect()
    ]


def years_before(school_year: str, n: int) -> str | None:
    """The school year n years before, e.g. ("2025-2026", 5) -> "2020-2021", if loaded."""
    start = int(school_year[:4]) - n
    target = f"{start}-{start + 1}"
    return target if target in school_years() else None


most_recent_year = school_years()[0]
one_year_ago = years_before(most_recent_year, 1)
five_years_ago = years_before(most_recent_year, 5)
ten_years_ago = years_before(most_recent_year, 10)


def most_recent_value(col_name: str):
    return F.max(
        F.when(F.col("school_year") == school_years()[0], F.col(col_name))
    ).alias(col_name)


def year_spread(col_name: str, alias: str) -> list[Column]:
    recent_expr = F.max(
        F.when(F.col("SCHOOL_YEAR") == most_recent_year, F.col(col_name))
    )
    one_yr_expr = F.max(F.when(F.col("SCHOOL_YEAR") == one_year_ago, F.col(col_name)))
    five_yr_expr = F.max(
        F.when(F.col("SCHOOL_YEAR") == five_years_ago, F.col(col_name))
    )
    ten_yr_expr = F.max(F.when(F.col("SCHOOL_YEAR") == ten_years_ago, F.col(col_name)))

    change_1y = recent_expr - one_yr_expr
    change_5y = recent_expr - five_yr_expr
    change_10y = recent_expr - ten_yr_expr

    pct_1y = F.when(
        one_yr_expr.is_not_null() & (one_yr_expr != 0),
        (recent_expr - one_yr_expr) / one_yr_expr,
    )
    pct_5y = F.when(
        five_yr_expr.is_not_null() & (five_yr_expr != 0),
        (recent_expr - five_yr_expr) / five_yr_expr,
    )
    pct_10y = F.when(
        ten_yr_expr.is_not_null() & (ten_yr_expr != 0),
        (recent_expr - ten_yr_expr) / ten_yr_expr,
    )

    return [
        recent_expr.alias(f"{alias}, {most_recent_year}"),
        one_yr_expr.alias(f"{alias}, 1y ago"),
        five_yr_expr.alias(f"{alias}, 5y ago"),
        ten_yr_expr.alias(f"{alias}, 10y ago"),
        change_1y.alias(f"{alias}, 1y change"),
        pct_1y.alias(f"{alias}, 1y % change"),
        change_5y.alias(f"{alias}, 5y change"),
        pct_5y.alias(f"{alias}, 5y % change"),
        change_10y.alias(f"{alias}, 10y change"),
        pct_10y.alias(f"{alias}, 10y % change"),
    ]


@st.cache_data(scope="global")
def load_school_districts_df():

    school_year_partition = Window.partition_by("lea_id").order_by(
        F.col("school_year").desc()
    )

    basic_col = {
        "NAME": '"Name"',
        "CITY": '"City"',
        "STATE": '"State"',
        "ZIP": '"ZIP Code"',
        "LEA_TYPE": '"LEA Type"',
    }

    basic_cte = (
        SCHOOL_DISTRICT_TABLE.with_column(
            "rn", F.row_number().over(school_year_partition)
        )
        .filter(F.col("rn") == 1)
        .select("lea_id", *basic_col.keys())
        .join(zip_geo_df(), on=F.col("ZIP") == F.col("zip_code"), how="left")
        .drop("zip_code")
    )
    basic_cte = (
        basic_cte.join(district_markets_df(basic_cte), on="lea_id", how="left")
        .join(
            STATES_TABLE.select("postal_code", F.col("name").alias('"State name"')),
            on=F.col("STATE") == F.col("postal_code"),
            how="left",
        )
        .drop("county_fips", "postal_code")
        .rename({**basic_col, "MARKETS": '"Markets"'})
    )

    data_cte = (
        SCHOOL_DISTRICT_TABLE.with_column(
            "OPERATIONAL_NON_CHARTER_SCHOOLS",
            F.col("OPERATIONAL_SCHOOLS_COUNT") - F.col("OPERATIONAL_CHARTER_SCHOOLS"),
        )
        .group_by("lea_id")
        .agg(
            *year_spread("TOTAL_STUDENT_COUNT_EXCLUDING_ADULT_ED", "Enrollment"),
            *year_spread("TEACHER_FTE", "Teacher FTEs"),
            *year_spread("STUDENT_TEACHER_RATIO", "Pupil teacher ratio"),
            *year_spread("TOTAL_FTE", "Total staff FTEs"),
            *year_spread("OPERATIONAL_SCHOOLS_COUNT", "Operational schools"),
            *year_spread("OPERATIONAL_CHARTER_SCHOOLS", "Operational charter schools"),
            *year_spread(
                "OPERATIONAL_NON_CHARTER_SCHOOLS", "Operational non-charter schools"
            ),
        )
    )

    df = (
        basic_cte.join(data_cte, on="lea_id")
        .order_by(f"Enrollment, {most_recent_year}", ascending=False)
        .rename("LEA_ID", '"LEA ID"')
    )

    return df.to_polars().with_columns(
        pl.col("Markets").str.split("|"),
        # A few Pacific island districts have no state name; fall back to the code
        pl.col("State name").fill_null(pl.col("State")),
    )
