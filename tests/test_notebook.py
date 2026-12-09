"""The churn notebook of the restaurant example, ``examples/restaurant/notebooks/churn.py``.

The notebook is a marimo file that also runs as plain Python. The tests run it as a person or CI does, with
``python churn.py --workdir DIR`` in a subprocess, and in this process with marimo's ``App.run()``, where they look at
the tables and the charts that it builds. The project that it reads is made here as the README of the example makes it,
without dbt. The orders of two batches are loaded, the three insights are run and the two splits of the training set are
pinned. Every number that a test expects is worked out again in plain Python from the generator's orders, with the
helpers of ``test_insights_cohorts.py`` and ``test_insights_training.py``, and never from the notebook. The tests that
run the notebook need the ``notebook`` extra and skip with that reason without it. The one that trains a logistic
regression needs scikit-learn too, which no extra installs, and skips without it.
"""

import ast
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import types
from collections import Counter
from hashlib import sha256
from pathlib import Path

import pytest

pytest.importorskip("duckdb")

from local_data_platform import datasets  # noqa: E402
from local_data_platform.cli import main  # noqa: E402
from local_data_platform.dashboard.cli import missing_packages  # noqa: E402
from tests.test_insights_cohorts import churn_expected, retention_expected  # noqa: E402
from tests.test_insights_training import generate, load_batch, orders_of, restaurant, training_expected  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
NOTEBOOK = REPO / "examples" / "restaurant" / "notebooks" / "churn.py"
INSTALL_HINT = 'pip install "local-data-platform[notebook]"'
requires_notebook = pytest.mark.skipif(
    bool(missing_packages()), reason=f"marimo and Altair are not installed: {INSTALL_HINT}")
COUNTS = ("tp", "fp", "fn", "tn")
METRICS = ("accuracy", "precision", "recall", "f1")
FEATURES = ["events_last_period", "events_total", "active_periods", "periods_since_first", "days_since_last_event"]
SKIPPED = "logistic regression skipped, scikit-learn is not installed (pip install scikit-learn)"
BLOCK_SCIKIT_LEARN = ("import runpy, sys; sys.modules['sklearn'] = None; sys.argv = sys.argv[1:]; "
                      "runpy.run_path(sys.argv[0], run_name='__main__')")

# --------------------------------------------------------------------------- the project that the notebook reads


def build_project(root: Path, dataset, batches=("batch1", "batch2"), insights=True, pin=True,
                  test_filter="split = 'test'", train_filter="split = 'train'") -> Path:
    """The restaurant project of the README with no dbt, in an empty folder, and the folder."""
    restaurant(root)
    with contextlib.redirect_stdout(io.StringIO()):
        for batch in batches:
            load_batch(root, dataset, batch)
        if insights:
            for name in ("churn_rate", "cohort_retention", "churn_training"):
                assert main(["run", str(root / "insights" / f"{name}.json")]) == 0
        if insights and pin:
            config = str(root / "insights" / "churn_training.json")
            assert main(["datasets", "pin", config, "churn_train", "--filter", train_filter]) == 0
            assert main(["datasets", "pin", config, "churn_test", "--filter", test_filter]) == 0
    return root


@pytest.fixture(scope="module")
def dataset():
    return generate.generate()


@pytest.fixture(scope="module")
def rows(dataset) -> list[dict]:
    """The rows of the training set for the orders of batch 1 and batch 2, worked out in plain Python."""
    return training_expected(orders_of(dataset, "batch1", "batch2"), "month")


@pytest.fixture(scope="module")
def project(tmp_path_factory, dataset) -> Path:
    return build_project(tmp_path_factory.mktemp("churn_notebook"), dataset)


# --------------------------------------------------------------------------- the scores, worked out in plain Python


def part(rows: list[dict], split: str) -> list[dict]:
    return [row for row in rows if row["split"] == split]


def counts(rows: list[dict], days: int) -> dict:
    """What the rule no order in the last ``days`` days gets right and wrong on some rows."""
    guesses = [(row["days_since_last_event"] > days, row["churned"] == 1) for row in rows]
    return {"tp": sum(1 for guess, truth in guesses if guess and truth),
            "fp": sum(1 for guess, truth in guesses if guess and not truth),
            "fn": sum(1 for guess, truth in guesses if not guess and truth),
            "tn": sum(1 for guess, truth in guesses if not guess and not truth)}


def scored(found: dict) -> dict:
    total = sum(found.values())
    precision = found["tp"] / (found["tp"] + found["fp"]) if found["tp"] + found["fp"] else 0.0
    recall = found["tp"] / (found["tp"] + found["fn"]) if found["tp"] + found["fn"] else 0.0
    return {"accuracy": (found["tp"] + found["tn"]) / total if total else 0.0, "precision": precision,
            "recall": recall, "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
            **found}


def best_days(train: list[dict]) -> int:
    """The number of days with the best F1 on the train rows, and the smallest of them when two are as good."""
    longest = max(row["days_since_last_event"] for row in train)
    return max(range(longest + 1), key=lambda days: (scored(counts(train, days))["f1"], -days))


def score_line(name: str, found: dict) -> str:
    return (f"{name}, test accuracy {found['accuracy']:.3f} precision {found['precision']:.3f} "
            f"recall {found['recall']:.3f} f1 {found['f1']:.3f} (tp {found['tp']} fp {found['fp']} "
            f"fn {found['fn']} tn {found['tn']})")


