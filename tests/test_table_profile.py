"""``local_data_platform.table_profile``, the profile that ``ldp profile`` and the ``profile_table`` tool share.

The fallback runs against a fake runner, so it needs no DuckDB. The other tests run DuckDB's ``SUMMARIZE`` over small
Arrow tables, and every number they expect is worked out here in plain Python.
"""

from __future__ import annotations

import datetime as dt
import decimal

import pyarrow as pa
import pytest

from local_data_platform.table_profile import (CELL_WIDTH, NOTE, PROFILE_FIELDS, Profile, profile_relation,
                                               profile_text, summarize_sql)
from tests.support import near

SUMMARY_COLUMNS = ["column_name", "column_type", "null_percentage", "approx_unique", "min", "max", "avg", "q25", "q50",
                   "q75", "count"]
STDDEV_FAILURE = "Out of Range Error: STDDEV_SAMP is out of range!"


class Failure(Exception):
    """What the fake runner raises when DuckDB cannot run a query."""


def summary(*columns: tuple[str, str], count: int = 10, approx: int | None = None) -> pa.Table:
    """The rows that ``SUMMARIZE`` returns for these ``(name, type)`` columns, with ``approx`` as the distinct count."""
    n = len(columns)
    approx = count - 1 if approx is None else approx
    return pa.table({
        "column_name": [name for name, _ in columns], "column_type": [kind for _, kind in columns],
        "null_percentage": pa.array([decimal.Decimal("12.50")] * n, pa.decimal128(9, 2)),
        "approx_unique": pa.array([approx] * n, pa.int64()), "min": ["1"] * n, "max": [str(count)] * n,
        "avg": ["5.5"] * n, "q25": ["3"] * n, "q50": ["5"] * n, "q75": ["8"] * n,
        "count": pa.array([count] * n, pa.int64())})


def described(*columns: tuple[str, str]) -> pa.Table:
    return pa.table({"column_name": [name for name, _ in columns], "column_type": [kind for _, kind in columns]})


class Runner:
    """A fake ``run`` that answers by the kind of query, keeps every query it was given, and can fail some of them.

    ``fail`` holds ``"whole"`` to fail the query over the whole table and the name of each column to fail on its own.
    """

    def __init__(self, table=None, columns=(), fail=(), truncated=False, failure=None, approx=None):
        self.table, self.columns, self.fail, self.truncated = table, list(columns), set(fail), truncated
        self.approx = approx
        self.failure = failure if failure is not None else Failure(STDDEV_FAILURE)
        self.queries: list[str] = []

    def __call__(self, sql: str):
        self.queries.append(sql)
        if "(DESCRIBE" in sql:
            return described(*self.columns), self.truncated
        alone = next((name for name, _ in self.columns if f'(SELECT "{name}" FROM' in sql), None)
        if ("whole" if alone is None else alone) in self.fail:
            raise self.failure
        if alone is None:
            return self.table, self.truncated
        return summary((alone, dict(self.columns)[alone]), count=8, approx=self.approx), False


# ---------------------------------------------------------------------- the query


def test_summarize_sql_selects_from_summarize_so_the_sandbox_guard_lets_it_through():
    assert summarize_sql('"demo"."rides"') == (
        'SELECT "column_name", "column_type", "null_percentage", "approx_unique", "min", "max", "avg", "q25", "q50", '
        '"q75", "count" FROM (SUMMARIZE "demo"."rides")')


def test_summarize_sql_quotes_the_column_it_projects():
    sql = summarize_sql('"t"', 'we"ird name')
    assert sql.endswith('FROM (SUMMARIZE (SELECT "we""ird name" FROM "t"))')


# ---------------------------------------------------------------------- the fallback, without DuckDB


def test_a_table_that_summarize_reads_is_profiled_with_one_query():
    columns = [("id", "BIGINT"), ("name", "VARCHAR")]
    run = Runner(summary(*columns, count=8), columns=columns)

    profile = profile_relation(run, '"t"', failure=Failure)

    assert run.queries == [summarize_sql('"t"')]
    assert profile.sql == summarize_sql('"t"') and profile.truncated is False and profile.row_count == 8
    assert [list(column) for column in profile.columns] == [[*PROFILE_FIELDS, "error"]] * 2
    assert profile.columns[0] == {"column": "id", "type": "BIGINT", "null_percent": 12.5, "approx_distinct": 7,
                                  "min": "1", "max": "8", "mean": "5.5", "q25": "3", "q50": "5", "q75": "8",
                                  "error": None}


