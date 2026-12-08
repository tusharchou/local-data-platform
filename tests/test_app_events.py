"""The restaurant example's app events: the generator, the daily files, and the config that loads them.

The events are what the app sends while guests order, as JSON Lines. ``generate.py`` writes a file for each day of the
first week of August, the way a collector delivers them, and ``examples/restaurant/events/app_events.json`` loads one
file a day, each as a window, into a raw Iceberg table that is partitioned by the day of the event. The tests pin the
numbers of the seed that the example uses, and work out the rest again in plain Python from the events, so that they
never compare the pipeline with itself. Nothing here needs dbt or the Excel reader.
"""

import datetime as dt
import json
import re
import shutil
from collections import Counter, defaultdict
from pathlib import Path

import pytest
from pyiceberg.expressions import And, GreaterThanOrEqual, LessThan

from local_data_platform import Config
from local_data_platform.cli import main
from local_data_platform.etl import run_config
from local_data_platform.exceptions import DataQualityError
from local_data_platform.pipeline.builders import iceberg_from_config
from local_data_platform.spec import plan
from tests.support import load_example_module

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "restaurant"
generate = load_example_module("restaurant_generate_events", EXAMPLE / "generate.py")

DAYS = [day.isoformat() for day in generate.EVENT_DAYS]
OPTIONAL = ("restaurant_id", "menu_item_id", "quantity", "order_id", "total_amount", "message_id")
FIELDS = {"app_open": set(), "menu_view": {"restaurant_id"},
          "add_to_cart": {"restaurant_id", "menu_item_id", "quantity"}, "checkout_start": {"restaurant_id"},
          "order_placed": {"restaurant_id", "order_id", "total_amount"}, "message_received": {"message_id"},
          "message_replied": {"message_id"}}
"""The optional keys that each kind of event carries."""


@pytest.fixture(scope="module")
def dataset():
    return generate.generate()


@pytest.fixture(scope="module")
def events(dataset):
    return dataset.app_events()


@pytest.fixture
def work(tmp_path, dataset):
    """A work folder with the events config and the seven files that the collector delivered."""
    shutil.copytree(EXAMPLE / "events", tmp_path / "events")
    generate.write_event_days(tmp_path / "landing" / "events", dataset)
    return tmp_path


def window(day: str) -> str:
    start = dt.date.fromisoformat(day)
    return f"{start}/{start + dt.timedelta(days=1)}"


def load(work: Path, *days: str) -> list:
    """Run the config for the window of each day, and return the results."""
    return [run_config(work / "events" / "app_events.json", window=window(day)) for day in days]


def table(work: Path):
    return iceberg_from_config(Config.from_json(work / "events" / "app_events.json"), "target")


def landed(work: Path, day: str) -> Path:
    return work / "landing" / "events" / f"events_{day}.jsonl"


def file_events(work: Path, day: str) -> list[dict]:
    return [json.loads(line) for line in landed(work, day).read_text().splitlines()]


def rewrite(work: Path, day: str, rows: list[dict]) -> None:
    landed(work, day).write_text("".join(json.dumps(row) + "\n" for row in rows))


def first_copies(events: list[dict]) -> dict[str, dict]:
    """The events by id, each as the collector first got it."""
    first: dict[str, dict] = {}
    for event in events:
        first.setdefault(event["event_id"], event)
    return first


def sessions(events: list[dict], gap: dt.timedelta = dt.timedelta(minutes=30)) -> list[list[dict]]:
    """The funnel events of each guest, split where two are more than ``gap`` apart. A repeated event counts once."""
    by_guest = defaultdict(list)
    for event in first_copies(events).values():
        if event["event_type"] in generate.FUNNEL:
            by_guest[event["user_id"]].append(event)
    found: list[list[dict]] = []
    for guest_events in by_guest.values():
        guest_events.sort(key=lambda event: (event["event_ts"], generate.FUNNEL.index(event["event_type"])))
        found.append([guest_events[0]])
        for before, after in zip(guest_events, guest_events[1:]):
            if after["event_ts"] - before["event_ts"] > gap:
                found.append([])
            found[-1].append(after)
    return found


def received_on(events: list[dict], days: list[str]) -> list[dict]:
    return [event for event in events if event["received_at"].date().isoformat() in days]


