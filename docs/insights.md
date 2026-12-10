# Insights on your laptop, from churn and a funnel to a training set and a notebook

**You will learn** how to turn the orders of a restaurant chain and the events of its app into the answers that a data scientist is asked for first. They are how many guests stop ordering each month, how many of the guests who start in a month keep ordering, how long a visit to the app lasts, where guests leave on the way to an order, and how many messages get a reply. You will build a training set for a churn model, with only the facts that were known at the time and a split into train and test that never moves. You will pin it, hand it to a model as a file, look at it, and open it in a notebook. You will also see how to point the same insights at your own tables, and what insights cannot do.

**It takes** about 45 minutes. The commands run in about 20 seconds, and the rest is reading.

**You need** Python 3.12 or newer, git, and a clone of this repo, because the data comes from the restaurant example in `examples/restaurant`. The chapter uses the `duckdb` extra, which runs the insights, and the `excel` extra, which only the generator of the data needs. Part 8 uses a third extra, `notebook`, and you can leave that part out. Nothing is downloaded after the install, and there is no server and no account. The test suite runs every command on this page in `tests/test_docs_insights.py`, except the installs and the one that opens the notebook in your browser, and it runs the notebook as a script where marimo is installed, so the output you see here is what the code prints. Where a number depends on the version of DuckDB or changes with every run, such as a time or a snapshot id, the page shows `...` in its place.

## The story

A restaurant chain has two kinds of data. Its orders come from the restaurant system, as CSV files that someone loads into `raw.orders`. The app that guests order with sends events, such as opening the app, looking at a menu, adding a dish to the cart and getting a message from a restaurant, and a collector lands them as one file for each day. Both are loaded and checked, and both say what happened. Nobody has asked them the questions that a data scientist is asked first.

1. Who stops ordering, and how many of the guests who ordered one month do not order the next?
2. Of the guests who ordered for the first time in a month, how many still order two, three and five months later?
3. How long is a visit to the app, and how many events does it hold?
4. Of the visits that open the app, how many get to a menu, to a cart and to an order?
5. How many of the messages that a restaurant sends get an answer, and how fast?
6. Which guests will stop ordering next month? A model can say, and it needs a table to learn from, with the facts that were known at the time and a split into train and test that stays the same when new orders arrive.

Every answer is a table that you read with `ldp query`. The chapter has nine parts.

1. Load the raw tables.
2. See what an insight is, and read the churn.
3. Read the retention of each cohort.
4. Read the sessions, the funnel and the replies of the app.
5. Build a training set that cannot cheat.
6. Pin the split, and hand it to a model.
7. Look at a table before you trust it.
8. Open it in a notebook.
9. Point it at your own data, and run the whole story with one command.

## Install

The restaurant example lives in the repo, so you work from a clone.

<!-- docs-runner: skip it installs the package, and this run already has it -->
```bash
git clone https://github.com/tusharchou/local-data-platform.git
cd local-data-platform
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[duckdb,excel]"
ldp --version
```

## Make the data

Everything this guide creates goes into `ldp_demo/insights`, and git ignores `ldp_demo`, so you can delete the folder to start again. The generator uses a fixed seed, so you get the same files as this page shows. It writes the orders as dated batches, and with `--events` it writes the events of the app as a file for each day.

```bash
mkdir -p ldp_demo/insights
cd ldp_demo/insights
python ../../examples/restaurant/generate.py --out exports
python ../../examples/restaurant/generate.py --events --out landing/events
```

<!-- docs-runner: output -->
```text
Wrote 22 files to exports: 6 restaurants, 150 customers, 883 orders in 9 batches, 2195 order lines and 94 reviews
Wrote 7 files to landing/events: 1179 app events of 1155 different ids, one file for each day that they arrived
```

| File | What it is |
|---|---|
| `exports/orders_batch1.csv` | 745 orders, from January to June 2026 |
| `exports/orders_batch2.csv` | 108 orders, the 103 of July and 5 late orders of June that were only synced in July |
| `exports/orders_2026-08-01.csv` and six more | The orders of one day of August. 1 August has 3 orders, and Part 6 loads that file |
| `landing/events/events_2026-08-01.jsonl` and six more | The events that the collector received on one day, 1179 in all, of 1155 different ids |

The generator writes the other tables of the restaurant example too, the restaurants, the customers and the menu, and this chapter leaves them alone.

## Part 1. Load the raw tables

An insight reads a table that already exists, so this part loads two, `raw.orders` and `raw.app_events`.

The orders come in two batches. Copy the config of the orders, which reads `landing/orders.csv` and appends it to `raw.orders`, and load the first batch.

```bash
mkdir config
cp ../../examples/restaurant/config/orders.json config/orders.json
cp exports/orders_batch1.csv landing/orders.csv
ldp run config/orders.json
```

<!-- docs-runner: output -->
```text
orders: read 745 rows, wrote 745 rows in ...s (quality: 7 of 7 checks passed)
  target raw.orders: append, 0 -> 745 rows, snapshot ...
...
```

