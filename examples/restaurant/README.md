# Restaurant chain: Excel and CSV exports to tested tables, with dbt

A small restaurant chain's data on a laptop. The restaurant system exports its restaurants as an Excel workbook and
its customers, menu, orders, order lines and reviews as CSV files. The example loads them into Iceberg, models them
with dbt, tests the models, and publishes the ones you mark back to Iceberg as versioned tables. It ends with monthly
customer churn, and with what time travel shows when late orders change history. Everything is synthetic and
deterministic, runs offline, and takes about 10 seconds.

```bash
pip install -e ".[dbt,excel]"                                              # from the repo root
python examples/restaurant/run.py --workdir ldp_demo/restaurant --layer warehouse   # or: make demo-warehouse
```

This is the `warehouse` layer. It is the first layer of an example that the later milestones of the
[roadmap](../../docs/roadmap.md) extend, so the same restaurants, customers and orders go through each layer.
`--layer` runs one layer, and the layers that it needs first. Without the `dbt` or the `excel`
extra, `run.py` says which one to install and exits with 1. The design is in [PRD.md](PRD.md), and the
[warehousing guide](../../docs/warehousing.md) does the same steps by hand with the `ldp` commands. The second layer,
`orchestration`, is [below](#the-orchestration-layer), and the third, `gold`, is [below that](#the-gold-layer). The [gold layer guide](../../docs/gold.md) does the steps of the third layer by hand. The fourth, `monitoring`, is [after that](#the-monitoring-layer), and the [monitoring guide](../../docs/monitoring.md) does its steps by hand. The fifth, `bi`, is [after that](#the-bi-layer), and the [reporting guide](../../docs/reporting.md) does its steps by hand. The sixth, `insights`, is [the last one](#the-insights-layer), and the [insights guide](../../docs/insights.md) does its steps by hand.

## What happens

| Step | What the platform does | Where |
|---|---|---|
| 1. Excel to CSV | `ExcelToCSV` turns the sheet `Restaurants` of `restaurants.xlsx`, whose header is on row 2 below a title row, into `landing/restaurants.csv` | `config/restaurants_to_csv.json` |
| 2. Ingest | `ExcelToIceberg` and `CSVToIceberg` load `raw.restaurants`, `raw.customers`, `raw.menu_items`, `raw.reviews` and the first batch of `raw.orders` and `raw.order_lines` (January to June 2026). Each load passes its quality checks first. The orders are partitioned by `day(order_ts)` and `restaurant_id` | `config/*.json` |
| 3. Model | `ldp dbt build` registers the raw tables as dbt sources, runs 12 models and 41 data tests, and publishes `silver.fct_orders` and the gold tables `churn_by_month`, `gold_daily_sales`, `gold_menu_item_weekly` and `gold_restaurant_scorecard` | `dbt/` |
| 4. Churn | `ldp query` reads churn for February to June | |
| 5. Batch 2 | July arrives with 5 late orders from June. The build upserts only those 108 rows of `fct_orders` and rebuilds the gold tables | |
| 6. Time travel | `ldp query --snapshot` reads June's churn as it was published after batch 1, and now | |

The walkthrough prints each step. This is what it prints for the build, the churn and the time travel
(`<workdir>` is the folder you gave):

```text
== 3. Model it with dbt: ldp dbt build
   $ ldp dbt build <workdir>/dbt
   12 models and 41 data tests: 53 of 53 passed, in 3.4s
   published silver.fct_orders: upsert, 0 -> 745 rows
   published gold.churn_by_month: overwrite, 0 -> 5 rows
   published gold.gold_daily_sales: overwrite, 0 -> 534 rows
   published gold.gold_menu_item_weekly: overwrite, 0 -> 795 rows
   published gold.gold_restaurant_scorecard: overwrite, 0 -> 6 rows

== 4. Churn by month, February to June
     month       customers_at_start  churned  churn_rate
     2026-02-01                  68       16       0.235
     2026-03-01                  68       24       0.353
     2026-04-01                  71       24       0.338
     2026-05-01                  75       23       0.307
     2026-06-01                  74       21       0.284

== 5. Batch 2 arrives: 103 orders from July and 5 late ones from June
   published silver.fct_orders: upsert, 745 -> 853 rows
   fct_orders upserted 108 rows, the new and the late ones, and no other row was written.

== 6. Time travel: June's churn before and after the late orders
   June as it was published after batch 1:
     2026-06-01                  74       21       0.284
   June now, with the late orders:
     2026-06-01                  74       16       0.216
```

## Churn

A customer churns **in the month they stop ordering**. For month M:

- `customers_at_start` is the number of customers with an order in month M minus 1,
- `churned` is the number of those customers with no order in month M,
- `churn_rate` is `churned` divided by `customers_at_start`, or null when `customers_at_start` is 0, and
- `active_customers` is the number of customers with an order in month M, which is 0 in a month with no order.

The first month has no row, because there is no month before it. The months run from the first month with an order to
the last, so a month in which nobody ordered still has a row. The definition is in the model
(`dbt/models/gold/churn_by_month.sql`) and in its dbt description, and the later milestones that report churn, the
gold layer in 0.1.4 and the insights in 0.1.7, use the same convention.

An example from [issue #47](https://github.com/tusharchou/local-data-platform/issues/47), which
`tests/test_restaurant_warehouse.py` reproduces:

| Orders | Month | `customers_at_start` | `churned` | `churn_rate` | `active_customers` |
|---|---|---|---|---|---|
| C1, C2 and C3 in January | 2023-01 | no row | | | |
| C4 in February | 2023-02 | 3 | 3 | 1.0 | 1 |
| C4 and C1 in March | 2023-03 | 1 | 0 | 0.0 | 2 |
| C1 in April | 2023-04 | 2 | 1 | 0.5 | 1 |
| nobody in May | 2023-05 | 1 | 1 | 1.0 | 0 |
| C1 in June | 2023-06 | 0 | 0 | null | 1 |

### The churn as metrics

`config/metrics.json` defines two metrics over `gold.churn_by_month`, so that a person, a report or an agent asks for the
number and does not write the SQL again. `churn_rate` is `churned` over `customers_at_start`, in percent, and
`active_customers` is the customers with an order in the month. The time dimension of the model allows only the grain
`month`, because adding up months would count a customer once for each month, so a query by quarter or by year, or with no
grain, is refused with the grains that are allowed. The restaurant example publishes no release, so the tables are read as
they are now. This is what the command prints after the run, for every month of the model.

```bash
ldp metrics query ldp_demo/restaurant/config churn_rate,active_customers --grain month
```

```text
month       churn_rate  active_customers
----------  ----------  ----------------
2026-02-01       23.5%                68
2026-03-01       35.3%                71
2026-04-01       33.8%                75
2026-05-01       30.7%                74
2026-06-01       21.6%                80
2026-07-01       40.0%                64
(6 rows)
read the tables as they are now, because no release has been cut yet
```

A month that has no churn rate, such as June of the example of issue #47, prints `NULL`. `tests/test_restaurant_warehouse.py`
checks that the metrics give the same value as the model for every month, for this data and for the example of issue #47,
and `tests/test_metrics.py` runs the same file over the five rows of that example without dbt.

### The churn and the cohorts as insights

`insights/churn_rate.json` and `insights/cohort_retention.json` run the `churn` and `retention` templates of the
insights (0.1.7) over the raw orders, with `customer_id` as the entity and `order_ts` as the time. They follow the rule
above, so for every month that the churn insight has a row for, it gives the numbers of `churn_by_month` and of the
`churn_rate` metric. It leaves out the latest month, which later orders can still change, so July is not in it. After
the warehouse layer has run, copy the two configs into the work folder and run them there. `ldp insights render` prints
the SQL first, and `ldp query` reads a table by the name of its target.

```bash
cp -r examples/restaurant/insights ldp_demo/restaurant/insights
ldp insights render ldp_demo/restaurant/insights/churn_rate.json
ldp run ldp_demo/restaurant/insights/churn_rate.json
ldp run ldp_demo/restaurant/insights/cohort_retention.json
ldp query ldp_demo/restaurant/insights/churn_rate.json "SELECT * FROM churn_rate ORDER BY period"
```

```
period      entities_at_start  churned  churn_rate  active_entities
----------  -----------------  -------  ----------  ---------------
2026-02-01                 68       16    0.235294               68
2026-03-01                 68       24    0.352941               71
2026-04-01                 71       24    0.338028               75
2026-05-01                 75       23    0.306667               74
2026-06-01                 74       16    0.216216               80
(5 rows)
```

`cohort_retention` has 21 rows. The 68 customers whose first order was in January ordered again in February for 52 of them
(76.5 percent) and in June for 37 of them (54.4 percent). `tests/test_insights_cohorts.py` works the rows out again in
plain Python from the generator's orders, after batch 1 and after batch 2, and `tests/test_restaurant_insights.py` compares
them with `churn_by_month` and with the metric, with dbt. Only [the insights layer](#the-insights-layer) copies the
insights into the work folder, so the layers before it are as they were.

### The churn training set as an insight

`insights/churn_training.json` runs the `churn_training` template over the same orders, with `customer_id` as the entity
and `order_ts` as the time. For each month that the churn insight has a row for, it has a row for each customer that the
churn insight counts at the start of the month, so it has 68, 68, 71, 75 and 74 rows for February to June, 356 in all,
and 103 of them have `churned` 1, as the churn insight says. A row is a customer as of the first day of a month. Its
features come from the orders before that day, `churned` says whether the customer did not order in the month that starts
there, and `split` is `test` for 20 out of every 100 customers and `train` for the others. The split comes from the md5
of the seed `ldp` and the customer id, so a customer is in the same split in every month and in every run, and a later
batch of orders never moves one. With the insights in the work folder as above, run it and count the split.

```bash
ldp run ldp_demo/restaurant/insights/churn_training.json
ldp query ldp_demo/restaurant/insights/churn_training.json "SELECT split, count(DISTINCT entity) AS customers, count(*) AS rows, sum(churned) AS churned FROM churn_training GROUP BY split ORDER BY split"
```

```
split  customers  rows  churned
-----  ---------  ----  -------
test          27    79  25
train         99   277  78
(2 rows)
```

The 126 customers have 356 rows between them, because most of them are in more than one month. Each row of a customer
has the same split, so no customer is in both. To keep the two splits as they are today, pin them. Running the insight
again, with later orders, makes the table again, and a pinned version keeps loading the rows that it pinned.
`ldp datasets export` writes a version to a file.

```bash
ldp datasets pin ldp_demo/restaurant/insights/churn_training.json churn_train --filter "split = 'train'"
ldp datasets pin ldp_demo/restaurant/insights/churn_training.json churn_test --filter "split = 'test'"
ldp datasets export churn_train ldp_demo/restaurant/out/churn_train.csv --format csv --warehouse ldp_demo/restaurant/warehouse
```

The first command pins 277 rows and the second 79. The file has a header and 277 lines, one for each row of the train
split. `tests/test_insights_training.py` works the rows out again in plain Python from the generator's orders, with the
split taken from `hashlib` and not from DuckDB, and `tests/test_restaurant_insights.py` compares the rows of each month
with `churn_by_month`, with dbt.

### The churn notebook

`notebooks/churn.py` is a marimo notebook that goes from these tables to a first model of who churns. It needs the
`notebook` extra, which installs marimo and Altair, and no other. It opens the work folder with `open_lake`, shows the
`churn_rate` and `cohort_retention` tables with a chart for each, loads the pinned `churn_train@v1` and `churn_test@v1`
with `datasets.load`, and scores a rule that is written in SQL and, when scikit-learn is installed, a logistic
regression. The rule and the model are chosen and fitted on the train split and only scored on the test split, and the
notebook stops if a customer is in both splits. No extra installs scikit-learn, so without it the notebook says so and
carries on.

The notebook reads a project that has the three insights run and the two splits pinned. If you ran the commands above in
this order, `ldp_demo/restaurant` is that project. From a clean clone, `make demo-insights` makes it in one command, with
the three insights over the events as well, and these commands make it by hand.

```bash
make demo-warehouse
cp -r examples/restaurant/insights ldp_demo/restaurant/insights
ldp run ldp_demo/restaurant/insights/churn_rate.json
ldp run ldp_demo/restaurant/insights/cohort_retention.json
ldp run ldp_demo/restaurant/insights/churn_training.json
ldp datasets pin ldp_demo/restaurant/insights/churn_training.json churn_train --filter "split = 'train'"
ldp datasets pin ldp_demo/restaurant/insights/churn_training.json churn_test --filter "split = 'test'"
```

`make notebook` opens the notebook in the marimo editor on `ldp_demo/restaurant`, and `make notebook WAREHOUSE_DIR=other/folder`
opens it on another project. The editor does not run the cells of a notebook that it opens, unless it is told to, and
`make notebook` tells it to for that run. Without `make`, press the run button at the bottom right of the page.

```bash
marimo edit examples/restaurant/notebooks/churn.py -- --workdir ldp_demo/restaurant
```

The same file runs as a script, with no browser, and `tests/test_notebook.py` runs it that way. It runs every cell in order,
prints the scores and exits with 0.

```bash
python examples/restaurant/notebooks/churn.py --workdir ldp_demo/restaurant
```

```
train split 277 rows 99 customers 78 churned
test split 79 rows 27 customers 25 churned
reference every customer churns, test accuracy 0.316 precision 0.316 recall 1.000 f1 0.481 (tp 25 fp 54 fn 0 tn 0)
rule no order in the last 1 day, test accuracy 0.380 precision 0.338 recall 1.000 f1 0.505 (tp 25 fp 49 fn 0 tn 5)
logistic regression skipped, scikit-learn is not installed (pip install scikit-learn)
```

Without `--workdir` the notebook reads the current folder when that folder has a `config` and a `warehouse` folder, and
`ldp_demo/restaurant` when it does not. A folder that is not ready stops the notebook with a message that says what to
run, and a script run exits with 1. The message names the missing project, the missing tables or the missing pins.

The rule is the baseline. A customer churns when the last order was more than N days before the month, and N is the value
with the best F1 on the train split, which is 1. That is nearly the same as saying that every customer churns, which is
the reference line, and it scores an F1 of 0.505 against 0.481 on the test split. The days since the last order tell
little in this data. On the train split the share of rows that churn is between 0.188 and 0.345 in each of the seven
five-day bands of `days_since_last_event`, with no trend, and it falls from 0.354 for a customer with one active month to
0.056 for one with five. A model that uses all five features has more to work with than the rule, so the notebook fits
one when it can.

With scikit-learn installed the last line of the output is the model. It is a logistic regression on `events_last_period`,
`events_total`, `active_periods`, `periods_since_first` and `days_since_last_event`, scaled to the mean and the standard
deviation of the train split, fitted on the 277 train rows and scored on the 79 test rows. With scikit-learn 1.9.1 it
prints this line.

```
logistic regression, test accuracy 0.494 precision 0.297 recall 0.440 f1 0.355 (tp 11 fp 26 fn 14 tn 28)
```

On this data the model does not beat the rule. Its F1 of 0.355 is below the 0.505 of the rule and the 0.481 of the
reference, and only its accuracy of 0.494 is above theirs. The test split has 79 rows from 27 customers and the notebook
gives no interval, so a gap of this size says little. The classes are weighted so that each counts the same in the fit,
because a model without weights says that no customer churns, on the train split as well as on the test split. That model
was scored on the test split once before the weights were added, so the choice was not made blind to it.

The notebook only reads. A run leaves the work folder, the current folder and the folder of the notebook as they were.
marimo keeps its own configuration, log and state in the home folder. A plain `marimo edit` of the notebook also writes a
session snapshot with the rendered outputs to `__marimo__/session` next to it, which `.gitignore` lists, and `make notebook`
does not, because marimo keeps no snapshot when the editor runs the cells itself. `tests/test_notebook.py` runs the script
in a subprocess against a project that it builds with no dbt, works every number out again in plain Python from the
generator's orders, and checks the two Makefile targets. It skips without the `notebook` extra.

#### The notebook in Jupyter

`make notebook-ipynb` writes a Jupyter copy of the notebook to `ldp_demo/restaurant/churn.ipynb`, or to the `WAREHOUSE_DIR`
that it is given, with `marimo export ipynb`. It needs nbformat, which the `notebook` extra does not install. The copy
holds the code of the cells in the order that marimo runs them, and no outputs. It is a copy of `churn.py` as it is when
the target runs, so run the target again after a change.

```bash
pip install nbformat jupyterlab
make notebook-ipynb
cd ldp_demo/restaurant
jupyter lab churn.ipynb
```

The copy names no kernel, so choose the Python of the environment that has the `notebook` extra, and run all the cells.
A kernel starts in the folder of its notebook, which here is the project, so the notebook finds the project by the rule
above and needs no `--workdir`. It prints the same lines as the script.

Jupyter cannot draw what marimo makes. The tables, the stacks that hold a chart and a table, and the slider show as empty
cells in Jupyter, because marimo's own page is what draws them. The slider keeps its start value, which is the N of the
train split, so the scores are the ones of the script. The data is all there. `churn_rows` and `cohort_rows` are lists
of rows, and `churn_chart`, `cohort_chart` and `candidates_chart` are Altair charts, which Jupyter draws when a new cell
ends with the name of one.

## Late orders, and how `fct_orders` loads

Batch 2 holds July's orders and five orders that were placed at the end of June and only reached the lake in July,
because a till was offline. Their `order_ts` is in June. `fct_orders` is incremental. It takes an incoming order when
it has no row for that order yet, or only an older version of it (a smaller `updated_at`, which is when the
restaurant system last changed the order), and when several versions arrive together it keeps the newest. It compares
each order with its own earlier row, so a late order is simply an order it has not seen. A filter on `order_ts`, or on
the newest `updated_at` in the table, would have skipped the five late orders, and would drop a correction that
reached the lake out of order. A changed order replaces its earlier row (`unique_key='order_id'`, `delete+insert`),
and `ldp dbt` publishes the model with an upsert, so only new and changed rows are written to Iceberg.

The five late orders belong to customers who had ordered in May and not in June, so June looked like they had left.
When the orders arrive, June's churn falls from 21 of 74 customers to 16 of 74. The snapshot that `churn_by_month` had
after batch 1 still holds the old number, and `ldp query --snapshot` reads it.

## The app events

The app that the guests order with sends events too, and a collector lands them as JSON Lines, one file for each day
that they arrived. `generate.py --events` writes the files of 1 to 7 August, 1179 events of 1155 different ids. Each of
the 30 orders of those days is a session that ends in an `order_placed` event with the order's id and total. 186 other
sessions are guests who browse and stop at an earlier step, and three messages a day go out to some of the guests, 413
in all, and 136 replies come back. The delivery is not clean. 24 events were sent twice with the same `event_id`, and 37
of the 1179 lines reached the collector after midnight, so the file of a day holds events of the day before.

```bash
python examples/restaurant/generate.py --events --out ldp_demo/restaurant/landing/events
cp -r examples/restaurant/events ldp_demo/restaurant/events
ldp plan ldp_demo/restaurant/events/app_events.json --window 2026-08-01/2026-08-02
ldp backfill ldp_demo/restaurant/events/app_events.json --from 2026-08-01 --to 2026-08-04
ldp backfill ldp_demo/restaurant/events/app_events.json --from 2026-08-02 --to 2026-08-04
ldp query ldp_demo/restaurant/events/app_events.json "SELECT CAST(event_ts AS DATE) AS day, count(*) AS rows, count(DISTINCT event_id) AS events FROM app_events GROUP BY 1 ORDER BY 1"
```

The plan names the route, the target, the schedule and the file of the first window. The schedule is `@daily` because
the `when` of the config is `daily`.

```
...
route            JSONL -> ICEBERG [JSONLToIceberg]
target           raw.app_events
write_mode       append
catalog          local
quality          7 checks, on_failure=fail
sinks            jsonl
schedule         @daily (from when)
window_size      day
timezone         UTC
source_path      ../landing/events/events_2026-08-01.jsonl
window           2026-08-01T00:00:00Z/2026-08-02T00:00:00Z
...
```

The first backfill loads three days, each as a window. The second asks for two of them again and skips both, so the table
does not change. The query counts the rows and the different events of the table for each day that an event happened on.

```
[1/3] 2026-08-01T00:00:00Z/2026-08-02T00:00:00Z  published
[2/3] 2026-08-02T00:00:00Z/2026-08-03T00:00:00Z  published
[3/3] 2026-08-03T00:00:00Z/2026-08-04T00:00:00Z  published
backfill app_events: 3 published, 0 skipped, 0 blocked, 0 failed in 0.1s. Events: ...
backfill app_events: 0 published, 2 skipped, 0 blocked, 0 failed in 0.0s. Events: ...

day         rows  events
----------  ----  ------
2026-08-01   147     142
2026-08-02   157     153
2026-08-03   175     170
(3 rows)
```

The three files hold 479 lines of 465 different events, so 14 lines are copies, and the load keeps them. A query over the
table counts `DISTINCT event_id`, as the one above does. 7 of the 147 rows of 1 August came in the file of 2 August, and
the table has them in the partition of 1 August. The table is partitioned by `day(event_ts)`, and the three loads wrote 5
data files in 3 partitions, so a filter on one day reads 1 or 2 of them. The config has no `window.column`, because a
window that kept only the rows of its day would drop an event that arrives late.

Seven checks hold a day back before it is written. A file that stops at noon fails `freshness`, because the newest event
has to be within 6 hours of the end of the window. A platform that is not `ios` or `android`, a cart with a quantity
below 1, an event with no id and an empty file each fail a check of their own, and the day loads when the file is fixed.
`tests/test_app_events.py` works the numbers of this section out again in plain Python from the generator's events, and
`tests/test_jsonl_source.py` tests the source. Only [the insights layer](#the-insights-layer) copies the events into the
work folder, and it loads three days of them, so the layers before it are as they were.

### The sessions, the funnel and the replies as insights

`insights/app_sessions.json`, `insights/app_funnel.json` and `insights/message_replies.json` run the `sessions`, `funnel`
and `reply_rate` templates of the insights (0.1.7) over the app events, with `user_id` as the entity, `event_ts` as the
time and `event_type` as the kind of event. The first counts the sessions of each day, over the five kinds of event that
the app sends. The second counts the sessions that reached each step from `app_open` to `order_placed`, for the month.
The third counts the messages that were answered within a day, for each day. A session ends after 30 minutes without an
event. The generator keeps a browsing session under 6 minutes long and 45 minutes from the next one of its guest, so 30
minutes tell the sessions apart. The configs read the table of `events/app_events.json`, so it has to hold all seven
days. After the commands of [the app events](#the-app-events), the backfill loads the four days that are missing and
skips the three that are there.

```bash
ldp backfill ldp_demo/restaurant/events/app_events.json --from 2026-08-01 --to 2026-08-08
mkdir -p ldp_demo/restaurant/insights
cp examples/restaurant/insights/*.json ldp_demo/restaurant/insights/
ldp run ldp_demo/restaurant/insights/app_sessions.json
ldp run ldp_demo/restaurant/insights/app_funnel.json
ldp run ldp_demo/restaurant/insights/message_replies.json
ldp query ldp_demo/restaurant/insights/app_funnel.json "SELECT step, step_name, sessions, entities, round(from_previous, 3) AS from_previous, round(from_first, 3) AS from_first FROM app_funnel ORDER BY step"
```

```
step  step_name       sessions  entities  from_previous  from_first
----  --------------  --------  --------  -------------  ----------
   1  app_open             214       117              1           1
   2  menu_view            131        86          0.612       0.612
   3  add_to_cart           78        52          0.595       0.364
   4  checkout_start        43        30          0.551       0.201
   5  order_placed          29        17          0.674       0.136
(5 rows)
```

The three runs pass 10, 8 and 7 checks before they write 7, 5 and 7 rows. The seven days hold 216 sessions of 606 events,
from 26 to 36 sessions a day, and 84 of the sessions are one event long. The funnel says that 131 of the 214 sessions
that opened the app went on to a menu, 78 to a cart, 43 to a checkout and 29 to an order, which is 13.6 percent of them.
The table of sessions has 216 and the funnel starts from 214, because a line that reaches the collector after 7 August
has no file, and six sessions of that day lost one. Two lost their `app_open`, so they are not in the funnel, which
counts only the sessions that have an event of its first step. Two lost an event in the middle, so they stop at the step
before it. The last two lost one of several `add_to_cart` events, which changes no row of the funnel. With every line the
funnel would be 216, 134, 80, 45 and 30.

Of the 413 messages in the table, 135 were answered within a day, which is 32.7 percent, from 22.4 percent on 3 August to
44.4 percent on 6 August. The files hold replies to 136 messages, but one of those messages was sent on 7 August and its
line reached the collector on the 8th, so that reply has no message in the table and no row counts it. 7 August is the
latest day of the data, so its `complete` is false in the sessions and in the replies, and so is the month of the funnel,
because later events can still change them.

`tests/test_insights_events.py` works the rows of all three out again in plain Python, from the generator's events and
from events that it makes up, and runs these configs on the generated events with no dbt. [The insights
layer](#the-insights-layer) runs all six in one command.

## The tables

| Table | Made by | What it holds |
|---|---|---|
| `raw.restaurants` | `config/restaurants.json`, overwrite | The 6 restaurants, from the Excel export, each with a `description` |
| `raw.customers` | `config/customers.json`, overwrite | The 150 customers |
| `raw.menu_items` | `config/menu_items.json`, overwrite | The 36 menu items, each with a `description` |
| `raw.reviews` | `config/reviews.json`, overwrite | The 94 reviews |
| `raw.orders` | `config/orders.json`, append | Every order of every batch loaded, and nothing is removed |
| `raw.order_lines` | `config/order_lines.json`, append | The lines of every order of every batch loaded |
| `silver.fct_orders` | dbt, incremental, upsert on `order_id` | One row for each order, the latest version |
| `gold.churn_by_month` | dbt, table, overwrite | Churn and active customers by month |
| `gold.gold_daily_sales` | dbt, table, overwrite | Orders, revenue and the average ticket for each restaurant on each day |
| `gold.gold_menu_item_weekly` | dbt, table, overwrite | What each menu item sold in each week |
| `gold.gold_restaurant_scorecard` | dbt, table, overwrite | The last 30 days, the rating and the rank in its city for each restaurant |

The other models, the six `stg_` views and `customer_activity_monthly`, stay in dbt. A
model is published when its config has `meta={'ldp_publish': true}`, and `ldp_namespace` says where. The
published models get a config in `config/` next to the ingest configs, so one folder holds every table. A published
model also carries its contract, which is the description of the model and of its columns in `schema.yml` and, for
the gold models, an `owner` and a `grain` in their `meta`. LDP writes it into the Iceberg table, so
`describe_table` of `ldp mcp` shows it. These commands read the tables.

```bash
ldp snapshots ldp_demo/restaurant/config/churn_by_month.json
ldp query ldp_demo/restaurant/config "SELECT c.month, c.churn_rate, count(o.order_id) AS orders FROM churn_by_month c JOIN fct_orders o ON date_trunc('month', o.order_ts) = c.month GROUP BY ALL ORDER BY c.month"
ldp query ldp_demo/restaurant/config/churn_by_month.json "SELECT * FROM churn_by_month WHERE month = DATE '2026-06-01'" --snapshot SNAPSHOT_ID
ldp metrics query ldp_demo/restaurant/config churn_rate,active_customers --grain month
ldp runs ldp_demo/restaurant/config/fct_orders.json
ldp dbt docs ldp_demo/restaurant/dbt --serve
ldp mcp --config ldp_demo/restaurant/config
```

## The tests

`dbt/models/schema.yml` has 41 data tests. Every key has a `unique` and a `not_null` test, except `stg_orders.order_id`,
because the raw orders keep every version of an order, so it is not unique there, and `fct_orders` is where it must be.
Orders have `relationships` tests to customers and to restaurants, `channel` has `accepted_values`, `active_customers` is
`not_null`, and a singular test in `dbt/tests/` checks that `churn_rate` is between 0 and 1. All of them pass on the
generated data.

The quality checks of the ingest configs run before a batch is written, and look at one file. They see its types, its
channels, its restaurants, whether a key is missing and whether an order is in it twice. dbt's tests look at everything
that has been loaded. The same new order in two files, with the same `updated_at`, passes the ingest, because each file has it once,
and fails `unique_fct_orders_order_id` in the build, because `fct_orders` cannot tell which row is the later one. The
build then publishes nothing, because nothing is published unless every model and every test passed, and
`tests/test_restaurant_warehouse.py` does exactly that. Two versions of an order with different `updated_at` are not a
duplicate, and the later one is kept. A batch that repeats orders that were loaded before changes nothing downstream,
because `fct_orders` only takes orders it has no row for and versions that are newer than the one it has.

## The data

`generate.py` writes the data. The same seed always gives the same files, so every number in this README can be
checked.

| File | Rows | What it is |
|---|---|---|
| `restaurants.xlsx` | 6 | An Excel export with an `About` sheet first and a title row above the header |
| `customers.csv` | 150 | Customers and their home city |
| `orders_batch1.csv` | 745 | Orders from January to June 2026 |
| `orders_batch2.csv` | 108 | Orders of July 2026, and 5 late ones from June |
| `orders_2026-08-01.csv` to `orders_2026-08-07.csv` | 30 in all | One drop file a day, for the milestones that schedule a load for each day |
| `order_lines_<batch>.csv` | 2195 in all | The lines of each order. In a daily drop a line also has the `order_ts` of its order, so that a window can pick the lines of a day |
| `menu_items.csv`, `reviews.csv` | 36 and 94 | The menu, and the reviews of some orders |

Each restaurant and each menu item has a `description` of a sentence or two, such as "A quiet cafe for coffee, buns and
cakes, with a few tables in the garden". Nothing in the walkthrough reads it. It is the text that `ldp search --table`
finds a row by, as [the README](../../README.md#search-the-rows-of-a-table) shows, for example
`ldp search --table menu_items --config ldp_demo/restaurant/config "spicy mutton dish"` after `make demo-warehouse`.

`python examples/restaurant/generate.py --out DIR` writes all of them. With `--events` it writes the app events of
[The app events](#the-app-events) and nothing else, an `events_<day>.jsonl` for each day from 1 to 7 August. The
walkthrough lands each batch as `landing/orders.csv` and `landing/order_lines.csv`, the way an export lands in the same
place every time. Two restaurants, `R02` and `R04`, are in Mumbai, so that the rank of a restaurant in its city means
something.

## The orchestration layer

```bash
python examples/restaurant/run.py --workdir ldp_demo/restaurant --layer orchestration   # or: make demo-orchestration
```

The second layer runs the restaurant's nightly drops as a workflow, the way a scheduler would. It needs no extra. It loads the
four small tables that the models read, runs the `models` task, which is the dbt project above, and the `gold` task, which
checks the daily sales table and cuts a release, when the `dbt` extra is installed, and prints a skip line when it is not.
It takes about 10 seconds with dbt and about a second without it. The folder it works in has no `metrics.json`, because
the workflow builds one gold table and a gold build holds the metrics of its folder to the tables that exist.
`--layer orchestration` runs this layer on its own, in a work folder that it clears first, as the other layer does.

| Step | What the platform does | Where |
|---|---|---|
| 1. Drops | Three nights of orders and order lines land in `drops/`. In the file of the third night, one order has a channel that the checks do not accept | `drops/` |
| 2. Plan | `ldp workflow plan` lists the tasks `orders`, `order_lines`, `models`, `gold` and `tidy` in the order they run, with the key of the window | `workflows/daily_orders.json` |
| 3. Backfill | `ldp backfill --from 2026-08-01 --to 2026-08-04` publishes 1 and 2 August, a data gate holds back 3 August with exit status 3, and the tasks that wait for the orders do not run | `workflows/orders.json`, `workflows/order_lines.json` |
| 4. Fix | After the row is fixed, the same command runs only 3 August | |
| 5. Third run | Every window is done, so nothing is read and nothing is written | |
| 6. Next night | `ldp schedule tick --now 2026-08-05T02:05:00Z` loads 4 August. `ldp schedule list`, `ldp runs`, `ldp commits` and `ldp schedule install --print cron` show what happened | |

Without dbt, this is what it prints for the backfills (`<workdir>` is the folder you gave).

```text
== 3. Backfill the three days: the first run
   $ ldp backfill <workdir>/workflows/daily_orders.json --from 2026-08-01 --to 2026-08-04
     [1/3] 2026-08-01T00:00:00Z/2026-08-02T00:00:00Z  published
     [2/3] 2026-08-02T00:00:00Z/2026-08-03T00:00:00Z  published
     [3/3] 2026-08-03T00:00:00Z/2026-08-04T00:00:00Z  blocked
     backfill daily_orders: 2 published, 0 skipped, 1 blocked, 0 failed in 0.4s. Events: <workdir>/workflows/.ldp/events.jsonl
     orders: DataQualityError: 1 of 7 data quality checks failed:
       - accepted_values(channel): 1 of 7 rows have a channel outside ['dine_in', 'takeaway', 'delivery']; e.g. ['drive_thru']
   Exit status 3: a data gate held 3 August back, and the data has to change before another run

== 4. Fix the row, and run the same command again
   $ ldp backfill <workdir>/workflows/daily_orders.json --from 2026-08-01 --to 2026-08-04
     [3/3] 2026-08-03T00:00:00Z/2026-08-04T00:00:00Z  published
     backfill daily_orders: 1 published, 2 skipped, 0 blocked, 0 failed in 0.1s. Events: <workdir>/workflows/.ldp/events.jsonl
```

The [orchestration guide](../../docs/orchestration.md) does the same steps by hand, and adds a replaced day, a retried
task, launchd and cron, and Airflow, Dagster and Prefect.

## The gold layer

```bash
python examples/restaurant/run.py --workdir ldp_demo/restaurant --layer gold   # or: make demo-gold
```

The third layer is the data mart that people who are not engineers can use, which is the restaurant group's revenue, its
best sellers, its ratings and its churn, as tables with an owner, a meaning and a gate. It needs the `dbt` and `excel`
extras, loads the raw tables itself, and takes about 10 seconds.

| Step | What the platform does | Where |
|---|---|---|
| 1. Raw tables | The restaurants, customers, menu and reviews, and the orders and order lines of January to July, load with the checks of their configs | `config/*.json` |
| 2. A faulty batch | The orders of 1 to 7 August arrive as one file with a negative amount, an order of a restaurant that does not exist and an order that is in the file twice. The checks of the orders config stop it, and each failed check is named | `config/orders.json` |
| 3. The week again | The restaurant system sends the week without the faults, and it loads | |
| 4. Model | `ldp dbt build` runs the 12 models and the 41 data tests and publishes the five tables below, each gold table with its contract and its gate | `dbt/` |
| 5. Release | `ldp gold build` checks the four gold tables, checks that the metrics fit them, and cuts release `r1`, which is what readers see | `config/` |
| 6. A metric | `ldp metrics query` gives revenue, orders and the average ticket by cuisine and month | `config/metrics.json` |
| 7. For people | `ldp gold export` writes an Excel file of the scorecard, `ldp gold duckdb` one DuckDB file of the four tables, and `ldp gold docs` a catalog page | `out/` |

**The gate.** This is what the faulty file gets, from the second step of the layer (`<workdir>` is the folder you gave).
The three faults are in three different orders, and the checks find each of them. Nothing of the file is written, so the
raw table has no bad row that a later build would have to carry.

```text
== 2. A faulty batch arrives, and the gate stops it
   The restaurant system sends the orders of 1 to 7 August as one file, landing/orders.csv. It has three
   faults, a negative amount, a restaurant that does not exist and an order that is in the file twice,
   each in an order of its own:
     O000855  total_amount is -40.00
     O000858  restaurant_id is R99
     O000861  the order is in the file twice
   $ ldp run <workdir>/config/orders.json
     ldp: error: 3 of 7 data quality checks failed:
       - accepted_values(restaurant_id): 1 of 31 rows have a restaurant_id outside ['R01', 'R02', 'R03', 'R04', 'R05', 'R06']; e.g. ['R99']
       - unique(order_id, updated_at): 1 duplicated key(s) in (order_id, updated_at) across 2 rows; e.g. {'order_id': 'O000861', 'updated_at': '2026-08-03T12:09:48'} x2
       - range(total_amount): 1 of 31 rows violate total_amount >= 0: 1 below min, 0 above max
   Exit status 3 means that a data gate held the run back, and a retry would not help, because
   the file has to change. Nothing was written, and raw.orders still has 853 rows.
```

Exit status 3 is the status of a data gate in every `ldp` command, so a workflow marks the task `blocked_quality` and a
scheduler does not retry it. The checks that look at one file are in the config of the orders, and the dbt tests are the
second gate, for what one file cannot show, such as the same order in two files.

**The release.** The four gold tables are built by dbt, so `ldp gold build` checks them. Each has the gate that its
model declares in `meta`, a list of checks that also ran before dbt published it.

```text
== 5. Check the gold tables and cut a release: ldp gold build
   $ ldp gold build <workdir>/config
     churn_by_month             checked         7 rows  snapshot <id>  4 of 4 checks passed
     gold_daily_sales           checked       643 rows  snapshot <id>  5 of 5 checks passed
     gold_menu_item_weekly      checked       953 rows  snapshot <id>  5 of 5 checks passed
     gold_restaurant_scorecard  checked         6 rows  snapshot <id>  5 of 5 checks passed
     gold build <workdir>/config: 0 built, 4 checked, 0 blocked, 0 failed, 0 not run in 0.1s
     metrics: 3 semantic models and 6 metrics fit the gold tables
     release r1 cut with 4 tables and 1609 rows in gold
```

A gold table that breaks its gate stops the release, and readers keep the last one. `tests/test_restaurant_gold.py`
breaks each of the four tables twice, with a value out of range and with a repeated row, and checks that.

**The gold tables.**

| Table | Owner | One row is | What is in it |
|---|---|---|---|
| `gold_daily_sales` | restaurant operations | A restaurant on a day it had an order | Orders, revenue and the average ticket, with the city and the cuisine |
| `gold_menu_item_weekly` | kitchen operations | A menu item in a week in which it was ordered | Orders, quantity and revenue. A week starts on Monday |
| `gold_restaurant_scorecard` | restaurant operations | A restaurant | Orders and revenue of the 30 days that end on the newest order, the rating from all its reviews, and its rank in its city by revenue |
| `churn_by_month` | customer insights | A month | Customers at the start, churned, the churn rate and the active customers |

`gold_daily_sales` replaces `revenue_by_restaurant_day` of the warehouse layer, so the example keeps one daily sales table.
Two restaurants are in Mumbai, so that the rank in the city of the scorecard is 1 for one of them and 2 for the other.

**The metrics.** `config/metrics.json` defines six metrics over three of the tables, and every reader gets the same
numbers, from the command line, from an agent that calls `query_metric`, or from Python.

| Metric | Table | How it is computed | Grains |
|---|---|---|---|
| `revenue` | `gold_daily_sales` | The sum of `revenue` | day to year |
| `orders` | `gold_daily_sales` | The sum of `orders` | day to year |
| `avg_ticket` | `gold_daily_sales` | The sum of `revenue` over the sum of `orders` | day to year |
| `avg_rating` | `gold_restaurant_scorecard` | The sum of the stars over the number of reviews | none, it is as of one day |
| `churn_rate` | `churn_by_month` | `churned` over `customers_at_start` | month |
| `active_customers` | `churn_by_month` | The sum of `active_customers` | month |

An average ticket is the revenue of a period over its orders, and not the average of the daily average tickets. The rating of
a city is all its stars over all its reviews, and not the average of the ratings of its restaurants. The churn is only by month,
because adding up months would count a customer once for each month.

```bash
ldp metrics query ldp_demo/restaurant/config revenue,avg_ticket --by cuisine --grain month
ldp gold list ldp_demo/restaurant/config
ldp gold show ldp_demo/restaurant/config gold_daily_sales
ldp gold export ldp_demo/restaurant/config gold_restaurant_scorecard scorecard.xlsx
ldp mcp --config ldp_demo/restaurant/config --layer gold
```

**The daily workflow.** `workflows/daily_orders.json` runs the same steps every night. It loads the day's orders and lines,
builds the daily sales model with dbt, runs the `gold` task, which checks the gold table and cuts a release, and tidies the
orders table. A day that a gate holds back cuts no release, so the readers of the gold layer see the last good one. The
[orchestration layer](#the-orchestration-layer) above shows it, and the work folder of that layer has the releases `r1` to
`r4`, one for each night that passed.

The [gold layer guide](../../docs/gold.md) does the same steps by hand with the `ldp` commands. It adds the contract of a gold table, a gate that holds a release back, the catalog, the metrics file, the files for people and an agent that reads only the gold tables.

## The monitoring layer

```bash
python examples/restaurant/run.py --workdir ldp_demo/restaurant --layer monitoring   # or: make demo-monitor
```

The fourth layer watches the orders through five nights, the way a monitor on a laptop would. It needs no extra. The
revenue step reads a gold table, so it runs when the `dbt` extra is installed and prints a skip line when it is not, and
every other step runs on the raw orders. It takes about 15 seconds with dbt and about a second without it. The committed
orders config stays as it is for the other layers, and the copy in the work folder gets the SLA, an `iceberg` and a
`jsonl` sink, and a file that the alerts go to. Every normal night repeats the first 8 orders of the first week of
August on a new date, so each number is easy to follow, and `--now` plays the clock. `python examples/restaurant/generate.py
--out exports --monitoring` writes the same nights as files, for the guide.

| Step | What the platform does | Where |
|---|---|---|
| 1. The SLA | The orders are late after 26 hours and too late after 48, short under 5 rows, a warning for any change of columns, and in error for a day of revenue under 1000 | `config/orders.json` of the work folder |
| 2. A late table | The night of 3 August loads. `ldp monitor --now` 50 hours after its newest order reports a freshness error with exit status 2 and writes one alert | `.ldp/alerts.jsonl` |
| 3. A short batch | 6 August has 3 orders where a normal night has 8. The freshness alert is resolved, and `volume.rows` is an error | |
| 4. A new column | From 7 August the file has a `discount` column. The volume alert is resolved, and `schema` is a warning | |
| 5. A revenue drop | 8 August has the right orders at a tenth of the amounts. The load is the right size, so only `metric.revenue.value` is an error. The schema warning is resolved | `config/metrics.json` |
| 6. A fresh night | 9 August is normal again. The revenue alert is resolved, and a second look five minutes later sends nothing | |
| 7. One screen | `ldp status` shows every pipeline, and `--html` writes the same screen as a page | `status.html` |

With dbt it ends with this summary. Without dbt the metric column says `-`, the fourth look exits with 0, and there are 6
alerts in place of 8.

```text
   look  at                    after                      exit  freshness  volume  schema  metric   alerts
   ----  --------------------  -------------------------  ----  ---------  ------  ------  -------  ------
      1  2026-08-05T21:34:26Z  a normal day                  2  error      ok      ok      unknown       1
      2  2026-08-07T06:00:00Z  a short day                   2  ok         error   ok      ok            2
      3  2026-08-08T06:00:00Z  a day with a new column       0  ok         ok      warn    ok            2
      4  2026-08-09T06:00:00Z  a day with a revenue drop     2  ok         ok      ok      error         2
      5  2026-08-10T06:00:00Z  a fresh day                   0  ok         ok      ok      ok            1
      6  2026-08-10T06:05:00Z  a second look                 0  ok         ok      ok      ok            0
```

`ldp status` runs with `--now` in the past, so it leaves out the run events that the demo wrote when you ran it, and
`last_run` is empty. With the clock and the data of a real night it shows them. Set `LDP_SLACK_WEBHOOK` to a Slack
incoming webhook and the same alerts reach Slack too.

The [monitoring guide](../../docs/monitoring.md) does the same steps by hand with the `ldp` commands. It adds the reference
for each monitor, the history, the status screen, a cron and a launchd recipe that looks every 15 minutes, a Healthchecks.io
heartbeat, and what a monitor on a laptop cannot do.

## The bi layer

```bash
python examples/restaurant/run.py --workdir ldp_demo/restaurant --layer bi   # or: make demo-bi
```

The fifth layer turns the gold tables into reports that people read. It needs the `dbt` extra and no other, because it
loads the restaurants from CSV, and without dbt it prints the install command and exits with 1. It is offline. The one
connection that it opens is to a stub of Slack on 127.0.0.1, and it takes about 5 seconds.

| Step | What the platform does | Where |
|---|---|---|
| 1. The gold tables | The orders to the end of July, which is Friday 31 July, load. `ldp dbt build` builds the data mart and `ldp gold build` cuts release `r1`, which is what a report reads | `warehouse/`, `config/` |
| 2. Two reports | `daily_sales` and `weekly_review` name the tables, the queries and the blocks, and their tiles name the metrics `orders`, `revenue` and `avg_ticket`. `ldp report check` runs every query once | `reports/` |
| 3. A site | `ldp report build` builds both reports for Monday 27 to Friday 31 July into pages that open with no network, and an index that links them. Each page ends with a data health panel | `site/index.html` |
| 4. A message to Slack | `ldp report send` sends `daily_sales` for 31 July. A dry run posts nothing, the send posts once, and the second send finds the delivery in the events and skips it. `ldp runs` lists the build, the delivery and the skipped duplicate | `.ldp/events.jsonl` |
| 5. For BI tools | `ldp gold duckdb` writes one DuckDB file with every gold table | `out/gold.duckdb` |

A report is built for one window, and a tile compares the last period of the window with the period before it.
`daily_sales` has tiles by day and queries that read the last day of the window. A window of one day, as when it goes out
every morning, has no day before it, so its tiles show no change. A site is built for one window, so step 3 gives both
reports the week so far, and each tile of `daily_sales` shows 31 July with its change from 30 July. `weekly_review` has
tiles by week and shows all of its window, so give it a whole week when you send it, such as
`--window 2026-07-20/2026-07-27`.

The reports keep the default time zone, UTC. A window of dates, such as `2026-07-27/2026-08-01`, is read as UTC, and the
queries compare it with the `day` column, which has no time zone. With `"timezone": "Asia/Kolkata"` that window starts at
05:30 there, and a query that reads from `$window_start`, such as the sentence of `weekly_review`, loses the first day,
while the tiles do not. For restaurants in another zone, set `timezone` and write the window with an offset, as
[Define a report](../../README.md#define-a-report) says, such as `2026-07-27T00:00:00+05:30/2026-08-01T00:00:00+05:30`.

The delivery of a report names the environment variable `LDP_SLACK_WEBHOOK` and never an address. The layer starts
`webhook_stub.py`, which answers `ok` as Slack does and keeps what it is sent, and points the variable at it while the
layer runs, so a real address in that variable is not used. To see a message arrive, run the stub in a terminal of its own
with `python examples/restaurant/webhook_stub.py`, set `LDP_SLACK_WEBHOOK` to the address that it prints, and run
`ldp report send` from another. With the address of a real Slack webhook in the variable the same command posts to Slack.

```bash
ldp report build ldp_demo/restaurant/reports/weekly_review.json --window 2026-07-20/2026-07-27 --out weekly_review.html
ldp report send ldp_demo/restaurant/reports/weekly_review.json --window 2026-07-20/2026-07-27 --dry-run
ldp runs ldp_demo/restaurant/reports/daily_sales.json
pip install "local-data-platform[notebook]"
ldp dashboard --config ldp_demo/restaurant/config --reports ldp_demo/restaurant/reports
```

The [reporting guide](../../docs/reporting.md) does the same steps by hand with the `ldp` commands. It writes a report
from one table to tiles, charts and a sentence, lets a tile name a metric, explains the window and the time zone, holds a
report back when its data is stale, builds a folder into a site, and sends a report to a stub of Slack once and every
morning. The [dashboard guide](../../docs/dashboard.md) describes the live page, and the
[BI tool recipes](../../docs/bi_tools.md) open the DuckDB file in Superset, Metabase and Evidence.

## The insights layer

```bash
python examples/restaurant/run.py --workdir ldp_demo/restaurant --layer insights   # or: make demo-insights
```

The sixth layer answers the questions that a data scientist is asked first, on the orders and on the events of the app. It
needs the `duckdb` extra and no other, because the insights read the raw tables, so it has no dbt step and no Excel file,
and without DuckDB it prints the install command and exits with 1. It needs no layer before it, so it starts from a clean
folder as the others do. It is offline, starts no process, and takes about 2 seconds.

| Step | What the platform does | Where |
|---|---|---|
| 1. The raw orders | The orders to the end of July, which is Friday 31 July, load in two batches into `raw.orders`, 853 rows | `warehouse/`, `config/` |
| 2. The app events | `ldp backfill` loads the events of 1 to 3 August as three windows. Asking for 2 August again finds the window published and writes nothing. The table holds 479 lines of 465 different events | `events/`, `landing/events/` |
| 3. Six insights | `ldp run` makes `churn_rate`, `cohort_retention`, `churn_training`, `app_sessions`, `app_funnel` and `message_replies` in the `gold` namespace, each with its contract and its checks | `insights/` |
| 4. Two answers | `ldp query` reads the churn of each month and the funnel of the three days. 89 sessions opened the app and 13 of them placed an order | |
| 5. The training set | `ldp datasets pin` keeps the train split, 277 rows of 99 customers, as `churn_train@v1`, and the test split, 79 rows of 27 customers, as `churn_test@v1` | `warehouse/.ldp/datasets/` |
| 6. A file for a model | `ldp datasets export` writes `churn_train@v1` as a CSV file with a header and 277 lines | `out/churn_train.csv` |

The layer ends with a table of the rows and the snapshots of every table that it wrote. The work folder is the project that
[the churn notebook](#the-churn-notebook) reads, so `make notebook` opens it next. These commands go on from it.

```bash
ldp profile ldp_demo/restaurant/insights/churn_training.json --dataset churn_train@v1
ldp insights show funnel
ldp insights render ldp_demo/restaurant/insights/app_funnel.json
ldp datasets list --warehouse ldp_demo/restaurant/warehouse
python examples/restaurant/notebooks/churn.py --workdir ldp_demo/restaurant
```

The [insights guide](../../docs/insights.md) does the same steps by hand with the `ldp` commands, and goes on to the
parameters of a template, the point in time features, a profile, the notebook and a table of your own. It says plainly what
insights cannot do. `tests/test_restaurant_insights.py` runs the layer with every process made to fail, so it shows that the
layer needs no dbt, and it checks every number that the layer prints against plain Python that works it out again from the
generator.

## Files

| Path | What it is |
|---|---|
| `generate.py` | The seeded generator |
| `config/` | The seven ingest configs and `metrics.json`. `run.py` copies them into the work folder, and `ldp dbt` writes the published models' configs next to them |
| `dbt/` | The dbt project: `dbt_project.yml`, `profiles.yml`, `ldp_dbt.json`, the models, `schema.yml` and a singular test |
| `workflows/` | The daily workflow, `daily_orders.json`, and the two windowed configs it runs, `orders.json` and `order_lines.json`. They read the files of `drops/` |
| `reports/` | The two report files of the bi layer, `daily_sales.json` and `weekly_review.json`, which `run.py` copies into the work folder |
| `events/` | The config of the app events, `app_events.json`, which loads the files of `landing/events` into `raw.app_events`. `run.py` copies it for the insights layer only |
| `insights/` | The six insight configs. `churn_rate.json`, `cohort_retention.json` and `churn_training.json` read `config/orders.json`, and `app_sessions.json`, `app_funnel.json` and `message_replies.json` read `events/app_events.json`. `run.py` copies them for the insights layer only |
| `notebooks/` | `churn.py`, the marimo notebook of [the churn notebook](#the-churn-notebook). `run.py` does not copy it, and it writes nothing |
| `run.py` | The narrated walkthrough |
| `webhook_stub.py` | A stub of a Slack webhook on 127.0.0.1 for the bi layer. It can also run on its own |
| `airflow_dag.py` | A one-task Airflow 3 DAG that loads the daily drops, one data interval at a time. [The Airflow guide](../../docs/airflow.md) runs it |
| `PRD.md` | The product requirements, and the tables of the example |

The work folder gets `landing/`, `warehouse/`, `config/`, `dbt/`, `workflows/`, `reports/`, `drops/` and `out/`, `events/` and
`insights/` when the insights layer copies them, `site/` when the bi layer builds it, `.ldp/` when a scheduler ticks, a monitor sends an alert or a report is built or sent, `status.html` when the
monitoring layer ends, and a marker file. `run.py` clears those folders on each run, and refuses a folder that it did not create.

## Tests

`tests/test_restaurant_example.py` covers the generator, the configs, the ingest and the dbt project without running
dbt. `tests/test_restaurant_warehouse.py` runs the whole walkthrough with dbt (it needs the `dbt` extra, and `pytest -m dbt`
runs it) and checks the numbers above, a batch with a duplicate order, `ldp dbt docs` and the #47 churn example.
`tests/test_orchestration_demo.py` runs the orchestration layer offline, without dbt in every job and with dbt in the
`dbt` job, and `tests/test_docs_orchestration.py` runs every command of the orchestration guide.
`tests/test_restaurant_gold.py` runs the gold layer with dbt, and checks the blocked batch, the row counts, every gold
gate, the release and the metrics against numbers that it works out in plain Python from the generated data.
`tests/test_insights_cohorts.py` runs the two insights on the generated orders with no dbt,
`tests/test_insights_training.py` does the same for the training set, and
`tests/test_restaurant_insights.py` runs the insights layer with no dbt and checks everything that it prints against plain
Python, and compares the three insights of the orders with the model and the metric with dbt. `tests/test_docs_insights.py`
runs every command of the insights guide.
`tests/test_insights_events.py` runs the three insights over the app events on the generated events with no dbt.
`tests/test_notebook.py` runs the churn notebook as a script and with marimo's own runner on a project that it builds with no dbt, and checks the Makefile targets of the notebook.
`tests/test_restaurant_monitoring.py` runs the monitoring layer offline, without dbt in every job and with dbt in the `dbt`
job, and checks every alert it sends, and `tests/test_docs_monitoring.py` runs every command of the monitoring guide.
`tests/test_restaurant_bi.py` runs the bi layer with dbt, and checks the figures of 31 July against numbers that it works
out from the generated orders, the site, the message to the stub and the send that is skipped. `tests/test_restaurant_reports.py`
checks the report files, the stub and the Makefile target without dbt.