# --------------------------------------------------------------------------- the generated events


def test_the_events_are_deterministic_and_the_seed_matters(events):
    assert generate.generate().app_events() == events
    assert generate.generate(8).app_events() != events


def test_the_week_has_1179_events_of_1155_ids_in_seven_files(events):
    assert len(events) == 1179 and len({event["event_id"] for event in events}) == 1155
    assert Counter(event["event_type"] for event in events) == {
        "message_received": 422, "app_open": 220, "add_to_cart": 187, "message_replied": 138, "menu_view": 135,
        "checkout_start": 46, "order_placed": 31}
    assert [len(received_on(events, [day])) for day in DAYS] == [140, 157, 182, 179, 181, 167, 173]


def test_every_event_has_every_key_and_reached_the_collector_after_it_happened(dataset, events):
    customers = {customer["customer_id"] for customer in dataset.customers}
    platform_of = defaultdict(set)
    for event in events:
        platform_of[event["user_id"]].add(event["platform"])

    assert all(set(event) == set(generate.EVENT_COLUMNS) for event in events)
    assert all(event["received_at"] > event["event_ts"] for event in events)
    assert all(event["event_ts"].microsecond % 1000 == 0 and event["received_at"].microsecond % 1000 == 0
               for event in events), "a client sends whole milliseconds"
    assert [(event["received_at"], event["event_id"]) for event in events] == sorted(
        (event["received_at"], event["event_id"]) for event in events), "oldest first, as the collector got them"
    assert {event["received_at"].date().isoformat() for event in events} == set(DAYS)
    assert set(platform_of) <= customers and all(len(platforms) == 1 for platforms in platform_of.values())
    assert {platform for platforms in platform_of.values() for platform in platforms} == {"ios", "android"}


def test_each_kind_of_event_carries_the_keys_it_needs_and_leaves_the_others_out(dataset, events):
    restaurant_of = {item["menu_item_id"]: item["restaurant_id"] for item in dataset.menu_items}

    for event in events:
        assert {key for key in OPTIONAL if event[key] is not None} == FIELDS[event["event_type"]], event
    carts = [event for event in events if event["event_type"] == "add_to_cart"]
    assert all(restaurant_of[cart["menu_item_id"]] == cart["restaurant_id"] and 1 <= cart["quantity"] <= 3
               for cart in carts)


def test_every_order_of_the_week_was_placed_in_the_app_with_its_time_its_guest_and_its_total(dataset, events):
    placed = defaultdict(list)
    for event in events:
        if event["event_type"] == "order_placed":
            placed[event["order_id"]].append(event)

    orders = dataset.week_orders()
    assert len(orders) == 30 and set(placed) == {order["order_id"] for order in orders}
    for order in orders:
        event = placed[order["order_id"]][0]
        assert (event["event_ts"], event["user_id"], event["restaurant_id"], event["total_amount"]) == (
            order["order_ts"], order["customer_id"], order["restaurant_id"], float(order["total_amount"]))


def test_an_order_is_a_session_of_a_menu_its_dishes_and_a_checkout_and_only_the_last_day_lacks_events(dataset, events):
    lines_of = defaultdict(list)
    for line in dataset.order_lines:
        lines_of[line["order_id"]].append(line)
    ended_by = {session[-1]["order_id"]: session for session in sessions(events)
                if session[-1]["event_type"] == "order_placed"}

    broken = []
    for order in dataset.week_orders():
        session, lines = ended_by[order["order_id"]], lines_of[order["order_id"]]
        steps = ["app_open", "menu_view"] + ["add_to_cart"] * len(lines) + ["checkout_start", "order_placed"]
        carts = [(event["menu_item_id"], event["quantity"]) for event in session
                 if event["event_type"] == "add_to_cart"]
        if [event["event_type"] for event in session] != steps or carts != [
                (line["menu_item_id"], line["quantity"]) for line in lines]:
            broken.append(order["order_ts"].date().isoformat())
    # An event of 7 August that reaches the collector on the 8th has no file, so two sessions of that day lack one.
    assert broken == ["2026-08-07", "2026-08-07"]


