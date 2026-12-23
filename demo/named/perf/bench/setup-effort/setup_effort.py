# Copyright (c) 2026 Kenneth Stott
# Canary: 5e6582e6-166c-4f1b-9b1b-5cd513b1af48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""Setup effort (REQ-2396, claim 4: Provisa is easier to set up): what it takes Provisa, Hasura v2,
PostGraphile v5 and Apollo Server + Prisma to go from an empty machine plus the bench PostgreSQL
database with the TLC trips loaded to the same served API.

The served API is the same for all four: the four TLC query forms (a trip by id, a zone's trips, a
zone with its trips through the zone-to-trips relationship, and the count and total of a zone's
trips) and one restricted role, ``card_analyst``, that reads card-paid trips only
(``payment_type = 1``).

Each product's directory holds ``steps.yaml``, its documented quick-start path step by step, and the
files a new user writes by hand. Each step is one of:

* ``command``: a shell command the user types (``text``). ``run`` is how the harness runs it on
  its isolated stack, when that differs; ``phase`` marks the install and the start.
* ``write``: a file the user writes whole; it is in the product's directory.
* ``edit``: lines the user adds to or changes in a file a tool generated.
* ``console``: one manual action in a web console (a click, a pick or a typed value). ``api``
  is the call the console makes when the action saves something; the harness replays it.

``count`` tallies the steps, the commands, the hand-written lines and the console actions from the
manifests alone. ``run`` (``run_product``) carries every step out against a database cloned from
the loaded bench database, times the install and the setup separately, waits for the first query
set to come back correct, and counts the lines of the files the tools generated. A line is a line
that is neither blank nor only a comment.

Usage::

    python setup_effort.py count            # the static tally, as a markdown table
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg2
import yaml

HERE = Path(__file__).resolve().parent
PRODUCTS = ("provisa", "hasura", "postgraphile", "apollo")
# Paths through a product's own web UI, measured by a browser test rather than carried out by the
# harness: provisa-ui/e2e/bench-setup-ui.spec.ts drives every console step of provisa-ui/steps.yaml
# (Provisa's admin UI) and of hasura-ui/steps.yaml (Hasura's console, from a start with no source to
# both tables tracked), and fails when a UI takes a step its manifest does not list.
UI_PATHS = ("provisa-ui", "hasura-ui")
LABEL = {
    "provisa": "Provisa",
    "provisa-ui": "Provisa (admin UI)",
    "hasura": "Hasura v2 CE",
    "hasura-ui": "Hasura v2 CE (console)",
    "postgraphile": "PostGraphile v5",
    "apollo": "Apollo Server + Prisma",
}
STEP_KINDS = ("command", "write", "edit", "console")
# What a console step asks of the user: a click (a button, a link, a tab, a tick), a typed value, or
# a pick from a list. Each is one action.
CONSOLE_INPUTS = ("click", "type", "pick")
PHASES = ("install", "start")
NODE_IMAGE = "node:22.24.0-alpine"
RESTRICTED_ROLE = "card_analyst"
PAGE = 10  # rows a list form asks for

# --------------------------------------------------------------------------------------------
# Manifests
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Step:
    kind: str
    raw: Mapping[str, Any]

    @property
    def phase(self) -> str | None:
        return self.raw.get("phase")

    @property
    def text(self) -> str:
        return self.raw["text"]


@dataclass(frozen=True)
class Manifest:
    product: str
    directory: Path
    version: str
    docs: tuple[str, ...]
    graphql_path: str
    role_header: Mapping[str, str]
    admin_header: Mapping[str, str]
    runtime: str | None
    steps: tuple[Step, ...]
    generated: tuple[Mapping[str, Any], ...]
    spelling: str  # whose spelling of the forms the served API answers (forms()'s keys)
    # What the served API puts before each root field, where a path serves its domains prefixed
    # (naming.domain_prefix with domains on): tlc's taxiTrips is then t__taxiTrips. Every committed
    # path serves it unprefixed; the admin UI's runs on a fresh install, with domains off.
    root_prefix: str
    # The forms the path's served API is asked: every form unless the manifest names fewer (a path
    # whose measure stops short of the bench API, as the admin UI's does).
    forms: tuple[str, ...]


class ManifestError(ValueError):
    """A steps.yaml that does not say what the harness and the tally need."""


def load_manifest(product: str, root: Path = HERE) -> Manifest:
    directory = root / product
    raw = yaml.safe_load((directory / "steps.yaml").read_text())
    if raw.get("product") != product:
        raise ManifestError(f"{directory}/steps.yaml names product {raw.get('product')!r}")
    steps = []
    for i, s in enumerate(raw["steps"]):
        kind = s.get("kind")
        where = f"{product} step {i + 1}"
        if kind not in STEP_KINDS:
            raise ManifestError(f"{where}: kind {kind!r} is not one of {STEP_KINDS}")
        if s.get("phase") is not None and s["phase"] not in PHASES:
            raise ManifestError(f"{where}: phase {s['phase']!r} is not one of {PHASES}")
        if kind == "command" and not s.get("text"):
            raise ManifestError(f"{where}: a command needs the text the user types")
        if kind == "write" and not (directory / s["file"]).is_file():
            raise ManifestError(f"{where}: {s['file']} is not in {directory}")
        if kind == "edit" and not (s.get("insert") or s.get("replace")):
            raise ManifestError(f"{where}: an edit needs its insert or replace lines")
        if kind == "console" and not s.get("action"):
            raise ManifestError(f"{where}: a console step needs the action the user takes")
        if kind == "console" and s.get("input") not in CONSOLE_INPUTS:
            raise ManifestError(f"{where}: input {s.get('input')!r} is not one of {CONSOLE_INPUTS}")
        steps.append(Step(kind, s))
    starts = [s for s in steps if s.phase == "start"]
    if len(starts) != 1:
        raise ManifestError(f"{product}: {len(starts)} start steps; exactly one serves the API")
    every_form = tuple(f.id for f in forms())
    asked = tuple(raw.get("forms", every_form))
    unknown = [f for f in asked if f not in every_form]
    if unknown or not asked:
        raise ManifestError(f"{product}: forms {unknown or asked!r} are not among {every_form}")
    return Manifest(
        product=product,
        directory=directory,
        version=str(raw["version"]),
        docs=tuple(raw["docs"]),
        graphql_path=raw["graphql_path"],
        role_header=raw["role_header"],
        admin_header=raw.get("admin_header", {}),
        runtime=raw.get("runtime"),
        steps=tuple(steps),
        generated=tuple(raw.get("generated", [])),
        spelling=raw.get("spelling", product),
        root_prefix=raw.get("root_prefix", ""),
        forms=asked,
    )


