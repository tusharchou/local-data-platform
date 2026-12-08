"""The built-in pipelines. Importing this module registers them.

:func:`local_data_platform.pipeline.registry.create_pipeline` imports it on the
first lookup, so callers don't have to.

| Route | Pipeline |
|---|---|
| CSV -> ICEBERG | :class:`CSVToIceberg` |
| PARQUET -> ICEBERG | :class:`ParquetToIceberg` |
| JSONL -> ICEBERG | :class:`JSONLToIceberg` |
| ICEBERG -> CSV | :class:`IcebergToCSV` |
| ICEBERG -> PARQUET | :class:`IcebergToParquet` |
| DUCKDB -> ICEBERG | :class:`DuckDBToIceberg` |
| XLSX -> CSV | :class:`ExcelToCSV` |
| XLSX -> ICEBERG | :class:`ExcelToIceberg` |
| JSON -> CSV, engine BIGQUERY | :class:`BigQueryToCSV` |
"""

from local_data_platform.pipeline.egression.iceberg_to_csv import IcebergToCSV
from local_data_platform.pipeline.egression.iceberg_to_parquet import IcebergToParquet
from local_data_platform.pipeline.ingestion.bigquery_to_csv import BigQueryToCSV
from local_data_platform.pipeline.ingestion.csv_to_iceberg import CSVToIceberg
from local_data_platform.pipeline.ingestion.duckdb_to_iceberg import DuckDBToIceberg
from local_data_platform.pipeline.ingestion.excel_to_csv import ExcelToCSV
from local_data_platform.pipeline.ingestion.excel_to_iceberg import ExcelToIceberg
from local_data_platform.pipeline.ingestion.jsonl_to_iceberg import JSONLToIceberg
from local_data_platform.pipeline.ingestion.parquet_to_iceberg import ParquetToIceberg

BUILTIN_PIPELINES = (CSVToIceberg, ParquetToIceberg, IcebergToCSV, IcebergToParquet, BigQueryToCSV, DuckDBToIceberg,
                     ExcelToCSV, ExcelToIceberg, JSONLToIceberg)
"""Every built-in pipeline class."""

__all__ = ["BUILTIN_PIPELINES", "BigQueryToCSV", "CSVToIceberg", "DuckDBToIceberg", "ExcelToCSV", "ExcelToIceberg",
           "IcebergToCSV", "IcebergToParquet", "JSONLToIceberg", "ParquetToIceberg"]