def test_a_gap_of_30_minutes_splits_the_events_of_a_guest_into_sessions_and_the_funnel_narrows(events):
    found = sessions(events)

    assert len(found) == 216
    steps = [[generate.FUNNEL.index(event["event_type"]) for event in session] for session in found]
    assert all(step == sorted(step) for step in steps), "a session goes down the funnel and never back"
    assert [sum(1 for step in steps if max(step) >= reached) for reached in range(5)] == [216, 133, 80, 45, 30]
    assert max(session[-1]["event_ts"] - session[0]["event_ts"] for session in found) < dt.timedelta(minutes=6)
    without_open = [session[0]["event_ts"].date().isoformat() for session in found
                    if session[0]["event_type"] != "app_open"]
    assert without_open == ["2026-08-07", "2026-08-07"]
    opens = defaultdict(list)
    for event in first_copies(events).values():
        if event["event_type"] == "app_open":
            opens[(event["user_id"], event["event_ts"].date())].append(event["event_ts"])
    gaps = [after - before for times in opens.values() for before, after in zip(sorted(times), sorted(times)[1:])]
    assert gaps and min(gaps) >= generate.SESSION_GAP


@pytest.mark.parametrize("seed", [1, 4, 9])
def test_a_browsing_session_that_would_start_within_45_minutes_of_another_one_is_left_out(seed):
    """These seeds have no two order sessions of a guest close together, and the guard refuses a browsing session."""
    opens = defaultdict(list)
    for event in first_copies(generate.generate(seed).app_events()).values():
        if event["event_type"] == "app_open":
            opens[(event["user_id"], event["event_ts"].date())].append(event["event_ts"])

    gaps = [after - before for times in opens.values() for before, after in zip(sorted(times), sorted(times)[1:])]

    assert gaps and min(gaps) >= generate.SESSION_GAP


def test_24_events_arrive_twice_with_the_same_id_and_otherwise_the_same(events):
    copies = defaultdict(list)
    for event in events:
        copies[event["event_id"]].append(event)
    repeated = [pair for pair in copies.values() if len(pair) > 1]

    assert len(repeated) == 24 and all(len(pair) == 2 for pair in repeated)
    for first, second in repeated:
        assert {**first, "received_at": None} == {**second, "received_at": None}
    delays = sorted(second["received_at"] - first["received_at"] for first, second in repeated)
    assert delays[0] > dt.timedelta(seconds=1)
    retried = [delay for delay in delays if delay <= dt.timedelta(seconds=30)]
    assert len(retried) == 21, "the app sent it again a few seconds later"
    assert [round(delay.total_seconds() / 3600) for delay in delays[len(retried):]] == [13, 19, 21], (
        "and three were sent again many hours later")


def test_37_events_reach_the_collector_after_midnight_and_are_in_the_file_of_the_next_day(events):
    late = [event for event in events if event["received_at"].date() > event["event_ts"].date()]

    assert len(late) == 37
    assert {(event["received_at"].date() - event["event_ts"].date()).days for event in late} == {1}
    assert {event["received_at"].hour for event in late} == set(range(1, 9)), "from 01:00 to 09:00, all of it"
    assert sorted(Counter(event["event_ts"].date().isoformat() for event in late).items()) == [
        ("2026-08-01", 7), ("2026-08-02", 7), ("2026-08-03", 5), ("2026-08-04", 6), ("2026-08-05", 4),
        ("2026-08-06", 8)], "and none of 7 August, which would reach the collector after the last file"


def test_a_message_goes_to_a_guest_and_a_third_of_them_answer_sometimes_a_day_later(events):
    once = first_copies(events)
    received = {event["message_id"]: event for event in once.values() if event["event_type"] == "message_received"}
    replies = [event for event in once.values() if event["event_type"] == "message_replied"]
    answered = [reply for reply in replies if reply["message_id"] in received]

    assert len(received) == 413 and len(replies) == 136
    assert len(answered) == 135, "the received event of one reply was sent on 7 August and never arrived"
    assert all(reply["user_id"] == received[reply["message_id"]]["user_id"] for reply in answered)
    assert all(reply["event_ts"] > received[reply["message_id"]]["event_ts"] for reply in answered)
    assert len({reply["message_id"] for reply in replies}) == 136, "a message is answered once"
    sent_on = {reply["message_id"]: received[reply["message_id"]]["event_ts"].date() for reply in answered}
    assert sum(1 for reply in answered if reply["event_ts"].date() > sent_on[reply["message_id"]]) == 14