def test_when_summarize_fails_for_the_table_each_column_is_profiled_alone_and_a_failed_one_says_why():
    columns = [("id", "BIGINT"), ("x", "DOUBLE"), ("name", "VARCHAR")]
    run = Runner(columns=columns, fail={"whole", "x"}, failure=Failure(f"{STDDEV_FAILURE}\nsecond line of the message"))

    profile = profile_relation(run, '"t"', failure=Failure)

    assert run.queries == [summarize_sql('"t"'), 'SELECT column_name, column_type FROM (DESCRIBE "t")',
                           *[summarize_sql('"t"', name) for name, _ in columns]]
    assert [column["column"] for column in profile.columns] == ["id", "x", "name"]
    assert profile.row_count == 8 and profile.sql == summarize_sql('"t"')
    id_, x, name = profile.columns
    assert id_["error"] is None and name["error"] is None and id_["type"] == "BIGINT" and name["max"] == "8"
    assert x["error"] == (f"{STDDEV_FAILURE} (NaN, infinity and numbers too large to square can stop DuckDB's "
                          "standard deviation)")
    assert x["type"] == "DOUBLE" and [x[key] for key in PROFILE_FIELDS[2:]] == [None] * 8


@pytest.mark.parametrize("estimate, shown", [(0, 0), (1009, 1009), (1010, 1010), (1011, 1010), (1232, 1010)])
def test_the_distinct_count_is_cut_to_the_rows_of_the_table_and_never_raised(estimate, shown):
    columns = [("id", "BIGINT")]
    run = Runner(summary(*columns, count=1010, approx=estimate), columns=columns)

    profile = profile_relation(run, '"t"', failure=Failure)

    assert (profile.row_count, profile.columns[0]["approx_distinct"]) == (1010, shown)


def test_the_distinct_count_of_a_column_that_is_profiled_alone_is_cut_to_the_rows_too():
    columns = [("id", "BIGINT"), ("x", "DOUBLE")]
    run = Runner(columns=columns, fail={"whole", "x"}, approx=99)  # each column alone is summarized over 8 rows

    assert profile_relation(run, '"t"', failure=Failure).columns[0]["approx_distinct"] == 8


@pytest.mark.parametrize("message, reason", [("IO Error: gone", "IO Error: gone"),
                                             ("first line\nsecond", "first line"), ("  \n", "Failure"),
                                             ("", "Failure")])
def test_the_reason_is_the_first_line_of_the_message_or_the_name_of_the_error_when_there_is_none(message, reason):
    run = Runner(columns=[("a", "BIGINT"), ("b", "BIGINT")], fail={"whole", "b"}, failure=Failure(message))

    assert profile_relation(run, '"t"', failure=Failure).columns[1]["error"] == reason


def test_when_no_column_can_be_summarized_the_error_of_the_whole_table_is_raised():
    first = Failure("IO Error: no files found")
    run = Runner(columns=[("id", "BIGINT"), ("name", "VARCHAR")], fail={"whole", "id", "name"}, failure=first)

    with pytest.raises(Failure) as caught:
        profile_relation(run, '"t"', failure=Failure)

    assert caught.value is first
    assert len(run.queries) == 4  # the table, the description and each column once


def test_an_error_that_is_not_a_failure_of_duckdb_goes_through_at_once():
    class Slow(Exception):
        pass

    asked = []

    def whole_table(sql):
        asked.append(sql)
        if "(DESCRIBE" in sql:
            return described(("a", "BIGINT")), False
        if sql == summarize_sql('"t"'):
            raise Slow("the query ran longer than the timeout")
        return summary(("a", "BIGINT"), count=8), False  # column by column would have worked

    with pytest.raises(Slow):
        profile_relation(whole_table, '"t"', failure=Failure)
    assert asked == [summarize_sql('"t"')]

    calls = []

    def column_by_column(sql):
        calls.append(sql)
        if "(DESCRIBE" in sql:
            return described(("a", "BIGINT"), ("b", "BIGINT")), False
        if sql == summarize_sql('"t"'):
            raise Failure(STDDEV_FAILURE)
        raise Slow("out of time")

    with pytest.raises(Slow):
        profile_relation(column_by_column, '"t"', failure=Failure)
    assert len(calls) == 3  # the table, the description and the first column, and the second column is not tried


