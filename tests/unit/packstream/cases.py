# Copyright (c) 2026 Kenneth Stott
# Canary: 3a12195b-bf7f-4bb5-86e5-08e5c16b8737
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Values and answers at random, from a seed: of every kind a Cypher read answers."""

from __future__ import annotations

import datetime
import json
import random
import uuid
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from provisa.gql.spatial import Point
from provisa.gql.temporal import Duration

ZONES = ["UTC", "Asia/Tokyo", "America/New_York", "Europe/London", "Asia/Kathmandu"]
TEXTS = ["", "a", "naïve", "日本", "x" * 15, "x" * 16, "é" * 128, "y" * 300, "\x00", "NaN", "D:T"]


def integer(r: random.Random) -> int:
    return r.choice([-1, 1]) * r.getrandbits(r.randrange(64))


def number(r: random.Random) -> float:
    return r.choice([0.0, -0.0, 1.5, 1e300, 5e-324, r.random(), r.uniform(-1e9, 1e9)])


def zone(r: random.Random) -> datetime.tzinfo:
    if r.random() < 0.5:
        return ZoneInfo(r.choice(ZONES))
    return datetime.timezone(datetime.timedelta(seconds=r.randrange(-50_000, 50_000)))


def moment(r: random.Random) -> datetime.datetime:
    at = datetime.datetime(1, 1, 3) + datetime.timedelta(days=r.randrange(3_652_000))
    return at + datetime.timedelta(microseconds=r.randrange(86_400_000_000))


def scalar(r: random.Random) -> Any:
    return r.choice(
        [
            lambda: None,
            lambda: r.random() < 0.5,
            lambda: integer(r),
            lambda: number(r),
            lambda: r.choice(TEXTS),
            lambda: r.randbytes(r.choice([0, 3, 255, 256])),
            lambda: Decimal(r.randrange(-(10**9), 10**9)).scaleb(r.randrange(-12, 6)),
            lambda: moment(r).date(),
            lambda: moment(r).time(),
            lambda: moment(r).time().replace(tzinfo=datetime.timezone(datetime.timedelta(hours=2))),
            lambda: moment(r),
            lambda: moment(r).replace(tzinfo=zone(r)),
            lambda: Duration(r.randrange(-99, 99), r.randrange(-99, 99), integer(r) >> 8),
            lambda: Point(4326, (number(r), number(r))),
            lambda: Point(9157, (number(r), number(r), number(r))),
            lambda: uuid.UUID(int=r.getrandbits(128)),
            lambda: datetime.timedelta(microseconds=r.randrange(10**12)),
            lambda: (1, "a"),
        ]
    )()


def properties(r: random.Random, depth: int) -> dict[str, Any]:
    return {f"p{i}": value(r, depth + 1) for i in range(r.randrange(4))}


def node(r: random.Random, depth: int = 0) -> dict[str, Any]:
    made = {
        "id": integer(r),
        "label": r.choice(["", "T", "D:T", "a:b:c"]),
        "tableLabel": "T",
        "properties": properties(r, depth),
    }
    if r.random() < 0.2:
        made |= {"labels": ["A", "B"], "virtual": True}
    return made


def edge(r: random.Random, start: dict, end: dict, depth: int = 0) -> dict[str, Any]:
    return {
        "identity": integer(r),
        "start": start["id"],
        "end": end["id"],
        "type": r.choice(["", "KNOWS"]),
        "properties": properties(r, depth),
        "startNode": start,
        "endNode": end,
    }


def path(r: random.Random, depth: int = 0) -> dict[str, Any]:
    nodes = [node(r, depth) for _ in range(r.randrange(1, 5))]
    steps = [pair if r.random() < 0.5 else pair[::-1] for pair in zip(nodes, nodes[1:])]
    return {"nodes": nodes, "edges": [edge(r, a, b, depth) for a, b in steps]}


def value(r: random.Random, depth: int = 0) -> Any:
    kind = r.randrange(20)
    if depth > 3 or kind < 12:
        return scalar(r)
    if kind < 14:
        return [value(r, depth + 1) for _ in range(r.choice([0, 2, 5, 20]))]
    if kind < 16:
        return {r.choice(TEXTS) + str(i): value(r, depth + 1) for i in range(r.randrange(4))}
    if kind == 16:
        return edge(r, node(r, depth), node(r, depth), depth)
    return path(r, depth) if kind == 17 else node(r, depth)


# --- an engine's cells: JSON as a statement builds it ---------------------------------------------


def held(r: random.Random, depth: int = 0) -> Any:
    """A value of JSON."""
    kind = r.randrange(9 if depth < 3 else 6)
    if kind == 6:
        return [held(r, depth + 1) for _ in range(r.randrange(4))]
    if kind >= 7:
        return {f"k{i}": held(r, depth + 1) for i in range(r.randrange(4))}
    return [None, True, integer(r), number(r), r.choice(TEXTS), 1.50][kind]


def stated_node(r: random.Random) -> dict[str, Any]:
    if r.random() < 0.1:
        return {"id": None, "label": "D:T", "tableLabel": "T", "properties": {}}
    label = r.choice(["D:T", "U"])
    return {
        "id": f"{label}|{r.randrange(6)}",
        "label": label,
        "tableLabel": "T",
        "properties": {f"p{i}": held(r) for i in range(r.randrange(4))},
    }


def stated_edge(r: random.Random, start: dict, end: dict) -> dict[str, Any]:
    return {
        "identity": f"R:{start['id']}-{end['id']}",
        "start": start["id"],
        "end": end["id"],
        "type": "R",
        "properties": {f"p{i}": held(r) for i in range(r.randrange(3))},
        "startNode": start,
        "endNode": end,
    }


def stated_path(r: random.Random) -> dict[str, Any]:
    nodes = [stated_node(r) for _ in range(r.randrange(1, 4))]
    steps = [pair if r.random() < 0.5 else pair[::-1] for pair in zip(nodes, nodes[1:])]
    return {"nodes": nodes, "edges": [stated_edge(r, a, b) for a, b in steps]}


def stated(r: random.Random, of: str) -> str | None:
    """The JSON text of a cell that holds ``of``."""
    if r.random() < 0.1:
        return None
    an_edge = lambda: stated_edge(r, stated_node(r), stated_node(r))  # noqa: E731
    made = {
        "node": lambda: stated_node(r),
        "edge": an_edge,
        "path": lambda: stated_path(r),
        "either": lambda: r.choice([an_edge, lambda: stated_node(r), lambda: stated_path(r)])(),
        "nodes": lambda: [r.choice([stated_node(r), None]) for _ in range(r.randrange(4))],
        "json": lambda: held(r),
        "properties": lambda: {f"p{i}": held(r) for i in range(r.randrange(4))},
    }[of]()
    return json.dumps(made)