Load the second batch the same way.

```bash
cp exports/orders_batch2.csv landing/orders.csv
ldp run config/orders.json
```

<!-- docs-runner: output -->
```text
orders: read 108 rows, wrote 108 rows in ...s (quality: 7 of 7 checks passed)
  target raw.orders: append, 745 -> 853 rows, snapshot ...
...
```

The table holds 853 orders. The events are different. The app sends many small events, and a collector lands them as JSON Lines, one file for each day. The config `events/app_events.json` reads one file as one window, a day, and appends it to `raw.app_events`, which is partitioned by the day of the event. `ldp backfill` loads a range of windows. Its end is the first day that it leaves out, so this loads 1, 2 and 3 August.

```bash
cp -R ../../examples/restaurant/events events
ldp backfill events/app_events.json --from 2026-08-01 --to 2026-08-04
```

<!-- docs-runner: output -->
```text
[1/3] 2026-08-01T00:00:00Z/2026-08-02T00:00:00Z  published
[2/3] 2026-08-02T00:00:00Z/2026-08-03T00:00:00Z  published
[3/3] 2026-08-03T00:00:00Z/2026-08-04T00:00:00Z  published
backfill app_events: 3 published, 0 skipped, 0 blocked, 0 failed in ...s. Events: ...
```

A collector that is not sure that a file arrived sends it again. A window is published once, so asking for 2 August again finds it and writes nothing.

```bash
ldp backfill events/app_events.json --from 2026-08-02 --to 2026-08-03
```

<!-- docs-runner: output -->
```text
backfill app_events: 0 published, 1 skipped, 0 blocked, 0 failed in ...s. Events: ...
```

Look at what the table holds. The first query counts the lines and the different event ids, and the second shows the first events.

```bash
ldp query events/app_events.json "SELECT count(*) AS rows, count(DISTINCT event_id) AS events FROM app_events"
ldp query events/app_events.json "SELECT event_id, event_ts, event_type, user_id, platform FROM app_events ORDER BY event_ts, event_id LIMIT 5"
```

<!-- docs-runner: output -->
```text
rows  events
----  ------
 479     465
(1 row)
event_id    event_ts                    event_type  user_id  platform
----------  --------------------------  ----------  -------  --------
E0801-0001  2026-08-01 09:47:54.474000  app_open    C0005    ios
E0801-0002  2026-08-01 09:48:19.104000  menu_view   C0005    ios
E0801-0003  2026-08-01 10:15:04.115000  app_open    C0060    android
E0801-0003  2026-08-01 10:15:04.115000  app_open    C0060    android
E0801-0004  2026-08-01 10:15:55.658000  app_open    C0133    ios
(5 rows)
```

The three files hold 479 lines of 465 different events, because the app sent 14 of them twice. The third and fourth lines above are one event. The load keeps every line, because the table is a log of what arrived, and the insights that need it count an event once, by its id.

## Part 2. See what an insight is, and read the churn

An insight is a dataset config with a block `metadata.insight` where another config has `metadata.source`. The block names a template, the config of each table that the template reads, and a value for each parameter of the template. `ldp insights list` shows the seven templates, and the example has a config for six of them. Copy the folder of the configs.

```bash
cp -R ../../examples/restaurant/insights insights
ldp insights list
```

<!-- docs-runner: output -->
```text
activity        How many events there were and how many entities were active, for each period.
churn           How many of the entities that were active in one period were not active in the next, for each period.
churn_training  For each entity that was active in a period, what was known about it then, whether it was active in the next period, and which split it belongs to.
funnel          How many sessions reached each step of an ordered list of events, for each period.
reply_rate      How many messages were answered within a time, and how fast, for each period.
retention       How many of the entities that began in one period are still active, for each period after it.
sessions        How many sessions there were, how long they lasted and how many events they held, for each period.

ldp insights show activity says what a template takes and returns.
```

This part uses `churn`, which answers the first question. This is its config in the example.

```bash
cat insights/churn_rate.json
```

<!-- docs-runner: output -->
```text
{
  "identifier": "churn_rate",
  "who": "customer insights",
  "what": "how many of the guests who ordered in one month did not order in the next, for each month between the first and the latest month with an order",
  "metadata": {
    "insight": {
      "template": "churn",
      "inputs": {"events": "../config/orders.json"},
      "params": {"entity": "customer_id", "time": "order_ts", "grain": "month"}
    },
    "docs": {"owner": "customer insights"},
    "target": {
      "name": "churn_rate",
      "format": "ICEBERG",
      "catalog": {"identifier": "gold", "warehouse_path": "../warehouse"}
    }
  }
}
```