# --------------------------------------------------------------------------- the files


def test_a_file_is_the_events_that_arrived_on_its_day_as_json_lines_with_the_keys_they_have(tmp_path, dataset, events):
    path = generate.write_events(tmp_path, dataset, "2026-08-02")

    text = path.read_text()
    rows = [json.loads(line) for line in text.splitlines()]
    arrived = received_on(events, ["2026-08-02"])
    assert path.name == "events_2026-08-02.jsonl" and text.endswith("\n") and "\n\n" not in text
    assert [row["event_id"] for row in rows] == [event["event_id"] for event in arrived]
    assert [set(row) for row in rows] == [{key for key in generate.EVENT_COLUMNS if event[key] is not None}
                                          for event in arrived]
    assert all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", row[key]) for row in rows
               for key in ("event_ts", "received_at"))
    assert text.splitlines()[0] == (
        '{"event_id": "E0801-0143", "event_ts": "2026-08-02T00:26:30.783Z", '
        '"received_at": "2026-08-02T00:26:31.396Z", "event_type": "message_replied", "user_id": "C0113", '
        '"platform": "ios", "message_id": "MSG0801041"}'), "a reply to a message of the evening, on the next day"
    order, *resent = [line for line in text.splitlines() if '"order_id": "O000857"' in line]
    assert len(resent) == 1, "the app sent this one twice"
    assert order == (
        '{"event_id": "E0802-0046", "event_ts": "2026-08-02T13:22:11.000Z", '
        '"received_at": "2026-08-02T13:22:11.866Z", "event_type": "order_placed", "user_id": "C0100", '
        '"platform": "android", "restaurant_id": "R05", "order_id": "O000857", "total_amount": 260.0}')
    assert isinstance(json.loads(order)["total_amount"], float)
    assert any(isinstance(row.get("quantity"), int) for row in rows)


def test_the_seven_files_hold_every_event_once_for_each_time_it_arrived(tmp_path, dataset, events):
    written = generate.write_event_days(tmp_path, dataset)

    assert [path.name for path in written] == [f"events_{day}.jsonl" for day in DAYS]
    assert sum(len(path.read_text().splitlines()) for path in written) == len(events) == 1179


@pytest.mark.parametrize("day", ["batch1", "2026-07-31", "2026-08-08", dt.date(2026, 8, 8), ""])
def test_a_day_without_a_file_is_refused(tmp_path, dataset, day):
    with pytest.raises(ValueError, match="unknown events day .*; the days are .*2026-08-01.*2026-08-07"):
        generate.write_events(tmp_path, dataset, day)

    assert list(tmp_path.iterdir()) == []


def test_the_generator_cli_writes_the_events_with_the_flag(tmp_path, capsys):
    assert generate.main(["--events", "--out", str(tmp_path), "--seed", "7"]) == 0

    assert sorted(path.name for path in tmp_path.iterdir()) == [f"events_{day}.jsonl" for day in DAYS]
    assert "Wrote 7 files" in capsys.readouterr().out


# --------------------------------------------------------------------------- the config and the load


def test_the_config_is_valid_takes_the_jsonl_route_and_runs_every_day(work):
    result = plan(work / "events" / "app_events.json", window=window("2026-08-01"))

    assert result["valid"] and result["errors"] == []
    assert (result["route"], result["pipeline"]) == ("JSONL -> ICEBERG", "JSONLToIceberg")
    assert (result["target"], result["write_mode"], result["checks"]) == ("raw.app_events", "append", 7)
    assert (result["schedule"], result["window_size"]) == ("@daily", "day")
    assert result["source_path"].endswith("landing/events/events_2026-08-01.jsonl")


def test_three_days_are_three_windows_and_a_replayed_day_is_skipped_even_if_its_file_changed(work, events):
    first = load(work, *DAYS[:3])

    assert [result.status for result in first] == ["published"] * 3
    assert [result.rows_written for result in first] == [140, 157, 182]
    assert table(work).row_count() == 479
    with landed(work, DAYS[1]).open("a") as handle:
        handle.write(json.dumps({**file_events(work, DAYS[1])[0], "event_id": "E-new"}) + "\n")

    [again] = load(work, DAYS[1])

    assert (again.status, again.rows_read) == ("skipped_duplicate", 0)
    assert again.published_snapshot_id == first[1].published_snapshot_id
    assert table(work).row_count() == 479, "a file is loaded once, and an event that comes late goes in a later file"


