"""The templates that come with the library. Importing :mod:`local_data_platform.insights` registers them.

| Template | The question |
|---|---|
| ``activity`` | How many events were there, and how many entities were active, in each period? |
| ``churn`` | How many of the entities that were active in one period were not active in the next? |
| ``retention`` | How many of the entities that began in one period are still active, period after period? |
| ``sessions`` | How many sessions were there, how long were they and how many events did they hold, in each period? |
| ``funnel`` | How many sessions reached each step of a list of events, in order, in each period? |
| ``reply_rate`` | How many messages were answered within a time, and how fast, in each period? |

The first three read the same table of events and take the same four parameters, so a config can swap one for another.
The other three read a table of client events, which is one row for each event with its time, its kind and who it
belongs to, such as the table that ``ldp events`` loads. Each takes the columns and the kinds of event that its
question needs.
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

_GRAINS = ("day", "week", "month", "quarter", "year")

_YEAR = 525600
"""The most minutes of a gap or of a time to reply, which is a year. DuckDB cannot read an interval of more than
2147483647 minutes, and a gap of more than a year is no session."""

_CLIENT_EVENTS = ("The table of client events, one row for each event, such as the taps and the orders of an app. An "
                  "event that was delivered twice may have two rows.")

SESSIONS = Template(
    name="sessions",
    summary="How many sessions there were, how long they lasted and how many events they held, for each period.",
    tables={"events": _CLIENT_EVENTS},
    params=(
        Param("entity", "column", "The column that says who an event belongs to, such as user_id. A row with no value "
                                  "is left out."),
        Param("time", "column", "The timestamp column of an event, such as event_ts. A row with no value is left out."),
        Param("event_id", "column", "The column that identifies an event, such as event_id. An event that was "
                                    "delivered twice has one id and counts once. A row with no value is left out."),
        Param("event_type", "column", "The column that says what kind an event is, such as event_type. It is read as "
                                      "text."),
        Param("types", "strings", "The kinds of event that make up a session, such as app_open. An event of any "
                                  "other kind is left out, so it neither starts a session nor keeps one going. With "
                                  "none, every event counts.", default=()),
        Param("gap_minutes", "integer", "How many minutes without an event end a session. An event that comes after "
                                        "exactly this many minutes is still in the session.", default=30, minimum=1,
              maximum=_YEAR),
        Param("grain", "choice", "How long a period is. A session belongs to the period in which it began.",
              default="week", choices=_GRAINS),
    ),
    sql="""
WITH session_log AS (
    SELECT
        {event_id} AS id,
        {entity} AS entity,
        {time} AS ts,
        CAST({event_type} AS VARCHAR) AS kind
    FROM {events}
),

session_end AS (
    SELECT max(ts) AS last_seen, CAST(date_trunc({grain}, max(ts)) AS DATE) AS last_period FROM session_log
),

kept_events AS (
    SELECT id, min(entity) AS entity, min(ts) AS ts
    FROM session_log
    WHERE id IS NOT NULL AND entity IS NOT NULL AND ts IS NOT NULL
        AND (len({types}) = 0 OR list_contains({types}, kind))
    GROUP BY id
),

gap_marks AS (
    SELECT
        id,
        entity,
        ts,
        CASE
            WHEN lag(ts) OVER by_entity IS NULL THEN 1
            WHEN ts - lag(ts) OVER by_entity > INTERVAL {gap_minutes} MINUTE THEN 1
            ELSE 0
        END AS starts
    FROM kept_events
    WINDOW by_entity AS (PARTITION BY entity ORDER BY ts, id)
),

numbered_events AS (
    SELECT entity, ts, sum(starts) OVER (PARTITION BY entity ORDER BY ts, id) AS session
    FROM gap_marks
),

per_session AS (
    SELECT
        entity,
        session,
        CAST(date_trunc({grain}, min(ts)) AS DATE) AS period,
        min(ts) AS started,
        max(ts) AS ended,
        count(*) AS events
    FROM numbered_events
    GROUP BY entity, session
)

SELECT
    per_session.period,
    count(*) AS sessions,
    count(DISTINCT per_session.entity) AS entities,
    CAST(sum(per_session.events) AS BIGINT) AS events,
    avg(per_session.events) AS avg_events,
    avg(epoch(per_session.ended - per_session.started)) / 60 AS avg_minutes,
    median(epoch(per_session.ended - per_session.started)) / 60 AS median_minutes,
    count(*) FILTER (WHERE per_session.events = 1) AS single_event_sessions,
    per_session.period < session_end.last_period
        AND bool_and(session_end.last_seen - per_session.ended >= INTERVAL {gap_minutes} MINUTE) AS complete