| Key | What it says here |
|---|---|
| `template` | `churn` counts, for each period, the entities that were active in the period before and are not active in this one |
| `inputs.events` | The table that the template reads, named by the config that writes it. The path is relative to the folder of the insight, so `../config/orders.json` is the orders config and the table is `raw.orders`. `events` is the name that the template gives the table, and a table of orders is a table of events |
| `params.entity` | The column that says who an event belongs to, here `customer_id`, a guest |
| `params.time` | The column that says when it happened, here `order_ts` |
| `params.grain` | How long a period is, one of `day`, `week`, `month`, `quarter` and `year` |
| `target` | Where the result goes, a table of the `gold` namespace of the warehouse |

`ldp insights show` says what a template takes and what it gives back. This is the start of it, and the rest lists the columns of the table and the checks that a run has to pass.

```bash
ldp insights show churn | sed -n '1,13p'
```

<!-- docs-runner: output -->
```text
churn
  How many of the entities that were active in one period were not active in the next, for each period.

tables, each the dataset config that writes it, in metadata.insight.inputs
  events  The table of events, one row for each event, such as the orders of a restaurant or the clicks of an app.

parameters, in metadata.insight.params
  entity      column   required       The column that says who or what an event belongs to, such as customer_id. A row with no value is left out.
  time        column   required       The timestamp or date column of an event, such as order_ts. A row with no value is left out.
  grain       choice   default month  How long a period is. One of day, week, month, quarter, year.
  min_events  integer  default 1      How many events an entity needs in a period to be active in it. At least 1.

the table is gold, one row for each {grain} between the first and the latest {grain} with an event, those two left out
```

A template is SQL with a hole for each table and each parameter. `ldp insights render` fills the holes of one config and prints the SQL that `ldp run` gives to DuckDB. This is the beginning of it. The values `month`, `order_ts` and `customer_id` are yours, and a value is checked before it is written into the SQL, so no value can end the query that it is in.

```bash
ldp insights render insights/churn_rate.json | sed -n '1,10p'
```

<!-- docs-runner: output -->
```text
WITH events_by_entity AS (
    SELECT
        CAST(date_trunc('month', "order_ts") AS DATE) AS period,
        "customer_id" AS entity,
        count(*) AS events,
        max(CAST("order_ts" AS DATE)) AS last_day
    FROM "orders"
    WHERE "order_ts" IS NOT NULL AND "customer_id" IS NOT NULL
    GROUP BY 1, 2
),
```

Run it. A run is checked like any other run of `ldp`, and the table is written only if every check passes.

```bash
ldp run insights/churn_rate.json
```

<!-- docs-runner: output -->
```text
churn_rate: read 5 rows, wrote 5 rows in ...s (quality: 7 of 7 checks passed)
  target gold.churn_rate: overwrite, 0 -> 5 rows, snapshot ...
  Data quality: 7 of 7 checks passed
    [PASS] row_count: 5 rows (expected >= 1)
    [PASS] not_null(period, entities_at_start, churned, active_entities): no nulls in period, entities_at_start, churned, active_entities (5 rows)
    [PASS] unique(period): period is unique over 5 rows
    [PASS] range(entities_at_start): every non-null value satisfies entities_at_start >= 0
    [PASS] range(churned): every non-null value satisfies churned >= 0
    [PASS] range(churn_rate): every non-null value satisfies 0 <= churn_rate <= 1
    [PASS] range(active_entities): every non-null value satisfies active_entities >= 0
```

The target has no `write_mode`, so the table is overwritten, because an insight is a function of all of its input and a run makes it again. `ldp query` reads a table by the name of its target.

```bash
ldp query insights/churn_rate.json "SELECT * FROM churn_rate ORDER BY period"
```

<!-- docs-runner: output -->
```text
period      entities_at_start  churned  churn_rate  active_entities
----------  -----------------  -------  ----------  ---------------
2026-02-01                 68       16    0.235294               68
2026-03-01                 68       24    0.352941               71
2026-04-01                 71       24    0.338028               75
2026-05-01                 75       23    0.306667               74
2026-06-01                 74       16    0.216216               80
(5 rows)
```

In March, 68 guests had ordered in February, and 24 of them did not order in March, so the churn of March is 24 of 68, or 35.3%. January has no row, because no month comes before it. July has no row either, because later orders can still change the latest month, and a rate that is still moving is not one to report. A month in which nobody had ordered before has a row with no rate.

## Part 3. Read the retention of each cohort

Churn looks one month ahead. Retention follows a group. A guest belongs to the cohort of the month of their first order, and the table says, for each cohort, how many of its guests ordered in that month and in each month after it.

```bash
ldp run insights/cohort_retention.json | sed -n '1,2p'
```

<!-- docs-runner: output -->
```text
cohort_retention: read 21 rows, wrote 21 rows in ...s (quality: 7 of 7 checks passed)
  target gold.cohort_retention: overwrite, 0 -> 21 rows, snapshot ...
```

The 21 rows are the six cohorts of January to June, each with a row for its own month and for every month up to June. This is the cohort of January.

```bash
ldp query insights/cohort_retention.json "SELECT cohort, periods_since, cohort_size, active_entities, round(retention_rate, 3) AS retention_rate FROM cohort_retention WHERE cohort = DATE '2026-01-01' ORDER BY periods_since"
```

