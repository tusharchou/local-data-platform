# Report on the gold tables with a page, a site and a daily message in Slack, on your laptop

**You will learn** how to turn a gold table into a report that people read. You will write a report as a JSON file, build it into one HTML page that opens with no server, build a folder of reports into a site, send one to Slack once a day without double posts, and see why a number in a report agrees with `ldp metrics query`. The data is the restaurant chain of the earlier guides, and nothing leaves your machine.

**It takes** about 60 minutes. The commands run in about 30 seconds, and the rest is reading.

**You need** Python 3.12 or newer, git, and a clone of this repo, because the data comes from the restaurant example in `examples/restaurant`. The chapter uses the `dbt` extra, as [the gold layer guide](gold.md) does, and Part 9 uses the `notebook` extra.

## The story

The owner of the restaurant chain reads the same numbers every morning, in a spreadsheet that someone updates by hand. She wants five things.

1. The sales of yesterday in her Slack channel at eight o'clock.
2. A review of the week on Monday, with the best sellers and how each restaurant is rated.
3. A page that she can open on a train, with no network.
4. Numbers that are the ones that the metrics of [the gold layer guide](gold.md) give, so that nobody asks which one is right.
5. A message that does not go out twice, and does not go out on old data without saying so.

The chapter has nine parts, and they are what a small data team does about it.

1. Write a report that is one table, check it, and build it as a page.
2. Add tiles, two charts and a sentence.
3. Let a tile name a metric.
4. Say which days the report is about, and in which time zone.
5. Say whether the data is fresh.
6. Build a folder of reports into a site.
7. Send a report to Slack once.
8. Send it every morning.
9. Open the same tables in a BI tool or a dashboard.

## Install

<!-- docs-runner: skip it installs the package, and this run already has it -->
```bash
pip install -e ".[dbt]"
```

Everything in this guide runs offline. The one connection that it opens is to a small program on your own machine that stands in for Slack.

## Make the data

The gold tables of the restaurant example are the data of this chapter. The `bi` layer of the example loads the orders of January to July, builds the gold tables with dbt and cuts a release of them, which takes about 5 seconds. Everything goes into `ldp_demo/reporting`, and git ignores `ldp_demo`, so you can delete the folder to start again. The generator uses a fixed seed, so you get the same numbers as this page.

```bash
python examples/restaurant/run.py --workdir ldp_demo/reporting --layer bi --quiet
cd ldp_demo/reporting
```

<!-- docs-runner: output -->
```text
restaurant: {'gold.churn_by_month': {'rows': 6, 'snapshots': 1}, 'gold.gold_daily_sales': {'rows': 621, 'snapshots': 1}, ...
```

The orders end on Friday 31 July, so in this story it is the morning of Saturday 1 August. The layer also wrote two finished reports, built a site and sent one message to a stub of Slack, because it is the demo of the milestone. This chapter does not use them yet. It writes its own reports in a folder called `mine`, one part at a time, so that you see what each key of a report file does, and the finished ones wait in `reports`.

| Path | What it is |
|---|---|
| `config/` | The configs of the tables, and `metrics.json` with the metrics of the gold layer guide |
| `warehouse/` | The Iceberg tables, raw, silver and gold |
| `reports/` | The two finished reports of the example, `daily_sales.json` and `weekly_review.json` |
| `site/` | The site that the layer built from them |
| `.ldp/events.jsonl` | The events of that run, which the reports of this chapter do not write to |
| `out/gold.duckdb` | One DuckDB file with every gold table, for Part 9 |

The reports of this chapter read three gold tables.

| Table | One row is |
|---|---|
| `gold.gold_daily_sales` | A restaurant on a day that it had an order, with its orders and revenue |
| `gold.gold_menu_item_weekly` | A menu item in a week in which it was ordered, with its quantity and revenue |
| `gold.gold_restaurant_scorecard` | A restaurant, with its orders and revenue of 30 days, its rating and its rank in its city |

## Part 1. A report that is one table

A report is a JSON file with `"kind": "Report"`. It says which tables it reads, which queries it runs and which blocks it shows, so that a report is reviewed, versioned and checked like any other file of the project. This one has a query and a block that shows its rows.

```bash
mkdir -p mine
cat > mine/daily_sales.json <<'EOF'
{
  "apiVersion": "ldp/v1",
  "kind": "Report",
  "identifier": "daily_sales",
  "who": "restaurant operations",
  "what": "Orders and revenue of the restaurants on one day",
  "metadata": {
    "title": "Daily sales",
    "tables": {"config": ["../config"], "allow": ["gold.*"]},
    "queries": {
      "by_restaurant": {"sql": "SELECT restaurant_name, sum(orders) AS orders, sum(revenue) AS revenue FROM gold_daily_sales WHERE day >= $window_start AND day < $window_end GROUP BY 1 ORDER BY 3 DESC"}
    },
    "blocks": [
      {"type": "table", "query": "by_restaurant"}
    ]
  }
}
EOF
```

The keys are these.

- `identifier` names the report. It is the name that `ldp runs` and a site use.
- `who` and `what` say who owns the report and what it is for, as every `ldp` file does.
- `metadata.tables` says where the tables are. `config` is a config file or a folder of them, relative to the report file, and the tables of those configs are found as `ldp mcp` finds them. `allow` lists the tables that a query may read, so a report that names `gold.*` cannot read a raw table by mistake.
- `metadata.queries` maps a name to a query. A query is one read-only `SELECT` or `WITH`, and it names a table by its short name, `gold_daily_sales`.
- `$window_start` and `$window_end` are the days that the report is about. You give them with `--window` when you run it, and DuckDB binds them, so nothing is pasted into the SQL.
- `metadata.blocks` is what the report shows, in order.

