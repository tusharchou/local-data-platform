"""Ten fixed questions over a lake of thirteen real tables, each of which has to find its table in the top three.

The lake is what three of the examples leave behind, with no dbt and no network. ``ldp demo`` writes ``demo.rides``,
which says nothing about itself. The robot episodes example writes six tables, of which only the two gold tables carry
a contract. The insights layer of the restaurant example writes six gold tables, and the contract of each has a
description, an owner, a grain and the description of every column. So the lake has tables that a question finds by
their names and columns alone, and tables that it finds by what they say about themselves.

The ten questions were written after reading what each table says about itself and before any of them was run, and none
was changed after. So they share words with the tables, as the questions of someone who knows the lake do. The test
shows that the ranking puts the right table in the top three. It does not show that every wording finds a table, and
``docs/agents.md`` says where the search stops. The weights of ``FIELDS`` were chosen before the questions as well.
"""

import io
from pathlib import Path

import pytest

pytest.importorskip("duckdb")

from local_data_platform.demo import run_demo  # noqa: E402
from local_data_platform.mcp_server.discovery import discover_tables  # noqa: E402
from local_data_platform.search import search_tables  # noqa: E402
from tests.support import load_example_module  # noqa: E402

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"

TABLES = sorted([
    "demo.rides",
    "robots.bronze_episodes", "robots.bronze_frames", "robots.silver_episodes", "robots.silver_frames",
    "robots.gold_episode_stats", "robots.gold_robot_daily",
    "gold.app_funnel", "gold.app_sessions", "gold.churn_rate", "gold.churn_training", "gold.cohort_retention",
    "gold.message_replies"])

QUESTIONS = [
    ("how much does a ride cost in each city", "demo.rides"),
    ("which robots are healthy each day", "robots.gold_robot_daily"),
    ("how well are the cameras in sync for each episode", "robots.gold_episode_stats"),
    ("skew between the cameras for each frame", "robots.silver_frames"),
    ("what share of messages get a reply", "gold.message_replies"),
    ("how many sessions get from opening the app to checkout", "gold.app_funnel"),
    ("how long does a session last", "gold.app_sessions"),
    ("monthly churn rate", "gold.churn_rate"),
    ("a training set to predict who will leave", "gold.churn_training"),
    ("retention of each cohort by month", "gold.cohort_retention"),
]


@pytest.fixture(scope="module")
def tables(tmp_path_factory):
    root = tmp_path_factory.mktemp("search_fixture")
    run_demo(root / "rides", rows=40, seed=7, out=io.StringIO())
    load_example_module("robot_episodes_run_search", EXAMPLES / "robot_episodes" / "run.py").run_robotics(
        root / "robots", quiet=True)
    load_example_module("restaurant_run_search", EXAMPLES / "restaurant" / "run.py").run_restaurant(
        root / "restaurant", layer="insights", quiet=True)
    discovery = discover_tables([root / "rides", root / "robots", root / "restaurant" / "insights"])
    assert discovery.unavailable == []
    yield discovery.tables
    discovery.close()


def test_the_lake_has_the_thirteen_tables_of_the_three_examples(tables):
    assert sorted(table.identifier for table in tables) == TABLES


@pytest.mark.parametrize("question, expected", QUESTIONS)
def test_each_fixed_question_finds_its_table_in_the_top_three(tables, question, expected):
    found = search_tables(tables, question, limit=3)
    ranked = [(hit.table, round(hit.score, 2)) for hit in found.hits]
    assert expected in [hit.table for hit in found.hits], f"{question!r} gave {ranked}"