<!-- docs-runner: output -->
```text
cohort      periods_since  cohort_size  active_entities  retention_rate
----------  -------------  -----------  ---------------  --------------
2026-01-01              0           68               68               1
2026-01-01              1           68               52           0.765
2026-01-01              2           68               44           0.647
2026-01-01              3           68               38           0.559
2026-01-01              4           68               44           0.647
2026-01-01              5           68               37           0.544
(6 rows)
```

68 guests ordered for the first time in January. 52 of them, 76.5%, ordered again in February, and 37, 54.4%, ordered in June. The count goes up between April and May, from 38 to 44, because a guest who skips a month and comes back counts in the month in which they are back.

## Part 4. Read the sessions, the funnel and the replies of the app

The next three insights read `raw.app_events`, where an event has an id, a time, a kind and the user that it belongs to. These are the kinds, counted once for each id.

```bash
ldp query events/app_events.json "SELECT event_type, count(DISTINCT event_id) AS events FROM app_events GROUP BY 1 ORDER BY 2 DESC, 1"
```

<!-- docs-runner: output -->
```text
event_type        events
----------------  ------
message_received     175
app_open              89
add_to_cart           67
menu_view             51
message_replied       51
checkout_start        18
order_placed          14
(7 rows)
```

**Sessions.** A session is a run of the events of one guest in which no two events that follow each other are more than 30 minutes apart. The insight counts the sessions of each day, how long they lasted and how many events they held, and an event that was sent twice counts once.

```bash
ldp run insights/app_sessions.json | sed -n '1,2p'
ldp query insights/app_sessions.json "SELECT period, sessions, entities, events, round(avg_events, 2) AS avg_events, round(median_minutes, 2) AS median_minutes, single_event_sessions, complete FROM app_sessions ORDER BY period"
```

<!-- docs-runner: output -->
```text
app_sessions: read 3 rows, wrote 3 rows in ...s (quality: 10 of 10 checks passed)
  target gold.app_sessions: overwrite, 0 -> 3 rows, snapshot ...
period      sessions  entities  events  avg_events  median_minutes  single_event_sessions  complete
----------  --------  --------  ------  ----------  --------------  ---------------------  --------
2026-08-01        27        23      69        2.56            0.41                     10  true
2026-08-02        30        29      70        2.33            0.29                     14  true
2026-08-03        32        29     100        3.13            0.31                     12  false
(3 rows)
```

On 1 August, 27 sessions of 23 guests held 69 events, 2.56 for a session, and the middle session lasted 0.41 minutes. The column `complete` says whether later events can still change the row. It is false for the day of the latest event, here 3 August, because the events of that day that reach the collector the next morning are in the file of 4 August, which is not loaded. A reader who adds up days should leave out the rows that are not complete.

**A funnel.** It counts the sessions that reached each step of an ordered list, and a session reaches a step with its first event of that kind after the step before. The steps of the example are `app_open`, `menu_view`, `add_to_cart`, `checkout_start` and `order_placed`, and its period is a month, so it has one set of rows for August.

```bash
ldp run insights/app_funnel.json | sed -n '1,2p'
ldp query insights/app_funnel.json "SELECT step, step_name, sessions, entities, round(from_previous, 3) AS from_previous, round(from_first, 3) AS from_first FROM app_funnel ORDER BY step"
```

<!-- docs-runner: output -->
```text
app_funnel: read 5 rows, wrote 5 rows in ...s (quality: 8 of 8 checks passed)
  target gold.app_funnel: overwrite, 0 -> 5 rows, snapshot ...
step  step_name       sessions  entities  from_previous  from_first
----  --------------  --------  --------  -------------  ----------
   1  app_open              89        69              1           1
   2  menu_view             51        41          0.573       0.573
   3  add_to_cart           28        22          0.549       0.315
   4  checkout_start        17        14          0.607       0.191
   5  order_placed          13        11          0.765       0.146
(5 rows)
```

89 sessions opened the app, 51 of them, 57.3%, looked at a menu, and 13 placed an order, which is 14.6% of the sessions and 76.5% of those that got to checkout. A session that skips a step is not counted in the steps after it, and a session with no `app_open` is not in the funnel.

**Replies.** A message is an event of the kind `message_received`, and a reply is an event of the kind `message_replied` with the same `message_id`. The insight counts the messages that were answered within a day and the time that the answers took.

```bash
ldp run insights/message_replies.json | sed -n '1,2p'
ldp query insights/message_replies.json "SELECT period, messages, replied, round(reply_rate, 3) AS reply_rate, round(median_minutes_to_reply, 1) AS median_minutes, complete FROM message_replies ORDER BY period"
```

<!-- docs-runner: output -->
```text
message_replies: read 3 rows, wrote 3 rows in ...s (quality: 7 of 7 checks passed)
  target gold.message_replies: overwrite, 0 -> 3 rows, snapshot ...
period      messages  replied  reply_rate  median_minutes  complete
----------  --------  -------  ----------  --------------  --------
2026-08-01        56       20       0.357            37.3  true
2026-08-02        62       19       0.306            27.4  true
2026-08-03        57       12       0.211            70.1  false
(3 rows)
```