`ldp report check` validates the file and runs every query once. It writes nothing.

```bash
ldp report check mine/daily_sales.json --window 2026-07-31/2026-08-01
```

<!-- docs-runner: output -->
```text
daily_sales (daily_sales.json): ok, 1 query ran in ... ms
  window 2026-07-31T00:00:00Z/2026-08-01T00:00:00Z, time zone UTC
...
by_restaurant...query...3...restaurant_name, orders, revenue...
...
gold.gold_daily_sales...release r1, cut...
```

It says how many rows each query returned, how long it took, and which version of each table it read. A report reads each table as the current gold release holds it, so it agrees with `ldp metrics query` and with the files of the gold layer, and `--release r1` or `--live` changes that. Without a window the same command lists the query as a problem and exits with 1.

```bash
ldp report check mine/daily_sales.json 2>&1 >/dev/null || echo "exit status $?"
```

<!-- docs-runner: output -->
```text
daily_sales.json: 1 problem:
  - metadata.queries.by_restaurant.sql: uses $window_start and $window_end, and no window was given. Pass --window START/END, or yesterday
exit status 1
```

`ldp report build` runs the report as `check` does and writes it. The default is one HTML page. `--format md` writes the same blocks as Markdown and `--out -` writes to the terminal, which is the quickest way to read a report.

```bash
ldp report build mine/daily_sales.json --window 2026-07-31/2026-08-01 --format md --out -
```

<!-- docs-runner: output -->
```text
# Daily sales

Orders and revenue of the restaurants on one day

**Window** 2026-07-31 00:00 to 2026-08-01 00:00, UTC

| restaurant\_name | orders | revenue |
| --- | ---: | ---: |
| Biryani Bazaar | 1 | 1740 |
| Spice Route | 1 | 900 |
| Chaat Junction | 1 | 560 |

## Data health
...
```

Three restaurants had an order on 31 July, 3 orders in all, and they took 3200. The page also has a data health panel and a note on how it was made, which Part 5 explains. The line that starts with the name of the report goes to standard error and the report goes to standard output, so a pipe gets the report only.

Now the page.

```bash
ldp report build mine/daily_sales.json --window 2026-07-31/2026-08-01 --out mine/daily_sales.html
```

<!-- docs-runner: output -->
```text
daily_sales (daily_sales.json): built mine/daily_sales.html as html, ... bytes, 1 query and 1 block, in ... ms
```

<!-- docs-runner: skip it opens a window of your browser -->
```bash
open mine/daily_sales.html   # xdg-open on Linux
```

The page is one file. It loads nothing from the network, so it opens from a folder, from a shared drive or from an email, in the light or the dark theme, and it fits the width of a phone. Every value in it is escaped, and the file is written whole or not at all, so a report that fails leaves the page that was there.

## Part 2. Tiles, charts and a sentence

A report has five kinds of block. A `kpi` is a big number, a `bar` and a `line` are charts, a `table` is a table, and a `text` is a sentence that takes numbers from a query. This version of the file has all five. The sentence and the tiles read one row of a new query, `day_total`, and the line reads the last 14 days.

```bash
cat > mine/daily_sales.json <<'EOF'
{
  "apiVersion": "ldp/v1",
  "kind": "Report",
  "identifier": "daily_sales",
  "who": "restaurant operations",
  "what": "Orders and revenue of the restaurants on one day",
  "metadata": {
    "title": "Daily sales",
    "tables": {"config": ["../config"], "allow": ["gold.*"]},
    "queries": {
      "day_total": {"sql": "SELECT sum(orders) AS orders, sum(revenue) AS revenue FROM gold_daily_sales WHERE day >= $window_start AND day < $window_end"},
      "by_restaurant": {"sql": "SELECT restaurant_name, sum(revenue) AS revenue FROM gold_daily_sales WHERE day >= $window_start AND day < $window_end GROUP BY 1 ORDER BY 2 DESC"},
      "last_14_days": {"sql": "SELECT day, sum(revenue) AS revenue FROM gold_daily_sales WHERE day >= CAST($window_end AS DATE) - 14 AND day < $window_end GROUP BY 1 ORDER BY 1"}
    },
    "blocks": [
      {"type": "text", "text": "{day_total.orders} orders took {day_total.revenue} in the window."},
      {"type": "kpi", "title": "Orders", "query": "day_total", "value": "orders", "format": "integer"},
      {"type": "kpi", "title": "Revenue", "query": "day_total", "value": "revenue", "format": "number:2"},
      {"type": "bar", "title": "Revenue by restaurant", "query": "by_restaurant", "x": "restaurant_name", "y": "revenue"},
      {"type": "line", "title": "Revenue of the last 14 days", "query": "last_14_days", "x": "day", "y": "revenue"},
      {"type": "table", "title": "Revenue by restaurant", "query": "by_restaurant", "formats": {"revenue": "number:2"}}
    ]
  }
}
EOF
ldp report build mine/daily_sales.json --window 2026-07-31/2026-08-01 --format md --out -
```

<!-- docs-runner: output -->
```text
# Daily sales

Orders and revenue of the restaurants on one day

**Window** 2026-07-31 00:00 to 2026-08-01 00:00, UTC

3 orders took 3200 in the window.

- **Orders** 3
- **Revenue** 3,200.00

## Revenue by restaurant
...
```

