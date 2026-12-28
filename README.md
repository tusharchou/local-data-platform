# Local Data Platform

Local Data Platform is a full data platform in a box. It covers the layers that data passes through
inside a company, from storing and modelling the data to running it on a schedule, serving trusted
gold tables, watching them, reporting on them, analysing them and answering questions about them in
plain English. Apart from the model that answers those questions, it runs on a laptop with no server
to install, the default setup needs no cloud account, and a pipeline config can name a shared
catalog and object storage when you need them.

**local-data-platform** (`ldp`) is the Python library and the command line of the platform. You describe a dataset
in a JSON config, and `ldp` loads it into an Iceberg table, runs data quality checks before the write, and
lets you query the table with DuckDB SQL and read earlier snapshots.

It's for a small business that wants numbers it can trust without renting a cloud warehouse, for
building and testing pipelines locally before you pay for cloud infrastructure, for learning how a
lakehouse works, and for giving agents and notebooks reproducible access to the tables you build.

> **Status.** This is version 0.1.8, the LLM milestone. It adds `ldp search`, which ranks the tables of
> a lake for some words with no model and no network, `ldp search --table` for the rows of one table,
> `ldp ask`, which gives a question to Claude and prints the SQL and the rows that LDP itself ran next
> to the answer, `ldp ask-eval`, which scores it by execution accuracy, the `search_catalog` tool and a
> `hint` and a `context` on a failed query of `ldp mcp`, and the `llm` extra, which installs the
> `anthropic` package (see [Find a table](#find-a-table) and [Ask your lake](#ask-your-lake)), with a
> [guide](docs/ask.md). Version 0.1.7 added insights, which are
> dataset configs that name a SQL template and that `ldp run` writes as gold tables with a contract and
> quality checks, seven templates that cover activity, churn, cohort retention, sessions, a funnel, reply
> rates and a churn training set, `ldp insights list`, `show` and `render`, a `JSONL` source for the
> events of an app, `ldp datasets pin` and `ldp datasets export` for a training set whose split never
> moves, `ldp profile` and the `profile_table` tool of `ldp mcp`, and a marimo notebook that goes on to a
> first model (see [Data science insights](#data-science-insights)), with a
> [guide](docs/insights.md). Version 0.1.6 added reports, which are JSON files of the kind `Report` that
> `ldp report check` runs and `ldp report build` writes as one HTML page or as a site, a data health panel
> on every report and a freshness rule that holds a report back, `ldp report send` to Slack, a webhook or
> a file once for each window, a `report` task for the scheduler, a Google Sheet that stays in sync,
> `ldp gold duckdb --views`, and `ldp dashboard` with the `notebook` extra (see
> [Reports and dashboards](#reports-and-dashboards)), with a [guide](docs/reporting.md). Version 0.1.5
> added an SLA in the config of a table,
> `ldp monitor` with freshness, volume, schema and metric monitors, alerts to Slack, a webhook or a file
> when a monitor changes state and when it recovers, `ldp status` as one screen for every pipeline, the
> SLA verdict of a table for agents in `ldp mcp`, and `ldp maintain --system` to keep the `_ldp` history
> small (see [Monitoring](#monitoring)), with a [guide](docs/monitoring.md). Version 0.1.4 added gold
> tables that carry an owner, a meaning and a description of every column, `ldp gold build` and one
> release of all the gold tables, `ldp gold list`, `show` and `docs` as a catalog, metrics defined once
> in `metrics.json`, and Excel, CSV and DuckDB files for people (see [Gold layer](#gold-layer)), with a
> [guide](docs/gold.md). Version 0.1.3 added windows and idempotency keys to `ldp run`, workflow files
> with `ldp workflow plan` and `ldp workflow run`, `ldp backfill`, retries, `ldp schedule` for cron and
> launchd, and an Airflow 3 operator (see [Orchestration](#orchestration)), with a
> [guide](docs/orchestration.md). Version 0.1.2 added `ldp dbt`, which runs a dbt project over
> your Iceberg tables and publishes the models you mark back to Iceberg (see
> [Transform with dbt](#transform-with-dbt)), the `DUCKDB` and `XLSX` source formats, time travel and
> folders of tables in `ldp query`, retries for concurrent appends, and a restaurant example with a
> [guide](docs/warehousing.md). Version 0.1.1 was the first release on PyPI since 0.1.0. It carries
> the hardening work (contract in [`docs/design/v0_1_1.md`](docs/design/v0_1_1.md)) and the platform
> work ("multi-writer, any catalog, object storage, agent-ready", contract in
> [`docs/design/v0_1_1_platform.md`](docs/design/v0_1_1_platform.md)), which works from Python and
> through the [platform `ldp` commands](#platform-commands). The version number follows the
> milestones in the [roadmap](docs/roadmap.md).

## Quickstart

`ldp` needs Python 3.12 or newer. Install it from PyPI, preferably in a virtual environment:

```bash
pip install "local-data-platform[duckdb]>=0.1.8"

ldp demo --workdir ldp_demo
```

To work on the library itself, install it from a clone of this repo. `make install` creates
`.venv` and installs the package in editable mode with the `dev` and `docs` extras:

```bash
git clone https://github.com/tusharchou/local-data-platform.git
cd local-data-platform
make install
source .venv/bin/activate

ldp demo --workdir ldp_demo
```

`ldp demo` generates 1,000 synthetic taxi rides (always the same ones), then shows each feature
using only the public API:

1. It loads a config from JSON.
2. It appends twice, so you can see the duplicates, then overwrites twice to show that the load is
   idempotent.
3. It upserts on a key column.
4. It writes a day-partitioned table.
5. It runs quality checks that pass, then shows a bad batch being blocked before the write.
6. It queries the table with DuckDB SQL.
7. It reads an earlier snapshot (time travel).
8. It exports the table back to CSV.

Everything it writes goes into the `--workdir` folder, so you can delete it afterwards. The
[quickstart guide](docs/quickstart.md) explains each step and how to write your own config.

More demos, each one a `make` target (see [Development](#development)):

| Target | What it shows |
|---|---|
| `make demo-robotics` | Humanoid-robot episodes and sensor frames in bronze, silver and gold Iceberg tables, temporal quality checks, a pinned training split and DuckDB research queries |
| `make demo-agent` | The read-only MCP server on the demo table, driven by a scripted agent client |
| `make demo-warehouse` | A restaurant chain from Excel and CSV exports to dbt-tested Iceberg tables with monthly customer churn, a late batch and time travel (needs the `dbt` and `excel` extras) |
| `make demo-orchestration` | The restaurant's nightly drops run as a workflow: a backfill that stops at a bad row and resumes after the fix, a third run that skips every day, and a scheduler tick (runs its dbt models task and its gold task, which cuts a release for each night, when the `dbt` extra is installed) |
| `make demo-gold` | The restaurant data mart: a faulty batch that the gate stops with each failed check named, dbt models whose gold tables have an owner, a meaning and a gate, a release of the gold tables, a metric, an Excel file, a DuckDB file and a catalog page (needs the `dbt` and `excel` extras) |
| `make demo-monitor` | The restaurant's orders watched through five nights: a late table, a short batch, a new column and a revenue drop raise alerts, a fresh night resolves them, and `ldp status` shows every pipeline on one screen (the revenue step runs when the `dbt` extra is installed) |
| `make demo-bi` | The restaurant's gold tables turned into two reports. They are checked and built into a site that opens with no network, the daily one is sent to a stub of Slack on 127.0.0.1 and sent again, which is skipped, and a DuckDB file is written for BI tools (needs the `dbt` extra) |
| `make demo-insights` | The restaurant's orders and three days of app events turned into churn, retention, sessions, a funnel and replies, with the churn training set pinned and exported as a CSV file for a model. It needs the `duckdb` extra, no dbt, and opens no connection |
| `make demo-ask` | A table found with `ldp search`, then three questions asked with `ldp ask`, about the restaurant's gold tables, or about the robots and the rides when the `dbt` and `excel` extras are not installed. In the replayed answers one is a metric, one is a query that fails and is corrected, and one is a DELETE that the guard refuses. The assistant is scored with `ldp ask-eval --replay`. With no key or no `anthropic` package it answers from scripted cassettes and says so on every answer (calling the model needs the `llm` extra and credentials) |
| `make demo-spark` | The Scala Spark job reading the demo table and writing an aggregate that pyiceberg reads back (needs scala-cli) |
| `make demo-rest` | The demo config against an Iceberg REST catalog started locally on scala-cli's JVM: `ldp catalog test`, two runs, the snapshots and a query (needs scala-cli) |
| `make demo-all` | All of them; `demo-warehouse` and `demo-gold` are skipped when dbt or the Excel reader isn't installed, `demo-bi` when dbt isn't, and the two JVM demos when scala-cli isn't. `demo-insights` always runs, because it needs only the `duckdb` extra, and so does `demo-ask`, which runs in replay mode there, so that a key in your environment is never used |

### Extras

| Extra | Adds | You need it for |
|---|---|---|
| `duckdb` | DuckDB | SQL over Iceberg tables (`DuckDBEngine`, `ldp query`, `ldp profile`, the demo's SQL step) |
| `mcp` | The MCP SDK and DuckDB | The read-only MCP server for agents (`ldp mcp`) |
| `s3` | boto3 | SigV4-signed REST catalogs on AWS, such as S3 Tables. `s3://` IO itself needs nothing extra: pyarrow does it |
| `glue` | `pyiceberg[glue]` (boto3) | The AWS Glue catalog |
| `bigquery` | Google Cloud BigQuery client | BigQuery as a source |
| `spark` | PySpark | The experimental `SparkEngine`, which also needs a JDK 17+ |
| `excel` | openpyxl and defusedxml | Excel workbooks (`.xlsx`) as a source, for `ExcelToCSV` and `ExcelToIceberg` |
| `dbt` | dbt-core, the dbt-duckdb adapter and DuckDB | `ldp dbt`, which runs a dbt project over your Iceberg tables and publishes the models you mark back to Iceberg ([how it works](docs/design/warehousing.md)), and the tests marked `dbt` |
| `notebook` | marimo, Altair and DuckDB | The local dashboard, `ldp dashboard` ([guide](docs/dashboard.md)), and the [churn notebook](examples/restaurant/README.md#the-churn-notebook) of the restaurant example |
| `llm` | The Anthropic SDK and DuckDB | `ldp ask`, which asks a model a question about the tables and runs its SQL itself ([guide](#ask-a-question)) |
| `dev` | pytest, flake8, build, DuckDB, `moto[server]`, the MCP SDK, openpyxl | Working on the library |
| `docs` | MkDocs and plugins | Building the docs |

## Use it from Python

A config names a source, a target and optional quality checks. Paths are relative to the config
file's folder. Save this as `rides.json`, next to a `data/rides.csv` with `ride_id`, `pickup_ts`
and `fare` columns:

```json
{
  "identifier": "rides",
  "metadata": {
    "source": {"name": "rides", "format": "CSV", "path": "data/rides.csv"},
    "target": {
      "name": "rides",
      "format": "ICEBERG",
      "catalog": {"identifier": "nyc", "warehouse_path": "warehouse"},
      "write_mode": "upsert",
      "join_cols": ["ride_id"],
      "partition_by": [{"column": "pickup_ts", "transform": "day"}]
    },
    "quality": {
      "on_failure": "fail",
      "checks": [
        {"check": "not_null", "columns": ["ride_id", "pickup_ts"]},
        {"check": "unique", "columns": ["ride_id"]},
        {"check": "range", "column": "fare", "min": 0}
      ]
    }
  }
}
```

Run it, query it and time-travel:

```python
from local_data_platform import Config
from local_data_platform.engine.duckdb import DuckDBEngine
from local_data_platform.format.iceberg import Iceberg
from local_data_platform.pipeline.registry import create_pipeline

config = Config.from_json("rides.json")
result = create_pipeline(config).run()      # picks CSVToIceberg from the config's formats
print(result.rows_read, result.rows_written, result.quality.passed)

table = Iceberg("rides", config.target["catalog"], base_dir=config.base_dir)

with DuckDBEngine() as duck:
    duck.register_iceberg(table, "rides")
    print(duck.query("SELECT count(*) AS n, avg(fare) AS avg_fare FROM rides").to_pylist())

first = table.snapshots()[0]["snapshot_id"]
print(table.get(snapshot_id=first).num_rows)   # the table as of its first snapshot
```

If a check fails and `on_failure` is `"fail"`, `run()` raises `DataQualityError` and writes
nothing; the failing checks are in `error.report`. With `"warn"` it logs them and writes anyway.

You can also build a pipeline in code, with your own transforms:

```python
import pyarrow.compute as pc

from local_data_platform.format.csv import CSV
from local_data_platform.format.iceberg import Iceberg
from local_data_platform.pipeline import Pipeline
from local_data_platform.quality import NotNull, Unique

pipeline = Pipeline(
    source=CSV("rides", "data/rides.csv"),
    target=Iceberg("rides", {"identifier": "nyc", "warehouse_path": "warehouse"}, write_mode="overwrite"),
    transforms=[lambda df: df.filter(pc.field("fare") >= 0)],
    checks=[NotNull(["ride_id"]), Unique(["ride_id"])],
)
print(pipeline.run())
```

## Use it from the command line

```bash
ldp --version
ldp pipelines                                    # list the registered source/target routes
ldp run rides.json                               # run the config's pipeline
ldp run rides.json --mode overwrite              # override the config's write_mode
ldp run rides.json --window 2026-08-01/2026-08-02   # staged and exactly once: a second run for the window skips
ldp run orders.json --window yesterday              # a window by name: also last-week and last-month, in the config's time zone
ldp run rides.json --window 2026-08-01/2026-08-02 --run-id RUN_ID --attempt 2   # a retry of that run
ldp run rides.json --idempotency-key sales-2026-08-01   # a key of your own, for an orchestrator
ldp run rides.json --window 2026-08-01/2026-08-02 --json   # the result as JSON on stdout, for scripts
ldp snapshots rides.json                         # list the target table's snapshots
ldp query rides.json "SELECT count(*) FROM rides"   # SQL over the target, named after target.name
ldp query rides.json "SELECT * FROM rides" --max-rows 20   # print at most 20 rows (default 100)
ldp query rides.json "SELECT count(*) FROM rides" --snapshot 4437   # an older snapshot, from ldp snapshots
ldp query rides.json "SELECT count(*) FROM rides" --as-of "2026-07-31 23:59:59"   # the newest snapshot at or before that time (UTC)
ldp query config/ "SELECT o.id FROM raw.orders o JOIN raw.customers c ON c.id = o.id"   # a folder of configs: every table, joinable
ldp query config/ "SELECT count(*) FROM gold.daily_sales" --release r2   # the gold tables as release r2 names them
ldp profile rides.json                           # what each column holds, from DuckDB's SUMMARIZE
ldp profile rides.json --snapshot 4437           # an older snapshot, from ldp snapshots
ldp profile rides.json --dataset churn_train@v1  # the rows that a pinned dataset version holds
ldp profile rides.json --json                    # the same as JSON on stdout, for scripts
ldp demo --workdir /tmp/ldp_demo                 # also --rows N (default 1000) and --seed N (default 42)
```

With `--window` or `--idempotency-key` a run is staged and exactly once. It prints its window, its
idempotency key, its run id and attempt, its status (`published` or `skipped_duplicate`) and the snapshot that holds
its rows, and running it again for the same window finds that snapshot and writes nothing. `ldp plan CONFIG --window W`
prints the same key, and `--idempotency-key auto` asks for it. The key is looked for in the whole history that the table
still holds, before the source is read, so a window that ran weeks ago is skipped without being read too. A retry
reuses the run id with the next attempt number,
and the new attempt fences the older ones, so a staged branch that an earlier attempt left behind never reaches `main`.
`--attempt` needs `--run-id`, and both need a window or a key. Without these options `ldp run` writes directly, as it
always did. A window is `START/END`, or `yesterday`, `last-week` (the last full Monday-to-Monday week) or `last-month`,
counted in the time zone of the config, and `ldp run` prints the window it stands for. What a window reads, and how a
config says so, is in [Windows](#windows).

`ldp profile CONFIG` shows what each column of a table holds before you write SQL for it. It prints one row for each
column with the type, the percentage of nulls, the approximate number of distinct values, the smallest and the largest
value, the mean and the quartiles, which DuckDB's `SUMMARIZE` works out. `--json` prints the same as JSON, and
`--snapshot ID` profiles an earlier snapshot. `--dataset NAME@vN` profiles the rows that a
[pinned dataset](#reproducible-datasets-and-robotics) version holds, and not the table as it is now. The distinct count
and the quartiles are estimates, so read the distinct count as roughly how many. DuckDB's estimate can be higher than
the number of rows, as 1232 is for the integers 1 to 1000 on DuckDB 1.5.6, so the profile cuts it to the number of
rows. The smallest and the largest value, the mean and the quartiles are text, as DuckDB prints them, so a date, a
decimal or a number of nineteen digits keeps every digit. DuckDB 1.1.0 and 1.5.6 stop with `STDDEV_SAMP is out of range`
on a column of floating point numbers that holds NaN, infinity or numbers too large to square, and DuckDB 2.0.1 does
not. The profile then names the column that failed and goes on with the others. An agent gets the same profile from the
`profile_table` tool of [`ldp mcp`](#mcp-server-for-agents).

Every command follows one exit-code table.

| Exit | Meaning |
|---|---|
| 0 | success, including a run that published and a run that skipped a duplicate |
| 1 | an error: a bad config, a usage error, a failed write |
| 2 | an SLA breach, which `ldp monitor` reports when a monitor is in error |
| 3 | a data gate held the run back, such as a quality check that blocked a write, a gold table whose contract does not hold, or a report whose `metadata.freshness` says `block` and whose data is stale |

A scheduler retries a run that exits with 1, because the cause may pass, and never retries one that exits with 3,
because the data has to change first. Add `-v` to see a traceback. The commands
that read a table (`snapshots`, `query`, `profile`, `commits`, `maintain`, `datasets pin`, `catalog test`) fail
without creating anything when the config's catalog is a SQLite file that doesn't exist yet (a
`local` catalog, or `sql` on SQLite). `ldp run`, `ldp snapshots` and `ldp query` also work with the
other [catalog types](#catalogs-and-object-storage); they have been run against `sql` (SQLite) and
`rest` catalogs.

### Platform commands

`ldp --help` lists them, and `ldp <command> --help` shows each one's options. Each is also a Python
call:

| Command | What it does | From Python |
|---|---|---|
| `ldp catalog test SPEC` | Connect to a catalog (a spec file, or a config's catalog block) and list its namespaces and tables | `catalog.provider.create_catalog(spec).list_namespaces()` |
| `ldp schema [--kind KIND]` | Print the `ldp/v1` JSON Schema of a kind of file, the dataset config by default | `spec.json_schema()`, `spec.kind_schema(kind)` |
| `ldp workflow plan FILE [--window W] [--json]` | Check a workflow file, or a dataset config with a schedule, and every config it names, and print its tasks in the order they run with each pipeline task's idempotency key for the window | `orchestration.plan_workflow(path, window=...)` |
| `ldp backfill FILE --from START [--to END] [--dry-run] [--replace] [--run-backwards] [--max-windows N] [--stop-on-failure] [--json]` | Run a workflow, or a config with a window, for every window of a range, oldest first, each pipeline under the key of its window. A window that is done is skipped without being read, so running it again resumes where it stopped; `--dry-run` lists the windows with their keys and states, and `--replace` writes them again under a replace key; exit status 0, 1, or 3 for a data gate | `orchestration.backfill(path, start, end, ...)` |
| `ldp workflow run FILE --window W [--json]` | Run the tasks of a workflow one at a time for a window. A failed or blocked task stops the tasks that depend on it and the rest still run, and a second run skips what published or was built; exit status 0, 1, or 3 for a data gate | `orchestration.run_workflow(path, window=...)` |
| `ldp schedule tick DIR [--now TIME] [--max-windows N] [--json]` | Run every window that is due and not done, for every workflow and config under DIR that has a schedule, then exit. cron or launchd calls it every 5 minutes. A window that failed is carried on by the next tick as the same run with the next attempt, and a tick that starts while another runs does nothing; exit status 0, 1, or 3 for a data gate | `orchestration.schedule.tick(dir, now=...)` |
| `ldp schedule list DIR [--now TIME] [--max-windows N] [--json]` | List every scheduled workflow and config under DIR with its cron expression, time zone, next fire in UTC and in local time, last window and how it ended, the windows that are due, and the windows it missed with the `ldp backfill` command that fills them | `orchestration.schedule.list_scheduled(dir)` |
| `ldp schedule install --print {cron,launchd} DIR [--ldp PATH]` | Print the crontab line or the launchd plist that ticks DIR every 5 minutes. It never writes to a system location | `orchestration.recipes.recipe(kind, dir)` |
| `ldp plan CONFIG [--window WINDOW] [--json]` | Validate a config (or a folder of files, each as its kind) and print its spec hash, route, target, sinks, schedule, and the source path and idempotency key of a window | `spec.validate_spec(data)`, `spec.plan(config, window=...)` |
| `ldp runs CONFIG [--run RUN_ID] [--events] [--attempts]` | List the runs a config's sinks recorded, the last attempt of a run that was retried, or every attempt with `--attempts` | `events.summarize_runs(events.read_jsonl(path))` or `read_iceberg_events(catalog)` |
| `ldp commits CONFIG [--key KEY] [--branches]` | List the staged publishes on a table, newest first | `format.iceberg.commit.commit_log(iceberg.table())` and `staged_branches(...)` |
| `ldp datasets pin\|list\|export` | Pin, list and export dataset versions, as Parquet, JSONL or CSV | `datasets.pin`, `list_versions`, `export` |
| `ldp maintain CONFIG [--system [--keep-days N]] [--expire DAYS] [--orphans] [--apply]` | Expire snapshots and find orphan files; a dry run unless `--apply`. With `--system` it trims the `_ldp` history tables of the config's catalog instead, deleting the rows older than N days (90 by default) first | `maintenance.expire_snapshots`, `find_orphans`, `remove_orphans`, `delete_old_rows`, `maintain_system_tables` |
| `ldp mcp --config CONFIG ...` | Serve tables to an agent over MCP (stdio) | `python -m local_data_platform.mcp_server ...`, same options |
| `ldp dashboard --config PATH [--catalog SPEC] [--allow TABLES] [--reports DIR] [--port N] [--no-browser] [--edit]` | Serve a local web page on 127.0.0.1 with four pages, Tables, SQL, Reports and Health. Every query goes through the tools of `ldp mcp`, so the guard, the row cap, the timeout and the audit apply, and its audit records start with `dashboard.`. A report is built as `ldp report build` builds it, and the page can write its HTML file. `--edit` opens the notebook for editing. It needs the `notebook` extra, and without it the command prints how to install it and exits with 1. See [A local dashboard](#a-local-dashboard) | `dashboard.service.Dashboard.open(settings)` |
| `ldp dbt init\|build\|test\|docs\|exec PROJECT_DIR` | Run a dbt project over your Iceberg tables; `build` writes the models marked `ldp_publish` back to Iceberg (needs the `dbt` extra) | `dbt_layer.register_sources(...)`, `dbt_layer.publish.plan_publish(...)` and `publish(...)` |
| `ldp gold sync CONFIG [--dbt-manifest FILE] [--dry-run] [--json]` | Write the contract of a config (its `metadata.docs`) into its existing Iceberg table, with no new data. `--dbt-manifest` reads it from a dbt manifest, for a table that dbt built, and `--dry-run` only says what would change. See [Table contracts](#table-contracts) | `gold.sync.sync_config(path)`, `contracts.apply_contract(table, docs)` |
| `ldp gold build DIR [--no-release] [--duckdb FILE] [--json]` | Build the gold tables of a folder in the order that their `inputs` say, and check the ones that are built elsewhere. One line for each table, and a gate that blocks a table stops the build with exit status 3. When every table passed, and the metrics of the folder fit them, it cuts a release, unless `--no-release` says not to. `--duckdb FILE` then writes the DuckDB file of the gold layer. See [Build the gold tables](#build-the-gold-tables) | `gold.build.build_gold(folder, release=True)`, `gold.serve.refresh_after_build(folder, out, result)` |
| `ldp gold releases DIR [--show RELEASE] [--json]` | List the releases of the gold tables of a folder, newest first, or the tables of one release. See [Release the gold tables](#release-the-gold-tables) | `gold.release.list_releases(folder)`, `current_release(folder)`, `snapshot_for(table, release)` |
| `ldp gold list DIR [--all-layers] [--json] [--strict]` | One row for each gold table of a folder, with what it means, who owns it, what one row is, its rows, when its data last changed, the status of its last run, the verdict of its last quality check and the release it is in. A table with no contract shows `no description`. `--all-layers` adds the other tables, and `--strict` exits with 1 when a gold table lacks part of its contract, for CI. See [Browse the gold tables](#browse-the-gold-tables) | `gold.catalog.collect(folder)` |
| `ldp gold export DIR TABLE DEST [--format csv\|parquet\|jsonl\|xlsx] [--release RN\|--live] [--json]` | Write one gold table, as the current release holds it, as a CSV, Parquet, JSONL or Excel file, which opens with no Python and no Iceberg. An Excel file has a second sheet, `about`, with the contract of the table, and needs the `excel` extra. See [Open the gold tables in a spreadsheet or a BI tool](#open-the-gold-tables-in-a-spreadsheet-or-a-bi-tool) | `gold.serve.export_table(folder, table, dest)` |
| `ldp gold duckdb DIR --out FILE [--release RN\|--live] [--views] [--json]` | Write the whole gold layer as one DuckDB file, with a copy of each table of the current release, a comment on each table and column, a `_catalog` table and a `_metrics` table. It opens in the DuckDB command line, the DuckDB UI and the BI tools that read DuckDB. With `--views` it holds a view of each table in place of a copy, for tables that are too large to copy, and whoever opens it needs DuckDB's iceberg extension. See [Open the gold tables in a spreadsheet or a BI tool](#open-the-gold-tables-in-a-spreadsheet-or-a-bi-tool) and [BI tools on the gold DuckDB file](docs/bi_tools.md) | `gold.serve.write_duckdb_file(folder, out, views=False)` |
| `ldp gold show DIR TABLE [--runs N] [--no-samples] [--json]` | Describe one table: its contract, every column with its type and description, its last runs, the releases that include it, a few sample rows and an `ldp query` line that reads it | `gold.catalog.collect(folder, only=table, detail=True)` |
| `ldp gold docs DIR --out FILE [--format html\|md] [--all-layers] [--no-samples]` | Write the catalog as one self-contained page with a search box, or as Markdown for a MkDocs site | `gold.render.html_page(catalog)`, `gold.render.markdown_page(catalog)` |
| `ldp metrics list DIR [--json]` | One row for each metric of the `metrics.json` files of a folder, with its description, owner, format, table, dimensions and grains. See [Define metrics](#define-metrics) | `metrics.load_metrics(folder)` |
| `ldp metrics validate DIR [--json]` | Check every name and expression of the metrics against the schema of the gold tables, list every problem, and exit with 1 if there is one. No row is read, and `ldp gold build` runs the same check | `metrics.validate_folder(folder)` |
| `ldp metrics query DIR METRICS [--by DIMS] [--grain GRAIN] [--filter DIM=VALUE] [--from DAY] [--to DAY] [--release RN\|--live] [--sql] [--out FILE] [--raw] [--json]` | Compute metrics from the current release of the gold tables, grouped and filtered, and print them in their format. `--sql` prints the SQL and runs nothing, and `--out` writes CSV, Parquet or JSONL | `metrics.query(folder, metrics, by=..., grain=..., filters=[...])` returns a `pyarrow.Table` |
| `ldp insights list\|show\|render` | List the insight templates with the question that each answers, show what one template reads, takes and returns, or print the SQL that `ldp run` gives to DuckDB for an insight config. No table is read. See [Insights from a template](#insights-from-a-template) | `insights.templates()`, `insights.get_template(name)`, `Config.from_json(path).source["sql"]` |
| `ldp search WORDS --config PATH [--catalog SPEC] [--allow TABLES] [--layer LAYER] [--limit N] [--json]` | Rank the tables of some configs or catalogs for some words, or a whole question, and print the best ones, the gold ones first, with the columns that match. A table is read by its name, description, owner, layer and grain and by the name and description of each column, and no row is read. See [Find a table](#find-a-table) | `search.search_tables(tables, query, limit)` |
| `ldp search WORDS --table NAME --config PATH [--catalog SPEC] [--column COLUMN] [--id-column COLUMN] [--engine ENGINE] [--limit N] [--json]` | Rank the rows of one table for some words, or a whole question, and print the best ones with their score. The text columns are searched and the rows are ranked with BM25, with DuckDB's full-text search when its `fts` extension is installed and in the standard library when it is not. Nothing is downloaded. See [Search the rows of a table](#search-the-rows-of-a-table) | `search.search(query, table=..., config=...)` |
| `ldp ask QUESTION --config PATH [--catalog SPEC] [--allow TABLES] [--layer LAYER\|--layers LAYERS] [--model MODEL] [--effort EFFORT] [--max-attempts N] [--max-steps N] [--context-tokens N] [--no-rows] [--live] [--json] [--record FILE\|--replay FILE]` | Answer a question in words. A model reads the tables through the read-only tools of `ldp mcp`, writes SQL, or calls a defined metric, and corrects the SQL when it fails. Then `ldp` runs the SQL of the answer itself and prints it with the rows of that run and the answer, and exits with 1 for an answer that it could not confirm. It needs the `llm` extra and an Anthropic key or sign-in. The question, what the tables say about themselves, which is a description of every table of the gold and silver layers up to `--context-tokens`, and, without `--no-rows`, the rows that the tools return go to the Anthropic API. See [Ask a question](#ask-a-question) | `ask.ask(question, configs=[...])` returns an `AskResult` |
| `ldp report check REPORT [--window W] [--param NAME=VALUE] [--release RN\|--live] [--row-cap N] [--timeout S] [--json]` | Check a report file, or every report file of a folder, and run each of its queries and metric blocks once in a locked-down DuckDB on the gold tables of the current release. It lists the rows, the columns and the time of each, the version of each table that was read, and every problem by its JSON path, and exits with 1 if there is one. See [Define a report](#define-a-report) | `report.check_report(path, window)`, `report.run_queries(report, window)` |
| `ldp report build REPORT_OR_FOLDER --out PATH [--format html\|md\|json] [--window W] [--param NAME=VALUE] [--release RN\|--live] [--row-cap N] [--timeout S]` | Run a report as `ldp report check` does and write it as one self-contained HTML page, as Markdown, or as JSON. The page has the key figures, charts drawn inline as SVG, tables and texts, and a footer that names each table that was read with its release and snapshot, the window, the time zone and the time of the build. `--out` is a path, a `file://`, `s3://` or `gs://` address, or `-` for standard output. A report with a problem is not written, and the file that was there stays. Every report shows a data health panel, one row for each table that it read, from the rows of `ldp status`. With `metadata.freshness`, a stale table puts a banner on the report, or with `on_stale` `block` holds it back, writes nothing and exits with 3. A build is recorded as run events in the sinks of `metadata.observability`, and `ldp runs REPORT` lists the builds. Given a folder, it builds every report file of it as a site, a page for each report and an `index.html` with a card for each, and exits with 1 when any report failed. See [Define a report](#define-a-report) | `report.build.build_report(report, window, out=path)`, `report.health.collect(report, reads, now)`, `report.site.build_site(folder, out, window)` |
| `ldp report send REPORT --window W [--param NAME=VALUE] [--release RN\|--live] [--row-cap N] [--timeout S] [--dry-run] [--force]` | Run a report for a window and send it to each destination of `metadata.delivery`, which is a `slack` channel, a `webhook` or a `file`. Slack gets a message with Block Kit blocks that has the title, the window, each key figure with its change, the first table, the data health and a link to the page. A webhook gets the JSON of `ldp report build --format json`, and a file gets the page. The address of a destination is in the environment variable that the report names and is never printed or recorded. A delivery has an idempotency key made from the report, the window and the destination, and a destination that got the report for the window is skipped, unless `--force` sends it again. HTTP 429 and 5xx answers are sent again with backoff. `--dry-run` prints each payload and sends nothing. `W` is `START/END`, or `yesterday`, `last-week` or `last-month`, counted in the time zone of the report. A report that `metadata.freshness` holds back, or that waits for a pipeline of `metadata.after` that has no published run for the window, is not sent and the exit status is 3, and the exit status is 1 when a destination did not get the report. See [Define a report](#define-a-report) and [Send a report on a schedule](#send-a-report-on-a-schedule) | `report.deliver.send_report(report, window)`, `report.deliver.slack_payload(run)` |
| `ldp monitor CONFIG [--json] [--now TIME]` | Check the SLA of a config, or of every dataset config of a folder, and print one line for each monitor. The freshness monitor measures the age of a table from the metadata of its last commit, or from the newest value of `freshness.column`, and scans no rows. The volume monitor compares the rows of the latest run with `min_rows` and `max_rows`, and with the median of the runs before it, and the schema monitor compares the columns of the table, and of its source in the latest run, with the last evaluation. A metric monitor computes a metric of the metrics file, or one query, for the latest complete period of its grain, and compares it with `min` and `max` and with the median of the periods before it in the history of the monitors, see the [monitoring guide](docs/monitoring.md). The command writes to no table and creates no catalog. It records the results in `_ldp.monitor_results` when the config has an `iceberg` sink and its catalog exists, and in `.ldp/monitor.jsonl` next to the config otherwise. A config that lists channels in `metadata.observability.alerts` is told when a monitor changes state and when it recovers, see [Alerts](docs/alerts.md). The exit status is 0 when every monitor is `ok` or `warn`, 2 when one is `error` and 1 when `ldp` itself fails | `monitoring.evaluate(config, now=...)` returns a `MonitorResult` for each monitor, and `monitoring.history.record` and `read_results` write and read the history |
| `ldp status CONFIG [--json] [--html FILE] [--now TIME]` | Print one row for each dataset config of a file or a folder, the worst first, with the last run and how long ago it started, how long ago a run succeeded, the rows of the table, what the freshness, volume, schema and metrics monitors say now, the checks that failed in the last 7 days and the open alerts. It evaluates the monitors in memory and records and sends nothing, reads each `_ldp` table once for the configs that share a catalog, and says how far back the history goes. The exit status is 0 unless `ldp` itself fails. `--json` prints the rows, and `--html FILE` also writes one self-contained page with the table, the monitors and the last 20 runs of each pipeline | `monitoring.status.rows(path, now=None)` returns a `StatusRow` for each config, and `monitoring.ledger.Ledger` reads the history of many configs with one read of each table |
| `ldp alert test CONFIG` | Send one test message to each channel of `metadata.observability.alerts`, whatever its `on` says, and print which ones got it. It sends real messages. The exit status is 0 when every channel got it and 1 otherwise | `notify.notifier_for(config).test()` returns a `Delivery` for each channel, and `notify.NotifySink` is the event sink that alerts when a run fails or is blocked |
| `ldp spark CONFIG` | Run the Scala Spark job on a config's table (needs scala-cli) | `engine.spark.ScalaSparkJob` |

## Config schema

A config has an `identifier`, optional descriptive fields (`who`, `what`, `where`, `when`, `how`)
and a `metadata` block:

| Key | What it holds |
|---|---|
| `metadata.source` | `name`, `format` (`CSV`, `PARQUET`, `ICEBERG`, `JSON`, `DUCKDB`, `XLSX` or `JSONL`), and a `path` (local, `s3://` or `gs://`, and it may have `{window_start:FORMAT}` placeholders, see [Windows](#windows)) or, for Iceberg, a `catalog`. A `CSV` source `path` may also be an `https://` address, with `timeout` and `max_bytes`, see [A Google Sheet as a source](#a-google-sheet-as-a-source). A `DUCKDB` source also has one of `relation` (a table or view) and `sql` (one `SELECT` query), see [A DuckDB file as a source](#a-duckdb-file-as-a-source). An `XLSX` source may have `sheet` and `header_row`, see [An Excel sheet as a source](#an-excel-sheet-as-a-source). A `JSONL` source may have `columns`, the type of each column, see [Client events as a source](#client-events-as-a-source) |
| `metadata.insight` | In place of `metadata.source`, the `template` of an insight, the `inputs` that say which dataset config writes each table the template reads, and the `params` of the template. A config has an insight or a source and never both, see [Insights from a template](#insights-from-a-template) |
| `metadata.target` | The same, plus for Iceberg `write_mode` (`append`, `overwrite` or `upsert`), `join_cols` for upserts, and `partition_by` |
| `metadata.target.catalog` | `type` (`local` by default, `sql`, `rest` or `glue`) and that type's keys; see [Catalogs](#catalogs-and-object-storage) |
| `metadata.quality` | `on_failure` (`fail` or `warn`) and a list of `checks`: `row_count`, `not_null`, `unique`, `accepted_values`, `range`, `freshness`, `schema`, and the temporal checks `monotonic`, `max_skew`, `rate_below` and `max_gap` |
| `metadata.observability` | Where run events go, for example `{"sinks": ["iceberg", "jsonl"]}`, and `alerts`, the channels that are told when a run fails or a monitor breaks and recovers, see [Alerts](docs/alerts.md). The default sends events nowhere and alerts to nobody |
| `metadata.schedule` | When the config runs: a 5-field cron expression, or `@hourly`, `@daily`, `@weekly` or `@monthly`. Without it, a `when` of `hourly`, `daily`, `weekly` or `monthly` means the alias. Editing it does not change the spec hash |
| `metadata.window` | `"none"`, or `size` (`day`, `hour` or `15m`), an optional `column` that selects the rows of a window, and an optional `timezone` (UTC by default); see [Windows](#windows) |
| `metadata.retries` | How a workflow tries the run again after a failure: `max_attempts` (1 by default, which is no retry), `delay_s` (30) and `backoff` (2.0); see [Workflow files](#workflow-files). Editing it does not change the spec hash |
| `metadata.lineage` | The Iceberg tables that a source was made from, as `ICEBERG` blocks, for the run events only. `ldp dbt build` writes it for each model that it publishes, from the manifest. A `DUCKDB` source with `inputs` needs none. Editing it does not change the spec hash |
| `metadata.docs` | The contract of the table: `layer` (`bronze`, `silver` or `gold`), `description`, `owner` (the config's `who` by default), `grain`, `primary_key`, `columns` (column name to description), `tags` and `refresh` (the config's `when` by default); see [Table contracts](#table-contracts). Editing it does not change the spec hash |
| `metadata.sla` | How fresh, how big and how stable the table should be, and which business numbers to watch, in up to four sections. `freshness` has `warn_after` and `error_after`, each a `count` of `minute`, `hour` or `day` periods such as `{"count": 26, "period": "hour"}`, and an optional `column`. `volume` has `min_rows`, `max_rows`, `max_change_pct` and `lookback_runs` (7 by default). `schema` has `on_change` (`ignore`, `warn` or `error`, `warn` by default) and `allow`, a list of `added_column` and `widened_type`. `metrics` is a list of entries that each name a `metric` of the metrics file next to the config, or give a `sql` query and a `name`, with a `grain`, `min`, `max`, `max_change_pct`, an optional `filter` and a `lookback` (7 by default). A malformed value is an error that names its path, `ldp plan` prints the SLA and reports a metric that the folder does not define, and `ldp schema` describes it. `ldp monitor` checks all four sections. Editing it does not change the spec hash |

A config may also say `"apiVersion": "ldp/v1"` and `"kind": "Pipeline"`. `kind` says what a JSON file is. `Pipeline`
is the default, so every config here is one, and a config has the same spec hash with and without it. `Workflow` is
the second kind, `Metrics` the third, see [Define metrics](#define-metrics), and `Report` the fourth, see
[Define a report](#define-a-report). A kind is written exactly as shown, so `workflow` fails with a message that names
`Workflow`, and `Profiles` is reserved for a later milestone.
`ldp plan` validates each file of a folder as its kind, and `ldp query`, `ldp mcp --config` and `ldp dbt` read the
tables of the `Pipeline` files only, so a folder can hold workflow and metrics files next to its configs.
`ldp schema --kind Metrics` prints the schema of another kind.

Partition transforms are `identity`, `year`, `month`, `day`, `hour`, `bucket[N]` and
`truncate[W]`. On pyiceberg 0.10 and later, writing with any transform except `identity` needs the
`pyiceberg-core` package, which `ldp` depends on, so a normal install has it. If it's missing, the
demo's step 4 says so and partitions by `identity(pickup_date)` instead. The full schema, with an
example of every check, is in the [v0.1.1 hardening contract](docs/design/v0_1_1.md#config-schema).
`local_data_platform.spec.json_schema()` returns it as JSON Schema, and `ldp schema` prints it. The configs in
[`examples/`](examples/README.md) are real ones you can run.

### Windows

A run can be responsible for one window of time, `[start, end)`, which is what `--window` gives it. A config says how a
window picks what the run reads, and when the config runs:

```json
{
  "identifier": "daily_orders",
  "when": "daily",
  "metadata": {
    "schedule": "5 2 * * *",
    "window": {"size": "day", "column": "ordered_at", "timezone": "Europe/Paris"},
    "source": {"name": "orders", "format": "CSV", "path": "drops/orders_{window_start:%Y-%m-%d}.csv"},
    "target": {"name": "orders", "format": "ICEBERG", "write_mode": "overwrite",
               "catalog": {"identifier": "shop", "warehouse_path": "warehouse"}}
  }
}
```

- `{window_start:FORMAT}` and `{window_end:FORMAT}` in `metadata.source.path` name the file of the window, with a Python
  `strftime` FORMAT shown in the time zone of the window. A run without a window on such a path fails and names the
  placeholder.
- `window.column` keeps only the rows at or after the start of the window and before its end, before the transforms and
  the quality checks. `run.extracted` reports the rows read and the rows kept.
- With `window.column` and the write mode `overwrite`, a run replaces only the rows of its window, so one changed day can
  be redone and the other days stay. A published window is skipped when it runs again, so to redo a day that changed at
  the source, replace it with `ldp backfill daily_orders.json --from 2026-08-02 --to 2026-08-03 --replace`, or run it with a
  key of your own: `ldp run daily_orders.json --window 2026-08-02/2026-08-03 --idempotency-key orders-2026-08-02-v2`.
- A `freshness` check in a windowed run measures the age of the data at the end of the window.
- A config with a schedule that appends, and that has neither a placeholder nor a `window.column`, would load the same
  rows in every window. `ldp plan` reports that as an error and `ldp run --window` logs a warning.

The [contract](docs/design/v0_1_1.md#windows-and-schedules-013) has the full rules, including how each column type is
compared.

### Workflow files

A workflow file lists the pipelines, dbt models and maintenance that run for each window, and in what order:

```json
{
  "apiVersion": "ldp/v1",
  "kind": "Workflow",
  "identifier": "daily_orders",
  "metadata": {"schedule": "5 2 * * *", "window": {"size": "day"}, "retries": {"max_attempts": 3, "delay_s": 30}},
  "tasks": [
    {"id": "orders", "pipeline": "config/orders.json"},
    {"id": "customers", "pipeline": "config/customers.json"},
    {"id": "gold", "dbt": {"project": "dbt", "select": "+daily_revenue"}, "depends_on": ["orders", "customers"]},
    {"id": "export", "pipeline": "config/export.json", "depends_on": ["gold"]},
    {"id": "tidy", "maintain": {"config": "config/orders.json", "expire": 7}, "depends_on": ["export"]}
  ]
}
```

```bash
ldp workflow plan daily_orders.json --window 2026-08-01/2026-08-02   # the tasks in run order, with each key
ldp workflow run daily_orders.json --window 2026-08-01/2026-08-02    # run them for that day
ldp runs .ldp/events.jsonl                                           # the workflow run and the run of each task
```

- Each task has an `id`, an optional `depends_on`, and exactly one kind: `pipeline` (the path of a dataset config,
  relative to the workflow file), `dbt` (a dbt project, built for the window, see below), `maintain` (a config's Iceberg
  table and the options of `ldp maintain`, a dry run unless `apply` is true), `gold` (the gold tables of a folder, built
  for the window, with a release cut at the end, see [Release the gold tables](#release-the-gold-tables)) or `report` (a
  report file, built for the window and sent, see [Send a report on a schedule](#send-a-report-on-a-schedule)). Later
  milestones add kinds without changing the file format.
- Tasks run one at a time, in dependency order. A pipeline task runs with the window of the workflow, so its idempotency key
  is the one `ldp plan CONFIG --window` prints.
- A task that fails, or that a quality check blocks, makes the tasks that depend on it `upstream_failed`, and they do not run.
  The tasks that do not depend on it still run. The exit status is 1 when a task failed and 3 when the only problem is a
  data gate.
- Run the same window again after fixing the cause: the pipeline tasks that published are skipped by their keys, without
  reading their sources, and only the tasks that failed or did not run do their work.
- A task that fails with an error that another attempt may fix runs again by itself, as `retries` says, in the workflow
  or in the task, and a key of the task overrides the same key of the workflow. These are retried: a dropped connection,
  a timeout, a file that has not landed yet (any `OSError`) and the commit errors of pyiceberg. A data gate, a wrong
  config and a fenced attempt never are. A retry is the next attempt of the same run, with the same run id and the same
  idempotency key, so the new attempt fences the old one and a load that already landed is found and not written
  twice. The wait is a random time from 0 to `delay_s * backoff ** (n - 1)` seconds after attempt n. `ldp runs` lists the
  last attempt of each run, and `ldp runs LEDGER --attempts` lists them all.
- A `dbt` task does what [`ldp dbt build`](#transform-with-dbt) does, for the window: dbt gets `window_start` and
  `window_end` as variables (`'{{ var("window_start") }}'::timestamp` in a model), and the models marked `ldp_publish` are
  written to Iceberg. Failing data tests are a data gate, so the task is `blocked_quality` and the exit status is 3. Run the
  same window again and the task is skipped when its last build succeeded with the same project and no task before it may
  have written data. List the pipelines that load the tables a dbt project reads in its `depends_on`, and name the dbt task
  in the `depends_on` of every task that reads the tables it publishes.
- Every event of a run goes to `.ldp/events.jsonl` next to the workflow file, with the `workflow`, `workflow_run_id` and
  `task_id` of the task in its payload. A dataset config that has a `metadata.schedule` runs as a workflow of one task.

The [contract](docs/design/v0_1_1.md#workflow-files-013) has the full file format. `ldp schema --kind Workflow` prints its JSON
Schema.

### Backfill a range of windows

`ldp backfill` runs a workflow, or a config that has a window, for every window of a range. It is how a new pipeline loads
its history, and how a load that stopped halfway finishes:

```bash
ldp backfill daily_orders.json --from 2026-06-01 --to 2026-09-01 --dry-run   # every window, with its key and its state
ldp backfill daily_orders.json --from 2026-06-01 --to 2026-09-01             # load them, oldest first
ldp backfill daily_orders.json --from 2026-06-01 --to 2026-09-01             # again: it skips every window that is done
ldp backfill daily_orders.json --from 2026-08-02 --to 2026-08-03 --replace   # redo a day that changed at the source
```

- The windows are the windows of `metadata.window.size` (`day`, `hour` or `15m`), or of the size the schedule means, a day for
  `@daily` and an hour for `@hourly`. `--from` and `--to` are dates or datetimes in the time zone of the workflow. Each of them
  has to start a window, and the window that starts at `--to` is not part of the range, so `--from 2026-06-01 --to
  2026-06-04` is the three days of June 1st, 2nd and 3rd. Without `--to` the range ends with the last complete window. A
  range of more than `--max-windows` windows, 1000 by default, is refused, to catch a typo.
- Each window runs as `ldp workflow run` runs it, so each pipeline publishes under the key that `ldp plan CONFIG --window W`
  prints, and a task with `retries` is retried. A window whose keys are on the table is skipped without being read, planned
  or written to the ledger, so a finished backfill that runs again does nothing, and one that stopped at window 40 starts
  again at window 40. A workflow with a task that a key cannot vouch for, such as a dbt task or a pipeline that writes a file,
  also needs the last run of the window in the ledger to have succeeded for every task.
- A window that fails, or that a quality check blocks, does not stop the others, and it is listed with what went wrong,
  such as the check that failed. The summary counts the windows that published, were skipped, were blocked and failed.
  The exit status is 0 when no window failed or was blocked, 3 when a data gate is the only problem, and 1 otherwise.
  `--stop-on-failure` stops at the first window that failed instead, and a window that a quality check blocked does not
  stop it.
- `--dry-run` prints every window with its key and its state, which is `published` (done, so it is skipped), `partial`,
  `missing`, `failed` or `blocked` (the last run of it in the ledger failed or was held back by a data gate), and runs
  nothing, not even the creation of a table. `--run-backwards` runs the newest window first, and `--json` prints the result.
- `--replace` writes each window again under a replace key, the sha256 of its key, the word `replace` and the spec hash of
  its config, with a window overwrite. The rows that a window has are replaced by the rows the source has now, a window that
  has none is loaded, a window that was replaced under the same spec is skipped, and one that was replaced under an older
  spec is replaced again. It needs a `metadata.window.column` in every pipeline that writes to Iceberg, and without one it
  exits with 1 and changes nothing. A window that is replaced has to have rows in the source. An empty one is not written,
  because the run fails with "No data to write", or is blocked by a `row_count` check, and the table keeps its rows.
- From Python, `from local_data_platform.orchestration import backfill` runs the same, and `backfill(path, start, end,
  dry_run=True)` returns the windows with their keys and states. The [contract](docs/design/v0_1_1.md#backfills-013) has the
  rest.

### Run on a schedule

`ldp schedule tick` is a scheduler with no server and no daemon. cron or launchd calls it every 5 minutes, it runs every
window that is due and not done, and it exits, so a laptop that was asleep catches up at the first tick after it wakes:

```bash
ldp schedule list ldp_demo/restaurant                                    # what is scheduled, when it fires, what it missed
ldp schedule tick ldp_demo/restaurant --now 2026-08-05T02:05:00Z         # run what is due at that time, then exit
ldp schedule install --print launchd ldp_demo/restaurant > ~/Library/LaunchAgents/restaurant.plist   # macOS
(crontab -l 2>/dev/null; ldp schedule install --print cron ldp_demo/restaurant) | crontab -         # Linux
```

- A tick looks at every `.json` file under the folder that is a workflow file, or a dataset config, and has a schedule in
  `metadata.schedule` or in a `when` such as `daily`. A config with a schedule is a workflow of one task. A file that has a
  schedule and is not valid is printed with its problems and makes the tick exit with 1, and the other files still run.
- The schedule is a cron expression read in `metadata.window.timezone`, UTC without one. The window a fire owns is the
  interval between the previous fire and this fire. When the workflow has a window size, in `metadata.window.size` or implied
  by `@daily` and `@hourly`, it is the last complete window of that size at or before the fire, so the fire of `5 2 * * *` on
  5 August owns 4 August. A fixed time that a clock change skips fires right after the gap, and one that happens twice fires
  once.
- Without `catchup`, a tick runs the window of the latest fire if it is not done, and `ldp schedule list` prints the
  `ldp backfill` command for any windows before it that were missed. With `"catchup": true` and a `"start"` in the metadata of
  the workflow, a tick runs every window since `start` that is not done, oldest first, up to `--max-windows` (1000) a tick.
- A window that failed, was blocked by a data gate, or never finished is run again by the next tick, as the next attempt of
  the same run. The workflow and each task keep their run ids and the attempts go up by one, so the first commit of the new
  attempt fences every older one and the window is loaded once however many ticks it takes. `retries` are the retries within
  one tick.
- A tick takes the lock `DIR/.ldp/locks/schedule.lock` without waiting for it. A tick that starts while another runs does
  nothing and exits with 0, and a crash leaves no lock. The exit status is 0 when nothing failed or was blocked, 3 when a data
  gate is the only problem, and 1 otherwise.
- The cron line and the plist call `ldp` by its absolute path and write a log, `DIR/.ldp/schedule.log` or a file in
  `~/Library/Logs`. cron does not run while a Mac sleeps, and launchd runs an interval that passed during sleep once when the
  Mac wakes, so launchd is the recipe for macOS and cron the recipe for Linux.
- From Python, `from local_data_platform.orchestration.schedule import tick, list_scheduled` does the same. The
  [contract](docs/design/v0_1_1.md#schedules-013) has the rest.

### Run from Airflow

A team that already runs Apache Airflow 3 can run a config as a task. `LdpRunOperator` takes the data interval of the DAG run
as the window, `ti.try_number` as the attempt, and a run id made of the DAG id, the run id of the DAG run and the task id. So
a retry by Airflow is the next attempt of the same run, a backfill over a day that is in the table finds the key and writes
nothing, and a day is loaded once however Airflow got to it. The [guide](docs/airflow.md) installs Airflow, runs the daily
drops of the restaurant example from `examples/restaurant/airflow_dag.py`, and retries a late drop. Its commands, in short, are these.

```bash
export LDP_AIRFLOW_DEMO="$PWD/ldp_demo/airflow/data"
python examples/restaurant/airflow_dag.py --prepare "$LDP_AIRFLOW_DEMO"   # the seven daily drops and a windowed orders config
airflow standalone                                                        # terminal 1, with the DAG file in its dags folder
airflow dags unpause restaurant_orders                                    # terminal 2, catches up seven days one after the other
ldp commits "$LDP_AIRFLOW_DEMO/config/orders.json"                        # terminal 2, one publish for each day
```

- The window is `(data_interval_start, data_interval_end)`, so the key of an interval is the one
  `ldp plan CONFIG --window START/END` prints for it.
- A data gate that holds a run back, and a config that cannot run, fail the task with `AirflowFailException`, so Airflow does
  not retry them. A skipped duplicate succeeds, and the `PipelineResult` as a dict is the XCom of the task. Any other error is
  left to the `retries` of the task.
- Give the DAG a `CronDataIntervalTimetable("@daily", timezone="UTC")` as its schedule and not the string `"@daily"`. Airflow 3
  makes a trigger timetable for a cron string, whose runs have an empty data interval, and the operator fails them and says why.
- The mapping is plain Python and Airflow is imported when the operator is used, so `local_data_platform.integrations.airflow`
  imports without it. There is no extra for it, because Airflow has to be installed with its own constraints file. Airflow 3.1.7
  and later install next to LDP, and a team that cannot do that runs `ldp run CONFIG --window ... --run-id ... --attempt ...`
  from a BashOperator, which the guide shows. The [contract](docs/design/v0_1_1.md#airflow-013) has the rest.

### A DuckDB file as a source

A `DUCKDB` source reads one table, or the result of one query, from a DuckDB database file and
publishes it to Iceberg like any other source, with the same quality checks, run events and
snapshots. It is how tables built with SQL (or with dbt, through `ldp dbt`) reach the lakehouse:

```json
{
  "identifier": "churn_by_month",
  "metadata": {
    "source": {"name": "churn_by_month", "format": "DUCKDB", "path": "target/build.duckdb",
               "relation": "gold.churn_by_month"},
    "target": {"name": "churn_by_month", "format": "ICEBERG", "write_mode": "overwrite",
               "catalog": {"identifier": "gold", "warehouse_path": "warehouse"}}
  }
}
```

Use `relation` (`table`, `schema.table` or `catalog.schema.table`), `sql` or `query_file`, one of them. The file is
opened read-only and closed before the Iceberg write starts, and a query must be exactly one `SELECT` or `WITH` query.
A `query_file` is a file that holds the query, in place of `sql`. It needs the `duckdb` extra. `ldp plan` reports a
missing file or a source with more than one or none of the three.

A source can also have `inputs` in place of `path`, which is a list of dataset configs. It then reads no file. It
opens an in-memory DuckDB, registers the Iceberg table that each input config writes under that table's name, with the
session time zone set to UTC, and runs the query on them. This is how a gold table is one SQL file over silver tables,
and [`ldp gold build`](#build-the-gold-tables) builds them in order.

```json
"source": {"name": "revenue_by_restaurant", "format": "DUCKDB", "query_file": "models/revenue_by_restaurant.sql",
           "inputs": ["silver_orders.json"]}
```

A query that reads a table that is not in `inputs` fails with DuckDB's own unknown table error, so `inputs` is the whole
lineage of the table, and every input is an input dataset in the run's OpenLineage events.

### An Excel sheet as a source

An `XLSX` source reads one sheet of an `.xlsx` workbook and writes it to a CSV file (`ExcelToCSV`) or an
Iceberg table (`ExcelToIceberg`), so a spreadsheet that someone downloads from a website stops being converted
by hand:

```json
{
  "identifier": "sales",
  "metadata": {
    "source": {"name": "sales", "format": "XLSX", "path": "downloads/sales.xlsx", "sheet": "Sales",
               "header_row": 1},
    "target": {"name": "sales", "format": "CSV", "path": "drive/sales.csv"}
  }
}
```

`sheet` is the sheet's name or its position from 0, and the first sheet by default. `header_row` is the row
that holds the column names, counted from 1, and the rows above it are skipped. Dates and datetimes become
timestamps, whole numbers `int64`, other numbers `float64`, TRUE and FALSE `bool`, and text `string`. A column
that mixes kinds becomes `string`, and a warning names it. A formula cell gives the value Excel saved with it,
and empty rows at the end of the sheet and empty columns at its right edge are dropped. Formatting, charts and
macros are ignored, and a merged range gives its value to its first cell and nulls to the rest. A `.xls` file, a
sheet that does not exist, and an empty or repeated header cell fail with a message that names the file and the
sheet. It needs the `excel` extra, and `ldp plan` reports a missing file or a `.xls` path. The CSV is replaced
atomically, so a folder that Google Drive syncs never holds a half-written file; see the recipe
[Excel to CSV in a Google Drive folder](docs/recipes.md#excel-to-csv-in-a-google-drive-folder).

### A Google Sheet as a source

A `CSV` source `path` may be an `https://` address, so a Google Sheet that is shared by link stays in sync with an Iceberg
table. The export address of a tab is a CSV, `upsert` on the key columns of the sheet updates the rows that changed and
adds the new ones, and a `schedule` makes `ldp schedule tick` read the sheet again every day.

```json
{
  "identifier": "sheet_sales",
  "metadata": {
    "source": {"name": "sales", "format": "CSV",
               "path": "https://docs.google.com/spreadsheets/d/SHEET_ID/export?format=csv&gid=TAB_ID"},
    "target": {"name": "sales", "format": "ICEBERG",
               "catalog": {"identifier": "shop", "warehouse_path": "../warehouse"},
               "write_mode": "upsert", "join_cols": ["day", "dish"]},
    "schedule": "@daily"
  }
}
```

- The address has to be `https://`. Plain `http://` is only for `127.0.0.1` and `localhost`. It has no user name and no
  password, and a token, a key, a signature or a password in its query is an inline secret, which `validate_spec` refuses,
  so `ldp plan` and `ldp schedule tick` do not run the config. The file is read with no credentials, so the sheet has to
  be shared with anyone who has the link, and a private sheet cannot be read.
- `timeout` is the seconds that the whole download may take, 30 by default, and `max_bytes` is the most bytes that it may
  have after it is decompressed, 50 MiB by default. Both go in the source block. At most 5 redirects are followed, each
  to an `https://` address, so an answer cannot lead the download back to plain http or to a service on the same machine.
- A web page is refused and is never read as rows. A sheet that is not shared answers with a sign-in page, and the run
  fails and says what to do. A connection that fails, a timeout, an answer that breaks off and the HTTP statuses 408, 425,
  429 and 5xx are tried again by `metadata.retries` and by the next tick. Another status, such as 403 or 404, a web page,
  and a body over `max_bytes` fail the run and are not tried again within the tick.
- Only a `CSV` source can be an address. An address cannot be a target, and `ldp plan` says so. The run events and the
  lineage name the file by its host and its path and never by its query.

A night in which nobody changed the sheet reads it and writes no rows, an edited cell is one row, and a row that is deleted
from the sheet stays in the table, unless `write_mode` is `overwrite`. See the recipe
[A Google Sheet that stays in sync](docs/recipes.md#a-google-sheet-that-stays-in-sync).

### Client events as a source

A `JSONL` source reads a file of newline-delimited JSON, an object on each line, into an Iceberg table. It is made for the
events that an app or a site sends, which reach a landing folder as small files all day. One file is a micro-batch and one
day is a window, so a day is loaded once however often it runs again. This config loads the events of an app.

```json
{
  "identifier": "app_events",
  "when": "daily",
  "metadata": {
    "window": {"size": "day"},
    "source": {"name": "app_events", "format": "JSONL",
               "path": "../landing/events/events_{window_start:%Y-%m-%d}.jsonl",
               "columns": {"event_id": "string", "event_ts": "timestamp[ms]", "event_type": "string",
                           "user_id": "string", "quantity": "int64"}},
    "target": {"name": "app_events", "format": "ICEBERG", "write_mode": "append",
               "catalog": {"identifier": "raw", "warehouse_path": "../warehouse"},
               "partition_by": [{"column": "event_ts", "transform": "day"}]}
  }
}
```

- **A line is an event.** Each key is a column, and a line that leaves a key out has a null there, so events of different
  kinds, such as an order and the reply to a message, share one file and one table. Blank lines are skipped and a `.gz`
  file is decompressed. A file with no lines is a table with no rows, which a `row_count` check can name.
- **`columns` pins the types.** Without it the reader works out the type of each column from the file. Whole numbers are
  `int64`, other numbers `double`, and text with a date and a time in whole seconds, such as `2026-08-01T10:00:00Z`, is
  `timestamp[s]` in UTC. A time with a fraction, such as `2026-08-01T10:00:00.250Z`, is text, and one such line makes the
  whole column text, which a partition by day cannot use. A key that no line of a file has is not a column of that file,
  so the table would change with the data. A declared column is always there, null where no line has it, and has the same
  type in every file. It can be `string`, `bool`, `int8` to `int64`, `uint8` to `uint64`, `float`, `double`,
  `decimal128(p, s)`, or a timestamp in `s`, `ms` or `us`, with a time zone or without. An offset such as `+05:30` is
  converted to UTC, and a time with no zone is read as UTC. A key that `columns` does not declare is still read, after the
  declared ones. A key that is null on every line and is not declared has no type to write, so it is left out, and the
  log says which.
- **A window is a file.** `{window_start:%Y-%m-%d}` in the path makes the run of a day read the file of that day, and a
  day that has run is skipped when it runs again, even when its file has changed. An event that reaches the collector
  after its day was loaded belongs in a later file. Leave out `window.column`, which keeps only the rows whose time is in
  the window and would drop that late event. A file that has not landed fails its window and names the file, and
  `ldp backfill events/app_events.json --from 2026-08-01 --to 2026-08-08` loads the days that are missing and skips
  the rest.
- **The table is partitioned by the day of the event.** With `day(event_ts)`, an event of 1 August that is in the file of
  2 August is written to the partition of 1 August, and a query for one day reads the files of that day and no others.
- **Duplicates are kept.** The table is a log of what arrived. An app that retries sends some events twice with the same
  `event_id`, so a `unique` check on it would fail. A query over the table leaves the copies out with
  `count(DISTINCT event_id)`, as the restaurant example below does.
- **A new property is a new column.** A key that the table does not have yet is added by schema evolution, and the rows
  from before it have a null there.

The restaurant example generates a week of these events, and
[its README](examples/restaurant/README.md#the-app-events) loads three days of them. The sessions, the funnel and the
reply rate of the events are [insights](#insights-from-a-template).

### Table contracts

A table says what it means, who owns it, what one row is and what each column holds, in a `metadata.docs` block next to
the pipeline that builds it. After a run publishes, LDP writes the block into the Iceberg table, as the properties
`comment`, `ldp.owner`, `ldp.layer`, `ldp.grain` and `ldp.primary-key` and the doc of each column. Anyone who finds the
table reads it there, in `ldp mcp`, in DuckDB or in any other client.

```json
"docs": {
  "layer": "gold",
  "description": "Orders and revenue for each restaurant on each day it had an order.",
  "owner": "restaurant operations",
  "grain": "one row for each restaurant on each day it had an order",
  "primary_key": ["restaurant_id", "day"],
  "columns": {"restaurant_id": "The restaurant.", "day": "The day.", "orders": "How many orders.",
              "revenue": "What they cost."}
}
```

- A `gold` table has to keep its promise. It needs a `description`, a `grain` and an owner (`owner`, or the `who` of the
  config). `ldp run` stops it before anything is written when a column has no description, or when `columns` describes
  a column that the table does not have, and the exit status is 3, as for a failed quality check. A table of another
  layer may document as much or as little as it likes.
- The contract is one metadata-only commit, so it adds no snapshot, and a table that already has it gets no commit. It
  only adds and changes text, and a run that wrote nothing does not touch the table.
- `ldp gold sync CONFIG` writes the contract of a config into a table that exists, with no new data. With
  `--dbt-manifest target/manifest.json` it reads the contract from the manifest, for a table that dbt built.
- `ldp dbt build` fills the block from the dbt manifest. A model that is published to the `gold` namespace is a gold
  table, so it needs `owner` and `grain` in its meta, a description, and a description of each column.
- Editing the block does not change the spec hash. The design is in [the v0.1.4 contract](docs/design/v0_1_4.md).

### Build the gold tables

A gold table is one SQL file over other tables. Its config has a `DUCKDB` source with `inputs` and a `query_file`, and
a `metadata.docs` block with `"layer": "gold"`. `ldp gold build DIR` finds every gold config of a folder, orders them by
their `inputs`, since a gold table may read another, and builds them one at a time.

```bash
ldp gold build examples/robot_episodes/data
```

```text
gold_episode_stats  built          96 rows  snapshot 3844274472678295321  4 of 4 checks passed
gold_robot_daily    built          16 rows  snapshot 1985638678580193697  2 of 2 checks passed
gold build examples/robot_episodes/data: 2 built, 0 checked, 0 blocked, 0 failed, 0 not run in 0.6s
metrics: 1 semantic model and 5 metrics fit the gold tables
release r1 cut with 2 tables and 112 rows in robots
```

The last line is the release that the build cuts, see [Release the gold tables](#release-the-gold-tables).

- A cycle between configs is refused before anything runs, and the message names it.
- The build stops at the first table that a gate blocks or that fails, and the tables after it are `not run`, because
  they could read what it did not write. The exit status is 3 when a gate held a table back, and 1 on any other
  failure. A table whose contract does not hold is held back by a gate too.
- A gold config with no `inputs`, such as a dbt model that `ldp dbt build` published or a table that Spark or a script
  wrote, is built elsewhere. The build does not run it. It checks that the table exists and runs its quality checks on
  the current snapshot, and it writes nothing. A failing check blocks the build, unless the config says
  `on_failure` `warn`.
- The runs are recorded in `_ldp.runs` and `_ldp.quality_results`, through the `iceberg` sink, unless the config names
  sinks of its own, so the freshness and the gate status of a gold table show in `describe_table` of `ldp mcp`.
- A folder with a `metrics.json` has its metrics checked, see [Define metrics](#define-metrics). A file that is not
  valid stops the build before anything is built. When every table was built or checked, the names and expressions are
  checked against the tables, and the build says so with a `metrics:` line. Metrics that do not fit cut no release and
  the exit status is 1, and the readers still see the last release.

### Release the gold tables

A gold table is rebuilt on its own, so two tables that are read at the same moment can come from different builds. A
release fixes that. When every gold table of a build was built or checked, `ldp gold build` cuts release `r1`, and then
`r2` and so on. A release names the snapshot that each gold table ended the build with, so a reader that reads the
current release sees tables that agree. A build that a gate blocks cuts no release, and the last release stays current.
The build says which release readers still see.

```bash
ldp gold build examples/robot_episodes/data       # builds, and then cuts a release
ldp gold releases examples/robot_episodes/data    # the releases, newest first
ldp gold releases examples/robot_episodes/data --show r1
ldp query examples/robot_episodes/data "SELECT count(*) FROM robots.gold_episode_stats" --release r1
```

```text
gold_episode_stats  built          96 rows  snapshot 7902942047508908069  4 of 4 checks passed
gold_robot_daily    built          16 rows  snapshot 7453607785734378588  2 of 2 checks passed
gold build examples/robot_episodes/data: 2 built, 0 checked, 0 blocked, 0 failed, 0 not run in 0.6s
metrics: 1 semantic model and 5 metrics fit the gold tables
release r1 cut with 2 tables and 112 rows in robots
```

- A release is a file in the warehouse, `<warehouse>/.ldp/releases/<namespace>/r1.json`. It lists each table with its
  snapshot, the dataset version that pins it, the run that built it and its rows. The file is written to a temporary
  path and renamed, so a reader sees all of it or none of it.
- Each table is pinned with `datasets.pin` as the dataset `<namespace>.<table>`, with the property `release=r1`. A pin
  tags its snapshot, and snapshot expiry never removes a tagged snapshot, so `ldp maintain` keeps every released
  snapshot. That keeps its files too, so a table that is rebuilt in full for each release keeps a copy for each of them.
- A release covers one namespace of one warehouse, because that is where its file is. A folder whose gold tables are in
  more than one is refused before anything is built. Give each its own folder, or build with `--no-release`.
- A build that finds the tables at the snapshots of the current release, as a workflow does when it runs a window that
  it already ran, cuts no new release.
- `ldp query DIR SQL --release r1` reads the gold tables as r1 names them. A table that the release does not hold, and
  a table in a namespace that has no releases, is read at its current snapshot. Without `--release`, `ldp query` reads the
  tables as they are now.
- Code that reads the gold layer asks for the release with `local_data_platform.gold.release`. `current_release(dir)`
  gives the release readers see, `snapshot_for(table, release)` gives the snapshot to read, and `register_release(engine,
  dir)` registers every gold table in a `DuckDBEngine` at its snapshot in the release. Pass `release="r1"` for an older
  one and `live=True` to read the tables as they are.
- `ldp runs` shows a release in the history of each table, as a run with the status `released`.

A workflow can build and release the gold layer as one of its tasks, after the pipelines and the dbt project that
feed it. The task is one line.

```json
{"id": "gold", "depends_on": ["orders", "dbt"], "gold": {"dir": "config"}}
```

The task builds the gold tables of `config` for the window of the run, as a pipeline task runs a config, so running the
same window again finds the tables already published and cuts no second release. It ends `blocked_quality` when a gate
holds a table back, and then no release is cut.

### Browse the gold tables

A person who is not an engineer should find the right gold table without reading pipeline code, and so should an agent
that works for them. `ldp gold list` prints one row for each gold table of a folder, and `ldp gold show` describes one.

```bash
ldp gold list examples/robot_episodes/data
```

```text
2 gold tables in examples/robot_episodes/data
table                      description                                       owner                       grain                      rows  refreshed_utc        run        quality        release
-------------------------  ------------------------------------------------  --------------------------  -------------------------  ----  -------------------  ---------  -------------  -------
robots.gold_episode_stats  One row for each promoted episode, with its o...  robot learning researchers  one row per episode        96    2026-10-16 09:17:03  published  4 of 4 passed  r1
robots.gold_robot_daily    Fleet health for each robot on each day: how ...  fleet operations            one row per robot per day  16    2026-10-16 09:17:03  published  2 of 2 passed  r1
(2 rows)
```

```bash
ldp gold show examples/robot_episodes/data gold_robot_daily
```

```text
robots.gold_robot_daily  (gold)
  Fleet health for each robot on each day: how many episodes it recorded, how many succeeded, and how healthy its frames were.
  Owner        fleet operations
  Grain        one row per robot per day
  Primary key  robot_id, recorded_on
  Refresh      after each promotion
  Tags         robotics, fleet
  Config       gold_robot_daily.json
  Rows         16
  Refreshed    2026-10-16 09:17:03 UTC
  Last run     published, run 01a14400-2856-7074-a459-21ae4afcae71, 2026-10-16 09:17:03 UTC
  Quality      2 of 2 passed
  Release      r1

Columns (9)
  ...
Metrics
  ...
Releases that include it (1)
  ...
Read it
  ldp query examples/robot_episodes/data "SELECT * FROM robots.gold_robot_daily LIMIT 10"
```

`show` also prints every column with its type and description, the metrics defined on the table, the last 5 runs, the
releases that include the table and 5 sample rows. The last line is an `ldp query` line that reads the table, ready to copy. `TABLE` is a table with its
namespace, or its bare name when only one table has it, and it can be a table of any layer.

- The tables are the Iceberg tables that the dataset configs of the folder write. A gold table is one whose
  `metadata.docs.layer` is `gold`, or whose Iceberg table says so, or that is in a namespace called `gold`.
  `--all-layers` adds the bronze and silver tables and the tables that have no layer, and `--json` prints the same as
  data.
- The contract is the one in the `metadata.docs` of the config and the one that the Iceberg table carries. Where both
  have a value the config wins, because it is what the next run writes, and `show` says so when the table does not carry
  it yet. A table with no contract shows `no description` and does not fail the listing, and its description is `null`
  in JSON.
- `--strict` exits with 1 when a gold table has no description, no owner or no grain, or has a column without a
  description, and it names the table and what it lacks. A table of another layer is never held to it. Run it in CI, so
  that a gold table that nobody documented does not get in. A table that does not exist yet is listed as `not built`.
- The last run and the last quality check are what `describe_table` of `ldp mcp` reports, from the same code. A release is
  not a run, so a table that was released still shows the status of its last build.
- `release` is the release that readers see now. `r1 (behind live)` says that the table was built again after r1, so
  readers of the release do not see the newer data yet. The rows and the time are the table as it is now, and the time
  leaves out the snapshots that `ldp maintain` makes.
- Nothing is written, not even a catalog or a namespace that does not exist yet.

`ldp gold docs` writes the same content as one page, or as Markdown for a MkDocs site.

```bash
ldp gold docs examples/robot_episodes/data --out catalog.html
ldp gold docs examples/robot_episodes/data --out docs/catalog.md --format md
```

```text
wrote catalog.html, 2 tables, 18.8 KB. Open it as a page. It needs no network.
wrote docs/catalog.md, 2 tables, 7.4 KB. Open it as a Markdown file.
```

- The page is one file with a search box, a light and a dark theme, and its CSS and its one script inline. It asks for
  nothing from the network, and its Content-Security-Policy makes the browser refuse to try, so it opens from a folder or
  from an e-mail. It is built with `local_data_platform.html`, which later pages share.
- Every value that a person wrote, such as the description of a table, is escaped. It can never become markup in the page,
  and the Markdown escapes it too.
- The sample rows of each table are in the file. Leave them out with `--no-samples` when the file will be shared and the
  rows must not be.
- In code, `local_data_platform.gold.catalog.collect(folder)` returns one entry for each table, and
  `entry.document()` is the text of an entry for a search to index.

`ldp mcp` says the same things to an agent. `list_tables` returns the layer, description, owner and grain of each table, and
`describe_table` returns the contract. `ldp mcp --config DIR --layer gold` serves only the gold tables, so no tool and no
SQL can reach the tables upstream of them.

### Find a table

`ldp gold list` shows every gold table of a folder, which is short to read for ten tables and long to read for a
hundred. `ldp search` takes some words, or a whole question, and prints the tables that say the most about them. It
reads what `ldp gold show` reads, which is the description, the owner, the layer and the grain of a table and the name
and the description of each column, so a table that describes itself well is found well, and a table that says nothing
is still found by its name and its columns. On the restaurant example, after `make demo-insights`, it looks like this.

```bash
ldp search --config ldp_demo/restaurant/insights churn each month
```

```text
4 of 6 tables match "churn each month"
rank  table                  score  layer  columns that match                        description
----  ---------------------  -----  -----  ----------------------------------------  --------------------------------------------------
   1  gold.churn_rate         3.05  gold   period, entities_at_start, churned, c...  Churn for each month. An entity is active in a ...
   2  gold.churn_training     2.91  gold   as_of, events_last_period, events_tot...  A training set for churn, with a row for each m...
   3  gold.cohort_retention   0.93  gold   cohort, periods_since, active_entities    Cohort retention for each month. An entity is a...
   4  gold.app_funnel         0.87  gold   period, sessions, entities, complete      A funnel for each month over the steps app_open...
(4 rows)
```

- `--config` and `--catalog` say what to search and `--allow` and `--layer` narrow it, as they do for `ldp mcp`. A table
  that does not exist yet is named on stderr and left out. The quotes around the words are not needed.
- Only table metadata is read. No row is read, nothing is written, and the command needs no extra, no network and no
  model. The tables are ranked with BM25, which is in the standard library, so the same tables and the same words always
  give the same order. A word of the name of a table counts as much as four words of its grain, its owner or its
  layer, and a word of the description or of a column name counts as much as two. These weights are a choice.
- The layer comes before the score. A gold table that matches is listed before a silver one, a silver one before a
  bronze one and a table that has no layer last, and the score orders the tables of one layer. So a gold table that
  matches by one word is listed before a bronze table that matches by many, which is a choice, because a gold table has
  an owner and a meaning, and the `layer` and the score of each row say why it is where it is. The layer of a table is
  the one its config declares, else its own `ldp.layer`, else its namespace when that is called `bronze`, `silver` or
  `gold`, else the start of its name, `bronze_`, `silver_` or `gold_`.
- The score compares the tables of one search. It says nothing about the tables of another search, and a score of 3
  is not twice as good a match as a score of 1.5.
- `--limit N` prints more or fewer than 5 tables, and `--json` prints what the `search_catalog` tool of
  [`ldp mcp`](#mcp-server-for-agents) returns, with the tables that could not be read under `unavailable`.
- It matches words and not meanings. On this example `customers who stopped ordering` puts `gold.app_funnel` first with
  a score of 2.78, only because its description has the word order, in `in that order`. `gold.churn_rate`, the table that
  the question is about, is second with 0.09, because the only word of the question that it has is `customer`, in its
  owner, and its description says churn and entity and never says stopped or ordering. Search again with the words of
  the table, and write a contract in the words that people ask in.

An agent finds a table the same way with the `search_catalog` tool, see
[Finding a table](docs/agents.md#finding-a-table).

### Search the rows of a table

`ldp search` finds a table. `ldp search --table` finds the rows of one table, for a small business that has listings,
such as restaurants, vendors or profiles, and wants a search box without a search server. It takes some words, or a
whole question, reads the text columns of the table and prints the rows that say the most about them. On the restaurant
example, after `make demo-warehouse`, which needs the `dbt` and `excel` extras, it looks like this.

```bash
ldp search --table restaurants --config ldp_demo/restaurant/config "quiet vegetarian place for a family dinner"
```

```text
5 of 6 rows of raw.restaurants match "quiet vegetarian place for a family dinner" (stdlib)
rank  score  restaurant_id  name             location   cuisine       description
----  -----  -------------  ---------------  ---------  ------------  ----------------------------------------
   1   1.31  R02            Spice Route      Mumbai     North Indian  Slow-cooked curries and tandoor bread...
   2   0.91  R05            Kolkata Kitchen  Kolkata    Bengali       Home-style Bengali cooking in a famil...
   3   0.57  R04            Brew & Bun       Mumbai     Cafe          A quiet cafe for coffee, buns and cak...
   4   0.11  R01            Dosa Corner      Bengaluru  South Indian  A busy breakfast room for dosas, idli...
   5   0.11  R03            Chaat Junction   Delhi      Street food   Fast, loud street food eaten standing...
(5 rows)
```

- `--table` takes the name of the table, or its identifier such as `raw.restaurants` when two tables share a name. By
  default every text column is searched except the ones named `id` or ending in `_id`, and `--column` names the columns
  instead (repeat it for more). `--id-column` says which column names a row. By default that is the one column of the
  primary key that the contract of the table declares, or else the first column.
- The rows are ranked with BM25, with the length of each text column counted by itself. Two engines do it. DuckDB's
  full-text search runs when its `fts` extension is installed, a version in the standard library runs when it is not,
  and the first line of the output says which one ran. `--engine stdlib` pins the standard library, and `--engine fts`
  fails when the extension is missing. **Nothing is ever downloaded.** To install the extension once, with a network,
  run `python -c "import duckdb; duckdb.sql('INSTALL fts')"`. On this example both engines give the same rows with the
  same scores. They can differ when they make different words of a text. The extension counts `tradition` and
  `traditional` as one word and the standard library counts two. A text beyond ASCII can differ too, because the
  standard library folds it with NFKD and `casefold`, which read the German sharp s as `ss` and a superscript two as a
  plain `2`, and drops every word of one letter, where the extension lowers the case, takes the accents off and drops
  only the one-letter words of ASCII. `--engine stdlib` gives the same ranking on every machine.
- Only the words are compared, and not what they mean. `calm` finds no row on this example, though the description of
  Brew & Bun calls it a quiet cafe, and `peaceful dinner` finds two restaurants for the word dinner alone. Write the
  descriptions in the words that people ask in. A word is a run of letters and digits, so a language that is written
  without spaces, such as Chinese, has one word for each run of text, and a row is found by the whole run and not by a
  part of it. In a script that writes its vowels as marks, such as Devanagari or Thai, the standard library cuts a word
  at each mark and drops the pieces of one letter. So it finds a row by a part of a Thai word, and little or nothing in
  Devanagari, where most pieces are of one letter, and the extension takes the marks off and keeps the word.
- The index is built in memory when a table is first searched. It is kept until the table gets a new snapshot, so rows
  that are added are found by the next search, and the 8 indexes used last are kept, one for each table with the id
  column, the columns and the engine that were searched. Nothing is written anywhere. A table of more than
  100,000 rows is refused, and the `max_rows` argument of `search` raises that if the memory is there.
- `--limit N` prints more or fewer than 10 rows, and `--json` prints every column of each row whole, where the table of
  text cuts a cell at 40 characters.

From Python the same search is one call, and the same code works on any table that has a few text columns.

```python
from local_data_platform.search import search

result = search("quiet vegetarian place for a family dinner", table="restaurants",
                config="ldp_demo/restaurant/config")
result.get().row["name"]  # "Spice Route", the best row
result.rank_of("R04")  # 3, where Brew & Bun is among the rows returned
result.matches  # 5, how many of the 6 restaurants say at least one of the words
```

There is no tool for this in [`ldp mcp`](#mcp-server-for-agents). An agent that needs rows writes SQL for the `query`
tool, and it finds the table with `search_catalog`.

### Define metrics

Revenue, orders and average ticket should mean one thing in every report, export and answer of an agent. A
`metrics.json` file next to the configs of the gold tables defines each number once, with what it means, who answers
for it and how a person reads it. The robot example has one, `examples/robot_episodes/configs/metrics.json`, and so has the
restaurant example, `examples/restaurant/config/metrics.json`, which defines `churn_rate` and `active_customers` on the
churn model of the warehouse demo.

```json
{
  "apiVersion": "ldp/v1", "kind": "Metrics", "identifier": "robot_fleet_metrics", "who": "fleet operations",
  "semantic_models": [{
    "name": "robot_daily", "table": "robots.gold_robot_daily",
    "time_dimension": {"column": "recorded_on", "grains": ["day", "week", "month", "quarter", "year"]},
    "dimensions": [{"name": "robot", "column": "robot_id"}],
    "measures": [{"name": "episode_sum", "agg": "sum", "expr": "episodes"},
                 {"name": "success_sum", "agg": "sum", "expr": "successes"}]}],
  "metrics": [
    {"name": "episodes", "type": "simple", "measure": "episode_sum",
     "description": "How many episodes the robots recorded."},
    {"name": "success_rate", "type": "ratio", "numerator": "success_sum", "denominator": "episode_sum",
     "format": "percent", "description": "The share of episodes that succeeded."}]
}
```

A semantic model names one gold table, its `time_dimension` (a date column and the grains that its numbers may be
reported at), its `dimensions` and its `measures`. A measure is an aggregate, `sum`, `count`, `count_distinct`, `avg`,
`min` or `max`, over a SQL expression of the columns of the table. A metric is `simple`, which is one measure, or a
`ratio`, which is one measure over another. It has a `description`, an `owner` (its own, or the `who` of the file) and
a `format` of `number`, `percent` or `currency`. The terms follow MetricFlow, so an exporter can follow later.
`ldp plan DIR` validates the file as `Metrics`, and `ldp schema --kind Metrics` prints its schema.

```bash
ldp metrics list examples/robot_episodes/data
ldp metrics query examples/robot_episodes/data episodes,success_rate,frame_drop_rate --by robot --grain week
```

```text
metric             description                                       owner                       format   table                    dimensions  grains
-----------------  ------------------------------------------------  --------------------------  -------  -----------------------  ----------  -------------------------------
episodes           How many episodes the robots recorded.            fleet operations            number   robots.gold_robot_daily  robot       day, week, month, quarter, year
success_rate       The share of episodes that succeeded.             fleet operations            percent  robots.gold_robot_daily  robot       day, week, month, quarter, year
frame_drop_rate    The share of frames that were dropped.            fleet operations            percent  robots.gold_robot_daily  robot       day, week, month, quarter, year
worst_skew_ms      The largest RGB to depth gap of any frame, in...  fleet operations            number   robots.gold_robot_daily  robot       day, week, month, quarter, year
active_robot_days  Days with a recording, added up over robots.      robot learning researchers  number   robots.gold_robot_daily  robot       day, week, month, quarter, year
(5 rows)

week        robot  episodes  success_rate  frame_drop_rate
----------  -----  --------  ------------  ---------------
2026-08-31  h01          12         83.3%             0.3%
2026-08-31  h02          12         75.0%             0.5%
2026-08-31  h03          12         83.3%             0.3%
2026-08-31  h04          12         91.7%             0.4%
2026-08-31  h05          12         41.7%             0.4%
2026-08-31  h06          12         66.7%             0.3%
2026-08-31  h07          12         75.0%             0.4%
2026-08-31  h08          12         66.7%             0.0%
(8 rows)
read release r1, cut 2026-10-20 08:34:32 UTC
```

`--filter dimension=value` keeps the rows of a dimension, `--from` and `--to` take days that are both included, and
`--sql` prints what would run, with the value of each parameter, and runs nothing.

```bash
ldp metrics query examples/robot_episodes/data success_rate --filter robot=h05 --grain month --from 2026-09-01 --sql
```

```text
SELECT
  CAST(date_trunc('month', "recorded_on") AS DATE) AS "month",
  sum(successes) / NULLIF(sum(episodes), 0) AS "success_rate"
FROM "robots"."gold_robot_daily"
WHERE "robot_id" = $1 AND "recorded_on" >= $2
GROUP BY 1
ORDER BY 1
-- $1 = "h05"
-- $2 = DATE '2026-09-01'
```

- **A ratio is a ratio of sums.** `success_rate` is the sum of the successes over the sum of the episodes of the group,
  and never the average of the daily rates, which is a different number when the days have different counts. A group
  with no episodes has no value and not infinity.
- **A value is never SQL.** A filter value, a date and every other value that a person gives is bound as a parameter of
  the type of its column, so `--filter robot="h05' OR '1'='1"` matches no robot. Names go into the SQL only after they
  were checked against the definitions, and an unknown metric, dimension or grain is refused with the valid names and the
  closest one.
- **A query reads one table.** Metrics of two semantic models are refused with the table of each, because that would need
  a join, which this version does not have.
- **`grains` is where the numbers are right.** A number that counts customers at the start of a month is wrong at any
  other grain, so its model allows only `month`, and another grain is refused. A query with no grain adds the whole
  period into one row, which is the same step as adding up years, so it needs `year` to be allowed. The churn of the
  restaurant example is such a number. After `make demo-warehouse`,
  `ldp metrics query ldp_demo/restaurant/config churn_rate,active_customers --grain month` prints it for every month,
  and the [recipe](docs/recipes.md) for monthly churn from an orders table shows the definition in SQL.
- **The format is for people.** `percent` shows `0.5` as `50.0%` and `currency` has two decimals, on a terminal. `--raw`
  shows what was computed, and `--out FILE`, `--json` and the Python function always give the values as computed.
  `--out` writes CSV, Parquet or JSONL by the ending of the name.
- **The tables are read as the current release holds them.** `--release r1` reads an older one and `--live` reads the
  tables as they are now, as `ldp query` does. The line under the table says which was read. A release pins the data and
  not the definitions, so an old release that is read with a definition that needs a column that it lacks fails with a
  message that says so.
- **The definitions are checked against the tables.** `ldp metrics validate DIR` checks that every table is a gold table
  that exists, that every dimension and the time column are columns, that the time column is a `DATE` or a `TIMESTAMP`,
  that each expression is one plain SQL expression that works on the table, and that every metric is a number. It lists
  every problem and exits with 1. `ldp gold build` runs the same check and cuts no release when metrics do not fit.
- **In code**, `local_data_platform.metrics.query(folder, "episodes,success_rate", by="robot", grain="week")` returns a
  `pyarrow.Table`, and `metrics.compile_for(...)` returns the SQL and its parameters without running anything.

`ldp mcp` has two more tools for the same numbers, `list_metrics` and `query_metric`, see
[MCP server for agents](#mcp-server-for-agents). The gold catalog shows the metrics of each table, in `ldp gold show`,
on the page of `ldp gold docs`, and in its search.

### Insights from a template

An insight is a question that a data scientist is asked first, written once as a SQL template and run on your own tables.
A dataset config says `metadata.insight` where it would say `metadata.source`. It names a template, the config of each
table that the template reads and a value for each parameter. `ldp run` makes an Iceberg table from it, and the template
brings the contract and the quality checks of that table, so the table is a gold table that is documented and checked
before anyone reads it.

```json
{
  "identifier": "monthly_activity",
  "who": "customer insights",
  "metadata": {
    "insight": {
      "template": "activity",
      "inputs": {"events": "../config/orders.json"},
      "params": {"entity": "customer_id", "time": "order_ts", "grain": "month"}
    },
    "target": {"name": "monthly_activity", "format": "ICEBERG",
               "catalog": {"identifier": "gold", "warehouse_path": "../warehouse"}}
  }
}
```

```bash
ldp insights list                                    # the templates, with the question that each answers
ldp insights show activity                           # the tables it reads, its parameters, its columns and its checks
ldp insights render insights/monthly_activity.json   # the SQL that ldp run gives to DuckDB, with nothing run
ldp run insights/monthly_activity.json
```

- **The `activity` template** counts the events and the active entities of each `day`, `week`, `month`, `quarter` or
  `year`. An entity is active in a period when it has `min_events` events or more in it, and `min_events` is 1 unless the
  config says more. The latest period of the data has `complete` false, because later events can still change it. A period
  with no event has no row, and an event with no time or no entity is left out. The table has the columns `period`,
  `events`, `active_entities` and `complete`, and it has to pass five checks before it is written.
- **The `churn` template** says for each period how many of the entities that were active in the period before were not
  active in this one. An entity is active as it is for `activity`, with `min_events` events or more in the period, and it
  churns in the first period in which it is not active after a period in which it was. The table has the columns
  `period`, `entities_at_start`, `churned`, `churn_rate` and `active_entities`, and it has to pass seven checks. The
  first period of the data has no row, because none comes before it, and neither has the latest, which later events can
  still change. A period in which nothing happened has a row, and `churn_rate` is empty when no entity was active in the
  period before. It is the rule of the `churn_by_month` model of the restaurant example, so its rows are the rows of
  the `churn_rate` metric for every month except the latest.
- **The `retention` template** follows the cohorts. The cohort of an entity is the first period in which it was active.
  The table has a row for each cohort and for each period from its own up to the one before the latest period of the
  data, with the columns `cohort`, `periods_since`, `cohort_size`, `active_entities` and `retention_rate`, and it has to
  pass seven checks. A period in which no entity of the cohort was active has a row with 0, so an entity that comes back
  later shows in the period it comes back. The latest period has no row.
- **The `churn_training` template** makes a training set for churn. It has a row for each period and each entity that was
  active in the period before it, and the period of a row is its point in time, the column `as_of`. The features
  `events_last_period`, `events_total`, `active_periods`, `periods_since_first` and `days_since_last_event` are worked
  out from the events before `as_of` and never from one on or after it, and the label `churned` is 1 when the entity was
  not active in the period that starts at `as_of`. The column `split` is `test` for `test_percent` out of every 100
  entities, which is 20 unless the config gives another number from 1 to 99, and `train` for the others. It comes from
  the md5 of the entity and of `seed`, which is `ldp` unless the config gives another text. So it is the same for every
  row of an entity, it does not change when events or entities are added, and no entity is in both splits. The table has
  to pass ten checks. It leaves out the first and the latest period as `churn` does, so a period has as many rows as
  `churn` has `entities_at_start` for it, and as many of them have `churned` 1 as `churn` has `churned`. A later run
  makes the table again from all the events, and [`ldp datasets pin`](#reproducible-datasets-and-robotics) keeps one
  version of it, for example the rows with `--filter "split = 'train'"`.
- **The `sessions` template** groups the events of each entity into sessions. A session is a run of events in which no
  two events that follow each other are more than `gap_minutes` apart, and `gap_minutes` is 30 unless the config gives
  another number from 1 to 525600. An event that comes after exactly `gap_minutes` is still in the session. `types`
  lists the kinds of event that count, and a config with no `types` counts every kind. An event counts once for each
  `event_id`, and an event with no id, no entity or no time is left out. A session belongs to the period in which it
  began, and a period in which none began has no row. The table has the columns `period`, `sessions`, `entities`,
  `events`, `avg_events`, `avg_minutes`, `median_minutes`, `single_event_sessions` and `complete`, and it has to pass ten
  checks. `complete` is false for the period of the latest event of the table, and for a period with a session that
  ended less than `gap_minutes` before that event, because a later event can still join it.
- **The `funnel` template** counts the sessions that reached each step of an ordered list of event kinds, for each
  period. The sessions are made from the events of the steps only. A session reaches the first step with its first event
  of that kind, and each later step with its first event of that kind at or after the event that reached the step before.
  A session with no event of the first step is not in the funnel, and the `sessions` of a step are the sessions that
  reached it or went further. `steps` is a list of 2 to 20 kinds of event, for example
  `"steps": ["app_open", "menu_view", "order_placed"]`. The table has a row for each period and each step, with the
  columns `period`, `step`, `step_name`, `sessions`, `entities`, `from_previous`, `from_first` and `complete`, and it has
  to pass eight checks. `from_previous` is 1 for the first step, and empty when no session reached the step before.
  `complete` is as it is for `sessions`.
- **The `reply_rate` template** says how many messages were answered. A message is sent at its first event of the
  `message_type` kind, and it is answered by the first event of the `reply_type` kind that has the same message id and
  comes at the same time or at most `within_minutes` after, which is 1440 unless the config gives another number from 1
  to 525600. `reply_type` has to be another kind than `message_type`, and a config that gives the same kind for both is
  refused. The table has a row for each period in which a message was sent, with the columns `period`, `messages`,
  `replied`, `reply_rate`, `median_minutes_to_reply` and `complete`, and it has to pass seven checks. `complete` is false
  for the period of the latest event, and for a period with a message whose time to reply had not run out at that event.
- **The restaurant example** has six configs in `examples/restaurant/insights`. The `churn`, `retention` and
  `churn_training` configs read the orders, and the `sessions`, `funnel` and `reply_rate` configs read the app events.
  Its README runs [the first two](examples/restaurant/README.md#the-churn-and-the-cohorts-as-insights),
  [the training set](examples/restaurant/README.md#the-churn-training-set-as-an-insight) and
  [the other three](examples/restaurant/README.md#the-sessions-the-funnel-and-the-replies-as-insights).
- **A notebook goes from the tables to a first model.** `examples/restaurant/notebooks/churn.py` is a marimo notebook
  that opens the work folder of the restaurant example with `open_lake`, shows the churn and the cohorts, loads the pinned
  `churn_train@v1` and `churn_test@v1` with `datasets.load`, and scores a rule that is written in SQL and, when
  scikit-learn is installed, a logistic regression, both on the test split. It needs the `notebook` extra and no other.
  `make notebook` opens it in the marimo editor, `python examples/restaurant/notebooks/churn.py --workdir DIR` runs it
  headless, prints the scores and exits with 0, and `make notebook-ipynb` writes a Jupyter copy. It only reads, so it
  writes nothing in the work folder. See [the churn notebook](examples/restaurant/README.md#the-churn-notebook).
- **A value is never pasted into the SQL.** A parameter has a kind. A column is written as a quoted identifier, a choice
  and a string as string literals, a list of strings as a list of string literals, and a number or a flag from its own
  value after it was checked, so no value can end the query that it is in. `ldp plan` and `ldp run` name a value that
  does not fit, with its path in the config, before any table is read.
- **The config can add to the contract.** `metadata.docs` replaces the description, the owner and the grain of the
  template and adds columns and tags, and `metadata.quality` adds checks to those of the template. A failing check holds
  the run back and exits with 3, as it does for every table. An insight is a function of the whole of its input, so a
  target that has no `write_mode` overwrites its table, and a `write_mode` that the config does say is kept, though
  `ldp plan` notes that `append` adds the rows of the insight again on every run.
- **It is an ordinary pipeline.** An insight runs through the `DUCKDB` source with `inputs`, so
  [`ldp gold build`](#build-the-gold-tables) builds it after the tables it reads, and `ldp plan`, `ldp query`, a
  workflow, the monitors and `ldp status` need no change. Its spec hash covers the template, the SQL that the parameters
  make and the checks, so a changed template is a changed pipeline. An insight that reads a table that is not there yet
  says which pipeline to run first.
- **In code**, `local_data_platform.insights.register_template(Template(...))` adds a template of your own,
  `get_template("activity")` returns one, and `Config.from_json(path).source["sql"]` is the SQL of an insight config.

### Define a report

A report file, with `"kind": "Report"`, names the tables a report reads, the queries it runs and the blocks it shows, so
that a report is reviewed, versioned and checked like any other `ldp` file. It sits next to the configs, or in a folder of
its own.

```json
{
  "apiVersion": "ldp/v1", "kind": "Report", "identifier": "daily_sales", "who": "owner@example.com",
  "what": "Orders and revenue of one day",
  "metadata": {
    "timezone": "Asia/Kolkata",
    "tables": {"config": ["../config"], "allow": ["gold.*"]},
    "queries": {
      "by_city": {"sql": "SELECT city, sum(revenue) AS revenue FROM gold_sales WHERE order_date >= $window_start AND order_date < $window_end GROUP BY 1 ORDER BY 2 DESC"},
      "top_dishes": {"sql_file": "queries.sql"}
    },
    "parameters": {"top_n": {"type": "integer", "default": 5}},
    "blocks": [
      {"type": "kpi", "metric": "revenue", "grain": "day", "format": "currency:INR"},
      {"type": "bar", "title": "Revenue by city", "query": "by_city", "x": "city", "y": "revenue"},
      {"type": "table", "query": "top_dishes", "max_rows": 10}
    ]
  }
}
```

- **Tables.** `tables` takes what `ldp mcp` takes, which is `config` files or folders, `catalog` spec files and `allow`
  patterns, with paths relative to the report file. They are found as `ldp mcp` finds them, so a gold table is found
  however it was built. The metrics files of the `config` folders define the metrics that a block may name. Without
  DuckDB's iceberg extension a table is loaded into memory when the report starts, so let `allow` name only the tables
  that the report needs.
- **Queries.** A query is inline `sql`, or a `sql_file` that has a `-- name: <name>` line for it, as
  `examples/robot_episodes/queries.sql` does. Each is one read-only `SELECT` or `WITH`. It goes through the statement
  guard of `ldp mcp` and runs in the same locked-down DuckDB, so `COPY`, `ATTACH`, `SET` and files outside the tables are
  refused. A query returns at most `row_cap` rows (10,000 by default) and runs for at most `timeout_s` seconds (30).
- **Parameters.** A query uses `$window_start` and `$window_end`, and the `parameters` that the report declares, each with a
  `type` of `string`, `integer`, `number`, `boolean` or `date` and a `default`. `--param NAME=VALUE` changes one. DuckDB binds
  every value, and none is pasted into the SQL. A query that uses `?`, `$1` or a name that the report does not declare is a
  problem.
- **The window and the time zone.** `--window` is read as `ldp run` reads it. `START/END` with dates is UTC, and
  `yesterday`, `last-week` and `last-month` count their days in the `timezone` of the report, which is UTC by default. A query sees the
  window as two wall-clock times of that zone, and its session time zone is that zone, so a range from `$window_start` up
  to `$window_end` cuts a day at the same moment in a `DATE`, a `TIMESTAMP` and a `TIMESTAMPTZ` column, whatever the time
  zone of the machine. Write an offset, as in `2026-07-31T00:00:00+05:30/2026-08-01T00:00:00+05:30`, to name a day of
  another zone.
- **The release.** Each table is read as the current gold release holds it, so a report agrees with `ldp metrics query` and
  with the exports of the gold layer. `--release r1` reads an older release and `--live` reads the tables as they are now. A
  table that no release holds is read as it is, and `ldp report check` says which version of each table it read.
- **Blocks.** A `kpi`, `bar` or `line` shows a query, with the columns to use (`value` for a `kpi`, and `x`, `y` and
  `series` for the others), or computes a `metric` of the metrics files, with a `grain`, `by` dimensions and `filters`. A `table` shows a query with its `columns`,
  `formats` and `max_rows`, and a `text` has paragraphs with `{query.column}` placeholders. A number `format` is `integer`,
  `number:N`, `percent:N` or `currency:CODE`. A metric block reads the days that the window touches, in the time zone of the
  report. A `bar` or a `line` may set `max_points`, the rows of its query that it draws. A `bar` of a metric names one
  dimension for its bars and may name a second that splits them into series, and a `line`, or a `bar` of periods, names at
  most one, which splits it into series.
- **Checked.** `ldp report check REPORT` validates the file, finds the tables, and runs every query and every metric block
  once. It prints the rows, the columns and the milliseconds of each, and the version of each table that was read. It lists
  every problem with the JSON path of what is wrong and exits with 1, and with 0 when all pass. Give it a folder to check
  every report in it. `ldp plan` validates a report file without a table, `ldp schema --kind Report` prints its JSON Schema,
  and `ldp mcp --config` leaves report files alone.
- **Built.** `ldp report build REPORT --window W --out PATH` runs the report as `check` does and writes it. The default is
  one HTML page on the page shell of `ldp gold docs`, so it loads nothing, opens from a folder, reads in the light and the
  dark theme, fits the width of a phone and escapes every value. A `kpi` is a tile with its change from the column it
  compares with, or from the period before. A `bar` and a `line` are drawn by `ldp` as inline SVG with a title for a screen
  reader, at most eight series, and a table under the chart that repeats every value. A `table` is a table and a `text` is
  paragraphs. A number is written by the same `format` in a tile, on the axis of a chart and in a table. A chart draws the
  first `max_points` rows of its query (500 by default) and a table shows the first `max_rows`, and each says how many rows
  it left out. The footer lists each table that the report read with its release and snapshot, and the window, the time
  zone and the time of the build. `--format md` writes the same blocks as Markdown, with each chart as a table, and
  `--format json` writes the rows of every query and what each block shows, for a program or an agent. `--out` is a path, a
  `file://`, `s3://` or `gs://` address, or `-` for standard output. The file is written whole or not at all. A report with
  a problem writes nothing and leaves the file that was there. Two builds over the same snapshots are the same bytes, except
  for the line that has the time of the build.
- **Recorded.** With `metadata.observability`, a build emits `run.started`, `report.rendered` and `run.finished` to its
  sinks, and `run.failed` when it fails. The events say the format, where the file went, its size, the window, and the
  release and snapshot of each table. They have no row of data. `ldp runs REPORT` lists the builds with the window and the
  file of each, see [Run events](docs/observability.md).
- **Health.** Every report has a data health panel with one row for each table that its queries read. The row is the row
  of `ldp status` for the pipeline that writes the table, found in the config folders of the report, so the panel says
  what the platform says about that pipeline. It shows the last run, its status, the rows that it wrote, when it finished,
  the checks that passed out of the checks that ran with the names of the ones that failed, and what the freshness monitor
  of the SLA says. A table that has no run data says so, and so does a table that no config of the report writes. The
  panel writes moments and verdicts and no ages, so two builds over the same snapshots are still the same text except for
  the time of the build. It describes the table as it is when the report is built, and the footer names the snapshot that
  the queries read.
- **The freshness gate.** `metadata.freshness` takes `max_age_hours` and `on_stale`, which is `warn` or `block`. A table is
  stale when its last run ended `failed`, `upstream_failed` or `blocked_quality`, when its news is older than
  `max_age_hours`, or, with no `max_age_hours`, when the freshness monitor of its SLA says `warn` or `error`. The news of
  a table is the start of its last successful run, and the time of its last commit, which `ldp status` reads from the
  metadata of Iceberg, when it has no run data. Freshness is not worked out a second way. A table whose health cannot be
  read is stale too. With `warn` a banner above the report names the stale tables and the build goes on. With `block`
  nothing is written, the build emits `report.held`, and `ldp report build` exits with 3, the status of a data gate in
  every `ldp` command, so a scheduler does not retry it. A report with no `metadata.freshness` has the panel and no gate.
- **A site.** `ldp report build FOLDER --window W --out SITE` builds every report file of a folder. A report is written to
  `SITE/<identifier>/<window start>.html` and to `SITE/<identifier>/latest.html`, which is the same page, and
  `SITE/index.html` has a card for each report with its title, what it is for, its window, when it was built and a badge
  for its data. The badge is `fresh` when the report has `metadata.freshness` and no table is stale, `stale` when one is,
  `not checked` when the report has no `metadata.freshness`, `held` when the gate held it back and `failed` when it could
  not be built. Every link is relative, so the folder opens from a file, a shared drive, a bucket or any static host, and
  each page has an `All reports` link back to the index. The window start is the date in the time zone of the report when
  the window starts at midnight there, such as `2026-07-31`, and the date with the time when it does not, such as
  `2026-07-31T0530`. A report with no window is named for the day of the build. A report that fails or is held back is a
  card that says why, and the others still build. The exit status is 1 when any report failed and 3 when the only problem
  is a held report. The pages of an earlier build stay in the folder and the index does not link them, and nothing is
  ever deleted. `--param` goes to every report, as it does for `ldp report check`. The identifier of a report is the name
  of its folder, so it has to be a safe name of letters, digits, `.`, `_` and `-`, and two reports cannot share one.
- **Sent.** `metadata.delivery` names the destinations of a report, and `ldp report send REPORT --window W` runs the report
  and sends it to each. A `slack` destination (`webhook_env`) gets a message with Block Kit blocks, which has the title, the
  window, each key figure with its change, the first table as fixed width text, the data health, and a link to the page when a
  `file` destination has a `public_url`. Each section is under the 3000 characters that Slack allows and the message says when
  rows or key figures were left out. What the report says is escaped, so a value such as `<!channel>` is shown and pings
  nobody. A `webhook` destination (`url_env`, and `headers_env` for a JSON object of headers) gets the JSON of
  `ldp report build --format json` with `Content-Type: application/json`. A `file` destination (`path`, `public_url`) gets the
  page, written whole to a path, which is relative to the folder of the report file, or to a `file://`, `s3://` or `gs://`
  address, and it replaces the page that was there. The files are delivered first, so that the link is to a page that is
  there. Every send goes through the notifier of the alerts, so a post that gets HTTP 429 or a 5xx
  answer is sent again up to `retries` times (3 by default, from 0 to 10) after a wait of 1, 2 and 4 seconds, or the
  `Retry-After` of the answer when it asks for no more than 60 seconds. Any other answer is final, and a Slack error such as
  `invalid_payload` fails at once with the word that Slack gave. The address of a `slack` or `webhook` destination is only
  in its environment variable, and it is in no log, event, error or `--dry-run` output. It has to be `https://`, and plain
  `http://` is taken for 127.0.0.1 and localhost only. A delivery has an idempotency key, the hash of the report, the window
  and the name of the destination. Before anything runs, the `report.delivered` events in the sinks of the report are read,
  and a destination that has one for the key is skipped with a `report.skipped_duplicate` event and a line that says when
  it was delivered. A send in which every destination is skipped does not run the report. `--force` sends again and records
  a new event, and `--dry-run` prints what each destination would get, with the name of its environment variable and
  whether that is set, and sends and records nothing. A report with no sink in `metadata.observability` cannot remember
  a delivery, so it is sent again each time and the log says so. A send needs `--window`, because the window is part of the
  key. When `metadata.freshness` has `on_stale` `block` and a table is stale, nothing is sent, the send emits `report.held`,
  and `ldp report send` exits with 3. `metadata.after` lists pipelines of the config folders of the report. Before any
  query runs, a send asks, for each one, whether a run of it for the window published, or found the window already
  published, in the run events of the pipeline, where `ldp status` reads them. A pipeline that has no such run holds the send
  back in the same way, with a `report.held` event that names each pipeline and why, and exit status 3, and the window has
  no delivery, so the next send or tick asks again. A run counts only when its window is the window of the report to the
  instant, and a run with no window does not. A destination that was delivered is never held, a dry run and `--force` are
  held too, and `ldp report build` does not wait. It exits with 1 when a destination did not get the report, and the others were sent
  as usual, so a second run sends only to the destination that failed. A send is one run, with `run.started`, a
  `report.delivered` for each destination, a `run.failed` for each one that failed, and `run.finished`, and `ldp runs
  REPORT` lists it. It is the reporting half of the Google Sheets request, and
  [a sheet that stays in sync](#a-google-sheet-as-a-source) is the other half.

A `title` is what the report is called, and the identifier by default. `delivery` is what `ldp report send` sends to, and
`after` lists the pipelines that a send waits for, see [Send a report on a schedule](#send-a-report-on-a-schedule). A
`delivery` entry names the environment variable that holds an address (`webhook_env`, `url_env`), and an address or a
token written into the file is refused.

### Send a report on a schedule

A `report` task builds a report for the window of a workflow run and sends it, as `ldp report send` does. A workflow with
one report task and a `schedule` is a report on its own schedule, and `ldp schedule tick` runs it like any other workflow.
This one sends the sales of yesterday to Slack at eight in the morning, Kolkata time.

```json
{
  "apiVersion": "ldp/v1",
  "kind": "Workflow",
  "identifier": "daily_sales_report",
  "metadata": {"schedule": "0 8 * * *", "window": {"size": "day", "timezone": "Asia/Kolkata"}},
  "tasks": [{"id": "daily", "report": {"spec": "reports/daily_sales.json", "send": true}}]
}
```

A report task can also come after the tasks that load its tables, so that the report goes out when the night is built.

```json
{"id": "daily", "depends_on": ["gold"], "report": {"spec": "reports/daily_sales.json", "send": true}}
```

- `spec` is the report file, relative to the workflow file. `send` is false unless it says true, and a task that does not
  send builds the report, which runs its queries and applies its freshness gate, and writes and sends nothing, as a
  `maintain` task is a dry run unless `apply` is true.
- The report is run for the window of the workflow run. A report counts its days in its own time zone, so give the workflow
  the same `metadata.window.timezone`, and `ldp workflow plan` says when the two differ. It also says when the report
  reads a table that a task writes and no `depends_on` orders them.
- A delivery is made once for each window and destination. A tick that finds the window done sends nothing, and the same
  window run again sends nothing, because of the idempotency key of each delivery. A replace does not send the report
  again, and `ldp report send --force` does.
- A report that is held back, by its freshness gate or because a pipeline of `metadata.after` has not published the window,
  is a task that ended `blocked_quality`, so the workflow exits with 3. The window has no delivery and is not done, so the
  next tick runs it again as the next attempt of the same run, and the report goes out as soon as the data is ready.
- A destination that did not get the report fails the task, and the workflow exits with 1. The others got it, so the next
  tick sends to the destination that failed and to no other.
- A report whose workflow does not load its own tables lists the pipelines that do in `metadata.after`, so that the send
  waits for each of them to publish the window.
- `ldp backfill` and a workflow with `metadata.catchup` true run the report task for every window that they run, so each
  of those windows is sent once, and running the backfill again sends nothing.
- A report file has no `schedule` of its own. A `metadata.schedule` in a report is refused, and the message says to use a
  workflow of one report task.

A machine that does not use `ldp schedule` calls the command itself. This crontab line sends yesterday's report at eight in
the morning, and the report is delivered once, however many times the line runs.

```bash
0 8 * * * /path/to/.venv/bin/ldp report send /path/to/reports/daily_sales.json --window yesterday
```

`yesterday`, `last-week` and `last-month` count their days in the time zone of the report. A day that was missed is caught
up by running the command with the window of that day, such as `--window 2026-07-31/2026-08-01`, and a repeated run sends
nothing. A report that is held back exits with 3, so a wrapper can run it again later.

### A local dashboard

`ldp dashboard` serves a web page on your own machine, so that you can click through the lakehouse and ask it a question
without writing Python. It needs the `notebook` extra, which installs marimo and Altair.

```bash
pip install "local-data-platform[notebook]"
ldp dashboard --config ldp_demo/rides.json --reports ldp_demo/reports
```

The Tables page lists the tables with their schema, their first rows and their snapshots. The SQL page runs one query and
shows the result as a table and as a quick chart. The Reports page builds a report of `--reports` for a window, as
`ldp report build` does, and can write its HTML page. The Health page shows the rows of `ldp status`. It listens on 127.0.0.1
only, every query goes through the tools of `ldp mcp` so that the statement guard, the row cap, the timeout and the audit
apply, and the audit records start with `dashboard.`. `--edit` opens the notebook in the marimo editor. The
[guide](docs/dashboard.md) has the options, what each page shows and what the dashboard can and cannot do.

### Ask a question

`ldp ask` answers a question about your tables in words. A model reads the tables through the read-only tools of
[`ldp mcp`](#mcp-server-for-agents), writes SQL, and corrects the SQL when DuckDB refuses it. Then `ldp` runs the SQL of
the answer itself, through the same tools, and prints that SQL, the rows of that run and the answer. The rows are what
the SQL gave, and not numbers that the model typed into its answer. `ldp` checks that the SQL ran and that it read a
table of the lake. It does not check that the SQL is the right one, and SQL can hold a value that the model wrote into
it, so read the SQL before you rely on a number. The command needs the `llm` extra and credentials for the Anthropic
API, which are the `ANTHROPIC_API_KEY` environment variable, or `ANTHROPIC_AUTH_TOKEN`, or the browser sign-in of
`ant auth login`. Without them it says how to get them and exits with 1, before it reads a table. On the restaurant
example, after `make demo-gold`, a question is one command, and its words need no quotes unless a word holds a
character that your shell reads, such as `?` or an apostrophe.

```bash
pip install "local-data-platform[llm]"
ldp ask --config ldp_demo/restaurant/config which city had the most revenue last month
```

It prints the SQL, the rows, the answer, which version of each table it read and the tokens that the run used, and a
last line with the path of the transcript. The run below was replayed from a file of responses that was written by
hand, over the small `gold.gold_orders` table that the tests use, and the page leaves out the line of the transcript,
whose path is the one of the machine that ran it. It shows the layout of the output and says nothing about how well a
model answers.

```text
SQL
  SELECT city, sum(revenue) AS revenue FROM gold.gold_orders GROUP BY city ORDER BY city

city   revenue
-----  -------
Delhi   420.00
Pune    920.00
(2 rows)

Answer
  Pune took the most, 920.00, and Delhi took 420.00.

Read
  gold.gold_orders: release r1, cut 2026-12-18 18:49:01 UTC (snapshot 3561783905276316014)

Replayed from tests/data/ask/answer_first_try.json, so no model was asked. 4 turns, 0 failed queries, 3920 tokens in, 470 out, 7100 read from the cache.
```

- The model has `search_catalog`, `list_tables`, `describe_table`, `sample_rows`, `query`, `list_metrics` and
  `query_metric`, which are 7 of the 10 tools of `ldp mcp`, and all 10 only read. `profile_table` is left out because
  its answer is made of values of the table, and `table_history` and `get_dataset` because no question needs them. Each
  call that runs is made by the code that serves an MCP client, so the statement guard, the DuckDB sandbox, the
  allowlist, the row cap, the timeout and the audit apply as they do for `ldp mcp`. The audit records start with
  `ask.`, and the run that `ldp` makes of the answer starts with `ask.rerun.`. A call to a tool that was not offered is
  answered by the loop with an error and is not run or audited. No tool of the model changes a table, and a request to
  change data is refused by the guard and reported, and the table keeps the snapshot it had. A run does append its
  audit records to the file and to the `_ldp.audit` table that `ldp mcp` writes, so it writes to the warehouse, and
  `--no-iceberg-audit` leaves the table alone. `--config` and `--catalog` can be repeated, and the tables of all of them
  are in one sandbox.
- A run serves the tables of the gold and silver layers and the tables that have no layer, and a bronze table only
  when `--layers` names it, such as `--layers gold,silver,bronze`. A table that has no layer is kept because nothing
  says that it is raw. `--layer silver` serves the tables of that one layer and no other, and `--layer` and `--layers`
  are not given together. The layers can be named in any order, and the pack lists them gold first, so the same layers
  give the same pack. `--allow` narrows the tables as it does for `ldp mcp`. The layer of a table is the one its
  config declares, else its own `ldp.layer`, else its namespace when that is called `bronze`, `silver` or `gold`, else
  the start of its name, `bronze_`, `silver_` or `gold_`.
- **The context pack** is the first block of the first message, so the model starts from what the tables say about
  themselves and does not have to find them. It is one line of JSON for each table that the run serves, the gold tables
  first, then silver, bronze and the tables with no layer, and by name inside a layer. A line has the table and its
  layer, its description, owner, grain and primary key, each column with its type and its description, the metrics
  whose semantic model is over the table, the tables it can be joined to, the values that its columns accept and the
  latest quality verdict. They are read from the keys that `ldp run` and `ldp gold sync` write into the table, which
  are the property `comment`, then `ldp.owner`, `ldp.layer`, `ldp.grain` and `ldp.primary-key` and the doc of each
  column, and from the metrics files, and no other property is read and no row. A table that carries no contract is
  described by its config instead, with the `what` as its description, the `who` as its owner and the `where`, `when`
  and `how` as they are, with every path taken out, and by the names of its quality checks. Three parts are not written
  by any contract. The join keys are worked out, and nothing declares them. A table can be joined to another when it
  has every column of the primary key of the other, with the same names and types, and its own key is not that key. The
  accepted values are the ones that the `accepted_values` checks of the config of the table declare, and a column that
  has more than 25 gives how many it accepts and not which. When two checks cover one column, the first one gives the
  values. The quality verdict is the latest one, as `describe_table` reports it, cut to whether it passed, the names of
  the checks that failed, their column and how many rows each failed on. The text and the metrics of a check are left
  out, because they can hold numbers that were computed from the rows, such as the largest value of a column. A
  verdict that only the snapshot carries is its status.
- The pack does not depend on the question and holds no timestamp, age or run id, so two packs built with no commit
  between them are the same bytes, as long as the configs, the metrics files and the latest quality verdicts are the
  same too. When each table was last committed, and the release that was read, change from run to run, so they go
  after the question, between `<data_freshness>` tags, and not in the pack. `--context-tokens N` caps the pack, 20000
  by default. The size is an estimate, the bytes of the text in UTF-8 over 3 rounded up, which I did not compare with
  the count of a real tokenizer. When the next table does not fit, it and every table below it are left out, a table
  is in whole or not at all, and the header line of the pack says how many were left out. The model finds those with
  `search_catalog` and `list_tables`, and the output says how many there were. `--context-tokens 0` sends no pack.
- The model is told to prefer a metric that a `metrics.json` defines to SQL that it writes, so a question about the
  churn rate should be answered by `query_metric` with the definition of `churn_rate`, and not by a formula that the
  model makes up. A test runs a response file that I wrote by hand, in which the model answers through `query_metric`,
  and what a real model does with the instruction has not been tried. `ldp` runs the metric query and prints it with
  the SQL that it compiled to.
  By default that SQL names a view that exists only inside the run, such as
  `"__ldp_pinned"."gold.gold_orders@1242187400394853951"`, which is the table at the snapshot of the `Read` line, so it
  does not run in another session as it stands. With `--live` it names the table.
- Each table is read at the snapshot of its current release, as `ldp report` and `ldp metrics query` read it, so an
  answer reads the same version of the data as the reports. A table that no release holds is read as it is, and `--live`
  reads every table as it is now. The `Read` lines say which release and snapshot each table was read at. The release is
  the one that was current when the run started, so a release that is cut while it runs does not change what it reads.
  This holds for a table that the SQL names. When DuckDB's iceberg extension is in use, the statement guard lets a query
  call `iceberg_scan` on the files of a table that is served, and that reads the table as it is now. A query that names
  no table is not confirmed, whether it holds only constants or calls `iceberg_scan`, but one that mixes the two is read
  at the release for the table it names and as it is now for the rest. DuckDB reads a name in any case, so
  `GOLD.GOLD_ORDERS` is the table, and a CTE that has the name of a table and holds constants is not.
- A query that fails goes back to the model with DuckDB's hint, and the model tries again. A run stops when
  `--max-attempts` queries have failed, 4 by default, or `--max-steps` turns of the model have been used, 10 by default.
  It prints the last error, or says that no query had failed when the turns ran out first, and exits with 1. A
  statement that the guard refuses counts as a failed query.
- The model ends with a structured reply, which has the SQL, the answer, the tables and metrics it used and what it
  assumed. The exit status is 0 only for an answer that `ldp` confirmed, which means that `ldp` ran the SQL, or the
  metric query, itself and that the SQL read a table of the lake. A question that the tables cannot answer prints what
  is missing and exits with 1, and so do a refusal of the model, a reply that was cut at the token limit, a SQL that
  does not run when `ldp` runs it, an answer that no query backs and an answer whose SQL names no table of the lake,
  such as `SELECT 4`. A query that holds a value beside a table, such as
  `SELECT 'Delhi' AS city, 99999 AS revenue FROM gold.gold_orders`, passes that check and prints that value, which is
  why the SQL is printed above the rows. An answer needs a query over the tables, so a question that a table's
  description answers, such as which table holds the orders, is better put to [`ldp search`](#find-a-table).
- **What goes to the Anthropic API** is the question, the definitions of the tools, what each table says about itself,
  what the metrics say about themselves, the SQL that the model writes and, unless `--no-rows` is given, what the tools
  return from the tables. The context pack sends what the tables say about themselves up front, for every table that the
  run serves and fits in `--context-tokens`, and not only for the tables that the model asks about, so `--allow`,
  `--layers` and `--context-tokens 0` are what keep a table out of it. What a table says about itself is what
  `describe_table` returns, which is its name,
  description, owner, grain and layer, its columns with their descriptions, its partitioning and sort order, the number
  of its rows and snapshots, its recent snapshots, its properties with the value of a name that looks like a secret
  replaced, its freshness and SLA, the status of its latest run, its quality checks, and its table id and format
  version. What a metric says about itself is what `list_metrics` returns, which is its name, description, owner, the
  table and measure behind it, its dimensions and grains and the name of the file that defines it, and that goes with
  `--no-rows` too. What the tools return from the tables is sampled rows, query results
  and the messages of DuckDB errors and quality checks, which can quote a value. The paths of your config files and of
  the warehouse are left out of what `list_tables`, `search_catalog` and `describe_table` return, a table that is not
  built yet included, and so is the file that a table could not be read from, in the `error` or the `reason` of a
  result. In the message of a call that failed, a word with a slash in it is replaced by `<path>`, unless the model
  wrote that word itself in the arguments of the call, where a slash is often a division. A query can still ask for a
  path, for example from `duckdb_views()` when the iceberg extension is in use, and what it gets back is a result like
  any other. An error that DuckDB writes while a query runs is sent unless `--no-rows` is given, and it can quote a
  value. Think before you point it at a table that holds personal data.
- `--no-rows` sends no cell value. `sample_rows` is not offered, `query` and `query_metric` tell the model how many
  rows came back and the type of each column and no row, an error that can quote a value is replaced by its class, the
  context pack leaves out the values that the checks of a column accept, because a list of them is a list of values of
  the table, and `describe_table` is cut to the name of the table, how it is served, its contract, its schema, its
  partitioning and its row count. The model cannot see how a value is spelled, so it can need more attempts. `ldp`
  still prints the rows of its own run.
- Each run that gets as far as asking the model writes a transcript to `<warehouse>/.ldp/ask/`, where the warehouse is
  the first local one of the catalogs that it reads, or the working folder when none is local, and the last line of
  the output is its path. It holds the question, the model, the effort, every query that the model tried and its
  status, the tokens with the cache reads, the SQL of the answer and the model that served it, which tables the
  context pack held and left out with its estimated size and a digest of its text, and every call that ran is in the
  audit file. A transcript holds no result row, but the message of a failed query and the answer can quote a value, so
  keep it as private as the tables.
- `--model` is `claude-opus-5-5` and `--effort` is `medium` by default. A model has to support effort, strict tool use
  and structured outputs. The request asks for the fallback of the API (`fallbacks: "default"` with the beta
  `server-side-fallback-2026-07-01`), so a model that declines a request can be replaced for it, and the output says when
  a substitute served the answer. Each turn sends the whole history, so the request asks for prompt caching, and the
  output counts the tokens that were read from the cache. The context pack has a cache marker of its own, after the
  tools and the system prompt, so that a second question over an unchanged lake can read the start of its request from
  the cache. I checked that in the shape of the request. No model was called while this was built, so no run has
  reported cache reads for it, and a prompt that is shorter than the least that the model caches is not cached.
- `--record FILE` saves the responses of the model as a cassette, and `--replay FILE` answers from one with no key, no
  network and no `anthropic` package, while the tools still run on your tables. A question and its answer can be kept as
  a test that way. A cassette holds no request and no result of a tool, but what the model wrote can quote a value.
- `--json` prints one document with the status, the answer, the SQL, the columns and rows of the run of `ldp`, every
  attempt, the tokens and which tables the context pack held and left out.

From Python it is one call, and the result has the same fields.

```python
from local_data_platform.ask import ask

result = ask("which city had the most revenue last month", configs=["ldp_demo/restaurant/config"])
result.ok       # True only for an answer that ldp confirmed, as above
result.answer   # the words of the answer
result.sql      # the SQL that ldp ran, and result.rows are the rows of that run
result.status   # "answered", "cannot_answer", "refused", "attempts_exhausted", "steps_exhausted", ...
```

### Open the gold tables in a spreadsheet or a BI tool

A person who works in a spreadsheet or a desktop SQL tool should be able to use a gold table without Python, Iceberg or an
engineer. `ldp gold export` writes one table as a file, and `ldp gold duckdb` writes the whole gold layer as one DuckDB file.
Both read the gold layer as every reader does, so by default it is the current release, `--release r1` reads an older one
and `--live` reads the tables as they are now.

```bash
ldp gold export examples/robot_episodes/data gold_robot_daily daily.csv
ldp gold export examples/robot_episodes/data gold_robot_daily daily.xlsx
```

```text
wrote daily.csv, 16 rows of robots.gold_robot_daily, read from release r1, cut 2026-10-23 11:26:36 UTC, snapshot 1317331787740633770
wrote daily.xlsx, 16 rows of robots.gold_robot_daily, read from release r1, cut 2026-10-23 11:26:36 UTC, snapshot 1317331787740633770
```

The format comes from the end of the name, or from `--format`.

- **CSV, Parquet and JSONL.** The three are written by `datasets.write_rows`, the same function as `ldp datasets export`,
  which has `--format csv` too. A CSV has a header and a line for each row. A list, a struct or a map is written as JSON text,
  bytes as hexadecimal and a number that is not finite as no value. A Parquet file has the table, release and snapshot in its
  metadata, under `ldp.gold`. A name that starts with `s3://` or `gs://` is written there.
- **Excel.** The file needs the `excel` extra, `pip install "local-data-platform[excel]"`, and says which if it is missing.
  The first sheet has the rows, with a bold header that stays in view and a filter. The second sheet is called `about` and
  has the description, owner, grain and key of the table, its release, snapshot id and build time, its rows, and every
  column with a word for its type and its description. A text is always a text and never a formula, even when it starts
  with `=`. A time with a zone is written in UTC, because a sheet has no zones. An integer beyond 2^53 is written as text,
  because a sheet would round it. A table with more than 1,048,575 rows does not fit a sheet, with its header row, and is
  refused before it is read, with a hint to use CSV. A table with more than 16,384 columns and a value of more than 32,767
  characters are refused too, with the same hint, when the file is written, and no file is left.
- **A CSV and a formula.** Excel runs a CSV value that starts with `=`, `+`, `-` or `@` as a formula when a person opens
  the file. LDP writes the values as they are, so use Excel for text that people typed and that you do not trust.
- **A table that the release does not hold.** When the current release was cut before the table existed, the table is read
  as it is, and the line says why. `--release r1` for a table that r1 does not hold is refused.

```bash
ldp gold duckdb examples/robot_episodes/data --out gold.duckdb
```

```text
wrote gold.duckdb, 2 tables and 5 metrics, from release r1, cut 2026-10-23 11:26:36 UTC, 1292.0 KB
```

The file has a copy of every gold table of the release, in the `main` schema under its own name, so `SELECT * FROM
gold_robot_daily` works. It has no schema called `gold`, because DuckDB names a file's database after the file, and
`gold.daily_sales` in a file called `gold.duckdb` would be ambiguous. Three more things are in it.

- **Comments.** `COMMENT ON TABLE` has the description of each table and `COMMENT ON COLUMN` the description of each column,
  from the contract, so a tool that shows comments shows what the data means.
- **`_catalog`.** One row for each table with `table_name`, `description`, `owner`, `grain`, `release`, `snapshot_id` and
  `built_at`, which is when that snapshot was written, in UTC.
- **`_metrics`.** One row for each metric of `metrics.json` with its `metric`, `description`, `owner`, `type`, `format`,
  `table_name`, `definition`, `dimensions`, `time_column` and `grains`. The `definition` is the SQL that computes it from
  its table, such as `sum(dropped_frames) / NULLIF(sum(frames), 0)`. The table is empty when the folder has no metrics file.

Open it in the DuckDB command line, with `duckdb gold.duckdb`, or in the DuckDB UI, with `duckdb -ui gold.duckdb`. The UI
fetches its web pages from ui.duckdb.org, so it needs the network.

```sql
SELECT table_name, owner, grain, release FROM _catalog;
SELECT metric, definition FROM _metrics;
SELECT robot_id, round(avg(success_rate), 2) AS success_rate FROM gold_robot_daily GROUP BY 1 ORDER BY 1;
```

- **It needs no extension.** The file has plain tables, so a DuckDB with no extension reads it, and no `iceberg_scan` is in
  it, unless it was written with `--views`. It is written in the storage version of DuckDB 1.0, so a DuckDB 1.x opens it as
  well as a DuckDB 2.0. DuckDB 2.0 writes a newer version by default, which a DuckDB 1.x cannot open.
- **`--views` is for a table that is too large to copy.** `ldp gold duckdb DIR --out gold.duckdb --views` writes a view of
  each table, `SELECT * FROM iceberg_scan(...)` on the metadata file of the table and the snapshot that the release names,
  in place of a copy. The file is small, and it shows the same rows, comments and `_catalog` as a file of copies, and the
  rows are not read into memory. A view reads the table where it is, so whoever opens the file needs DuckDB's iceberg
  extension, which is installed once with `INSTALL iceberg`, and the warehouse at the address that the view holds. That
  means the file does not work alone on a shared drive. Writing the views needs the extension too, and it is never
  downloaded, so the command stops with exit status 1 and writes nothing when it is not installed. The snapshot is the one
  of the release, so a later build does not change what a view shows, and `ldp maintain` never expires a released
  snapshot. A table that has no snapshot yet is written as an empty table. The `_catalog` and `_metrics` tables are copies
  as before. [BI tools on the gold DuckDB file](docs/bi_tools.md) has recipes for Superset, Metabase and Evidence.
- **A reader never sees half a file.** It is written to a temporary path next to the file and renamed. A failure leaves the
  file that was there, and no temporary file.
- **It holds one release.** A gold table that the release does not hold is left out, and the output names it, so that the
  file is as consistent as the release is. With `--live` it holds every table as it is now and `_catalog.release` has no
  value.
- **`ldp gold build DIR --duckdb gold.duckdb`** writes the file after the build cuts a release. When the build cuts none,
  because the tables are at the snapshots of the current release, the file is written only if it is missing or holds
  another release. A build that a gate blocks or that fails leaves the file alone, so the file that readers have is the
  one of the last good release. A file that cannot be written after the release was cut is an error with exit status 1,
  and the release stays cut. `--duckdb` cannot be used with `--no-release`.
- **Windows.** Replacing a file that a program has open fails on Windows. `{release}` in the name is replaced by the release,
  so `--out "gold_{release}.duckdb"` writes a new file for each release and never replaces one.
- **Memory.** A table is read whole before it is written, as `ldp datasets export` does, so a gold table has to fit in memory. `--views` reads none.

## Catalogs and object storage

The catalog block's `type` picks the catalog. It defaults to `local`, so a catalog block without
`type` keeps working unchanged.

| `type` | Keys | What you get |
|---|---|---|
| `local` (alias `LocalIceberg`) | `identifier`, `warehouse_path` | A SQLite catalog file and a warehouse folder |
| `sql` (alias `sqlite`) | `uri` (a SQLAlchemy URI such as `sqlite:///…` or `postgresql+psycopg://…`), `warehouse`, `name`, `password_env` | pyiceberg's `SqlCatalog`. Its tables are the ones Iceberg's Java `JdbcCatalog` uses, so Spark can share it |
| `rest` | `uri`, `warehouse`, `name`, `token_env`, `credential_env`, and optional `properties` (such as `s3.endpoint`) | pyiceberg's `RestCatalog`, for any Iceberg REST catalog, such as Polaris, Nessie or Lakekeeper |
| `glue` | `name`, `warehouse`, and optional `properties` | pyiceberg's `GlueCatalog` (the `glue` extra). AWS credentials come from boto3's default chain |

What has been tested: `local` and `sql` on SQLite; `rest` against Apache Iceberg's REST catalog
test server (`tools/rest_fixture`, opt-in); `glue` against a local moto server. Postgres and
hosted REST catalogs (Polaris, S3 Tables, Unity and so on) are not tested yet.

The namespace tables live in comes from `identifier` for `local` catalogs, and from `namespace`,
falling back to `identifier`, for every other type.
`properties` are passed through to pyiceberg, and `properties_env` maps a property to the
environment variable holding its value. A REST target looks like this:

```json
"catalog": {
  "type": "rest",
  "name": "lake",
  "uri": "https://catalog.example.com/api/catalog",
  "warehouse": "analytics",
  "namespace": "rides",
  "token_env": "LAKE_TOKEN",
  "properties": {"s3.endpoint": "http://127.0.0.1:9000"}
}
```

**Secrets never go in configs.** A config names the environment variable that holds a token,
credential or password (`token_env`, `credential_env`, `password_env`, `properties_env`). A key or
property whose name contains `token`, `secret`, `password` or `credential` and holds a literal value
is rejected, and so is a password inside a `uri`; log lines mask them. A `postgresql+psycopg://`
URI also needs a SQLAlchemy driver, such as `pip install "psycopg[binary]"`.

`create_catalog` builds the same catalog a config would. For a read-only check before running
anything, use `ldp catalog test SPEC`; calling `create_catalog` on an `sql` spec creates the SQLite
file if it does not exist yet:

```python
from local_data_platform.catalog.provider import catalog_namespace, create_catalog

spec = {"type": "sql", "name": "lake", "uri": "sqlite:////tmp/lake/catalog.db", "warehouse": "file:///tmp/lake",
        "namespace": "rides"}
catalog = create_catalog(spec)
print(catalog_namespace(spec), catalog.list_namespaces())
```

`register_catalog_type(name)` is a decorator that adds your own type. `Iceberg(...,
catalog_obj=catalog)` writes through a catalog object you already have.

**Object storage.** CSV, Parquet and JSON read and write through `local_data_platform.fs`, so their
paths can be local, `file://`, `s3://` or `gs://`, all through `pyarrow.fs`. Settings come from the
environment, never from a config: S3 credentials from the AWS default chain, `AWS_ENDPOINT_URL_S3`
or `AWS_ENDPOINT_URL` for MinIO, LocalStack or moto, and `AWS_REGION`; `STORAGE_EMULATOR_HOST` for
a GCS emulator. A URI with credentials in it (`s3://key:secret@bucket/...`) is rejected. Writes are
atomic: locally a temp file is renamed into place, and on an object store the data is uploaded only
once it is complete, so readers see the old object or the new one. The S3 tests run against a local
moto server; `gs://` reads and writes have no test against a GCS emulator yet.
A `CSV` source can also be an `https://` address, which `local_data_platform.urls` reads, see
[A Google Sheet as a source](#a-google-sheet-as-a-source).

## Exactly-once writes

A plain `Iceberg.put(df, mode)` is **direct mode**. It keeps the semantics of the
[hardening contract](docs/design/v0_1_1.md) (appending twice gives duplicates, overwriting twice
doesn't) with three fixes:

- **One commit per write.** Adding new columns and writing the data happen in one transaction.
- **Counts from metadata.** `rows_before` and `rows_after` come from the snapshots' `total-records`,
  not from a scan.
- **A lock on local catalogs.** `overwrite` and `upsert` take an exclusive file lock,
  `<warehouse>/.ldp/locks/<namespace>.<table>.lock`, so two overwrites or upserts on one laptop
  can't interleave. Appends take no lock. An append that loses a commit race reloads the table
  and runs again with a backoff (`CommitPolicy` sets the limits), so several processes can append
  to one table at once.

Direct `overwrite` and `upsert` on a shared remote catalog are single-writer. For several
writers, pass a `CommitContext` and `put` switches to the **staged publish protocol**: it writes
to a private branch, checks the staged snapshot, then fast-forwards `main` in one catalog
compare-and-swap that asserts both `main` and the branch. The idempotency key is stored on the
snapshot as `ldp.idempotency-key` (with `ldp.run-id` and `ldp.attempt`), so re-running a key finds
the published snapshot and writes nothing:

```python
import pyarrow as pa

from local_data_platform.format.iceberg import Iceberg
from local_data_platform.format.iceberg.commit import CommitContext

table = Iceberg("fares", {"identifier": "nyc", "warehouse_path": "warehouse"}, write_mode="upsert",
                join_cols=["ride_id"])
batch = pa.table({"ride_id": [1, 2, 3], "fare": [12.5, 8.0, 30.25]})
context = CommitContext.create("fares/2024-01-01")   # a new run id; looks for the key 7 days back

first = table.put(batch, commit=context)
again = table.put(batch, commit=context)     # the same key: finds the published snapshot
print(first.attempts, again.skipped_duplicate)   # 1 True
```

If another writer moves `main` first, the attempt rebases and retries within its `CommitPolicy`; an
upsert is recomputed against the new rows, never blindly rebased. A superseded attempt is fenced by
removing its branch, so it can't publish afterwards. `WriteResult` gains `branch`,
`idempotency_key`, `attempts` and `skipped_duplicate`. What this guarantees is at most one effect
on `main` per key, which with retries means effectively once. It doesn't remove duplicates a
producer sent twice upstream. `ldp commits
CONFIG` lists the publishes on a table with their keys.
[Exactly-once writes](docs/exactly_once.md) has the protocol and its tests, including the
multi-process upsert race.

## Run events and the `_ldp` namespace

`Pipeline.run(mode=None, *, commit=None, sink=None)` emits a `RunEvent` at each step:
`run.started`, `run.extracted`, `quality.evaluated`, then one of `run.published`,
`run.skipped_duplicate`, `run.blocked_quality` or `run.failed`, and finally `run.finished`.
`PipelineResult` gains `run_id` (a uuid7), `idempotency_key` and `published_snapshot_id`.

| Sink | Writes |
|---|---|
| `NullSink` | Nothing (the default, so a run emits no events unless you choose a sink) |
| `JsonlSink(path)` | One JSON event per line |
| `OpenLineageSink(path_or_url)` | OpenLineage 1.x `RunEvent`s with schema, data-quality and output-statistics facets |
| `IcebergSink(catalog_spec, base_dir)` | Batched appends to `_ldp.runs` and `_ldp.quality_results`, both day-partitioned, in your own catalog (the MCP server also uses it for `_ldp.audit`) |
| `MultiSink` | Several of the above |

```python
from local_data_platform import Config
from local_data_platform.events import JsonlSink
from local_data_platform.pipeline.registry import create_pipeline

result = create_pipeline(Config.from_json("rides.json")).run(sink=JsonlSink("runs.jsonl"))
print(result.run_id, result.published_snapshot_id)
```

Or set the default sinks in the config with `metadata.observability`, for example
`{"sinks": ["iceberg", "jsonl"]}`; by default the `jsonl` sink writes `.ldp/events.jsonl` in the
config's folder, and `ldp run` uses these sinks too. Because `_ldp.runs` and
`_ldp.quality_results` are ordinary Iceberg tables in your catalog, you can query your run history
with any engine; `ldp runs CONFIG` lists it, and `events.read_iceberg_events` and `summarize_runs`
read it from Python. `local_data_platform.spec` gives each config a stable `spec_hash` and an
`idempotency_key(config, window)`, and validates configs against the `ldp/v1` JSON Schema
(`ldp plan CONFIG` shows all three). See
[Run events and the `_ldp` namespace](docs/observability.md).

## SQL with DuckDB

`DuckDBEngine.register_iceberg(table, alias, snapshot_id=None, row_filter=None, native=None)`
uses DuckDB's `iceberg` extension when it can: the table becomes a view over `iceberg_scan` at the
chosen snapshot, which streams and pushes filters down instead of loading the table into memory.
If the extension can't load, it falls back to the in-memory scan with a warning. It never
downloads the extension on its own, so it works offline; `DuckDBEngine(install_extensions=True)` allows
that. `native=True` or `native=False` forces one path.

```python
from local_data_platform.engine.duckdb import DuckDBEngine
from local_data_platform.format.iceberg import Iceberg

table = Iceberg("rides", {"identifier": "nyc", "warehouse_path": "warehouse"})
with DuckDBEngine() as duck:
    duck.register_iceberg(table, "rides")                      # native iceberg_scan when available
    duck.register_iceberg(table, "rides_in_memory", native=False)
    print(duck.query("SELECT count(*) FROM rides").to_pylist())
    print(duck.snapshots("rides"))                             # from iceberg_snapshots
```

`open_lake(path)` registers every Iceberg table that some dataset configs name, so SQL can join them. `path` is a
config file, a folder of configs, or a list of them, and `ldp query` uses it when it is given a folder or more than
one config. Each table is a view named `namespace.table` and, when no other table has the same name, a view with the
bare name. A namespace of several parts, such as `a.b`, is one schema named `a.b`, so SQL quotes it: `"a.b".events`.
`snapshot_id=` or `as_of=` read one table as it was, and refuse a lake of several. Nothing is written and
nothing is downloaded, and the MCP SDK is not needed.

```python
from local_data_platform.lake import open_lake

with open_lake("config") as lake:
    lake.query("SELECT o.id, c.label FROM raw.orders o JOIN raw.customers c ON c.id = o.id")
with open_lake("config/raw.orders.json", as_of="2026-07-31 23:59:59") as lake:   # UTC unless it has an offset
    lake.query("SELECT count(*) FROM orders")
```

`attach_rest(name, uri, warehouse, token_env=None)` attaches a whole REST catalog to DuckDB.
`engine.router` estimates how many bytes a scan reads from the manifests, after partition pruning,
and `choose_engine` picks DuckDB below 50 GiB by default, and PySpark above that when it's
installed. No pipeline calls the router yet.

## Transform with dbt

`ldp dbt` runs a [dbt](https://www.getdbt.com/) project over your Iceberg tables and writes the models you mark back
to Iceberg, so what dbt builds is versioned, can be read as it was, and is there for `ldp query`, `ldp runs` and
`ldp mcp` like any other table. It needs the `dbt` extra, and the `excel` extra when a source is an Excel sheet.

```bash
pip install "local-data-platform[dbt,excel]"
ldp dbt init my_project --sources config --warehouse warehouse   # a project that builds as soon as its sources exist
ldp dbt build my_project             # register the sources, run dbt, then publish the models marked ldp_publish
ldp dbt test my_project              # register the sources and run the data tests, and publish nothing
ldp dbt docs my_project --serve      # generate the dbt docs and serve them on http://127.0.0.1:8080
ldp dbt exec my_project compile      # any other dbt command, with the sources registered
```

Before dbt runs, every Iceberg table that the configs in `--sources` describe becomes a source in a DuckDB file inside
the project, so a model reads it with `{{ source('raw', 'orders') }}`. After a build in which every model and every
data test passed, each model whose config has `meta={'ldp_publish': true}` is written to Iceberg through the
[`DUCKDB` source](#a-duckdb-file-as-a-source), with the same quality checks, run events and snapshots as any other load.
A table or view model overwrites its table, and an incremental model with a `unique_key` upserts on it. Nothing is
published when dbt fails. Everything after the project folder goes to dbt unchanged, and the options of `ldp dbt`
itself go before it.

A published model also carries what the project says about it. Its description, the description of each column, its
tags, its `owner` and `grain` meta and its layer become the table's [contract](docs/design/v0_1_4.md) and go into the
Iceberg table. A model that is published to the `gold` namespace is a gold table, so it needs an owner, a grain, a
description and a description of every column, and `ldp dbt build` stops before it publishes anything if one is
missing.

- The [warehousing guide](docs/warehousing.md) walks through it on a restaurant chain's Excel and CSV exports, from
  the raw tables to tested models, churn, an incremental load and time travel. `make demo-warehouse` runs the same
  example offline in about 25 seconds.
- [How `ldp dbt` works](docs/design/warehousing.md) has the contract, including the meta keys and the schema rules.

## Orchestration

A workflow file declares the pipelines, dbt models and maintenance of a night once. LDP runs it for the right window, backfills a range of windows, retries what failed, and runs it on a schedule from cron or launchd, with no service. Every run goes by the idempotency key of its window, so a window is never loaded twice, whoever starts it.

```bash
make demo-orchestration     # the restaurant's nightly drops, a bad row, a backfill, a fix and a scheduler tick
```

- The [orchestration guide](docs/orchestration.md) walks through it on the restaurant example, command by command, from a window and its key to a workflow file, a backfill that stops at a bad row, a replaced day, a retried task, launchd and cron, and Airflow, Dagster and Prefect.
- `make demo-orchestration` runs `examples/restaurant/run.py --layer orchestration`. It drops three nights of orders into a folder, with a bad row in the third. `ldp backfill` publishes two days and a data gate holds the third back, with exit status 3. After the fix, the same command runs only the third, and a third run skips every day. `ldp schedule tick` then loads the fourth night, and `ldp runs`, `ldp commits`, `ldp schedule list` and `ldp schedule install` show what happened. It needs no extra, runs the `models` and `gold` tasks when the `dbt` extra is installed, and prints a skip line when it is not.
- The pieces are described above, under [Windows](#windows), [Workflow files](#workflow-files), [Backfill a range of windows](#backfill-a-range-of-windows), [Run on a schedule](#run-on-a-schedule) and [Run from Airflow](#run-from-airflow), and the exit statuses are in the [table](#use-it-from-the-command-line) of the command line section.

## Gold layer

A gold table is a table that people read. It says who owns it, what it means, what one row is and what each column holds, it is checked before it is written, and all the gold tables are published together as one release, so every reader sees the same build. A metric such as the average ticket is defined once. People who do not write code get the tables as a catalog page, an Excel file and one DuckDB file, and an AI agent can be limited to the gold tables.

```bash
make demo-gold     # the restaurant's data mart, a faulty batch that the gate stops, a release, a metric and files for people
```

- The [gold layer guide](docs/gold.md) walks through it on the restaurant example, command by command, from the three layers and a gate that stops a bad batch to the contract of a gold table, a release that a gate can hold back, the catalog, metrics, files for people and `ldp mcp --layer gold`. It has a section for people who are not engineers, and every command in it runs in the tests.
- `make demo-gold` runs `examples/restaurant/run.py --layer gold`. It loads the raw tables, stops a faulty week of orders at the gate with each failed check named, loads the week without the faults, builds the gold tables with dbt, cuts a release with `ldp gold build`, asks for a metric with `ldp metrics query`, and writes an Excel file, a DuckDB file and a catalog page. It needs the `dbt` and `excel` extras, and takes about 10 seconds.
- The commands are described above, under [Table contracts](#table-contracts), [Build the gold tables](#build-the-gold-tables), [Release the gold tables](#release-the-gold-tables), [Browse the gold tables](#browse-the-gold-tables), [Define metrics](#define-metrics) and [Open the gold tables in a spreadsheet or a BI tool](#open-the-gold-tables-in-a-spreadsheet-or-a-bi-tool).

## Monitoring

A table can be wrong for days before a person notices. A config says in `metadata.sla` how fresh, how big and how stable its table should be, and which business number must stay above a floor. `ldp monitor` checks the table against it between runs, an alert goes to Slack, a webhook or a file when a monitor changes state and again when it recovers, and `ldp status` shows every pipeline on one screen. Nothing needs a server, and a laptop can run it from cron or launchd.

```bash
make demo-monitor     # a late table, a short batch, a new column and a revenue drop raise alerts, and a fresh night resolves them
```

- The [monitoring guide](docs/monitoring.md) walks through it on the restaurant example, command by command, from an SLA to a late table, a short batch, a new column, a day of low revenue, alerts that say each problem once, the status screen, and a cron or launchd job that looks every 15 minutes with a Healthchecks.io heartbeat. It says plainly what a monitor on a laptop cannot do, and every command in it runs in the tests.
- `make demo-monitor` runs `examples/restaurant/run.py --layer monitoring`. It loads the orders of one night and runs `ldp monitor --now` 50 hours later, which reports a freshness error with exit status 2 and writes one alert to `.ldp/alerts.jsonl`. A short batch raises a volume error, a batch with a new column raises a schema warning, and a day with a tenth of the revenue raises an error on the `revenue` metric. A fresh night resolves them, a second look sends nothing, and `ldp status` shows the result. With `LDP_SLACK_WEBHOOK` set the same alerts reach Slack, and without it the demo is fully offline. It needs no extra, runs the revenue step when the `dbt` extra is installed, and prints a skip line when it is not. It takes about 15 seconds with dbt and about a second without it.
- The commands are in the [platform commands](#platform-commands) table, and the [alerts page](docs/alerts.md) describes the channels and the events.

## Reports and dashboards

A gold table is read by people who do not write SQL. A report is a JSON file that names the tables it reads, the queries it runs and the blocks it shows, and its tiles can name the metrics of the gold layer, so a report and `ldp metrics query` give the same number. `ldp report build` writes a report as one HTML page that opens with no server, a folder of reports becomes a site, every report shows a data health panel, and `ldp report send` delivers a report to Slack, a webhook or a file once for each window, so a message does not go out twice.

```bash
make demo-bi     # two reports on the gold tables, a site, and a daily message sent twice to a stub of Slack and skipped the second time
```

- The [reporting guide](docs/reporting.md) walks through it on the restaurant example, command by command, from a report that is one table to tiles that name a metric, windows and time zones, a freshness rule, a site, a message that is sent once, and a workflow that sends it every morning.
- `make demo-bi` runs `examples/restaurant/run.py --layer bi`. It loads the orders to the end of July, builds the gold tables with dbt, checks two reports and builds them into a site, sends the daily report to a stub of Slack on 127.0.0.1, sends it again to show that it is skipped, and writes a DuckDB file for BI tools. It needs the `dbt` extra and opens one connection, to the stub.
- The commands are described above, under [Define a report](#define-a-report), [Send a report on a schedule](#send-a-report-on-a-schedule), [A local dashboard](#a-local-dashboard) and [Open the gold tables in a spreadsheet or a BI tool](#open-the-gold-tables-in-a-spreadsheet-or-a-bi-tool). The [contract](docs/design/v0_1_6.md) says what each part does in the code.

## Data science insights

A data scientist is asked the same questions first. They are who stopped ordering, how many came back, how long a session lasts, how many people get from opening the app to an order, and which customers a model should learn from. An insight is a SQL template that answers one of them on your own tables, as a gold table that is documented and checked before it is written. A pinned dataset keeps the training set that a model learns from, with a split that never moves, `ldp profile` shows what each column of a table holds before anyone trusts it, and a marimo notebook goes on to a first model.

```bash
make demo-insights     # six insights over the orders and the app events, a pinned churn training set, and a CSV file for a model
```

- The [insights guide](docs/insights.md) walks through it on the restaurant example, command by command, from the first insight to churn and retention, the events of an app, sessions, a funnel and replies, a training set whose split never moves, a profile, a notebook, and a table of your own. It says plainly what insights cannot do, and the tests run its commands, except the installs and the one that opens the notebook in a browser, with the notebook as a script where marimo is installed.
- `make demo-insights` runs `examples/restaurant/run.py --layer insights`. It loads the orders to the end of July and the app events of 1 to 3 August as three windows with `ldp backfill`, asks for one of the days again, which is skipped, runs the six insights, reads two answers with `ldp query`, pins the train and the test split of the churn training set, and exports the train split as a CSV file. It needs the `duckdb` extra, no dbt and no Excel reader, and it opens no connection. The work folder `ldp_demo/restaurant` is the project that `make notebook` opens next.
- The commands are described above, under [Insights from a template](#insights-from-a-template), [Client events as a source](#client-events-as-a-source) and [Reproducible datasets and robotics](#reproducible-datasets-and-robotics), and `ldp profile` is in [Use it from the command line](#use-it-from-the-command-line). The [contract](docs/design/v0_1_7.md) says what each part does in the code.

## Ask your lake

A person who owns a question and not the SQL can put it to the gold tables in words. `ldp search` finds the table that says the most about some words, with no model and no network. `ldp ask` gives the question to Claude, which reads the tables through the read-only tools of `ldp mcp`, writes SQL, and corrects it when DuckDB refuses it. Then LDP runs the SQL of the answer itself and prints that SQL and its rows next to the words, so the answer can be checked against the rows. The model is told to prefer a metric that `metrics.json` defines to SQL of its own, the guard refuses a request to change data, and `ldp ask-eval` scores the assistant on a set of questions by execution accuracy.

```bash
make demo-ask     # a table found, three questions asked, a DELETE refused, the assistant scored, and scripted answers with no key
```

- The [ask guide](docs/ask.md) walks through it on the restaurant example, command by command, from finding a table to a metric question, a query that fails and is corrected, a refused change, what goes to the API and what `--no-rows` keeps back, the transcript and the audit log, what a run costs, and the score on an evaluation set. It says plainly that no model has been scored yet, so there is no baseline, and the tests run its commands offline.
- `make demo-ask` runs `examples/ask/demo/run.py` after it builds the lakes. It runs `ldp demo` when `ldp_demo/rides.json` is missing, the robot example into `ldp_demo/robotics` and the gold layer of the restaurant example, then `ldp search` and `ldp ask` on three questions, then `ldp ask-eval --replay`. It prints the SQL that each attempt tried, the rows that LDP ran, and a check that the snapshots of the table are the same after the refused DELETE. Without the `dbt` and `excel` extras it prints a skip line and uses the rides and the robots. With no `anthropic` package, or with none of `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and an `ant` sign-in, it answers from the scripted cassettes in `examples/ask/demo/cassettes` and prints `replayed, no model was called` on each question. A script wrote those files and no model did, so they show the commands and say nothing about how well a model answers. With the `llm` extra and credentials it asks Claude, which costs money, and `make demo-ask ASK_MODE=replay` never does. The score at the end is always a replay.
- The commands are described above, under [Find a table](#find-a-table) and [Ask a question](#ask-a-question), and the tools that the model has are in the [agents guide](docs/agents.md).

## MCP server for agents

`local_data_platform.mcp_server` serves your tables to an AI agent over the Model Context Protocol,
on stdio and read-only. Install the `mcp` extra, then point your MCP client at `ldp mcp`
(`python -m local_data_platform.mcp_server` takes the same options):

```json
{
  "mcpServers": {
    "ldp": {
      "command": "/abs/path/to/.venv/bin/ldp",
      "args": ["mcp", "--config", "/abs/path/to/rides.json", "--max-rows", "500"]
    }
  }
}
```

| Tool | Returns |
|---|---|
| `list_tables()` | Every table |
| `search_catalog(query, limit)` | The tables that match some words, the gold ones first, with the words and the columns that matched, found by what each table says about itself |
| `describe_table(table)` | Schema, partition spec, row count, snapshots, the latest `_ldp` run and quality status, and freshness |
| `query(sql, max_rows)` | The result of one read-only SQL statement |
| `sample_rows(table, n)` | A sample of rows |
| `profile_table(table)` | What each column holds, which is its type, the percentage of nulls, the approximate number of distinct values, the smallest and the largest value, the mean and the quartiles |
| `table_history(table)` | The table's snapshot history |
| `get_dataset(name)` | A pinned dataset version |
| `list_metrics()` | The metrics that the `metrics.json` files of the `--config` folders define, each with what it means, its owner, format, table, dimensions and grains |
| `query_metric(metrics, by, grain, filters, start, end, max_rows)` | Some metrics of one table, computed from the current release of the gold tables as the definitions say, with every value bound as a parameter |

The guardrails are on by default. A query must be exactly one `SELECT` or `WITH` statement, as
DuckDB's parser sees it, so `COPY`, `ATTACH`, `INSTALL`, `SET`, `read_csv('/etc/passwd')` and
multi-statement SQL are rejected. DuckDB runs with external access off and file access limited to
the served tables' folders, and its configuration is locked once the tables are registered.
Results are capped in rows and time, `--allow` limits the tables, and every call is audited: the
tool, the SQL, row counts, duration and any error, never the result data. Records go to a JSONL file
as each call ends, and to the `_ldp.audit` Iceberg table in the first served catalog when the
server stops (`--no-iceberg-audit` turns that off).
`query_metric` runs in the same sandbox as `query`, with the same row cap, timeout and audit, and its audit record
has the arguments and the compiled SQL. It reads the current release of the gold tables, and `query` reads the tables
as they are now. `python examples/agent_client.py` builds a small lake with a gold table, three metrics and a release,
and calls both tools. `make demo-agent` runs a scripted client against the demo table. See
[MCP server for agents](docs/agents.md). `ldp ask` is a client of the read-only tools, with a model of its own, see
[Ask a question](#ask-a-question).

## Reproducible datasets and robotics

A dataset version pins a table to one snapshot, with an optional row filter and column list, and
is saved as a JSON manifest under `<warehouse>/.ldp/datasets/`. Loading it later returns exactly
the same rows, however the table has changed since:

```python
from local_data_platform import datasets
from local_data_platform.format.iceberg import Iceberg

episodes = Iceberg("gold_episode_stats", {"identifier": "robots", "warehouse_path": "warehouse"})
train = datasets.pin(episodes, "humanoid_train", row_filter="success = true",
                     selected_fields=["episode_id", "robot_id", "task", "frame_count"])
rows = datasets.load(train)                                    # the same rows at any later time
datasets.export(train, "exports/humanoid_train_v1.parquet")    # or format="jsonl" or "csv"
```

Each pin also tags the snapshot (`ldp_ds_<name>_v<N>`), so snapshot expiry keeps it.
`datasets.list_versions(name, warehouse="warehouse")` and
`datasets.get_version("name@vN", warehouse="warehouse")` find versions again. From the command
line, `ldp datasets pin CONFIG NAME`, `ldp datasets list` and `ldp datasets export` do the same.

The temporal quality checks suit sensor and event data:

| `check` | Keys | Passes when |
|---|---|---|
| `monotonic` | `column`, `group_by`, `strict`, `order_by` | The column never decreases (or, with `strict`, always increases) within each group |
| `max_skew` | `column_a`, `column_b`, `max_ms` | Two timestamps on each row are at most `max_ms` apart |
| `rate_below` | `predicate_column`, `max_rate`, `group_by` | The share of rows where the boolean column is true stays below `max_rate` |
| `max_gap` | `column`, `max_ms`, `group_by` | Consecutive timestamps within each group are at most `max_ms` apart |

[`examples/robot_episodes/`](examples/robot_episodes/) puts it together: deterministic
humanoid-robot episodes and sensor frames, bronze, silver and gold tables (episodes partitioned by
`day(start_ts)` and `bucket(8, robot_id)`), quality configs for the frame-drop rate, RGB/depth sync
skew, monotonic frame timestamps and accepted tasks, a pinned training split, DuckDB research
queries and an optional Scala Spark per-robot aggregate. It runs offline in about a second with
`make demo-robotics`. See [Robot-episode datasets](docs/robotics.md).

## Table maintenance

```python
import datetime as dt

from local_data_platform import maintenance
from local_data_platform.format.iceberg import Iceberg

table = Iceberg("rides", {"identifier": "nyc", "warehouse_path": "warehouse"})
plan = maintenance.expire_snapshots(table, older_than=dt.timedelta(days=7), dry_run=True)
print(plan["expired_snapshot_ids"], plan["protected_snapshot_ids"]["idempotency_key"])
print(maintenance.find_orphans(table))          # files no metadata references; deletes nothing
report = maintenance.remove_orphans(table)      # a dry run unless dry_run=False
```

Expiry always keeps the current snapshot, branch and tag heads and `main`'s last 20 snapshots
(`retain_last`), and it never expires a snapshot that carries an idempotency key newer than the
table's idempotency horizon (7 days by default), because re-runs rely on finding it. Orphans are
files under the table's location that no metadata references and that are older than 72 hours
(`older_than_hours`), so the files of a write still in progress are left alone. `ldp maintain
CONFIG` runs both from the command line, as a dry run unless `--apply` is given. `ldp maintain
CONFIG --system` does the same for the `_ldp` history tables of the config's catalog, after it
deletes their rows older than `--keep-days` days (90 by default), a whole UTC day at a time, which
drops data files and rewrites none. Run it once a week where `ldp monitor` runs often. There is no
compaction yet.

## Spark (experimental)

`engine.spark` reads and writes the same tables from Spark, in two ways: `ScalaSparkJob`, which runs
the Scala job in [`spark/`](spark/README.md) with scala-cli (it fetches its own JDK, Spark and
Iceberg), and `SparkEngine`, a PySpark engine (the `spark` extra plus a JDK 17+). Both open the same
SQLite catalog as pyiceberg, and pyiceberg reads back what Spark writes. `spark_catalog_conf_for`
turns a catalog block into Spark settings for the `local`, `sql` and `rest` types:

```python
from local_data_platform.engine.spark import spark_catalog_conf_for

conf = spark_catalog_conf_for({"identifier": "nyc", "warehouse_path": "warehouse"})
print(conf["spark.sql.catalog.nyc.catalog-impl"])   # org.apache.iceberg.jdbc.JdbcCatalog
```

`make demo-spark` runs the Scala job on the demo table, and `ldp spark CONFIG` on any config's
table. The integration tests are opt-in
(`make spark-test`, which sets `LDP_RUN_SPARK=1`). No pipeline uses Spark, and DuckDB is the
supported SQL engine. [Spark](docs/spark.md) covers versions, the shared catalog and the limits.

## Architecture

```text
 rides.json ──► Config.from_json ──► registry.create_pipeline ──► Pipeline.run(mode, commit=, sink=)
                                                                     │
          ┌──────────────────────────────────────────────────────────┘
          ▼
   source.get()  ──►  transforms  ──►  quality checks  ──►  target.put(mode, commit=)
   CSV · Parquet ·    your pyarrow      fail: raise           direct: one transaction, file lock
   JSON (local, s3,   callables         DataQualityError,     staged: branch ─► checks ─► publish (CAS)
   gs via fs.py) ·                      write nothing         CSV · Parquet targets
   Iceberg · BigQuery                                                │
                                                                     ▼
            catalog provider: local (SQLite + folder) · sql · rest · glue ── warehouse: file · s3 · gs
                                                                     │
   RunEvents ──► JSONL · OpenLineage · Iceberg (_ldp.runs, _ldp.quality_results)
                                                                     │
   read by: DuckDB (iceberg_scan) · Spark (experimental) · MCP server (read-only, audited to _ldp.audit) · datasets.pin
```

Data moves between steps as `pyarrow.Table`s. The package lives in `src/local_data_platform/`:

| Module | Purpose |
|---|---|
| `config`, `paths` | `Config` and path resolution relative to the config file |
| `spec` | The `ldp/v1` JSON Schema, config validation, `spec_hash` and `idempotency_key` |
| `fs` | Local and object-storage IO (`file://`, `s3://`, `gs://`) with atomic writes |
| `urls` | The rules for an `https://` address and the download of a CSV source, with `timeout` and `max_bytes` |
| `format` | `CSV`, `Parquet` and `Iceberg` tables (`get` / `put`), and `WriteResult` |
| `format.iceberg.commit` | The staged publish protocol: `CommitContext`, `write_once`, `stage`, `publish`, `fence` |
| `catalog` | `create_catalog` and the `local`, `sql`, `rest` and `glue` types; `LocalIcebergCatalog` |
| `store` | Sources: BigQuery (`[bigquery]` extra), JSON files, and older import paths kept for compatibility |
| `quality` | Checks, including the temporal ones in `quality.temporal`, `run_checks` and `QualityReport` |
| `events` | `RunEvent` and the event sinks |
| `engine.duckdb` | `DuckDBEngine` for SQL over Iceberg and Arrow tables (`[duckdb]` extra) |
| `engine.router` | Scan-size estimates and engine choice |
| `engine.spark` | Experimental: `SparkEngine`, `ScalaSparkJob` and `spark_catalog_conf_for`; see [Spark](docs/spark.md) |
| `mcp_server` | The read-only MCP server (`[mcp]` extra) |
| `datasets` | Snapshot-pinned dataset versions |
| `maintenance` | Snapshot expiry with the idempotency floor, and orphan-file detection |
| `pipeline` | `Pipeline`, the built-in pipelines and the registry (`create_pipeline`) |
| `cli`, `demo` | The `ldp` command and the demo |
| `github`, `issue` | GitHub REST helpers used by the project's docs tooling |

[Why a registry instead of if/else](docs/design/factory_registry.md) explains how pipelines are
chosen. The [SaaS architecture](docs/design/saas_architecture.md) is a proposal for where this
could go; none of its control plane exists.

## Development

```bash
make install      # create .venv and install the package with the dev and docs extras
make lint         # flake8
make test         # pytest, offline: the Spark and REST integration tests skip
make demo         # run the demo into ./ldp_demo
make demo-all     # every demo; demo-warehouse and demo-gold need the dbt and excel extras, demo-bi needs dbt, demo-insights needs duckdb, demo-ask runs in replay mode, demo-spark and demo-rest need scala-cli
make demo-orchestration   # the restaurant's nightly workflow, a backfill and a scheduler tick
make demo-gold    # the restaurant data mart: a blocked batch, gold tables, a release, a metric and files for people
make demo-monitor # the restaurant's orders watched through a late table, a short batch, a new column and a revenue drop
make demo-bi      # two reports on the gold tables, a site, and a daily message sent twice to a stub of Slack
make demo-insights    # churn, retention, sessions, a funnel and replies, and a pinned churn training set exported as a CSV file
make demo-ask     # search, three questions asked with ldp ask, a refused DELETE and the evaluation set (ASK_MODE=replay|live)
make notebook     # the restaurant's churn notebook in the marimo editor (needs the notebook extra)
make notebook-ipynb   # a Jupyter copy of it in the work folder (needs the notebook extra and nbformat)
make spark-test   # opt-in Spark integration tests (LDP_RUN_SPARK=1, scala-cli)
make rest-test    # opt-in REST catalog integration tests (LDP_RUN_REST=1, scala-cli)
make dbt-test     # the tests that need the dbt extra (pip install -e ".[dev,dbt]" first)
make docs         # mkdocs build --strict
make build        # build the sdist and wheel into dist/
make smoke        # install the wheel in a fresh venv and run ldp --version and ldp demo
```

The JVM demos and tests use [scala-cli](https://scala-cli.virtuslab.org), which provisions its own
Temurin 17 JDK; the first run downloads it with Spark, Iceberg and their jars (about 500 MB).
`tests/test_rest_catalog.py` and `make demo-rest` start the Iceberg REST fixture in
`tools/rest_fixture` (`make demo-rest` on port 8181; `REST_PORT=` changes it) and stop it
afterwards, also when a step fails.

CI runs lint, tests on Python 3.12 and 3.13 against both pyiceberg 0.11.0 and the newest supported
release, the wheel smoke test and a strict docs build. The Spark and REST jobs are in a separate,
opt-in workflow (`.github/workflows/jvm.yml`): they run when started by hand, weekly, or on a pull
request labelled `jvm`, and never block a merge. See the [changelog](CHANGELOG.md) for what changed
in each release, and the [contributing guide](docs/contributing.md) to get involved.

## Known limitations

- **The engine router is unused.** Nothing calls `engine.router` yet.
- **Remote catalogs are lightly tested.** `rest` is tested against Iceberg's REST test server and
  `glue` against moto. Postgres, hosted REST catalogs and GCS have no integration tests yet.
- **Direct overwrite and upsert on a shared catalog are single-writer.** Several writers need the
  staged protocol (`commit=`). The local file lock only covers processes on one machine.
- **Exactly once means at most one effect per key.** Duplicates a producer sent upstream are not
  removed.
- **An upsert batch needs every column of the table.** An upsert replaces whole rows, so a batch
  that lacks one of the table's columns is rejected with a `ConfigError` that names them (appends
  accept it).
- **Mostly in memory.** Reads return a whole `pyarrow.Table`. DuckDB's native `iceberg_scan`
  streams, but pipelines don't; there are no streaming or incremental reads.
- **Spark is experimental.** It needs a JDK (or scala-cli) and downloads jars on first use, no
  pipeline uses it, and its tests are opt-in.
- **The MCP server is read-only and local.** It speaks MCP over stdio only. Its `_ldp.audit` rows
  are appended when it stops, so a server that is killed leaves them only in the JSONL audit file.
- **No compaction.** Maintenance expires snapshots and finds orphans; it doesn't rewrite data files.
- **BigQuery is read-only.** It can be a source, not a target.
- **`ldp dbt` publishes one model at a time.** Nothing is published when dbt fails, but the writes of a
  successful build are separate commits, so a write that fails, such as a blocked quality check or a model
  with no rows, leaves the models before it published. A model published with an upsert that gains or loses
  a column needs one `ldp run CONFIG --mode overwrite`.
- **The restaurant example is in the repo, not in the package.** `pip install` does not include
  `examples/`, so the warehousing, orchestration, monitoring, reporting, insights and ask guides and `make demo-warehouse`, `make demo-orchestration`,
  `make demo-gold`, `make demo-monitor`, `make demo-bi`, `make demo-insights` and `make demo-ask` need a clone.
- **Tasks run one at a time.** A workflow runs its tasks in order and a backfill its windows in order, which also
  respects DuckDB's single writer. There are no parallel tasks.
- **The scheduler is a tick, not a daemon.** `ldp schedule tick` has to be called by cron or launchd, and there is no
  foreground loop and no systemd or Windows Task Scheduler recipe. A window that failed is run again by every tick, every
  5 minutes under the recipes, with no wait between ticks. `retries` are the retries inside one tick.
- **A dbt task builds its whole selection for every window.** dbt gets `window_start` and `window_end`, but only a
  model that reads them is limited to the window, and the models of the restaurant example are not.
- **Airflow runs one config for each task.** DAGs built from workflow files, an `LdpTaskOperator` and managed Airflow
  recipes are planned for 0.2.0.
- **A release covers one namespace of one warehouse.** `ldp gold build` refuses a folder whose gold tables are in more
  than one place, and says to give each place its own folder of configs.
- **A metrics query reads one table.** `ldp metrics query` and the `query_metric` tool refuse metrics of two tables in one
  question, so ask for them in separate queries.
- **A monitor looks at one moment, on a machine that is running.** A table that was late and was fixed between two looks
  never alerts, and nothing alerts while the laptop is asleep or off. A heartbeat to an outside service such as
  Healthchecks.io is the only cover, and the [monitoring guide](docs/monitoring.md) says how to set it up.
- **A change is measured against the median of the periods before it.** It needs 3 earlier values and has no sense of the
  weekday, so a business that is busier at weekends needs a wide `max_change_pct`, or a `min` and a `max`.
- **A local catalog keeps its history on one machine.** Two machines that look at the same table each keep a history of
  their own, and each one alerts.
- **A report is not live.** It reads each table at the snapshot of the current gold release, so it shows what the last
  release holds, and `--live` reads the tables as they are now. A site is built for one window, so a day and a week need a
  site each, and a tile can only compare days that its window holds.
- **Delivery is Slack webhooks, generic webhooks and files.** There is no email, no upload of a file to Slack with a bot
  token and no PDF or PNG of a page, and a report that goes out every morning from a laptop does not go out on a morning
  that the laptop was off. The [reporting guide](docs/reporting.md) lists what else reports cannot do.
- **The dashboard has no login.** It listens on 127.0.0.1 only, which is enough for a laptop and not for a shared machine.
- **`ldp ask` confirms that a query ran, and not that it was the right query.** A model can write SQL that is wrong and
  still runs, such as a join that counts a row twice, and `ldp` runs it and prints its rows. Read the SQL that is printed,
  and prefer a question that a defined metric answers.
- **`ldp ask` needs a network and an Anthropic account, and sends to them.** See [what goes to the
  API](#ask-a-question). `--no-rows` keeps the values back and not the names and the descriptions of the tables.
- **The tests of `ldp ask` do not call a model.** They replay responses that were written by hand and run the SDK against
  a server on localhost, so they show that the loop, the guard and the printing work and say nothing about how often a
  model answers a question right.
- **`ldp search` matches words and not meanings.** It ranks a table by the words in its name, description, owner, layer,
  grain and columns, so a question that uses other words than the table does can miss it, and `--table` matches the
  words in the text columns of a table and in no other column.
- **One question is one run.** The model does not remember the question before, so put what a question needs into the
  question.
- **The tables have to say what they mean.** The model starts from the descriptions, owners, grains and metrics that the
  tables carry, and a table that says nothing is read by its column names, so a model guesses more. The
  [ask guide](docs/ask.md) lists what else `ldp ask` cannot do.
- **An insight is a table that a run makes again.** It reads all of its input and overwrites its table, so it is as
  fresh as its last run. Churn, retention and the training set leave out the latest period, and the other templates mark
  it as not complete.
- **Churn is a gap and not a cancellation.** A customer churns in a month in which they did not order after a month in
  which they did, and an entity is one column, so an id that a person has twice counts twice. There is no template that
  reads a status such as a cancelled subscription.
- **The library does not train a model.** It makes the data reproducible and the split never moves, and a model is the
  work of the notebook. There is no `ldp train`, and scikit-learn is never a dependency. The
  [insights guide](docs/insights.md) lists what else insights cannot do.

## Roadmap

From 0.1.1 on, the package version equals the milestone number. Each milestone adds the next layer
of a data platform, and every layer runs on a laptop first. 0.1.8 LLM is released, and the milestones after it
are in this table.

| Version | Milestone | What it adds |
|---|---|---|
| 0.1.9 | Launch Documentation | The Learn path, generated reference pages, onboarding and contributor setup |
| 0.2.0 | Cloud Integration | Profiles, cloud catalogs and storage, Snowflake and one container image |

The [roadmap](docs/roadmap.md) has the goal, issues and demo of each milestone.

## References

- [PyIceberg](https://py.iceberg.apache.org)
- [DuckDB Iceberg extension](https://duckdb.org/docs/extensions/iceberg.html)
- [Model Context Protocol](https://modelcontextprotocol.io)
- [OpenLineage](https://openlineage.io)
- [NEAR Lake Framework](https://docs.near.org/concepts/advanced/near-lake-framework)
- [Reliable change data capture using Iceberg](https://medium.com/@tushar.choudhary.de/reliable-cdc-apache-spark-ingestion-pipeline-using-iceberg-5d8f0fee6fd6)
- [Internals of Apache PyIceberg](https://medium.com/@tushar.choudhary.de/internals-of-apache-pyiceberg-10c2302a5c8b)

## License

MIT. See [LICENSE](LICENSE).