@pytest.mark.parametrize("fails", [False, True], ids=["from SUMMARIZE", "from the description"])
def test_the_truncated_flag_is_the_one_of_the_rows_the_runner_cut(fails):
    columns = [("id", "BIGINT"), ("name", "VARCHAR")]
    run = Runner(summary(*columns), columns=columns, fail={"whole"} if fails else (), truncated=True)

    assert profile_relation(run, '"t"', failure=Failure).truncated is True
    run = Runner(summary(*columns), columns=columns, fail={"whole"} if fails else ())
    assert profile_relation(run, '"t"', failure=Failure).truncated is False


def test_the_profile_as_data_has_the_rows_the_columns_and_the_note():
    profile = Profile(3, [{"column": "a"}], truncated=True, sql="SELECT 1")
    assert profile.as_dict() == {"row_count": 3, "columns": [{"column": "a"}], "note": NOTE}
    assert "estimates" in NOTE and "quartiles" in NOTE


# ---------------------------------------------------------------------- the text


def column(name, kind="VARCHAR", **fields):
    return {**dict.fromkeys(PROFILE_FIELDS), "column": name, "type": kind, "error": None, **fields}


def test_the_text_has_a_heading_one_row_for_each_column_a_dash_for_nothing_and_a_note_on_estimates():
    profile = Profile(8, [column("id", "BIGINT", null_percent=0.0, approx_distinct=8, min="1", max="8", mean="4.5",
                                 q25="2", q50="4", q75="7"),
                          column("name", null_percent=12.5, approx_distinct=3, min="ann", max="zed")])

    lines = profile_text("Profile of the table t", profile).splitlines()

    assert lines[0] == "Profile of the table t"
    assert lines[1].split() == list(PROFILE_FIELDS)
    assert lines[3].split() == ["id", "BIGINT", "0.00", "8", "1", "8", "4.5", "2", "4", "7"]
    assert lines[4].split() == ["name", "VARCHAR", "12.50", "3", "ann", "zed", "-", "-", "-", "-"]
    assert lines[5:] == ["(2 rows)", "approx_distinct and the quartiles are estimates."]
    # the values of a column line up on their right edge, text as well as numbers, so a column reads down
    edge = lines[1].index("min") + len("min")
    assert lines[3][edge - 1] == "1" and lines[3][edge - 3:edge].strip() == "1"
    assert lines[4][edge - 3:edge] == "ann"


def test_a_value_as_wide_as_a_cell_is_shown_whole_and_a_longer_one_is_cut_to_the_width_of_a_cell():
    exact, over = "y" * CELL_WIDTH, "z" * (CELL_WIDTH + 1)
    profile = Profile(2, [column("a", min=exact, max=over)])

    row = profile_text("heading", profile).splitlines()[3].split()

    assert row[4:6] == [exact, "z" * (CELL_WIDTH - 3) + "..."]
    assert profile.columns[0]["max"] == over  # the data keeps the whole value


def test_a_line_break_or_a_tab_in_a_value_is_written_out_in_the_text_and_kept_in_the_data():
    value = "line one\nline two\ttab\rend"
    profile = Profile(2, [column("a", max=value)])

    text = profile_text("heading", profile)

    assert "line one\\nline two\\ttab\\rend" in text
    assert len(text.splitlines()) == 1 + 1 + 1 + 1 + 1 + 1  # heading, header, rule, one row, the count and the note
    assert "\r" not in text and "\t" not in text
    assert profile.columns[0]["max"] == value


def test_column_and_type_start_at_the_left_of_their_cells_and_the_other_fields_end_at_the_right_even_after_a_failure():
    ok = column("id", "BIGINT", null_percent=0.0, approx_distinct=8, min="1", max="8", mean="4.5", q25="2", q50="4",
                q75="7")
    failed = column("measurement", "DOUBLE", error="boom")  # a dash where the other row has numbers
    lines = profile_text("h", Profile(8, [ok, failed])).splitlines()
    widths = [len(part) for part in lines[2].split("  ")]
    assert len(widths) == len(PROFILE_FIELDS)
    starts = [sum(widths[:i]) + 2 * i for i in range(len(widths))]

    for line in (lines[1], lines[3], lines[4]):  # the header and both rows
        for name, start, width in zip(PROFILE_FIELDS, starts, widths):
            cell = line[start:start + width]
            if name in ("column", "type"):
                assert cell == cell.lstrip(), (name, line)
            else:
                assert cell == cell.rstrip() and len(cell) == width, (name, line)