- A `kpi` takes `query` and `value`, which is the column to show. `format` is `integer`, `number:N`, `percent:N` or `currency:CODE`, such as `currency:INR`, and the same format writes the number in a tile, on the axis of a chart and in a table.
- A `bar` and a `line` take `x` and `y`, and a `series` column splits them into lines of their own, at most eight. A chart is drawn by `ldp` as inline SVG with a title for a screen reader, and the table under it repeats every value. In Markdown a chart is that table.
- A `table` takes `columns`, `formats` and `max_rows`, and says how many rows it left out.
- A `text` has paragraphs, and `{day_total.orders}` takes the value of a column from the first row of a query. `{{` and `}}` write braces.

A query can also take a value that you pass in. A `parameters` key declares it with a type and a default, a query uses it as `$name`, and `--param name=value` changes it for one run.

```bash
mkdir -p try
cat > try/top_items.json <<'EOF'
{
  "apiVersion": "ldp/v1",
  "kind": "Report",
  "identifier": "top_items",
  "who": "kitchen operations",
  "what": "The best sellers of a week",
  "metadata": {
    "title": "Best sellers",
    "tables": {"config": ["../config"], "allow": ["gold.*"]},
    "parameters": {"top_n": {"type": "integer", "default": 5}},
    "queries": {
      "top": {"sql": "SELECT item_name, quantity FROM gold_menu_item_weekly WHERE week = DATE '2026-07-27' ORDER BY quantity DESC, item_name LIMIT $top_n"}
    },
    "blocks": [{"type": "table", "query": "top"}]
  }
}
EOF
ldp report build try/top_items.json --window 2026-07-27/2026-08-01 --param top_n=3 --format md --out - 2>/dev/null | sed -n '7,/^## Data health/p'
```

<!-- docs-runner: output -->
```text
| item\_name | quantity |
| --- | ---: |
| Luchi | 8 |
| Pani puri | 8 |
| Veg biryani | 8 |
## Data health
```

DuckDB binds the value, so a parameter cannot change the shape of the query. A query that uses `?`, `$1` or a name that the report did not declare is a problem that `ldp report check` lists.

## Part 3. A tile that names a metric

The tiles of Part 2 hold a number that a query made. The gold layer already says what revenue is, once, in `config/metrics.json`, and a tile can name it instead. Then the report and `ldp metrics query` give the same number, because both read the same definition from the same release.

```bash
ldp metrics list config | cut -c1-100
```

<!-- docs-runner: output -->
```text
metric...description...owner...
...
revenue...restaurant operations...
orders...restaurant operations...
avg_ticket...restaurant operations...
...
```

A metric block takes `metric`, a `grain` of `day`, `week`, `month`, `quarter` or `year`, `by` for dimensions such as `restaurant`, and `filters`. This version of the file drops the sentence and the two tiles of Part 2 for three tiles that name metrics, keeps the bar and the line, and shows the best sellers of last week in the table. A sentence takes its numbers from a query, so it goes.

```bash
python - <<'EOF'
import json

path = "mine/daily_sales.json"
report = json.load(open(path))
metadata = report["metadata"]
metadata["queries"] = {
    "by_restaurant": {"sql": "SELECT restaurant_name, sum(revenue) AS revenue FROM gold_daily_sales WHERE day = CAST($window_end AS DATE) - 1 GROUP BY 1 ORDER BY 2 DESC"},
    "last_14_days": metadata["queries"]["last_14_days"],
    "top_items": {"sql": "SELECT item_name, restaurant_name, quantity, revenue FROM gold_menu_item_weekly WHERE week = CAST(date_trunc('week', CAST($window_end AS DATE) - 1) AS DATE) - 7 ORDER BY quantity DESC, item_name LIMIT 5"},
}
metadata["blocks"] = [
    {"type": "kpi", "title": "Orders", "metric": "orders", "grain": "day", "format": "integer"},
    {"type": "kpi", "title": "Revenue", "metric": "revenue", "grain": "day", "format": "number:2"},
    {"type": "kpi", "title": "Average ticket", "metric": "avg_ticket", "grain": "day", "format": "number:2"},
    {"type": "bar", "title": "Revenue by restaurant", "query": "by_restaurant", "x": "restaurant_name", "y": "revenue"},
    {"type": "line", "title": "Revenue of the last 14 days", "query": "last_14_days", "x": "day", "y": "revenue"},
    {"type": "table", "title": "Top menu items of last week", "query": "top_items", "formats": {"revenue": "number:2"}},
]
json.dump(report, open(path, "w"), indent=2)
EOF
ldp report check mine/daily_sales.json --window 2026-07-31/2026-08-01
```

<!-- docs-runner: output -->
```text
daily_sales (daily_sales.json): ok, 6 queries ran in ... ms
  window 2026-07-31T00:00:00Z/2026-08-01T00:00:00Z, time zone UTC
...
blocks[0]...metric...day, orders...
blocks[1]...metric...day, revenue...
blocks[2]...metric...day, avg_ticket...
...
```

The check lists each metric block as a query of its own, with `metric` as its kind. The queries now count from the end of the window. The bar reads its last day, `CAST($window_end AS DATE) - 1`, the line reads the 14 days that end with it, and the table reads the week before it, for a reason that two commands from now shows. First, the numbers agree.

```bash
ldp metrics query config orders,revenue,avg_ticket --grain day --from 2026-07-31 --to 2026-08-01
ldp report build mine/daily_sales.json --window 2026-07-31/2026-08-01 --format md --out - 2>/dev/null | grep '^- '
```

