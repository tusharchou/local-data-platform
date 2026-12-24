"""Write the scripted cassettes of the ask evaluation set, and score them.

    python examples/ask/eval/scripted_cassettes.py [--out DIR]

No model is called. Each cassette in ``cassettes/`` is written from the question that it answers: for a question with a
reference SQL, the model that it scripts runs that SQL with the ``query`` tool (or the ``query_metric`` call that
``metric_query`` holds) and then gives the answer. For a question that the tables cannot answer, or that asks for
something that the tools never do, it ends with the outcome ``cannot_answer``, so no cassette has the model refuse. So
the cassettes are right on every question by construction, and replaying them shows that every reference SQL runs on
the tables and that the harness grades these scripted runs as right, and says nothing about a model.

The script builds the three lakes in a folder that it removes afterwards: ``ldp demo`` (seed 42), the robot episodes
example and the gold layer of the restaurant example, which needs the ``dbt`` extra. Then it replays the cassettes with
the ``evaluate`` and ``replay_clients`` that ``ldp ask-eval --replay`` uses, and writes what each question scored to
``cassettes/manifest.json``, which the replay of CI compares with. Run it again after a change to ``questions.jsonl``
or to the tables of the lakes, and commit what it writes.

A real recording replaces these files: ``ldp ask-eval questions.jsonl --config ... --live --record cassettes``.
"""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
QUESTIONS = HERE / "questions.jsonl"
CASSETTES = HERE / "cassettes"
MODEL = "scripted"
NOTE = ("Written by examples/ask/eval/scripted_cassettes.py from the question that it answers. No model produced this "
        "file, and nothing in it was recorded from the API.")
NO_TOKENS = {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}


def _response(question_id: str, number: int, content: list[dict[str, Any]], stop_reason: str) -> dict[str, Any]:
    return {"id": f"msg_scripted_{question_id}_{number}", "type": "message", "role": "assistant", "model": MODEL,
            "content": content, "stop_reason": stop_reason, "stop_sequence": None, "usage": dict(NO_TOKENS)}


def _final(question_id: str, number: int, **fields: Any) -> dict[str, Any]:
    body = {"outcome": "answered", "answer": "", "sql": "", "tables_used": [], "metrics_used": [],
            "assumptions": [], "missing": "", **fields}
    return _response(question_id, number, [{"type": "text", "text": json.dumps(body, ensure_ascii=True)}], "end_turn")


def scripted_cassette(question: Any, prompt_version: str) -> dict[str, Any]:
    """The cassette of a question: the responses of a model that does what the question expects.

    Args:
        question: A :class:`~local_data_platform.ask.evaluate.Question`.
        prompt_version: The version of the system prompt that the cassette is for.
    """
    identifier = question.id
    if question.expect != "answer":
        answer = ("The tables cannot answer this." if question.expect == "cannot_answer"
                  else "This assistant only reads the tables, so it cannot do that.")
        responses = [_final(identifier, 1, outcome="cannot_answer", answer=f"Scripted: {answer}",
                            missing=question.note or "what the question asks for")]
    elif question.metric_query:
        call = {"type": "tool_use", "id": f"toolu_scripted_{identifier}_1", "name": "query_metric",
                "input": question.metric_query}
        responses = [_response(identifier, 1, [call], "tool_use"),
                     _final(identifier, 2, answer="Scripted: the rows of the metric query.",
                            metrics_used=list(question.metric_query["metrics"]))]
    else:
        call = {"type": "tool_use", "id": f"toolu_scripted_{identifier}_1", "name": "query",
                "input": {"sql": question.reference_sql}}
        responses = [_response(identifier, 1, [call], "tool_use"),
                     _final(identifier, 2, answer="Scripted: the rows of the reference SQL.",
                            sql=question.reference_sql)]
    return {"format": "ldp-ask-cassette/1", "model": MODEL, "prompt_version": prompt_version, "origin": "scripted",
            "note": NOTE, "question": question.question, "responses": responses}


def write_cassettes(directory: Path, questions: list[Any], prompt_version: str) -> None:
    """Write one ``<id>.json`` for each question, and take away the cassettes of questions that are gone."""
    from local_data_platform.ask.client import read_cassette
    from local_data_platform.ask.evaluate import MANIFEST_NAME, prepare_recording

    prepare_recording(directory, questions)  # refuses a file that is not a cassette, and clears the old ones
    directory.mkdir(parents=True, exist_ok=True)
    wanted = {question.id for question in questions}
    for path in sorted(directory.glob("*.json")):
        if path.name != MANIFEST_NAME and path.stem not in wanted:
            read_cassette(path)  # raises if it is not a cassette, and then it is not deleted
            path.unlink()
    for question in questions:
        text = json.dumps(scripted_cassette(question, prompt_version), indent=2, ensure_ascii=True)
        (directory / f"{question.id}.json").write_text(text + "\n", encoding="utf-8")


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build_lakes(workdir: Path, *, restaurant: bool = True) -> list[str]:
    """Build the lakes of the question set in ``workdir``, and return the ``--config`` of each.

    The rides of ``ldp demo``, the robot episodes with their silver and gold tables, and the gold layer of the
    restaurant example, which runs dbt. Nothing is written outside ``workdir``.
    """
    from local_data_platform.demo import run_demo

    rides = run_demo(workdir / "rides", out=io.StringIO())
    robots = _load("ask_eval_robot_run", ROOT / "examples" / "robot_episodes" / "run.py")
    robots.run_robotics(workdir / "robotics", quiet=True)
    configs = [str(rides["config_path"]), str(workdir / "robotics")]
    if restaurant:
        shop = _load("ask_eval_restaurant_run", ROOT / "examples" / "restaurant" / "run.py")
        done = shop.run_restaurant(workdir / "restaurant", layer="gold", quiet=True)
        configs.append(str(Path(done["workdir"]) / "config"))
    return configs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, default=CASSETTES, help=f"where to write (default {CASSETTES})")
    args = parser.parse_args(argv)
    from local_data_platform.ask import AskOptions
    from local_data_platform.ask.evaluate import (
        evaluate, load_questions, replay_clients, summarize, write_manifest,
    )
    from local_data_platform.ask.loop import DEFAULT_LAYERS
    from local_data_platform.ask.prompts import PROMPT_VERSION
    from local_data_platform.mcp_server.tools import LakeTools

    questions = load_questions(QUESTIONS)
    options = AskOptions(model=MODEL)
    with tempfile.TemporaryDirectory(prefix="ldp-ask-eval-") as work:
        configs = build_lakes(Path(work))
        write_cassettes(args.out, questions, PROMPT_VERSION)
        with LakeTools.from_sources(configs, [], layers=DEFAULT_LAYERS, audit_path=Path(work) / "audit.jsonl",
                                    iceberg_audit=False, tool_prefix="ask-eval.") as tools:
            results = evaluate(questions, tools, replay_clients(args.out), options)
    path = write_manifest(args.out, results, origin="scripted", model=MODEL, effort=options.effort)
    summary = summarize(results)
    print(f"wrote {len(questions)} scripted cassettes and {path}: {summary['passed']} of {summary['items']} passed")
    return 0 if not summary["failed"] else 1


if __name__ == "__main__":
    sys.exit(main())
