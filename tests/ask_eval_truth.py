"""The answers of the ask evaluation set, worked out again in plain Python, with no SQL.

``examples/ask/eval/questions.jsonl`` holds the right rows of each question as ``expected``, and a reference SQL that
has to give them. Here the same rows are worked out from the lists that the generators of the example data make: the
rides of ``ldp demo`` with the upsert that it runs, the episodes and the frames of the two clean robot days, and the
orders, the lines and the reviews of the restaurant. A mistake in a reference SQL, or in an expected row, then shows as
a difference between two ways of getting the same number.

``TRUTH`` maps the id of each question that has an answer to a function that gives its rows, and ``FULL`` maps each
question that takes the first rows of a longer order to a function that gives all of them, so that a test can look for a
tie at the cut. A date is its ISO text, which is what a result holds.
"""

from __future__ import annotations

import collections
import datetime as dt
import functools
import math
from collections.abc import Callable
from pathlib import Path
from typing import Any

from local_data_platform.demo import generate_rides
from tests.support import load_example_module

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
CLEAN_BATCHES = (("b01", dt.date(2026, 9, 1)), ("b03", dt.date(2026, 9, 3)))
"""The two batches of the robot example that its pipeline promotes, with the seed and the six episodes for each robot
that ``generate_batch`` is called with below. The batch with the faulty clock is not one of them."""
Rows = list[list[Any]]


@functools.cache
def rides() -> list[dict[str, Any]]:
    """The rides of ``ldp demo``: a thousand, the first fifty of them dearer by 2.50, and ten more."""
    rows = generate_rides(1000, 42).to_pylist()
    for ride in rows[:50]:
        ride["fare"] = round(ride["fare"] + 2.5, 2)
    return rows + generate_rides(10, 43, start_id=1001).to_pylist()


@functools.cache
def robot_data() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The episodes and the frames of the batches that the example promotes, which are the clean ones."""
    generator = load_example_module("ask_eval_truth_robots", EXAMPLES / "robot_episodes" / "generate.py")
    episodes: list[dict[str, Any]] = []
    frames: list[dict[str, Any]] = []
    for batch_id, day in CLEAN_BATCHES:
        batch_episodes, batch_frames = generator.generate_batch(batch_id, day, seed=7, episodes_per_robot=6,
                                                                faulty=False)
        episodes += batch_episodes.to_pylist()
        frames += batch_frames.to_pylist()
    for episode in episodes:
        episode["duration_s"] = (episode["end_ts"] - episode["start_ts"]).total_seconds()
    return episodes, frames


@functools.cache
def restaurant():
    return load_example_module("ask_eval_truth_restaurant", EXAMPLES / "restaurant" / "generate.py").generate()


def _share(rows: list[dict[str, Any]], key: str) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for row in rows:
        groups[row[key]].append(row)
    return dict(sorted(groups.items()))


def _fare(group: list[dict[str, Any]]) -> float:
    return math.fsum(ride["fare"] for ride in group)


@functools.cache
def _episode_of() -> dict[str, dict[str, Any]]:
    return {episode["episode_id"]: episode for episode in robot_data()[0]}


def _frames_where(keep: Callable[[dict[str, Any], dict[str, Any]], bool]) -> list[dict[str, Any]]:
    episode_of = _episode_of()
    return [frame for frame in robot_data()[1] if keep(episode_of[frame["episode_id"]], frame)]


def _by_robot(measure: Callable[[list[dict[str, Any]]], Any]) -> Rows:
    return [[robot, measure(group)] for robot, group in _share(robot_data()[0], "robot_id").items()]


def _revenue_by(key: str) -> dict[str, list[float]]:
    """Revenue and orders by restaurant name (or by a field of the restaurant), from the orders."""
    shop = restaurant()
    place = {row["restaurant_id"]: row for row in shop.restaurants}
    totals: dict[str, list[float]] = collections.defaultdict(lambda: [0.0, 0])
    for order in shop.orders:
        entry = totals[place[order["restaurant_id"]][key]]
        entry[0] += order["total_amount"]
        entry[1] += 1
    return dict(sorted(totals.items()))


def _ratings() -> dict[str, list[int]]:
    shop = restaurant()
    name_of = {row["restaurant_id"]: row["name"] for row in shop.restaurants}
    stars: dict[str, list[int]] = collections.defaultdict(list)
    for review in shop.reviews:
        stars[name_of[review["restaurant_id"]]].append(review["rating"])
    return dict(sorted(stars.items()))


def _churn() -> list[tuple[dt.date, float, int]]:
    """For each month after the first, the share of last month's customers who did not order, and who ordered."""
    active: dict[tuple[int, int], set[str]] = collections.defaultdict(set)
    for order in restaurant().orders:
        active[(order["order_ts"].year, order["order_ts"].month)].add(order["customer_id"])
    months = sorted(active)
    return [(dt.date(*month, 1), len(active[before] - active[month]) / len(active[before]), len(active[month]))
            for before, month in zip(months, months[1:])]


