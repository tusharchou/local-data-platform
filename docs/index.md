# Local Data Platform

Local Data Platform is a full data platform in a box. It covers the layers that data passes through inside a company,
from storing and modelling the data to running it on a schedule, serving trusted gold tables, watching them, reporting
on them, analysing them and answering questions about them in plain English. Apart from the model that answers those
questions, it runs on a laptop with no server to install, the default setup needs no cloud account, and a pipeline
config can name a shared catalog and object storage when you need them.

> Want to contribute? Check out the [**Contributing Guide**](contributing.md)!

[Explore Recipes & Examples](recipes.md){ .md-button .md-button--primary }

[View Open Issues](user_issues.md){ .md-button }

---

## Start here

- [Quickstart](quickstart.md): install, run `ldp demo`, and load your own data.
- [Recipes](recipes.md): short, runnable examples of the Python API.
- [Warehousing](warehousing.md): from Excel and CSV exports to dbt-tested Iceberg tables, with churn and time travel.
- [Orchestration](orchestration.md) runs the restaurant's nightly drops by window, with workflow files, backfills, retries, a laptop scheduler and Airflow.
- [Gold layer](gold.md) publishes the restaurant's gold tables with an owner, a meaning and a gate, cuts releases, defines metrics and hands the tables to people as a page, an Excel file and a DuckDB file.
- [Monitoring](monitoring.md) watches the restaurant's orders against an SLA, tells a person once when a monitor changes state and again when it recovers, shows every pipeline on one screen, and looks every 15 minutes from cron or launchd.
- [Reporting](reporting.md) turns the gold tables into reports, a page that opens with no server, a site of pages and a daily message in Slack that goes out once, and points to a local dashboard and to BI tools.
- [Insights](insights.md) answers the questions that a data scientist is asked first on the restaurant's orders and app events, which are churn, retention, sessions, a funnel and replies. It builds a churn training set with a split that never moves, pins it, profiles it and opens it in a notebook.
- [Ask](ask.md) puts a question to the restaurant's gold tables in words. It finds a table with no model, has Claude write the SQL, prints the SQL and the rows that LDP ran next to the answer, refuses a request to change data, shows what goes to the API, and scores the assistant on a set of questions. Its commands replay answers that a script wrote, so it needs no key.
- [v0.1.1 hardening contract](design/v0_1_1.md): what each module does.
- [Roadmap](roadmap.md) lists the milestones from 0.1.9 to 0.2.0 and what each one adds.

## New in 0.1.8

0.1.8 adds questions in words. `ldp search` ranks the tables of a lake for some words, with no model and no network,
and `ldp search --table` ranks the rows of one table. `ldp ask` gives a question to Claude, which reads the tables
through the read-only tools of `ldp mcp`, writes SQL and corrects it when DuckDB refuses it. LDP then runs the SQL of
the answer itself and prints the SQL, its rows and the answer. A request to change data is refused by the guard, and
`--no-rows` keeps the values of the rows from the model. `ldp ask-eval` scores the assistant on a set of questions by
execution accuracy, and the `anthropic` package comes only with the new `llm` extra. The [ask guide](ask.md) walks
through it on the restaurant example. Its commands replay answers that a script wrote and so need no key, except the
two that ask a model for real, and `make demo-ask` runs the example in one command.

## New in 0.1.7

0.1.7 adds insights. An insight is a dataset config with a `metadata.insight` block that names a template, the tables that
it reads and its parameters, and `ldp run` writes it as a quality-checked gold table. There are seven templates, `activity`,
`churn`, `retention`, `sessions`, `funnel`, `reply_rate` and `churn_training`, and `ldp insights list`, `show` and `render`
say what each one takes and print its SQL. A `JSONL` source loads the events of an app one day at a time into a partitioned
table. `ldp datasets pin` and `ldp datasets export` keep and hand over the churn training set, whose split by a hash never
moves, `ldp profile` shows what each column of a table holds, and a marimo notebook goes on to a first model. The
[insights guide](insights.md) walks through all of it on the restaurant's orders and app events, every command in it runs
in the tests, and `make demo-insights` runs the whole story in one command.

## New in 0.1.6

0.1.6 adds reports. A report is a JSON file that names the tables it reads, the queries it runs and the blocks it shows, and
its tiles can name the metrics of the gold layer. `ldp report build` writes it as one HTML page that opens with no server,
and a folder of reports as a site. Every report shows a data health panel from `ldp status`, and `metadata.freshness` can
hold a report back when its data is stale. `ldp report send` delivers a report to Slack, a webhook or a file once for each
window, a workflow can send it every morning, and a CSV source can be an https address, so a Google Sheet stays in sync.
`ldp dashboard` serves a local page to browse the tables and read the reports, and `ldp gold duckdb --views` and a page of
recipes open the gold tables in Superset, Metabase and Evidence. The [reporting guide](reporting.md) walks through all of
it on the restaurant's gold tables, and every command in it runs in the tests.