def test_a_duplicate_event_is_kept_by_the_load_and_a_count_of_the_ids_finds_it(work, events):
    load(work, *DAYS[:3])

    ids = table(work).get().column("event_id").to_pylist()

    sent = Counter(event["event_id"] for event in received_on(events, DAYS[:3]))
    assert len(ids) == 479 and len(set(ids)) == 479 - 14
    assert Counter(ids) == sent


def test_the_table_is_partitioned_by_the_day_of_the_event_and_a_late_event_is_in_the_day_it_happened(work, events):
    load(work, *DAYS[:3])
    iceberg = table(work).table()

    assert [(field.name, str(field.transform)) for field in iceberg.spec().fields] == [("event_ts_day", "day")]
    arrived = received_on(events, DAYS[:3])
    pairs = {(event["received_at"].date(), event["event_ts"].date()) for event in arrived}
    assert len(pairs) == 5, "a file of a day holds the events of that day and of the day before"
    files = list(iceberg.scan().plan_files())
    epoch = dt.date(1970, 1, 1)
    assert len(files) == len(pairs), "one data file for each day of the events in each load"
    assert Counter(epoch + dt.timedelta(days=task.file.partition[0]) for task in files) == Counter(
        event_day for _, event_day in pairs)
    for day, expected in Counter(event_day for _, event_day in pairs).items():
        one_day = And(GreaterThanOrEqual("event_ts", f"{day}T00:00:00"),
                      LessThan("event_ts", f"{day + dt.timedelta(days=1)}T00:00:00"))
        planned = list(iceberg.scan(row_filter=one_day).plan_files())
        assert len(planned) == expected < len(files), f"a filter on {day} reads only the files of {day}"
        assert table(work).get(row_filter=one_day).num_rows == sum(
            1 for event in arrived if event["event_ts"].date() == day)


def test_the_rows_and_the_events_of_each_day_are_the_numbers_of_the_example_readme(work, events):
    load(work, *DAYS[:3])

    data = table(work).get()
    ids_of_day = defaultdict(list)
    for stamp, event_id in zip(data.column("event_ts").to_pylist(), data.column("event_id").to_pylist()):
        ids_of_day[stamp.date().isoformat()].append(event_id)

    assert {day: (len(ids), len(set(ids))) for day, ids in ids_of_day.items()} == {
        "2026-08-01": (147, 142), "2026-08-02": (157, 153), "2026-08-03": (175, 170)}
    in_the_next_file = received_on(events, [DAYS[1]])
    came_next_morning = [event for event in in_the_next_file if event["event_ts"].date().isoformat() == DAYS[0]]
    assert len(came_next_morning) == 7, "7 of the 147 rows of the first day are in the file of the second"


def test_a_run_writes_its_events_to_the_ledger_and_names_the_file_it_read(work):
    load(work, DAYS[0])

    ledger = work / "events" / ".ldp" / "events.jsonl"
    started = [event["payload"] for event in map(json.loads, ledger.read_text().splitlines())
               if event["type"] == "run.started"]

    assert [payload["source"] for payload in started] == [
        {"format": "JSONL", "name": landed(work, DAYS[0]).resolve().as_posix(), "namespace": "file"}]


def test_the_table_has_the_twelve_declared_columns_in_order_with_their_types(work):
    load(work, DAYS[0])

    schema = table(work).get().schema

    assert [(field.name, str(field.type)) for field in schema] == [
        ("event_id", "string"), ("event_ts", "timestamp[us]"), ("received_at", "timestamp[us]"),
        ("event_type", "string"), ("user_id", "string"), ("platform", "string"), ("restaurant_id", "string"),
        ("menu_item_id", "string"), ("quantity", "int64"), ("order_id", "string"), ("total_amount", "double"),
        ("message_id", "string")]