On 1 August the restaurants sent 56 messages, 20 of them got a reply within a day, which is 35.7%, and the middle reply took 37.3 minutes. The last day is not complete, because a reply to a message of 3 August can still come on 4 August.

## Part 5. Build a training set that cannot cheat

A model that predicts churn learns from a table with a row for each guest and month, the facts about the guest that were known at the start of the month, and what happened. Two mistakes spoil such a table. The first is leakage, a fact that the model could not have known when it predicts, such as an order of the month that it predicts. The second is a split that moves, so that a guest is in the train rows today and in the test rows after the next batch of orders, and the test score means nothing. The template `churn_training` avoids both.

```bash
ldp run insights/churn_training.json | sed -n '1,2p'
```

<!-- docs-runner: output -->
```text
churn_training: read 356 rows, wrote 356 rows in ...s (quality: 10 of 10 checks passed)
  target gold.churn_training: overwrite, 0 -> 356 rows, snapshot ...
```

A row is a guest who ordered in one month, as of the first day of the next month. These are the rows of one guest.

```bash
ldp query insights/churn_training.json "SELECT as_of, entity, events_last_period AS last_period, events_total AS total, active_periods AS active, periods_since_first AS since_first, days_since_last_event AS days_since, split, churned FROM churn_training WHERE entity = 'C0011' ORDER BY as_of"
```

<!-- docs-runner: output -->
```text
as_of       entity  last_period  total  active  since_first  days_since  split  churned
----------  ------  -----------  -----  ------  -----------  ----------  -----  -------
2026-02-01  C0011             2      2       1            1           9  train        0
2026-03-01  C0011             2      4       2            2          19  train        0
2026-04-01  C0011             1      5       3            3          20  train        1
(3 rows)
```

| Column | What it says |
|---|---|
| `as_of` | The first day of the month that the row is about. The facts of the row come from the orders before it |
| `entity` | The guest |
| `events_last_period` | How many orders the guest placed in the month before `as_of` |
| `events_total` | How many orders the guest placed before `as_of` |
| `active_periods` | In how many months before `as_of` the guest ordered |
| `periods_since_first` | How many months there are from the month of the first order to `as_of` |
| `days_since_last_event` | How many days there are from the last order to `as_of` |
| `split` | `test` or `train`, and the same for every row of the guest |
| `churned` | 1 when the guest did not order in the month that starts at `as_of`, and 0 when they did |

C0011 ordered in January, February and March. The row of 1 April says that they ordered once in March and 5 times in 3 months, that the last order was 20 days before, and that they did not order in April, so `churned` is 1. There is no row of 1 May, because C0011 was not active in April.

The facts are worked out from the orders before `as_of` and never from one on or after it, and `churned` is the only column that looks at the month that starts at `as_of`. The test suite of the library works every row out again in plain Python to check it.

The split belongs to the guest and not to the row. A guest is put in `test` or `train` by a hash of a seed, a colon and the id of the guest, so the guest is in the same split in every month, in every run and for every grain, and later orders and new guests never move one. Here are the two splits.

```bash
ldp query insights/churn_training.json "SELECT split, count(DISTINCT entity) AS customers, count(*) AS rows, sum(churned) AS churned FROM churn_training GROUP BY split ORDER BY split"
```

<!-- docs-runner: output -->
```text
split  customers  rows  churned
-----  ---------  ----  -------
test          27    79  25
train         99   277  78
(2 rows)
```

20 of every 100 guests are in `test`, which is the parameter `test_percent`, and the parameter `seed` is the text that goes into the hash, `ldp` unless the config says another. A hash splits by chance, so the share is near the one that you asked for and not exactly it. With 126 guests the test split holds 27, where 25.2 would be exact. This is the line of the SQL that decides it.

```bash
ldp insights render insights/churn_training.json | grep md5_number_lower
```

<!-- docs-runner: output -->
```text
        WHEN md5_number_lower('ldp' || ':' || CAST(entity AS VARCHAR)) % 100 < 20 THEN 'test'
```

The template uses `md5_number_lower` and not `md5_number`. `md5_number` of DuckDB gives a signed 128-bit number on DuckDB 1.1 and an unsigned one on 1.5 and 2.0, so the same text gave another number on another version, and the modulus could even be negative. `md5_number_lower` is an unsigned 64-bit number with the same value on every version. It is the low 8 bytes of the MD5 digest, read as a little endian number, so you can work out the same split in Python, as Part 6 does.

## Part 6. Pin the split, and hand it to a model

A model that is trained on a table that a run makes again is hard to compare with one that is trained next week. `ldp datasets pin` keeps a version of the rows, which is a snapshot of the table and the filter that picks the rows. Pin the two splits.