<!-- docs-runner: output -->
```text
day...orders...revenue...avg_ticket
...
2026-07-31...3...3,200.00...1,066.67
...
read release r1, cut...
- **Orders** 3
- **Revenue** 3,200.00
- **Average ticket** 1,066.67
```

A tile shows the last period of the window and compares it with the period before it, and it reads only the days of the window. A report built for one day has no day before it, so its tiles show no change. Give the same report two days and each tile shows 31 July with its change from 30 July.

```bash
ldp report build mine/daily_sales.json --window 2026-07-30/2026-08-01 --format md --out - 2>/dev/null | grep '^- '
```

<!-- docs-runner: output -->
```text
- **Orders** 3 (0.0% from 3)
- **Revenue** 3,200.00 (+85.0% from 1,730.00)
- **Average ticket** 1,066.67 (+85.0% from 576.67)
```

That is why the queries read the last day of the window. A query that read the whole window would show the sales of both days next to tiles about one of them, and a report that goes out every morning with a window of one day would not notice. The tile comes from the metrics layer, and it is the metrics layer that decides what a day is, so a restaurant day cannot mean one thing in a report and another in a spreadsheet.

A tile can ask for a metric only if the metric has a time dimension. The rating of the scorecard has none, because a scorecard is as of the newest order, so a report refuses it and says why. A query on the scorecard is the way to show a rating, and Part 7 does.

```bash
python - <<'EOF'
import json

report = json.load(open("mine/daily_sales.json"))
report["identifier"] = "rating_tile"
report["metadata"]["blocks"] = [{"type": "kpi", "title": "Rating", "metric": "avg_rating", "format": "number:2"}]
json.dump(report, open("try/rating_tile.json", "w"), indent=2)
EOF
ldp report check try/rating_tile.json --window 2026-07-31/2026-08-01 2>&1 >/dev/null || echo "exit status $?"
```

<!-- docs-runner: output -->
```text
rating_tile.json: 1 problem:
  - metadata.blocks[0].metric: restaurant_scorecard has no time dimension, so a grain or a range of days does not apply to 'avg_rating'
exit status 1
```

## Part 4. Which days, and in which time zone

A window is `START/END`. Both ends are dates or times, and the end is not part of the window, so `2026-07-31/2026-08-01` is the day of 31 July. A window can also be one of three words, `yesterday`, `last-week` or `last-month`, which count the days in the time zone of the report, so a report that goes out every morning says `--window yesterday` and needs no date. `ldp run` and `ldp backfill` read a window the same way.

A query sees the window as two wall-clock times in the `timezone` of the report, which is UTC unless the report says another. That is what makes a range from `$window_start` up to `$window_end` cut a day at the same moment in a `DATE`, a `TIMESTAMP` and a `TIMESTAMPTZ` column, whatever the time zone of the machine. It also has a consequence that is worth seeing once. Dates in `START/END` are read as UTC, so in another time zone the window does not start at midnight.

```bash
python - <<'EOF'
import json

report = {
    "apiVersion": "ldp/v1",
    "kind": "Report",
    "identifier": "first_day",
    "who": "restaurant operations",
    "what": "The first day that a window reads",
    "metadata": {
        "title": "First day",
        "tables": {"config": ["../config"], "allow": ["gold.*"]},
        "queries": {"first_day": {"sql": "SELECT min(day) AS first_day, sum(orders) AS orders FROM gold_daily_sales WHERE day >= $window_start AND day < $window_end"}},
        "blocks": [{"type": "table", "query": "first_day"}],
    },
}
json.dump(report, open("try/first_day.json", "w"), indent=2)
report["identifier"] = "first_day_kolkata"
report["metadata"]["timezone"] = "Asia/Kolkata"
json.dump(report, open("try/first_day_kolkata.json", "w"), indent=2)
EOF
for name in first_day first_day_kolkata; do
  ldp report build try/$name.json --window 2026-07-27/2026-08-01 --format md --out - 2>/dev/null | sed -n '5,9p'
done
```

<!-- docs-runner: output -->
```text
**Window** 2026-07-27 00:00 to 2026-08-01 00:00, UTC
| first\_day | orders |
| --- | ---: |
| 2026-07-27 | 20 |
**Window** 2026-07-27 05:30 to 2026-08-01 05:30, Asia/Kolkata
| first\_day | orders |
| --- | ---: |
| 2026-07-28 | 14 |
```

In Kolkata the window starts at half past five in the morning, a `DATE` of 27 July is midnight, and the first day is lost, which takes 6 of the 20 orders of the window. The tiles of a metric do not have this problem, because the metrics layer counts whole days, but a query that reads from `$window_start` does. Two things cure it. Write the window with an offset, which names the days of that zone, or let the words do it, because `yesterday` counts in the time zone of the report.

```bash
ldp report build try/first_day_kolkata.json --window 2026-07-27T00:00:00+05:30/2026-08-01T00:00:00+05:30 --format md --out - 2>/dev/null | sed -n '5,9p'
```

<!-- docs-runner: output -->
```text
**Window** 2026-07-27 00:00 to 2026-08-01 00:00, Asia/Kolkata
| first\_day | orders |
| --- | ---: |
| 2026-07-27 | 20 |
```

The reports of this chapter keep UTC, because the order times of the example have no time zone and the windows of the chapter are dates. A restaurant in Kolkata would set `"timezone": "Asia/Kolkata"` and say `--window yesterday`.

## Part 5. Is the data fresh?

