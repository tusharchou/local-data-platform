"""Insights: the questions a data scientist is asked first, as parameterized SQL templates over the tables of a lake.

An insight is a dataset config that names a template in ``metadata.insight`` where a config would name a source::

    "insight": {
      "template": "activity",
      "inputs": {"events": "../config/orders.json"},
      "params": {"entity": "customer_id", "time": "order_ts", "grain": "month"}
    }

The template is SQL with holes for the parameters and the tables. Its output is an ordinary Iceberg table, and a
template brings the contract and the quality checks of that table, so what lands is a gold table that is documented and
checked. ``ldp run`` runs it, ``ldp gold build`` builds it after the tables it reads, and the scheduler, the monitors,
the reports and the agents of the earlier milestones pick it up as they pick up any table.

Modules:

* :mod:`~local_data_platform.insights.model`, the :class:`Template` and its :class:`Param`.
* :mod:`~local_data_platform.insights.registry`, :func:`register_template` and the lookup of a template by name.
* :mod:`~local_data_platform.insights.builtin`, the templates that come with the library.
* :mod:`~local_data_platform.insights.expand`, ``metadata.insight`` and the config that it becomes.
* :mod:`~local_data_platform.insights.cli`, ``ldp insights list|show|render``.

Importing this package imports nothing outside the standard library.
"""

from local_data_platform.insights.builtin import register_builtin_templates
from local_data_platform.insights.expand import (
    DEFAULT_WRITE_MODE, INSIGHT_KEYS, block_problems, contract_metadata, contract_of, expand_metadata, is_expanded)
from local_data_platform.insights.model import PARAM_KINDS, REQUIRED, Param, Template
from local_data_platform.insights.registry import (
    find_template, get_template, register_template, template_names, templates, unregister_template)

register_builtin_templates()

__all__ = [
    "DEFAULT_WRITE_MODE", "INSIGHT_KEYS", "PARAM_KINDS", "REQUIRED", "Param", "Template", "block_problems",
    "contract_metadata", "contract_of", "expand_metadata", "find_template", "get_template", "is_expanded",
    "register_builtin_templates", "register_template", "template_names", "templates", "unregister_template",
]
