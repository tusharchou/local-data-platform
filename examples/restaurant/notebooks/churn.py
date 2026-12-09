"""Churn on the restaurant orders, from the tables to a first model, as a marimo notebook.

The notebook reads the restaurant project in the folder that ``--workdir`` names. That folder has the ``config`` and
``insights`` folders of the example, a ``warehouse`` with the tables of the ``churn_rate`` and ``cohort_retention``
insights, and the two splits of the ``churn_training`` insight pinned as ``churn_train`` and ``churn_test``. The
notebook shows the churn and the cohorts, scores a rule that is written in SQL, and scores a logistic regression when
scikit-learn is installed. Both are scored on the test split, and the metrics are printed. The notebook only reads, so
it writes nothing, in its folder or anywhere else.

    marimo edit examples/restaurant/notebooks/churn.py -- --workdir ldp_demo/restaurant
    python examples/restaurant/notebooks/churn.py --workdir ldp_demo/restaurant

Without ``--workdir`` it reads the current folder when that folder is a project, and ``ldp_demo/restaurant`` when it
is not.
"""

import marimo

__generated_with = "0.26.0"
app = marimo.App(width="medium", app_title="Churn on the restaurant orders")


@app.cell
def _():
    from pathlib import Path

    import altair as alt
    import duckdb
    import marimo as mo

    from local_data_platform import datasets
    from local_data_platform.datasets import DatasetError
    from local_data_platform.exceptions import TableNotFound
    from local_data_platform.lake import open_lake

    return (
        DatasetError,
        Path,
        TableNotFound,
        alt,
        datasets,
        duckdb,
        mo,
        open_lake,
    )


@app.cell
def _(mo):
    mo.md("""
    # Churn on the restaurant orders

    A customer churns in the month that they stop ordering. This notebook goes from the tables that the churn and
    cohort insights wrote to a first model of who churns. It shows the churn of each month and the retention of
    each cohort, loads the two splits of the churn training set, scores a rule that is written in SQL, and trains
    a logistic regression when scikit-learn is installed. The rule and the model are chosen and fitted on the
    train split and only scored on the test split.
    """)


@app.cell
def _(Path, mo):
    # The folder comes from --workdir, else it is the current folder when that is a project, else it is the folder of
    # the demo. Outside marimo, in a Jupyter kernel for one, marimo has no command line to give and cli_args raises.
    try:
        _asked = mo.cli_args().get("workdir")
    except Exception:
        _asked = None
    if _asked:
        workdir = Path(str(_asked))
    elif Path("config").is_dir() and Path("warehouse").is_dir():
        workdir = Path(".")
    else:
        workdir = Path("ldp_demo/restaurant")
    return (workdir,)


@app.cell
def _(TableNotFound, open_lake, workdir):
    _how = "Make the project with the commands of examples/restaurant/README.md and pass its folder with --workdir."
    if not (workdir / "config").is_dir() or not (workdir / "insights").is_dir():
        raise FileNotFoundError(
            f"{workdir} has no config and insights folders, so it is not the restaurant project. {_how}"
        )
    try:
        lake = open_lake([workdir / "config", workdir / "insights"])
    except TableNotFound as _error:
        raise FileNotFoundError(f"The project in {workdir} has no tables yet. {_how}") from _error
    _missing = [name for name in ("churn_rate", "cohort_retention") if f"gold.{name}" not in lake.aliases]
    if _missing:
        raise FileNotFoundError(
            f"The tables {' and '.join(_missing)} are not in {workdir}. "
            f"Run each one with ldp run {workdir}/insights/NAME.json."
        )
    return (lake,)


@app.cell
def _(DatasetError, datasets, workdir):
    try:
        train_version = datasets.get_version("churn_train@v1", warehouse=workdir / "warehouse")
        test_version = datasets.get_version("churn_test@v1", warehouse=workdir / "warehouse")
    except DatasetError as _error:
        raise FileNotFoundError(
            f"{_error}. Pin the two splits of the churn training set with ldp datasets pin, "
            "as examples/restaurant/README.md says."
        ) from _error
    return test_version, train_version


@app.cell
def _(mo):
    mo.md("""
    ## The churn insight and the cohorts

    The `churn_rate` table has a row for each month except the latest one, which later orders can still change. A
    customer is counted at the start of a month when they ordered in the month before, and they churn when they do not
    order in the month itself. The `cohort_retention` table groups the customers by the month of their first order and
    says how many of them ordered again, month after month.
    """)


@app.cell
def _(lake):
    churn_rows = lake.query(
        "SELECT period, entities_at_start, churned, churn_rate, active_entities FROM gold.churn_rate ORDER BY period"
    ).to_pylist()
    cohort_rows = lake.query(
        "SELECT cohort, periods_since, cohort_size, active_entities, retention_rate "
        "FROM gold.cohort_retention ORDER BY cohort, periods_since"
    ).to_pylist()
    return churn_rows, cohort_rows


