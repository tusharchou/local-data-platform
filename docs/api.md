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

`ldp search` and the `search_catalog` tool of `ldp mcp` rank tables by what they say about themselves, with BM25 from the
standard library and no model. `search_tables` reads the tables that discovery found and ranks them for some words, and
`search_documents` ranks what `document_of` read, so a test or a notebook can search with no catalog at all. An `Index`
is BM25 over any documents that have weighted fields. [Finding a table](agents.md#finding-a-table) shows what an agent
gets back.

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
        - Index
        - Hit
        - query_terms
        - stem