def summary_line(split: str, rows: list[dict]) -> str:
    return (f"{split} split {len(rows)} rows {len({row['entity'] for row in rows})} customers "
            f"{sum(row['churned'] for row in rows)} churned")


def expected_lines(rows: list[dict], model_line: str = SKIPPED) -> list[str]:
    """What the notebook prints, as plain Python works it out, with the line of the model that is given."""
    train, test = part(rows, "train"), part(rows, "test")
    days = best_days(train)
    return [summary_line("train", train), summary_line("test", test),
            score_line("reference every customer churns", scored(counts(test, 0))),
            score_line(f"rule no order in the last {days} day{'' if days == 1 else 's'}", scored(counts(test, days))),
            model_line]


def guesses_of_a_logistic_regression(rows: list[dict], **options) -> list[list[bool]]:
    """What a scaled logistic regression fitted on the train rows says for the train rows and then the test rows."""
    pytest.importorskip("sklearn")
    np = pytest.importorskip("numpy")
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    def matrix(some):
        return np.array([[row[name] for name in FEATURES] for row in some], dtype=float)

    train, test = part(rows, "train"), part(rows, "test")
    model = make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000, **options))
    model.fit(matrix(train), np.array([row["churned"] for row in train]))
    return [[bool(guess) for guess in model.predict(matrix(some))] for some in (train, test)]


def logistic_regression_line(rows: list[dict]) -> str:
    """The line of a logistic regression on the plain Python rows, as the notebook is meant to fit and score it."""
    _, guesses = guesses_of_a_logistic_regression(rows, class_weight="balanced")
    found = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}
    for guess, row in zip(guesses, part(rows, "test")):
        found[("t" if guess == (row["churned"] == 1) else "f") + ("p" if guess else "n")] += 1
    return score_line("logistic regression", scored(found))


# --------------------------------------------------------------------------- running it


def environment(home: Path) -> dict[str, str]:
    return {**os.environ, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"}


def run_notebook(*arguments: str, cwd: Path, home: Path, without_scikit_learn: bool = False):
    """``python churn.py ARGUMENTS`` in a subprocess, with an empty home, and what it did."""
    command = [sys.executable, *(["-c", BLOCK_SCIKIT_LEARN] if without_scikit_learn else []), str(NOTEBOOK), *arguments]
    return subprocess.run(command, cwd=cwd, env=environment(home), capture_output=True, text=True, timeout=300)


def tree(root: Path) -> dict[str, tuple]:
    """Every file and folder under ``root``, with the size and the hash of each file."""
    found = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if path.is_dir():
            found[name] = ("folder",)
        else:
            found[name] = ("file", path.stat().st_size, sha256(path.read_bytes()).hexdigest())
    return found


def load_notebook():
    spec = importlib.util.spec_from_file_location("restaurant_churn_notebook", NOTEBOOK)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.app


def run_in_process(workdir: Path) -> types.SimpleNamespace:
    """Run the notebook with marimo's ``App.run()`` on a work folder: its variables, and what it printed."""
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed):
        _, defs = load_notebook().run(defs={"workdir": workdir})
    return types.SimpleNamespace(defs=defs, printed=printed.getvalue())


def close(shown: types.SimpleNamespace) -> None:
    shown.defs["lake"].close()
    shown.defs["con"].close()


@pytest.fixture(scope="module")
def shown(project):
    result = run_in_process(project)
    yield result
    close(result)


@pytest.fixture(scope="module")
def headless(project, tmp_path_factory):
    """One run of ``python churn.py --workdir DIR`` from an empty folder with an empty home, and what it left behind."""
    cwd, home = tmp_path_factory.mktemp("cwd"), tmp_path_factory.mktemp("home")
    before = {"project": tree(project), "notebooks": tree(NOTEBOOK.parent)}
    result = run_notebook("--workdir", str(project), cwd=cwd, home=home)
    after = {"project": tree(project), "notebooks": tree(NOTEBOOK.parent)}
    return types.SimpleNamespace(result=result, cwd=cwd, home=home, before=before, after=after)


# --------------------------------------------------------------------------- the file


def test_the_notebook_is_a_marimo_file_that_runs_as_a_script():
    module = ast.parse(NOTEBOOK.read_text())
    body = [node for node in module.body if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))]

    assert ast.get_docstring(module) and isinstance(body[0], ast.Import) and body[0].names[0].name == "marimo"
    assert "app = marimo.App(" in ast.unparse(body[2])
    last = body[-1]
    assert isinstance(last, ast.If) and ast.unparse(last.test) == "__name__ == '__main__'"
    assert ast.unparse(last.body[0]) == "app.run()"
    assert all(ast.unparse(node.decorator_list[0]).startswith("app.cell") for node in body
               if isinstance(node, ast.FunctionDef))


