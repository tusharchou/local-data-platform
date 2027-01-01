# Changelog

All notable changes to this project are listed here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[semantic versioning](https://semver.org/).

## [Unreleased]

Work towards 0.1.9 Launch Documentation, see `docs/roadmap.md`.

### Added

- `prd/`, a folder outside the docs site that keeps 10 of the 24 pages that the entry under Removed lists, as they were
  at 0.1.8 and byte for byte. They are the product requirements of the project and the pages that go with them, which
  are the problem statement, the overview, the vision, the technical specifications, the two pages about the GitHub
  utility, the business proposal and the marketing analyser, and the photo management use case and sketch.
  `prd/README.md` has a row for each page that says what it asks for and whether the package does it,
  `tests/test_prd_folder.py` checks that the rows and the pages agree, and the other 14 pages stay deleted.

### Changed

- The docs have one mission. The README, the docs home and the new About page, `docs/about.md`, open with the same
  paragraph, which says that Local Data Platform is a full data platform in a box that covers the layers that data
  passes through inside a company. The sentence of the README about who the platform is for lists the four audiences of
  the About page. The description of the package, the description line of `ldp --help`, the first line of the package
  docstring and the description of the site say the mission in one line. The change replaces or deletes statements of
  the mission that disagreed with each other, among them a Python API layer, a toy box for data, personal data mastery
  and a platform for local data engineering.
- The docs have one navigation. Every page of `docs/` is in the `nav` of `mkdocs.yml`, once. The tab Contribute Now
  lists the contributing guide, the development page and the open issues, and the development page moved from
  `docs/wiki/DEVELOPMENT.md` to `docs/development.md`. A new `validation` block in `mkdocs.yml` makes `make docs` fail
  on a page that is not in the nav, and `tests/test_docs_navigation.py` checks that, the mission and every link to a
  Markdown file in the docs, the README, the changelog, the examples, the spark folder and the tools folder, in the test
  jobs, which have no MkDocs.
- The docs home no longer has the section Top PRs to Review, which linked to a page of example pull request text.

### Removed

- 24 pages of `docs/` that did not document the platform as it is today. Ten were in no nav, which are `closed_items.md`
  (a list of recently closed pull requests and issues, written in July 2025), `developer_tooling_update.md`,
  `pr_description.md` (empty), `pr_reviews.md` and, in `wiki`, `ACTIVE_DOCS_URLS.md`, `BRANCHES.md`, `CONTENTS.md`,
  `CONTRIBUTING.md`, `PRODUCT_DEVELOPMENT.md` and `RECIPES.md`. Fourteen were in the nav, which are the wiki pages
  `VISION.md`, `PROJECT_OVERVIEW.md`, `PROBLEM_STATEMENT.md`, `TECHNICAL_SPECIFICATIONS.md`, `PROJECT_STRUCTURE.md` (it
  names 21 of the 39 modules and packages directly under `src/local_data_platform`) and `GITHUB.md`, the business
  proposal and marketing analyser pages, the two photo management pages, one of which sketched modules that do not
  exist, three essays on how to write a Python library, and `plan/ISSUES.md`, which repeated the start of the
  contributing guide above a table of three example rows. The old URLs of these pages are gone from the docs that are
  built from main, and no redirects were added.
- `scripts/fetch_closed_items.py`, whose output path was `docs/closed_items.md`. No make target, workflow or test ran
  it.

## [0.1.8] - 2026-12-28

Milestone 0.1.8 LLM, see `docs/roadmap.md`. A person who owns a question and not the SQL can put it to the gold
tables in words. `ldp search` finds the table that says the most about some words, with no model, no network and no
extra. `ldp ask` gives a question to Claude, which reads the tables through the read-only tools of `ldp mcp`, writes SQL
and corrects it when DuckDB refuses it. Then LDP runs the SQL of the answer itself and prints the SQL and its rows next
to the words. `ldp ask-eval` scores the assistant on a set of questions by execution accuracy. The `anthropic` package
is installed only by the new `llm` extra. The guide is `docs/ask.md`, and `make demo-ask` runs the example, from answers
that a script wrote when there is no key. No model has been scored yet, so there is no baseline, and the cassettes in
`examples/ask` were written by scripts and none was recorded from a model. The release tag for this version is
`v0.1.8`.

### Added

- A failed query says how to correct it (#192). The `query` tool of `ldp mcp` kept the first line of what DuckDB wrote.
  A failed query now also has a `hint`, which is what DuckDB writes after that line, such as a name that it suggests or
  the candidate columns of a misspelled column, and a `context`, which quotes the SQL with a caret under the place. A
  hint is cut at 1000 characters and a context at 500, at the end of a line when one fits. DuckDB suggests from the catalog of the sandbox,
  so a table that is not allowed is never named. `docs/agents.md` has a section A failed query.
- Catalog search (#193). `ldp search WORDS` and the `search_catalog` tool of `ldp mcp` rank the tables for some words or a
  whole question and say why each one came up. A table is read by its name, description, owner, layer and grain and by
  the name and description of each of its columns, as `ldp run` and `ldp gold sync` wrote them into the Iceberg table.
  The words are ranked with BM25 from the standard library, so the search needs no model, no network and no extra, it
  reads table metadata and no row, and it matches words and not meanings.
- Search of the rows of a table (#194). `ldp search --table NAME` and `search(query, table=..., config=...)` read the text
  columns of a table at its current snapshot and rank its rows for some words. DuckDB's `fts` extension does it when it
  is installed and a BM25F in the standard library does it when it is not, and nothing is ever downloaded. The
  restaurants and the menu items of the restaurant example now have a `description` column, which this search reads
  with their other text columns.
- `ldp ask` (#195, #197). `ldp ask QUESTION` and `ask()` give a model seven of the ten tools of `ldp mcp`, or six with `--no-rows`, which leaves out `sample_rows`, and run
  each call that it makes through `LakeTools.call`, so the statement guard, the sandbox, the allowlist, the row cap, the timeout and
  the audit apply as they do for `ldp mcp`. LDP then runs the SQL of the answer, or its metric query, itself and prints
  the SQL, the rows of its own run and the answer. The tables are read at the snapshots of the current release, or as
  they are now with `--live`. `--no-rows` sends no cell value to the model, `--record` saves the responses of a model as
  a cassette and `--replay` answers from one with no key, no network and no `anthropic` package. A run writes a
  transcript to `<warehouse>/.ldp/ask/`. The default model is `claude-opus-5-5` at effort `medium`.
- Grounding on the gold contracts (#196). `ldp ask` puts a context pack at the start of its first message, one block for
  each table that it serves, the gold tables first, with the description, layer, owner, grain, primary key, columns,
  metrics, join keys, accepted values and latest quality verdict of the table. `--layers` names the layers to serve,
  `gold,silver` by default, and a table that has no layer is served too. `--context-tokens` caps the pack, at 20000
  tokens by default, which it estimates as the bytes over 3. `ldp search` and `search_catalog` list the gold tables before the
  silver and bronze ones.
- `ldp ask-eval` (#198). `ldp ask-eval QUESTIONS.jsonl` scores `ldp ask` on a set of questions by execution accuracy and
  reports the accuracy, the accuracy on the first try, how often a question with a failed query was right in the end, the
  attempts, the tokens, the estimated cost and the latency, with `--live`, `--record` and `--replay`.
  `examples/ask/eval` holds 55 questions, 54 about the rides, the robot episodes and the restaurant and one that asks to
  read a file, and cassettes that a script wrote, so no model produced them and a replay scores 55 of 55 by construction.
- `make demo-ask` and the ask guide (#199). `make demo-ask` builds what it asks about, which is the rides when
  `ldp_demo/rides.json` is missing, the robot episodes and, when the `dbt` and `excel` extras are installed, the
  restaurant gold layer. It finds a table with `ldp search`, asks three questions with `ldp ask`, which are a metric, a
  query that fails and is corrected, and a DELETE that the guard refuses, as the scripted answers play them, and
  replays the questions of the evaluation set about those lakes. With no `anthropic` package or no credentials it
  answers from the cassettes in `examples/ask/demo/cassettes`, which a script wrote, and prints
  `replayed, no model was called` on each question. `ASK_MODE=replay` never calls a model, and `make demo-all`
  runs the demo that way. `docs/ask.md` walks through the same commands on the restaurant example, and
  `tests/test_docs_ask.py` runs them offline. `docs/design/saas_architecture.md` now says that the local analyst ships
  in 0.1.8 and that its Phase 5 builds the hosted one.

### Changed

- `DuckDBSandbox.tables_in` reads a table name in any case, as DuckDB does, and finds a table by its pinned view (#195). A
  report query that names a table in capitals now lists that table among the tables that it read, where it listed none.
- A table that declares no layer takes its layer from the start of its name (#196). After the layer of its config, its
  `ldp.layer` and a namespace called `bronze`, `silver` or `gold`, a name that starts with `bronze_`, `silver_` or
  `gold_` now tells the layer, so `list_tables`, `describe_table`, `ldp mcp --layer`, `ldp search` and the context of
  `ldp ask` report a table that is called `gold_orders` as a gold table. `ldp gold list` decides the layer as before.

## [0.1.7] - 2026-12-10

Milestone 0.1.7 Data Science Insights, see `docs/roadmap.md`. An insight is a dataset config that names a template,
the tables that it reads and its parameters, and `ldp run` writes it as a gold table that has a contract and passes
quality checks. There are seven templates, which are `activity`, `churn`, `retention`, `sessions`, `funnel`,
`reply_rate` and `churn_training`, and `ldp insights list`, `show` and `render` say what each one takes and print its
SQL. A `JSONL` source loads the events of an app one day at a time into a partitioned table, `ldp datasets pin` and
`ldp datasets export` keep and hand over a churn training set whose split never moves, `ldp profile` shows what each
column of a table holds, and a marimo notebook goes on to a first model. The guide is `docs/insights.md`, and
`make demo-insights` runs the example. The release tag for this version is `v0.1.7`.

### Added

- Insight templates (#183). A dataset config can say `metadata.insight` where it would say `metadata.source`. It names a
  template, the config of each table that the template reads and a value for each parameter, and `Config.from_dict`
  expands it into a `DUCKDB` source with `inputs` and the rendered SQL, so `ldp run`, `ldp plan`, `ldp query`,
  `ldp gold build`, workflows, monitors and `ldp status` run it with no change. A parameter has a kind, which is
  `column`, `choice`, `integer`, `number`, `boolean` or `string`, and the kind decides how a value is written into the
  SQL, so no value can end the query that it is in. The contract and the quality checks of the template go under the
  `docs` and the `quality` of the config, a failing check holds the run back with exit status 3, and a target with no
  `write_mode` overwrites its table. The `activity` template counts the events and the active entities of each period
  and marks the latest period as not complete. `ldp insights list`, `show` and `render` list the templates, say what one
  takes and returns, and print the SQL that `ldp run` gives to DuckDB, and `register_template` adds a template of your
  own.
- Churn and cohort retention (#184). The `churn` template says for each period how many of the entities that were active
  in the period before were not active in this one, and `retention` follows each cohort, which is the entities that were
  first active in the same period. Both take `entity`, `time`, `grain` and `min_events`, and both leave out the latest
  period. `examples/restaurant/insights` has `churn_rate.json` and `cohort_retention.json` on the orders, and for every
  complete month `churn_rate` gives the numbers of the dbt model `churn_by_month` and of the `churn_rate` metric.
- Client events (#185). The new source format `JSONL` reads files of newline-delimited JSON, one event on each line, and
  `columns` fixes the type of a column in every file. A day is a window, so `ldp backfill` loads the days that are
  missing and skips a day that has run. The route `JSONL` to `ICEBERG` writes a table that is partitioned by
  `day(event_ts)`, so an event that arrives after midnight lands on the day it happened. `generate.py --events` and
  `examples/restaurant/events/app_events.json` are the example.
- Sessions, a funnel and reply rates (#186). The `sessions`, `funnel` and `reply_rate` templates read a table of events.
  A session is a run of the events of one entity with no gap of more than `gap_minutes`, a funnel counts the sessions
  that reached each step of an ordered list, in order, and `reply_rate` counts the messages that were answered within
  `within_minutes`. An event that was delivered twice counts once. A parameter can be a list of strings, which is the
  new kind `strings`, and it can name another parameter that it may not equal.
- A churn training set (#187). The `churn_training` template has a row for each entity that was active in a period, as
  of the start of the next one, with five features that are worked out from the events before that moment, the label
  `churned`, and a `split` that belongs to the entity. The split is `md5_number_lower` of the seed and the entity,
  modulo 100, so an entity is in the same split in every period and every run, and later events never move it.
  `ldp datasets pin` keeps a version of each split. The roadmap named `md5_number`, which is a signed number on DuckDB
  1.1 and an unsigned one on 1.5 and 2.0, and `md5_number_lower` is an unsigned 64-bit number with the same value on all
  of them.
- A churn notebook (#188). `examples/restaurant/notebooks/churn.py` is a marimo notebook that goes from the churn and
  retention tables to a first model of who churns. It scores a rule that is written in SQL on the test split and, when
  scikit-learn is installed, a logistic regression. The same file runs as a script with `--workdir`, prints five lines,
  the sizes of the two splits and the scores, and exits with 0, so the test job of CI runs it. `make notebook` opens it
  in the marimo editor and `make notebook-ipynb` writes a Jupyter copy. It needs the `notebook` extra and no other.
- Table profiles (#189). `ldp profile CONFIG` prints the type, the share of nulls, the approximate number of different
  values, the smallest and the largest value, the mean and the quartiles of each column of a table, with `--json`,
  `--snapshot ID` for an earlier snapshot and `--dataset NAME@vN` for a pinned version. The `profile_table` tool of
  `ldp mcp` gives an agent the same profile in the sandbox, with its audit record.
- `make demo-insights`, the insights guide and the contract (#190). `examples/restaurant/run.py --layer insights` loads
  the orders and three days of app events, one of them asked for again and skipped, runs the six insights, pins the
  churn training set and exports its train split as a CSV file, offline and with no dbt. `make demo-all` runs it.
  `docs/insights.md` is a Learn chapter on the restaurant example, in nine parts, and every command in it runs in the
  test suite. `docs/design/v0_1_7.md` is the contract of the milestone, with a table of what is implemented, and
  `docs/api.md` documents the entry points of the insights and the profile modules.

## [0.1.6] - 2026-12-07

Milestone 0.1.6 Business Intelligence Reporting Dashboarding, see `docs/roadmap.md`. A report is a JSON file that names
the tables it reads, the queries it runs and the blocks it shows, and its tiles can name the metrics of the gold layer.
`ldp report build` writes it as one HTML page that opens with no server, or a folder of reports as a site, every report
shows a data health panel from `ldp status`, and `ldp report send` delivers it to Slack, a webhook or a file once for each
window. A workflow can send a report every morning, a CSV source can be an https address so that a Google Sheet stays in
sync, `ldp dashboard` serves a local page in the browser, and a page of recipes opens the gold DuckDB file in Superset,
Metabase and Evidence. The guide is `docs/reporting.md`, and `make demo-bi` runs the example. The release tag for this
version is `v0.1.6`.

### Added

- Reports (#169). A file of the new kind `Report` names in `metadata` the `tables` that it reads, the `queries` that it
  runs and the `blocks` that it shows, which are `kpi`, `bar`, `line`, `table` and `text`. A `kpi`, a `bar` or a `line`
  shows a query or names a metric of `metrics.json`. `ldp report check` checks a report or a folder of reports and runs
  every query and every metric block on the tables of the current gold release, on the release that `--release` names, or
  on the tables as they are with `--live`. The queries run in the sandbox of `ldp mcp`, so each one goes through the
  statement guard, with a row cap of 10,000 rows and a timeout of 30 seconds unless the report says otherwise. A query
  can use `$window_start` and `$window_end`, which are the window in the time zone of the report, and the parameters that
  the report declares, and DuckDB binds every value. `ldp schema --kind Report` prints the JSON Schema, and
  `DuckDBSandbox` takes a time zone and named parameters and can read a table as of a snapshot.
- One page for a report (#170). `ldp report build REPORT --window W --out PATH` writes a report as one HTML page, as
  Markdown with `--format md` or as JSON with `--format json`. The page opens with no server and loads nothing, its charts
  are inline SVG with a table of their values under each, and its policy allows no script. A number reads the same in a
  tile, a chart and a table, through the formats `integer`, `number`, `number:N`, `percent:N` and `currency:CODE`. Two
  builds over the same snapshots are the same text except for the line with the time of the build. A build is a run for
  the sinks of `metadata.observability`, with the event `report.rendered`, and `ldp runs REPORT` lists it.
- Data health and freshness (#171). Every report shows a data health panel with one row for each table that it read,
  from `ldp status`. A row has the last run of the pipeline that writes the table, the checks that passed out of the
  checks that ran with the names of the ones that failed, and what the freshness monitor of its SLA says.
  `metadata.freshness` is a gate. With `on_stale` set to `warn` a banner names the stale tables, and with `block` nothing
  is written, the event `report.held` is recorded and `ldp report build` exits with 3, the status of a data gate, so that
  a scheduler does not retry it. `ldp status --json` has `failing_checks` for each run.
- A site (#172). `ldp report build FOLDER --window W --out SITE` builds every report file of a folder. A report is a page
  at `SITE/<identifier>/<window start>.html` and the same bytes as `latest.html`, and `index.html` has a card for each
  report with a badge, which is `fresh`, `stale`, `not checked`, `held` or `failed`. Every link is relative, so a copy of
  the folder works from `file://`, a shared drive, a bucket and any static host, and `SITE` can be a path, `file://`,
  `s3://` or `gs://`. A report that does not build is a card that says why and the others still build, and the exit
  status is 1, or 3 when the only problem is a held report. A build deletes nothing.
- Delivery (#173). `ldp report send REPORT --window W` runs a report and sends it to each destination of
  `metadata.delivery`. A `slack` destination gets one Block Kit message, a `webhook` gets the JSON of the build, and a
  `file` gets the page, written to a path, `s3://` or `gs://`. A report is delivered once for each window and
  destination. The `report.delivered` events in the sinks of the report say what was sent, a second send is a
  `report.skipped_duplicate` event, and `--force` sends again. `--dry-run` prints each payload and sends nothing. The
  address of a destination is only in its environment variable and in no log, event, error or dry run. A post that gets
  HTTP 429 or a 5xx answer is sent again, up to 3 times by default.
- A Google Sheet that stays in sync (#174). The `path` of a `CSV` source can be an `https://` address, so a Google Sheet
  that is shared by link loads into an Iceberg table, and a config with `write_mode` `upsert` and `"schedule": "@daily"`
  keeps it in sync under `ldp schedule tick`. The download sends no credentials, follows at most 5 redirects that all go
  to https, stops at `max_bytes` (50 MiB by default) and at `timeout` (30 seconds by default), and refuses a web page,
  which is what a sheet that is not shared answers. A config whose address has a user name, a password or a secret in its
  query is refused. The recipe is in `docs/recipes.md`.
- Reports on a schedule (#175). A workflow task of the new kind `report` builds a report for the window of the run, and
  sends it when `send` is true, so a report goes out on `ldp schedule tick` or after the `gold` task. `metadata.after`
  names the pipelines that a send waits for. A send that finds one of them with no published run for the window is held
  with `report.held` and exit status 3, and the next tick sends it once the data is there. A window that was sent is not
  sent again by `ldp workflow run` or `ldp backfill`, and `ldp workflow plan` reads the report and checks its delivery.
- BI tools (#176). `ldp gold duckdb --views` writes a view of each gold table in place of a copy, for tables that are too
  large to copy. It needs the iceberg extension of DuckDB and never downloads it. `docs/bi_tools.md` has a recipe for
  Superset, one for Metabase and one for Evidence, and each says the date and the versions of the last time that it was
  run by hand.
- The dashboard (#178). `ldp dashboard --config PATH` serves a local page on 127.0.0.1 with four pages, Tables, SQL,
  Reports and Health. It is a marimo notebook that ships in the package, and it needs the new `notebook` extra, which
  installs marimo, Altair and DuckDB. Every query that a person writes goes through the sandbox of `ldp mcp`, and its
  audit records are named `dashboard.query`, `dashboard.list_tables` and so on, because `LakeTools` takes a
  `tool_prefix`. The guide is `docs/dashboard.md`.
- The restaurant reports and `make demo-bi` (#179). `examples/restaurant/run.py --layer bi` builds the gold tables,
  checks two reports, builds them into a site, sends `daily_sales` once to a stub of Slack, skips the second send, and
  writes `gold.duckdb`. `examples/restaurant/webhook_stub.py` is the stub, a server of the standard library on 127.0.0.1
  that answers `ok` as Slack does. `make demo-bi` runs the layer offline in a few seconds, it needs the `dbt` extra, and
  `make demo-all` includes it.
- The reporting guide, the contract and a recipe (#181). `docs/reporting.md` is a Learn chapter on the restaurant example, in
  nine parts, and every command in it runs in the test suite. `docs/design/v0_1_6.md` is the contract of the milestone,
  with a table of what is implemented. `docs/recipes.md` has a recipe that builds a report from Python.

### Changed

- The alerts of `ldp monitor` are sent again after HTTP 429 or a 5xx answer, up to 3 times by default, because the
  reports and the alerts use the same sender, `local_data_platform.notify` (#173).
- `Report` is no longer a reserved kind. It is registered, so `ldp plan` checks a report file and the readers of dataset
  configs leave it alone (#169).

### Fixed

- Native views, the sandbox of `ldp mcp` and the views of `ldp dbt` find the rows with a NaN in a file that pyiceberg
  wrote, on DuckDB 2.0.1 (#177). DuckDB 2.0 does not find them unless the scan or the setting `parquet_can_have_nan` says
  that the file can have NaN, because pyarrow leaves NaN out of the minimum and maximum of a row group, so a filter such
  as `isnan(x)` found no row. The scans pass `can_have_nan => true` where DuckDB has the setting, and the sandbox sets it.
- `snapshots()` and `files()` give their documented columns on DuckDB 1.4, 1.5 and 2.0, which report different columns
  (#177).

## [0.1.5] - 2026-11-20

Milestone 0.1.5 Monitoring, see `docs/roadmap.md`. A table can say how fresh, how big and how stable it should be,
and which business number must stay above a floor. `ldp monitor` checks it between runs, an alert goes to Slack, a
webhook or a file when a monitor changes state and again when it recovers, and `ldp status` shows every pipeline on one
screen. Nothing needs a server, and a laptop can run it from cron or launchd. The guide is `docs/monitoring.md`, and
`make demo-monitor` runs the example. The release tag for this version is `v0.1.5`.

### Added

- SLA settings (#158). A config can say how fresh, how big and how stable its table should be in an optional
  `metadata.sla` block, with a `freshness`, a `volume` and a `schema` section, and a `metrics` section that #162 adds.
  A bad block is reported with its JSON path and the config does not load. `ldp schema` describes the block, `ldp plan`
  prints it as one line, `Config.sla` returns it with its defaults applied, and the spec hash leaves it out, so editing
  it changes nothing about a run.
- `ldp monitor` and the freshness monitor (#159). `ldp monitor CONFIG` checks the SLA of a config, or of every dataset
  config of a folder, and prints one line for each monitor. Freshness is the age of the table from the metadata of its
  last commit, or from the newest value of `freshness.column`, which the data files carry as upper bounds, so no row is
  scanned. Each look records its results in `_ldp.monitor_results` when the config has an `iceberg` sink, and in
  `.ldp/monitor.jsonl` next to the config otherwise. The command writes to no table and creates no catalog.
- The volume monitor (#160). `volume.rows` checks the rows of the latest published run against `min_rows` and
  `max_rows`, and `volume.change` checks them against the median of the runs before it. The count of a run is its
  `rows_written` in `_ldp.runs` or in the file of the `jsonl` sink, and a change needs 3 earlier runs.
- The schema monitor (#161). It compares the columns of the table with the ones that the previous look kept, and the
  columns of the source in the latest run with those of the run before it. It reports an added column, a removed column,
  a wider type, another type and anything else that the fingerprint of the schema sees. `allow` keeps `added_column` and
  `widened_type` fine, and `on_change` sets the status of any other change.
- Metric monitors (#162). An entry of `metrics` names a metric of the `metrics.json` next to the config, or gives one
  query that returns one number, and says at what `grain` to look at it. The monitor computes the latest complete period
  from the current gold release and checks it against `min` and `max` and against the median of the periods before it. A
  period with no rows, a NULL and too little history are `unknown`, and a metric that is not defined is an `error`.
- Alerts (#163). A config lists channels in `metadata.observability.alerts`, which are a Slack incoming webhook, a JSON
  webhook and a file, and one notifier, `local_data_platform.notify`, sends to them. `ldp monitor` sends an alert when a
  monitor changes state, once for each change, and one when it recovers. A run that fails or that a quality check
  blocks sends one too, and a `monitor.heartbeat` ping follows each look when a channel asks for it. `ldp alert test`
  sends a test message to each channel. The URL of a channel is read from an environment variable that the config
  names, and an alert has names, counts and times and never a row. The page is `docs/alerts.md`.
- `ldp status` (#164). It prints one row for each pipeline of a config or a folder, the worst first, with its last run,
  the age of its last success, its rows, what the four monitors say now, the checks that failed in the last 7 days and
  its open alerts. It records no result and sends no alert. `--json` prints the rows, `--html FILE` writes one page that
  needs no network, and `monitoring.status.rows` returns the rows to Python.
- SLA status for agents (#165). `describe_table` of the MCP server gives the SLA verdict of a table, from the latest
  results that `ldp monitor` stored, or from freshness worked out at that moment when it has none.
- Retention for the history (#166). `ldp maintain CONFIG --system` trims `_ldp.runs`, `_ldp.quality_results`,
  `_ldp.monitor_results` and `_ldp.audit`. It deletes the rows older than `--keep-days` days, which is 90 by default,
  a whole UTC day at a time, then expires snapshots and finds orphan files, and it is a dry run unless `--apply` is
  given.
- The monitoring guide and `make demo-monitor` (#167). `docs/monitoring.md` is a chapter on the restaurant example
  whose commands run in the test suite. It has a cron and a launchd recipe that looks every 15 minutes, a Healthchecks.io
  heartbeat, and a plain account of what a monitor on a laptop cannot do. `make demo-monitor` runs
  `examples/restaurant/run.py --layer monitoring`, which watches the orders through a late table, a short batch, a new
  column and a revenue drop, resolves them with a fresh night and shows `ldp status`. `generate.py --monitoring` writes
  the same nights as files, and `make demo-all` runs the demo.

### Changed

- Exit status 2 is the SLA breach, which `ldp monitor` reports when a monitor is in `error` (#159). It had been
  reserved for this since 0.1.3.
- `Config.from_json` keeps the file that it read in `source_path`, so that an alert can name the `ldp status` to run
  (#163).

## [0.1.4] - 2026-10-28

Milestone 0.1.4 Self Serving Gold Layer, see `docs/roadmap.md`. The gold layer is for people who are not engineers.
Every gold table says who owns it, what it means, what one row is and what each column holds, all the gold tables are
published together as one release, and a number such as the average ticket is defined once. People get the tables as a
catalog page, an Excel file and one DuckDB file, and an agent can be limited to the gold tables. The guide is
`docs/gold.md`, and `make demo-gold` runs the example. The release tag for this version is `v0.1.4`.

### Added

- Gold table contracts (#142). A config can carry the contract of its table in `metadata.docs`, with a layer, a
  description, an owner, a grain, a primary key, a description of each column, tags and a refresh. Each run writes it
  into the Iceberg table in one metadata-only commit that adds no snapshot. A gold table that has a column with no
  description, or a description of a column that it does not have, is stopped before anything is written, with exit
  status 3. A model that `ldp dbt build` publishes to the `gold` namespace is a gold table and needs a description, an
  `owner` and a `grain`, and `ldp dbt init` writes one. `ldp gold sync` writes the contract of a config into an
  existing table.
- SQL gold models and `ldp gold build` (#143). The `DUCKDB` source takes `inputs`, a list of dataset configs whose
  Iceberg tables it registers in memory, and `query_file`, so that a gold table can be one SQL file over other tables. A
  query that reads a table that is not listed fails, so `inputs` is the whole lineage, and the run events and the
  OpenLineage event list every input. `ldp gold build DIR` builds the gold tables of a folder in the order of their
  inputs, refuses a cycle, stops at the first blocked gate with exit status 3, and checks the tables that something
  else builds.
- Gold releases (#145). `ldp gold build` cuts a release of the gold tables when every one of them passed its gate. A
  release names the snapshot of each table, is written whole, and keeps its snapshots from expiry, so readers that read
  a release see tables from one build. `ldp gold releases` lists them, `ldp query --release` reads one, and a `gold`
  task runs the build and cuts the release as part of a workflow.
- A gold catalog (#148). `ldp gold list`, `show` and `docs` give a catalog of the gold tables, with what each one
  means, who owns it, what one row is, how fresh and healthy it is and which release it is in, as text, as one
  self-contained page that needs no network, or as Markdown. `ldp mcp` returns the layer, description, owner and grain
  of each table and the contract of a table, and takes `--layer gold` to serve only the gold tables.
- Metrics defined once (#149). A `metrics.json` defines semantic models over gold tables and the metrics made of their
  measures. `ldp metrics list`, `validate` and `query` read it, `ldp gold build` checks it before it cuts a release, and
  `ldp mcp` has the tools `list_metrics` and `query_metric`. A ratio is a sum over a sum, and a value that a person
  gives is bound as a parameter and never becomes SQL.
- Files for people (#153). `ldp gold export` writes a gold table as a CSV, Parquet, JSONL or Excel file, with the
  contract of the table on a second sheet of the Excel file. `ldp gold duckdb` writes the gold layer as one DuckDB file
  with a comment on every table and column, a `_catalog` table and a `_metrics` table, and `ldp gold build --duckdb`
  keeps it current. All read the current release by default. `ldp datasets export` writes CSV too.
- The restaurant data mart and `make demo-gold` (#154, #155). The gold tables are `gold_daily_sales`,
  `gold_menu_item_weekly`, `gold_restaurant_scorecard` and `churn_by_month`, each with an owner and a gate, and
  `config/metrics.json` defines `revenue`, `orders`, `avg_ticket`, `avg_rating`, `churn_rate` and `active_customers`.
  The demo stops a faulty week of orders at the gate, with each failed check named and exit status 3, loads the week
  without the faults, builds with dbt, cuts a release, asks for a metric, and writes an Excel file, a DuckDB file and a
  catalog page. The daily workflow of the example has a `gold` task, so a night that passes its gates cuts a release.
- The recipe Monthly churn from an orders table, in `docs/recipes.md` (#154).
- The gold layer guide, `docs/gold.md`, whose commands run in the test suite through the shared block runner in
  `tests/docs_runner.py`, with a section for people who are not engineers, and a Gold layer section in the README (#156).

### Changed

- The restaurant example's `revenue_by_restaurant_day` model is now `gold_daily_sales`, with the average ticket, the city
  and the cuisine added (#155), and `churn_by_month` has the new column `active_customers` (#154).
- The checks of the orders configs of the restaurant example gained `accepted_values` on `restaurant_id` and `unique` on
  `order_id` with `updated_at`, so a file with a restaurant that does not exist or an order that is in it twice is
  stopped before anything is written (#155).

### Fixed

- `ldp mcp` and the code under the metrics, the engine and the dbt sources work with DuckDB 2.0 (#152). DuckDB 2.0 refuses
  other work on a connection while the result of `execute()` is not read to its end, and the five places that read one
  row with `fetchone()` now read the whole result.
- The guard of `ldp mcp` let a write inside a CTE through on DuckDB 2.0, which parses `WITH x AS (DELETE ...) SELECT ...`
  as a `SELECT` and runs it, as it does for `INSERT`, `UPDATE` and `COPY` inside a CTE (#152). The guard now has DuckDB
  serialize a text that has the keyword insert, update, delete, merge or copy, and rejects it unless every query node in
  it is a select, a set operation or a CTE.
- `describe_table` of `ldp mcp` no longer calls the latest run of a released table running, because the `release.cut`
  event of the release was the last event of the table (#148).
- `python -m local_data_platform.mcp_server` leaves the logging of the process as it found it when it returns (#151).

## [0.1.3] - 2026-10-16

Milestone 0.1.3 Orchestration, see `docs/roadmap.md`. The lakehouse runs itself on a laptop. Pipelines, dbt models and
maintenance are declared once in a workflow file and run for the right time window, on a schedule from cron or launchd
with no service, or from Airflow 3. Backfills and retries reuse the idempotency keys, so no window is loaded twice. The
guide is `docs/orchestration.md`, and `make demo-orchestration` runs the example. The release tag for this version is
`v0.1.3`.

### Added

- Spec kinds. Every JSON file can say what it is with `kind` (`Pipeline`, the default, or `Workflow`), `ldp schema --kind`
  prints the schema of a kind, `ldp plan` checks each file as its kind, and `ldp run` accepts a config that has `apiVersion`
  (#130). A config has the same spec hash with and without `"kind": "Pipeline"`.
- `ldp run` takes `--window`, `--idempotency-key`, `--run-id`, `--attempt` and `--json`, so cron, Airflow or a shell script
  can run and retry a window without loading its rows twice, and every command follows one exit-code table (#131).
- Window-aware configs (#133). A config can say `metadata.schedule` and `metadata.window`, a source path can name the file
  of a window with `{window_start:%Y-%m-%d}`, a window column selects the rows of a window and, with the write mode
  `overwrite`, replaces only them, and `yesterday`, `last-week` and `last-month` work as windows. Three daily windows over
  one file that holds three days of rows used to write 9 rows and now write 3. `cronsim` is a new dependency.
- A staged run looks for its idempotency key in the whole history that the table still holds before it reads its source, so
  a window that ran weeks ago is skipped without being read, and `etl.batch_search` makes long backfills safe (#134).
- Workflow files. A workflow lists pipelines and maintenance tasks with their dependencies, and `ldp workflow plan` and
  `ldp workflow run` check it and run it for a window, with failure isolation, resume by idempotency key and a ledger of
  events next to the file (#135). The task kinds come from a registry.
- A `dbt` task runs a dbt project for the window of the run, with `window_start` and `window_end` as dbt variables. Failing
  data tests are a data gate with exit status 3, and a window that was already built is skipped (#136).
- Task retries. A workflow, and each task of it, can set `retries`, and a task that fails with an error that another attempt
  may fix runs again with the same run id and the same idempotency key. `ldp runs` shows the last attempt of each run, and
  `--attempts` shows them all (#137).
- `ldp backfill` runs a workflow, or a dataset config with a window, for every window of a range. A window whose keys are
  already on the tables is skipped, so a backfill that stopped is resumed by running the same command again. `--replace`
  writes each window again under a replace key, and `--dry-run` lists the windows with their keys and states (#138).
- `ldp schedule tick` runs every window that is due and not done for every workflow and dataset config under a folder, then
  exits, so cron or launchd can call it every 5 minutes. A window that failed is run again by the next tick as the next
  attempt of the same run. `ldp schedule list` shows the next fire, the last window and the missed windows, and
  `ldp schedule install --print cron` or `--print launchd` prints the recipe (#139).
- `LdpRunOperator` in `local_data_platform.integrations.airflow` runs a config as an Airflow 3 task, with the data interval as
  the window, the try number as the attempt and a stable run id, so an Airflow retry carries on the run and a backfill over a
  published day writes nothing. A data gate fails the task without a retry. The guide is `docs/airflow.md`, and it also
  shows a BashOperator recipe (#140).
- The orchestration layer of the restaurant example and `make demo-orchestration`. Three nightly drops, with a bad row in the
  third, are backfilled by the daily workflow, which loads two days and is held back by a data gate on the third. After the
  fix the same command runs only the third, a third run skips every day, and `ldp schedule tick` loads the fourth night.
  The `models` task runs when the `dbt` extra is installed, and the demo prints a skip line when it is not. The daily drops
  now carry the `order_ts` of their order on each order line (#141).
- The orchestration guide, `docs/orchestration.md`, whose commands run in the test suite through the shared block runner in
  `tests/docs_runner.py`, and an Orchestration section in the README (#141).

### Changed

- A quality check that blocks a write makes `ldp run` exit with 3 and not 1, so a scheduler can retry 1 and never retry 3
  (#131).

### Fixed

- Two processes that open a new SQL or local catalog at the same moment no longer crash with `table iceberg_tables already
  exists` or an `IntegrityError` (#131). With the fix, none of 80 runs of two processes crashed, where 3 of 80 had.
- A key that a rival publishes between the search for it and the staging of a write is found, and no longer published twice
  (#131).
- A window that ran 8 days ago is skipped and no longer published again, and a batch of 520 hourly windows no longer fails
  at the 501st (#134).

## [0.1.2] - 2026-10-13

Milestone 0.1.2 Warehousing, see `docs/roadmap.md`. dbt models run over LDP's Iceberg tables in DuckDB and get
tested and documented, and the models you mark are published back to Iceberg as versioned tables. Excel files
become a source, monthly customer churn is the worked example, and concurrent appends are safe on pyiceberg 0.11.
The guide is `docs/warehousing.md`. The release tag for this version is `v0.1.2`.

### Added

- `ldp dbt` runs a dbt project over LDP's Iceberg tables and publishes the models marked `ldp_publish` back to
  Iceberg (#45, #57). `init` writes a project that builds as soon as its sources exist. `build` registers the
  sources, runs dbt and publishes after a successful build. `test` and `docs` register the sources and publish
  nothing, and `exec` runs any other dbt command. Nothing is published unless dbt exited with 0, so a failing model
  or data test publishes nothing. Table and view models overwrite, and incremental models with a `unique_key`
  upsert. `dbt_layer.register_sources` makes every Iceberg table that LDP knows about a dbt source in a DuckDB build
  file, as a view over the table's current snapshot, or as a copy when DuckDB's `iceberg` extension is not
  installed. The design is in `docs/design/warehousing.md`.
- The `dbt` extra (dbt-core 1.12 with dbt-duckdb 1.11), the `dbt` pytest marker, a `dbt` CI job and
  `make dbt-test` (#57). dbt is not part of the `dev` extra.
- The `DUCKDB` source format and the `DuckDBToIceberg` route, which publish a DuckDB table, or the result of one
  `SELECT` query, to Iceberg with the same quality checks, run events and snapshots as any other source.
- The `XLSX` source format, which reads one sheet of an Excel workbook into a CSV file (`ExcelToCSV`) or an Iceberg
  table (`ExcelToIceberg`), and the `excel` extra (#48). `sheet` and `header_row` pick the sheet and the row that
  holds the column names.
- `ldp query` reads an older version of a table with `--snapshot` and `--as-of`, and joins the tables of a folder of
  configs or of several configs. `local_data_platform.lake.open_lake` does the same from Python.
- The restaurant example in `examples/restaurant`, with monthly customer churn in dbt, a batch of late orders and
  time travel (#47), and `make demo-warehouse`, which runs it offline in about 25 seconds. A customer churns in the
  month they stop ordering.
- The warehousing guide, `docs/warehousing.md`, whose commands run in the test suite through the shared block runner
  in `tests/docs_runner.py`, and a "Transform with dbt" section in the README.

### Fixed

- Several processes appending to one table at once no longer lose batches on pyiceberg 0.11
  (#88). A direct `append` whose commit the catalog refuses reloads the table and runs again
  after a random backoff, up to `CommitPolicy.max_publish_attempts` tries (6 by default) or
  `deadline_s`, then raises a `CommitConflict` that names the table and the number of tries.
  `WriteResult.attempts` reports the tries. An unknown commit outcome, an overwrite and an upsert
  are not retried. In a test with 8 processes appending 10 rows 5 times each, 51 of 401 rows
  landed before the fix on pyiceberg 0.11.0, and all 401 land now. pyiceberg 0.12 already
  retried inside its own commit.

## [0.1.1] - 2026-10-12

The first release since 0.1.0. It brings together two pieces of work that were never released on
their own. The hardening work (contract `docs/design/v0_1_1.md`) gives one package, correct and
idempotent writes, data quality checks, local SQL and a green CI. The platform work (contract
`docs/design/v0_1_1_platform.md`) is "multi-writer, any catalog, object storage, agent-ready",
Phase 1 of `docs/design/saas_architecture.md`, and was drafted as 0.2.0. Its features work from
Python and from the new `ldp` subcommands. See [Not done yet](#not-done-yet) for what is still
missing.

From now on the package version follows the milestones in `docs/roadmap.md`, from 0.1.2
Warehousing to 0.2.0 Cloud Integration. The deprecations below end in 0.2.0. The release tag for
this version is `v0.1.1`. (A `release-v0.1.1` git tag from 2024-10-30 points at older code. The old
work-in-progress branch from 2025-01 was named `v0.1.1` too, and is now `archive/v0.1.1-wip`.)

The project is now MIT licensed throughout. The `LICENSE` file was already MIT, but it named the
wrong copyright holder, and the package metadata said Apache-2.0.

### Added

- Write modes for Iceberg targets: `append`, `overwrite` (replaces the table's rows, so re-runs
  are idempotent) and `upsert` on configured `join_cols`. `Iceberg.put` returns a `WriteResult`
  with row counts before and after, and the snapshot ID.
- Partitioned Iceberg tables from `partition_by` in the config: `identity`, `year`, `month`,
  `day`, `hour`, `bucket[N]` and `truncate[W]`.
- Time travel: `Iceberg.snapshots()` and `Iceberg.get(snapshot_id=...)`, plus `row_filter`,
  `selected_fields` and `limit` on reads.
- Schema evolution: new columns in a batch are added to the table by name.
- A `quality` module with `row_count`, `not_null`, `unique`, `accepted_values`, `range`,
  `freshness` and `schema` checks. They run before the write, and with `on_failure: fail` a failed
  check raises `DataQualityError` and nothing is written.
- `DuckDBEngine` in `engine.duckdb` for SQL over Iceberg and Arrow tables (the `[duckdb]` extra).
- A pipeline registry and factory: `register_pipeline`, `create_pipeline(config)` and
  `registered_pipelines()`. An unknown route raises `PipelineNotFound` listing the registered ones.
- `Pipeline` built by composition from a source, a target, transforms and checks, returning a
  `PipelineResult`. New built-in `IcebergToParquet`.
- The `ldp` command: `run`, `pipelines`, `snapshots`, `query` and `demo`.
- `ldp demo`, an offline end-to-end walkthrough on deterministic synthetic data.
- `Config.from_json`, which resolves the config's paths against the config file's folder, and
  `resolve_path`.
- `github.get_item` and an exception hierarchy under `LDPError`.
- `CHANGELOG.md`, `docs/quickstart.md`, `examples/README.md` and
  `docs/design/factory_registry.md`.
- Tests for packaging (version, no import-time side effects, src-only layout) and for every
  example config.
- Makefile targets `install`, `lint`, `test`, `demo`, `build`, `smoke`, `docs`, `serve-docs`,
  `clean` and `all`.
- Experimental Spark support in `engine.spark`: `SparkEngine` (PySpark, the new `spark` extra, plus
  a JDK 17+) and `ScalaSparkJob`, which runs `spark/IcebergJob.scala` with scala-cli. Both open the
  same SQLite catalog as pyiceberg. Their integration tests are opt-in (`LDP_RUN_SPARK=1`) and not
  run in CI. See `docs/spark.md`.
- `LocalIcebergCatalog.close()` (also a context manager) and `LocalIcebergCatalog.database_path()`.
- Pluggable catalogs: `catalog.provider.create_catalog(spec)` with the `local` (the default), `sql`,
  `rest` and `glue` types, `register_catalog_type` for your own, and `catalog_namespace`. Configs
  name environment variables for tokens, credentials and passwords (`token_env`, `credential_env`,
  `password_env`, `properties_env`). Literal secrets in a spec are rejected, and reprs and logs
  redact secret-looking keys. `Iceberg(..., catalog_obj=)` takes an existing catalog object.
- Object storage: `local_data_platform.fs` (`filesystem_for`, `open_input`, `open_output_atomic`,
  `exists`) over `pyarrow.fs`. CSV, Parquet and JSON accept `s3://` and `gs://` paths, and `s3://`
  honours `AWS_ENDPOINT_URL_S3` and `AWS_ENDPOINT_URL`.
- The staged publish protocol in `format/iceberg/commit.py`: `CommitContext` (with
  `CommitContext.create`), `CommitPolicy`, `StagedWrite`, `branch_name`, `ensure_base`,
  `find_commit`, `fence`, `stage`, `publish`, `write_once`, `CommitConflict` and
  `CommitSearchExhausted`. `Iceberg.put(df, mode=None, *, commit=None, overwrite_filter=None,
  policy=None)` uses it when given a `CommitContext`: a re-run with the same idempotency key is a
  no-op (`skipped_duplicate=True`), a concurrent writer causes a rebase and retry, and superseded
  attempts are fenced. `WriteResult` gains `branch`, `idempotency_key`, `attempts` and
  `skipped_duplicate`.
- Run events: `events.RunEvent` and the `NullSink`, `MemorySink`, `JsonlSink`, `OpenLineageSink`,
  `IcebergSink` (the `_ldp.runs` and `_ldp.quality_results` tables) and `MultiSink` sinks, plus
  `read_jsonl`, `read_iceberg_events` and `summarize_runs`.
  `Pipeline.run(mode=None, *, commit=None, sink=None)` emits them, and `PipelineResult` gains
  `run_id`, `idempotency_key`, `published_snapshot_id` and `status`. Config
  `metadata.observability` sets the default sinks. `run_config(..., window=)` writes through the
  staged protocol with a key derived from the config and the window.
- `spec`: `API_VERSION = "ldp/v1"`, `json_schema()`, `validate_spec()`, `spec_hash()`,
  `idempotency_key()` and `plan()`.
- DuckDB reads Iceberg natively with the `iceberg` extension's `iceberg_scan` (streaming, with
  filter pushdown), falling back to the in-memory scan when the extension can't load. Also
  `attach_rest`, `snapshots` and `files`.
- `engine.router`: `estimate_scan_bytes` and `choose_engine`. Nothing calls them yet.
  `engine.spark` gains `spark_catalog_conf_for` for the `local`, `sql` and `rest` catalog types. It reads
  `password_env` and `properties_env` as `create_catalog` does, and every value read from
  `properties_env` is masked wherever Spark settings are shown.
- A read-only MCP server for agents, `local_data_platform.mcp_server`, run with `ldp mcp` (or
  `python -m local_data_platform.mcp_server`). It has `list_tables`, `describe_table`, `query`,
  `sample_rows`, `table_history` and `get_dataset` tools, single-statement `SELECT` guardrails, a
  locked-down DuckDB, row and time caps, a table allowlist, and an audit log written to JSONL and to
  the `_ldp.audit` Iceberg table (`IcebergSink.emit_audit`; `--no-iceberg-audit` turns the table
  off). The table refresh before a query stops at the time cap, and `stale_tables` lists the tables
  it skipped or couldn't load. `examples/agent_client.py` drives it as a scripted agent.
- Reproducible datasets: `datasets.pin`, `load`, `list_versions`, `list_datasets`, `get_version` and
  `export`, with JSON manifests under `<warehouse>/.ldp/datasets/` and a tag on each pinned
  snapshot.
- Temporal quality checks in `quality.temporal`: `monotonic`, `max_skew`, `rate_below` and
  `max_gap`.
- `examples/robot_episodes/`: humanoid-robot episodes and sensor frames in bronze, silver and gold
  tables, temporal checks, a pinned training split, DuckDB queries and an optional Spark aggregate.
- Table maintenance: `maintenance.expire_snapshots` (never past the idempotency floor),
  `find_orphans` and `remove_orphans` (a dry run by default).
- `tools/rest_fixture`: Apache Iceberg's REST catalog test server, run with scala-cli, for the
  opt-in REST catalog tests (`LDP_RUN_REST=1`) and `make demo-rest`.
- Makefile targets for the new features: `demo-robotics`, `demo-agent`, `demo-spark`,
  `demo-rest`, `demo-all`, `spark-test` and `rest-test`.
- The new `ldp` subcommands, registered by each module's `add_cli`: `ldp catalog test`,
  `ldp schema`, `ldp plan`, `ldp runs`, `ldp commits`, `ldp datasets pin|list|export`,
  `ldp maintain`, `ldp mcp` and `ldp spark`. Their modules are imported only when the command line
  may need them, so `ldp --version` and the core commands (`run`, `pipelines`, `snapshots`, `query`
  and `demo`) don't load them.
- `catalog.provider.catalog_database_file` and `require_catalog_database`, and
  `iceberg_from_config(..., must_exist=True)`, which every read-only command uses.
- The `mcp`, `s3` and `glue` extras. The `dev` extra adds `moto[server]` and the MCP SDK.
- The `rest` pytest marker, for REST catalog integration tests that run only with
  `LDP_RUN_REST=1`.
- An opt-in CI workflow, `.github/workflows/jvm.yml`, with `spark` and `rest` jobs on Temurin 17
  and scala-cli. It runs when started by hand, weekly, or on a pull request labelled `jvm`, and its
  jobs never block a merge.
- Docs: `docs/catalogs.md`, `docs/exactly_once.md`, `docs/observability.md`, `docs/agents.md` and
  `docs/robotics.md`, with the platform contract (and its implementation status), the roadmap and
  the SaaS architecture proposal in the site navigation.
- `docs/roadmap.md`, the public roadmap from 0.1.2 to 0.2.0, and a Roadmap section in the README.
- Packaging tests that no `CHANGELOG.md` version heading is newer than the package version, and
  that every "removed in" notice in the code names a later version.

### Changed

- The library lives only in `src/local_data_platform`, so the wheel you build is the code you
  test. The publish workflow builds from the repo root when a GitHub release is published, checks
  that the release tag is exactly `v` followed by the package version (`v0.1.1` here),
  smoke-tests the wheel and uploads it with PyPI trusted publishing, so the repo holds no PyPI
  token.
- `pyproject.toml` uses PEP 621 metadata with the poetry-core backend. Dependencies are declared:
  `pyiceberg[pyarrow,sql-sqlite,pyiceberg-core]>=0.11,<0.13`, `pyarrow` and `requests`, with the
  `duckdb`, `bigquery`, `dev`, `docs` and (experimental) `spark` extras. `pyiceberg-core` is needed for partitioned writes
  with time, bucket or truncate transforms on pyiceberg 0.10 and later.
- Config paths are relative to the config file's folder, and absolute paths work.
- `ParquetToIceberg` is an ingestion pipeline.
- The BigQuery source runs each query exactly once and returns `job.result().to_arrow()`.
  The Google libraries are imported only when needed.
- `Issue` uses the GitHub REST API instead of scraping HTML, and raises `GitHubAPIError` on errors.
- The library no longer configures logging. It uses loggers under `local_data_platform`, and only
  the CLI and the demo add a handler.
- The example report scripts use `Config.from_json` and `create_pipeline` instead of an if/else on
  formats, and their configs use relative paths.
- CI runs lint, tests on Python 3.12 and 3.13 against pyiceberg 0.11.0 and the newest supported
  release, a wheel build with a smoke test, and `mkdocs build --strict`, on pushes and pull
  requests to `main` only.
- The README describes only what exists.
- The minimum pyiceberg is 0.11. On 0.10.0, a row filter on a nested field (such as
  `loc.zone = 'north'`) either fails or is applied to a top-level column with the same name, so a
  read can return the wrong rows and an `overwrite` can delete the wrong rows. 0.10.0 also fails to
  expire a snapshot that has a table statistics file. pyiceberg 0.11.0 fixes both.
- Direct-mode Iceberg writes make one commit per write: the schema union and the data write run in
  one transaction.
- `rows_before` and `rows_after` come from snapshot summaries (`total-records`) instead of a scan.
- `format/iceberg` builds its catalog with `create_catalog`, so `ldp run`, `ldp snapshots` and
  `ldp query` work with the new catalog types.
- CI installs the `s3` and `glue` extras with `dev` and `bigquery`, so the moto-backed S3 and Glue
  tests and the MCP tests run on every push.
- `.gitignore` also ignores `.ldp/` run state and scala-cli, Bloop and Metals build output.
- `make lint` (and so CI) also lints `scripts/`, which now passes flake8.
- `docs/design/v0_1_1.md` records F9 (Scala Spark) as implemented, as the experimental
  `engine.spark`.

### Deprecated

- Legacy config paths with a leading slash that were really relative to the cwd (such as
  `"/rides.csv"`). They still resolve, with a `DeprecationWarning`, and support ends in 0.2.0.
- `pipeline.egression.csv_to_iceberg.CSVToIceberg`, which was CSV to Iceberg filed under
  egression. Use `create_pipeline`. It will be removed in 0.2.0.
- `logger.log()`. Use `logger.get_logger(name)`. It will be removed in 0.2.0.

### Removed

- The stale package copies in `local_data_platform/` and `local-data-platform/` at the repo root.
- Committed SQLite catalog files, `lumache.py`, `README.rst` and the old Sphinx docs.
- The `mkdocs_link_check.yml` workflow. The CI docs job runs `mkdocs build --strict`, which fails
  on broken links between pages.
- The `beautifulsoup4` dependency.
- The placeholder test.
- `local_data_platform.hello_world`, a project-template leftover that printed a greeting.
- `how_to_setup.md`, a Poetry-based setup guide that no longer matched the build, and the unused
  root `poetry.lock`. `make install` and the README cover setup.
- The empty `scripts/github_api.py`, which nothing imported.
- `scripts/fetch_rtd_urls.py`, an unused Read the Docs crawler that still imported `beautifulsoup4`
  after that dependency was dropped.
- The `append_pr_history.yml` workflow, its script `scripts/append_pr_history.py` and the generated
  `docs/PR_HISTORY.md`. The workflow pushed to `main` after every merge, which the branch rules
  don't allow, so it failed each time and the page never held an entry.

### Fixed

Bugs in 0.1.0, and bugs found and fixed while this release was built.

- Every CSV or Parquet to Iceberg load crashed on pyiceberg 0.12, because it called the private
  `_namespace_exists`. It now uses the public `create_namespace_if_not_exists`.
- Re-running a load duplicated its data. Use `overwrite` or `upsert`.
- The GCP credentials, private key included, were written to the log. Only the key path and
  `project_id` are logged now.
- A BigQuery query ran twice, once inside a log line.
- `store.target.iceberg`, `issue` and `etl` failed to import.
- `Table.get()` raised `AttributeError` instead of `TableNotFound`.
- `CSV.put` wrote empty files and failed on `None`. It now raises `ValueError` for both, and writes
  atomically.
- `Pipeline.load()` never called `transform()`.
- The pipeline constructors disagreed, so egression `CSVToIceberg` failed with a `TypeError`.
- The timestamp downcast was stored as a fake table property and set through `os.environ` at
  import time. Nanosecond timestamps are now cast to microseconds before the write.
- The test suite failed at collection because a root-level package shadowed `src/`.
- Iceberg reads and writes left `ResourceWarning: unclosed database` behind. The catalog's pooled
  SQLite connections are now closed when it is closed or garbage collected.
- A legacy leading-slash path to an output that didn't exist yet (such as `"/out/rides.csv"`) was
  kept as an absolute path, so the write failed at the filesystem root. It now falls back to the
  relative folder when that exists, with the same `DeprecationWarning`, and the warning points at
  the caller's code rather than the library's.
- `ldp snapshots` and `ldp query` on a config whose catalog didn't exist created an empty catalog.
  They now fail without creating anything.
- A direct `overwrite` or `upsert` could lose or duplicate rows when two processes wrote the same
  local table at once. Both now take an exclusive lock on
  `<warehouse>/.ldp/locks/<namespace>.<table>.lock`.
- A write that added columns made two commits, so a reader or a failure between them could see the
  new schema without the data.
- `make generate-docs` ran an empty `docs/scripts/generate_issue_list.py`. It now runs
  `scripts/generate_issue_list.py`, and the empty copy is removed.
- Read-only commands on a `sql` config whose SQLite file didn't exist created an empty catalog
  (the hardening work guarded only `local` catalogs). `ldp snapshots`, `query`, `commits`,
  `maintain`, `datasets pin` and `catalog test` now fail without creating anything.
- An upsert batch that lacked one of the table's columns failed deep inside pyiceberg with
  "Target schema's field names are not matching". It is now a `ConfigError` naming the missing
  columns, in direct and staged mode, and nothing is written.
- `make rest-test` (`pytest -m rest`) ran none of the REST catalog tests, because
  `tests/test_rest_catalog.py` wasn't marked `rest`.

### Not done yet

- No integration tests yet for Postgres `sql` catalogs, hosted REST catalogs or `gs://` reads and
  writes.
- Nothing calls the engine router (`engine.router`) yet.
- Concurrent direct-mode appends can fail with `CommitFailedException` on pyiceberg 0.11 (pyiceberg
  0.12 retries them). Use staged mode for several writers. The retry for direct appends comes in
  0.1.2 (#88).

## [0.1.0] - 2024-10

The first release on PyPI, with a different module layout (`pipelines/python/...`,
`source/...`) from 0.1.1.
