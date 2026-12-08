"""What an insight template is: SQL with parameters, the tables it reads and the contract of the table it makes.

An insight is a question that a data scientist is asked first, such as how many customers were active in each month. A
template answers it with one SQL query over the tables of a lake. The query has holes, and a config fills them::

    SELECT CAST(date_trunc({grain}, {time}) AS DATE) AS period, count(*) AS events FROM {events} GROUP BY 1

A hole is a name in braces. A name is a **table**, which is the role that one of the tables of the config plays, or a
**parameter**. A parameter has a kind, and the kind decides what a value may be and how it is written into the SQL, so
a value is never pasted as it came. A column is quoted as an identifier, a choice and a string are quoted as string
literals, a list of strings is written as a list of those literals, and a number or a flag is written from its own
value, after it was checked. No value can end the query it is in.

The template also carries the contract of the table it makes: what it means, what one row is, what each column holds
and the quality checks that the table has to pass. A table that comes from a template is therefore a gold table that
is documented and checked before any config says a word about it.

This module imports nothing outside the standard library, so the spec and the config can use it. That is why the two
quoting rules are written here once more, because importing ``engine.duckdb.row_filter`` loads the whole engine.
"""

from __future__ import annotations

import difflib
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from local_data_platform.exceptions import ConfigError

PARAM_KINDS = ("column", "choice", "integer", "number", "boolean", "string", "strings")
"""The kinds of parameter. Each says what a value is and how it is written into the SQL."""

MAX_NAME = 255
"""The most characters of a column name."""

MAX_STRING = 1000
"""The most characters of a string parameter."""

_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_HOLE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class _Required:
    """The default of a parameter that has none, so a config has to give it a value."""

    def __repr__(self) -> str:
        return "REQUIRED"


REQUIRED: Any = _Required()


def is_name(text: Any) -> bool:
    """Whether ``text`` is a name that a template or a table or a parameter may have: lower case, digits and ``_``."""
    return isinstance(text, str) and bool(_NAME.match(text))


def suggest(word: str, words: Sequence[str]) -> str:
    """`` Did you mean 'x'?`` for the word that is closest to ``word``, or an empty string when none is close."""
    close = difflib.get_close_matches(str(word), list(words), n=1, cutoff=0.6)
    return f" Did you mean {close[0]!r}?" if close else ""


def quote_identifier(name: str) -> str:
    """``name`` as a DuckDB identifier, with the quotes inside it doubled."""
    return '"' + str(name).replace('"', '""') + '"'


def quote_string(value: str) -> str:
    """``value`` as a DuckDB string literal, with the quotes inside it doubled."""
    return "'" + str(value).replace("'", "''") + "'"


# ---------------------------------------------------------------------- a parameter