Every report ends with a data health panel, which you have seen in Markdown. It has one row for each table that the queries read, and the row is the row of `ldp status` for the pipeline that writes the table, found in the config folders of the report. It says when the pipeline last ran and how it ended, how many rows it wrote, how many of its checks passed, and what the freshness monitor of its SLA says, which [the monitoring guide](monitoring.md) explains. A table that no config of the report writes says so. The panel has moments and verdicts and no ages, so two builds over the same snapshots are the same text except for the time of the build.

A panel tells a reader. A rule tells the report what to do about old data. `metadata.freshness` takes `max_age_hours` and `on_stale`, which is `warn` or `block`. A table is stale when its last run ended `failed`, `upstream_failed` or `blocked_quality`, when its news is older than `max_age_hours`, or, with no `max_age_hours`, when the freshness monitor of its SLA says `warn` or `error`. A limit of 0.0001 hours makes every table stale, which is the way to see both settings now.

```bash
python - <<'EOF'
import json

report = json.load(open("mine/daily_sales.json"))
for setting in ("warn", "block"):
    report["metadata"]["freshness"] = {"max_age_hours": 0.0001, "on_stale": setting}
    report["identifier"] = "daily_sales"
    json.dump(report, open(f"try/stale_{setting}.json", "w"), indent=2)
EOF
ldp report build try/stale_warn.json --window 2026-07-31/2026-08-01 --format md --out - 2>&1 >/dev/null
ldp report build try/stale_warn.json --window 2026-07-31/2026-08-01 --format md --out - 2>/dev/null | grep -A 2 'Stale data'
```

<!-- docs-runner: output -->
```text
daily_sales (stale_warn.json): built standard output as md, ... bytes, 6 queries and 6 blocks, in ... ms
warning: 2 tables are stale, gold.gold_daily_sales, gold.gold_menu_item_weekly
> **Stale data.** Some of the tables behind this report are out of date or held back, so check the numbers that come from them.
>
> - `gold.gold_daily_sales` its last successful run was at ..., which is more than the 0.0001 hours that this report allows
```

With `warn` a banner stands above the report, it names the stale tables, and the build goes on. With `block` nothing is written, the build emits a `report.held` event, and the command exits with 3, the status that a data gate has in every `ldp` command, so a scheduler does not retry it as a failure.

```bash
ldp report build try/stale_block.json --window 2026-07-31/2026-08-01 --out try/stale.html 2>&1 || echo "exit status $?"
ls try
```

<!-- docs-runner: output -->
```text
ldp: error: the report daily_sales was held, because 2 tables are stale and metadata.freshness says block
  - gold.gold_daily_sales: its last successful run was at ..., which is more than the 0.0001 hours that this report allows
  - gold.gold_menu_item_weekly: its last successful run was at ..., which is more than the 0.0001 hours that this report allows
exit status 3
first_day.json
first_day_kolkata.json
rating_tile.json
stale_block.json
stale_warn.json
top_items.json
```

There is no `stale.html`. A report that goes to Slack every morning should usually say `block`, because a message that is built from the numbers of the day before is worse than no message. A page that people look at when they want to should usually say `warn`. The example reports say `warn` with `max_age_hours` of 26, which is a night and two hours, and the report of this chapter takes the same rule. The tables were built a minute ago, so it has nothing to warn about, and the line that goes to standard error says only that the report was built.

```bash
python - <<'EOF'
import json

path = "mine/daily_sales.json"
report = json.load(open(path))
report["metadata"]["freshness"] = {"max_age_hours": 26, "on_stale": "warn"}
json.dump(report, open(path, "w"), indent=2)
EOF
ldp report build mine/daily_sales.json --window 2026-07-31/2026-08-01 --format md --out - 2>&1 >/dev/null
```

<!-- docs-runner: output -->
```text
daily_sales (daily_sales.json): built standard output as md, ... bytes, 6 queries and 6 blocks, in ... ms
```

## Part 6. A folder of reports as a site

A second report joins the first. The example has a weekly review, with a sentence, tiles by week, two charts, the best sellers of the week and a scorecard with the rating and the rank in the city of each restaurant. Copy it, and give it a sink of its own, so that this chapter does not write into the events of the layer.

```bash
cp ../../examples/restaurant/reports/weekly_review.json mine/weekly_review.json
python - <<'EOF'
import json

path = "mine/weekly_review.json"
report = json.load(open(path))
report["metadata"]["observability"] = {"sinks": [{"type": "jsonl", "path": "events.jsonl"}]}
json.dump(report, open(path, "w"), indent=2)
EOF
ls mine
```

<!-- docs-runner: output -->
```text
daily_sales.html
daily_sales.json
weekly_review.json
```

`ldp report build` takes a folder as well. It builds every report file of it, and `--out` is now a folder that becomes a site.

```bash
ldp report build mine --window 2026-07-27/2026-08-01 --out mine_site
```

<!-- docs-runner: output -->
```text
daily_sales (daily_sales.json): built mine_site/daily_sales/2026-07-27.html and latest.html, ... bytes, 6 queries and 6 blocks, in ... ms
weekly_review (weekly_review.json): built mine_site/weekly_review/2026-07-27.html and latest.html, ... bytes, 9 queries and 8 blocks, in ... ms
mine_site/index.html: 2 reports, 2 built
```

```bash
find mine_site -type f | sort
```

<!-- docs-runner: output -->
```text
mine_site/daily_sales/2026-07-27.html
mine_site/daily_sales/latest.html
mine_site/index.html
mine_site/weekly_review/2026-07-27.html
mine_site/weekly_review/latest.html
```