def test_the_notebook_imports_only_the_notebook_extra_and_the_package_and_scikit_learn_only_inside_a_guard():
    tree_ = ast.parse(NOTEBOOK.read_text())

    def modules(node) -> list[str]:
        found = []
        for child in ast.walk(node):
            if isinstance(child, ast.Import):
                found += [alias.name.split(".")[0] for alias in child.names]
            elif isinstance(child, ast.ImportFrom):
                found.append(child.module.split(".")[0])
        return found

    guarded = []
    for node in ast.walk(tree_):
        if isinstance(node, ast.Try) and any(ast.unparse(handler.type) == "ImportError" for handler in node.handlers):
            for statement in node.body:
                guarded += modules(statement)
    optional = {"numpy", "sklearn"}
    everywhere = [name for name in modules(tree_) if name in optional]

    assert set(modules(tree_)) <= {"marimo", "pathlib", "altair", "duckdb", "local_data_platform"} | optional
    assert Counter(everywhere) == Counter(guarded) and set(everywhere) == optional


# --------------------------------------------------------------------------- run as a script


@requires_notebook
def test_it_runs_headless_with_a_work_folder_and_prints_the_scores_that_plain_python_works_out(headless, rows):
    result = headless.result

    assert result.returncode == 0, result.stderr
    assert "Traceback" not in result.stderr
    lines = result.stdout.splitlines()
    assert lines[:4] == expected_lines(rows)[:4]
    assert len(lines) == 5 and lines[4].startswith("logistic regression")


@requires_notebook
def test_the_four_lines_that_it_prints_for_the_restaurant_are_the_ones_of_the_readme(headless):
    assert headless.result.stdout.splitlines()[:4] == [
        "train split 277 rows 99 customers 78 churned",
        "test split 79 rows 27 customers 25 churned",
        "reference every customer churns, test accuracy 0.316 precision 0.316 recall 1.000 f1 0.481 "
        "(tp 25 fp 54 fn 0 tn 0)",
        "rule no order in the last 1 day, test accuracy 0.380 precision 0.338 recall 1.000 f1 0.505 "
        "(tp 25 fp 49 fn 0 tn 5)"]


@requires_notebook
def test_it_writes_nothing_in_the_work_folder_the_current_folder_or_its_own_folder_and_marimo_keeps_only_its_own_files(
        headless):
    assert headless.after == headless.before
    assert list(headless.cwd.iterdir()) == []
    # DuckDB 1.1.0 makes its own ~/.duckdb when the engine looks for the iceberg extension, and later versions do not.
    kept = {name for name in tree(headless.home) if name.split("/")[0] != ".duckdb"} - {".config", ".cache"}
    assert kept and all(name.startswith((".config/marimo", ".cache/marimo")) for name in kept), sorted(kept)


@requires_notebook
def test_without_scikit_learn_it_says_so_and_still_exits_with_0(project, rows, tmp_path):
    result = run_notebook("--workdir", str(project), cwd=tmp_path, home=tmp_path / "home", without_scikit_learn=True)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == expected_lines(rows)


@requires_notebook
def test_with_scikit_learn_it_fits_a_logistic_regression_on_the_train_split_and_scores_it_on_the_test_split(
        project, rows, tmp_path):
    pytest.importorskip("sklearn")

    result = run_notebook("--workdir", str(project), cwd=tmp_path, home=tmp_path / "home")

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == expected_lines(rows, logistic_regression_line(rows))


@requires_notebook
def test_without_work_folder_it_reads_the_current_folder_when_that_is_a_project(project, rows, tmp_path):
    result = run_notebook(cwd=project, home=tmp_path / "home", without_scikit_learn=True)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == expected_lines(rows)


@requires_notebook
def test_its_code_also_runs_outside_marimo_in_the_project_folder_as_a_jupyter_kernel_runs_it(project, rows, tmp_path):
    """A kernel has no marimo command line, so the notebook has to read the current folder when marimo gives none."""
    flat = tmp_path / "churn_flat.py"
    home = tmp_path / "home"
    exported = subprocess.run([sys.executable, "-m", "marimo", "export", "script", str(NOTEBOOK), "-o", str(flat)],
                              cwd=tmp_path, env=environment(home), capture_output=True, text=True, timeout=300)
    assert exported.returncode == 0, exported.stderr

    result = subprocess.run([sys.executable, "-c", BLOCK_SCIKIT_LEARN, str(flat)], cwd=project, env=environment(home),
                            capture_output=True, text=True, timeout=300)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == expected_lines(rows)


@requires_notebook
def test_a_work_folder_with_a_space_in_its_name_works(dataset, rows, tmp_path):
    spaced = tmp_path / "my restaurant project"
    spaced.mkdir()
    build_project(spaced, dataset)

    result = run_notebook("--workdir", str(spaced), cwd=tmp_path, home=tmp_path / "home", without_scikit_learn=True)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == expected_lines(rows)


def folder_that_is_no_project(tmp_path, dataset):
    return tmp_path


def project_without_tables(tmp_path, dataset):
    return restaurant(tmp_path)


def project_without_the_insights(tmp_path, dataset):
    return build_project(tmp_path, dataset, batches=("batch1",), insights=False)


def project_without_pins(tmp_path, dataset):
    return build_project(tmp_path, dataset, batches=("batch1",), pin=False)


def project_without_the_insights_folder(tmp_path, dataset):
    shutil.rmtree(restaurant(tmp_path) / "insights")
    return tmp_path


def project_without_the_config_folder(tmp_path, dataset):
    shutil.rmtree(restaurant(tmp_path) / "config")
    return tmp_path


