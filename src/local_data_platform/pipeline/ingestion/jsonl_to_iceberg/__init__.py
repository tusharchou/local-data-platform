"""Newline-delimited JSON file to Iceberg table."""

from local_data_platform import Config
from local_data_platform.format.iceberg import Iceberg
from local_data_platform.format.jsonl import JSONL
from local_data_platform.pipeline.builders import iceberg_from_config, jsonl_from_config
from local_data_platform.pipeline.ingestion import Ingestion
from local_data_platform.pipeline.registry import register_pipeline


@register_pipeline("JSONL", "ICEBERG")
class JSONLToIceberg(Ingestion):
    """Load a file of newline-delimited JSON, such as a micro-batch of client events, into an Iceberg table.

    Config: ``source`` is ``{"name", "format": "JSONL", "path"}`` and, optionally, ``columns``, an object of column name
    to type that pins the type of those columns in every file. ``target`` is an Iceberg block (``name``, ``catalog``,
    and optionally ``write_mode``, ``join_cols``, ``partition_by`` and ``schema_evolution``). Event files are loaded
    one window at a time, with ``{window_start:FORMAT}`` in the source ``path``. See
    :class:`~local_data_platform.pipeline.Pipeline` for the constructor arguments.
    """

    def build_source(self, config: Config) -> JSONL:
        """Build the JSONL source from ``config.source``."""
        return jsonl_from_config(config, "source")

    def build_target(self, config: Config) -> Iceberg:
        """Build the Iceberg target from ``config.target``."""
        return iceberg_from_config(config, "target")


__all__ = ["JSONLToIceberg"]