A report is written to `SITE/<identifier>/<window start>.html` and to `SITE/<identifier>/latest.html`, which is the same page, and `SITE/index.html` has a card for each report with its title, what it is for, its window, when it was built and a badge for its data. The badge is `fresh` when the report has `metadata.freshness` and no table is stale, `stale` when one is, `not checked` when the report has no rule, `held` when the gate held it back and `failed` when it could not be built. Every link is relative, so the folder opens from a file, a shared drive, a bucket or a static host, and each page has an `All reports` link back to the index.

A site is built for one window, and that has a consequence for these two reports. The window is the week so far, Monday to Friday. The daily report shows the last day of it, 31 July, with the change from 30 July, and the weekly review shows all five days. A report that fails, or that the freshness gate holds back, is a card that says why, and the others still build. The exit status is 1 when any report failed and 3 when the only problem is a held report. The pages of an earlier build stay in the folder and the index does not link them, and nothing is ever deleted.

<!-- docs-runner: skip it opens a window of your browser -->
```bash
open mine_site/index.html   # xdg-open on Linux
```

## Part 7. Send a report to Slack once

A page waits for someone to open it. A message arrives. A destination of a report says where the message goes, and the file never holds the address of a Slack webhook, because a file is committed and an address is a secret. It holds the name of an environment variable.

```bash
python - <<'EOF'
import json

path = "mine/daily_sales.json"
report = json.load(open(path))
report["metadata"]["delivery"] = {"slack": {"type": "slack", "webhook_env": "LDP_SLACK_WEBHOOK"}}
report["metadata"]["observability"] = {"sinks": [{"type": "jsonl", "path": "events.jsonl"}]}
json.dump(report, open(path, "w"), indent=2)
EOF
ldp report check mine/daily_sales.json --window 2026-07-31/2026-08-01 | head -n 1
```

<!-- docs-runner: output -->
```text
daily_sales (daily_sales.json): ok, 6 queries ran in ... ms
```

`delivery` maps a name to a destination, and there are three kinds.

- A `slack` destination (`webhook_env`) gets a message of Slack's Block Kit blocks. It has the title, the window, each key figure with its change, the first table as fixed width text, the data health, and a link to the page when a `file` destination has a `public_url`. Each section stays under the 3000 characters that Slack allows, the message says when rows or figures were left out, and what the report says is escaped, so `<!channel>` in a value pings nobody.
- A `webhook` destination (`url_env`, and `headers_env` for a JSON object of headers) gets the JSON of `ldp report build --format json`.
- A `file` destination (`path`, `public_url`) gets the page, written whole to a path or to a `file://`, `s3://` or `gs://` address.

An address has to be `https://`, and plain `http://` is taken for 127.0.0.1 and `localhost` only, so that a mistake cannot send a report over the network in the clear. A post that gets HTTP 429 or a 5xx answer is sent again up to `retries` times, 3 by default, after a wait of 1, 2 and 4 seconds or the `Retry-After` of the answer. Any other answer is final.

You do not need a Slack workspace for this chapter. The example has a small program that does what a Slack webhook does, on 127.0.0.1. It answers every post with `ok`, keeps what it was sent, and says what each post holds. Start it, and let it choose a free port.

```bash
python ../../examples/restaurant/webhook_stub.py --port 0 > stub.log 2>&1 &
echo $! > stub.pid
for _ in $(seq 100); do grep -q '^export' stub.log && break; sleep 0.1; done
cat stub.log
```

<!-- docs-runner: output -->
```text
listening on http://127.0.0.1:...
export LDP_SLACK_WEBHOOK=http://127.0.0.1:...
```

The `for` line waits, for at most ten seconds, until the stub has printed its address. In your terminal you would run the `export` line once. Every block of this page starts in a new shell, so each one that talks to the stub sets the address again, and it also keeps 127.0.0.1 out of a proxy, which a machine behind one would otherwise send it to.

A dry run comes first. It prints what each destination would get, with the name of its environment variable and whether that is set, and it sends and records nothing. The address is in no output, no log and no event.

```bash
export NO_PROXY=127.0.0.1
export LDP_SLACK_WEBHOOK=$(sed -n 's/^listening on //p' stub.log)
ldp report send mine/daily_sales.json --window 2026-07-31/2026-08-01 --dry-run | sed -n '1p;$p'
```

<!-- docs-runner: output -->
```text
slack (slack): would send ... bytes to LDP_SLACK_WEBHOOK, which is set
daily_sales 2026-07-31T00:00:00Z/2026-08-01T00:00:00Z: dry run, 1 would be sent and 0 already delivered, and nothing was sent or recorded
```

```bash
export NO_PROXY=127.0.0.1
export LDP_SLACK_WEBHOOK=$(sed -n 's/^listening on //p' stub.log)
ldp report send mine/daily_sales.json --window 2026-07-31/2026-08-01
tail -n 7 stub.log
```

<!-- docs-runner: output -->
```text
slack (slack): delivered
daily_sales 2026-07-31T00:00:00Z/2026-08-01T00:00:00Z: 1 delivered
post to /services/T0000/B0000/demo
  a Slack message of 5 blocks
  header: Daily sales
  context: Window 2026-07-31 00:00 to 2026-08-01 00:00, UTC
  section: *Orders* 3 | *Revenue* 3,200.00 | *Average ticket* 1,066.67
  section: *Top menu items of last week* ...
  context: Data health: 2 tables read, and none is stale.
```

One message arrived, with the figures of 31 July. A send is one run of the report. It has a start, a `report.delivered` event for each destination and a finish, and the events go to the sink of the report, which is why the report has `observability`.

