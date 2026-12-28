# MCP server for agents

`local_data_platform.mcp_server` lets an AI agent (Claude, or any other
[Model Context Protocol](https://modelcontextprotocol.io) client) explore and query your Iceberg
tables without being able to change them. It is a
read-only MCP server that talks over stdio. It runs every SQL statement inside a locked-down
DuckDB, serves only the tables you allow, caps and times out every result, and writes every call
to an audit log.

It is contract C6 of the 0.1.1 platform contract (`docs/design/v0_1_1_platform.md`). The package
has that name so it never shadows the `mcp` SDK. Run it as `ldp mcp`.
`python -m local_data_platform.mcp_server` runs the same server with the same options, for clients
that would rather start Python.

## Install

```bash
pip install "local-data-platform[mcp,duckdb]>=0.1.1"
```

For streaming scans, the server uses DuckDB's `iceberg` extension. It never downloads anything
unless you ask it to, so install the extension once while you are online:

```bash
python -c "import duckdb; duckdb.connect().install_extension('iceberg')"
# or start the server once with:  ldp mcp --install-extensions ...
```

Without the extension, the server still works: it scans each table with pyiceberg and serves the
rows from memory. `list_tables` tells you which path each table uses (`"access": "native"` or
`"arrow"`).

## Try it

```bash
ldp demo                                  # builds ldp_demo/ with the demo.rides table
ldp mcp --config ldp_demo/rides.json      # serves it over stdio (Ctrl-C to stop)
make demo-agent                           # runs ldp demo, then a scripted agent against the server
```

`make demo-agent` runs `examples/agent_client.py`. The script starts the server as a subprocess
(`ldp mcp` when the installed `ldp` has it, else `python -m local_data_platform.mcp_server`) and
connects to it with the SDK's stdio client. It calls every tool, including `search_catalog`, `list_metrics` and
`query_metric`. It sends a query with a typo in the table name and prints the `hint` and the `context`
that come back. Then it tries the things an agent must not be able to do. They are `COPY` to a file,
reading `/etc/passwd`, sending two statements, `SET`, `ATTACH`, opening an `_ldp` system table and
asking for a metric that does not exist. It checks that each one is refused, that SQL in a filter is kept as
a value, and prints the tail of the audit log. Run it on its own with
`python examples/agent_client.py`, which builds a small lake with a gold table, three metrics and a
release in a temporary folder, or pass `--config` to point it at your own configs. A folder with no
`metrics.json` has no metrics, and the script says so and skips them.

## Connect an agent

Claude Code:

```bash
claude mcp add ldp -- /abs/path/to/.venv/bin/ldp mcp \
  --config /abs/path/to/configs --allow "sales.*"
```

Claude Desktop, and other clients that take a JSON server list:

```json
{
  "mcpServers": {
    "ldp": {
      "command": "/abs/path/to/.venv/bin/ldp",
      "args": ["mcp", "--config", "/abs/path/to/configs", "--allow", "sales.*", "--max-rows", "200"]
    }
  }
}
```

Use absolute paths, because the client decides the working directory, and the `ldp` of the
virtualenv where local-data-platform is installed with the `mcp` extra.

## Options

```text
ldp mcp --config DIR_OR_FILE [--config ...] [--catalog SPEC.json ...]
        [--allow TABLES] [--layer {bronze,silver,gold}] [--max-rows N] [--timeout SECONDS] [--audit PATH]
        [--no-iceberg-audit] [--no-native] [--install-extensions] [-v]
```

| Option | Meaning |
|---|---|
| `--config` | A dataset config, or a folder of `*.json` configs. The folder is not searched recursively, and JSON files that are not configs are skipped. Every `ICEBERG` source or target becomes a table. Repeatable. |
| `--catalog` | A catalog spec file, either a `target.catalog`-style object or `{"catalog": {...}}`. Every table in the catalog's top-level namespaces is served. Repeatable. |
| `--allow` | A comma-separated allowlist of identifiers or `fnmatch` patterns, such as `sales.orders,sales.*`. A pattern without a dot also matches the bare table name. By default every table found is served, except the `_ldp` system tables, which need a pattern that starts with `_ldp`. |
| `--layer` | Serve only the tables of one layer, `bronze`, `silver` or `gold`, so that an agent sees the tables that have an owner and a meaning and nothing upstream of them. The layer of a table is the one its config declares in `metadata.docs`, else the `ldp.layer` of the Iceberg table, else its namespace when that is called `bronze`, `silver` or `gold`, else the start of its name when that is `bronze_`, `silver_` or `gold_`. A table of another layer, and a table that has no layer, is not served by any tool, and SQL cannot read it. From Python, `LakeTools.from_sources(..., layers="gold,silver")` takes several layers, and serves their tables and the tables that have no layer, because nothing says that those are raw. `ldp ask --layers` uses it, and `ldp mcp` has no such option. |
| `--max-rows` | The row cap for every result. The default is 500. A tool's own `max_rows` or `n` is clamped to it. |
| `--timeout` | Interrupt a query after this many seconds. The view refresh that runs before it stops loading tables after the same time (see [Known limits](#known-limits)). The default is 30. |
| `--audit` | The JSONL audit file. The default is `<first local warehouse>/.ldp/audit/mcp_audit.jsonl`. |
| `--no-iceberg-audit` | Audit to the JSONL file only, without the `_ldp.audit` Iceberg table. |
| `--no-native` | Always serve the Arrow copy, never `iceberg_scan`. |
| `--install-extensions` | Run `INSTALL iceberg` before loading it. This needs network access the first time. |
| `-v` | Debug logging on stderr. stdout carries the MCP protocol only. |

Discovery only reads. A catalog whose SQLite file doesn't exist yet (`local`, or `sql` on
SQLite), or a table the pipeline hasn't created yet, is reported under `unavailable` by
`list_tables`, and nothing is created for it. The only things the server writes are its audit
records. If there are no tables to serve at all, the command exits with an error.

## Tools

Every tool is annotated `readOnlyHint: true`, `destructiveHint: false`. Results come back as
`structuredContent`, with the same JSON repeated as a text block. A refused or failed call comes
back with `isError: true` and `{"error": {"type", "message"}}`. A query that DuckDB refuses also has a
`hint` and a `context`, see [A failed query](#a-failed-query).

| Tool | Arguments | Returns |
|---|---|---|
| `list_tables` | none | Each table's `table` identifier, `layer`, `description`, `owner` and `grain` (each `null` when the table does not say), `sql_name` (for example `"demo"."rides"`), `aliases` (its bare name when that is unique), `access` (`native` or `arrow`), `row_count`, `last_updated` and `source`. Also returns the `unavailable` tables and the `limits`. |
| `search_catalog` | `query`, optional `limit` (default 5, at most 50) | The tables that match some words, the gold ones first. Each has its `rank`, `table`, `score`, `layer`, `owner`, `grain` and `description` (each `null` when the table does not say), `matched` (for each of `table`, `description`, `grain`, `owner` and `layer`, the words that matched), `columns` (the columns that matched, with their type and description) and `sql_name`. Also `terms` (the words that were looked for), `searched` and `matches` (how many tables were searched and how many matched) and the `unavailable` tables. See [Finding a table](#finding-a-table). |
| `describe_table` | `table` | The `contract` of the table (see below), the schema, partition spec, sort order, `row_count` (from snapshot metadata), the 10 most recent snapshots, table properties (keys that look secret are redacted), `location` and `metadata_location`. Also `freshness` (the last commit time and its age in seconds, plus the last run's time and status), `sla` (the SLA verdict, see below), `latest_run` and `quality` from `_ldp`. |
| `query` | `sql`, optional `max_rows` | `columns` (name and Arrow type), `rows` (lists in column order), `row_count`, `truncated`, `max_rows`, `duration_ms` and `stale_tables` (tables the refresh didn't reach in time or couldn't load). The default is 100 rows. |
| `sample_rows` | `table`, optional `n` (default 10) | The first `n` rows in scan order, in the same shape as `query`. |
| `profile_table` | `table` | One entry for each column of the table, in table order, with `column`, `type`, `null_percent`, `approx_distinct`, `min`, `max`, `mean`, `q25`, `q50`, `q75` and `error`. Also `row_count` (the rows of the table), `snapshot_id`, `truncated` (the table has more columns than `max_rows`), `max_rows`, `sql`, `note` and `stale_tables`. See below. |
| `table_history` | `table`, optional `limit` (default 50) | Snapshots newest first, each with `committed_at`, `operation`, the added, deleted and total records, `is_current`, `on_main` (on the current snapshot's lineage) and the `ldp.*` snapshot properties such as `ldp.run-id` and `ldp.idempotency-key`. Also the branch and tag `refs`. |
| `get_dataset` | `name`, or `name@vN` | The latest (or Nth) pinned `DatasetVersion`: its table, snapshot, row filter, selected fields, row count and schema fingerprint. When the table is served natively, it also returns `sql` that re-reads exactly the pinned rows (see below). It returns `{"available": false, "reason"}` when the install has no `local_data_platform.datasets`. |
| `list_metrics` | none | Each metric that the `metrics.json` files of the `--config` folders define, with its `description`, `owner`, `type`, `format` (`number`, `percent` or `currency`), `table`, `semantic_model`, `dimensions`, `time_column` and `grains`. Also `files`, `problems` (what is wrong with a metrics file, and then there are no metrics) and `note`. See below. |
| `query_metric` | `metrics`, optional `by`, `grain`, `filters`, `start`, `end` and `max_rows` | The metrics computed over one table. `columns` (name, Arrow type, `kind` of `time`, `dimension` or `metric`, and the `format` and `description` of a metric), `rows`, `row_count`, `truncated`, `max_rows` and `duration_ms` as for `query`, and also `sql`, `parameters`, `table`, `semantic_model`, `grain`, `release` and `source`. See below. |

### What a table says about itself

`list_tables` and `describe_table` say what a table means, so that an agent picks the right one without reading pipeline
code. The contract is read from the Iceberg table, where `ldp run` and `ldp gold sync` write it, so it is the same for every
client. The design is in [the v0.1.4 contract](design/v0_1_4.md).

- `layer`, `description`, `owner` and `grain` are in each entry of `list_tables`. A table that does not say has `null`,
  which an agent can test for.
- `describe_table` returns the whole `contract` as one object. It has those four, the `primary_key` as a list, `columns` as
  a map of column name to description, and `undocumented_columns`, the names of the columns that have no description. The
  `doc` of each column is also in the schema.
- The `layer` is the one that the config of the table declares, else the table's own, else the namespace when that is
  called `bronze`, `silver` or `gold`.

### Finding a table

A lake can hold more tables than an agent should read one by one. `search_catalog` takes some words, or a whole
question, and returns the tables that say the most about them, the gold ones first. It reads table metadata and no row.
On the restaurant example, after `make demo-insights`, an agent that asks for `churn each month` gets this back, here
with a `limit` of 1.

```json
{
  "query": "churn each month",
  "terms": [
    "churn",
    "month"
  ],
  "searched": 6,
  "matches": 4,
  "results": [
    {
      "rank": 1,
      "table": "gold.churn_rate",
      "score": 3.0459,
      "layer": "gold",
      "owner": "customer insights",
      "grain": "one row for each month between the first and the latest month with an event, those two left out",
      "description": "Churn for each month. An entity is active in a month when it has 1 or more events in it, and it churns in the first month in which it is not active after a month in which it was. The first month of the data has no row, because none comes before it, and neither has the latest, which later events can still change. A month in which nothing happened has a row.",
      "matched": {
        "table": [
          "churn"
        ],
        "description": [
          "churn",
          "churns",
          "month"
        ],
        "grain": [
          "month"
        ]
      },
      "columns": [
        {
          "name": "period",
          "type": "date",
          "description": "The first day of the month."
        },
        {
          "name": "entities_at_start",
          "type": "long",
          "description": "How many entities were active in the month before this one."
        },
        {
          "name": "churned",
          "type": "long",
          "description": "How many of those entities were not active in this month."
        },
        {
          "name": "churn_rate",
          "type": "double",
          "description": "churned divided by entities_at_start, and empty when no entity was active in the month before."
        },
        {
          "name": "active_entities",
          "type": "long",
          "description": "How many entities had 1 or more events in this month."
        }
      ],
      "sql_name": "\"gold\".\"churn_rate\""
    }
  ],
  "unavailable": []
}
```

- A table is read by what it says about itself. That is its identifier, which holds the namespace and the name, its
  `description`, `owner`, `layer` and `grain`, and the name and the description of each column. They are read from the
  Iceberg table at every call, so a contract that `ldp gold sync` wrote a minute ago is found. A table that says nothing
  about itself is still found by its name and its columns. The tags of a config are not in the Iceberg table, so they are
  not searched.
- The words are ranked with BM25, which is in the standard library, so the search needs no model, no network and no extra,
  and the same tables and the same words always give the same order. A word counts as many times as the weight of its
  field. The weight is 4 for the table, 2 for the description and for the column names, and 1 for the grain, the owner, the
  layer and the column descriptions. The weights are a choice and not a measurement. A rare word counts for more than a
  common one, and a long text does not win for being long.
- The layer comes before the score. Every gold table that matches is listed before a silver one, a silver one before a
  bronze one, and a table that has no layer last, and the score orders the tables of one layer, with the identifier
  settling a tie. A gold table that matches by one word is therefore listed before a bronze table that matches by many,
  which is a choice, because a gold table has an owner and a meaning, and `score` and `matched` say why each table came
  up. `limit` cuts the list after that order, and `matches` still counts every table that matched. A table gets its
  layer from its config, then its own `ldp.layer`, then its namespace, then the start of its name, the same order that
  `--layer` uses.
- A text is cut at every character that is not a letter or a digit and at the humps of camelCase, and case and accents
  are ignored. The words that say nothing, such as `the`, `for` and `each`, are dropped, and each word loses its ending,
  so `customers`, `monthly` and `ordering` meet `customer`, `month` and `order`. `terms` shows the words of the query that
  were looked for, and `matched` shows the words as the table wrote them.
- `matched` says why a table came up, and `columns` lists the columns that held one of the words, in the order of the
  table and at most 10 of them. A table that could not be read has an `error`, and it is found by its name only.
- A search that matches nothing is an answer and not an error. `results` is empty and `matches` is 0. A query that has
  no word that is not a stop word is refused as `InvalidArguments`, with a message that says what to give.
- Only the tables that the server serves are searched, so a table that `--allow` or `--layer` leaves out is never searched
  and never named. A `limit` above 50 is cut to 50.

It matches words and not meanings. On the same example `customers who stopped ordering` puts `gold.app_funnel` first
with a score of 2.78, only because its description has the word order, in `in that order`, which is what `ordering`
is cut to. `gold.churn_rate`, the table that the question is about, is second with 0.09, because the only word of the
question that it has is `customer`, in its owner, and its description says churn and entity and never says stopped or
ordering. The description of the tool tells an agent to search again with other words when nothing fits, and the remedy
for a person is to write a contract in the words that people ask in. `ldp search` prints the same result on the command
line, see the [README](https://github.com/tusharchou/local-data-platform#find-a-table).

### What each column holds

`profile_table` runs DuckDB's `SUMMARIZE` over a table, so that an agent sees what the data looks like before it writes
SQL for it. `ldp profile` prints the same profile for a person. This is one of the entries of `columns`, the `fare`
column of the table that `ldp demo` makes, which has 1010 rows, as DuckDB 1.5.6 profiles it.

```json
{"column": "fare", "type": "DOUBLE", "null_percent": 0.0, "approx_distinct": 1010, "min": "4.16", "max": "50.23",
 "mean": "27.45265346534656", "q25": "16.83314102564103", "q50": "27.775692307692307", "q75": "37.55940828402367",
 "error": null}
```

- **Text, as DuckDB prints it.** `min`, `max`, `mean` and the quartiles are text, so a date, a decimal or a number of
  nineteen digits keeps every digit. A value that DuckDB has none to give is `null`, such as the `mean` of a column of text
  or the `min` of a table with no rows.
- **Estimates.** `approx_distinct` and the quartiles are estimates, so read the distinct count as roughly how many.
  DuckDB 1.5.6 estimated 1249 for the integers 0 to 999. An estimate cannot be more than the table has rows, so the
  profile cuts `approx_distinct` to `row_count`, which gives 1000 there. The `note` of the result says so too.
- **Same limits as `query`.** The SQL passes the statement guard and runs in the sandbox. The rows of the result are the
  columns of the table, so `max_rows` caps the columns and `truncated` says that there are more. One timeout covers the whole
  call, however many queries it takes. The call is audited with its table, its SQL and one row for each column.
- **A column that DuckDB cannot summarize.** DuckDB 1.1.0 and 1.5.6 stop with `STDDEV_SAMP is out of range` on a column of
  floating point numbers that holds NaN, infinity or numbers too large to square, and DuckDB 2.0.1 does not. The tool then
  profiles the columns one at a time. The column that failed has its reason in `error` and `null` for the rest, and the
  other columns are as they would have been.
- **The snapshot.** `snapshot_id` is the snapshot that was read, which is the latest one, and `null` for a table that has
  no snapshot yet. `row_count` is the rows of the table, and it is the same for every column.

### Metrics

A business number such as revenue should be the same number wherever it is asked for. The `metrics.json` files that are in
the folders of `--config` (see [the metrics section of the v0.1.4 contract](design/v0_1_4.md#g5-metrics)) say what each
metric means, who owns it and what it can be grouped by, and `query_metric` computes it from those definitions, so an
agent does not write the SQL for revenue and does not get it a little different each time. The files are read again at
each call, so an edited file needs no restart. A metric whose table the server does not serve, because of `--allow` or
`--layer`, is not listed and is unknown, so a metric never says more about a table than the table does.

```json
{"metrics": ["revenue", "avg_ticket"], "by": ["kitchen"], "grain": "month",
 "filters": ["city=Pune"], "start": "2026-01-01", "end": "2026-03-31"}
```

- `metrics` and `by` are lists, or one text with commas. `grain` is one of `day`, `week`, `month`, `quarter` and `year`,
  and has to be one that `list_metrics` gives for the metric. `filters` are `dimension=value` and a dimension that is
  given twice matches either value. `start` and `end` are days, and both are included.
- **Values are bound.** The server compiles the SQL from the definitions, and every value that the agent gave, a filter or
  a day, is a parameter of the type of its column. `filters: ["city=x' OR '1'='1"]` matches no row and changes nothing.
  The result has the `sql` with `$1`, `$2` and so on and the `parameters`, so the call can be checked.
- **Same limits as `query`.** The SQL passes the statement guard and runs in the sandbox, the rows are capped at `max_rows`
  and at the server's cap, the query is stopped at the timeout, and the call is audited with its arguments, its table and
  its compiled SQL.
- **The release.** `query_metric` reads the current release of the gold tables, through a view of the table at the
  snapshot that the release names, so two metrics of two calls come from tables that agree. `release` and `source` say
  what was read. A table that no release holds is read as it is, and `source` says that. `query` and the other tools read
  the tables as they are now.
- **Numbers are numbers.** A sum that DuckDB makes a decimal comes back as a JSON number, and each column says its `kind`
  and `format`, so an agent knows that `0.5` of a `percent` is half.
- **Refusals list what is valid.** An unknown metric, dimension or grain, a date that is not `YYYY-MM-DD`, a grain that the
  table does not allow, and metrics of two tables each fail with `InvalidArguments`, and the message names the valid
  names and says which table each metric is on.

### Latest run and quality in `describe_table`

When the pipeline writes run events to Iceberg (`metadata.observability: {"sinks": ["iceberg"]}`,
see [the observability guide](observability.md)), `describe_table` reads the table's rows from
`_ldp.runs` and `_ldp.quality_results` in the same catalog. It matches rows by `table_uuid` or
`table_identifier`.

- `latest_run` holds the newest run's `run_id`, `attempt`, `pipeline`, `status` (`published`,
  `skipped_duplicate`, `blocked_quality`, `failed` or `running`), `started_at`, `finished_at`,
  the published `snapshot_id`, the `idempotency_key` and the list of event types.
- `quality` comes from the newest `quality.evaluated` event, with a per-check list from
  `_ldp.quality_results`: `passed`, `checks_run`, `checks_failed`, `on_failure` and `checks`.
  Without `_ldp` rows it falls back to the current snapshot's `ldp.quality` property. If there is
  neither, it is `null`.

A release of the gold tables is not a run. `ldp gold build` records a `release.cut` event for each table that it
releases, and `latest_run` leaves it out, so it still describes the last build. `ldp gold list` and `ldp gold show` print
the same run and the same quality, from the same code.

The `_ldp` tables are read with pyiceberg, never through the DuckDB sandbox, so agents can't query
them unless you allowlist them.

### The SLA verdict in `describe_table`

An agent that is asked whether a table is up to date can say what the SLA says, and does not have to guess from a
timestamp. `describe_table` returns an `sla` object made of what the server can see. The server only reads for it. It
records no result and sends no alert.

- `settings` and `summary` are the `metadata.sla` of the config that writes the table, with its defaults, and the same SLA
  in a line. The server has them when it was started with that config (`--config`). A table that came from a `--catalog`
  file, or that a config only reads, has `null` for both, and for `pipeline`, which names the config.
- `results` holds the latest result of each monitor in `_ldp.monitor_results`, which [`ldp monitor`](monitoring.md)
  records. A row is the table's when its `table_uuid` or its `table_identifier` is, as for the rows of `_ldp.runs`. Each
  result has `monitor`, `kind`, `status` (`ok`, `warn`, `error` or `unknown`), `observed`, `expected`, `details`,
  `evaluated_at` and `recorded`, in the order that `ldp monitor` prints them.
- When the SLA has a freshness rule and no freshness result is stored, the server works freshness out from the metadata
  of the table, as `ldp monitor` does, and the result has `recorded: false`. Nothing stores it. The other monitors are not
  worked out, so a table whose SLA has only a volume rule has no verdict until `ldp monitor` has run.
- `status` is the worst status of `results`, and `message` is the verdict in one sentence, such as
  `error: the last commit was 30.1 hour ago, at 2026-10-27T05:54:00Z`. `last_evaluated_at` and `evaluated_age_seconds`
  say when the newest result was evaluated and how long ago, so that an agent can tell a verdict of an hour ago from one
  of last week. `source` is `recorded` when a stored result is in `results`, `computed` when only freshness worked out
  now is, and `none`.
- `defined` is false for a table that has no SLA and no stored result, and then `message` says that there is no verdict.
- `error` is there only when the stored results could not be read, or freshness could not be worked out, and it says
  which. The rest of the description still comes back.

`_ldp.monitor_results` is a system table like the other `_ldp` tables. The `query` tool can read it only when an `--allow`
pattern that starts with `_ldp` names it, such as `--allow 'sales.*,_ldp.monitor_results'`. `describe_table` reads it
with pyiceberg whatever `--allow` says, and only for the table that it describes.

### Time travel and pinned datasets

For a table whose `access` is `native`, SQL can read any snapshot that is still in the metadata:

```sql
SELECT count(*) FROM iceberg_scan('<metadata_location from describe_table>', snapshot_from_id => <snapshot_id>)
```

`get_dataset` returns this SQL ready-made for a pinned version, with the pinned columns and
`row_filter` filled in. The filter is written in pyiceberg syntax, which is almost always valid
DuckDB SQL.

### A failed query

When DuckDB refuses a query, the error carries DuckDB's own words about how to correct it, so that an agent can fix the
SQL and call again instead of guessing. A misspelled table comes back like this.

```json
{"error": {"type": "QueryFailed",
           "message": "Catalog Error: Table with name ridez does not exist!",
           "hint": "Did you mean \"rides\"?",
           "context": "LINE 1: SELECT * FROM demo.ridez\n                      ^"}}
```

- `message` is the first line of DuckDB's error, as it has always been.
- `hint` is what DuckDB writes after that line to help. It is a name that it suggests, the candidate columns of a
  misspelled column, the candidate functions with their signatures when the arguments do not fit, or a line of advice
  such as how to group a column. It is cut at 1000 characters, at a whole line, and ends with `...` when lines are left
  out.
- `context` is the quote of the SQL that starts with `LINE n:`, with a caret under the place. DuckDB 2 draws a run
  of carets under the whole word. It is cut at 500 characters.
- A key is left out when DuckDB gave nothing for it. The other errors, such as an unknown table in `describe_table` or
  a statement that is not a `SELECT`, have neither. A SQL that does not parse is a `QueryRejected` with a `context`.

The words are DuckDB's and change a little from one version to the next, so match on them loosely. DuckDB suggests from
the catalog of the sandbox, which holds the served tables and its own built-in tables, so a table that is not allowed is
never named. The audit log keeps the `message` only.

## Guardrails

The protection comes in layers, and each layer was checked against DuckDB 1.5.6 and 2.0.0 and the
mcp SDK 2.2.0.

**1. The statement guard** (`mcp_server/guard.py`). Before anything runs, the SQL must pass three
checks:

- DuckDB's tokenizer runs first. It drops comments and keeps string literals whole. The first
  token, after any `(`, must be `SELECT` or `WITH`. This check rejects `PRAGMA`, `DESCRIBE`,
  `SHOW`, `SUMMARIZE`, `FROM`-first queries and `VALUES`, all of which DuckDB rewrites into
  `SELECT` statements. It also stops `IMPORT DATABASE` before it reaches the parser, and that
  matters: DuckDB's parser reads `<dir>/schema.sql` while it parses the statement.
- `extract_statements`, run on the sandboxed connection, must then return exactly one statement
  of type `SELECT`. This check rejects multiple statements, however they are hidden in comments
  or strings, and CTE-wrapped writes such as `WITH x AS (...) INSERT ...`, which parse as
  `INSERT`.
- DuckDB 1.x refuses a write inside a CTE, such as `WITH x AS (DELETE ...) SELECT ...` or
  `WITH x AS (COPY ... TO 'f') SELECT ...`, when it parses the text. DuckDB 2.0 parses it as a
  `SELECT` and runs it. So when the text has the keyword `INSERT`, `UPDATE`, `DELETE`, `MERGE` or
  `COPY`, the guard has DuckDB serialize the query with `json_serialize_sql`. It rejects the query
  unless every query node in it is a `SELECT`, a set operation or a CTE, and it rejects a text that
  DuckDB cannot serialize. A query that uses one of these words as a name, or inside a string, goes
  through.

**2. The DuckDB sandbox** (`mcp_server/sandbox.py`). The connection is set up in this order:

1. It connects in memory. `autoinstall_known_extensions`, `autoload_known_extensions`,
   `allow_community_extensions` and `allow_persistent_secrets` are all off. `temp_directory` is
   empty, which means no spill files, and also stops DuckDB from adding a temp folder to the
   allowed paths. Python replacement scans are off, so SQL can't read the server's own
   variables. On a DuckDB that has the `parquet_can_have_nan` setting (2.0.1 has it and 1.5.6
   has not) it is set to true, so that `isnan` finds the NaN rows of files that pyarrow wrote,
   in the views and in an `iceberg_scan` that the SQL of an agent makes.
2. It loads `iceberg`, and registers each table as a view in a schema named after its namespace.
   The view uses `iceberg_scan('<metadata file>')` when every file the snapshot reads is local and
   under the table's location, and an Arrow copy scanned by pyiceberg otherwise. Tables on `s3://`
   or `gs://` are always served as Arrow, so DuckDB never needs cloud credentials.
3. `SET allowed_directories` is set to the served tables' folders only, not the whole warehouse.
   That keeps the SQLite catalog file, the other tables and `.ldp/` out of reach. Then
   `SET enable_external_access = false`.
4. `SET lock_configuration = true`. The server then reads the settings back from
   `duckdb_settings()`, and refuses to start if any of them didn't take.

**3. The allowlist.** Tables outside it are never registered and their folders are never allowed.
A tool that names one gets the same `TableNotAllowed` error as a table that doesn't exist, so an
agent can't probe for them.

**4. Limits.** Rows are streamed from DuckDB and the reader stops at `max_rows + 1`, so
`truncated` is exact and a huge result never reaches Python. A timer calls
`connection.interrupt()` when the timeout passes. The tool calls themselves run one at a time.

**5. The audit.** Every call is written down, as described in the next section.

What the tests check (`tests/test_mcp_server.py`):

| Attempt | Stopped by |
|---|---|
| `COPY ... TO`, `EXPORT DATABASE`, `ATTACH`, `DETACH`, `INSTALL`, `LOAD`, `SET`, `RESET`, `PRAGMA`, `CALL`, `CHECKPOINT`, `CREATE` (including `SECRET` and `MACRO`), `INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `IMPORT`, transactions, `PREPARE`/`EXECUTE` | the guard (`QueryRejected`) |
| Two statements, including behind `--` or `/* */` comments or inside string tricks; `/* SELECT */ COPY ...`; CTE-wrapped `INSERT` or `COPY`; `DELETE`, `INSERT`, `UPDATE` or `COPY` inside a CTE or a subquery | the guard |
| `read_csv('/etc/passwd')`, `read_text`, `read_blob('file:///...')`, `read_parquet` outside the warehouse, `glob('/*')`, `glob('~/*')` | DuckDB (`AccessDenied`) |
| Reading the catalog `.db`, another table's data files or its `iceberg_scan`, `..` traversal out of an allowed folder, a sibling folder with the same prefix | DuckDB (`AccessDenied`) |
| `SELECT * FROM query('COPY ...')` and `json_execute_serialized_sql(...)` | DuckDB: only a `SELECT` runs inside them |
| `SET`, `RESET`, `INSTALL`, `LOAD` and `ATTACH` executed directly on the connection, bypassing the guard | DuckDB (`lock_configuration`, `enable_external_access`) |
| Referencing a Python variable by name | replacement scans are off |

### Known limits

- `search_catalog` finds tables and not rows. `ldp search --table` and `search()` rank the rows of a table for some words,
  see [Search the rows of a table](https://github.com/tusharchou/local-data-platform#search-the-rows-of-a-table), and
  no tool of `ldp mcp` offers that. An agent that needs rows finds the table with `search_catalog`, reads its columns
  with `describe_table` and asks for the rows with `query`.
- `allowed_directories` grants write access as well as read access: once external access is off,
  `COPY ... TO '<table folder>/x.csv'` succeeds in raw DuckDB. The statement guard is what keeps
  writes out, and the tests check both layers.
- Inside an allowed table's folder, SQL can read the raw files. That includes old snapshots and
  staged `ldp_r...` branches that aren't on `main` yet. If a table must not show unpublished
  rows, don't allowlist it.
- The timeout interrupts DuckDB. It doesn't stop a pyiceberg scan that is building the Arrow copy
  of a table. For memory, pass `memory_limit=` to `LakeTools`/`DuckDBSandbox`. Arrow-served tables
  are held in memory.
- Views are refreshed before every `query`, `sample_rows` and `profile_table` call, so new commits show up at
  once. The refresh loads each table's metadata from the catalog, one call per table. Once the
  timeout has passed it loads no more tables: the ones it didn't reach keep serving their last
  snapshot, are listed in `stale_tables`, and are checked first on the next call. A table whose
  load fails is listed there too. A catalog call or Arrow copy already under way isn't
  interrupted, so a slow catalog can hold a call for about twice the timeout plus that one
  table's load.

## Audit log

Each call appends one JSON line. Result data is never logged, only its size:

```json
{"tool": "query", "status": "ok", "duration_ms": 3.1, "sql": "SELECT city, count(*) FROM demo.rides GROUP BY 1",
 "table": null, "arguments": {"max_rows": 20}, "rows": 3, "truncated": false, "error": null,
 "event_id": "5f0c...", "ts": "2026-09-30T18:19:53.497+00:00", "schema_version": 1}
```

`status` is one of these values:

| Status | Meaning |
|---|---|
| `ok` | The call succeeded |
| `rejected` | The guard, argument validation or the allowlist refused the call |
| `denied` | DuckDB's sandbox refused the call |
| `timeout` | The query was interrupted |
| `error` | Anything else went wrong |

The file is flushed after every record.

Records also go to the `_ldp.audit` Iceberg table (SaaS design §6.4) in the first served catalog,
through `IcebergSink.emit_audit`. It holds the same fields, with `table` as `table_identifier` and
`arguments` as JSON, is partitioned by `day(ts)`, and like `_ldp.runs` it is an ordinary table you
can query. The records are buffered and appended in one commit when the server stops (or every 500
records), so a server that is killed leaves them only in the JSONL file. If the catalog can't take
the write, the server logs a warning and the JSONL file stays the audit trail. `--no-iceberg-audit`
(or `LakeTools.from_sources(..., iceberg_audit=False)`) turns the table off.

A call that `ldp dashboard` makes has `dashboard.` in front of its tool name, such as `dashboard.query`. That is the
`tool_prefix` of `LakeTools`, which puts any text in front of the tool name of every record and changes nothing else, so
what a person did at the dashboard can be told from what an agent did. The dashboard writes the JSONL file and not
`_ldp.audit`. See [A local dashboard in the browser](dashboard.md).

## Asking in words

`ldp ask` is a client of these tools. It gives a model seven of the ten, which are all but `profile_table`,
`table_history` and `get_dataset`. All ten only read. `profile_table` is left out because its answer is made of values
of the table, and the other two because no question needs them. `ldp ask` runs each call that the model makes through
`LakeTools.call()`, and answers a call to a tool that it did not offer with an error, without running or auditing it.
The guard, the sandbox, the allowlist, the row cap, the timeout and the audit are the ones above, and nothing there is
switched off or loosened. Its records start with `ask.`, and the run that `ldp` makes of the answer starts with
`ask.rerun.`. See [Ask a question](https://github.com/tusharchou/local-data-platform#ask-a-question) for what the model
is sent and what `--no-rows` keeps back, and the [ask guide](ask.md) for a walk through it on the restaurant example,
which replays scripted answers and needs no key.

`ldp ask` does not serve every table. It serves the tables of the gold and silver layers and the tables that have no
layer, with `LakeTools.from_sources(..., layers="gold,silver")`, so a bronze table is read only when `--layers` names
it. It also puts a context pack at the start of the first message, one line of JSON for each table that it serves, the
gold ones first, with what the table says about itself, its columns, the metrics over it, the tables it can be joined
to and the latest quality verdict. The model starts from the tables that have an owner and a meaning, and it has
`search_catalog` and `list_tables` for a table that did not fit in `--context-tokens`. The pack is built by
`local_data_platform.ask.context.build_pack`, and `table_context()` of the same module gives the block of one table.
`LakeTools.metric_definitions()` gives the definitions of the metrics whose table is served, which is where the pack
reads the metrics from.

Two things in `LakeTools` are there for it, and `ldp mcp` sets neither. `LakeTools(..., live=True)` makes `query_metric`
read the tables as they are now, where it reads the current release otherwise, so that `ldp ask --live` has the metric
tool and the SQL tool read the same version of a table. `LakeTools.release_pins` is for a caller that holds the tables at
a release. It maps a table to the release and the snapshot that the caller holds, and `query_metric` reads those in place
of the newest release, so a release that is cut while the caller works does not move the metric away from the tables.
`ldp ask` sets it when a run starts and puts back what it found when the run ends, and it lets every table follow its
latest snapshot again, so the tools of a caller that asks twice are as they were. A table that the caller had put at a
snapshot with `read_as_of` is not held at it afterwards, since a run reads the tables at its release.

## From Python

```python
from local_data_platform.mcp_server import LakeTools, build_server

with LakeTools.from_sources(["configs/"], allow="demo.*", max_rows=100, timeout_s=10) as tools:
    print(tools.call("query", {"sql": "SELECT count(*) FROM demo.rides"}).data)
    server = build_server(tools)   # a low-level mcp Server; serve_stdio(tools) runs it on stdio
```

`LakeTools.call()` validates the arguments, runs the tool, audits the call and never raises. The
MCP layer only translates its `ToolOutcome` into MCP results. The server is built on the SDK's
low-level `mcp.server.lowlevel.Server`, not on `MCPServer` (the renamed FastMCP), because
`MCPServer` calls `logging.basicConfig` when it is constructed.