def test_a_timestamp_with_microseconds_and_an_offset_is_not_cut():
    stamp = "2024-01-04 11:51:17.057426+05:30"
    assert len(stamp) == CELL_WIDTH

    text = profile_text("h", Profile(1, [column("t", "TIMESTAMP WITH TIME ZONE", mean=stamp)]))

    assert stamp in text and "..." not in text


def test_a_column_that_could_not_be_summarized_has_a_line_that_says_why():
    failed = column("x", "DOUBLE", error="Out of Range Error: STDDEV_SAMP is out of range!")
    text = profile_text("h", Profile(8, [column("id", "BIGINT", min="1", max="8"), failed]))

    assert text.splitlines()[-2:] == ["x could not be summarized: Out of Range Error: STDDEV_SAMP is out of range!",
                                      "approx_distinct and the quartiles are estimates."]


# ---------------------------------------------------------------------- real DuckDB


duckdb = pytest.importorskip("duckdb")
DUCKDB_BEFORE_2 = int(duckdb.__version__.split(".")[0]) < 2


def profile_of(table: pa.Table) -> Profile:
    from local_data_platform.engine.duckdb import DuckDBEngine

    with DuckDBEngine() as engine:
        engine.register_arrow(table, "t")
        return profile_relation(lambda sql: (engine.query(sql), False), '"t"', failure=duckdb.Error)


def by_name(profile: Profile) -> dict[str, dict]:
    return {column["column"]: column for column in profile.columns}


def test_the_distinct_count_is_the_estimate_of_duckdb_cut_to_the_rows():
    from local_data_platform.engine.duckdb import DuckDBEngine

    n = 1000  # the integers 0 to 999 are estimated as 1249 by DuckDB 1.5.6, which is more than there are rows
    table = pa.table({"id": pa.array(range(n), pa.int64()),
                      "name": pa.array([f"name-{i}" for i in range(n)], pa.string())})

    shown = by_name(profile_of(table))
    with DuckDBEngine() as engine:
        engine.register_arrow(table, "t")
        raw = {row["column_name"]: row["approx_unique"]
               for row in engine.query('SELECT column_name, approx_unique FROM (SUMMARIZE "t")').to_pylist()}

    assert {name: column["approx_distinct"] for name, column in shown.items()} == {
        name: min(estimate, n) for name, estimate in raw.items()}
    assert all(column["approx_distinct"] <= n for column in shown.values())


def test_every_number_of_a_profile_is_the_one_computed_in_plain_python():
    n = 1000
    ids = list(range(1, n + 1))
    prices = [i * 0.5 if i % 10 else None for i in ids]
    names = [f"name-{i % 7}" for i in ids]
    born = [dt.date(2000, 1, 1) + dt.timedelta(days=i) for i in ids]
    flags = [i % 3 == 0 for i in ids]
    table = pa.table({"id": pa.array(ids, pa.int64()), "price": pa.array(prices, pa.float64()),
                      "name": pa.array(names, pa.string()), "born": pa.array(born, pa.date32()),
                      "flag": pa.array(flags, pa.bool_())})

    profile = profile_of(table)
    columns = by_name(profile)

    assert profile.row_count == n and list(columns) == ["id", "price", "name", "born", "flag"]
    assert all(column["error"] is None for column in profile.columns)
    assert [column["type"] for column in profile.columns] == ["BIGINT", "DOUBLE", "VARCHAR", "DATE", "BOOLEAN"]
    # integers
    assert (columns["id"]["null_percent"], columns["id"]["min"], columns["id"]["max"]) == (0.0, "1", "1000")
    assert float(columns["id"]["mean"]) == pytest.approx(sum(ids) / n)
    assert near(columns["id"]["approx_distinct"], n)  # an estimate, and DuckDB 1.x was 25% off for these values
    # the quartiles are estimates, so each is near the value that sorts there, and none is in another one's place
    quartiles = [float(columns["id"][key]) for key in ("q25", "q50", "q75")]
    assert quartiles == [pytest.approx(value, abs=25) for value in (250, 500, 750)]
    # floats with 100 of 1000 values missing
    present = [price for price in prices if price is not None]
    assert columns["price"]["null_percent"] == 10.0
    assert (columns["price"]["min"], columns["price"]["max"]) == (str(min(present)), str(max(present)))
    assert float(columns["price"]["mean"]) == pytest.approx(sum(present) / len(present))
    # text has a range and no mean
    assert near(columns["name"]["approx_distinct"], 7)
    assert (columns["name"]["min"], columns["name"]["max"]) == ("name-0", "name-6")
    assert [columns["name"][key] for key in ("mean", "q25", "q50", "q75")] == [None] * 4
    # dates and booleans
    assert (columns["born"]["min"], columns["born"]["max"]) == (str(min(born)), str(max(born)))
    assert (columns["flag"]["min"], columns["flag"]["max"]) == ("false", "true")
    assert near(columns["flag"]["approx_distinct"], 2) and columns["flag"]["mean"] is None


