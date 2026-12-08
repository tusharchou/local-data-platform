"""The churn, cohort retention and churn training insights of the restaurant example, next to the dbt model and the
metric.

``run.run_restaurant`` runs the warehouse layer once for the module: it loads the raw tables, builds the models with the
real dbt and publishes them, so ``gold.churn_by_month`` is there and the metric ``churn_rate`` of ``metrics.json``
reads it. Three configs of ``examples/restaurant/insights`` are then copied into the work folder and run, and their
tables are compared with the model, with the metric and with the orders that dbt kept, which are worked out again in
plain Python. Every test is marked ``dbt``, so it skips without the extra, and the ``dbt`` CI job runs it.
``test_insights_cohorts.py`` and ``test_insights_training.py`` run the same configs on the generator's orders with no
dbt.
"""

import contextlib
import io
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_data_platform import metrics
from local_data_platform.cli import main
from tests.support import load_example_module
from tests.test_insights_cohorts import churn_expected, retention_expected
from tests.test_insights_training import training_expected

pytestmark = pytest.mark.dbt

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "restaurant"
run = load_example_module("restaurant_run_insights", EXAMPLE / "run.py")


@pytest.fixture(scope="module")
def mart(tmp_path_factory):
    """One run of the warehouse layer with the three insights run on top of it."""
    workdir = tmp_path_factory.mktemp("restaurant_insights") / "work"
    with contextlib.redirect_stdout(io.StringIO()):
        whole = run.run_restaurant(workdir)
        root = Path(whole["workdir"])
        shutil.copytree(EXAMPLE / "insights", root / "insights")
        codes = [main(["run", str(root / "insights" / f"{name}.json")])
                 for name in ("churn_rate", "cohort_retention", "churn_training")]
    assert codes == [0, 0, 0]
    return SimpleNamespace(root=root, config=root / "config", lake=[root / "config", root / "insights"])


def rows(mart, sql: str) -> list[dict]:
    """Run SQL over the tables of the configs and of the insights, which sit in a folder of their own."""
    return run.lake_rows(mart.lake, sql)


def orders_dbt_kept(mart) -> list[tuple]:
    """``(customer_id, order_ts)`` of every row of ``silver.fct_orders``, the table that the model reads."""
    kept = rows(mart, "SELECT customer_id, order_ts FROM silver.fct_orders")
    return [(row["customer_id"], row["order_ts"]) for row in kept]


def test_the_churn_insight_gives_the_numbers_of_the_model_and_the_metric_for_every_complete_month(mart):
    model = {row["month"]: row for row in rows(mart, "SELECT * FROM gold.churn_by_month")}
    metric = {row["month"]: row for row in
              metrics.query(mart.config, "churn_rate,active_customers", grain="month").to_pylist()}
    insight = {row["period"]: row for row in rows(mart, "SELECT * FROM gold.churn_rate")}

    months = sorted(model)
    assert sorted(insight) == months[:-1] and len(insight) == 5  # the insight leaves out July, which the model keeps
    for month, row in insight.items():
        assert (row["entities_at_start"], row["churned"], row["churn_rate"], row["active_entities"]) == (
            model[month]["customers_at_start"], model[month]["churned"], model[month]["churn_rate"],
            model[month]["active_customers"])
        assert (metric[month]["churn_rate"], metric[month]["active_customers"]) == (row["churn_rate"],
                                                                                    row["active_entities"])


def test_the_churn_insight_is_what_plain_python_gives_for_the_orders_that_dbt_kept(mart):
    got = rows(mart, "SELECT * FROM gold.churn_rate ORDER BY period")

    assert got == churn_expected(orders_dbt_kept(mart), "month") and len(got) == 5


def test_the_retention_insight_is_what_plain_python_gives_for_the_orders_that_dbt_kept(mart):
    got = rows(mart, "SELECT * FROM gold.cohort_retention ORDER BY cohort, periods_since")

    assert got == retention_expected(orders_dbt_kept(mart), "month")
    assert {row["cohort"].month for row in got} == {1, 2, 3, 4, 5, 6} and max(row["periods_since"] for row in got) == 5


def test_the_training_set_has_a_row_for_each_customer_that_the_model_counts_at_the_start_of_a_month(mart):
    model = {row["month"]: row for row in rows(mart, "SELECT * FROM gold.churn_by_month")}
    got = rows(mart, "SELECT as_of, count(*) AS customers, sum(churned) AS churned FROM gold.churn_training "
                     "GROUP BY as_of ORDER BY as_of")

    assert [row["as_of"] for row in got] == sorted(model)[:-1] and len(got) == 5  # the model keeps July, the set not
    for row in got:
        assert (row["customers"], row["churned"]) == (model[row["as_of"]]["customers_at_start"],
                                                      model[row["as_of"]]["churned"])


def test_the_training_set_is_what_plain_python_gives_for_the_orders_that_dbt_kept(mart):
    got = rows(mart, "SELECT * FROM gold.churn_training ORDER BY as_of, entity")

    assert got == training_expected(orders_dbt_kept(mart), "month") and len(got) == 356
    assert {row["split"] for row in got} == {"train", "test"} and sum(row["churned"] for row in got) == 103


def test_the_late_orders_of_batch_2_are_in_the_june_row_of_both_the_insight_and_the_model(mart):
    june = next(row for row in rows(mart, "SELECT * FROM gold.churn_rate") if row["period"].month == 6)
    model = next(row for row in rows(mart, "SELECT * FROM gold.churn_by_month") if row["month"].month == 6)

    assert june["churned"] == model["churned"] and june["active_entities"] == model["active_customers"]