HOW = "Make the project with the commands of examples/restaurant/README.md and pass its folder with --workdir."
NOT_A_PROJECT = "{workdir} has no config and insights folders, so it is not the restaurant project. " + HOW
NO_PINS = ". Pin the two splits of the churn training set with ldp datasets pin, as examples/restaurant/README.md says."


@requires_notebook
@pytest.mark.parametrize("make, says", [
    (folder_that_is_no_project, [NOT_A_PROJECT]),
    (project_without_the_insights_folder, [NOT_A_PROJECT]),
    (project_without_the_config_folder, [NOT_A_PROJECT]),
    (project_without_tables, ["The project in {workdir} has no tables yet. " + HOW]),
    (project_without_the_insights, ["The tables churn_rate and cohort_retention are not in {workdir}. "
                                    "Run each one with ldp run {workdir}/insights/NAME.json."]),
    (project_without_pins, ["churn_train", "no versions", NO_PINS]),
])
def test_a_folder_that_is_not_ready_stops_it_with_the_command_that_makes_it_ready(make, says, dataset, tmp_path):
    workdir = tmp_path / "project"
    workdir.mkdir()
    make(workdir, dataset)

    result = run_notebook("--workdir", str(workdir), cwd=tmp_path, home=tmp_path / "home", without_scikit_learn=True)

    assert result.returncode != 0 and result.stdout == ""
    assert "FileNotFoundError" in result.stderr
    for text in says:
        assert text.format(workdir=workdir) in result.stderr, (text, result.stderr)


@requires_notebook
def test_with_no_work_folder_and_no_project_in_the_current_folder_it_names_the_folder_of_the_demo(tmp_path):
    result = run_notebook(cwd=tmp_path, home=tmp_path / "home", without_scikit_learn=True)

    assert result.returncode != 0
    assert "FileNotFoundError: ldp_demo/restaurant has no config and insights folders" in result.stderr


@requires_notebook
@pytest.mark.parametrize("folder", ["config", "warehouse"])
def test_a_current_folder_with_only_a_config_or_only_a_warehouse_is_not_taken_for_the_project(folder, tmp_path):
    cwd = tmp_path / "cwd"
    (cwd / folder).mkdir(parents=True)

    result = run_notebook(cwd=cwd, home=tmp_path / "home", without_scikit_learn=True)

    assert result.returncode != 0
    assert "FileNotFoundError: ldp_demo/restaurant has no config and insights folders" in result.stderr


# --------------------------------------------------------------------------- what it builds, with App.run()


@requires_notebook
def test_it_shows_the_churn_and_cohort_tables_of_the_insights_as_plain_python_works_them_out(shown, dataset):
    orders = orders_of(dataset, "batch1", "batch2")
    churn, cohorts = shown.defs["churn_table"].data, shown.defs["cohort_table"].data

    assert churn == churn_expected(orders, "month") and len(churn) == 5
    assert cohorts == retention_expected(orders, "month") and len(cohorts) == 21
    assert shown.defs["churn_rows"] == churn and shown.defs["cohort_rows"] == cohorts


@requires_notebook
def test_the_charts_draw_the_months_of_the_tables(shown):
    churn = shown.defs["churn_chart"].to_dict()
    cohort = shown.defs["cohort_chart"].to_dict()

    assert churn["mark"]["type"] == "bar"
    assert [(value["month"], value["churn_rate"]) for value in churn["data"]["values"]] == [
        (row["period"].isoformat()[:7], row["churn_rate"]) for row in shown.defs["churn_rows"]]
    assert [layer["mark"]["type"] for layer in cohort["layer"]] == ["rect", "text"]
    values = cohort["data"]["values"]
    assert len(values) == 21 and {value["month"] for value in values} == {f"2026-0{month}" for month in range(1, 7)}


@requires_notebook
def test_the_charts_put_the_month_and_the_rate_where_a_reader_looks_for_them(shown):
    churn = shown.defs["churn_chart"].to_dict()["encoding"]
    heat, labels = shown.defs["cohort_chart"].to_dict()["layer"]
    candidates = shown.defs["candidates_chart"].to_dict()

    assert (churn["x"]["field"], churn["y"]["field"]) == ("month", "churn_rate")
    wanted = ["periods_since", "month", "retention_rate"]
    assert [heat["encoding"][axis]["field"] for axis in ("x", "y", "color")] == wanted
    assert [labels["encoding"][axis]["field"] for axis in ("x", "y", "text")] == wanted
    assert candidates["mark"]["type"] == "line"
    assert (candidates["encoding"]["x"]["field"], candidates["encoding"]["y"]["field"]) == ("days", "f1")
    assert candidates["data"]["values"] == shown.defs["candidates"]


@requires_notebook
def test_it_loads_the_two_pinned_splits_and_counts_them_with_sql(shown, rows):
    train, test = part(rows, "train"), part(rows, "test")
    defs = shown.defs

    assert (defs["train_version"].ref, defs["test_version"].ref) == ("churn_train@v1", "churn_test@v1")
    assert (defs["train"].num_rows, defs["test"].num_rows) == (277, 79) == (len(train), len(test))
    assert sorted(defs["train"].to_pylist(), key=lambda row: (row["as_of"], row["entity"])) == train
    assert sorted(defs["test"].to_pylist(), key=lambda row: (row["as_of"], row["entity"])) == test
    assert defs["split_rows"] == [
        {"split": "train", "rows": 277, "customers": 99, "churned": 78, "churn_share": round(78 / 277, 3)},
        {"split": "test", "rows": 79, "customers": 27, "churned": 25, "churn_share": round(25 / 79, 3)}]
    assert defs["split_table"].data == defs["split_rows"]