FROM per_session
CROSS JOIN session_end
GROUP BY per_session.period, session_end.last_period
ORDER BY per_session.period
""",
    description="Sessions for each {grain}. A session is a run of the events of one entity in which no two events that "
                "follow each other are more than {gap_minutes} minutes apart, and an event that was delivered twice "
                "counts once. A session belongs to the {grain} in which it began, and its length is the time from "
                "its first event to its last, so a session of one event lasts 0 minutes. A {grain} in which no "
                "session began has no row.",
    grain="one row for each {grain} in which a session began",
    columns={
        "period": "The first day of the {grain}.",
        "sessions": "How many sessions began in the {grain}.",
        "entities": "How many entities had a session begin in the {grain}.",
        "events": "How many events the sessions of the {grain} hold.",
        "avg_events": "events divided by sessions.",
        "avg_minutes": "The mean length of a session of the {grain}, in minutes.",
        "median_minutes": "The median length of a session of the {grain}, in minutes.",
        "single_event_sessions": "How many sessions of the {grain} hold one event.",
        "complete": "False for the {grain} of the latest event of the data, which later events can still change, and "
                    "for a {grain} with a session that ended less than {gap_minutes} minutes before that event, "
                    "which a later event can still join. True for every other {grain}.",
    },
    primary_key=("period",),
    checks=(
        {"check": "row_count", "min": 1},
        {"check": "not_null", "columns": ["period", "sessions", "entities", "events", "avg_events", "avg_minutes",
                                          "median_minutes", "single_event_sessions", "complete"]},
        {"check": "unique", "columns": ["period"]},
        {"check": "range", "column": "sessions", "min": 1},
        {"check": "range", "column": "entities", "min": 1},
        {"check": "range", "column": "events", "min": 1},
        {"check": "range", "column": "avg_events", "min": 1},
        {"check": "range", "column": "avg_minutes", "min": 0},
        {"check": "range", "column": "median_minutes", "min": 0},
        {"check": "range", "column": "single_event_sessions", "min": 0},
    ),
)

FUNNEL = Template(
    name="funnel",
    summary="How many sessions reached each step of an ordered list of events, for each period.",
    tables={"events": _CLIENT_EVENTS},
    params=(
        Param("entity", "column", "The column that says who an event belongs to, such as user_id. A row with no value "
                                  "is left out."),
        Param("time", "column", "The timestamp column of an event, such as event_ts. A row with no value is left out."),
        Param("event_type", "column", "The column that says what kind an event is, such as event_type. It is read as "
                                      "text."),
        Param("steps", "strings", "The kinds of event that make up the funnel, in order, such as app_open then "
                                  "order_placed.", minimum=2, maximum=20),
        Param("gap_minutes", "integer", "How many minutes without an event of a step end a session. An event that "
                                        "comes after exactly this many minutes is still in the session.", default=30,
              minimum=1, maximum=_YEAR),
        Param("grain", "choice", "How long a period is. A session belongs to the period in which it began.",
              default="week", choices=_GRAINS),
    ),
    sql="""
WITH funnel_log AS (
    SELECT
        {entity} AS entity,
        {time} AS ts,
        CAST({event_type} AS VARCHAR) AS kind
    FROM {events}
),

funnel_end AS (
    SELECT max(ts) AS last_seen, CAST(date_trunc({grain}, max(ts)) AS DATE) AS last_period FROM funnel_log
),

funnel_steps AS (
    SELECT
        unnest({steps}) AS name,
        CAST(generate_subscripts({steps}, 1) AS BIGINT) AS step
),

step_events AS (
    SELECT funnel_log.entity, funnel_log.ts, funnel_steps.step
    FROM funnel_log
    JOIN funnel_steps ON funnel_steps.name = funnel_log.kind
    WHERE funnel_log.entity IS NOT NULL AND funnel_log.ts IS NOT NULL
),

step_gaps AS (
    SELECT
        entity,
        ts,
        step,
        CASE
            WHEN lag(ts) OVER by_entity IS NULL THEN 1
            WHEN ts - lag(ts) OVER by_entity > INTERVAL {gap_minutes} MINUTE THEN 1
            ELSE 0
        END AS starts
    FROM step_events
    WINDOW by_entity AS (PARTITION BY entity ORDER BY ts, step)
),

numbered_steps AS (
    SELECT entity, ts, step, sum(starts) OVER (PARTITION BY entity ORDER BY ts, step) AS session
    FROM step_gaps
),

funnel_sessions AS (
    SELECT
        entity,
        session,
        CAST(date_trunc({grain}, min(ts)) AS DATE) AS period,
        max(ts) AS ended
    FROM numbered_steps
    GROUP BY entity, session
),