@app.cell
def _(alt, churn_rows, mo):
    churn_table = mo.ui.table(
        churn_rows,
        selection=None,
        pagination=False,
        show_download=False,
        format_mapping={"churn_rate": "{:.1%}"},
    )
    churn_chart = (
        alt.Chart(alt.Data(values=[{**row, "month": str(row["period"])[:7]} for row in churn_rows]))
        .mark_bar()
        .encode(
            x=alt.X("month:O", title="Month"),
            y=alt.Y("churn_rate:Q", title="Share of the starting customers that churned", axis=alt.Axis(format="%")),
            tooltip=["month:O", "entities_at_start:Q", "churned:Q", alt.Tooltip("churn_rate:Q", format=".1%")],
        )
        .properties(width=520, height=260)
    )
    mo.vstack([churn_chart, churn_table])


@app.cell
def _(alt, cohort_rows, mo):
    cohort_table = mo.ui.table(
        cohort_rows,
        selection=None,
        page_size=10,
        show_download=False,
        format_mapping={"retention_rate": "{:.1%}"},
    )
    _base = alt.Chart(
        alt.Data(values=[{**row, "month": str(row["cohort"])[:7]} for row in cohort_rows])
    ).encode(
        x=alt.X("periods_since:O", title="Months after the month of the first order"),
        y=alt.Y("month:O", title="Month of the first order"),
    )
    cohort_chart = (
        _base.mark_rect().encode(
            color=alt.Color("retention_rate:Q", scale=alt.Scale(domain=[0, 1]), title="Retention"),
            tooltip=["month:O", "periods_since:O", "cohort_size:Q", "active_entities:Q",
                     alt.Tooltip("retention_rate:Q", format=".1%")],
        )
        + _base.mark_text().encode(
            text=alt.Text("retention_rate:Q", format=".0%"),
            color=alt.condition(alt.datum.retention_rate > 0.6, alt.value("white"), alt.value("black")),
        )
    ).properties(width=420, height=240)
    mo.vstack([cohort_chart, cohort_table])


@app.cell
def _(mo):
    mo.md("""
    ## The training set and its two splits

    The `churn_training` insight makes a row for each customer and each month, with what was known about the customer on
    the first day of the month after it, and `churned` says whether they did not order in that month. The rows are
    split by customer, so a customer is in the train split or in the test split and never in both. The two splits were
    pinned, and `datasets.load` gives back the rows of the pinned version whatever the table holds now. The check
    below stops the notebook if a customer is in both.
    """)


@app.cell
def _(datasets, test_version, train_version):
    train = datasets.load(train_version)
    test = datasets.load(test_version)
    _shared = set(train["entity"].to_pylist()) & set(test["entity"].to_pylist())
    if _shared:
        raise ValueError(f"{len(_shared)} customers are in both splits, so the test split would not be a fair test")
    return test, train


@app.cell
def _(duckdb, test, train):
    con = duckdb.connect()
    con.register("train", train)
    con.register("test", test)

    def rows_of(sql):
        """The rows of a query, as a list of dicts."""
        _cursor = con.execute(sql)
        _names = [_column[0] for _column in _cursor.description]
        return [dict(zip(_names, _row)) for _row in _cursor.fetchall()]

    def confusion(split, days):
        """How the rule no order in the last ``days`` days does on a split, as the four counts of a confusion matrix.

        The rule says that a customer churns when the last order was more than ``days`` days before the month.
        """
        _days = int(days)
        return rows_of(
            f"""
            SELECT
                count(*) FILTER (WHERE days_since_last_event > {_days} AND churned = 1) AS tp,
                count(*) FILTER (WHERE days_since_last_event > {_days} AND churned = 0) AS fp,
                count(*) FILTER (WHERE days_since_last_event <= {_days} AND churned = 1) AS fn,
                count(*) FILTER (WHERE days_since_last_event <= {_days} AND churned = 0) AS tn
            FROM {split}
            """
        )[0]

    def rates(tp, fp, fn, tn):
        """Accuracy, precision, recall and F1 from the four counts, with 0 for a ratio that has nothing to divide."""
        _total = tp + fp + fn + tn
        _precision = tp / (tp + fp) if tp + fp else 0.0
        _recall = tp / (tp + fn) if tp + fn else 0.0
        return {
            "accuracy": (tp + tn) / _total if _total else 0.0,
            "precision": _precision,
            "recall": _recall,
            "f1": 2 * _precision * _recall / (_precision + _recall) if _precision + _recall else 0.0,
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "tn": tn,
        }

    return confusion, rates, rows_of


@app.cell
def _(mo, rows_of):
    split_rows = rows_of(
        """
        SELECT 'train' AS split, count(*) AS rows, count(DISTINCT entity) AS customers, sum(churned) AS churned,
               round(avg(churned), 3) AS churn_share
        FROM train
        UNION ALL
        SELECT 'test', count(*), count(DISTINCT entity), sum(churned), round(avg(churned), 3) FROM test
        """
    )
    split_table = mo.ui.table(split_rows, selection=None, pagination=False, show_download=False)
    split_table
    return (split_rows,)