def test_the_columns_come_in_the_order_of_the_table():
    names = ["zeta", "alpha", "Mid", "beta2", "a b"]
    table = pa.table({name: pa.array([1, 2], pa.int64()) for name in names})
    assert [column["column"] for column in profile_of(table).columns] == names


def test_nested_binary_and_map_columns_have_a_range_and_no_mean():
    table = pa.table({
        "tags": pa.array([[1, 2], None, [3]], pa.list_(pa.int64())),
        "point": pa.array([{"a": 1, "b": "x"}, None, {"a": 3, "b": "z"}],
                          pa.struct([("a", pa.int32()), ("b", pa.string())])),
        "attrs": pa.array([[("k", 1)], None, [("j", 2)]], pa.map_(pa.string(), pa.int64())),
        "payload": pa.array([b"a", None, b"cc"], pa.binary())})

    columns = by_name(profile_of(table))

    assert [columns[name]["type"] for name in columns] == ["BIGINT[]", "STRUCT(a INTEGER, b VARCHAR)",
                                                           "MAP(VARCHAR, BIGINT)", "BLOB"]
    for column in columns.values():
        assert column["error"] is None and column["null_percent"] == 33.33 and near(column["approx_distinct"], 2)
        assert column["min"] and column["max"] and column["min"] != column["max"]
        assert [column[key] for key in ("mean", "q25", "q50", "q75")] == [None] * 4


def test_an_empty_table_has_a_row_for_each_column_and_no_values_in_it():
    profile = profile_of(pa.table({"a": pa.array([], pa.int64()), "s": pa.array([], pa.string())}))

    assert profile.row_count == 0
    for column, kind in zip(profile.columns, ("BIGINT", "VARCHAR")):
        assert column["type"] == kind and column["error"] is None and column["approx_distinct"] == 0
        assert [column[key] for key in ("null_percent", "min", "max", "mean", "q25", "q50", "q75")] == [None] * 7


def test_a_column_that_is_all_null_and_a_column_that_never_changes():
    table = pa.table({"gone": pa.array([None] * 4, pa.string()), "same": pa.array([7] * 4, pa.int64())})

    columns = by_name(profile_of(table))

    assert (columns["gone"]["null_percent"], columns["gone"]["approx_distinct"]) == (100.0, 0)
    assert [columns["gone"][key] for key in ("min", "max", "mean")] == [None] * 3
    assert columns["same"]["null_percent"] == 0.0 and near(columns["same"]["approx_distinct"], 1)
    same = columns["same"]
    assert [same[key] for key in ("min", "max", "mean", "q25", "q50", "q75")] == ["7", "7", "7.0", "7", "7", "7"]


def test_a_one_row_table_is_profiled():
    profile = profile_of(pa.table({"a": pa.array([5], pa.int64())}))
    assert profile.row_count == 1 and profile.columns[0]["min"] == profile.columns[0]["max"] == "5"


def test_a_number_a_float_cannot_hold_keeps_every_digit_because_values_are_text():
    huge = 2 ** 62
    wide = decimal.Decimal(10 ** 37 + 1)
    table = pa.table({"big": pa.array([-huge, huge], pa.int64()),
                      "wide": pa.array([wide, decimal.Decimal(1)], pa.decimal128(38, 0)),
                      "unsigned": pa.array([1, 2 ** 64 - 1], pa.uint64())})

    columns = by_name(profile_of(table))

    assert (columns["big"]["min"], columns["big"]["max"]) == (str(-huge), str(huge))
    assert (columns["wide"]["min"], columns["wide"]["max"]) == ("1", str(wide))
    assert (columns["unsigned"]["min"], columns["unsigned"]["max"]) == ("1", str(2 ** 64 - 1))
    assert columns["wide"]["type"] == "DECIMAL(38,0)" and columns["unsigned"]["type"] == "UBIGINT"
    assert all(column["error"] is None for column in columns.values())


