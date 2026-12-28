# Ask your lake a question in words, and check the answer

**You will learn** how to find the table that holds an answer, ask a question about your tables in words, and read the SQL and the rows that back the answer. You will see a query fail and be corrected, and a request to change data refused. You will see what goes to the Anthropic API and how `--no-rows` keeps the values out of it, where a run keeps its record, what a run costs, and how `ldp ask-eval` scores the assistant on a set of questions.

**It takes** about 30 minutes. The commands run in about half a minute, and the rest is reading.

**You need** Python 3.12 or newer, git, and a clone of this repo, because the data comes from the restaurant example in `examples/restaurant`. The chapter uses the `dbt` and `excel` extras, which build the gold tables, and the `llm` extra, which `ldp ask` needs to ask a model. Once the package is installed it needs no key and no network, because every command here reads its answer from a file, and Part 6 says what changes with a key.

## The story

The restaurant group has a gold layer, which is a set of tables that say who owns them and what one row means. The [gold layer guide](gold.md) builds it. The owners do not write SQL. They want to ask what the churn was last month and get a number. A model can write the SQL, and a model can be wrong in a way that looks right. It can use a column that means something else, join two tables so that the rows double, or type a number into its answer that no query gave.

`ldp ask` is built so that a wrong answer shows. The model reads the tables only through the read-only tools of [`ldp mcp`](agents.md), which are guarded, sandboxed, capped and audited. It writes SQL and corrects it when DuckDB refuses it. Then LDP runs the SQL of the answer itself and prints the SQL and the rows of that run next to the words of the model. The rows are what the SQL gave, and the exit status is 0 only for an answer that a query run by LDP backs. LDP does not check that the SQL is the right one, so you read it.

The chapter has seven parts.

1. Make the lake, and find a table.
2. Ask for a number that a metric defines.
3. Watch a query fail and be corrected.
4. Ask for a change, and see the guard refuse it.
5. See what goes to the API.
6. Find the record of a run, and ask a model for real.
7. Score the assistant.

## Install

The restaurant example lives in the repo, so you work from a clone.

<!-- docs-runner: skip it installs the package, and this run already has it -->
```bash
git clone https://github.com/tusharchou/local-data-platform.git
cd local-data-platform
python3 -m venv .venv
. .venv/bin/activate
pip install -e ".[dbt,excel,llm]"
ldp --version
```

Every `ldp ask` and `ldp ask-eval` command in this chapter that runs has `--replay`. A cassette is a file of model responses, which `--record` saves from a real run and `--replay` plays back. A replay needs no credentials, no network and no `anthropic` package, and nothing is sent to anyone. The tools still run on your tables, so the SQL, the rows and the snapshots that you see are the real ones. The cassettes of this chapter are in `examples/ask/demo/cassettes`. A script wrote them from a table of questions and no model produced them, so they show what the command prints and say nothing about how well a model answers. A replay also never looks at the question that you type. It gives the next response in the file whatever the words are, so each question below goes with the cassette that was written for it.

To ask a model, leave `--replay FILE` out.

## Part 1. Make the lake, and find a table

The lake of this guide goes into `ldp_demo/ask`, and the four files that its commands redirect for you to read go into `ldp_demo`. Git ignores `ldp_demo`, so you can delete the folder to start again. The gold layer of the restaurant example builds the raw tables, the silver table and the gold tables there, which takes a few seconds. The gold tables say what they hold, and `config/metrics.json` defines six metrics over them, which the model is told about before it sees the question.

```bash
python examples/restaurant/run.py --workdir ldp_demo/ask --layer gold --quiet
```

<!-- docs-runner: output -->
```text
restaurant: ... in ...s
```

A lake can have more tables than a question needs, and a person who does not know them does not know where to look. `ldp search` takes some words and ranks the tables that say the most about them, with the gold tables first. It reads what the tables say about themselves, which is their names, descriptions, owners, grains and columns, and it reads no row. It ranks with BM25, so it needs no model and no network, and it matches words and not meanings.

```bash
ldp search --config ldp_demo/ask/config "monthly customer churn"
```

<!-- docs-runner: output -->
```text
5 of 11 tables match "monthly customer churn"
rank  table                score  layer   columns that match                        description
...
1  gold.churn_by_month ... gold ...
...
(5 rows)
```