A delivery has a key, made of the report, the window and the name of the destination. Before anything runs, the events of the report are read, and a destination that already has a `report.delivered` for the key is skipped, with a line that says when it was delivered. A send in which every destination is skipped does not run the report at all. That is what stops a message from going out twice when a cron line runs twice or a window is run again.

```bash
export NO_PROXY=127.0.0.1
export LDP_SLACK_WEBHOOK=$(sed -n 's/^listening on //p' stub.log)
ldp report send mine/daily_sales.json --window 2026-07-31/2026-08-01
grep -c '^post to' stub.log
```

<!-- docs-runner: output -->
```text
slack (slack): already delivered at ..., so nothing was sent. --force sends it again
daily_sales 2026-07-31T00:00:00Z/2026-08-01T00:00:00Z: 1 already delivered
1
```

The stub still has one post. `--force` sends again and records a new delivery, for the day that Slack lost a message, and `ldp runs` lists what the events hold.

```bash
export NO_PROXY=127.0.0.1
export LDP_SLACK_WEBHOOK=$(sed -n 's/^listening on //p' stub.log)
ldp report send mine/daily_sales.json --window 2026-07-31/2026-08-01 --force
grep -c '^post to' stub.log
ldp runs mine/daily_sales.json | cut -c1-40,120-
```

<!-- docs-runner: output -->
```text
slack (slack): delivered
daily_sales 2026-07-31T00:00:00Z/2026-08-01T00:00:00Z: 1 delivered
2
...
(3 rows)
```

A send needs `--window`, because the window is part of the key. A send that has no sink in `metadata.observability` cannot remember a delivery, so it goes out again each time, and the log says so. When a destination does not get the report, the others still do, the command exits with 1, and the next send goes to the destination that failed and to no other.

## Part 8. Send it every morning

`ldp report send` sends a report when you run it. A workflow runs it for you. A workflow with one `report` task and a `schedule` is a report on its own schedule, and `ldp schedule tick` runs it like any other workflow, which [the orchestration guide](orchestration.md) explains. This one sends the sales of yesterday at eight in the morning.

```bash
mkdir -p morning
cat > morning/daily_sales_report.json <<'EOF'
{
  "apiVersion": "ldp/v1",
  "kind": "Workflow",
  "identifier": "daily_sales_report",
  "metadata": {"schedule": "0 8 * * *", "window": {"size": "day", "timezone": "UTC"}},
  "tasks": [{"id": "daily", "report": {"spec": "../mine/daily_sales.json", "send": true}}]
}
EOF
ldp workflow plan morning/daily_sales_report.json --window 2026-07-30/2026-07-31
```

<!-- docs-runner: output -->
```text
workflow  daily_sales_report
file      ...morning/daily_sales_report.json
schedule  0 8 * * * (from metadata.schedule)
timezone  UTC
window    2026-07-30T00:00:00Z/2026-07-31T00:00:00Z
tasks     1
...
1...daily...report...slack (slack)...
...
```

`spec` is the report file, relative to the workflow file, and `send` is false unless it says true, so a task that does not send builds the report, runs its queries and applies its freshness gate, and writes and sends nothing. The report runs for the window of the workflow run. A report counts its days in its own time zone, so give the workflow the same `timezone`, and `ldp workflow plan` says when the two differ.

A tick at five past eight on 31 July runs the window that ended at midnight, which is 30 July.

```bash
export NO_PROXY=127.0.0.1
export LDP_SLACK_WEBHOOK=$(sed -n 's/^listening on //p' stub.log)
ldp schedule tick morning --now 2026-07-31T08:05:00Z
ldp schedule tick morning --now 2026-07-31T08:06:00Z
grep -c '^post to' stub.log
```

<!-- docs-runner: output -->
```text
daily_sales_report  2026-07-30T00:00:00Z/2026-07-31T00:00:00Z  published
tick 2026-07-31T08:05:00Z: 1 workflow, 1 window due, 1 published, 0 skipped, 0 blocked, 0 failed in ...s
tick 2026-07-31T08:06:00Z: 1 workflow, 0 windows due, 0 published, 1 skipped, 0 blocked, 0 failed in ...s
3
```

The first tick sent the message for 30 July. The second found the window done and sent nothing, and even a window that is run again sends nothing, because of the key of each delivery, so a replace does not post the report a second time, and `ldp report send --force` does. A tick that finds the destination missing, because `LDP_SLACK_WEBHOOK` is not set, ends the task as `failed`, the workflow exits with 1, and the next tick runs the window again as its next attempt.

A report can also come after the tasks that load its tables, with `depends_on`, so that it goes out when the night is built. A report whose workflow does not load its own tables names the pipelines that do in `metadata.after`, and a send then asks, before any query runs, whether each of them published the window. A pipeline that has not holds the send back with a `report.held` event and exit status 3, the window has no delivery, and the next tick asks again, so the report goes out as soon as the data is there.

A machine that does not use `ldp schedule` can call the command itself. This crontab line sends yesterday's report at eight o'clock, and the report is delivered once, however many times the line runs. A window that was missed is caught up by running the command with the window of that day.

```text
0 8 * * * /path/to/.venv/bin/ldp report send /path/to/mine/daily_sales.json --window yesterday
```

Nothing runs while the laptop is asleep or off, so a morning that the laptop was off has no message until you run its window yourself. The daily report of a team belongs on a machine that is on, and `ldp schedule install` prints a cron and a launchd recipe for a workflow, as the orchestration guide shows.

Stop the stub.

```bash
kill $(cat stub.pid)
rm stub.pid
```

