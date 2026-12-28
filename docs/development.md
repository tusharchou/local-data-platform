# Development & Documentation

## Requirements

- Python 3.12 or newer
- `make`
- Optional: [scala-cli](https://scala-cli.virtuslab.org) for the Spark and REST catalog demos and
  tests. It provisions its own JDK.

## Setup

```sh
make install   # creates .venv and installs the package with the dev and docs extras
make help      # lists every target
```

## Running Tests

```sh
make lint      # flake8
make test      # pytest, offline; the Spark and REST integration tests skip
```

The Spark tests are opt-in with `make spark-test` (`LDP_RUN_SPARK=1`), and the REST catalog tests
with `make rest-test` (`LDP_RUN_REST=1`). Both need [scala-cli](https://scala-cli.virtuslab.org).

The tests of the DuckDB engine of `ldp search --table` skip when DuckDB's `fts` extension is not installed, because
`ldp` never downloads an extension. To run them, install it once, with a network, by running
`python -c "import duckdb; duckdb.sql('INSTALL fts')"`. CI does that and sets `LDP_REQUIRE_FTS=1`, so that these
tests fail there and do not skip when the extension is missing.

The tests of the client of `ldp ask` that run the Anthropic SDK skip when the `llm` extra is not installed. They talk to a
server on 127.0.0.1 that `tests/ask_server.py` starts and never to the Anthropic API, and they need no key, so run them
with `pip install -e ".[dev,llm]"`. CI installs the extra. No test of `ldp ask` calls a model, and a change to the
prompt or to the request has to be tried by hand with a key of your own.

## Building & Serving Documentation

```sh
make docs        # mkdocs build --strict, the check CI runs
make serve-docs  # serves the docs on http://127.0.0.1:8000
```

Every page of `docs/` has to be in the `nav` of `mkdocs.yml`, and the strict build fails on a page that is not.
`tests/test_docs_navigation.py` checks the same thing without building the docs, and checks that the mission
paragraph of the [About](about.md) page is the one at the top of the README and of the docs home.