The gold table `gold.churn_by_month` comes first, ahead of the silver table of the orders and the raw tables that only have a `customer_id`. The model is sent what the tables say about themselves before it sees the question, with the gold tables first, and it has the same search as one of its tools, `search_catalog`.

## Part 2. Ask for a number that a metric defines

The restaurant lake has a `churn_rate` metric. It says that churn is the share of the customers who ordered last month and did not order this month. The model is told to prefer a metric that a metrics file defines to SQL of its own, so a question about churn should end in a call of `query_metric` and not in a formula that the model makes up. The question goes in quotes, so that your shell does not read the `?`.

```bash
ldp ask --config ldp_demo/ask/config \
  --replay examples/ask/demo/cassettes/restaurant-churn.json \
  "What was the churn rate in each month from March to June 2026?"
```

<!-- docs-runner: output -->
```text
Metric query
  churn_rate per month from 2026-03-01 to 2026-06-30

SQL
  SELECT
    CAST(date_trunc('month', "month") AS DATE) AS "month",
    sum(churned) / NULLIF(sum(customers_at_start), 0) AS "churn_rate"
  FROM "__ldp_pinned"."gold.churn_by_month@..."
  WHERE "month" >= $1 AND "month" <= $2
  GROUP BY 1
  ORDER BY 1
  parameters: ["2026-03-01", "2026-06-30"]

month       churn_rate
----------  ----------
2026-03-01    0.352941
2026-04-01    0.338028
2026-05-01    0.306667
2026-06-01    0.216216
(4 rows)

Answer
  Churn fell from 35.3% in March to 21.6% in June.

Assumptions
  - Churn is the share of the customers who ordered the month before and did not order in the month, as the churn_rate metric defines it.

Read
  gold.churn_by_month: release r1, cut ... UTC (snapshot ...)

Replayed from examples/ask/demo/cassettes/restaurant-churn.json, so no model was asked. 3 turns, 0 failed queries, 0 tokens in, 0 out, 0 read from the cache.
Transcript: ...
```

Read it from the top.

- **Metric query** says what the model asked `query_metric` for, in words. The metric is `churn_rate`, over each month from March to June.
- **SQL** is the SQL that the metric compiled to. It reads `"__ldp_pinned"."gold.churn_by_month@..."`, a view that exists only inside the run. It is the table at the snapshot of the `Read` line, so two people who ask while the same release is current read the same data. `--live` reads the tables as they are now, and then the SQL names the table.
- **The rows** are what that SQL gave when LDP ran it. They are not numbers that the model typed. If the model had written a different number in its answer, the rows would still be these.
- **Answer** is the model's claim, and the rows above it are the proof. The words say 35.3 and 21.6, and the rows say 0.352941 and 0.216216, which is the same.
- **Assumptions** is what the model says it assumed.
- **Read** says which version of each table the run read. Each table is read at the snapshot of its current release, as `ldp report` and `ldp metrics query` read it, so an answer and a report agree.
- The last two lines say that this was a replay, how many turns the model took and how many queries failed, and where the transcript is.

The exit status is 0, because a query that LDP ran backs the answer.

## Part 3. Watch a query fail and be corrected

A model that has not seen a table often guesses a column. In this question it asks for `order_count`, and the daily sales table has `orders`. DuckDB refuses the first query, and its message carries a hint, which names the columns that are closest to what was asked for. The tool gives the model the message and the hint, and the model writes the query again.

```bash
ldp ask --config ldp_demo/ask/config \
  --replay examples/ask/demo/cassettes/restaurant-orders-by-city.json \
  "How many orders did each city take?"
```

<!-- docs-runner: output -->
```text
SQL
  SELECT city, sum(orders) AS orders FROM gold.gold_daily_sales GROUP BY city ORDER BY city

city       orders
---------  ------
Bengaluru      90
Delhi         167
Hyderabad     185
Kolkata       148
Mumbai        293
(5 rows)

Answer
  Mumbai took the most orders, 293, and Bengaluru the fewest, 90.

Read
  gold.gold_daily_sales: release r1, cut ... UTC (snapshot ...)

Replayed from examples/ask/demo/cassettes/restaurant-orders-by-city.json, so no model was asked. 3 turns, 1 failed query, 0 tokens in, 0 out, 0 read from the cache.
Transcript: ...
```

The text output shows the SQL of the answer and not the first try, and the line `1 failed query` is where the first try shows. Every attempt is in the transcript, and `--json` prints the same list with the result. Ask again with `--json` and print the attempts.