# --------------------------------------------------------------------------------------------
# Counting
# --------------------------------------------------------------------------------------------

_COMMENT = {
    ".yaml": ("#",),
    ".yml": ("#",),
    ".sql": ("--",),
    ".mjs": ("//",),
    ".js": ("//",),
    ".ts": ("//",),
    ".json5": ("//",),
    ".prisma": ("//",),
    ".env": ("#",),
    ".json": (),
}


def comment_prefixes(path: Path) -> tuple[str, ...]:
    name = path.name
    suffix = ".env" if name == ".env" else path.suffix
    if suffix not in _COMMENT:
        raise ValueError(f"no comment rule for {name}: add its suffix to setup_effort._COMMENT")
    return _COMMENT[suffix]


def code_lines(text: str, prefixes: Sequence[str]) -> int:
    """Lines that are neither blank nor only a comment."""
    count = 0
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or any(stripped.startswith(p) for p in prefixes):
            continue
        count += 1
    return count


def file_lines(path: Path) -> int:
    return code_lines(path.read_text(), comment_prefixes(path))


@dataclass(frozen=True)
class Tally:
    product: str
    steps: int
    commands: int
    install_commands: int
    files_written: tuple[tuple[str, int], ...]
    edited_lines: int
    console_actions: int
    clicks: int = 0
    typed: int = 0
    picks: int = 0
    pages: tuple[str, ...] | None = None  # the console pages, in the order first reached

    @property
    def hand_lines(self) -> int:
        return sum(n for _, n in self.files_written) + self.edited_lines


def tally(manifest: Manifest) -> Tally:
    written = []
    edited = 0
    for step in manifest.steps:
        if step.kind == "write":
            written.append((step.raw["file"], file_lines(manifest.directory / step.raw["file"])))
        elif step.kind == "edit":
            edited += len(step.raw.get("insert", [])) + len(step.raw.get("replace", []))
    commands = [s for s in manifest.steps if s.kind == "command"]
    console = [s for s in manifest.steps if s.kind == "console"]
    pages: tuple[str, ...] | None = None
    if console and all("page" in s.raw for s in console):
        pages = tuple(dict.fromkeys(s.raw["page"] for s in console))
    return Tally(
        product=manifest.product,
        steps=len(manifest.steps),
        commands=len(commands),
        install_commands=sum(1 for s in commands if s.phase == "install"),
        files_written=tuple(written),
        edited_lines=edited,
        console_actions=len(console),
        clicks=sum(1 for s in console if s.raw["input"] == "click"),
        typed=sum(1 for s in console if s.raw["input"] == "type"),
        picks=sum(1 for s in console if s.raw["input"] == "pick"),
        pages=pages,
    )


def tally_table(tallies: Iterable[Tally]) -> str:
    rows = [
        "| Product | Steps | Commands (install) | Files written | Hand-written lines | "
        "Lines edited in generated files | Console actions |",
        "|---|---|---|---|---|---|---|",
    ]
    for t in tallies:
        files = ", ".join(f"{name} ({n})" for name, n in t.files_written) or "none"
        rows.append(
            f"| {LABEL[t.product]} | {t.steps} | {t.commands} ({t.install_commands}) | {files} | "
            f"{t.hand_lines} | {t.edited_lines} | {t.console_actions} |"
        )
    return "\n".join(rows)


def console_table(tallies: Iterable[Tally]) -> str:
    """The console paths, action by kind. Pages are counted where the manifest names each step's
    page (a measured path); elsewhere the cell says so."""
    rows = [
        "| Product | Console actions | Clicks | Typed fields | Picks from a list | Pages |",
        "|---|---|---|---|---|---|",
    ]
    for t in tallies:
        pages = str(len(t.pages)) if t.pages is not None else "not counted"
        rows.append(
            f"| {LABEL[t.product]} | {t.console_actions} | {t.clicks} | {t.typed} | {t.picks} | "
            f"{pages} |"
        )
    return "\n".join(rows)


# --------------------------------------------------------------------------------------------
# The served API: the four TLC forms and the restricted role
# --------------------------------------------------------------------------------------------

Row = tuple[Any, ...]
_CENT = Decimal("0.01")


