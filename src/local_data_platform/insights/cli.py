"""The ``ldp insights`` commands.

``ldp insights list [--json]`` lists the templates, with the question that each answers. ``ldp insights show TEMPLATE
[--json]`` shows what a template reads, which parameters it takes, which columns it returns and which checks its table
has to pass. ``ldp insights render CONFIG [--json]`` prints the SQL that ``ldp run`` executes for an insight config.
``cli.py`` wires this in with :func:`add_cli`. Nothing here reads a table or needs DuckDB.
"""

import argparse
import json
from collections.abc import Sequence
from typing import Any


def add_cli(subparsers: Any, parents: Sequence[Any] = ()) -> Any:
    """Register ``ldp insights`` on the ``ldp`` sub-command parser.

    Args:
        subparsers: The object ``argparse.ArgumentParser.add_subparsers()`` returned.
        parents: Parent parsers for shared options such as ``-v``.

    Returns:
        The ``insights`` parser.
    """
    parents = list(parents)
    insights = subparsers.add_parser(
        "insights", parents=parents,
        help="the questions a data scientist is asked first, as SQL templates over your tables",
        description="An insight is a dataset config with a metadata.insight where a source would be. It names a "
                    "template, the config of each table the template reads and the value of each parameter. A run "
                    "makes an Iceberg table from it, with the contract and the quality checks of the template, so "
                    "the table is a gold table that is documented and checked. The commands show what the templates "
                    "are and what a config makes of one.",
        epilog="Exit status is 0 on success and 1 on an error. Example: ldp insights show activity")
    actions = insights.add_subparsers(dest="insights_command", metavar="COMMAND")

    def usage(args: argparse.Namespace) -> int:
        insights.print_help()
        return 1

    insights.set_defaults(handler=usage)

    listing = actions.add_parser(
        "list", parents=parents, help="list the templates with the question that each answers",
        description="One row for each template that is registered: its name and the question it answers. Nothing is "
                    "read from a table.",
        epilog="Example: ldp insights list")
    listing.add_argument("--json", action="store_true", help="print the templates in full, as JSON")
    listing.set_defaults(handler=_cmd_list)

    show = actions.add_parser(
        "show", parents=parents, help="show what a template reads, takes and returns",
        description="The tables the template reads, the parameters it takes with their kinds and defaults, the "
                    "columns it returns, the checks its table passes and an example of the metadata.insight block "
                    "that uses it.",
        epilog="Example: ldp insights show activity")
    show.add_argument("template", metavar="TEMPLATE", help="the name of a template, from ldp insights list")
    show.add_argument("--json", action="store_true", help="print the template in full, as JSON")
    show.set_defaults(handler=_cmd_show)

    render = actions.add_parser(
        "render", parents=parents, help="print the SQL that a run of an insight config executes",
        description="Read an insight config and print the query that the template makes of it, with the "
                    "parameters written into it and each table written as the name that its config gives it. "
                    "It is the text that ldp run gives to DuckDB, nothing is run, and no table is read.",
        epilog="Example: ldp insights render ldp_demo/restaurant/insights/monthly_activity.json")
    render.add_argument("config", metavar="CONFIG", help="a dataset config that has a metadata.insight")
    render.add_argument("--json", action="store_true", help="print the template, the inputs, the parameters and the "
                                                            "SQL, as JSON")
    render.set_defaults(handler=_cmd_render)
    return insights


def _cmd_list(args: argparse.Namespace) -> int:
    from local_data_platform.insights import templates

    found = templates()
    if args.json:
        print(json.dumps([template.to_dict() for template in found], indent=2))
        return 0
    width = max((len(template.name) for template in found), default=4)
    for template in found:
        print(f"{template.name.ljust(width)}  {template.summary}")
    print(f"\nldp insights show {found[0].name if found else 'TEMPLATE'} says what a template takes and returns.")
    return 0


def _check_text(check: dict[str, Any]) -> str:
    return ", ".join(f"{key} {', '.join(map(str, value)) if isinstance(value, list) else value}"
                     for key, value in check.items() if key != "check")


def _limits(param: Any) -> str:
    """The words that say how many items a list takes, how small a number may be, and what a value may not equal."""
    unit = ""
    extra = f" One of {', '.join(param.choices)}." if param.choices else ""
    for label, bound in (("At least", param.minimum), ("At most", param.maximum)):
        if bound is not None:
            if param.kind == "strings":
                unit = " item" if bound == 1 else " items"
            extra += f" {label} {bound}{unit}."
    if param.different_from:
        extra += f" Not the same as {param.different_from}."
    return extra


def _default_text(param: Any) -> str:
    if param.required:
        return "required"
    if param.kind == "strings":
        return f"default {', '.join(param.default) or 'none'}"
    return f"default {param.default}"


def _example_value(param: Any) -> Any:
    if not param.required:
        return param.default
    return [f"<{param.name}>"] if param.kind == "strings" else f"<{param.name}>"


def _show_text(template: Any) -> str:
    lines = [template.name, f"  {template.summary}", "",
             "tables, each the dataset config that writes it, in metadata.insight.inputs"]
    width = max(len(role) for role in template.tables)
    lines += [f"  {role.ljust(width)}  {text}" for role, text in template.tables.items()]
    lines += ["", "parameters, in metadata.insight.params"]
    rows = []
    for param in template.params:
        rows.append((param.name, param.kind, _default_text(param), f"{param.description}{_limits(param)}"))
    widths = [max(len(row[position]) for row in rows) if rows else 0 for position in range(3)]
    lines += ["  " + "  ".join([cell.ljust(widths[position]) for position, cell in enumerate(row[:3])] + [row[3]])
              for row in rows]
    lines += ["", f"the table is gold, {template.grain}", f"  {template.description}"]
    width = max(len(column) for column in template.columns)
    lines += [f"  {column.ljust(width)}  {text}" for column, text in template.columns.items()]
    if template.primary_key:
        lines.append(f"  primary key {', '.join(template.primary_key)}")
    lines += ["", "quality checks, which a run has to pass before it writes"]
    check_width = max((len(check["check"]) for check in template.checks), default=0)
    lines += [f"  {check['check'].ljust(check_width)}  {_check_text(check)}" for check in template.checks] or ["  none"]
    example = {"template": template.name, "inputs": {role: f"<{role} config>" for role in template.tables},
               "params": {param.name: _example_value(param) for param in template.params}}
    lines += ["", "example", "  " + json.dumps({"metadata": {"insight": example}}, indent=2).replace("\n", "\n  ")]
    return "\n".join(lines)


def _cmd_show(args: argparse.Namespace) -> int:
    from local_data_platform.insights import get_template

    template = get_template(args.template)
    print(json.dumps(template.to_dict(), indent=2) if args.json else _show_text(template))
    return 0


def _cmd_render(args: argparse.Namespace) -> int:
    from local_data_platform import Config
    from local_data_platform.exceptions import ConfigError
    from local_data_platform.insights import is_expanded

    config = Config.from_json(args.config)
    if not is_expanded(config.metadata):
        raise ConfigError(f"{args.config} is not an insight config. It has a metadata.source and no metadata.insight")
    source = config.metadata["source"]
    if args.json:
        print(json.dumps({"config": config.identifier, **source["insight"], "sql": source["sql"]}, indent=2))
    else:
        print(source["sql"])
    return 0
