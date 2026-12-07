"""``metadata.insight``: a config that names a template, and the config that it becomes.

A dataset config writes an insight in place of a source::

    "metadata": {
      "insight": {
        "template": "activity",
        "inputs": {"events": "../config/orders.json"},
        "params": {"entity": "customer_id", "time": "order_ts", "grain": "month"}
      },
      "target": {"name": "monthly_activity", "format": "ICEBERG", "catalog": {...}}
    }

:func:`expand_metadata` turns it into the metadata of an ordinary config, which every part of the library already
runs. The ``DUCKDB`` source with ``inputs`` that a gold table is defined by is made from the template. Its ``sql`` is
the template with the parameters written into it and each table written as the name that the input config gives its
table. The contract of the template and its quality checks go under the ``docs`` and the ``quality`` of the config,
which may add to them and change them. A target that names no ``write_mode`` replaces its table, because an insight is
a function of the whole of its input.

The ``insight`` key is gone from the expanded metadata, and the source says where it came from in ``source.insight``.
So a config that was expanded is a plain config, and ``ldp run``, ``ldp plan``, ``ldp gold build``, the monitors and the
scheduler have nothing to learn.

Reading a file, here, means reading the ``metadata.target.name`` of each input config. This module imports nothing
outside the standard library, so the spec and the config can use it.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any

from local_data_platform.exceptions import ConfigError
from local_data_platform.insights.model import Template, suggest
from local_data_platform.insights.registry import find_template, template_names
from local_data_platform.paths import resolve_path

INSIGHT_KEYS = ("template", "inputs", "params")
"""The keys of a ``metadata.insight`` block."""

DEFAULT_WRITE_MODE = "overwrite"
"""How an insight is written when its target says nothing, because the table is a function of its whole input."""


# ---------------------------------------------------------------------- checking the block


def block_problems(block: Any) -> list[tuple[str, str]]:
    """Every problem of a ``metadata.insight`` block, as ``(path, message)`` with the path relative to the block.

    It reads no file and imports nothing heavy. It checks the shape of the block, that the template is one that is
    registered, that every table of the template has a config, and that every parameter has a value of its kind.
    Whether a config file is there is checked when the block is expanded.
    """
    if not isinstance(block, Mapping):
        return [("", f"must be an object with 'template', 'inputs' and 'params', got {type(block).__name__}")]
    problems: list[tuple[str, str]] = []
    unknown = sorted(set(map(str, block)) - set(INSIGHT_KEYS))
    if unknown:
        problems.append(("", f"has unknown keys {unknown}; allowed: {list(INSIGHT_KEYS)}"))
    name = block.get("template")
    if not isinstance(name, str) or not name.strip():
        return problems + [(".template", f"is required and names the template. The templates are "
                                         f"{', '.join(template_names())}")]
    template = find_template(name)
    if template is None:
        return problems + [(".template", f"{name!r} is not an insight template. The templates are "
                                         f"{', '.join(template_names())}.{suggest(name, template_names())}")]
    problems.extend(_inputs_problems(template, block.get("inputs")))
    problems.extend(template.param_problems(block.get("params"), ".params"))
    return problems


def _inputs_problems(template: Template, inputs: Any) -> list[tuple[str, str]]:
    roles = list(template.tables)
    if inputs is None:
        return [(".inputs", f"is required. It maps each table of the template, {', '.join(roles)}, to the path of the "
                            "dataset config that writes it")]
    if not isinstance(inputs, Mapping):
        return [(".inputs", f"must be an object that maps {', '.join(roles)} to the path of a dataset config, "
                            f"got {type(inputs).__name__}")]
    problems = []
    for role in inputs:
        if str(role) not in template.tables:
            problems.append((f".inputs.{role}", f"is not a table of the template {template.name!r}, whose tables are "
                                                f"{', '.join(roles)}.{suggest(str(role), roles)}"))
    seen: dict[str, str] = {}
    for role in roles:
        path = f".inputs.{role}"
        if role not in inputs:
            problems.append((path, f"is required. It is the dataset config that writes {template.tables[role]}"))
            continue
        value = inputs[role]
        if not isinstance(value, str) or not value.strip():
            problems.append((path, f"must be the path of a dataset config, got {value!r}"))
        elif value in seen:
            problems.append((path, f"is the same config as {seen[value]}, and a config writes one table"))
        else:
            seen[value] = path
    return problems


# ---------------------------------------------------------------------- the contract


def contract_of(template: Template, values: Mapping[str, Any], docs: Any, quality: Any) -> tuple[Any, Any]:
    """The ``docs`` and ``quality`` of a config, with the contract of its template under them.

    ``docs`` keeps every key that the config sets, and the template fills in the rest. ``columns`` and ``tags`` are
    merged, so a config adds a column or a tag and changes the words of one. ``quality`` has the checks of the
    template first and then the checks of the config, and the ``on_failure`` of the config, or ``fail``. A value of
    the wrong type is left as it is, so that the check of the block says what is wrong with it.

    Args:
        template: The template.
        values: The value of every parameter.
        docs: The ``metadata.docs`` of the config, or ``None``.
        quality: The ``metadata.quality`` of the config, a list of checks or an object, or ``None``.

    Returns:
        ``(docs, quality)``, as blocks.
    """
    base = template.contract(values)
    if docs is None:
        merged_docs: Any = base
    elif isinstance(docs, Mapping):
        merged_docs = {**base, **{key: value for key, value in docs.items() if key not in ("columns", "tags")}}
        columns = docs.get("columns")
        merged_docs["columns"] = ({**base["columns"], **columns} if isinstance(columns, Mapping)
                                  else base["columns"] if columns is None else columns)
        tags = docs.get("tags")
        merged_docs["tags"] = ([*base["tags"], *(tag for tag in tags if tag not in base["tags"])]
                               if isinstance(tags, list) else base["tags"] if tags is None else tags)
    else:
        merged_docs = docs
    checks = [dict(check) for check in template.checks]
    if quality is None:
        merged_quality: Any = {"on_failure": "fail", "checks": checks}
    elif isinstance(quality, list):
        merged_quality = {"on_failure": "fail", "checks": [*checks, *quality]}
    elif isinstance(quality, Mapping):
        own = quality.get("checks", [])
        merged_quality = {**quality, "on_failure": quality.get("on_failure", "fail"),
                          "checks": [*checks, *own] if isinstance(own, list) else own}
    else:
        merged_quality = quality
    return merged_docs, merged_quality


def contract_metadata(metadata: Mapping[str, Any]) -> Mapping[str, Any]:
    """The metadata of a config with the contract of its insight in ``docs``, and with no file read.

    For a config that has no insight this is the metadata as it is. It lets the spec check the contract of an insight
    config, which is the one that the table is held to, before the input configs are read.
    """
    block = metadata.get("insight") if isinstance(metadata, Mapping) else None
    template = find_template(block.get("template")) if isinstance(block, Mapping) else None
    if template is None:
        return metadata
    params = block.get("params")
    if template.param_problems(params):
        return metadata
    docs, quality = contract_of(template, template.resolve(params), metadata.get("docs"), metadata.get("quality"))
    return {**metadata, "docs": docs, "quality": quality}


# ---------------------------------------------------------------------- expanding


def _table_name(role: str, path: str, base_dir: str | os.PathLike | None) -> str:
    """The name of the Iceberg table that an input config writes, which is what its table is registered as."""
    where = f"metadata.insight.inputs.{role}"
    file = resolve_path(path, base_dir)
    if not file.is_file():
        raise ConfigError(f"{where}: the config file {file} does not exist")
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ConfigError(f"{where}: {file} cannot be read as a dataset config: {error}") from None
    metadata = data.get("metadata") if isinstance(data, Mapping) else None
    target = metadata.get("target") if isinstance(metadata, Mapping) else None
    name = target.get("name") if isinstance(target, Mapping) else None
    if not isinstance(name, str) or not name:
        raise ConfigError(f"{where}: {file.name} has no metadata.target.name, so there is no table to read")
    return name


def expand_metadata(metadata: Mapping[str, Any], *, base_dir: str | os.PathLike | None = None) -> Mapping[str, Any]:
    """The metadata of a config whose ``insight`` is replaced by the source that it makes.

    Args:
        metadata: The ``metadata`` of a dataset config.
        base_dir: The folder that the paths of the config are relative to, which is the folder of its file.

    Returns:
        The metadata as it is when it has no ``insight``. Otherwise a new dict without ``insight``, with a ``source``
        that is a ``DUCKDB`` source with ``inputs`` and the rendered ``sql``, with ``docs`` and ``quality`` that hold
        the contract of the template, and with a ``write_mode`` in the target. ``source.insight`` says the template,
        the inputs and the value of every parameter.

    Raises:
        ConfigError: If the config has a ``source`` as well, if the block is not valid, or if an input config is not
            there or has no table name. The message starts with the path of the problem.
    """
    if not isinstance(metadata, Mapping) or "insight" not in metadata:
        return metadata
    if "source" in metadata:
        raise ConfigError("metadata.source: an insight makes its own source, so a config has an insight or a source, "
                          "and not both")
    block = metadata["insight"]
    problems = block_problems(block)
    if problems:
        path, message = problems[0]
        raise ConfigError(f"metadata.insight{path}: {message}")
    template = find_template(block["template"])
    values = template.resolve(block.get("params"))
    inputs = {role: block["inputs"][role] for role in template.tables}
    names = {role: _table_name(role, path, base_dir) for role, path in inputs.items()}
    target = metadata.get("target")
    named = target.get("name") if isinstance(target, Mapping) else None
    source = {"name": named if isinstance(named, str) and named else template.name, "format": "DUCKDB",
              "inputs": list(inputs.values()), "sql": template.render(values, names),
              "insight": {"template": template.name, "inputs": inputs, "params": values}}
    expanded = {key: value for key, value in metadata.items() if key != "insight"}
    expanded["source"] = source
    expanded["docs"], expanded["quality"] = contract_of(template, values, metadata.get("docs"),
                                                        metadata.get("quality"))
    if isinstance(target, Mapping) and target.get("write_mode") is None:
        expanded["target"] = {**target, "write_mode": DEFAULT_WRITE_MODE}
    return expanded


def is_expanded(metadata: Any) -> bool:
    """Whether the metadata has the source of an insight, so it was made by :func:`expand_metadata`."""
    source = metadata.get("source") if isinstance(metadata, Mapping) else None
    return isinstance(source, Mapping) and isinstance(source.get("insight"), Mapping)


__all__ = ["DEFAULT_WRITE_MODE", "INSIGHT_KEYS", "block_problems", "contract_metadata", "contract_of",
           "expand_metadata", "is_expanded"]