@dataclass(frozen=True)
class Param:
    """One parameter of a template.

    Attributes:
        name: The name of the hole in the SQL, lower case.
        kind: One of :data:`PARAM_KINDS`. ``column`` is the name of a column of the table, written as an identifier.
            ``choice`` is one of ``choices``, written as a string literal. ``integer`` and ``number`` are written as
            numbers, within ``minimum`` and ``maximum``. ``boolean`` is written as ``true`` or ``false``. ``string``
            is any text, written as a string literal. ``strings`` is a list of different strings, written as a
            ``VARCHAR[]`` list, and its ``minimum`` and ``maximum`` are the fewest and the most items.
        description: What the parameter means, for ``ldp insights show``.
        default: The value that a config that gives none gets. :data:`REQUIRED`, which is the default of the default,
            makes the parameter one that every config has to give.
        choices: The values of a ``choice``.
        minimum: The least value of an ``integer`` or a ``number``, or the fewest items of ``strings``.
        maximum: The greatest value of an ``integer`` or a ``number``, or the most items of ``strings``.
        different_from: The name of another parameter of the template whose value this one may not have, such as the
            kind of event of a reply, which is not the kind of event of the message.
    """

    name: str
    kind: str
    description: str
    default: Any = REQUIRED
    choices: tuple[str, ...] = ()
    minimum: int | float | None = None
    maximum: int | float | None = None
    different_from: str | None = None

    @property
    def required(self) -> bool:
        """Whether every config has to give a value."""
        return self.default is REQUIRED

    def definition_problems(self) -> list[str]:
        """What is wrong with the definition of the parameter itself, which only the author of a template can fix."""
        problems = []
        if not is_name(self.name):
            problems.append(f"the parameter name {self.name!r} must be lower case letters, digits and _, "
                            "and start with a letter")
        if self.kind not in PARAM_KINDS:
            return problems + [f"parameter {self.name}: the kind {self.kind!r} is not one of {list(PARAM_KINDS)}"]
        if not isinstance(self.description, str) or not self.description.strip():
            problems.append(f"parameter {self.name}: needs a description")
        if self.kind == "choice":
            if len(self.choices) < 2 or not all(isinstance(item, str) and item for item in self.choices):
                problems.append(f"parameter {self.name}: a choice needs at least two values, each a non-empty string")
            elif len(set(self.choices)) != len(self.choices):
                problems.append(f"parameter {self.name}: the choices list a value twice")
        elif self.choices:
            problems.append(f"parameter {self.name}: only a choice has choices")
        if self.kind in ("integer", "number", "strings"):
            for label, bound in (("minimum", self.minimum), ("maximum", self.maximum)):
                if bound is not None and not _is_number(bound):
                    problems.append(f"parameter {self.name}: the {label} must be a number, got {bound!r}")
            if _is_number(self.minimum) and _is_number(self.maximum) and self.minimum > self.maximum:
                problems.append(f"parameter {self.name}: the minimum is above the maximum")
        elif self.minimum is not None or self.maximum is not None:
            problems.append(f"parameter {self.name}: only an integer, a number or a list of strings has a minimum "
                            "or a maximum")
        if not self.required:
            reason = self.problem(self.default)
            if reason:
                problems.append(f"parameter {self.name}: the default {self.default!r} {reason}")
        return problems

    def problem(self, value: Any) -> str | None:
        """Why ``value`` is not a value of this parameter, as a phrase that goes after the value, or ``None``."""
        kind = self.kind
        if kind == "column":
            return _text_problem(value, MAX_NAME, " that names a column")
        if kind == "string":
            return _text_problem(value, MAX_STRING)
        if kind == "strings":
            return self._items_problem(value)
        if kind == "choice":
            if not isinstance(value, str) or value not in self.choices:
                return f"must be one of {', '.join(self.choices)}"
            return None
        if kind == "boolean":
            return None if isinstance(value, bool) else "must be true or false"
        if kind == "integer" and not (isinstance(value, int) and not isinstance(value, bool)):
            return "must be a whole number"
        if kind == "number" and not (_is_number(value) and math.isfinite(value)):
            return "must be a number"
        if self.minimum is not None and value < self.minimum:
            return f"must be at least {self.minimum}"
        if self.maximum is not None and value > self.maximum:
            return f"must be at most {self.maximum}"
        return None

    def _items_problem(self, value: Any) -> str | None:
        if not isinstance(value, (list, tuple)):
            return "must be a list of strings"
        seen: set[str] = set()
        for position, item in enumerate(value, start=1):
            reason = _text_problem(item, MAX_STRING)
            if reason:
                return f"item {position} {reason}"
            if item in seen:
                return f"has {item!r} twice"
            seen.add(item)
        if self.minimum is not None and len(value) < self.minimum:
            return f"must have at least {self.minimum} {_items(self.minimum)}"
        if self.maximum is not None and len(value) > self.maximum:
            return f"must have at most {self.maximum} {_items(self.maximum)}"
        return None

    def literal(self, value: Any) -> str:
        """The SQL text of a value that :meth:`problem` accepted.

        Raises:
            ConfigError: If the value is not one that the parameter accepts. Nothing is written for it.
        """
        reason = self.problem(value)
        if reason:
            raise ConfigError(f"parameter {self.name}: {value!r} {reason}")
        if self.kind == "column":
            return quote_identifier(value)
        if self.kind in ("choice", "string"):
            return quote_string(value)
        if self.kind == "strings":
            return "CAST([" + ", ".join(quote_string(item) for item in value) + "] AS VARCHAR[])"
        if self.kind == "boolean":
            return "true" if value else "false"
        return str(value)

    def to_dict(self) -> dict[str, Any]:
        """The parameter as JSON-serialisable primitives, for ``ldp insights show --json``."""
        data: dict[str, Any] = {"name": self.name, "kind": self.kind, "description": self.description,
                                "required": self.required}
        if not self.required:
            data["default"] = list(self.default) if self.kind == "strings" else self.default
        if self.choices:
            data["choices"] = list(self.choices)
        for key in ("minimum", "maximum", "different_from"):
            if getattr(self, key) is not None:
                data[key] = getattr(self, key)
        return data


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _text_problem(value: Any, limit: int, what: str = "") -> str | None:
    """Why ``value`` is not clean text of at most ``limit`` characters, or ``None``. ``what`` ends the first phrase."""
    if not isinstance(value, str) or not value.strip():
        return "must be a non-empty string" + what
    if len(value) > limit:
        return f"is {len(value)} characters long, and the most is {limit}"
    if _CONTROL.search(value):
        return "has a control character in it"
    return None


def _items(count: int) -> str:
    return "item" if count == 1 else "items"