@app.cell
def _(mo):
    mo.md("""
    ## A rule in SQL

    The first model is a rule that needs no training. A customer churns when they made no order in the last N days
    before the month starts, which is `days_since_last_event > N` in the training set. N is chosen on the train
    split, as the value with the best F1 there, and the slider starts at that value. Precision is how many of the
    customers that the rule says will churn did churn, and recall is how many of the customers that churned the rule
    found. With N at 0 the rule says that every customer churns, and that is the reference to beat, because its
    recall is 1 and its precision is the share of the customers that churn. Moving the slider after looking at the
    scores on the test split is a choice made on the test split, so the scores are no longer a fair test.
    """)


@app.cell
def _(alt, confusion, mo, rates, train):
    _longest = max(train["days_since_last_event"].to_pylist())
    candidates = [{"days": _n, **rates(**confusion("train", _n))} for _n in range(_longest + 1)]
    best_days = max(candidates, key=lambda _row: (_row["f1"], -_row["days"]))["days"]
    candidates_chart = (
        alt.Chart(alt.Data(values=candidates))
        .mark_line(point=True)
        .encode(
            x=alt.X("days:Q", title="N, the days without an order"),
            y=alt.Y("f1:Q", title="F1 on the train split", scale=alt.Scale(domain=[0, 1])),
            tooltip=["days:Q", alt.Tooltip("precision:Q", format=".3f"), alt.Tooltip("recall:Q", format=".3f"),
                     alt.Tooltip("f1:Q", format=".3f")],
        )
        .properties(width=520, height=220)
    )
    days_slider = mo.ui.slider(
        start=0,
        stop=_longest,
        step=1,
        value=best_days,
        show_value=True,
        label="Churn when no order in the last N days, N =",
    )
    mo.vstack([candidates_chart, days_slider])
    return (days_slider,)


@app.cell
def _(confusion, days_slider, rates):
    rule_days = days_slider.value
    rule_scores = rates(**confusion("test", rule_days))
    everyone_scores = rates(**confusion("test", 0))
    return everyone_scores, rule_days, rule_scores


@app.cell
def _(mo):
    mo.md("""
    ## A logistic regression

    The second model uses the five features of the training set at once, `events_last_period`, `events_total`,
    `active_periods`, `periods_since_first` and `days_since_last_event`. It is fitted on the train split and scored
    on the test split, with the label `churned`. Most of the train rows do not churn, and a model that is fitted on
    them as they are can say that nobody churns for every row, so the classes are weighted to count the same. It
    needs scikit-learn, which the notebook does not install and does not need for anything else, so without it this
    step says so and the rest of the notebook still runs.
    """)


@app.cell
def _(rates, test, train):
    features = ["events_last_period", "events_total", "active_periods", "periods_since_first", "days_since_last_event"]

    def logistic_regression():
        """Fit a logistic regression on the train split and score it on the test split, or None without scikit-learn."""
        try:
            import numpy as np
            from sklearn.linear_model import LogisticRegression
            from sklearn.pipeline import make_pipeline
            from sklearn.preprocessing import StandardScaler
        except ImportError:
            return None

        def matrix(split):
            return np.column_stack([np.asarray(split[name].to_pylist(), dtype=float) for name in features])

        model = make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000, class_weight="balanced"))
        model.fit(matrix(train), np.asarray(train["churned"].to_pylist(), dtype=int))
        pairs = list(zip(model.predict(matrix(test)).tolist(), test["churned"].to_pylist()))
        counts = {
            name: sum(1 for guess, truth in pairs if (guess, truth) == key)
            for name, key in (("tp", (1, 1)), ("fp", (1, 0)), ("fn", (0, 1)), ("tn", (0, 0)))
        }
        return rates(**counts)

    model_scores = logistic_regression()
    return (model_scores,)


@app.cell
def _(mo):
    mo.md("""
    ## The scores on the test split
    """)


@app.cell
def _(everyone_scores, mo, model_scores, rule_days, rule_scores, split_rows):
    def _line(name, scores):
        return (
            f"{name}, test accuracy {scores['accuracy']:.3f} precision {scores['precision']:.3f} "
            f"recall {scores['recall']:.3f} f1 {scores['f1']:.3f} (tp {scores['tp']} fp {scores['fp']} "
            f"fn {scores['fn']} tn {scores['tn']})"
        )

    for _row in split_rows:
        print(f"{_row['split']} split {_row['rows']} rows {_row['customers']} customers {_row['churned']} churned")
    _scored = [
        ("reference every customer churns", everyone_scores),
        (f"rule no order in the last {rule_days} day{'' if rule_days == 1 else 's'}", rule_scores),
    ]
    if model_scores is not None:
        _scored.append(("logistic regression", model_scores))
    for _name, _scores in _scored:
        print(_line(_name, _scores))
    if model_scores is None:
        print("logistic regression skipped, scikit-learn is not installed (pip install scikit-learn)")
    _metrics = ("accuracy", "precision", "recall", "f1")
    scores_table = mo.ui.table(
        [{"model": _name, **{_key: _scores[_key] for _key in _metrics}} for _name, _scores in _scored],
        selection=None,
        pagination=False,
        show_download=False,
        format_mapping={_key: "{:.3f}" for _key in _metrics},
    )
    scores_table


if __name__ == "__main__":
    app.run()
