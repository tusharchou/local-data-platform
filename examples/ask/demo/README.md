# The demo of `ldp ask`

`make demo-ask` builds some lakes, finds a table with `ldp search`, asks three questions with `ldp ask`, and scores the
assistant with `ldp ask-eval`. The [ask guide](../../../docs/ask.md) walks through the same commands one at a time.

| File | What it is |
|---|---|
| `run.py` | The script that `make demo-ask` runs after it has built the lakes |
| `cassettes/` | Six cassettes, one for each question that the demo asks |
| `write_cassettes.py` | Writes the cassettes from a table of questions and the calls that answer each |

## What it runs

```bash
make demo-ask
```

The target runs `ldp demo` for the rides when `ldp_demo/rides.json` is not there, builds the robot example into
`ldp_demo/robotics`, and builds the gold layer of the restaurant example into `ldp_demo/restaurant`. The restaurant needs
the `dbt` and `excel` extras, and without them the target prints a skip line and the demo uses the rides and the robots.
Then `run.py` does these things.

1. It runs `ldp search` for a table.
2. It asks three questions with `ldp ask`. In the replayed answers one is a metric query, in one the first query names a
   column that the table does not have and the next is corrected, and in the third the guard refuses a DELETE of all the
   orders, or of all the rides when there is no restaurant lake. A model that is asked may go another way. It shows the
   snapshots of the table of the third question before it, and checks that they are the same after it.
3. It scores the assistant with `ldp ask-eval --replay` on the questions of the evaluation set of `examples/ask/eval`
   that are about the lakes that it has.
4. It prints where the transcripts and the audit log are.

## Who answers

`--mode` says who answers the three questions, and `make demo-ask ASK_MODE=replay` passes it on.

| Mode | What happens |
|---|---|
| `auto` | The default. It asks the model when the `anthropic` package is installed and credentials are found, which are `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` or the sign-in of `ant auth login`. Otherwise it replays the cassettes, and each answer says `replayed, no model was called`. |
| `replay` | It reads the answers from `cassettes/` and reads no credentials. `make demo-all` runs it this way, so a key in your environment is never used by accident. |
| `live` | It asks the model, and stops with the install command or the way to sign in when it cannot. |

Asking the model calls the Anthropic API, which costs money. The score at the end is always a replay.

## The cassettes are scripted

No model produced the cassettes in this folder, and nothing in them was recorded from the API. `write_cassettes.py`
writes each one from the question that it answers, the calls that a model would make to the tools, and the answer. So
they show what the commands print, and they say nothing about how well a model answers. The header of each one says
`"origin": "scripted"`.

A replay does not look at the question that you type. It gives the next response in the file, and the tools run on the
tables for real, so the SQL, the rows and the snapshots that you see are the real ones. Each cassette goes with its own
question, which `run.py` and the guide pass.

To make a cassette from a real model, ask with `--record`. This calls the API.

```bash
ldp ask --config ldp_demo/restaurant/config --record my_question.json "What was the churn rate in each month?"
```

After a change to the cassettes of the generator, or to the version of the system prompt, which is `PROMPT_VERSION`
in `src/local_data_platform/ask/prompts.py`, write the files again and commit them.

```bash
python examples/ask/demo/write_cassettes.py
```

`tests/test_ask_demo.py` fails when a cassette is not what the script would write, when a replay does not give the
status, the failed queries and the rows that each question is meant to give, and when the Makefile and the script
disagree.