@requires_notebook
def test_the_rule_is_chosen_on_the_train_split_and_the_slider_starts_there_and_reaches_the_longest_wait(shown, rows):
    train = part(rows, "train")
    defs = shown.defs
    longest = max(row["days_since_last_event"] for row in train)

    assert [candidate["days"] for candidate in defs["candidates"]] == list(range(longest + 1))
    for candidate in defs["candidates"]:
        expected = scored(counts(train, candidate["days"]))
        assert {name: candidate[name] for name in COUNTS} == {name: expected[name] for name in COUNTS}
        assert candidate["f1"] == pytest.approx(expected["f1"], abs=1e-12)
    assert defs["best_days"] == best_days(train) == defs["days_slider"].value == defs["rule_days"]
    assert (defs["days_slider"].start, defs["days_slider"].stop) == (0, longest) == (0, 31)


@requires_notebook
def test_the_rule_counts_what_plain_python_counts_for_every_number_of_days_on_both_splits(shown, rows):
    confusion = shown.defs["confusion"]

    for split in ("train", "test"):
        for days in (0, 1, 7, 15, 30, 31, 400):
            assert confusion(split, days) == counts(part(rows, split), days), (split, days)


@requires_notebook
def test_the_rule_with_no_days_says_that_every_customer_churns_and_it_is_the_reference_of_the_notebook(shown, rows):
    test = part(rows, "test")
    reference = shown.defs["everyone_scores"]

    assert reference["recall"] == 1.0 and reference["tn"] == 0 and reference["fn"] == 0
    assert reference["precision"] == pytest.approx(sum(row["churned"] for row in test) / len(test))
    assert reference == scored(counts(test, 0))
    assert shown.defs["rule_scores"] == scored(counts(test, shown.defs["rule_days"]))


@requires_notebook
def test_a_ratio_with_nothing_to_divide_is_0_and_not_an_error(shown):
    rates = shown.defs["rates"]

    assert rates(0, 0, 0, 0) == {"accuracy": 0.0, "precision": 0.0, "recall": 0.0, "f1": 0.0,
                                 "tp": 0, "fp": 0, "fn": 0, "tn": 0}
    assert rates(tp=0, fp=5, fn=3, tn=2)["f1"] == 0.0 and rates(tp=0, fp=5, fn=3, tn=2)["accuracy"] == 0.2
    assert rates(tp=3, fp=1, fn=1, tn=5) == {"accuracy": 0.8, "precision": 0.75, "recall": 0.75, "f1": 0.75,
                                             "tp": 3, "fp": 1, "fn": 1, "tn": 5}


@requires_notebook
def test_what_it_prints_is_what_the_scores_table_holds(shown, rows):
    table = shown.defs["scores_table"].data
    test = part(rows, "test")
    wanted = [scored(counts(test, 0)), scored(counts(test, best_days(part(rows, "train"))))]

    assert shown.printed.splitlines()[:4] == expected_lines(rows)[:4]
    assert [row["model"] for row in table[:2]] == ["reference every customer churns", "rule no order in the last 1 day"]
    for row, found in zip(table, wanted):
        assert [row[name] for name in METRICS] == pytest.approx([found[name] for name in METRICS], abs=1e-12)
    assert len(table) == (3 if shown.defs["model_scores"] is not None else 2)


@requires_notebook
def test_a_customer_in_both_splits_stops_the_notebook_and_says_how_many(dataset, rows, tmp_path):
    workdir = build_project(tmp_path, dataset, test_filter="as_of >= '2026-01-01'")  # every row, so every customer
    both = len({row["entity"] for row in part(rows, "train")})

    with pytest.raises(ValueError) as stopped:
        run_in_process(workdir)

    assert both == 99
    assert str(stopped.value) == f"{both} customers are in both splits, so the test split would not be a fair test"


@requires_notebook
def test_it_reads_the_pinned_splits_so_that_later_orders_change_the_tables_and_not_the_scores(dataset, tmp_path):
    workdir = build_project(tmp_path, dataset, batches=("batch1",))  # the splits are pinned over the months to May
    pinned = training_expected(orders_of(dataset, "batch1"), "month")
    with contextlib.redirect_stdout(io.StringIO()):
        load_batch(workdir, dataset, "batch2")  # July, and five late orders of June
        for name in ("churn_rate", "cohort_retention", "churn_training"):
            assert main(["run", str(workdir / "insights" / f"{name}.json")]) == 0
        config = str(workdir / "insights" / "churn_training.json")  # pinned again, so that there are versions 1 and 2
        assert main(["datasets", "pin", config, "churn_train", "--filter", "split = 'train'"]) == 0
        assert main(["datasets", "pin", config, "churn_test", "--filter", "split = 'test'"]) == 0

    later = run_in_process(workdir)
    try:
        assert len(later.defs["churn_table"].data) == 5 > len(churn_expected(orders_of(dataset, "batch1"), "month"))
        assert (later.defs["train_version"].ref, later.defs["test_version"].ref) == ("churn_train@v1", "churn_test@v1")
        assert later.printed.splitlines()[:4] == expected_lines(pinned)[:4]
        assert (later.defs["train"].num_rows, later.defs["test"].num_rows) == (
            len(part(pinned, "train")), len(part(pinned, "test"))) != (277, 79)
        assert datasets.get_version("churn_train", warehouse=workdir / "warehouse").version == 2
    finally:
        close(later)