def norm(value: Any) -> Any:
    """Numbers to the cent whatever their JSON type (PostGraphile and Prisma send numeric as text)."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int | float | Decimal):
        return Decimal(str(value)).quantize(_CENT)
    try:
        return Decimal(value).quantize(_CENT)
    except ArithmeticError:
        return value


@dataclass(frozen=True)
class Spelling:
    query: str
    extract: Callable[[Mapping[str, Any]], list[Row]]


@dataclass(frozen=True)
class Form:
    id: str
    sql: str  # the rows the database gives, %(trip)s and %(zone)s bound
    restricted: bool
    spellings: Mapping[str, Spelling]


_TRIP_COLS = ("trip_id", "pickup_zone_id", "payment_type", "total_amount")
_TRIP_SQL = ", ".join(_TRIP_COLS)


def _rows(records: Iterable[Mapping[str, Any]], fields: Sequence[str]) -> list[Row]:
    return [tuple(r[f] for f in fields) for r in records]


def _nested(
    zones: Iterable[Mapping[str, Any]],
    zone_fields: Sequence[str],
    trips: Callable[[Mapping[str, Any]], Iterable[Mapping[str, Any]]],
    trip_fields: Sequence[str],
) -> list[Row]:
    return [
        tuple(z[f] for f in zone_fields) + tuple(t[f] for f in trip_fields)
        for z in zones
        for t in trips(z)
    ]


def forms() -> tuple[Form, ...]:
    camel_trip = ("tripId", "pickupZoneId", "paymentType", "totalAmount")
    trip_list = f"ORDER BY trip_id LIMIT {PAGE}"
    zone_list = "SELECT {cols} FROM taxi_trips WHERE pickup_zone_id = %(zone)s{extra} " + trip_list
    filtered = {
        "provisa": Spelling(
            f"query($zone: Int!) {{ taxiTrips(where: {{pickupZoneId: {{eq: $zone}}}}, "
            f"order_by: {{tripId: asc}}, limit: {PAGE}) {{ {' '.join(camel_trip)} }} }}",
            lambda d: _rows(d["taxiTrips"], camel_trip),
        ),
        "hasura": Spelling(
            f"query($zone: Int!) {{ taxi_trips(where: {{pickup_zone_id: {{_eq: $zone}}}}, "
            f"order_by: {{trip_id: asc}}, limit: {PAGE}) {{ {' '.join(_TRIP_COLS)} }} }}",
            lambda d: _rows(d["taxi_trips"], _TRIP_COLS),
        ),
        "postgraphile": Spelling(
            f"query($zone: Int!) {{ allTaxiTrips(condition: {{pickupZoneId: $zone}}, "
            f"orderBy: TRIP_ID_ASC, first: {PAGE}) {{ nodes {{ {' '.join(camel_trip)} }} }} }}",
            lambda d: _rows(d["allTaxiTrips"]["nodes"], camel_trip),
        ),
        "apollo": Spelling(
            f"query($zone: Int!) {{ taxi_trips(pickup_zone_id: $zone, limit: {PAGE}) "
            f"{{ {' '.join(_TRIP_COLS)} }} }}",
            lambda d: _rows(d["taxi_trips"], _TRIP_COLS),
        ),
    }
    return (
        Form(
            "point_lookup",
            f"SELECT {_TRIP_SQL} FROM taxi_trips WHERE trip_id = %(trip)s",
            False,
            {
                "provisa": Spelling(
                    "query($trip: Int!) { taxiTrips(where: {tripId: {eq: $trip}}) "
                    f"{{ {' '.join(camel_trip)} }} }}",
                    lambda d: _rows(d["taxiTrips"], camel_trip),
                ),
                "hasura": Spelling(
                    "query($trip: Int!) { taxi_trips_by_pk(trip_id: $trip) "
                    f"{{ {' '.join(_TRIP_COLS)} }} }}",
                    lambda d: _rows([d["taxi_trips_by_pk"]], _TRIP_COLS),
                ),
                "postgraphile": Spelling(
                    "query($trip: Int!) { taxiTripByTripId(tripId: $trip) "
                    f"{{ {' '.join(camel_trip)} }} }}",
                    lambda d: _rows([d["taxiTripByTripId"]], camel_trip),
                ),
                "apollo": Spelling(
                    "query($trip: Int!) { taxi_trip(trip_id: $trip) "
                    f"{{ {' '.join(_TRIP_COLS)} }} }}",
                    lambda d: _rows([d["taxi_trip"]], _TRIP_COLS),
                ),
            },
        ),
        Form("filtered_list", zone_list.format(cols=_TRIP_SQL, extra=""), False, filtered),
        Form(
            "nested_one_to_many",
            "SELECT z.location_id, z.zone, t.trip_id, t.total_amount FROM taxi_zones z "
            "JOIN taxi_trips t ON t.pickup_zone_id = z.location_id "
            f"WHERE z.location_id = %(zone)s ORDER BY t.trip_id LIMIT {PAGE}",
            False,
            {
                "provisa": Spelling(
                    "query($zone: Int!) { taxiZones(where: {locationId: {eq: $zone}}) "
                    f"{{ locationId zone taxiTrips(order_by: {{tripId: asc}}, limit: {PAGE}) "
                    "{ tripId totalAmount } } }",
                    lambda d: _nested(
                        d["taxiZones"],
                        ("locationId", "zone"),
                        lambda z: z["taxiTrips"],
                        ("tripId", "totalAmount"),
                    ),
                ),
                "hasura": Spelling(
                    "query($zone: Int!) { taxi_zones(where: {location_id: {_eq: $zone}}) "
                    f"{{ location_id zone taxi_trips(order_by: {{trip_id: asc}}, limit: {PAGE}) "
                    "{ trip_id total_amount } } }",
                    lambda d: _nested(
                        d["taxi_zones"],
                        ("location_id", "zone"),
                        lambda z: z["taxi_trips"],
                        ("trip_id", "total_amount"),
                    ),
                ),
                "postgraphile": Spelling(
                    "query($zone: Int!) { allTaxiZones(condition: {locationId: $zone}) "
                    "{ nodes { locationId zone taxiTripsByPickupZoneId(orderBy: TRIP_ID_ASC, "
                    f"first: {PAGE}) {{ nodes {{ tripId totalAmount }} }} }} }} }}",
                    lambda d: _nested(
                        d["allTaxiZones"]["nodes"],
                        ("locationId", "zone"),
                        lambda z: z["taxiTripsByPickupZoneId"]["nodes"],
                        ("tripId", "totalAmount"),
                    ),
                ),
                "apollo": Spelling(
                    "query($zone: Int!) { taxi_zone(location_id: $zone) "
                    f"{{ location_id zone taxi_trips(limit: {PAGE}) {{ trip_id total_amount }} }} }}",
                    lambda d: _nested(
                        [d["taxi_zone"]],
                        ("location_id", "zone"),
                        lambda z: z["taxi_trips"],
                        ("trip_id", "total_amount"),
                    ),
                ),
            },
        ),
        Form(
            "aggregate",
            "SELECT count(*), sum(total_amount) FROM taxi_trips WHERE pickup_zone_id = %(zone)s",
            False,
            {
                "provisa": Spelling(
                    "query($zone: Int!) { taxiTripsAggregate(where: {pickupZoneId: {eq: $zone}}) "
                    "{ aggregate { count sum { totalAmount } } } }",
                    lambda d: [
                        (
                            d["taxiTripsAggregate"]["aggregate"]["count"],
                            d["taxiTripsAggregate"]["aggregate"]["sum"]["totalAmount"],
                        )
                    ],
                ),
                "hasura": Spelling(
                    "query($zone: Int!) { taxi_trips_aggregate(where: "
                    "{pickup_zone_id: {_eq: $zone}}) { aggregate { count sum { total_amount } } } }",
                    lambda d: [
                        (
                            d["taxi_trips_aggregate"]["aggregate"]["count"],
                            d["taxi_trips_aggregate"]["aggregate"]["sum"]["total_amount"],
                        )
                    ],
                ),
                "postgraphile": Spelling(
                    "query($zone: Int!) { allTaxiTrips(condition: {pickupZoneId: $zone}) "
                    "{ totalCount aggregates { sum { totalAmount } } } }",
                    lambda d: [
                        (
                            d["allTaxiTrips"]["totalCount"],
                            d["allTaxiTrips"]["aggregates"]["sum"]["totalAmount"],
                        )
                    ],
                ),
                "apollo": Spelling(
                    "query($zone: Int!) { taxi_trips_aggregate(pickup_zone_id: $zone) "
                    "{ count sum_total_amount } }",
                    lambda d: [
                        (
                            d["taxi_trips_aggregate"]["count"],
                            d["taxi_trips_aggregate"]["sum_total_amount"],
                        )
                    ],
                ),
            },
        ),
        Form(
            "restricted_role",
            zone_list.format(cols=_TRIP_SQL, extra=" AND payment_type = 1"),
            True,
            filtered,
        ),
    )


@dataclass(frozen=True)
class Probe:
    """The values every form is bound to: a trip and a zone the loaded data holds."""

    trip: int
    zone: int


def choose_probe(dsn: str) -> Probe:
    """The first trip, and the zone with the most trips: its filtered list has a full page both
    for every role and for the restricted one, and the restricted page differs from the full one."""
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT min(trip_id) FROM taxi_trips")
            trip = cur.fetchone()[0]
            cur.execute(
                "SELECT pickup_zone_id FROM taxi_trips WHERE pickup_zone_id IS NOT NULL "
                "GROUP BY 1 ORDER BY count(*) DESC, 1 LIMIT 1"
            )
            zone = cur.fetchone()[0]
    finally:
        conn.close()
    if trip is None:
        raise RuntimeError("taxi_trips is empty: load the TLC trips first (tlc.py load)")
    return Probe(int(trip), int(zone))


def expected_rows(dsn: str, probe: Probe) -> dict[str, list[Row]]:
    conn = psycopg2.connect(dsn)
    try:
        with conn.cursor() as cur:
            out = {}
            for form in forms():
                cur.execute(form.sql, {"trip": probe.trip, "zone": probe.zone})
                out[form.id] = [tuple(norm(v) for v in row) for row in cur.fetchall()]
    finally:
        conn.close()
    if out["restricted_role"] == out["filtered_list"]:
        raise RuntimeError(
            f"zone {probe.zone}'s first {PAGE} trips are all card-paid: the restricted form would "
            "prove nothing"
        )
    return out


@dataclass(frozen=True)
class Answer:
    form: str
    rows: list[Row] | None
    error: str | None

    def correct(self, expected: Sequence[Row]) -> bool:
        return self.rows is not None and self.rows == list(expected)


_ROOT_FIELD = re.compile(r"^(query\([^)]*\) \{ )(\w+)")


def prefixed_query(query: str, prefix: str) -> str:
    """The query with its root field named as an API that prefixes root fields serves it."""
    named, n = _ROOT_FIELD.subn(lambda m: m.group(1) + prefix + m.group(2), query)
    if n != 1:
        raise ValueError(f"no root field in {query!r}")
    return named


def ask_all(client: httpx.Client, manifest: Manifest, base_url: str, probe: Probe) -> list[Answer]:
    """Every form, as its own request, against one product."""
    url = base_url.rstrip("/") + manifest.graphql_path
    answers = []
    for form in forms():
        if form.id not in manifest.forms:
            continue
        spelling = form.spellings[manifest.spelling]
        query = prefixed_query(spelling.query, manifest.root_prefix)
        headers = dict(manifest.role_header if form.restricted else manifest.admin_header)
        variables = {
            name: value
            for name, value in (("trip", probe.trip), ("zone", probe.zone))
            if f"${name}" in query
        }
        try:
            resp = client.post(url, json={"query": query, "variables": variables}, headers=headers)
        except httpx.HTTPError as exc:
            answers.append(Answer(form.id, None, f"{type(exc).__name__}: {exc}"))
            continue
        if resp.status_code != 200:
            answers.append(Answer(form.id, None, f"HTTP {resp.status_code}: {resp.text[:400]}"))
            continue
        body = resp.json()
        if body.get("errors"):
            answers.append(Answer(form.id, None, json.dumps(body["errors"])[:400]))
            continue
        data = {k.removeprefix(manifest.root_prefix): v for k, v in body["data"].items()}
        rows = [tuple(norm(v) for v in row) for row in spelling.extract(data)]
        answers.append(Answer(form.id, rows, None))
    return answers


# --------------------------------------------------------------------------------------------
# Running a product's steps
# --------------------------------------------------------------------------------------------


@dataclass
class Stack:
    """Where a product runs: its working directory, the docker network the bench database is on,
    the database it reads (cloned from the loaded one) and the port its API is published on."""

    workdir: Path
    network: str
    pg_container: str
    pg_port: int  # published on 127.0.0.1
    database: str
    user: str
    password: str
    port: int
    name: str  # the product's container name, when it runs in one
    python: str = sys.executable

    @property
    def database_url_network(self) -> str:
        return f"postgres://{self.user}:{self.password}@{self.pg_container}:5432/{self.database}"

    @property
    def metadata_url_network(self) -> str:
        """Hasura's metadata database: the server's own ``postgres`` database, which every
        PostgreSQL server has, beside the bench database rather than in it."""
        return f"postgres://{self.user}:{self.password}@{self.pg_container}:5432/postgres"

    @property
    def dsn(self) -> str:
        return f"postgresql://{self.user}:{self.password}@127.0.0.1:{self.pg_port}/{self.database}"

    def fill(self, template: str) -> str:
        return template.format(
            workdir=self.workdir,
            network=self.network,
            name=self.name,
            port=self.port,
            python=self.python,
            database_url_network=self.database_url_network,
            metadata_url_network=self.metadata_url_network,
        )


@dataclass
class RunResult:
    product: str
    install_seconds: float
    setup_seconds: float  # from the first step after the install to the first correct answer set
    attempts: int
    answers: list[Answer]
    generated: dict[str, int] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)

    @property
    def served(self) -> bool:
        """Every form came back correct before the deadline."""
        return self.setup_seconds >= 0


# Starts a server the harness cannot start with a shell command: returns its base URL and how to
# stop it.
Starter = Callable[[Stack], tuple[str, Callable[[], None]]]


def _node(stack: Stack, command: str, *, background: bool) -> list[str]:
    """``command`` in the node image, in the product's directory, on the stack's network."""
    head = [
        "docker",
        "run",
        "--network",
        stack.network,
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "-v",
        f"{stack.workdir}:/app",
        "-w",
        "/app",
    ]
    env = [
        "-e",
        f"DATABASE_URL={stack.database_url_network}",
        "-e",
        f"PORT={stack.port}",
        "-e",
        "HOME=/app",
        "-e",
        "npm_config_cache=/app/.npm-cache",
        "-e",
        "npm_config_update_notifier=false",
        "-e",
        "CHECKPOINT_DISABLE=1",
    ]
    if background:
        head += ["-d", "--name", stack.name, "-p", f"127.0.0.1:{stack.port}:{stack.port}"]
    else:
        head += ["--rm"]
    return [*head, *env, NODE_IMAGE, "sh", "-c", command]


def _sh(argv: Sequence[str] | str, log: list[str], *, shell: bool = False) -> None:
    log.append(f"$ {argv if isinstance(argv, str) else ' '.join(argv)}")
    proc = subprocess.run(argv, shell=shell, capture_output=True, text=True, check=False)  # noqa: S603
    log.append((proc.stdout + proc.stderr)[-2000:])
    if proc.returncode != 0:
        raise RuntimeError(f"step failed ({proc.returncode}): {log[-2]}\n{log[-1]}")


def apply_edit(path: Path, step: Mapping[str, Any], stack: Stack) -> None:
    """The user's edit to a generated file: each insert goes after the first line ``after``
    matches, each replace swaps the line ``match`` matches. A pattern that matches no line fails."""
    text = path.read_text()
    for ins in step.get("insert", []):
        pattern = re.compile(ins["after"], re.M)
        m = pattern.search(text)
        if m is None:
            raise RuntimeError(f"{path.name}: no line matches {ins['after']!r}")
        end = text.index("\n", m.start())
        text = text[: end + 1] + ins["line"] + "\n" + text[end + 1 :]
    for rep in step.get("replace", []):
        pattern = re.compile(rep["match"], re.M)
        if pattern.search(text) is None:
            raise RuntimeError(f"{path.name}: no line matches {rep['match']!r}")
        text = pattern.sub(lambda _m: stack.fill(rep.get("run", rep["line"])), text, count=1)
    path.write_text(text)


def _wait_ready(url: str, deadline: float) -> None:
    with httpx.Client(timeout=5.0) as client:
        while time.monotonic() < deadline:
            try:
                client.get(url)
                return
            except httpx.HTTPError:
                time.sleep(0.5)
    raise TimeoutError(f"nothing answered at {url}")


# The host's IPv6 addresses, one per line: address, interface index, prefix length, scope, flags,
# interface name (Linux's /proc/net/if_inet6). A link-local address is added tentative when a docker
# bridge or veth comes up, and leaves that state a second or two later, when duplicate address
# detection ends; Chromium counts it from then on and aborts every request in flight
# (ERR_NETWORK_CHANGED, run 51187168331: both bench-setup-ui tests, on every attempt).
IF_INET6 = Path("/proc/net/if_inet6")
IFA_F_TENTATIVE = 0x40


def tentative_addresses(if_inet6: str) -> list[str]:
    """The interfaces of the addresses in ``if_inet6`` (the text of /proc/net/if_inet6) that are
    still tentative."""
    return [
        fields[5]
        for fields in (line.split() for line in if_inet6.splitlines() if line.strip())
        if int(fields[4], 16) & IFA_F_TENTATIVE
    ]


def wait_addresses_settled(deadline: float) -> None:
    """Return once no host address is tentative, so the containers just started change the host's
    addresses no more and a browser started after this sees none change. Without the file the host
    has no IPv6 address that could be tentative (IPv6 off, or docker's interfaces inside Docker
    Desktop's VM on macOS)."""
    while IF_INET6.exists() and (pending := tentative_addresses(IF_INET6.read_text())):
        if time.monotonic() > deadline:
            raise TimeoutError(f"addresses still tentative on {sorted(set(pending))}")
        time.sleep(0.2)


def fill_api(api: Any, stack: Stack) -> Any:
    """A console save with the stack's values in its strings (the source's database URL)."""
    if isinstance(api, str):
        return stack.fill(api)
    if isinstance(api, Mapping):
        return {k: fill_api(v, stack) for k, v in api.items()}
    if isinstance(api, list):
        return [fill_api(v, stack) for v in api]
    return api


def _replay(base_url: str, api: Mapping[str, Any], log: list[str]) -> None:
    resp = httpx.post(f"{base_url.rstrip('/')}/v1/metadata", json=api, timeout=60.0)
    log.append(f"console -> {api['type']}: HTTP {resp.status_code} {resp.text[:300]}")
    resp.raise_for_status()


def _run_sql(stack: Stack, path: Path, log: list[str]) -> None:
    conn = psycopg2.connect(stack.dsn)
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute(path.read_text())
    finally:
        conn.close()
    log.append(f"sql {path.name}: applied")


def count_generated(manifest: Manifest, stack: Stack, base_url: str) -> dict[str, int]:
    """Lines of each file the product's tools generated, as the run left it."""
    out: dict[str, int] = {}
    for item in manifest.generated:
        kind = item["kind"]
        if kind == "metadata":
            resp = httpx.post(
                f"{base_url.rstrip('/')}/v1/metadata",
                json={"type": "export_metadata", "version": 1, "args": {}},
                timeout=60.0,
            )
            resp.raise_for_status()
            out["metadata (exported, YAML)"] = code_lines(
                yaml.safe_dump(resp.json(), sort_keys=False), ("#",)
            )
            continue
        if kind == "file":
            paths = [stack.workdir / item["path"]]
        elif kind == "glob":
            paths = sorted(stack.workdir.glob(item["path"]))
        elif kind == "tree":
            paths = sorted(p for p in (stack.workdir / item["path"]).rglob("*") if p.is_file())
        else:
            raise ManifestError(f"{manifest.product}: generated kind {kind!r}")
        if not paths or not all(p.is_file() for p in paths):
            raise RuntimeError(f"{manifest.product}: the run generated no {item['path']}")
        out[item["path"]] = sum(
            code_lines(p.read_text(errors="replace"), _generated_comment(p)) for p in paths
        )
    return out


def _generated_comment(path: Path) -> tuple[str, ...]:
    try:
        return comment_prefixes(path)
    except ValueError:
        return ("//",) if path.suffix in (".mts", ".cts", ".d.ts") else ()


def run_product(
    manifest: Manifest,
    stack: Stack,
    probe: Probe,
    expected: Mapping[str, Sequence[Row]],
    *,
    starters: Mapping[str, Starter] | None = None,
    timeout: float = 900.0,
) -> tuple[RunResult, Callable[[], None]]:
    """Carry out every step, timing the install and then the rest up to the first query set that
    comes back correct. Returns the result and how to stop what the run started."""
    log: list[str] = []
    stack.workdir.mkdir(parents=True, exist_ok=True)
    base_url = f"http://127.0.0.1:{stack.port}"
    stops: list[Callable[[], None]] = []
    install_seconds = 0.0
    setup_start: float | None = None

    def stop() -> None:
        for s in reversed(stops):
            s()

    try:
        for step in manifest.steps:
            began = time.monotonic()
            if step.phase != "install" and setup_start is None:
                setup_start = began
            raw = step.raw
            if step.kind == "write":
                target = stack.workdir / raw["file"]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text((manifest.directory / raw["file"]).read_text())
            elif step.kind == "edit":
                apply_edit(stack.workdir / raw["file"], raw, stack)
            elif step.kind == "console":
                if "api" in raw:
                    _replay(base_url, fill_api(raw["api"], stack), log)
            elif "sql" in raw:
                _run_sql(stack, stack.workdir / raw["sql"], log)
            elif "starter" in raw:
                if starters is None or raw["starter"] not in starters:
                    raise RuntimeError(
                        f"{manifest.product}: no starter {raw['starter']!r} was given"
                    )
                base_url, stop_server = starters[raw["starter"]](stack)
                stops.append(stop_server)
            elif manifest.runtime == "node":
                background = bool(raw.get("background"))
                _sh(_node(stack, raw["text"], background=background), log)
                if background:
                    stops.append(
                        lambda: subprocess.run(["docker", "rm", "-f", stack.name], check=False)
                    )
            else:
                command = stack.fill(raw.get("run", raw["text"]))
                _sh(command, log, shell=True)
                if command.startswith("docker run -d"):
                    stops.append(
                        lambda: subprocess.run(["docker", "rm", "-f", stack.name], check=False)
                    )
            if step.phase == "start":
                _wait_ready(base_url + raw["ready"], time.monotonic() + timeout)
            if step.phase == "install":
                install_seconds += time.monotonic() - began
        if setup_start is None:
            raise ManifestError(f"{manifest.product}: every step is an install step")
        attempts = 0
        deadline = time.monotonic() + timeout
        with httpx.Client(timeout=60.0) as client:
            while True:
                attempts += 1
                answers = ask_all(client, manifest, base_url, probe)
                if all(a.correct(expected[a.form]) for a in answers):
                    setup_seconds = time.monotonic() - setup_start
                    break
                if time.monotonic() > deadline:
                    result = RunResult(manifest.product, install_seconds, -1.0, attempts, answers)
                    result.log = log
                    return result, stop
                time.sleep(1.0)
        result = RunResult(manifest.product, install_seconds, setup_seconds, attempts, answers)
        result.generated = count_generated(manifest, stack, base_url)
    except BaseException:
        stop()
        raise
    result.log = log
    return result, stop


def wrong_answers(result: RunResult, expected: Mapping[str, Sequence[Row]]) -> list[str]:
    return [
        f"{result.product} {a.form}: "
        + (
            a.error
            if a.error
            else f"rows {a.rows[:3] if a.rows else a.rows}, want {list(expected[a.form])[:3]}"
        )
        for a in result.answers
        if not a.correct(expected[a.form])
    ]


def results_table(results: Iterable[RunResult]) -> str:
    rows = [
        "| Product | Install (s) | Setup to first correct answers (s) | Generated lines |",
        "|---|---|---|---|",
    ]
    for r in results:
        generated = ", ".join(f"{k} {v}" for k, v in r.generated.items()) or "none"
        rows.append(
            f"| {LABEL[r.product]} | {r.install_seconds:.1f} | {r.setup_seconds:.1f} | {generated} |"
        )
    return "\n".join(rows)


# --------------------------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------------------------


# The browser test's database: the bench PostgreSQL with the TLC trips, in a container of its own.
UI_DB_USER = UI_DB_PASSWORD = "provisa"
UI_DB_NAME = "provisa_bench"
UI_DB_MONTH = "2024-01"
UI_DB_TRIPS = 100_000  # as the timed run loads (tests/integration/test_bench_setup_effort_e2e.py)


def ui_db_dsn(port: int) -> str:
    return f"postgresql://{UI_DB_USER}:{UI_DB_PASSWORD}@127.0.0.1:{port}/{UI_DB_NAME}"


def ui_db_up(name: str, port: int, cache_dir: Path) -> dict[str, Any]:
    """Start the bench PostgreSQL as container ``name`` on 127.0.0.1:``port`` and load the TLC trips
    into it. Returns the connection a user enters in the UI's source form."""
    sys.path.insert(0, str(HERE.parent))  # the bench's modules import each other by their names
    import local_proof
    import tlc

    subprocess.run(  # noqa: S603
        [
            "docker",
            "run",
            "-d",
            "--name",
            name,
            "--shm-size",
            "464m",
            "-p",
            f"127.0.0.1:{port}:5432",
            "-e",
            f"POSTGRES_USER={UI_DB_USER}",
            "-e",
            f"POSTGRES_PASSWORD={UI_DB_PASSWORD}",
            "-e",
            f"POSTGRES_DB={UI_DB_NAME}",
            local_proof.CONTROL_PLANE_PG_IMAGE,
        ],
        check=True,
        capture_output=True,
    )
    deadline = time.monotonic() + 120
    while True:
        try:
            psycopg2.connect(ui_db_dsn(port)).close()
            break
        except psycopg2.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(1.0)
    tlc.load(ui_db_dsn(port), cache_dir, [UI_DB_MONTH], UI_DB_TRIPS)
    wait_addresses_settled(time.monotonic() + 60)
    return {
        "host": "localhost",
        "port": port,
        "database": UI_DB_NAME,
        "user": UI_DB_USER,
        "password": UI_DB_PASSWORD,
    }


def ui_db_down(name: str) -> None:
    subprocess.run(["docker", "rm", "-f", name], check=True, capture_output=True)  # noqa: S603


def ui_check(product: str, base_url: str, port: int) -> list[str]:
    """Ask every form of the served API at ``base_url``, as ``product``'s manifest says, and return
    each wrong answer against the rows the database gives (none when every form the manifest names
    is right)."""
    manifest = load_manifest(product)
    dsn = ui_db_dsn(port)
    probe = choose_probe(dsn)
    expected = expected_rows(dsn, probe)
    with httpx.Client(timeout=120.0) as client:
        answers = ask_all(client, manifest, base_url, probe)
    result = RunResult(product, 0.0, 0.0, 1, answers)
    return wrong_answers(result, expected)


def hasura_up(name: str, pg_name: str, pg_port: int, port: int) -> dict[str, Any]:
    """Start Hasura as hasura-ui/steps.yaml's start command does, with only its metadata database,
    on a docker network of its own that the browser test's database (container ``pg_name``) joins.
    Returns the console's base URL and the bench database's URL as the engine reaches it, the URL a
    user pastes into the console's Database URL field."""
    manifest = load_manifest("hasura-ui")
    [start] = [s for s in manifest.steps if s.phase == "start"]
    stack = Stack(
        workdir=HERE,
        network=name,
        pg_container=pg_name,
        pg_port=pg_port,
        database=UI_DB_NAME,
        user=UI_DB_USER,
        password=UI_DB_PASSWORD,
        port=port,
        name=name,
    )
    log: list[str] = []
    _sh(["docker", "network", "create", name], log)
    _sh(["docker", "network", "connect", name, pg_name], log)
    for step in manifest.steps:
        if step.kind == "command" and step.phase == "install":
            _sh(stack.fill(step.raw["run"]), log, shell=True)
    _sh(stack.fill(start.raw["run"]), log, shell=True)
    base_url = f"http://localhost:{port}"
    _wait_ready(base_url + start.raw["ready"], time.monotonic() + 300)
    wait_addresses_settled(time.monotonic() + 60)
    return {"url": base_url, "database_url": stack.database_url_network}


def hasura_down(name: str, pg_name: str) -> None:
    """Remove what hasura_up started: the engine, and its network once the database has left it.
    A run interrupted before hasura_up made the network leaves none to remove."""
    subprocess.run(["docker", "rm", "-f", name], check=True, capture_output=True)  # noqa: S603
    networks = subprocess.run(  # noqa: S603
        ["docker", "network", "ls", "--filter", f"name=^{name}$", "--format", "{{.Name}}"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    if name not in networks:
        return
    members = subprocess.run(  # noqa: S603
        [
            "docker",
            "network",
            "inspect",
            name,
            "--format",
            "{{range .Containers}}{{.Name}} {{end}}",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    if pg_name in members:
        subprocess.run(  # noqa: S603
            ["docker", "network", "disconnect", name, pg_name], check=True, capture_output=True
        )
    subprocess.run(["docker", "network", "rm", name], check=True, capture_output=True)  # noqa: S603


def side_by_side_table(left: str, right: str) -> str:
    """Two console paths action by action, as the report sets them side by side."""
    a = [s["action"] for s in console_steps(left)]
    b = [s["action"] for s in console_steps(right)]
    rows = [f"| {LABEL[left]} | {LABEL[right]} |", "|---|---|"]
    for i in range(max(len(a), len(b))):
        rows.append(f"| {a[i] if i < len(a) else ''} | {b[i] if i < len(b) else ''} |")
    rows.append(f"| **{len(a)} actions** | **{len(b)} actions** |")
    return "\n".join(rows)


def console_steps(product: str) -> list[dict[str, Any]]:
    """The console steps of ``product``'s manifest, as the browser test checks its actions against."""
    return [
        {"action": s.raw["action"], "input": s.raw["input"], "page": s.raw.get("page")}
        for s in load_manifest(product).steps
        if s.kind == "console"
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("count", help="the static tally of every product, as markdown tables")
    up = sub.add_parser("ui-db-up", help="start and load the browser test's database (JSON out)")
    up.add_argument("--name", required=True)
    up.add_argument("--port", type=int, required=True)
    up.add_argument("--cache-dir", type=Path, required=True)
    down = sub.add_parser("ui-db-down", help="remove the browser test's database")
    down.add_argument("--name", required=True)
    check = sub.add_parser("ui-check", help="ask every form; exit 1 on a wrong answer")
    check.add_argument("--product", choices=UI_PATHS, required=True)
    check.add_argument("--base-url", required=True)
    check.add_argument("--port", type=int, required=True)
    steps = sub.add_parser("ui-steps", help="a UI path's console steps (JSON out)")
    steps.add_argument("--product", choices=UI_PATHS, required=True)
    hup = sub.add_parser(
        "hasura-up", help="start Hasura with only its metadata database (JSON out)"
    )
    hup.add_argument("--name", required=True)
    hup.add_argument("--pg-name", required=True)
    hup.add_argument("--pg-port", type=int, required=True)
    hup.add_argument("--port", type=int, required=True)
    hdown = sub.add_parser("hasura-down", help="remove what hasura-up started")
    hdown.add_argument("--name", required=True)
    hdown.add_argument("--pg-name", required=True)
    args = parser.parse_args(argv)
    if args.command == "count":
        print(tally_table(tally(load_manifest(p)) for p in PRODUCTS + UI_PATHS))
        print()
        print(
            console_table(
                tally(m)
                for m in (load_manifest(p) for p in PRODUCTS + UI_PATHS)
                if any(s.kind == "console" for s in m.steps)
            )
        )
        print()
        print(side_by_side_table("provisa-ui", "hasura-ui"))
    elif args.command == "ui-db-up":
        print(json.dumps(ui_db_up(args.name, args.port, args.cache_dir)))
    elif args.command == "ui-db-down":
        ui_db_down(args.name)
    elif args.command == "ui-check":
        wrong = ui_check(args.product, args.base_url, args.port)
        print(json.dumps({"wrong": wrong}))
        return 1 if wrong else 0
    elif args.command == "ui-steps":
        print(json.dumps(console_steps(args.product)))
    elif args.command == "hasura-up":
        print(json.dumps(hasura_up(args.name, args.pg_name, args.pg_port, args.port)))
    elif args.command == "hasura-down":
        hasura_down(args.name, args.pg_name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
