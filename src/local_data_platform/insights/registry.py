"""The templates that a config can name in ``metadata.insight.template``.

The built-in templates are registered when :mod:`local_data_platform.insights` is imported. A package that adds insights
of its own calls :func:`register_template` the same way, as ``register_kind`` and ``register_pipeline`` do for kinds
of files and for pipelines.
"""

from __future__ import annotations

from local_data_platform.exceptions import ConfigError
from local_data_platform.insights.model import Template, suggest

_TEMPLATES: dict[str, Template] = {}


def register_template(template: Template, *, replace: bool = False) -> Template:
    """Make a template available to configs under its name, after checking that it is sound.

    Args:
        template: The template.
        replace: Allow the name to be taken by a template that was registered before. A name is taken once by default,
            so two packages cannot silently change what an insight means.

    Returns:
        The template, so the call can be used as a statement that builds and registers in one line.

    Raises:
        ConfigError: If the template is not sound, which means it has a hole that is no table and no parameter, a
            table or a parameter that is not used, a primary key that is not a column, and so on, or if the name is
            taken. The message lists every problem.
    """
    problems = template.definition_problems()
    if problems:
        raise ConfigError(f"the template {template.name!r} is not sound: " + "; ".join(problems))
    if template.name in _TEMPLATES and not replace:
        raise ConfigError(f"a template called {template.name!r} is registered already. Pass replace=True to take "
                          "its name")
    _TEMPLATES[template.name] = template
    return template


def unregister_template(name: str) -> None:
    """Remove a template, for a test that registered one of its own. A name that is not registered is ignored."""
    _TEMPLATES.pop(name, None)


def find_template(name: object) -> Template | None:
    """The template with this name, or ``None``."""
    return _TEMPLATES.get(name) if isinstance(name, str) else None


def get_template(name: object) -> Template:
    """The template with this name.

    Raises:
        ConfigError: If there is none. The message lists the templates and names the closest one.
    """
    template = find_template(name)
    if template is None:
        raise ConfigError(f"{name!r} is not an insight template. The templates are {', '.join(template_names())}."
                          f"{suggest(str(name), template_names())}")
    return template


def template_names() -> list[str]:
    """The names of the templates, in alphabetical order."""
    return sorted(_TEMPLATES)


def templates() -> list[Template]:
    """The templates, in the order of their names."""
    return [_TEMPLATES[name] for name in template_names()]


__all__ = ["find_template", "get_template", "register_template", "template_names", "templates",
           "unregister_template"]
