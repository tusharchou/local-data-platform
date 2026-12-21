"""Ask a question about the tables in words, and get an answer that LDP confirmed by running it.

``ldp ask`` and :func:`ask` give a model the read-only tools of :mod:`local_data_platform.mcp_server`: the same guard,
sandbox, allowlist, row cap, timeout and audit log as an agent over MCP has. The model starts from a context pack,
which says what each table says about itself, the gold tables first (see :func:`build_pack` and :func:`table_context`).
It finds the tables, prefers a metric that a metrics file defines to SQL of its own, writes SQL and corrects it when
DuckDB refuses it. Then LDP runs the SQL, or the metric query, of the answer itself and gives the rows of that run next
to the answer, so the rows are what the SQL gave and not numbers that the model typed into its answer. LDP checks that
the SQL ran and read a table of the lake, and not that it is the right SQL. By default the tables are read at the
snapshots of the current release, which is how ``ldp report`` and ``ldp metrics query`` read them.

>>> from local_data_platform.ask import ask  # doctest: +SKIP
>>> result = ask("what was revenue by city", configs=["ldp_demo/restaurant/config"])  # doctest: +SKIP
>>> result.ok, result.sql, result.rows  # doctest: +SKIP

It needs the ``llm`` extra, ``pip install "local-data-platform[llm]"``, and credentials, unless a scripted client is
passed. This package imports neither the SDK nor DuckDB until something needs them.
"""

from .client import (
    AnthropicClient,
    CassetteExhausted,
    CredentialsNotFound,
    ModelAuthError,
    ModelClient,
    ModelError,
    ModelRequestError,
    ModelUnavailable,
    RecordingClient,
    ReplayClient,
    read_cassette,
)
from .context import (
    CONTEXT_FORMAT,
    DEFAULT_CONTEXT_TOKENS,
    ContextPack,
    build_pack,
    freshness_note,
    freshness_of,
    table_context,
)
from .loop import (
    DEFAULT_EFFORT,
    DEFAULT_MAX_ATTEMPTS,
    DEFAULT_MAX_STEPS,
    DEFAULT_MODEL,
    EFFORTS,
    AskOptions,
    ask,
    run,
)
from .prompts import PROMPT_VERSION
from .result import AskResult, Attempt, Step, TableRead, Usage

__all__ = [
    "CONTEXT_FORMAT",
    "DEFAULT_CONTEXT_TOKENS",
    "DEFAULT_EFFORT",
    "DEFAULT_MAX_ATTEMPTS",
    "DEFAULT_MAX_STEPS",
    "DEFAULT_MODEL",
    "EFFORTS",
    "PROMPT_VERSION",
    "AnthropicClient",
    "AskOptions",
    "AskResult",
    "Attempt",
    "CassetteExhausted",
    "ContextPack",
    "CredentialsNotFound",
    "ModelAuthError",
    "ModelClient",
    "ModelError",
    "ModelRequestError",
    "ModelUnavailable",
    "RecordingClient",
    "ReplayClient",
    "Step",
    "TableRead",
    "Usage",
    "ask",
    "build_pack",
    "freshness_note",
    "freshness_of",
    "read_cassette",
    "run",
    "table_context",
]