@requires_notebook
def test_when_two_numbers_of_days_have_the_same_f1_on_the_train_split_it_takes_the_smaller(dataset, rows, tmp_path):
    labels: dict[int, set] = {}
    for row in part(rows, "train"):
        labels.setdefault(row["days_since_last_event"], set()).add(row["churned"])
    wait = max(days for days, seen in labels.items() if seen == {0, 1})  # a wait with rows of both classes
    only_that_wait = f"split = 'train' AND days_since_last_event = {wait}"  # one wait, so one f1 for every smaller N
    workdir = build_project(tmp_path, dataset, train_filter=only_that_wait)

    tied = run_in_process(workdir)
    try:
        f1 = {candidate["days"]: candidate["f1"] for candidate in tied.defs["candidates"]}
        assert wait > 1 and sorted(f1) == list(range(wait + 1))
        assert len({f1[days] for days in range(wait)}) == 1 and f1[0] > 0 and f1[wait] == 0.0
        assert tied.defs["best_days"] == tied.defs["rule_days"] == 0
    finally:
        close(tied)


@requires_notebook
def test_the_model_uses_the_five_features_of_the_training_set_and_no_other_column(shown):
    assert shown.defs["features"] == FEATURES
    assert set(FEATURES) <= set(shown.defs["train"].column_names)
    assert not {"as_of", "entity", "split", "churned"} & set(FEATURES), "no key, split or label is a feature"


# --------------------------------------------------------------------------- the Makefile


requires_make = pytest.mark.skipif(shutil.which("make") is None, reason="make is not installed")


def make(*arguments: str, home=None) -> subprocess.CompletedProcess:
    """``make ARGUMENTS`` in the repo, with an empty home when one is given, and what it did."""
    return subprocess.run(["make", "--no-print-directory", *arguments], cwd=REPO,
                          env=None if home is None else environment(home), capture_output=True, text=True, timeout=120)


def phony_targets() -> set[str]:
    block = (REPO / "Makefile").read_text().split(".PHONY:", 1)[1].split("\n\n", 1)[0]
    return set(block.replace("\\\n", " ").split())


@requires_make
def test_make_notebook_opens_the_churn_notebook_in_the_marimo_editor_on_the_work_folder_of_the_example():
    dry_run = make("-n", "notebook", "PY=python")

    assert dry_run.returncode == 0, dry_run.stderr
    assert ("python -m marimo edit --config runtime.auto_instantiate=true examples/restaurant/notebooks/churn.py "
            "-- --workdir ldp_demo/restaurant") in dry_run.stdout
    assert 'Install them: pip install "local-data-platform[notebook]"' in dry_run.stdout
    assert "notebook" in phony_targets()


@requires_make
def test_make_notebook_ipynb_writes_a_jupyter_copy_into_the_work_folder_so_that_a_kernel_there_finds_the_project():
    dry_run = make("-n", "notebook-ipynb", "PY=python", "WAREHOUSE_DIR=somewhere/project")

    assert dry_run.returncode == 0, dry_run.stderr
    assert ("python -m marimo export ipynb examples/restaurant/notebooks/churn.py "
            "-o somewhere/project/churn.ipynb -f") in dry_run.stdout
    assert 'Install them: pip install "local-data-platform[notebook]" nbformat' in dry_run.stdout
    assert "notebook-ipynb" in phony_targets()


@requires_make
@requires_notebook
def test_make_notebook_ipynb_writes_the_cells_of_the_notebook_with_no_outputs_and_no_kernel_next_to_the_project(
        project, tmp_path):
    pytest.importorskip("nbformat")
    copy = tmp_path / "project"
    shutil.copytree(project, copy)
    before = tree(copy)

    result = make("notebook-ipynb", f"PY={sys.executable}", f"WAREHOUSE_DIR={copy}", home=tmp_path / "home")

    assert result.returncode == 0, result.stderr
    after = tree(copy)
    assert set(after) - set(before) == {"churn.ipynb"}
    assert all(after[name] == before[name] for name in before), "only the copy is new"
    written = json.loads((copy / "churn.ipynb").read_text())
    kinds = Counter(cell["cell_type"] for cell in written["cells"])
    cells = [node for node in ast.walk(ast.parse(NOTEBOOK.read_text())) if isinstance(node, ast.FunctionDef)
             and any(isinstance(mark, ast.Attribute) and mark.attr == "cell" for mark in node.decorator_list)]
    assert written["nbformat"] == 4 and set(kinds) == {"code", "markdown"} and sum(kinds.values()) == len(cells)
    assert all(cell["outputs"] == [] for cell in written["cells"] if cell["cell_type"] == "code")
    assert "kernelspec" not in written["metadata"], "the README says that the copy names no kernel"
    code = "\n".join("".join(cell["source"]) for cell in written["cells"] if cell["cell_type"] == "code")
    assert "open_lake(" in code and "datasets.load(" in code and "Path(\"config\").is_dir()" in code


