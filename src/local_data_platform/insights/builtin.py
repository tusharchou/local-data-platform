"""The templates that come with the library. Importing :mod:`local_data_platform.insights` registers them.

| Template | The question |
|---|---|
| ``activity`` | How many events were there, and how many entities were active, in each period? |
| ``churn`` | How many of the entities that were active in one period were not active in the next? |
| ``retention`` | How many of the entities that began in one period are still active, period after period? |

The three read the same table of events and take the same four parameters, so a config can swap one for another.
"""

from __future__ import annotations

from local_data_platform.insights.model import Param, Template
from local_data_platform.insights.registry import register_template

ACTIVITY = Template(
    name="activity",
    summary="How many events there were and how many entities were active, for each period.",
    tables={"events": "The table of events, one row for each event, such as the orders of a restaurant or the clicks "
                      "of an app."},
    params=(
        Param("entity", "column", "The column that says who or what an event belongs to, such as customer_id. A row "
                                  "with no value is left out."),
        Param("time", "column", "The timestamp or date column of an event, such as order_ts. A row with no value is "
                                "left out."),
        Param("grain", "choice", "How long a period is.", default="month",
              choices=("day", "week", "month", "quarter", "year")),
        Param("min_events", "integer", "How many events an entity needs in a period to be active in it.", default=1,
              minimum=1),
    ),
    sql="""
WITH events_by_entity AS (
    SELECT
        CAST(date_trunc({grain}, {time}) AS DATE) AS period,
        {entity} AS entity,
        count(*) AS events
    FROM {events}
    WHERE {time} IS NOT NULL AND {entity} IS NOT NULL
    GROUP BY 1, 2
),

by_period AS (
    SELECT
        period,
        sum(events) AS events,
        count(*) FILTER (WHERE events >= {min_events}) AS active_entities
    FROM events_by_entity
    GROUP BY period
)

SELECT
    period,
    CAST(events AS BIGINT) AS events,
    active_entities,
    period < (SELECT max(period) FROM by_period) AS complete
FROM by_period
ORDER BY period
""",
    description="Events and active entities for each {grain}. An entity is active in a {grain} when it has "
                "{min_events} or more events in it. A {grain} with no event has no row.",
    grain="one row for each {grain} that has an event",
    columns={
        "period": "The first day of the {grain}.",
        "events": "How many events there were in the {grain}.",
        "active_entities": "How many entities had {min_events} or more events in the {grain}.",
        "complete": "False for the latest {grain} of the data, which later events can still change, and true for "
                    "every {grain} before it.",
    },
    primary_key=("period",),
    checks=(
        {"check": "row_count", "min": 1},
        {"check": "not_null", "columns": ["period", "events", "active_entities", "complete"]},
        {"check": "unique", "columns": ["period"]},
        {"check": "range", "column": "events", "min": 1},
        {"check": "range", "column": "active_entities", "min": 0},
    ),
)

_PERIODS = """
WITH events_by_entity AS (
    SELECT
        CAST(date_trunc({grain}, {time}) AS DATE) AS period,
        {entity} AS entity,
        count(*) AS events
    FROM {events}
    WHERE {time} IS NOT NULL AND {entity} IS NOT NULL
    GROUP BY 1, 2
),

active AS (
    SELECT period, entity FROM events_by_entity WHERE events >= {min_events}
),

bounds AS (
    SELECT min(period) AS first_period, max(period) AS last_period FROM events_by_entity
),

unit AS (
    SELECT CASE {grain}
        WHEN 'day' THEN INTERVAL 1 DAY
        WHEN 'week' THEN INTERVAL 7 DAY
        WHEN 'month' THEN INTERVAL 1 MONTH
        WHEN 'quarter' THEN INTERVAL 3 MONTH
        ELSE INTERVAL 1 YEAR
    END AS length
),

periods AS (
    SELECT
        CAST(series.period AS DATE) AS period,
        CAST(series.period - unit.length AS DATE) AS before
    FROM bounds, unit, generate_series(bounds.first_period, bounds.last_period, unit.length) AS series(period)
),
"""
"""The start of the SQL of the templates that follow the entities from one period to the next.

``active`` has a row for each entity and each period in which it is active, and ``periods`` has a row for every period
from the first to the latest one with an event, so a period in which nothing happened is in it too. The latest period
is in ``periods`` and the templates leave it out, because later events can still change it.
"""