```bash
ldp datasets pin insights/churn_training.json churn_train --filter "split = 'train'"
ldp datasets pin insights/churn_training.json churn_test --filter "split = 'test'"
ldp datasets list --warehouse warehouse
```

<!-- docs-runner: output -->
```text
Pinned churn_train@v1: 277 rows of gold.churn_training at snapshot ... (tag ldp_ds_churn_train_v1)
  manifest: ...
Pinned churn_test@v1: 79 rows of gold.churn_training at snapshot ... (tag ldp_ds_churn_test_v1)
  manifest: ...
name         version  table ...
...
churn_test...1...gold.churn_training...79...split = 'test'...
churn_train...1...gold.churn_training...277...split = 'train'...
(2 rows)
```

Orders keep arriving. Load the orders of 1 August and make the table again.

```bash
cp exports/orders_2026-08-01.csv landing/orders.csv
ldp run config/orders.json | sed -n '1,2p'
ldp run insights/churn_training.json | sed -n '1,2p'
```

<!-- docs-runner: output -->
```text
orders: read 3 rows, wrote 3 rows in ...s (quality: 7 of 7 checks passed)
  target raw.orders: append, 853 -> 856 rows, snapshot ...
churn_training: read 436 rows, wrote 436 rows in ...s (quality: 10 of 10 checks passed)
  target gold.churn_training: overwrite, 356 -> 436 rows, snapshot ...
```

The table grew from 356 to 436 rows. An order in August makes July a month that is not the latest, so the table has a row as of 1 July for each of the 80 guests who ordered in June. Version 1 of the pins did not change, which the export shows. A model reads a file, and `ldp datasets export` writes a version of a dataset as CSV, Parquet or JSON Lines.

```bash
mkdir out
ldp datasets export churn_train@v1 out/churn_train.csv --format csv --warehouse warehouse
```

<!-- docs-runner: output -->
```text
Exported churn_train@v1 (277 rows, snapshot ...) to out/churn_train.csv as csv
```

The file has the 277 rows of the first run, though the table has 436 now. A pin is the snapshot of its day and the filter, so nothing that happens after it changes it, and pinning again with the same name makes version 2. The split did not move either, and you can check that with a few lines of Python that need nothing from `ldp`, because the rule is the hash that the SQL uses.

```python
import csv
import hashlib


def split_of(customer, seed="ldp", test_percent=20):
    digest = hashlib.md5(f"{seed}:{customer}".encode()).digest()
    number = int.from_bytes(digest[8:16], "little")
    return "test" if number % 100 < test_percent else "train"


with open("out/churn_train.csv", newline="") as handle:
    rows = list(csv.DictReader(handle))

wrong = [row["entity"] for row in rows if split_of(row["entity"]) != row["split"]]
customers = {row["entity"] for row in rows}
print(f"{len(rows)} rows of {len(customers)} guests, {len(wrong)} in another split than the hash gives")
```

<!-- docs-runner: output -->
```text
277 rows of 99 guests, 0 in another split than the hash gives
```

## Part 7. Look at a table before you trust it

`ldp profile` shows what each column of a table holds, with its type, the share of nulls, the number of different values, the smallest and the largest value, the mean and the quartiles. With `--dataset` it profiles the rows of a pinned version, which is what a model reads.

```bash
ldp profile insights/churn_training.json --dataset churn_train@v1
```

<!-- docs-runner: output -->
```text
Profile of dataset churn_train@v1, 277 rows, 9 columns, from gold.churn_training at snapshot ..., the rows where split = 'train'
column...type...null_percent...approx_distinct...min...max...mean...q25...q50...q75
---...
as_of                  DATE             0.00...2026-02-01...2026-06-01...
entity                 VARCHAR          0.00...C0001...C0146...
events_last_period     BIGINT           0.00...1...3...1.7184115523465704...
events_total           BIGINT           0.00...1...12...3.9711191335740073...
active_periods         BIGINT           0.00...1...5...2.2815884476534296...
periods_since_first    BIGINT           0.00...1...5...2.454873646209386...
days_since_last_event  BIGINT           0.00...1...31...12.223826714801444...
split                  VARCHAR          0.00...train...train...
churned                INTEGER          0.00...0...1...0.2815884476534296...
(9 rows)
approx_distinct and the quartiles are estimates.
```

Three things to read. No column has a null, because `null_percent` is 0.00 everywhere. `split` has one value, which says that the pin holds only guests of the train split. The mean of `churned` is 0.2816, so 78 of the 277 rows are guests who stopped ordering. The number of different values and the quartiles are estimates, as the last line says. On a table this small they can be well off, and they change with the version of DuckDB, so the page shows `...` for them and you may see other numbers. Python counted the 99 guests exactly in Part 6. `--json` prints the same as JSON, and `--snapshot ID` profiles an earlier snapshot of the table of a config.

## Part 8. Open it in a notebook

A notebook is the place to go from the table to a first model. The restaurant example has one, `examples/restaurant/notebooks/churn.py`, which is a marimo notebook. It needs the `notebook` extra, which installs marimo and Altair.