def test_a_day_with_no_messages_and_no_orders_keeps_the_columns_of_the_table(work):
    load(work, DAYS[0])
    before = table(work).get().schema
    rewrite(work, DAYS[1], [row for row in file_events(work, DAYS[1]) if row["event_type"] == "app_open"])

    [second] = load(work, DAYS[1])

    after = table(work).get()
    assert second.status == "published" and after.schema == before
    assert after.column("message_id").null_count >= second.rows_written


def test_a_new_property_becomes_a_new_column_and_the_rows_before_it_have_none(work):
    load(work, DAYS[0])
    rows = file_events(work, DAYS[1])
    rows[5]["coupon"] = "WELCOME10"
    rewrite(work, DAYS[1], rows)

    load(work, DAYS[1])

    data = table(work).get()
    assert data.column_names == [*(name for name in data.column_names if name != "coupon"), "coupon"]
    assert data.column("coupon").to_pylist().count("WELCOME10") == 1
    assert data.column("coupon").null_count == data.num_rows - 1


def without(key: str):
    """A change of the rows that takes ``key`` out of the fourth one."""
    return lambda rows: [{name: value for name, value in row.items() if name != key} if number == 3 else row
                         for number, row in enumerate(rows)]


FAULTS = {
    "a file that stops at noon": (lambda rows: [row for row in rows if row["event_ts"] < "2026-08-01T12:00:00"],
                                  "freshness(event_ts): newest event_ts"),
    "a platform that is not known": (lambda rows: [{**row, "platform": "windows"} if number == 3 else row
                                                   for number, row in enumerate(rows)],
                                     "accepted_values(platform): 1 of"),
    "a cart of nothing": (lambda rows: [{**row, "quantity": 0} if "quantity" in row else row for row in rows],
                          "range(quantity)"),
    "a total a cent below nothing": (lambda rows: [{**row, "total_amount": -0.01} if "total_amount" in row else row
                                                   for row in rows], "range(total_amount)"),
    "an event with no id": (without("event_id"), "(event_id=1)"),
    "an event with no time": (without("event_ts"), "(event_ts=1)"),
    "an event with no arrival time": (without("received_at"), "(received_at=1)"),
    "an event with no type": (without("event_type"), "(event_type=1)"),
    "an event with no guest": (without("user_id"), "(user_id=1)"),
    "an event with no platform": (without("platform"), "(platform=1)"),
    "an empty file": (lambda rows: [], "row_count: 0 rows, expected >= 1"),
}


@pytest.mark.parametrize("fault", list(FAULTS))
def test_a_bad_file_is_stopped_by_the_checks_and_the_day_loads_when_the_file_is_fixed(work, fault):
    good = file_events(work, DAYS[0])
    mutate, message = FAULTS[fault]
    rewrite(work, DAYS[0], mutate(good))

    with pytest.raises(DataQualityError) as error:
        load(work, DAYS[0])

    assert message in str(error.value) and not table(work).exists()
    rewrite(work, DAYS[0], good)
    [fixed] = load(work, DAYS[0])
    assert (fixed.status, fixed.rows_written) == ("published", 140)


def test_ldp_backfill_loads_the_days_and_a_file_that_lands_late_is_loaded_by_running_it_again(work, capsys):
    config = str(work / "events" / "app_events.json")
    held_back = landed(work, DAYS[1]).read_bytes()
    landed(work, DAYS[1]).unlink()

    assert main(["backfill", config, "--from", DAYS[0], "--to", DAYS[3]]) == 1
    assert "2 published, 0 skipped, 0 blocked, 1 failed" in capsys.readouterr().out
    assert table(work).row_count() == 140 + 182
    landed(work, DAYS[1]).write_bytes(held_back)

    assert main(["backfill", config, "--from", DAYS[0], "--to", DAYS[3]]) == 0
    assert "1 published, 2 skipped, 0 blocked, 0 failed" in capsys.readouterr().out
    assert table(work).row_count() == 140 + 157 + 182
    assert main(["backfill", config, "--from", DAYS[0], "--to", DAYS[3]]) == 0
    assert "0 published, 3 skipped, 0 blocked, 0 failed" in capsys.readouterr().out


def test_a_day_that_has_no_file_fails_and_names_it(work):
    with pytest.raises(FileNotFoundError, match="events_2026-08-08.jsonl"):
        load(work, "2026-08-08")
