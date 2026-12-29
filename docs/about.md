# About Local Data Platform

Local Data Platform is a full data platform in a box. It covers the layers that data passes through inside a company,
from storing and modelling the data to running it on a schedule, serving trusted gold tables, watching them, reporting
on them, analysing them and answering questions about them in plain English. Apart from the model that answers those
questions, it runs on a laptop with no server to install, the default setup needs no cloud account, and a pipeline
config can name a shared catalog and object storage when you need them.

## Who it is for

Local Data Platform is for people who need a data platform and do not want to run one yet.

- A small business, or the one person in it who owns the data, can store its sales and customer exports, model them, serve numbers they can trust, report on them and ask questions of them, without renting a cloud warehouse.
- A data engineer can build and test pipelines on a laptop before paying for cloud infrastructure, and then change the catalog and the paths of the same configs to use a shared catalog and object storage.
- Someone who is learning can follow the data of one restaurant chain through the guides, from a raw export to a plain-English answer, and see how a lakehouse works at each step.
- Someone who builds agents or notebooks gets reproducible access to the tables, through a read-only MCP server and pinned dataset versions.

## Why local first

The default setup is a SQLite catalog and a warehouse folder. Storing and querying data with it needs no server, no cloud account and no network, and the data stays in folders that you choose. That makes it cheap to try, easy to test and easy to hand to an agent.

When the tables have to be shared, the `catalog` block of a config can name a `rest` or a `glue` catalog and the paths can start with `s3://`. A pipeline can use them with a changed config and the credentials in your environment, and the `glue` catalog also needs the `glue` extra. [Catalogs and object storage](catalogs.md) shows how.

## What it is not

- It is not a hosted service. The `rest` and `glue` catalogs and `s3://` storage are available from a config today. Their tests run against local servers, and the tests against Apache Iceberg's REST catalog test server run only when you opt in. The rest of the move to the cloud, which includes profiles, a cloud runner and Google Cloud Storage tested end to end, is the last milestone of the [roadmap](roadmap.md), 0.2.0 Cloud Integration, and it has not been released.
- It is not a model. `ldp ask` and `ldp ask-eval` are the only `ldp` commands that call one, and to ask a model for real they need the `llm` extra and Anthropic credentials of your own. A real `ldp ask` sends the question, what the tables and the metrics say about themselves, the SQL that the model writes and what its tools return from the tables, which includes rows, to the Anthropic API, and `--no-rows` keeps every cell value back. The [Ask guide](ask.md) shows what goes to the API. No model has been scored on `ldp ask-eval` yet, so `ldp ask` has no accuracy baseline. Every other command, `ldp search` included, calls no model.

## Where to go next

- The [Quickstart](quickstart.md) installs the package and runs the offline demo.
- The [Recipes](recipes.md) are short, runnable examples of the Python API.
- The [Roadmap](roadmap.md) lists the milestones and what each one adds.
- The [Contributing Guide](contributing.md) says how to help.