step_chain AS (
    WITH RECURSIVE reached(entity, session, step, ts) AS (
        SELECT entity, session, CAST(1 AS BIGINT), min(ts)
        FROM numbered_steps
        WHERE step = 1
        GROUP BY entity, session
        UNION ALL
        SELECT reached.entity, reached.session, reached.step + 1, min(numbered_steps.ts)
        FROM reached
        JOIN numbered_steps
            ON numbered_steps.entity = reached.entity AND numbered_steps.session = reached.session
            AND numbered_steps.step = reached.step + 1 AND numbered_steps.ts >= reached.ts
        GROUP BY reached.entity, reached.session, reached.step
    )
    SELECT entity, session, step FROM reached
),

furthest_step AS (
    SELECT funnel_sessions.period, funnel_sessions.entity, max(step_chain.step) AS step
    FROM funnel_sessions
    JOIN step_chain ON step_chain.entity = funnel_sessions.entity AND step_chain.session = funnel_sessions.session
    GROUP BY funnel_sessions.period, funnel_sessions.entity, funnel_sessions.session
),

period_state AS (
    SELECT
        funnel_sessions.period,
        funnel_sessions.period < funnel_end.last_period
            AND bool_and(funnel_end.last_seen - funnel_sessions.ended >= INTERVAL {gap_minutes} MINUTE) AS complete
    FROM funnel_sessions
    CROSS JOIN funnel_end
    GROUP BY funnel_sessions.period, funnel_end.last_period
),

step_counts AS (
    SELECT
        furthest_step.period,
        funnel_steps.step,
        funnel_steps.name,
        count(*) FILTER (WHERE furthest_step.step >= funnel_steps.step) AS sessions,
        count(DISTINCT furthest_step.entity) FILTER (WHERE furthest_step.step >= funnel_steps.step) AS entities
    FROM furthest_step
    CROSS JOIN funnel_steps
    GROUP BY furthest_step.period, funnel_steps.step, funnel_steps.name
)

SELECT
    step_counts.period,
    step_counts.step,
    step_counts.name AS step_name,
    step_counts.sessions,
    step_counts.entities,
    CASE
        WHEN step_counts.step = 1 THEN 1.0
        WHEN lag(step_counts.sessions) OVER by_period = 0 THEN NULL
        ELSE CAST(step_counts.sessions AS DOUBLE) / lag(step_counts.sessions) OVER by_period
    END AS from_previous,
    CAST(step_counts.sessions AS DOUBLE) / first_value(step_counts.sessions) OVER by_period AS from_first,
    period_state.complete
FROM step_counts
JOIN period_state ON period_state.period = step_counts.period
WINDOW by_period AS (PARTITION BY step_counts.period ORDER BY step_counts.step)
ORDER BY step_counts.period, step_counts.step
""",
    description="A funnel for each {grain} over the steps {steps}, in that order. A session is a run of the events of "
                "the steps of one entity in which no two events that follow each other are more than {gap_minutes} "
                "minutes apart. A session reaches the first step with its first event of that step, and it reaches "
                "each later step with its first event of that step at or after the event that reached the step "
                "before. So the steps are reached in order, and a session does not reach a step after one that it "
                "skipped. A session with no event of the first step is not in the funnel. A session belongs to the "
                "{grain} in which it began. A {grain} in which no session reached the first step has no rows.",
    grain="one row for each {grain} in which a session reached the first step, and for each step of the funnel",
    columns={
        "period": "The first day of the {grain}.",
        "step": "The place of the step in the funnel, from 1.",
        "step_name": "The kind of event of the step.",
        "sessions": "How many sessions began in the {grain} and reached the step, which means that they reached the "
                    "step or a later one.",
        "entities": "How many entities had a session that began in the {grain} and reached the step.",
        "from_previous": "sessions divided by the sessions of the step before, from 0 to 1. It is 1 for the first "
                         "step, and empty when no session reached the step before.",
        "from_first": "sessions divided by the sessions of the first step, from 0 to 1.",
        "complete": "False for the {grain} of the latest event of the data, which later events can still change, and "
                    "for a {grain} with a session that ended less than {gap_minutes} minutes before that event, "
                    "which a later event can still join. True for every other {grain}.",
    },
    primary_key=("period", "step"),
    checks=(
        {"check": "row_count", "min": 2},
        {"check": "not_null", "columns": ["period", "step", "step_name", "sessions", "entities", "from_first",
                                          "complete"]},
        {"check": "unique", "columns": ["period", "step"]},
        {"check": "range", "column": "step", "min": 1},
        {"check": "range", "column": "sessions", "min": 0},
        {"check": "range", "column": "entities", "min": 0},
        {"check": "range", "column": "from_previous", "min": 0, "max": 1},
        {"check": "range", "column": "from_first", "min": 0, "max": 1},
    ),
)

REPLY_RATE = Template(
    name="reply_rate",
    summary="How many messages were answered within a time, and how fast, for each period.",
    tables={"events": _CLIENT_EVENTS},
    params=(
        Param("message", "column", "The column that says which message an event is about, such as message_id. The "
                                   "event of a message and the event of its reply have the same value. A row with no "
                                   "value is left out."),
        Param("time", "column", "The timestamp column of an event, such as event_ts. A row with no value is left out."),
        Param("event_type", "column", "The column that says what kind an event is, such as event_type. It is read as "
                                      "text."),
        Param("message_type", "string", "The kind of event that says a message arrived, such as message_received."),
        Param("reply_type", "string", "The kind of event that says a message was answered, such as message_replied.",
              different_from="message_type"),
        Param("within_minutes", "integer", "How many minutes after a message a reply still counts. A reply that comes "
                                           "later does not.", default=1440, minimum=1, maximum=_YEAR),
        Param("grain", "choice", "How long a period is. A message belongs to the period in which it was sent.",
              default="week", choices=_GRAINS),
    ),
    sql="""
