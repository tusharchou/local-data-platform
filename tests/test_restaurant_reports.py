"""The parts of the bi layer of the restaurant example that need no dbt.

They are the two report files, the stub of Slack, the environment that the walkthrough sets while it sends, what the
layer says without dbt, the work folder, and the ``demo-bi`` target of the Makefile. ``tests/test_restaurant_bi.py``
runs the whole layer with dbt and checks the figures that it makes.
"""

import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from local_data_platform.exceptions import EngineNotFound
from local_data_platform.report import spec
from tests.support import load_example_module

REPO = Path(__file__).resolve().parents[1]
EXAMPLE = REPO / "examples" / "restaurant"
run = load_example_module("restaurant_run_reports", EXAMPLE / "run.py")
stub = run.webhook_stub
NAMES = ("daily_sales", "weekly_review")
METRICS = ("orders", "revenue", "avg_ticket")


def read(name: str):
    report, problems = spec.read_report(EXAMPLE / "reports" / f"{name}.json")
    assert problems == [], problems
    return report


def post(url: str, data: bytes, content_type: str = "application/json") -> tuple[int, bytes, str]:
    """POST to a stub, with no proxy, whatever the environment says."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=data, headers={"Content-Type": content_type})
    with opener.open(request, timeout=10) as reply:
        return reply.status, reply.read(), reply.headers["Content-Type"]


# --------------------------------------------------------------------------- the report files


@pytest.mark.parametrize("name", NAMES)
def test_a_report_file_is_valid_and_named_for_its_file(name):
    report = read(name)

    assert report.identifier == name and report.who == "restaurant operations" and report.title
    assert report.tables.config == ("../config",) and report.tables.allow == ("gold.*",)


def test_the_tiles_name_the_metrics_of_the_example_by_day_in_one_report_and_by_week_in_the_other():
    defined = {metric["name"] for metric in json.loads((EXAMPLE / "config" / "metrics.json").read_text())["metrics"]}
    found = {}
    for name in NAMES:
        found[name] = [(block.metric, block.grain, block.title) for block in read(name).blocks if block.type == "kpi"]

    assert set(METRICS) <= defined
    assert found["daily_sales"] == [("orders", "day", "Orders"), ("revenue", "day", "Revenue"),
                                    ("avg_ticket", "day", "Average ticket")]
    assert found["weekly_review"] == [("orders", "week", "Orders"), ("revenue", "week", "Revenue"),
                                      ("avg_ticket", "week", "Average ticket")]
    assert all(block.query is None for name in NAMES for block in read(name).blocks if block.type == "kpi")


def test_between_them_the_reports_show_every_kind_of_block():
    kinds = {block.type for name in NAMES for block in read(name).blocks}

    assert kinds == {"kpi", "bar", "line", "table", "text"}


def test_each_report_reads_only_gold_tables_that_the_dbt_project_publishes():
    published = {path.stem for path in (EXAMPLE / "dbt" / "models" / "gold").glob("*.sql")}
    for name in NAMES:
        read_from = {table for query in read(name).queries
                     for table in re.findall(r"\b(?:FROM|JOIN)\s+([a-z_]+)", query.sql, re.IGNORECASE)}

        assert read_from and read_from <= published, (name, read_from)


def test_the_daily_report_reads_the_last_day_of_its_window_and_the_weekly_review_all_of_it():
    daily = [query.sql for query in read("daily_sales").queries]
    weekly = {query.name: query.sql for query in read("weekly_review").queries}

    assert all("$window_end" in sql and "$window_start" not in sql for sql in daily)
    assert "$window_start" in weekly["leader"] and "$window_end" in weekly["leader"]
    assert "$window_start" in weekly["best_sellers"]


def test_the_delivery_names_an_environment_variable_and_never_an_address():
    for name in NAMES:
        report = read(name)
        text = (EXAMPLE / "reports" / f"{name}.json").read_text()

        assert [(item.name, item.type, item.options) for item in report.delivery] == [
            ("slack", "slack", {"webhook_env": run.SLACK_ENV})]
        assert not re.search(r"https?:|hooks\.slack\.com|127\.0\.0\.1", text)


def test_the_reports_warn_when_a_table_is_stale_and_write_to_the_events_file_of_the_work_folder():
    for name in NAMES:
        report = read(name)

        assert (report.freshness.max_age_hours, report.freshness.on_stale) == (26, "warn")
        assert report.observability == {"sinks": [{"type": "jsonl", "path": run.EVENTS_PATH}]}
    assert run.EVENTS_PATH == "../.ldp/events.jsonl"


# --------------------------------------------------------------------------- the stub of Slack


def test_the_stub_listens_on_loopback_only_and_answers_ok_to_every_post():
    with stub.WebhookStub() as server:
        port = server._server.server_address[1]
        status, body, kind = post(server.url, json.dumps({"text": "hello"}).encode())
        text_status, text_body, _ = post(f"http://127.0.0.1:{port}/another/path", b"not json", "text/plain")

        assert server._server.server_address[0] == "127.0.0.1" and port > 0
        assert server.url == f"http://127.0.0.1:{port}{stub.PATH}"
        assert (status, body, kind.split(";")[0]) == (200, b"ok", "text/plain")
        assert (text_status, text_body) == (200, b"ok")
        assert [(item.path, item.body) for item in server.posts] == [
            (stub.PATH, {"text": "hello"}), ("/another/path", "not json")]
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=2)


def test_the_stub_tells_a_function_about_each_post_as_it_arrives():
    seen = []
    with stub.WebhookStub(on_post=seen.append) as server:
        post(server.url, b'{"n": 1}')
        post(server.url, b'{"n": 2}')

    assert [item.body for item in seen] == [{"n": 1}, {"n": 2}] == [item.body for item in server.posts]


def test_describe_says_what_a_post_holds():
    message = {"text": "t", "blocks": [
        {"type": "header", "text": {"type": "plain_text", "text": "Daily sales"}},
        {"type": "context", "elements": [{"type": "mrkdwn", "text": "Window 2026-07-31"}]},
        {"type": "section", "fields": [{"type": "mrkdwn", "text": "*Orders*\n3"},
                                       {"type": "mrkdwn", "text": "*Revenue*\n10"}]},
        {"type": "divider"}]}
    report = {"ldp_report": 1, "report": {"identifier": "daily_sales"},
              "window": {"start": "2026-07-31T00:00:00Z", "end": "2026-08-01T00:00:00Z"}, "blocks": [{}, {}]}

    assert stub.describe(stub.Post("/x", message)) == [
        "a Slack message of 4 blocks", "header: Daily sales", "context: Window 2026-07-31",
        "section: *Orders* 3 | *Revenue* 10", "divider"]
    assert stub.describe(stub.Post("/x", report)) == [
        "the JSON of the report daily_sales, window 2026-07-31T00:00:00Z to 2026-08-01T00:00:00Z, 2 blocks"]
    assert stub.describe(stub.Post("/x", "plain  text\nwith lines")) == ["plain text with lines"]
    assert stub.describe(stub.Post("/x", [1, 2])) == ["[1, 2]"]
    long = stub.describe(stub.Post("/x", "w" * 500))[0]
    assert len(long) == stub.WIDTH and long.endswith("...")
    exact = "x" * stub.WIDTH
    assert stub.describe(stub.Post("/x", exact)) == [exact], "a line that fits is shown whole"


def _default_sigint():
    signal.signal(signal.SIGINT, signal.SIG_DFL)  # a job that a script starts in the background has it ignored


@pytest.mark.skipif(sys.platform == "win32", reason="the test stops the program with SIGINT, as Ctrl-C does")
def test_the_program_prints_its_address_and_each_post_and_stops_with_ctrl_c():
    process = subprocess.Popen([sys.executable, "-u", str(EXAMPLE / "webhook_stub.py"), "--port", "0"],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, preexec_fn=_default_sigint)
    try:
        listening = process.stdout.readline().strip()
        export = process.stdout.readline().strip()
        found = re.fullmatch(r"listening on (http://127\.0\.0\.1:\d+/services/\S+)", listening)
        assert found and export == f"export LDP_SLACK_WEBHOOK={found.group(1)}"
        message = {"blocks": [{"type": "header", "text": {"type": "plain_text", "text": "Hello"}}]}
        assert post(found.group(1), json.dumps(message).encode())[:2] == (200, b"ok")
        shown = [process.stdout.readline().rstrip() for _ in range(3)]
        process.send_signal(signal.SIGINT)
        rest, errors = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()

    assert shown == [f"post to {stub.PATH}", "  a Slack message of 1 blocks", "  header: Hello"]
    assert process.returncode == 0 and rest.strip() == "stopped" and errors == ""


@pytest.mark.skipif(sys.platform == "win32", reason="the test stops the program with SIGTERM")
def test_the_program_puts_its_address_in_a_file_that_its_output_goes_to_without_python_dash_u(tmp_path):
    # The reporting guide starts the stub in the background with its output in a file, and Python holds a block of text
    # back from a file until the program flushes it. The two lines have to be flushed by the program, so that the
    # address is in the file at once, and not by python -u, which the runner of the docs happens to give every block.
    log = tmp_path / "stub.log"
    environment = {name: value for name, value in os.environ.items() if name != "PYTHONUNBUFFERED"}
    with open(log, "w") as out:
        process = subprocess.Popen([sys.executable, str(EXAMPLE / "webhook_stub.py"), "--port", "0"], stdout=out,
                                   stderr=subprocess.STDOUT, env=environment, preexec_fn=_default_sigint)
    try:
        deadline = time.monotonic() + 30
        while len(log.read_text().splitlines()) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        lines = log.read_text().splitlines()
    finally:
        process.terminate()
        process.wait(timeout=30)

    found = re.fullmatch(r"listening on (http://127\.0\.0\.1:\d+/services/\S+)", lines[0]) if lines else None
    assert found and lines[1:] == [f"export LDP_SLACK_WEBHOOK={found.group(1)}"]


def test_the_default_port_is_the_one_that_the_docstring_gives():
    assert stub.DEFAULT_PORT == 8787 and f"127.0.0.1:{stub.DEFAULT_PORT}/" in stub.__doc__


def test_the_program_says_when_its_port_is_taken(capsys):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        status = stub.main(["--port", str(taken.getsockname()[1])])

    out = capsys.readouterr().out
    assert status == 1 and out.startswith("error: cannot listen on 127.0.0.1:")


# --------------------------------------------------------------------------- what the walkthrough prints


def test_a_paragraph_wraps_at_the_width_with_the_indent_and_keeps_a_long_word_or_path_whole(capsys):
    long_word = "p" * (run.PARAGRAPH_WIDTH + 30)
    hyphenated = "-".join(["segment"] * 20)
    text = " ".join(["alpha"] * 40 + [long_word] + ["beta"] * 40 + [hyphenated, "omega"])

    run.Narrator().paragraph(text)

    lines = capsys.readouterr().out.splitlines()
    assert all(line.startswith("   ") and not line.startswith("    ") for line in lines)
    assert all(len(line) <= run.PARAGRAPH_WIDTH for line in lines if long_word not in line and hyphenated not in line)
    assert len(lines) > 3 and " ".join(" ".join(lines).split()) == text
    assert [line.strip() for line in lines if long_word in line] == [long_word]
    assert hyphenated in [part for line in lines for part in line.split()]


def test_a_quiet_narrator_prints_no_paragraph(capsys):
    run.Narrator(quiet=True).paragraph("nothing at all")

    assert capsys.readouterr().out == ""


def test_ldp_trims_a_long_output_to_its_first_and_last_lines_and_returns_all_of_it(capsys):
    _, whole = run.ldp(run.Narrator(), "schema", "--kind", "Report")
    printed_whole = capsys.readouterr().out.splitlines()
    lines = whole.splitlines()
    count = len(lines)

    status, text = run.ldp(run.Narrator(), "schema", "--kind", "Report", trim=(2, 1))
    trimmed = capsys.readouterr().out.splitlines()

    assert status == 0 and text == whole and count > 20
    assert printed_whole[1:] == [f"     {line}" for line in lines]
    assert trimmed == [printed_whole[0], f"     {lines[0]}", f"     {lines[1]}", f"     ... {count - 3} more lines",
                       f"     {lines[-1]}"]


def test_ldp_trims_only_when_that_leaves_out_at_least_two_lines(capsys):
    _, whole = run.ldp(run.Narrator(), "schema", "--kind", "Report")
    count = len(whole.splitlines())
    printed_whole = capsys.readouterr().out.splitlines()

    run.ldp(run.Narrator(), "schema", "--kind", "Report", trim=(count - 2, 1))
    one_left_out = capsys.readouterr().out.splitlines()
    run.ldp(run.Narrator(), "schema", "--kind", "Report", trim=(count - 3, 1))
    two_left_out = capsys.readouterr().out.splitlines()

    assert one_left_out == printed_whole, "one line would be replaced by a line that says one line is left out"
    assert two_left_out[-2] == "     ... 2 more lines" and len(two_left_out) == len(printed_whole) - 1


# --------------------------------------------------------------------------- the environment of the send


@pytest.mark.parametrize("upper, lower, expected", [
    (None, None, "127.0.0.1"), ("corp.example", None, "corp.example,127.0.0.1"),
    (None, "lower.example", "lower.example,127.0.0.1"), ("upper.example", "lower.example", "upper.example,127.0.0.1")])
def test_pointed_at_sets_the_webhook_keeps_loopback_off_the_proxy_and_puts_everything_back(
        monkeypatch, upper, lower, expected):
    for name, value in (("NO_PROXY", upper), ("no_proxy", lower), (run.SLACK_ENV, "https://hooks.slack.com/real")):
        monkeypatch.delenv(name, raising=False)
        if value is not None:
            monkeypatch.setenv(name, value)
    before = {name: os.environ.get(name) for name in (run.SLACK_ENV, "NO_PROXY", "no_proxy")}

    with run.pointed_at("http://127.0.0.1:9/stub"):
        assert os.environ[run.SLACK_ENV] == "http://127.0.0.1:9/stub"
        assert os.environ["NO_PROXY"] == os.environ["no_proxy"] == expected

    assert {name: os.environ.get(name) for name in before} == before


def test_pointed_at_puts_the_variables_back_when_the_block_fails_and_removes_what_was_not_there(monkeypatch):
    for name in (run.SLACK_ENV, "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(RuntimeError, match="stop"):
        with run.pointed_at("http://127.0.0.1:9/stub"):
            raise RuntimeError("stop")

    assert [name for name in (run.SLACK_ENV, "NO_PROXY", "no_proxy") if name in os.environ] == []


# --------------------------------------------------------------------------- the layer


def test_without_dbt_the_layer_says_so_and_exits_with_1_and_leaves_the_folder_alone(tmp_path, monkeypatch, capsys):
    from local_data_platform.dbt_layer import project

    def missing():
        raise EngineNotFound("dbt is not installed")

    monkeypatch.setattr(project, "find_dbt", missing)

    status = run.main(["--workdir", str(tmp_path / "work"), "--layer", "bi"])

    captured = capsys.readouterr()
    assert status == 1 and captured.out == ""
    assert captured.err.strip() == ("error: The bi layer of the restaurant example needs the dbt extra. "
                                    'Install with: pip install "local-data-platform[dbt]"')
    assert not (tmp_path / "work").exists()


def test_the_layers_are_in_order_and_the_bi_layer_runs_no_other_layer_first(capsys):
    assert run.LAYERS == ("warehouse", "orchestration", "gold", "monitoring", "bi", "insights")
    assert run.LAYER_NEEDS["bi"] == ()
    with pytest.raises(SystemExit):
        run.main(["--help"])
    assert "bi" in capsys.readouterr().out


def test_the_reports_are_copied_into_the_work_folder_and_cleared_with_the_site_on_the_next_run(tmp_path):
    work = run.prepare_workdir(tmp_path / "work")
    for name in NAMES:
        assert (work / "reports" / f"{name}.json").read_bytes() == (EXAMPLE / "reports" / f"{name}.json").read_bytes()
    (work / "reports" / "daily_sales.json").write_text("{}")
    (work / "site").mkdir()
    (work / "site" / "index.html").write_text("old")

    again = run.prepare_workdir(work)

    original = (EXAMPLE / "reports" / "daily_sales.json").read_bytes()
    assert (again / "reports" / "daily_sales.json").read_bytes() == original
    assert not (again / "site").exists()
    assert {"reports", "site"} <= set(run.WORKDIR_FOLDERS)


def test_the_windows_of_the_walkthrough_are_the_ones_that_the_reports_and_the_docs_say():
    assert (run.SEND_WINDOW, run.SITE_WINDOW, run.WEEK_WINDOW) == (
        "2026-07-31/2026-08-01", "2026-07-27/2026-08-01", "2026-07-20/2026-07-27")
    readme = (EXAMPLE / "README.md").read_text()
    roadmap = (REPO / "docs" / "roadmap.md").read_text()
    for window in (run.SEND_WINDOW, run.SITE_WINDOW, run.WEEK_WINDOW):
        assert window in readme or window in roadmap


# --------------------------------------------------------------------------- the Makefile and the docs


def test_the_makefile_has_the_demo_bi_target_and_demo_all_skips_it_without_dbt():
    makefile = (REPO / "Makefile").read_text()
    demo_all = makefile.split("\ndemo-all:", 1)[1].split("\n\n", 1)[0]

    assert any(re.search(r'echo "  demo-bi +Run the restaurant example\'s bi layer', line)
               for line in makefile.splitlines())
    assert "demo-bi" in makefile.split(".PHONY:", 1)[1].split("\n\n", 1)[0]
    assert "demo-bi: $(DEMO_CONFIG)" in makefile
    assert "--layer bi" in makefile.split("\ndemo-bi:", 1)[1].split("\n\n", 1)[0]
    assert "$(MAKE) demo-bi" in demo_all and 'import dbt.cli.main, dbt.adapters.duckdb"' in demo_all
    assert "--> Skipping demo-bi: the dbt extra is not installed. Install it: $(DBT_HINT)" in demo_all
    assert 'DBT_HINT := pip install "local-data-platform[dbt]"' in makefile
    assert "demo-bi when dbt is installed" in makefile


def test_the_prd_and_the_readme_of_the_example_describe_the_bi_layer():
    prd = (EXAMPLE / "PRD.md").read_text()
    readme = (EXAMPLE / "README.md").read_text()
    row = next(line for line in prd.splitlines() if line.startswith("| 0.1.6 Business Intelligence Reporting"))

    assert "| `bi` | Delivered." in row and "Slack reports, dashboards |" in row
    assert "#97" in prd
    assert "\n## The bi layer\n" in readme and "--layer bi" in readme and "make demo-bi" in readme
    assert "[after that](#the-bi-layer)" in readme and "[the last one](#the-insights-layer)" in readme
    assert "The reports keep the default time zone, UTC." in readme and '"timezone": "Asia/Kolkata"' in readme
    for path in ("reports/", "webhook_stub.py"):
        assert f"| `{path}` |" in readme