<!-- docs-runner: skip it installs the notebook extra, and a test run installs nothing -->
```bash
pip install -e ".[notebook]"
```

The notebook opens the project, shows the churn and the retention with a chart for each, loads the two pinned splits, and stops if a guest is in both of them. It scores a rule that is written in SQL on the test split. The rule says that a guest churns when the last order was more than N days before the month, and N is the value with the best F1 score on the train split. When scikit-learn is installed, the notebook also fits a logistic regression. It only reads, so it writes nothing to the project. This opens it in the marimo editor.

<!-- docs-runner: skip it opens a window of your browser -->
```bash
marimo edit ../../examples/restaurant/notebooks/churn.py -- --workdir .
```

The same file runs as a script, with no browser, and the test suite runs it that way where marimo is installed. It runs every cell in order, prints the sizes of the two splits and the scores, and exits with 0.

<!-- docs-runner: skip it needs the notebook extra, and the test of this page runs it where marimo is installed -->
```bash
python ../../examples/restaurant/notebooks/churn.py --workdir .
```

<!-- docs-runner: output -->
```text
train split 277 rows 99 customers 78 churned
test split 79 rows 27 customers 25 churned
reference every customer churns, test accuracy 0.316 precision 0.316 recall 1.000 f1 0.481 (tp 25 fp 54 fn 0 tn 0)
rule no order in the last 1 day, test accuracy 0.380 precision 0.338 recall 1.000 f1 0.505 (tp 25 fp 49 fn 0 tn 5)
logistic regression...
```