def _words(value: Any) -> str:
    """A value as the words of the contract, with the items of a list joined by a comma."""
    return ", ".join(value) if isinstance(value, (list, tuple)) else str(value)


# ---------------------------------------------------------------------- a template


@dataclass(frozen=True)
class Template:
    """An insight template.

    Attributes:
        name: The name that a config gives in ``metadata.insight.template``, lower case.
        summary: The question that the insight answers, in one sentence, for ``ldp insights list``.
        tables: The tables that the query reads, as ``{role: what the table is}``. A config names the dataset config
            of the table that plays each role.
        params: The parameters, in the order that ``ldp insights show`` lists them.
        sql: The query, with a ``{name}`` for each table and each parameter. It is one ``SELECT`` or ``WITH`` query.
        description: What the table means, for the contract. May hold ``{parameter}`` names.
        grain: What one row is, for the contract. May hold ``{parameter}`` names.
        columns: Each column that the query returns, with what it holds. May hold ``{parameter}`` names. These are
            the columns of the contract, so a config cannot leave one undescribed.
        primary_key: The columns that identify a row.
        checks: The quality checks that the table has to pass, in the form of ``metadata.quality.checks``.
        tags: Labels for the contract, next to ``insight`` and the name of the template.
    """

    name: str
    summary: str
    tables: Mapping[str, str]
    params: tuple[Param, ...]
    sql: str
    description: str
    grain: str
    columns: Mapping[str, str]
    primary_key: tuple[str, ...] = ()
    checks: tuple[Mapping[str, Any], ...] = ()
    tags: tuple[str, ...] = ()
    _by_name: Mapping[str, Param] = field(default_factory=dict, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_by_name", {param.name: param for param in self.params})

    # ------------------------------------------------------------------ checking the template itself

    def definition_problems(self) -> list[str]:
        """Everything that is wrong with the template, which only its author can fix. Empty for a sound template."""
        problems = []
        if not is_name(self.name):
            problems.append(f"the template name {self.name!r} must be lower case letters, digits and _, "
                            "and start with a letter")
        for label in ("summary", "sql", "description", "grain"):
            if not isinstance(getattr(self, label), str) or not getattr(self, label).strip():
                problems.append(f"the {label} is empty")
        if not self.tables:
            problems.append("a template reads at least one table")
        for role, text in self.tables.items():
            if not is_name(role):
                problems.append(f"the table role {role!r} must be lower case letters, digits and _, and start "
                                "with a letter")
            if not isinstance(text, str) or not text.strip():
                problems.append(f"table {role}: needs a description")
        names = [param.name for param in self.params]
        if len(set(names)) != len(names):
            problems.append("two parameters have the same name")
        for role in set(self.tables) & set(names):
            problems.append(f"{role!r} is both a table and a parameter")
        for param in self.params:
            problems.extend(param.definition_problems())
            problems.extend(self._different_problems(param))
        problems.extend(self._hole_problems())
        if not self.columns:
            problems.append("a template describes at least one column")
        for column, text in self.columns.items():
            if not isinstance(column, str) or not column.strip() or not isinstance(text, str) or not text.strip():
                problems.append(f"column {column!r}: needs a name and a description")
        for column in self.primary_key:
            if column not in self.columns:
                problems.append(f"the primary key column {column!r} is not one of the columns")
        for position, check in enumerate(self.checks):
            if not isinstance(check, Mapping) or not isinstance(check.get("check"), str):
                problems.append(f"checks[{position}]: must be an object with a 'check' name")
        return problems

    def _different_problems(self, param: Param) -> list[str]:
        if param.different_from is None:
            return []
        other = self._by_name.get(param.different_from)
        if other is None or other is param:
            return [f"parameter {param.name}: it has to differ from {param.different_from!r}, which is not another "
                    "parameter of the template"]
        if not param.required and param.default == other.default:
            return [f"parameter {param.name}: the default {param.default!r} is the default of {other.name} too"]
        return []

    def _hole_problems(self) -> list[str]:
        problems: list[str] = []
        known = set(self.tables) | set(self._by_name)
        in_sql = set(_HOLE.findall(self.sql)) if isinstance(self.sql, str) else set()
        for hole in sorted(in_sql - known):
            problems.append(f"the SQL has {{{hole}}}, which is no table and no parameter")
        in_text: set[str] = set()
        for text in (self.description, self.grain, *self.columns.values()):
            if isinstance(text, str):
                in_text |= set(_HOLE.findall(text))
        for hole in sorted(in_text - set(self._by_name)):
            problems.append(f"the contract has {{{hole}}}, which is no parameter")
        for role in sorted(set(self.tables) - in_sql):
            problems.append(f"the table {role!r} is not used in the SQL")
        for name in sorted(set(self._by_name) - in_sql - in_text):
            problems.append(f"the parameter {name!r} is not used")
        return problems

    # ------------------------------------------------------------------ checking the values of a config

    def param_problems(self, values: Any, where: str = "") -> list[tuple[str, str]]:
        """Every problem of the values that a config gives, as ``(path, message)``.

        Args:
            values: The ``params`` object of the config, or ``None`` for no values.
            where: The path that the problems start with, such as ``.params``.
        """
        if values is None:
            values = {}
        if not isinstance(values, Mapping):
            return [(where, f"must be an object of parameter values, got {type(values).__name__}")]
        problems = []
        for name in values:
            if str(name) not in self._by_name:
                listed = ", ".join(self._by_name) or "none"
                close = suggest(str(name), list(self._by_name))
                problems.append((f"{where}.{name}", f"is not a parameter of the template {self.name!r}, whose "
                                                    f"parameters are {listed}.{close}"))
        for param in self.params:
            path = f"{where}.{param.name}"
            if param.name not in values:
                if param.required:
                    problems.append((path, f"is required. {param.description}"))
                continue
            reason = param.problem(values[param.name])
            if reason:
                problems.append((path, f"{values[param.name]!r} {reason}"))
        for param in self.params:
            other = self._by_name.get(param.different_from)
            mine = values.get(param.name, param.default)
            if other is not None and mine is not REQUIRED and mine == values.get(other.name, other.default):
                problems.append((f"{where}.{param.name}", f"{mine!r} is the same as {other.name}, and the two have to "
                                                          "differ"))
        return problems

    def resolve(self, values: Any) -> dict[str, Any]:
        """The value of every parameter, with the defaults filled in, in the order of the template.

        Raises:
            ConfigError: If a value is not valid, a required one is missing or one is not a parameter. The message names
                the first problem.
        """
        problems = self.param_problems(values)
        if problems:
            path, message = problems[0]
            raise ConfigError(f"params{path}: {message}")
        given = values or {}
        resolved = {param.name: given.get(param.name, param.default) for param in self.params}
        return {name: list(value) if isinstance(value, (list, tuple)) else value for name, value in resolved.items()}

    # ------------------------------------------------------------------ writing the SQL and the contract

    def render(self, values: Mapping[str, Any], tables: Mapping[str, str]) -> str:
        """The query, with every parameter written from its value and every table written as its quoted name.

        Args:
            values: The value of every parameter, which :meth:`resolve` gives.
            tables: The name of the Iceberg table for each role.

        Raises:
            ConfigError: If a value is not valid, or a table has no name.
        """
        def fill(match: re.Match[str]) -> str:
            name = match.group(1)
            if name in self.tables:
                if not isinstance(tables.get(name), str) or not tables[name]:
                    raise ConfigError(f"the table {name!r} of the template {self.name!r} has no name")
                return quote_identifier(tables[name])
            param = self._by_name.get(name)
            if param is None:
                raise ConfigError(f"the SQL of the template {self.name!r} has {{{name}}}, which is no table and no "
                                  "parameter")
            if name not in values:
                raise ConfigError(f"the parameter {name!r} of the template {self.name!r} has no value")
            return param.literal(values[name])

        return _HOLE.sub(fill, self.sql).strip()

    def text(self, text: str, values: Mapping[str, Any]) -> str:
        """``text`` with each ``{parameter}`` replaced by its value, for the words of the contract."""
        return _HOLE.sub(lambda match: _words(values[match.group(1)]), text)

    def contract(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """The ``metadata.docs`` block of the table that the template makes, with the parameters put into its words.

        The layer is ``gold``, and the tags are ``insight`` and the name of the template, then the tags of the template.
        """
        return {"layer": "gold", "description": self.text(self.description, values),
                "grain": self.text(self.grain, values), "primary_key": list(self.primary_key),
                "columns": {column: self.text(text, values) for column, text in self.columns.items()},
                "tags": list(dict.fromkeys(["insight", self.name, *self.tags]))}

    def to_dict(self) -> dict[str, Any]:
        """The template as JSON-serialisable primitives, for ``ldp insights show --json``."""
        return {"name": self.name, "summary": self.summary, "tables": dict(self.tables),
                "params": [param.to_dict() for param in self.params], "description": self.description,
                "grain": self.grain, "columns": dict(self.columns), "primary_key": list(self.primary_key),
                "checks": [dict(check) for check in self.checks], "tags": list(self.tags), "sql": self.sql.strip()}


__all__ = ["MAX_NAME", "MAX_STRING", "PARAM_KINDS", "REQUIRED", "Param", "Template", "is_name", "quote_identifier",
           "quote_string", "suggest"]
