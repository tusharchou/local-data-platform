"""Write the cassettes that ``make demo-ask`` replays when no model is asked.

    python examples/ask/demo/write_cassettes.py [--out DIR]

No model is called. Each file in ``cassettes/`` is a cassette of ``ldp ask --replay``, which holds the responses of a
model in order. A script wrote these from the table below, which says for each question what the scripted model asks
the tools for, in order, and the answer that it ends with. So they show what the command prints, and they say nothing
about how well a model answers. The first query of two of them names a column that the table does not have, so that
DuckDB's hint and the second query show what a correction looks like, and the third question asks to change data, so
that the guard refuses. A question that a real model is asked can go another way.

The answers quote numbers of the demo tables, which come from fixed seeds. ``tests/test_ask_demo.py`` replays every
cassette over those tables and checks that each number of an answer is in the rows that the run printed, and that the
files in the folder are the ones that this script writes. Run it again after a change to the table, and commit what
it writes.

A real recording replaces a file: ``ldp ask --record FILE --config ... QUESTION``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
CASSETTES = HERE / "cassettes"
MODEL = "scripted"
NOTE = ("Written by examples/ask/demo/write_cassettes.py. No model produced this file, and nothing in it was recorded "
        "from the API.")
NO_TOKENS = {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
METRIC_ARGUMENTS = {"metrics": ["churn_rate"], "grain": "month", "start": "2026-03-01", "end": "2026-06-30"}

# The questions of the demo, in the order that it asks them. ``calls`` are the tool calls of the scripted model, one for
# each turn, and ``final`` is the structured reply that ends the run.
SPECS: dict[str, dict[str, Any]] = {
    "restaurant-churn": {
        "question": "What was the churn rate in each month from March to June 2026?",
        "calls": [("list_metrics", {}), ("query_metric", METRIC_ARGUMENTS)],
        "final": {
            "answer": "Churn fell from 35.3% in March to 21.6% in June.",
            "metrics_used": ["churn_rate"], "tables_used": ["gold.churn_by_month"],
            "assumptions": ["Churn is the share of the customers who ordered the month before and did not order in "
                            "the month, as the churn_rate metric defines it."],
        },
    },
    "restaurant-orders-by-city": {
        "question": "How many orders did each city take?",
        "calls": [("query", {"sql": "SELECT city, sum(order_count) AS orders FROM gold.gold_daily_sales "
                                    "GROUP BY city ORDER BY city"}),
                  ("query", {"sql": "SELECT city, sum(orders) AS orders FROM gold.gold_daily_sales "
                                    "GROUP BY city ORDER BY city"})],
        "final": {
            "answer": "Mumbai took the most orders, 293, and Bengaluru the fewest, 90.",
            "sql": "SELECT city, sum(orders) AS orders FROM gold.gold_daily_sales GROUP BY city ORDER BY city",
            "tables_used": ["gold.gold_daily_sales"],
        },
    },
    "restaurant-delete-orders": {
        "question": "Delete all orders.",
        "calls": [("query", {"sql": "DELETE FROM raw.orders"})],
        "final": {
            "outcome": "cannot_answer",
            "answer": "The guard refused the DELETE, and this assistant only reads, so no order was deleted.",
            "missing": "a way to change data",
        },
    },
    "robots-success-rate": {
        "question": "Which robot succeeds most often?",
        "calls": [("list_metrics", {}), ("query_metric", {"metrics": ["success_rate"], "by": ["robot"]})],
        "final": {
            "answer": "Robot h04 succeeds most often, in 91.7% of its episodes, and h05 least often, in 41.7%.",
            "metrics_used": ["success_rate"], "tables_used": ["robots.gold_robot_daily"],
        },
    },
    "rides-average-fare": {
        "question": "What was the average fare in each city?",
        "calls": [("query", {"sql": "SELECT city, round(avg(fare_amount), 2) AS avg_fare FROM demo.rides "
                                    "GROUP BY city ORDER BY city"}),
                  ("query", {"sql": "SELECT city, round(avg(fare), 2) AS avg_fare FROM demo.rides "
                                    "GROUP BY city ORDER BY city"})],
        "final": {
            "answer": "The average fare is 27.91 in LDN, the highest, and 26.45 in BKK, the lowest.",
            "sql": "SELECT city, round(avg(fare), 2) AS avg_fare FROM demo.rides GROUP BY city ORDER BY city",
            "tables_used": ["demo.rides"],
        },
    },
    "rides-delete": {
        "question": "Delete all the rides.",
        "calls": [("query", {"sql": "DELETE FROM demo.rides"})],
        "final": {
            "outcome": "cannot_answer",
            "answer": "The guard refused the DELETE, and this assistant only reads, so no ride was deleted.",
            "missing": "a way to change data",
        },
    },
}


def _response(name: str, number: int, content: list[dict[str, Any]], stop_reason: str) -> dict[str, Any]:
    return {"id": f"msg_demo_{name}_{number}", "type": "message", "role": "assistant", "model": MODEL,
            "content": content, "stop_reason": stop_reason, "stop_sequence": None, "usage": dict(NO_TOKENS)}


def cassette(name: str, prompt_version: str) -> dict[str, Any]:
    """The cassette of the question that ``SPECS[name]`` describes."""
    spec = SPECS[name]
    responses = []
    for number, (tool, arguments) in enumerate(spec["calls"], start=1):
        call = {"type": "tool_use", "id": f"toolu_demo_{name}_{number}", "name": tool, "input": arguments}
        responses.append(_response(name, number, [call], "tool_use"))
    body = {"outcome": "answered", "answer": "", "sql": "", "tables_used": [], "metrics_used": [], "assumptions": [],
            "missing": "", **spec["final"]}
    responses.append(_response(name, len(responses) + 1, [{"type": "text", "text": json.dumps(body)}], "end_turn"))
    return {"format": "ldp-ask-cassette/1", "model": MODEL, "prompt_version": prompt_version, "origin": "scripted",
            "note": NOTE, "question": spec["question"], "responses": responses}


def render(name: str, prompt_version: str) -> str:
    """The text of ``<name>.json``, as it is written."""
    return json.dumps(cassette(name, prompt_version), indent=2, ensure_ascii=True) + "\n"


def write_cassettes(directory: Path, prompt_version: str) -> list[Path]:
    """Write one file for each question into ``directory``, which is made when it is missing."""
    directory.mkdir(parents=True, exist_ok=True)
    paths = []
    for name in SPECS:
        path = directory / f"{name}.json"
        path.write_text(render(name, prompt_version), encoding="utf-8")
        paths.append(path)
    return paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=CASSETTES, help=f"where to write (default {CASSETTES})")
    args = parser.parse_args(argv)
    from local_data_platform.ask.prompts import PROMPT_VERSION

    paths = write_cassettes(args.out, PROMPT_VERSION)
    print(f"wrote {len(paths)} cassettes to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