The last line is the scores of the logistic regression where scikit-learn is installed, and a line that says it was skipped where it is not. The rule is nearly the same as saying that every guest churns, and it scores an F1 of 0.505 on the test split against 0.481 for that reference. The days since the last order tell little in this data. [The README of the example](https://github.com/tusharchou/local-data-platform/blob/main/examples/restaurant/README.md#the-churn-notebook) reads the scores in full.

The same notebook opens in Jupyter. `marimo export ipynb` writes a copy of it, with its cells in the order that marimo runs them and no outputs. It needs nbformat, which the `notebook` extra does not install, and `-f` replaces a copy that is already there. The copy is of the file as it is when the command runs, so run the command again after a change. From the root of the repo, `make notebook-ipynb WAREHOUSE_DIR=ldp_demo/insights` does the same.

<!-- docs-runner: skip it installs two packages, writes a copy and opens a browser, and a test run does none of them -->
```bash
pip install nbformat jupyterlab
marimo export ipynb ../../examples/restaurant/notebooks/churn.py -o churn.ipynb -f
jupyter lab churn.ipynb
```

The copy names no kernel, so choose the Python of the environment that has the `notebook` extra, and run all the cells. A kernel starts in the folder of its notebook, which is the project, so the notebook finds it with no `--workdir`, and it prints the same lines as the script. Jupyter cannot draw what marimo draws. The tables, the stacks that hold a chart and a table, and the slider show as empty cells, because the page of marimo is what draws them. The data is all there, in `churn_rows` and `cohort_rows`, which are lists of rows, and in `churn_chart`, `cohort_chart` and `candidates_chart`, which are Altair charts that Jupyter draws when a cell ends with the name of one.

## Part 9. Point it at your own data, and run the whole story with one command

An insight does not know about restaurants. It reads a table, a column that says who and a column that says when, and nothing else. For your own data you need a load config that writes your file to a table, and an insight config that names a template, that load config and your columns. Any source of `ldp` can feed it, such as a CSV file, an Excel workbook or JSON Lines. You already have a table, so try a template that the example does not use. The config of the weekly activity is the config of the churn with a new name, the template `activity` and the grain `week`.

```python
import json
from pathlib import Path

spec = json.loads(Path("insights/churn_rate.json").read_text())
spec["identifier"] = "weekly_activity"
spec["what"] = "how many orders there were and how many different guests ordered, for each week"
spec["metadata"]["insight"]["template"] = "activity"
spec["metadata"]["insight"]["params"]["grain"] = "week"
spec["metadata"]["target"]["name"] = "weekly_activity"
Path("insights/weekly_activity.json").write_text(json.dumps(spec, indent=2) + "\n")
```

```bash
ldp run insights/weekly_activity.json | sed -n '1,2p'
ldp query insights/weekly_activity.json "SELECT * FROM weekly_activity ORDER BY period DESC LIMIT 3"
```

<!-- docs-runner: output -->
```text
weekly_activity: read 31 rows, wrote 31 rows in ...s (quality: 5 of 5 checks passed)
  target gold.weekly_activity: overwrite, 0 -> 31 rows, snapshot ...
period      events  active_entities  complete
----------  ------  ---------------  --------
2026-07-27      23               22  false
2026-07-20      16               15  true
2026-07-13      19               16  true
(3 rows)
```

To use a table of yours, change four things in a copy of a config of an insight. `inputs.events` is the path of the config that loads your table, `entity` and `time` are your columns, and `grain` is the length of a period. `ldp insights show TEMPLATE` lists the parameters of a template, and `ldp insights render CONFIG` prints the SQL, so you can read what will run before it does. A value that does not fit is refused with its path before any table is read, and the part [When something goes wrong](#when-something-goes-wrong) shows the messages.

The whole story, from the raw tables to the pinned split and the CSV file, is one command. `make demo-insights` runs it, and `make demo-all` runs it with the other demos. Without `make` it is a command of Python, run from the root of the clone, and it needs the `duckdb` extra and no dbt.

```bash
cd ../..
python examples/restaurant/run.py --workdir ldp_demo/restaurant --layer insights
```

<!-- docs-runner: output -->
```text
Restaurant chain -> insights on the orders and the app events, and a training set, in ldp_demo/restaurant
...
table                  rows  snapshots
---------------------  ----  ---------
raw.orders              853          2
raw.app_events          479          4
gold.churn_rate           5          1
gold.cohort_retention    21          1
gold.churn_training     356          1
gold.app_sessions         3          1
gold.app_funnel           5          1
gold.message_replies      3          1
(8 rows)
...
```

The work folder `ldp_demo/restaurant` is the project that the churn notebook reads, so `make notebook` opens it next.

## What insights cannot do

- **An insight is a table that a run makes again.** It reads all of its input and overwrites its table, so it is as fresh as its last run, and nothing updates it between runs.
- **The latest period is left out or marked.** Churn, retention and the training set have no row for the latest period, and the other templates have `complete` false for it. A number that adds up periods has to leave out the rows that are not complete.
- **Churn is a gap and not a cancellation.** A guest churns in a month in which they did not order after a month in which they did. A guest who orders every second month churns every second month, and there is no template that reads a status such as a cancelled subscription.
- **An entity is one column.** A guest who has two ids counts twice, and the insights do not match identities.
- **There are seven templates.** They answer the questions of this page. A question that they do not answer needs a template of your own, which `register_template` adds in Python, or plain SQL with `ldp query`.
- **The training set has five facts.** A fact about the restaurant, the channel or the dish is not in it, and a model that needs one has to add it with SQL of its own.
- **The library does not train a model.** It makes the data reproducible, and a model is the work of the notebook. There is no `ldp train`, and scikit-learn is never a dependency.
- **A hash splits by chance.** The share of the test split is near `test_percent` and not exactly it, and a small table can be off by several guests.

## When something goes wrong

- **`1 of 7 data quality checks failed` and `row_count: 0 rows`.** The insight has nothing to say about the data, such as a yearly grain over the months of one year, or a table with a single month. It writes nothing and the run exits with 3, the status of a data gate, so a scheduler does not retry it. Use a finer grain or load more data.
- **`reads a table that app_events.json writes, and Iceberg table raw.app_events does not exist`.** The load config of the table has not run. Run it, or `ldp backfill` for the days that you need, and then run the insight.
- **`Referenced column "customer" not found`.** A parameter names a column that the table does not have. `ldp query CONFIG "SELECT * FROM TABLE LIMIT 1"` shows the columns of the table.
- **`metadata.insight.params.grain: 'fortnight' must be one of day, week, month, quarter, year`.** A value does not fit its parameter. The message has the path of the parameter and the values that it takes.
- **`'churm' is not an insight template`.** The name of the template is misspelled. The message lists the templates and says which one it thinks you meant.
- **`invalid row_filter 'split = train'`.** `ldp datasets pin` needs a filter that quotes text, as in `"split = 'train'"`. A filter that is valid and matches no row pins a dataset of 0 rows, so read the row count that the command prints.
- **`dataset 'churn_train' has no version 9`.** The message lists the versions that exist. `ldp datasets list` shows them too.
- **`The DuckDB engine needs the duckdb package`, or `A DUCKDB source needs the duckdb package`.** The first is what `ldp query` and `ldp profile` print, and the second is what `ldp run` prints for an insight. Install the extra with `pip install "local-data-platform[duckdb]"`.

## What to read next

- [Insights from a template](https://github.com/tusharchou/local-data-platform#insights-from-a-template) in the README is the reference for the block `metadata.insight`, the parameter kinds and the seven templates.
- [The restaurant example](https://github.com/tusharchou/local-data-platform/blob/main/examples/restaurant/README.md#the-insights-layer) has the configs, the events and the notebook, and the walkthrough that `make demo-insights` runs.
- [The v0.1.7 contract](design/v0_1_7.md) says what each part of the milestone does in the code.
- [The gold layer guide](gold.md) explains the `gold` namespace that the insights write to, with its contracts and releases.
- [The orchestration guide](orchestration.md) explains windows and backfills, which load the events here.
- [The monitoring guide](monitoring.md) explains how to watch a table that a pipeline writes.
- [The reporting guide](reporting.md) turns tables into pages and messages.
- [The agents guide](agents.md) shows the `profile_table` tool, which gives an agent the same profile as Part 7.
