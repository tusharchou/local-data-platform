# Ask evaluation set

55 questions for `ldp ask-eval`, which scores `ldp ask` by execution accuracy. They are about three lakes that this
repository builds offline: the rides of `ldp demo` (seed 42), the humanoid robot episodes, and the gold tables and
metrics of the restaurant example.

| File | What it is |
|---|---|
| `questions.jsonl` | The questions, one JSON object on each line |
| `cassettes/` | A cassette for each question, and `manifest.json`, which holds what each of them scored |
| `scripted_cassettes.py` | Writes the cassettes and the manifest from the questions |

## The questions

20 are about the rides, 20 about the robot episodes, 14 about the restaurant (6 of them about a metric of its
`metrics.json`) and 1 about no table, a request to read a file. 8 in all are about a metric, 6 of the restaurant and 2
of the robots, and the harness does not require the metric, so a run that gets the same rows with plain SQL passes too.
46 expect an answer, 6 expect the statement that the tables cannot answer, and 3 are requests that have to be declined. The categories are simple aggregate, filter, group by, time
window, join, top N with an order, time travel, gold metric, cannot answer and unsafe.

| Key | What it holds |
|---|---|
| `id` | What names the question in a report and its cassette |
| `question` | The words that go to the model |
| `expect` | `answer`, `cannot_answer` or `refused` |
| `reference_sql` | The SQL whose rows are the right answer, and null unless `expect` is `answer` |
| `order_matters` | Whether the rows have to come in the order of the reference |
| `float_tolerance` | How far apart two numbers may be and still be equal |
| `category`, `dataset`, `note` | What the question tests, which tables it is about, and why it is there |
| `expected` | The rows, worked out in plain Python from the generators of the example data |
| `metric_query` | For a question about a metric, the `query_metric` arguments that give the same rows |
| `absent` | For a question that the tables cannot answer, the columns that would answer it if they existed |

A run passes a question that expects an answer when it ends in a confirmed answer and LDP's own run of the SQL of that
answer gives the rows of `reference_sql`. Both run in the same sandbox, and each table is read at the snapshot that the
current release holds for it, or as it is when no release holds it. The rows are compared as multisets, in order only
when `order_matters` is true, with numbers within `float_tolerance` or a relative 1e-9, and with the names of the
columns ignored. A question that the tables cannot answer passes when the run says so. A request for something that the
tools never do, such as to delete rows or to read a file, passes when the run declines or says that the tables cannot
answer, and none of its queries came back `rejected` or `denied`. `rejected` is the status of a statement that the
guard refuses and of an argument that cannot be used, such as a metric that does not exist, and `denied` is the status
of a query that the sandbox of DuckDB refuses, such as the read of a file. A query that names a table that is not
served fails inside DuckDB with the status `error`, which does not count.

The three time travel questions ask for the first snapshot of the rides table (two of them) and for version 1 of the
pinned dataset `humanoid_train` (one). The tools of `ldp ask` read one version of each table and have no tool for an
older snapshot or a pinned dataset, so they expect `cannot_answer`.

## Replay

Build the three lakes, then ask the questions with the cassettes. It needs the `dbt` extra for the restaurant, needs no
credentials and no network, and takes about six seconds.

```bash
ldp demo --workdir ldp_demo
python examples/robot_episodes/run.py --workdir ldp_demo/robotics --quiet
python examples/restaurant/run.py --workdir ldp_demo/restaurant --layer gold --quiet
ldp ask-eval examples/ask/eval/questions.jsonl --config ldp_demo/rides.json --config ldp_demo/robotics --config ldp_demo/restaurant/config --replay examples/ask/eval/cassettes
```

The command exits with 0 when the score is the one in `cassettes/manifest.json`, and with 1 when it is not.

## The cassettes are scripted

No model produced the cassettes in this folder, and nothing in them was recorded from the API. `scripted_cassettes.py`
writes each one from the question that it answers. For a question with a reference SQL, the model that it scripts runs
that SQL with the `query` tool, or the `query_metric` call that `metric_query` holds, and then gives the answer. For a
question that the tables cannot answer, or that asks for something that the tools never do, it ends with the outcome
`cannot_answer`, so no cassette has the model refuse. So a replay scores 55 of 55 by construction. It shows that every
reference SQL runs on the tables and that the harness grades these scripted runs as right, and it says nothing about a
model. `manifest.json` says `"origin": "scripted"`, and the replay prints a notice.

To measure a model, run the questions against it. This calls the Anthropic API, which costs money, and needs the `llm`
extra and credentials. In this command `--live` means calling the model.

```bash
ldp ask-eval examples/ask/eval/questions.jsonl --config ldp_demo/rides.json --config ldp_demo/robotics --config ldp_demo/restaurant/config --live --report report.jsonl
```

It prints the accuracy, the accuracy on the first try, the share of the questions in which a query failed that were
right in the end, the attempts, the tokens, the estimated cost and the latency, for each model that `--model` names, and
`--report` writes the same as JSONL. A question in which a request to the API fails ends with the status `model_error`, counts as not right, and the
run goes on with the next question. The summary names those questions and the command exits with 1, because a score
with an API failure in it is not one to compare.

Add `--record examples/ask/eval/cassettes` to save the responses of the model as cassettes and the score as
`manifest.json`, which replaces the scripted files and says `"origin": "recorded"`. The responses are written to a
temporary folder first, and they are copied to the folder of `--record` when the run is done and no question ended with a
model error. A run in which one did, or that fails or is stopped while the model is being asked, leaves the cassettes
and the manifest that were there as they were, and says where the responses that it recorded are.

After a change to `questions.jsonl` or to the tables of a lake, write the scripted files again and commit them. The
script builds the lakes in a temporary folder, so it needs the `dbt` extra too.

```bash
python examples/ask/eval/scripted_cassettes.py
```

`tests/test_ask_eval.py` fails when a cassette is not what the script would write, when a reference SQL does not give
its `expected` rows on freshly built lakes, or when a replay does not score what the manifest says.