CHURN = Template(
    name="churn",
    summary="How many of the entities that were active in one period were not active in the next, for each period.",
    tables=ACTIVITY.tables,
    params=ACTIVITY.params,
    sql=_PERIODS + """
churn AS (
    SELECT
        periods.period,
        count(earlier.entity) AS entities_at_start,
        count(earlier.entity) FILTER (WHERE later.entity IS NULL) AS churned
    FROM periods
    LEFT JOIN active AS earlier ON earlier.period = periods.before
    LEFT JOIN active AS later ON later.entity = earlier.entity AND later.period = periods.period
    WHERE periods.period > (SELECT first_period FROM bounds) AND periods.period < (SELECT last_period FROM bounds)
    GROUP BY periods.period
),

active_by_period AS (
    SELECT period, count(*) AS active_entities FROM active GROUP BY period
)

SELECT
    churn.period,
    churn.entities_at_start,
    churn.churned,
    CASE
        WHEN churn.entities_at_start = 0 THEN NULL
        ELSE CAST(churn.churned AS DOUBLE) / churn.entities_at_start
    END AS churn_rate,
    coalesce(active_by_period.active_entities, 0) AS active_entities
FROM churn
LEFT JOIN active_by_period ON active_by_period.period = churn.period
ORDER BY churn.period
""",
    description="Churn for each {grain}. An entity is active in a {grain} when it has {min_events} or more events in "
                "it, and it churns in the first {grain} in which it is not active after a {grain} in which it was. "
                "The first {grain} of the data has no row, because none comes before it, and neither has the latest, "
                "which later events can still change. A {grain} in which nothing happened has a row.",
    grain="one row for each {grain} between the first and the latest {grain} with an event, those two left out",
    columns={
        "period": "The first day of the {grain}.",
        "entities_at_start": "How many entities were active in the {grain} before this one.",
        "churned": "How many of those entities were not active in this {grain}.",
        "churn_rate": "churned divided by entities_at_start, and empty when no entity was active in the {grain} "
                      "before.",
        "active_entities": "How many entities had {min_events} or more events in this {grain}.",
    },
    primary_key=("period",),
    checks=(
        {"check": "row_count", "min": 1},
        {"check": "not_null", "columns": ["period", "entities_at_start", "churned", "active_entities"]},
        {"check": "unique", "columns": ["period"]},
        {"check": "range", "column": "entities_at_start", "min": 0},
        {"check": "range", "column": "churned", "min": 0},
        {"check": "range", "column": "churn_rate", "min": 0, "max": 1},
        {"check": "range", "column": "active_entities", "min": 0},
    ),
)

RETENTION = Template(
    name="retention",
    summary="How many of the entities that began in one period are still active, for each period after it.",
    tables=ACTIVITY.tables,
    params=ACTIVITY.params,
    sql=_PERIODS + """
cohorts AS (
    SELECT entity, min(period) AS cohort FROM active GROUP BY entity
),

cohort_sizes AS (
    SELECT cohort, count(*) AS cohort_size FROM cohorts GROUP BY cohort
),

cells AS (
    SELECT
        cohort_sizes.cohort,
        cohort_sizes.cohort_size,
        periods.period,
        date_diff({grain}, cohort_sizes.cohort, periods.period) AS periods_since
    FROM cohort_sizes
    JOIN periods ON periods.period >= cohort_sizes.cohort
    WHERE periods.period < (SELECT last_period FROM bounds)
),

returns AS (
    SELECT cohorts.cohort, active.period, count(*) AS active_entities
    FROM active
    JOIN cohorts ON cohorts.entity = active.entity
    GROUP BY cohorts.cohort, active.period
)

SELECT
    cells.cohort,
    cells.periods_since,
    cells.cohort_size,
    coalesce(returns.active_entities, 0) AS active_entities,
    CAST(coalesce(returns.active_entities, 0) AS DOUBLE) / cells.cohort_size AS retention_rate
FROM cells
LEFT JOIN returns ON returns.cohort = cells.cohort AND returns.period = cells.period
ORDER BY cells.cohort, cells.periods_since
""",
    description="Cohort retention for each {grain}. An entity is active in a {grain} when it has {min_events} or more "
                "events in it, and its cohort is the first {grain} in which it was. For each cohort the table says, "
                "for its own {grain} and for each {grain} after it, how many of its entities were active, and a "
                "{grain} in which none was has a row with 0. The latest {grain} of the data has no row, because "
                "later events can still change it.",
    grain="one row for each cohort and each {grain} from its own up to the one before the latest {grain} with an event",
    columns={
        "cohort": "The first day of the {grain} in which the entities of the cohort were first active.",
        "periods_since": "How many {grain}s after the cohort's own {grain}. It is 0 for that {grain} and 1 for the "
                         "next one.",
        "cohort_size": "How many entities are in the cohort.",
        "active_entities": "How many entities of the cohort had {min_events} or more events in that {grain}.",
        "retention_rate": "active_entities divided by cohort_size, from 0 to 1. It is 1 when periods_since is 0.",
    },
    primary_key=("cohort", "periods_since"),
    checks=(
        {"check": "row_count", "min": 1},
        {"check": "not_null", "columns": ["cohort", "periods_since", "cohort_size", "active_entities",
                                          "retention_rate"]},
        {"check": "unique", "columns": ["cohort", "periods_since"]},
        {"check": "range", "column": "periods_since", "min": 0},
        {"check": "range", "column": "cohort_size", "min": 1},
        {"check": "range", "column": "active_entities", "min": 0},
        {"check": "range", "column": "retention_rate", "min": 0, "max": 1},
    ),
)

BUILTIN_TEMPLATES = (ACTIVITY, CHURN, RETENTION)
"""Every template that comes with the library."""


def register_builtin_templates() -> None:
    """Register the built-in templates. A template that is registered already is registered again as it is."""
    for template in BUILTIN_TEMPLATES:
        register_template(template, replace=True)


__all__ = ["ACTIVITY", "BUILTIN_TEMPLATES", "CHURN", "RETENTION", "register_builtin_templates"]