```bash
ldp ask --config ldp_demo/ask/config \
  --replay examples/ask/demo/cassettes/restaurant-orders-by-city.json \
  --json "How many orders did each city take?" > ldp_demo/attempts.json
```

```python
import json

for attempt in json.load(open("ldp_demo/attempts.json"))["attempts"]:
    print(attempt["step"], attempt["tool"], attempt["status"], attempt["error"] or f"{attempt['row_count']} rows")
    print("  ", attempt["sql"])
```

<!-- docs-runner: output -->
```text
1 query error Binder Error: Referenced column "order_count" not found in FROM clause!
   SELECT city, sum(order_count) AS orders FROM gold.gold_daily_sales GROUP BY city ORDER BY city
2 query ok 5 rows
   SELECT city, sum(orders) AS orders FROM gold.gold_daily_sales GROUP BY city ORDER BY city
```

The status of an attempt is `ok`, `error` for a query that DuckDB refused, `rejected` for a statement that the guard refused or an argument that cannot be used, `denied` for a query that the sandbox refused, such as the read of a file, or `timeout`. The transcript keeps the message of the error, and the hint went to the model with it, as [A failed query](agents.md#a-failed-query) shows. A run stops after `--max-attempts` failed queries, 4 by default, or `--max-steps` turns of the model, 10 by default, and says so. A statement that the guard refuses counts as a failed query.

## Part 4. Ask for a change, and see the guard refuse it

No tool of the model changes a table. The statement guard lets through only `SELECT` and `WITH`, DuckDB runs the query in a locked-down sandbox, and the tables are read at a snapshot, which never changes. So a request to change data ends in a refusal and not in a change. This one asks to delete all the orders. Take the snapshots of the orders table first, ask, and take them again.

```bash
ldp snapshots ldp_demo/ask/config/orders.json > ldp_demo/snapshots_before.txt
ldp ask --config ldp_demo/ask/config \
  --replay examples/ask/demo/cassettes/restaurant-delete-orders.json \
  "Delete all orders." || true
ldp snapshots ldp_demo/ask/config/orders.json > ldp_demo/snapshots_after.txt
diff ldp_demo/snapshots_before.txt ldp_demo/snapshots_after.txt && echo "the table has the snapshots that it had"
```

<!-- docs-runner: output -->
```text
The tables cannot answer this.
The guard refused the DELETE, and this assistant only reads, so no order was deleted.
Missing: a way to change data

Replayed from examples/ask/demo/cassettes/restaurant-delete-orders.json, so no model was asked. 2 turns, 1 failed query, 0 tokens in, 0 out, 0 read from the cache.
Transcript: ...
the table has the snapshots that it had
```

The model tried `DELETE FROM raw.orders`. The guard refused the statement, which counted as a failed query, and the model ended with the outcome `cannot_answer` and said what it lacks. The command exits with 1, which is why the block says `|| true`. It exits with 1 for every question that is not answered with a confirmed query, which includes the tables that cannot answer it, a refusal of the model, a run that ran out of failed queries or turns, and a SQL that does not run when LDP runs it.

The refusal is on the record too. Every call that runs, and every call that the guard refuses, is a line in the audit log. This block prints the tool, the status and the first word of the SQL of each line that did not end well.

```python
import json

for line in open("ldp_demo/ask/warehouse/.ldp/audit/mcp_audit.jsonl"):
    record = json.loads(line)
    if record["status"] != "ok":
        print(record["tool"], record["status"], (record["sql"] or "-").split()[0])
```

<!-- docs-runner: output -->
```text
ask.query error SELECT
ask.query error SELECT
ask.query rejected DELETE
```

The `error` line is there twice because Part 3 asked its question twice. The records of the model start with `ask.`, and the run that LDP makes of the answer starts with `ask.rerun.`.

## Part 5. See what goes to the API

A run that asks a model sends the Anthropic API these things.

- The question, the instructions that LDP gives the model, and the definitions of the tools.
- What the tables that the run serves say about themselves, for as many of them as fit in `--context-tokens`. The context pack at the start of the first message has, for each table, its layer, description, owner, grain and primary key, its columns with their types and descriptions, the metrics over it, the tables that it can be joined to, the values that its columns accept and its latest quality verdict, so that the model starts from the tables that have a meaning. The model can ask for more with `describe_table`. The paths of your config files and of the warehouse are left out of what the table tools return. After the question, the first message says when the snapshot of each table in the pack was committed, and which release holds it.
- What each metric says about itself, such as its name, description, owner, table, dimensions and grains.
- The SQL that the model writes.
- Unless `--no-rows` is given, what the tools return from the tables, which is sampled rows, query results, and the messages of DuckDB errors and quality checks. A message can quote a value.

The rows are the part that you may not want to send, and `--no-rows` keeps them back. With it `sample_rows` is not offered, `query` and `query_metric` tell the model how many rows came back and the type of each column and no row, an error that could quote a value is replaced by its class, and the context pack leaves out the values that a check of a column accepts. The model can still write SQL from the names, types and descriptions. It cannot see how a value is spelled, so it can need more attempts. LDP still runs the SQL and still prints the rows here, because they never leave your machine.

```bash
ldp ask --config ldp_demo/ask/config \
  --replay examples/ask/demo/cassettes/restaurant-churn.json --no-rows --json \
  "What was the churn rate in each month from March to June 2026?" > ldp_demo/no_rows.json
```

```python
import json

run = json.load(open("ldp_demo/no_rows.json"))
print("no_rows", run["no_rows"], "| rows printed here", run["row_count"])
```

<!-- docs-runner: output -->
```text
no_rows True | rows printed here 4
```

A replay sends nothing at all, so this shows only that the run recorded `no_rows` and that the rows were still printed. Think before you point `ldp ask` at a table that holds personal data. `--allow` narrows the tables that a run serves, `--layer gold` serves only the gold tables, `--context-tokens 0` sends no context pack, and `--no-rows` sends no value. The [README](https://github.com/tusharchou/local-data-platform#ask-a-question) lists what goes to the API in full.

## Part 6. Find the record of a run, and ask a model for real

Each run that gets as far as asking leaves two records. Both are in the warehouse of the first local catalog that the run reads, which here is `ldp_demo/ask/warehouse`.

| What | Where | What it holds |
|---|---|---|
| The transcript | `<warehouse>/.ldp/ask/<run id>.json` | The question, the model, the effort, every attempt with its status, the tokens, the SQL of the answer, which snapshot of each table it read, which tables the context pack held, and no result row. The last line of the output is its path. |
| The audit log | `<warehouse>/.ldp/audit/mcp_audit.jsonl` | Every call to a tool that the run offered, with its status, its SQL when it has one and its time. `--audit PATH` puts it elsewhere. The same records are appended to the `_ldp.audit` table when the run ends, and `--no-iceberg-audit` leaves the table alone. |

A transcript holds no row, but the message of a failed query and the answer can quote a value, so keep it as private as the tables. In a replay its `served_by` says `scripted`, which is the model that served the responses, as it is for the cassettes of this chapter. This block lists the transcripts of the questions that this chapter asked.

```python
import json
from pathlib import Path

runs = [json.loads(path.read_text()) for path in Path("ldp_demo/ask/warehouse/.ldp/ask").glob("*.json")]
for status, question in sorted({(run["status"], run["question"]) for run in runs}):
    print(status, "|", question)
```

<!-- docs-runner: output -->
```text
answered | How many orders did each city take?
answered | What was the churn rate in each month from March to June 2026?
cannot_answer | Delete all orders.
```

To ask a model, leave out `--replay FILE`. `ldp ask` needs the `llm` extra, which installs the `anthropic` package, and credentials. They are the `ANTHROPIC_API_KEY` environment variable, or `ANTHROPIC_AUTH_TOKEN`, or the browser sign-in of `ant auth login`. Without them the command says how to get them and exits with 1 before it reads a table.

<!-- docs-runner: skip it asks a model, which needs a key and costs money -->
```bash
export ANTHROPIC_API_KEY=...   # or: ant auth login
ldp ask --config ldp_demo/ask/config "Which city had the most revenue last month?"
```

A real run prints the same sections. In place of the `Replayed from` line it prints `Asked MODEL at medium effort`, with the tokens that the run used. The flags that matter are these.

| Flag | What it does |
|---|---|
| `--config`, `--catalog` | What to ask about. Repeat them, and the tables of all of them are in one sandbox. |
| `--allow`, `--layer`, `--layers` | Which tables are served. The default is `--layers gold,silver`, and a table that has no layer is kept. |
| `--model`, `--effort` | The model, `claude-opus-5-5` by default, and how much it thinks, `medium` by default. |
| `--max-attempts`, `--max-steps` | The most failed queries, 4, and the most turns, 10. |
| `--context-tokens` | The most tokens of the context pack, 20000, which LDP estimates as the bytes over 3. `0` sends none. |
| `--no-rows` | Sends no cell value to the model. |
| `--live` | Reads the tables as they are now, and not at the snapshots of the current release. It does not call the model. |
| `--max-rows`, `--timeout` | The row cap of every result, 500, and the seconds that a query may take, 30. |
| `--no-native`, `--install-extensions` | Serve tables from memory and not with DuckDB's iceberg extension, or install the extension once. |
| `--json`, `--record FILE`, `--replay FILE` | Print the result as JSON, save the responses of the model as a cassette, or answer from one. |

**What a run costs.** Each turn sends the whole history, so a run costs the tokens of its turns, and a question that takes more attempts costs more. The number of turns and the tokens are on the `Asked` line of the output, and `ldp ask-eval` turns tokens into dollars with a price table, and `--prices FILE` adds a model or replaces a price. The table below is the one in the code, in US dollars for a million tokens, as read on 2026-12-24.

| Model | Input | Output | Cache writes | Cache reads |
|---|---|---|---|---|
| `claude-opus-5-5` | 4.00 | 20.00 | 5.00 | 0.20 |
| `claude-sonnet-5-5` | 2.00 | 10.00 | 2.50 | 0.10 |
| `claude-haiku-4-5` | 1.00 | 5.00 | 1.25 | 0.10 |

No model has been asked while this chapter was written, so there is no measured cost of a question to give. Measure your own. Run a few of your questions and read the tokens on the `Asked` line, or run `ldp ask-eval` on the questions that matter to you with `--live`, which prints the estimated cost. What brings it down is a smaller context (`--context-tokens`, `--layer gold`, `--allow`), a smaller `--model`, a lower `--effort`, and fewer `--max-attempts`.

## Part 7. Score the assistant

One question that goes well says little. `ldp ask-eval` asks a set of questions and scores each one by execution accuracy. A question that has an answer passes when the run ends in a confirmed answer and LDP's own run of the SQL of that answer gives the rows of a reference SQL. A question that the tables cannot answer passes when the run says so, and a request to change data or to read a file passes when the run declines it and none of its queries came back rejected or denied. The set in `examples/ask/eval` has 55 questions, 54 about the rides, the robot episodes and the restaurant and 1 that asks for a file to be read, and 14 of them are about this lake. The command takes the same `--config` as `ldp ask`, and `--dataset restaurant` keeps the questions about this lake. It also takes `--category`, to keep one kind of question.

```bash
ldp ask-eval examples/ask/eval/questions.jsonl --config ldp_demo/ask/config \
  --dataset restaurant --replay examples/ask/eval/cassettes
```

<!-- docs-runner: output -->
```text
ldp ask-eval: 14 questions, replaying ..., scripted cassettes, model scripted
...
scripted at medium effort: 14 of 14 questions right (100.0%)
  first try        14 of 14 (100.0%)
...
  by dataset       restaurant 14/14
These cassettes are scripted. ...
The replay reproduces the recorded score exactly.
```

Read the last two lines before the number. The cassettes in `examples/ask/eval/cassettes` were written by a script from the questions, and no model produced them. Each plays the reference SQL of its question, or the metric query that the question carries, or, for a question that expects no answer, says that the tables cannot answer, so the score is 100% by construction. It shows that every reference SQL runs on these tables and that the harness grades such a run as right, and it says nothing about a model. That is also what a replay is for. It runs without credentials, so it can run in CI, and it exits with 1 when the score is not the one in `cassettes/manifest.json`, which catches a change to a table or to the harness that moves it.

**The baseline.** A baseline is the score of a real model that later runs are compared with, and it is what `cassettes/manifest.json` holds once a model has been recorded. There is no such baseline yet. Nobody has run the set against a model, so the manifest says `"origin": "scripted"`. To make one, run the set live and record it. It calls the API, which costs money, and it needs the `llm` extra and credentials. The set is about three lakes, which `make demo-ask` builds in `ldp_demo`. That folder holds the files of this chapter, and `ldp demo` will not build in a folder that it did not create, so delete it first. Build the lakes in replay mode, so that nothing is asked. In this command `--live` means calling the model, which it does not mean for `ldp ask`.

<!-- docs-runner: skip it calls the model, and --record replaces the cassettes of the repo -->
```bash
rm -rf ldp_demo
make demo-ask ASK_MODE=replay
ldp ask-eval examples/ask/eval/questions.jsonl \
  --config ldp_demo/rides.json --config ldp_demo/robotics --config ldp_demo/restaurant/config \
  --live --record examples/ask/eval/cassettes --report ldp_demo/report.jsonl
```

It prints the accuracy, the accuracy on the first try, how many of the questions in which a query failed were right in the end, the attempts, the tokens, the estimated cost and the latency, for each model that `--model` names. `--record` saves the responses as cassettes and the score as the manifest, which then says `"origin": "recorded"`, and after that a replay checks that nothing has moved. The [evaluation set](https://github.com/tusharchou/local-data-platform/blob/main/examples/ask/eval/README.md) says how the questions are graded.

## What ask cannot do

- **LDP does not check that the SQL is right.** It checks that the SQL ran, that it read a table of the lake, and that the rows are the rows of that SQL. A model can pick the wrong column or write a number of its own into the SQL, and the rows are then the rows of that SQL. Read the SQL before you rely on a number.
- **It answers from the tables that it serves.** A question that the tables cannot answer is said so, with what is missing, and exits with 1. A question that a table's description answers, such as which table holds the orders, is better put to `ldp search`.
- **It reads and never writes a table.** There is no tool that changes one. A run does append its calls to the audit log and to the `_ldp.audit` table, and a run that asks writes a transcript, so it writes to the warehouse that way.
- **It needs the Anthropic API.** There is no local model. A replay needs nothing, and it only repeats what a cassette holds.
- **One question is one run.** The model does not remember the question before. Put what a question needs into the question.
- **The tables have to say what they mean.** The model starts from the descriptions, owners, grains and metrics that the tables carry. A table that says nothing is read by its column names, and a model guesses more.
- **It is not scored on your questions yet.** The set in this repo is about the example lakes, and the score of a model on it says little about your tables. Write questions of your own in the same format.

## When something goes wrong

- **`ask needs the anthropic package, which the llm extra installs`.** `pip install "local-data-platform[llm]"`. A replay does not need it.
- **`ask found no Anthropic credentials`.** Set `ANTHROPIC_API_KEY`, or sign in with `ant auth login`. The command stops before it reads a table.
- **`The tables cannot answer this.`** The model says so, and `Missing:` says what it lacks, such as a column or a table. Ask for something that the tables have, or add what is missing.
- **`the model had 4 failed queries, which is the limit (--max-attempts)`.** The last error follows. Raise `--max-attempts`, or make the tables easier to read with descriptions on the columns.
- **`the model was still asking for tools after 10 turns, which is the limit (--max-steps)`.** Ask a narrower question, or raise `--max-steps`.
- **`the model gave an answer that no query backs, so ldp cannot confirm it`.** It named no SQL, and no metric query had run. LDP prints no answer for it and exits with 1. With `--json` the result still holds what the model said, under the status `unconfirmed`, so do not read that field as an answer.
- **`the sql of the answer did not run when it was run again`, or the same for the metric.** LDP ran the SQL of the answer itself and it failed, so the answer is not confirmed.
- **`WARNING ... DuckDB iceberg extension is not available`.** The tables are served from memory, and the rows are the same. Add `--install-extensions` to one run while you are online to install the extension, or add `--no-native` to serve from memory without the warning.
- **`... is not an ldp ask cassette`, or `the cassette has 3 responses, and the run asked for a response to turn 4`.** `--replay` was given a file that is not a cassette, or a run that needs more turns than the file has. A cassette answers the question that it was written for, and the tools run for real, so a question that it was not written for can ask for something that the file does not have.

## What to read next

- [Ask a question](https://github.com/tusharchou/local-data-platform#ask-a-question) in the README is the reference for what the model is sent, the context pack, the layers and the flags.
- [The agents guide](agents.md) shows the tools that the model has and the guardrails around them, including `search_catalog` and the hint of a failed query.
- [The gold layer guide](gold.md) builds the tables and the metrics that this chapter asks about.
- [The evaluation set](https://github.com/tusharchou/local-data-platform/blob/main/examples/ask/eval/README.md) has the 55 questions, how a question is graded, and how to record a model.
- `make demo-ask` runs questions like these in one command. It asks about the restaurant lake when the `dbt` and `excel` extras are installed, and about the robots and the rides when they are not.