@requires_make
def test_the_help_lists_both_targets():
    listed = make("help").stdout

    assert any(line.startswith("  notebook ") and "marimo editor" in line for line in listed.splitlines())
    assert any(line.startswith("  notebook-ipynb ") and "Jupyter copy" in line for line in listed.splitlines())


@requires_make
def test_make_notebook_ipynb_does_not_make_a_work_folder_that_is_not_there_because_ldp_demo_would_refuse_it(tmp_path):
    missing = tmp_path / "nothing"

    result = make("notebook-ipynb", f"PY={sys.executable}", f"WAREHOUSE_DIR={missing}")

    assert result.returncode != 0
    assert not missing.exists()
    assert f"No project in {missing}" in result.stderr and "examples/restaurant/README.md" in result.stderr


@requires_make
def test_make_notebook_without_marimo_says_which_extra_to_install(tmp_path):
    bare = tmp_path / "python"
    bare.write_text("#!/bin/sh\nexit 1\n")
    bare.chmod(0o755)

    result = make("notebook", f"PY={bare}")

    assert result.returncode != 0
    assert ('marimo and Altair are not installed. Install them: '
            'pip install "local-data-platform[notebook]"') in result.stderr


def fake_python(path: Path, missing: str) -> Path:
    """A python that has every package except ``missing``, which is all that the guards of the Makefile ask of it."""
    path.write_text(f'#!/bin/sh\ncase "$2" in *{missing}*) exit 1;; esac\nexit 0\n')
    path.chmod(0o755)
    return path


@requires_make
def test_make_notebook_wants_altair_as_well_as_marimo(tmp_path):
    result = make("notebook", f"PY={fake_python(tmp_path / 'python', 'altair')}")

    assert result.returncode != 0
    assert ('marimo and Altair are not installed. Install them: '
            'pip install "local-data-platform[notebook]"') in result.stderr


@requires_make
def test_make_notebook_ipynb_wants_nbformat_as_well_as_marimo_and_altair(tmp_path):
    result = make("notebook-ipynb", f"PY={fake_python(tmp_path / 'python', 'nbformat')}", f"WAREHOUSE_DIR={tmp_path}")

    assert result.returncode != 0
    assert ('marimo, Altair and nbformat are not all installed. Install them: '
            'pip install "local-data-platform[notebook]" nbformat') in result.stderr
    assert not (tmp_path / "churn.ipynb").exists()


# --------------------------------------------------------------------------- the docs


EXAMPLE_README = REPO / "examples" / "restaurant" / "README.md"
ROOT_README = REPO / "README.md"


def notebook_section() -> str:
    return EXAMPLE_README.read_text().split("\n### The churn notebook\n", 1)[1].split("\n## ", 1)[0]


def code_blocks(section: str) -> list[list[str]]:
    blocks, current = [], None
    for line in section.splitlines():
        if line.startswith("```"):
            if current is None:
                current = []
            else:
                blocks.append(current)
                current = None
        elif current is not None:
            current.append(line)
    return blocks


def test_the_example_readme_gives_the_commands_that_make_the_project_and_run_the_notebook():
    blocks = code_blocks(notebook_section())
    commands = [line for block in blocks for line in block]

    assert commands[:7] == [
        "make demo-warehouse",
        "cp -r examples/restaurant/insights ldp_demo/restaurant/insights",
        "ldp run ldp_demo/restaurant/insights/churn_rate.json",
        "ldp run ldp_demo/restaurant/insights/cohort_retention.json",
        "ldp run ldp_demo/restaurant/insights/churn_training.json",
        "ldp datasets pin ldp_demo/restaurant/insights/churn_training.json churn_train --filter \"split = 'train'\"",
        "ldp datasets pin ldp_demo/restaurant/insights/churn_training.json churn_test --filter \"split = 'test'\""]
    assert "marimo edit examples/restaurant/notebooks/churn.py -- --workdir ldp_demo/restaurant" in commands
    assert "python examples/restaurant/notebooks/churn.py --workdir ldp_demo/restaurant" in commands
    assert "`make notebook`" in notebook_section() and "WAREHOUSE_DIR=other/folder" in notebook_section()


def printed_block(first_words: str) -> list[str]:
    """The one code block of the section whose first line starts with these words."""
    found = [block for block in code_blocks(notebook_section()) if block and block[0].startswith(first_words)]
    assert len(found) == 1, f"{len(found)} blocks start with {first_words!r}"
    return found[0]


def test_the_example_readme_prints_the_five_lines_that_the_notebook_prints_without_scikit_learn(rows):
    assert printed_block("train split") == expected_lines(rows)


