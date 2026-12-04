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