## New in 0.1.5

0.1.5 adds monitoring. A config says in `metadata.sla` how fresh, how big and how stable its table should be, and which
business number must stay above a floor. `ldp monitor` checks the table against it between runs, an alert goes to Slack,
a webhook or a file when a monitor changes state and again when it recovers, and `ldp status` shows every pipeline on one
screen, as text or as one page. `ldp mcp` gives an agent the SLA verdict of a table, and `ldp maintain --system` keeps
the history small. The [monitoring guide](monitoring.md) walks through all of it on the restaurant's orders, with a cron
and a launchd recipe that looks every 15 minutes, and every command in it runs in the tests.

## New in 0.1.4

0.1.4 adds a self serving gold layer. A gold table says who owns it, what it means, what one row is and what each
column holds. `ldp gold build` checks the gold tables and cuts a release that names the snapshot of each, so every
reader sees one build, and `ldp gold list`, `show` and `docs` are the catalog. A `metrics.json` defines a number once
for `ldp metrics` and `ldp mcp`, `ldp gold export` and `ldp gold duckdb` hand a table to people as a file, and
`ldp mcp --layer gold` limits an agent to the gold tables. The [gold layer guide](gold.md) walks through all of it on
the restaurant data mart, and every command in it runs in the tests.

## New in 0.1.3

0.1.3 adds orchestration. `ldp run` takes a window and a retry identity, a workflow file lists the pipelines, dbt
models and maintenance of a night, `ldp backfill` runs a range of windows and resumes where it stopped, a failed task
retries by itself under the same idempotency key, and `ldp schedule tick` runs what is due from cron or launchd with no
service. `LdpRunOperator` runs a config as an Airflow 3 task. The [orchestration guide](orchestration.md) walks through
all of it on the restaurant chain's nightly drops, and every command in it runs in the tests.

## New in 0.1.2

0.1.2 adds warehousing. `ldp dbt` runs a dbt project over your Iceberg tables and publishes the models you mark
back to Iceberg, an `XLSX` source reads Excel sheets, and `ldp query` reads older snapshots and joins the tables of
a folder. Direct appends from several processes at once no longer lose batches on pyiceberg 0.11. The
[warehousing guide](warehousing.md) walks through all of it on a restaurant chain's exports, and
[Warehousing with dbt](design/warehousing.md) is the design.

## New in 0.1.1

0.1.1 is the first release since 0.1.0. On top of the hardening work it adds the platform work,
"multi-writer, any catalog, object storage, agent-ready". Its contract is the
[v0.1.1 platform contract](design/v0_1_1_platform.md), which is Phase 1 of the
[SaaS architecture](design/saas_architecture.md) proposal. The features below work from Python and
from new `ldp` subcommands (`ldp catalog test`, `ldp schema`, `ldp plan`, `ldp runs`,
`ldp commits`, `ldp datasets`, `ldp maintain`, `ldp mcp` and `ldp spark`). Each guide shows both.

| Guide | What it covers |
|---|---|
| [Catalogs and object storage](catalogs.md) | The `local`, `sql`, `rest` and `glue` catalog types, secrets through environment variables, and `s3://` / `gs://` paths |
| [Exactly-once writes](exactly_once.md) | Direct-mode fixes, and the staged publish protocol with idempotency keys and fencing |
| [Run events and the `_ldp` namespace](observability.md) | `RunEvent`, the JSONL, OpenLineage and Iceberg sinks, and reading the run history |
| [MCP server for agents](agents.md) | The read-only MCP server: its tools, guardrails and audit log |
| [Robot-episode datasets](robotics.md) | Temporal quality checks, pinned dataset versions and the robotics example |
| [Spark (experimental)](spark.md) | The Scala Spark job and the PySpark engine on the same catalog |

Most have a demo. These are `make demo-robotics`, `make demo-agent`, `make demo-warehouse`,
`make demo-orchestration`, `make demo-gold`, `make demo-monitor`, `make demo-bi`, `make demo-insights`, `make demo-ask`, `make demo-spark` and `make demo-rest`. `make demo-all` runs them all.
`demo-warehouse` and `demo-gold` need the `dbt` and `excel` extras, `demo-bi` needs the `dbt` extra, `demo-insights` needs the `duckdb` extra, `demo-ask` needs the `dbt` and `excel` extras for the restaurant and otherwise uses the robots and the rides, and the two JVM demos need
[scala-cli](https://scala-cli.virtuslab.org).

## 🏆 Issues to contribute on

The open issues, tagged by status and theme, are listed on [User Issues](user_issues.md). `make generate-docs`
refreshes that page from the GitHub API.