def test_the_example_readme_prints_the_line_of_the_logistic_regression_and_says_where_it_stands_against_the_rule(rows):
    line = logistic_regression_line(rows)
    section = " ".join(notebook_section().split())
    model = {name: float(value) for name, value in re.findall(r"(accuracy|precision|recall|f1) (\d\.\d{3})", line)}
    test = part(rows, "test")
    rule, everyone = scored(counts(test, best_days(part(rows, "train")))), scored(counts(test, 0))

    assert printed_block("logistic regression") == [line]
    assert model["f1"] < everyone["f1"] < rule["f1"], "the model does not beat the rule or the reference on F1"
    assert model["accuracy"] > rule["accuracy"] > everyone["accuracy"]
    assert (f"Its F1 of {model['f1']:.3f} is below the {rule['f1']:.3f} of the rule and the "
            f"{everyone['f1']:.3f} of the reference, and only its accuracy of {model['accuracy']:.3f} "
            "is above theirs") in section
    listed = ", ".join(f"`{name}`" for name in FEATURES[:-1]) + f" and `{FEATURES[-1]}`"
    assert (f"a logistic regression on {listed}, scaled to the mean and the standard deviation "
            "of the train split") in section
    assert "fitted on the 277 train rows and scored on the 79 test rows" in section
    assert (len(part(rows, "train")), len(part(rows, "test"))) == (277, 79)


def test_a_logistic_regression_without_class_weights_says_that_no_customer_churns_so_the_notebook_weights_them(rows):
    train_guesses, test_guesses = guesses_of_a_logistic_regression(rows)

    assert not any(train_guesses) and not any(test_guesses)
    assert ("a model without weights says that no customer churns, on the train split as well as on the test split"
            ) in " ".join(notebook_section().split())
    assert 'class_weight="balanced"' in NOTEBOOK.read_text()


def test_the_example_readme_gives_the_jupyter_steps_and_says_what_jupyter_cannot_draw():
    section = notebook_section().split("\n#### The notebook in Jupyter\n", 1)[1]
    flat = " ".join(section.split())
    assigned = {target.id for node in ast.walk(ast.parse(NOTEBOOK.read_text())) if isinstance(node, ast.Assign)
                for target in node.targets if isinstance(target, ast.Name)}

    assert [line for block in code_blocks(section) for line in block] == [
        "pip install nbformat jupyterlab", "make notebook-ipynb", "cd ldp_demo/restaurant", "jupyter lab churn.ipynb"]
    assert "`ldp_demo/restaurant/churn.ipynb`" in flat and "needs nbformat" in flat
    for name in ("churn_rows", "cohort_rows", "churn_chart", "cohort_chart", "candidates_chart"):
        assert f"`{name}`" in flat and name in assigned, name
    assert "The tables, the stacks that hold a chart and a table, and the slider show as empty cells in Jupyter" in flat


def test_the_numbers_that_the_example_readme_gives_for_the_rule_and_the_features_are_the_ones_plain_python_gets(rows):
    section = " ".join(notebook_section().split())
    train, test = part(rows, "train"), part(rows, "test")
    bands, by_active = {}, {}
    for row in train:
        for groups, key in ((bands, row["days_since_last_event"] // 5), (by_active, row["active_periods"])):
            total, churned = groups.get(key, (0, 0))
            groups[key] = (total + 1, churned + row["churned"])
    share = {key: churned / total for key, (total, churned) in by_active.items()}
    band_shares = [churned / total for total, churned in bands.values()]

    assert len(bands) == 7 and sorted(by_active) == [1, 2, 3, 4, 5]
    assert f"between {min(band_shares):.3f} and {max(band_shares):.3f} in each of the seven five-day bands" in section
    assert (f"falls from {share[1]:.3f} for a customer with one active month "
            f"to {share[5]:.3f} for one with five") in section
    assert all(share[key] > share[key + 1] for key in range(1, 5)), "the share falls with every active month"
    assert best_days(train) == 1 and "the best F1 on the train split, which is 1" in section
    assert f"an F1 of {scored(counts(test, 1))['f1']:.3f} against {scored(counts(test, 0))['f1']:.3f}" in section


def test_the_root_readme_links_to_the_section_and_names_the_commands_and_the_files_that_are_in_the_repo():
    readme = ROOT_README.read_text()
    flat = " ".join(readme.split())

    assert flat.count("](examples/restaurant/README.md#the-churn-notebook)") == 2
    assert "### The churn notebook" in EXAMPLE_README.read_text()
    headless = "python examples/restaurant/notebooks/churn.py --workdir DIR"
    for text in ("`make notebook`", "`make notebook-ipynb`", headless, "churn_train@v1", "churn_test@v1"):
        assert text in flat, text
    assert "make notebook     # " in readme and "make notebook-ipynb   # " in readme
    assert NOTEBOOK.is_file() and (REPO / "examples" / "restaurant" / "notebooks").is_dir()
    files = EXAMPLE_README.read_text().split("\n## Files\n", 1)[1].split("\n## ", 1)[0]
    assert "| `notebooks/` | `churn.py`" in files and "`tests/test_notebook.py`" in EXAMPLE_README.read_text()


@pytest.mark.skipif(shutil.which("git") is None or not (REPO / ".git").exists(), reason="not a git checkout")
def test_git_ignores_the_session_snapshot_that_marimo_edit_writes_next_to_the_notebook():
    snapshot = "examples/restaurant/notebooks/__marimo__/session/churn.py.json"

    ignored = subprocess.run(["git", "check-ignore", "-q", snapshot], cwd=REPO, capture_output=True, text=True)
    other = subprocess.run(["git", "check-ignore", "-q", "examples/restaurant/notebooks/churn.py"], cwd=REPO,
                           capture_output=True, text=True)

    assert (ignored.returncode, other.returncode) == (0, 1), (ignored.stderr, other.stderr)
