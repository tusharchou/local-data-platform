# API Docs

This section provides a detailed reference for the `local-data-platform` public API.

::: local_data_platform

## Reports

The Python side of `ldp report`, which the [reporting guide](reporting.md) and the
[recipe that builds a report from Python](recipes.md#build-a-report-from-python) use. `load_report` reads a report file,
`run_queries` runs its queries on the tables of the current gold release, `build_report` writes it as a page, as Markdown
or as JSON, `build_site` builds a folder of reports into a site and `send_report` delivers one report to its
destinations once for each window.

::: local_data_platform.report.spec
    options:
      heading_level: 3
      show_source: false
      members:
        - Report
        - load_report
        - read_report
        - validate_report
        - report_files

::: local_data_platform.report.engine
    options:
      heading_level: 3
      show_source: false
      members:
        - run_queries
        - check_report
        - ReportRun

::: local_data_platform.report.build
    options:
      heading_level: 3
      show_source: false
      members:
        - build_report
        - Build
        - ReportBuildError

::: local_data_platform.report.health
    options:
      heading_level: 3
      show_source: false
      members:
        - ReportHeld

::: local_data_platform.report.site
    options:
      heading_level: 3
      show_source: false
      members:
        - build_site
        - Site

::: local_data_platform.report.deliver
    options:
      heading_level: 3
      show_source: false
      members:
        - send_report
        - Sent

## The dashboard

`ldp dashboard` is a command, and [the guide to it](dashboard.md) is the reference. What each of its pages shows is plain
Python that needs neither marimo nor Altair, so it can be used and tested on its own.

::: local_data_platform.dashboard.service
    options:
      heading_level: 3
      show_source: false
      members:
        - Dashboard
        - Settings

## Insights

The Python side of `ldp insights`, which [the insights guide](insights.md) walks through. A `Template` is SQL with a hole
for each table and each parameter, the contract of the table that it makes and the checks that the table has to pass, and a
`Param` says what a value may be and how it is written into the SQL. `register_template` adds a template of your own, and
`get_template` returns one by name. `Config.from_json(path).source["sql"]` is the SQL that an insight config runs.

::: local_data_platform.insights
    options:
      heading_level: 3
      show_source: false
      members:
        - Template
        - Param
        - register_template
        - unregister_template
        - get_template
        - find_template
        - template_names
        - templates

## Profiles

`ldp profile` and the `profile_table` tool of `ldp mcp` show what each column of a table holds. The module does not import
DuckDB, because the caller gives it a function that runs SQL, so the command line and the sandbox of the MCP server share
the code.

::: local_data_platform.table_profile
    options:
      heading_level: 3
      show_source: false
      members:
        - Profile
        - profile_relation
        - profile_text

## Search

`ldp search` and the `search_catalog` tool of `ldp mcp` rank tables by what they say about themselves, with BM25 from
the standard library and no model, and the gold tables come before the silver and bronze ones whatever their score.
`search_tables` reads the tables that discovery found and ranks them for some words, and `search_documents` ranks what
`document_of` read, so a test or a notebook can search with no catalog at all. An `Index` is BM25 over any documents
that have weighted fields. [Finding a table](agents.md#finding-a-table) shows what an agent gets back.

`ldp search --table` and `search` rank the rows of a table. `search` finds the table in some configs or catalogs, reads
its current snapshot and ranks its text columns for the words, and `search_records` does the same for a table that
`discover_tables` already found. The result has the rows in rank order, `get(rank)` for the row at a rank and
`rank_of(row_id)` for the rank of a row. Two engines rank the rows with the same formula, which is BM25F with the length
of each column counted by itself. `FieldIndex` is the one in the standard library, and DuckDB's `fts` extension is the
other, used by `engine="auto"` when it is installed. **No engine downloads anything.** The extension is installed once,
by a person, with `python -c "import duckdb; duckdb.sql('INSTALL fts')"`, and without it `engine="fts"` raises
`EngineNotFound` and `engine="auto"` uses the standard library. So it does with a file that is there and cannot be
loaded, such as a copy that stopped, and its message says to install it again with `FORCE INSTALL fts`, which `INSTALL`
does not do over a file. The `fts` engine was checked with DuckDB 2.0.1. DuckDB 1.1.0 keeps the extension inside its
Python package, where `LOAD` does not look, so there `engine="fts"` raises `EngineNotFound` however it is installed.
They give a row the same score when they count the same words, and they can count different words. DuckDB cuts the ends
of words with the Porter stemmer and the `stem` of the standard library is lighter, so `tradition` and `traditional` are
one word for DuckDB and two for the standard library. A text beyond ASCII can differ too, because the standard library
folds it with NFKD and `casefold`, which read the German sharp s as `ss` and a superscript two as a plain `2`, and drops
every word of one character, where DuckDB lowers the case, takes the accents off and drops only the words of one
character that are ASCII. A script that writes its vowels as marks, such as Devanagari, has few words or none for the
standard library, which cuts a word at each mark, and DuckDB takes the marks off and keeps the word.
`engine="stdlib"` gives the same ranking on every machine.

The 8 indexes used last are kept in memory, one for each table with the id column, the columns and the engine that were
searched. Each is tied to the snapshot of the table it was built from, and is built again after the table changes.
`SearchResult.cached` is true when the search reused an index that an earlier search built, and `clear_cache` frees
them all. A table of more than `max_rows` rows, 100,000 by default, is
refused and not cut. On one laptop, with made-up text, building the index of 100,000 rows of three text columns took 2.3
seconds with the standard library and 1.4 with DuckDB, a search then took 5.5 and 11.8 milliseconds, and the process
peaked at 171 MB and 399 MB. At 10,000 rows the two built the index in 0.22 and 0.18 seconds. It was one run on one
machine, so read the figures as the order of magnitude.

::: local_data_platform.search
    options:
      heading_level: 3
      show_source: false
      members:
        - search_tables
        - search_documents
        - document_of
        - CatalogSearch
        - TableHit
        - TableDocument
        - Column
        - search
        - search_records
        - SearchResult
        - RecordHit
        - clear_cache
        - Index
        - FieldIndex
        - Hit
        - query_terms
        - stem

## Ask

`ldp ask` and `ask` answer a question about the tables in words. A model is given the read-only tools of `ldp mcp`, which
`LakeTools.call()` runs, so the guard, the sandbox, the row cap and the audit are the ones of the server. `ask` returns an
`AskResult` whose `rows` are always the rows of a query that LDP ran through those tools, and never text that the model
wrote, though a value that the model wrote into its SQL is in the rows as it is. Its `status` is `answered` only when
that run read a table of the lake and confirmed the answer, which does not mean that the SQL is the right one. `run` is
the loop over a `LakeTools` and a `ModelClient` that the caller has made, and `AskOptions` holds its limits.

The loop talks to a `ModelClient`, an object with one method, `create(request) -> response`, where both are the plain JSON
dicts of the Messages API. `AnthropicClient` is the real one and the only code that imports the `anthropic` package, which
the `llm` extra installs. It returns the JSON body of the API's answer unchanged, so the history of a run is what the model
wrote, but for the blocks that the loop leaves out of a response that fell back to another model. `ReplayClient` answers
from a list of responses and keeps a copy of each request, which is what `ldp ask --replay` and the tests of the command
run on, and `RecordingClient` saves the responses of another client as a cassette that `read_cassette` and
`ldp ask --replay` read. The tests of the loop use a scripted client of their own.

What the model reads before it asks for anything is the context pack. `table_context(table)` gives one table as a block
of JSON with its description, layer, owner, grain, primary key, columns with their types and docs, metrics, join keys,
accepted values and latest quality verdict, read from the keys that `ldp run` and `ldp gold sync` write, from the
metrics files and from `_ldp`, and from the config of the table when it has no contract. `build_pack(tables)` puts the
blocks of some tables into one text, the gold tables first, and cuts it at a number of estimated tokens by leaving out
the tables at the bottom. It holds nothing that changes without a commit, so two packs built with no commit between them
are the same bytes, which is what lets the API serve the start of the next request from its prompt cache. `freshness_of`
and `freshness_note` are the part that does change, when each table was last committed, and it goes after the question.

::: local_data_platform.ask
    options:
      heading_level: 3
      show_source: false
      members:
        - ask
        - run
        - AskOptions
        - AskResult
        - Attempt
        - Step
        - TableRead
        - Usage
        - ModelClient
        - AnthropicClient
        - ReplayClient
        - RecordingClient
        - read_cassette
        - ModelError
        - ModelAuthError
        - ModelRequestError
        - ModelUnavailable
        - CassetteExhausted
        - CredentialsNotFound

`ldp ask-eval` scores `ask` on a set of questions, and `local_data_platform.ask.evaluate` is the code behind it. A
`Question` has the words that go to the model, what it expects (`answer`, `cannot_answer` or `refused`), and for an
answer a reference SQL. `evaluate` asks every question with `run` over one `LakeTools`, with each table at the snapshot
that the current release holds for it, or as it is when no release holds it, and `grade` passes a run when LDP's own
run of the SQL of its answer gives the rows of the reference SQL. `difference` compares two results as multisets, in
order only when the question says so, with numbers within its tolerance or a relative 1e-9 and the names of the
columns ignored. `summarize` gives the accuracy, the accuracy on the first try, the share of the questions in which a
query failed that were right in the end, the attempts, the tokens, the estimated cost and the latency. The cost comes
from `PRICES`, and a model that it does not list has no estimate. `replay_clients`, `recording_clients`,
`install_recording` and `write_manifest` keep the responses of a model as a cassette for each question, with what
each scored, so that a replay can find out whether it scores the same. A recording is made in a folder of its own,
and `install_recording` puts it in place of the old cassettes, which the command does only when no question ended
with a model error.

::: local_data_platform.ask.evaluate
    options:
      heading_level: 3
      show_source: false
      members:
        - Question
        - load_questions
        - parse_question
        - select
        - evaluate
        - evaluate_one
        - grade
        - difference
        - summarize
        - score_of
        - ItemResult
        - Reference
        - ReferenceFailed
        - run_reference
        - run_references
        - at_the_release
        - cost_of
        - load_prices
        - PRICES
        - PRICES_AS_OF
        - cassette_path
        - replay_clients
        - recording_clients
        - prepare_recording
        - install_recording
        - write_manifest
        - read_manifest
        - manifest_problems
        - ReportWriter