def _menu_units() -> Rows:
    shop = restaurant()
    name_of = {item["menu_item_id"]: item["name"] for item in shop.menu_items}
    units: collections.Counter[str] = collections.Counter()
    for line in shop.order_lines:
        units[name_of[line["menu_item_id"]]] += line["quantity"]
    return sorted(([name, count] for name, count in units.items()), key=lambda row: -row[1])


def _longest_rides() -> Rows:
    ordered = sorted(rides(), key=lambda ride: (-ride["distance_km"], ride["ride_id"]))
    return [[ride["ride_id"], ride["distance_km"]] for ride in ordered]


def _cities_by_fares() -> Rows:
    return sorted(([city, _fare(group)] for city, group in _share(rides(), "city").items()), key=lambda row: -row[1])


def _operators() -> Rows:
    counts = collections.Counter(episode["operator"] for episode in robot_data()[0])
    return sorted(([name, count] for name, count in counts.items()), key=lambda row: -row[1])


def _longest_episodes() -> Rows:
    ordered = sorted(robot_data()[0], key=lambda episode: (-episode["duration_s"], episode["episode_id"]))
    return [[episode["episode_id"], episode["duration_s"]] for episode in ordered]


def _restaurants_by_revenue() -> Rows:
    return sorted(([name, total[0]] for name, total in _revenue_by("name").items()), key=lambda row: -row[1])


def _drop_rate() -> Rows:
    frames = robot_data()[1]
    return [[sum(frame["dropped"] for frame in frames) / len(frames)]]


def _episodes_with_drops() -> Rows:
    hit = {frame["episode_id"] for frame in robot_data()[1] if frame["dropped"]}
    durations = [episode["duration_s"] for episode in robot_data()[0] if episode["episode_id"] in hit]
    return [[math.fsum(durations) / len(durations)]]


def _rated_revenue() -> Rows:
    stars, totals = _ratings(), _revenue_by("name")
    return [[name, totals[name][0]] for name in sorted(totals) if sum(stars[name]) / len(stars[name]) > 3.5]


def _since(day: dt.date) -> int:
    return sum(1 for ride in rides() if ride["pickup_ts"].date() >= day)


def _episodes_on(day: dt.date) -> int:
    return sum(1 for episode in robot_data()[0] if episode["start_ts"].date() == day)