## Part 9. Open the same tables in a BI tool or a dashboard

The tables that the reports read are Iceberg tables, and a person who lives in Superset, Metabase or Evidence wants them there. `ldp gold duckdb` writes the gold tables, with their comments and the metrics, as one DuckDB file.

```bash
ldp gold duckdb config --out out/gold.duckdb
```

<!-- docs-runner: output -->
```text
wrote ...out/gold.duckdb, 4 tables and 6 metrics, from release r1, cut ...
```

[The BI tools page](bi_tools.md) has a recipe for each of the three, and says when a file of views is better than a file of copies.

A person who wants to click through the tables and ask a question without writing Python can start the dashboard of the `notebook` extra. It has a page that builds the reports of a folder for a window, as `ldp report build` does, and a page that shows the health of the pipelines. It listens on 127.0.0.1 only.

<!-- docs-runner: skip it installs the extra, and this run already has what it needs -->
```bash
pip install -e ".[notebook]"
```

<!-- docs-runner: skip it starts a server that runs until it is stopped with Ctrl-C -->
```bash
ldp dashboard --config config --reports mine
```

[The dashboard page](dashboard.md) has the options and says what the dashboard can and cannot do.

## Exit statuses

The commands of this chapter end with one of three statuses, and a script can tell them apart.

| Status | Means |
|---|---|
| 0 | The report was checked, built or sent, or every destination had it already |
| 1 | The file has a problem, a query failed, a report of a site failed, or a destination did not get the report |
| 3 | The report was held back, by `metadata.freshness` with `block` or by a pipeline of `metadata.after` that has not published the window |

A held report is not a failure, so a scheduler should not retry it as one. The next tick, or the next send, asks again.

## What reports cannot do

- **A report is not live.** It reads each table at the snapshot of the current gold release, so it shows what the last release holds, and `--live` reads the tables as they are now.
- **A report has five kinds of block.** There is no pie chart, no map and no pivot table. A chart has a line or a bar for each series, at most eight, and draws the first 500 rows of its query, and a table shows the first 100 rows unless it says more. Each says how many rows it left out.
- **A query is read-only and limited.** It is one `SELECT` or `WITH`, it returns at most 10,000 rows and it runs for at most 30 seconds, which `row_cap` and `timeout_s` change. `COPY`, `ATTACH`, `SET` and files outside the tables are refused.
- **A tile reads the days of its window.** It cannot compare with a period that the window does not hold, and a metric with no time dimension cannot be a tile.
- **A site is built for one window.** Reports that need different windows, a day and a week, are built into a site of their own each, or sent with their own `--window`.
- **A report has no schedule of its own.** A `metadata.schedule` in a report is refused, and a workflow of one report task is the way.
- **Delivery is Slack webhooks, generic webhooks and files.** There is no email, no upload of a file to Slack with a bot token, and no PDF or PNG of a page.
- **Nothing runs while the laptop is asleep.** A report that goes out every morning from a laptop does not go out on a morning that the laptop was off, and the window is caught up only when you run it.
- **A dashboard has no login.** It listens on 127.0.0.1 only, which is enough for a laptop and not for a shared machine.

## When something goes wrong

- **`uses $window_start and $window_end, and no window was given`.** Pass `--window`, with `START/END` or one of `yesterday`, `last-week` and `last-month`.
- **`has no time dimension, so a grain or a range of days does not apply`.** The metric of a tile has to have a time dimension. Read a rating or any scorecard figure with a query.
- **A tile has no change.** The window holds one period. Give it two, such as two days for a tile by day.
- **The first day of a window is missing.** The report has a time zone other than UTC and the window is dates. Write the window with an offset.
- **`the report ... was held`, and exit status 3.** A table is stale and the report says `block`, or a pipeline of `metadata.after` has not published the window. Run the pipeline, or change the setting if the page should show old data with a warning.
- **`the environment variable LDP_SLACK_WEBHOOK is not set`.** Set it in the shell that runs the command, or in the environment of the job that runs it. A cron job does not have your shell's variables.
- **`its URL is plain http, which is only for 127.0.0.1 and localhost`.** A Slack address is `https://`. Only a stub on your own machine may be plain.
- **The message goes out twice.** The report has no sink in `metadata.observability`, so it cannot remember a delivery. Add one.
- **The message does not go out and nothing says why.** Run the same command with `--dry-run`. It says what each destination would get and whether its variable is set.

## What to read next

- [The gold layer guide](gold.md) makes the tables and the metrics that the reports read.
- [The monitoring guide](monitoring.md) explains the SLA that the data health panel and the freshness rule read.
- [The orchestration guide](orchestration.md) explains windows, backfills and the scheduler that Part 8 used.
- [The BI tools page](bi_tools.md) opens the gold DuckDB file in Superset, Metabase and Evidence.
- [The dashboard page](dashboard.md) serves the same reports and tables on your machine.
- [The alerts guide](alerts.md) explains the notifier that sends a report, which sends alerts too.
- [Define a report](https://github.com/tusharchou/local-data-platform#define-a-report) in the README is the reference for every key of a report file.
- [The recipe that builds a report from Python](recipes.md#build-a-report-from-python) writes a report file and builds it with `build_report`, with no `ldp` command.
- [The API page](api.md#reports) lists the functions that read, run, build and send a report.
- [The v0.1.6 contract](design/v0_1_6.md) says what each part of the milestone does in the code.
- `examples/restaurant` has the two finished reports in `reports/`, the stub of Slack, and the walkthrough that `make demo-bi` runs.