WITH reply_log AS (
    SELECT
        {message} AS message,
        {time} AS ts,
        CAST({event_type} AS VARCHAR) AS kind
    FROM {events}
),

reply_end AS (
    SELECT max(ts) AS last_seen, CAST(date_trunc({grain}, max(ts)) AS DATE) AS last_period FROM reply_log
),

sent_messages AS (
    SELECT message, min(ts) AS sent_at, CAST(date_trunc({grain}, min(ts)) AS DATE) AS period
    FROM reply_log
    WHERE kind = {message_type} AND message IS NOT NULL AND ts IS NOT NULL
    GROUP BY message
),

first_replies AS (
    SELECT sent_messages.message, min(reply_log.ts) AS replied_at
    FROM sent_messages
    JOIN reply_log
        ON reply_log.message = sent_messages.message AND reply_log.kind = {reply_type}
        AND reply_log.ts >= sent_messages.sent_at
        AND reply_log.ts <= sent_messages.sent_at + INTERVAL {within_minutes} MINUTE
    GROUP BY sent_messages.message
)

SELECT
    sent_messages.period,
    count(*) AS messages,
    count(first_replies.message) AS replied,
    CAST(count(first_replies.message) AS DOUBLE) / count(*) AS reply_rate,
    median(epoch(first_replies.replied_at - sent_messages.sent_at)) / 60 AS median_minutes_to_reply,
    sent_messages.period < reply_end.last_period
        AND bool_and(sent_messages.sent_at + INTERVAL {within_minutes} MINUTE <= reply_end.last_seen) AS complete
FROM sent_messages
LEFT JOIN first_replies ON first_replies.message = sent_messages.message
CROSS JOIN reply_end
GROUP BY sent_messages.period, reply_end.last_period
ORDER BY sent_messages.period
""",
    description="The reply rate for each {grain}. A message is sent at its first event of the kind {message_type}, and "
                "it is answered when it has an event of the kind {reply_type} at the same time as that event or at "
                "most {within_minutes} minutes after it. A message that is answered is answered at the first of "
                "those events. A message belongs to the {grain} in which it was sent. A {grain} in which no message "
                "was sent has no row.",
    grain="one row for each {grain} in which a message was sent",
    columns={
        "period": "The first day of the {grain}.",
        "messages": "How many messages were sent in the {grain}.",
        "replied": "How many of them were answered within {within_minutes} minutes.",
        "reply_rate": "replied divided by messages, from 0 to 1.",
        "median_minutes_to_reply": "The median of the minutes from a message to its reply, over the messages that "
                                   "were answered, and empty when none was.",
        "complete": "False for the {grain} of the latest event of the data, which later events can still change, and "
                    "for a {grain} with a message that was sent less than {within_minutes} minutes before that "
                    "event, which can still get its reply. True for every other {grain}.",
    },
    primary_key=("period",),
    checks=(
        {"check": "row_count", "min": 1},
        {"check": "not_null", "columns": ["period", "messages", "replied", "reply_rate", "complete"]},
        {"check": "unique", "columns": ["period"]},
        {"check": "range", "column": "messages", "min": 1},
        {"check": "range", "column": "replied", "min": 0},
        {"check": "range", "column": "reply_rate", "min": 0, "max": 1},
        {"check": "range", "column": "median_minutes_to_reply", "min": 0},
    ),
)

BUILTIN_TEMPLATES = (ACTIVITY, CHURN, RETENTION, SESSIONS, FUNNEL, REPLY_RATE)
"""Every template that comes with the library."""


def register_builtin_templates() -> None:
    """Register the built-in templates. A template that is registered already is registered again as it is."""
    for template in BUILTIN_TEMPLATES:
        register_template(template, replace=True)


__all__ = ["ACTIVITY", "BUILTIN_TEMPLATES", "CHURN", "FUNNEL", "REPLY_RATE", "RETENTION", "SESSIONS",
           "register_builtin_templates"]
