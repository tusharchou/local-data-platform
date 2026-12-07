"""The templates that come with the library. Importing :mod:`local_data_platform.insights` registers them.

| Template | The question |
|---|---|
| ``activity`` | How many events were there, and how many entities were active, in each period? |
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

BUILTIN_TEMPLATES = (ACTIVITY,)
"""Every template that comes with the library."""


def register_builtin_templates() -> None:
    """Register the built-in templates. A template that is registered already is registered again as it is."""
    for template in BUILTIN_TEMPLATES:
        register_template(template, replace=True)


__all__ = ["ACTIVITY", "BUILTIN_TEMPLATES", "register_builtin_templates"]