def test_a_timestamp_with_a_time_zone_keeps_its_instant_whatever_the_time_zone_of_the_machine():
    first = dt.datetime(2024, 1, 1, 8, 30, tzinfo=dt.timezone.utc)
    last = dt.datetime(2024, 6, 30, 23, 59, 59, tzinfo=dt.timezone.utc)
    table = pa.table({"at": pa.array([last, first], pa.timestamp("us", tz="UTC"))})

    column = by_name(profile_of(table))["at"]

    assert column["type"] == "TIMESTAMP WITH TIME ZONE" and column["error"] is None
    with duckdb.connect() as connection:  # the text is in the time zone of the session, so compare it as an instant
        same = connection.execute(
            "SELECT CAST(? AS TIMESTAMPTZ) = TIMESTAMPTZ '2024-01-01 08:30:00+00', "
            "CAST(? AS TIMESTAMPTZ) = TIMESTAMPTZ '2024-06-30 23:59:59+00'", [column["min"], column["max"]]).fetchone()
    assert same == (True, True)


def test_nan_and_infinity_in_a_float_column_are_profiled_where_duckdb_can_and_explained_where_it_cannot():
    table = pa.table({"x": pa.array([1.0, float("nan"), float("inf"), float("-inf"), None], pa.float64()),
                      "y": pa.array([1, 2, 3, 4, 5], pa.int64())})

    profile = profile_of(table)
    columns = by_name(profile)

    assert profile.row_count == 5
    assert columns["y"]["error"] is None and (columns["y"]["min"], columns["y"]["max"]) == ("1", "5")
    x = columns["x"]
    assert x["type"] == "DOUBLE"
    if DUCKDB_BEFORE_2:  # DuckDB 1.x stops on the standard deviation, so the column says so and the others are kept
        assert "STDDEV_SAMP is out of range" in x["error"] and "NaN, infinity" in x["error"]
        assert [x[key] for key in PROFILE_FIELDS[2:]] == [None] * 8
    else:
        assert x["error"] is None and x["null_percent"] == 20.0
        assert (x["min"], x["max"], x["mean"]) == ("-inf", "nan", "nan")


def test_numbers_too_large_to_square_are_profiled_where_duckdb_can_and_explained_where_it_cannot():
    columns = by_name(profile_of(pa.table({"x": pa.array([1e308, -1e308, 5.0], pa.float64()),
                                           "n": pa.array([1, 2, 3], pa.int64())})))

    assert columns["n"]["error"] is None
    if DUCKDB_BEFORE_2:
        assert "STDDEV_SAMP is out of range" in columns["x"]["error"]
    else:
        assert columns["x"]["error"] is None and (columns["x"]["min"], columns["x"]["max"]) == ("-1e+308", "1e+308")


def test_a_column_with_a_quote_in_its_name_is_profiled_by_the_table_and_by_the_fallback():
    table = pa.table({'we"ird name': pa.array([1.0, float("nan")], pa.float64()),
                      "plain": pa.array([1, 2], pa.int64())})

    profile = profile_of(table)

    assert [column["column"] for column in profile.columns] == ['we"ird name', "plain"]
    assert profile.columns[1]["error"] is None and profile.row_count == 2  # on DuckDB 1.x the fallback ran


def test_the_text_of_a_real_profile_has_a_row_for_each_column():
    profile = profile_of(pa.table({"id": pa.array([1, 2, 3], pa.int64()),
                                   "name": pa.array(["a", None, "c"], pa.string())}))

    lines = profile_text("A table", profile).splitlines()

    id_, name = lines[3].split()[:6], lines[4].split()[:6]
    assert (id_[:3], id_[4:]) == (["id", "BIGINT", "0.00"], ["1", "3"])
    assert (name[:3], name[4:]) == (["name", "VARCHAR", "33.33"], ["a", "c"])
    assert near(int(id_[3]), 3) and near(int(name[3]), 2)