TRUTH: dict[str, Callable[[], Rows]] = {
    # simple aggregates
    "agg-rides-count": lambda: [[len(rides())]],
    "agg-rides-fare-total": lambda: [[_fare(rides())]],
    "agg-rides-fare-avg": lambda: [[_fare(rides()) / len(rides())]],
    "agg-rides-longest": lambda: [[max(ride["distance_km"] for ride in rides())]],
    "agg-robots-episodes": lambda: [[len(robot_data()[0])]],
    "agg-robots-frames": lambda: [[len(robot_data()[1])]],
    # filters
    "filter-rides-fare-over-40": lambda: [[sum(1 for ride in rides() if ride["fare"] > 40)]],
    "filter-rides-bkk-long": lambda: [[sum(1 for ride in rides() if ride["city"] == "BKK"
                                           and ride["distance_km"] > 20)]],
    "filter-rides-short": lambda: [[sum(1 for ride in rides() if ride["distance_km"] < 2)]],
    "filter-robots-failed": lambda: [[sum(1 for episode in robot_data()[0] if not episode["success"])]],
    "filter-robots-pour-water-ok": lambda: [[sum(1 for episode in robot_data()[0]
                                                 if episode["task"] == "pour_water" and episode["success"])]],
    "filter-robots-dropped-frames": lambda: [[sum(1 for frame in robot_data()[1] if frame["dropped"])]],
    "filter-restaurants-reviews": lambda: [[name] for name, stars in _ratings().items() if len(stars) > 15],
    # group by
    "group-rides-per-city": lambda: [[city, len(group)] for city, group in _share(rides(), "city").items()],
    "group-rides-avg-fare-city": lambda: [[city, _fare(group) / len(group)]
                                          for city, group in _share(rides(), "city").items()],
    "group-rides-per-day": lambda: [[day.isoformat(), count] for day, count in sorted(
        collections.Counter(ride["pickup_ts"].date() for ride in rides()).items())],
    "group-rides-busy-cities": lambda: [[city] for city, group in _share(rides(), "city").items()
                                        if len(group) > 250],
    "group-robots-ok-per-task": lambda: [[task, sum(1 for episode in group if episode["success"])]
                                         for task, group in _share(robot_data()[0], "task").items()],
    "group-robots-duration-task": lambda: [[task, math.fsum(episode["duration_s"] for episode in group) / len(group)]
                                           for task, group in _share(robot_data()[0], "task").items()],
    "group-robots-dropped-robot": lambda: [[robot, len(_frames_where(
        lambda episode, frame: frame["dropped"] and episode["robot_id"] == robot))]
        for robot in _share(robot_data()[0], "robot_id")],
    "group-restaurants-orders": lambda: [[name, total[1]] for name, total in _revenue_by("name").items()],
    # time windows
    "window-rides-day3": lambda: [[sum(1 for ride in rides() if ride["pickup_ts"].date() == dt.date(2024, 1, 3))]],
    "window-rides-fare-jan2-4": lambda: [[math.fsum(ride["fare"] for ride in rides()
                                                    if dt.date(2024, 1, 2) <= ride["pickup_ts"].date()
                                                    <= dt.date(2024, 1, 4))]],
    "window-rides-second-half": lambda: [[_since(dt.date(2024, 1, 5))]],
    "window-robots-day3": lambda: [[_episodes_on(dt.date(2026, 9, 3))]],
    "window-robots-dropped-day1": lambda: [[len(_frames_where(
        lambda episode, frame: frame["dropped"] and episode["start_ts"].date() == dt.date(2026, 9, 1)))]],
    "window-restaurants-june": lambda: [[float(sum(
        order["total_amount"] for order in restaurant().orders
        if (order["order_ts"].year, order["order_ts"].month) == (2026, 6)))]],
    # joins
    "join-robots-frames-operator": lambda: [[operator, len(_frames_where(
        lambda episode, frame: episode["operator"] == operator))] for operator in _share(robot_data()[0], "operator")],
    "join-robots-dropped-failed": lambda: [[len(_frames_where(
        lambda episode, frame: frame["dropped"] and not episode["success"]))]],
    "join-robots-dropped-task": lambda: [[task, len(_frames_where(
        lambda episode, frame: frame["dropped"] and episode["task"] == task))]
        for task in _share(robot_data()[0], "task")],
    "join-robots-duration-dropped": _episodes_with_drops,
    "join-restaurants-rated-revenue": _rated_revenue,
    # the first rows of an order
    "top-rides-longest-five": lambda: _longest_rides()[:5],
    "top-cities-fares": lambda: _cities_by_fares()[:3],
    "top-robots-operators": lambda: _operators()[:3],
    "top-robots-longest-two": lambda: _longest_episodes()[:2],
    "top-restaurants-revenue": lambda: _restaurants_by_revenue()[:3],
    "top-menu-items-units": lambda: _menu_units()[:3],
    # the metrics
    "metric-restaurants-revenue-cuisine": lambda: [[cuisine, total[0]] for cuisine, total in
                                                   _revenue_by("cuisine").items()],
    "metric-restaurants-orders-city": lambda: [[city, total[1]] for city, total in _revenue_by("location").items()],
    "metric-restaurants-ticket": lambda: [[name, total[0] / total[1]] for name, total in _revenue_by("name").items()],
    "metric-restaurants-rating": lambda: [[name, sum(stars) / len(stars)] for name, stars in _ratings().items()],
    "metric-restaurants-churn": lambda: [[month.isoformat(), rate] for month, rate, _ in _churn()
                                         if dt.date(2026, 3, 1) <= month <= dt.date(2026, 6, 1)],
    "metric-restaurants-active": lambda: [[month.isoformat(), active] for month, _, active in _churn()
                                          if dt.date(2026, 3, 1) <= month <= dt.date(2026, 5, 1)],
    "metric-robots-success-robot": lambda: _by_robot(lambda group: sum(1 for episode in group if episode["success"])
                                                     / len(group)),
    "metric-robots-drop-rate": _drop_rate,
}

FULL: dict[str, Callable[[], Rows]] = {
    "top-rides-longest-five": _longest_rides,
    "top-cities-fares": _cities_by_fares,
    "top-robots-operators": _operators,
    "top-robots-longest-two": _longest_episodes,
    "top-restaurants-revenue": _restaurants_by_revenue,
    "top-menu-items-units": _menu_units,
}
"""The whole order behind each question that takes its first rows, with the number that it is ordered by last."""
