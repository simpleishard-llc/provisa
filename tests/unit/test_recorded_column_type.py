# Copyright (c) 2026 Kenneth Stott
# Canary: 5e0f6c37-1a7b-4b7e-9f43-0c6f3b1d2a98
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2320: the type a source itself gives a column is recorded in the control plane, apart from
the type the model gives it. The first check its source answers records it for a table loaded from a
configuration; a save records it again and clears a drift; a check never records over it. Every
worker reads what is recorded from the store. A column configured as money's plain base that
PostgreSQL holds as money is recorded as money by that check, the one case the model is built again
for (REQ-2171)."""

# Requirements: REQ-2320, REQ-2171

from __future__ import annotations

import asyncio
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import sqlglot
import sqlglot.expressions as exp
from sqlalchemy import insert

from provisa.api import app, column_drift
from provisa.api.admin import schema_query
from provisa.api.admin.db_queries import fetch_tables
from provisa.core import config_stamp, env_files, store_config
from provisa.core.config_loader import read_config_with_includes
from provisa.core.ir_types import column_typing
from provisa.core.listed_types import Listed, differs
from provisa.core.models import Column, Table
from provisa.core.object_version import TABLE, require_current, version_of
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import domains, registered_tables, sources

_ROOT = Path(__file__).resolve().parents[2]
_PLACE = ("shop", "public", "orders")
_ID, _AMOUNT, _TAGS = ((*_PLACE, name) for name in ("id", "amount", "tags"))


def _orders(**types: tuple[str, str | None]) -> Table:
    """``orders`` as a configuration states it (a type each, none recorded) or a save does."""
    given = {"id": ("text", None), "amount": ("numeric(10,2)", None), "tags": ("json", None)}
    return Table(
        source_id="shop",
        domain_id="sales",
        schema_name="public",
        table_name="orders",
        columns=[
            Column(name=n, data_type=t, listed_type=listed, visible_to=["admin"])
            for n, (t, listed) in {**given, **types}.items()
        ],
    )


class _Plane:
    """The control plane, its source ``shop`` and the workers over it."""

    def __init__(self, db: Any, monkeypatch) -> None:
        self.db = db
        self.source: dict[str, str] = {"id": "integer", "amount": "numeric(10,2)", "tags": "text[]"}
        self.lister: str | None = None
        self.asked: list[tuple[str, str, str]] = []
        self.working: Any = None
        self.kind = "postgresql"
        self.rebuilds: list[dict] = []
        monkeypatch.setattr(schema_query, "resolve_available_columns_metadata", self._listing)
        monkeypatch.setattr(app, "_rebuild_schemas", self._rebuild)

    async def _listing(self, *place):
        self.asked.append(place)
        listed = []
        for name, spelling in self.source.items():
            typing = column_typing(spelling, self.lister or "postgresql")
            listed.append(SimpleNamespace(name=name, listed_by=self.lister, **vars(typing)))
        return listed

    async def _rebuild(self, **asked):
        self.rebuilds.append(asked)
        await self.build(self.working)

    async def build(self, worker: Any) -> None:
        async with self.db.acquire() as conn:
            worker.runtime.tables = await fetch_tables(conn)
        column_drift.apply(worker.runtime.tables, worker.runtime.column_drift)

    async def worker(self) -> Any:
        runtime = SimpleNamespace(tables=[], column_drift={})
        made = SimpleNamespace(
            runtime=runtime,
            _active_runtime=lambda: runtime,
            source_types={"shop": self.kind},
            source_pools=SimpleNamespace(has=lambda _source_id: self.lister is None),
            model_db=self.db,
        )
        await self.build(made)
        return made

    async def check(self, worker: Any) -> None:
        self.working = worker
        await column_drift.settle_column_drift(worker)

    async def save(self, table: Table) -> int | None:
        async with self.db.acquire() as conn:
            return await table_repo.upsert(conn, table)

    async def recorded(self) -> dict:
        async with self.db.acquire() as conn:
            return await table_repo.listed_types(conn)


def _refused(worker: Any) -> dict[str, str]:
    [table] = worker.runtime.tables
    return {c["column_name"]: c["drifted_to"] for c in table["columns"] if "drifted_to" in c}


@pytest.fixture
async def plane(control_plane, monkeypatch) -> _Plane:
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="shop", type="postgresql"))
        await conn.execute_core(insert(domains).values(id="sales"))
    made = _Plane(db, monkeypatch)
    await made.save(_orders())
    return made


async def test_the_first_check_records_a_configured_tables_types_and_refuses_none(plane) -> None:
    """``id`` is text in the configuration and an integer at its source: an override."""
    assert await plane.recorded() == {}
    worker = await plane.worker()
    await plane.check(worker)
    assert await plane.recorded() == {
        _ID: Listed("integer"),
        _AMOUNT: Listed("numeric(10,2)"),
        _TAGS: Listed("text[]"),
    }
    await plane.build(worker)
    await plane.check(worker)
    assert _refused(worker) == {}


async def test_the_first_record_is_one_commit_of_the_environments_branch(plane) -> None:
    """The check is detached, so no request's change owns what it writes (REQ-1524)."""
    from provisa.core import model_change
    from provisa.core.env_deploy import PROJECTED

    committed: list[str] = []

    async def commit(_conn, _platform, _org, _env, _schema, message, _actor) -> str:
        committed.append(message)
        return "sha"

    worker = await plane.worker()
    plane.db.model = model_change.ModelPlane("default", "prod")
    model_change.attach(
        object(),  # type: ignore[arg-type]
        commit=commit,
        projected=PROJECTED,
        uri_org=lambda org_id: org_id,
    )
    try:
        await plane.check(worker)
        assert set(await plane.recorded()) == {_ID, _AMOUNT, _TAGS}
        await plane.build(worker)
        await plane.check(worker)  # nothing more to record: no second commit
    finally:
        model_change.detach()
    assert committed == ["the types the sources give their columns (table_columns)"]


async def test_a_change_is_found_by_every_worker_and_recorded_by_no_check(plane) -> None:
    first, second = await plane.worker(), await plane.worker()
    await plane.check(first)
    before = await plane.recorded()
    plane.source |= {"amount": "numeric(12,4)", "tags": "integer[]"}
    # The second worker's model was built before the types were recorded.
    for worker in (second, first):
        await plane.check(worker)
        assert _refused(worker) == {"amount": "numeric(12,4)", "tags": "integer[]"}
        await plane.check(worker)
        assert _refused(worker) == {"amount": "numeric(12,4)", "tags": "integer[]"}
    assert await plane.recorded() == before


async def test_a_configuration_applied_again_keeps_what_is_recorded(plane) -> None:
    worker = await plane.worker()
    await plane.check(worker)
    plane.source |= {"id": "bigint"}
    await plane.save(_orders())
    assert (await plane.recorded())[_ID] == Listed("integer")
    await plane.build(worker)
    await plane.check(worker)
    assert _refused(worker) == {"id": "bigint"}


async def test_a_save_that_asked_the_source_clears_the_drift_on_both_workers(plane) -> None:
    workers = [await plane.worker(), await plane.worker()]
    await plane.check(workers[0])
    plane.source |= {"tags": "integer[]"}
    for worker in workers:
        await plane.check(worker)
        assert _refused(worker) == {"tags": "integer[]"}
    build = (await config_stamp.read(plane.db))[config_stamp.BUILD]
    await plane.save(_orders(tags=("json", "integer[]")))
    # What makes every worker build again, though the column's own type is as it was.
    assert (await config_stamp.read(plane.db))[config_stamp.BUILD] > build
    for worker in workers:
        await plane.build(worker)
        assert _refused(worker) == {}
        await plane.check(worker)
        assert _refused(worker) == {}


async def test_two_first_checks_at_once_record_one_type(plane) -> None:
    async def record(spelling: str) -> None:
        async with plane.db.acquire() as conn:
            await table_repo.record_first_listed(
                conn, {_ID: Listed(spelling), _AMOUNT: Listed(spelling, "duckdb")}
            )

    await asyncio.gather(record("integer"), record("bigint"))
    held = await plane.recorded()
    assert held[_ID].type == held[_AMOUNT].type
    assert held[_AMOUNT].by == "duckdb"
    await record("text")
    assert await plane.recorded() == held


async def test_an_engines_listing_of_the_source_is_no_drift(plane) -> None:
    """Its own driver not up, the source is listed by the engine that attaches it."""
    worker = await plane.worker()
    await plane.check(worker)
    plane.source |= {"id": "bigint", "amount": "double"}
    plane.lister = "duckdb"
    await plane.check(worker)
    assert _refused(worker) == {}


async def test_a_first_check_before_the_sources_driver_is_up_records_nothing(plane) -> None:
    """The engine's names for its types would never compare with the driver's."""
    worker = await plane.worker()
    plane.lister = "duckdb"
    await plane.check(worker)
    assert await plane.recorded() == {}
    plane.lister = None
    await plane.check(worker)
    assert (await plane.recorded())[_AMOUNT] == Listed("numeric(10,2)")
    plane.source |= {"amount": "numeric(12,4)"}
    await plane.check(worker)
    assert _refused(worker) == {"amount": "numeric(12,4)"}


async def test_the_first_record_is_no_edit_of_the_table_no_reason_to_build_and_is_made_once(
    plane,
) -> None:
    async def version() -> tuple[int, int]:
        from sqlalchemy import select

        async with plane.db.acquire() as conn:
            row = (
                await conn.execute_core(
                    select(registered_tables.c.id, version_of(TABLE, registered_tables.c.id))
                )
            ).fetchone()
        return row[0], row[1]

    table_id, read_at = await version()
    before = await config_stamp.read(plane.db)
    worker = await plane.worker()
    await plane.check(worker)
    assert await plane.recorded()
    # A change of the model no worker builds again for (REQ-2403): a build reads a recorded type
    # only beside a drift, which has the worker that finds it build. The next check, and that of a
    # build made since, writes nothing more.
    recorded = await config_stamp.read(plane.db)
    assert recorded[config_stamp.MODEL] > before[config_stamp.MODEL]
    assert recorded[config_stamp.BUILD] == before[config_stamp.BUILD]
    await plane.check(worker)
    await plane.build(worker)
    await plane.check(worker)
    assert await config_stamp.read(plane.db) == recorded
    async with plane.db.acquire() as conn:
        await require_current(conn, TABLE, table_id, read_at)


# --- money configured as its plain base ---------------------------------------------------------


async def _typed(plane) -> dict[tuple[str, str], tuple]:
    """Each column's registered type and subtype, by its table and name."""
    async with plane.db.acquire() as conn:
        return {
            (table["table_name"], c["column_name"]): (c["data_type"], c["subtype"])
            for table in await fetch_tables(conn)
            for c in table["columns"]
        }


async def _build_stamp(plane) -> int:
    return (await config_stamp.read(plane.db))[config_stamp.BUILD]


async def test_money_under_its_plain_base_is_recorded_as_money_and_built_once(plane) -> None:
    await plane.save(_orders(amount=("numeric(21,4)", None)))
    plane.source |= {"amount": "money"}
    before, built = await _typed(plane), await _build_stamp(plane)
    worker = await plane.worker()
    await plane.check(worker)
    assert await _typed(plane) == before | {("orders", "amount"): ("numeric(21,4)", "money")}
    assert await plane.recorded() == {
        _ID: Listed("integer"),
        _AMOUNT: Listed("money"),
        _TAGS: Listed("text[]"),
    }
    # This worker's build, and the stamp every other worker builds for.
    assert plane.rebuilds == [{"if_stale": True}]
    assert await _build_stamp(plane) > built
    [table] = worker.runtime.tables
    assert {c["column_name"]: c["subtype"] for c in table["columns"]}["amount"] == "money"
    # The check that build starts, another worker's and the next scheduled one.
    settled = await config_stamp.read(plane.db)
    for checking in (worker, await plane.worker(), worker):
        await plane.check(checking)
        assert _refused(checking) == {}
    assert len(plane.rebuilds) == 1
    assert await config_stamp.read(plane.db) == settled


@pytest.mark.parametrize("spelling", ["numeric(21,4)", "decimal(21, 4)", "NUMERIC(21,4)"])
async def test_the_next_start_keeps_the_money_recorded_and_builds_nothing_for_it(
    plane, spelling
) -> None:
    """Each start applies the configuration again, which still says the plain base."""
    configured = _orders(amount=(spelling, None))
    await plane.save(configured)
    plane.source |= {"amount": "money"}
    await plane.check(await plane.worker())
    assert len(plane.rebuilds) == 1
    await plane.save(configured)
    assert (await _typed(plane))["orders", "amount"] == ("numeric(21,4)", "money")
    started = await config_stamp.read(plane.db)
    await plane.check(await plane.worker())
    assert len(plane.rebuilds) == 1
    assert await config_stamp.read(plane.db) == started


async def test_only_the_table_that_holds_the_money_is_changed(plane) -> None:
    from sqlalchemy import select

    await plane.save(_orders(amount=("numeric(21,4)", None)))
    refunds = _orders()
    refunds.table_name = "refunds"
    await plane.save(refunds)
    plane.source |= {"amount": "money"}

    async def versions() -> dict[str, int]:
        async with plane.db.acquire() as conn:
            rows = await conn.execute_core(
                select(registered_tables.c.table_name, version_of(TABLE, registered_tables.c.id))
            )
        return {r[0]: r[1] for r in rows.fetchall()}

    before, read_at = await _typed(plane), await versions()
    await plane.check(await plane.worker())
    after = await _typed(plane)
    assert {k for k in after if after[k] != before[k]} == {("orders", "amount")}
    now = await versions()
    assert now["refunds"] == read_at["refunds"]
    assert now["orders"] > read_at["orders"]
    assert len(plane.rebuilds) == 1


@pytest.mark.parametrize(
    ("kind", "configured", "source"),
    [
        ("postgresql", "money", "money"),  # registered as money already
        ("postgresql", "numeric(20,5)", "money"),  # a type of the configuration's own
        ("postgresql", "text", "money"),
        ("postgresql", "numeric(21,4)", "numeric(21,4)"),  # no money at the source
        ("postgresql", "text", "inet"),  # another subtype under its base
        ("sqlserver", "numeric(21,4)", "money"),  # not PostgreSQL's
    ],
)
async def test_no_other_first_type_changes_the_model_or_has_it_built(
    plane, kind, configured, source
) -> None:
    plane.kind = kind
    await plane.save(_orders(amount=(configured, None)))
    plane.source |= {"amount": source}
    before, built = await _typed(plane), await _build_stamp(plane)
    await plane.check(await plane.worker())
    assert (await plane.recorded())[_AMOUNT] == Listed(source)
    assert await _typed(plane) == before
    assert plane.rebuilds == []
    assert await _build_stamp(plane) == built


async def test_two_first_checks_at_once_have_one_worker_say_it_retyped_the_money(plane) -> None:
    await plane.save(_orders(amount=("numeric(21,4)", None)))

    async def record() -> bool:
        async with plane.db.acquire() as conn:
            return await table_repo.record_first_listed(conn, {_AMOUNT: Listed("money")}, {_AMOUNT})

    assert sorted(await asyncio.gather(record(), record())) == [False, True]
    assert (await _typed(plane))["orders", "amount"] == ("numeric(21,4)", "money")


async def test_a_source_bound_to_a_synthetic_store_is_not_asked(plane, monkeypatch) -> None:
    async def bound(_conn):
        return {"shop": {}}

    monkeypatch.setattr("provisa.synthetic.datasets.synthetic_sources", bound)
    await plane.check(await plane.worker())
    assert plane.asked == []


async def test_a_configuration_and_the_env_files_carry_it_as_they_do_the_native_type(plane) -> None:
    await plane.check(await plane.worker())
    async with plane.db.acquire() as conn:
        exported = await store_config.store_model(conn)
    [table] = [t for t in exported["tables"] if t.get("source_id") == "shop"]
    assert {c["name"]: c.get("listed_type") for c in table["columns"]} == {
        "id": "integer",
        "amount": "numeric(10,2)",
        "tags": "text[]",
    }
    row = {"column_name": "tags", "native_type": "text[]", "listed_type": "text[]"}
    assert env_files._model_columns("table_columns", row) == row


# --- every shipped demo configuration ---------------------------------------------------------

_CONFIGS = [
    *sorted(_ROOT.glob("demo/named/*/config.yaml")),
    *sorted(_ROOT.glob("config/provisa-install*.yaml")),
    _ROOT / "config/provisa.yaml",
]


def _seeded(directory: Path) -> dict[str, dict[str, str]]:
    """Each table a demo's PostgreSQL seed creates, by name: its columns' types as PostgreSQL
    spells them."""
    out: dict[str, dict[str, str]] = {}
    for script in sorted(directory.glob("db/*.sql")):
        for body in re.findall(r"^CREATE TABLE [^;]*?\);", script.read_text(), re.M | re.S):
            tree = sqlglot.parse_one(body, read="postgres")
            schema = tree.this
            if not isinstance(schema, exp.Schema):
                continue
            out[schema.this.name] = {
                c.name: c.args["kind"].sql(dialect="postgres").lower()
                for c in schema.expressions
                if isinstance(c, exp.ColumnDef) and c.args.get("kind")
            }
    return out


def _in_sqlite(path: str, table: str) -> dict[str, str]:
    held = _ROOT / "demo/files" / Path(path).name
    with sqlite3.connect(f"file:{held}?mode=ro", uri=True) as con:
        rows = con.execute(f'PRAGMA table_info("{table}")').fetchall()
    return {name: kind.lower() for _, name, kind, *_ in rows if kind}


def _model(path: Path) -> tuple[list[dict], dict[tuple[str, str, str], dict[str, str]]]:
    """A configuration's tables as they are loaded (nothing recorded), and what each source lists
    where the demo ships the source: its sqlite files and its PostgreSQL seed."""
    config = read_config_with_includes(str(path))
    kinds = {s["id"]: s for s in config.get("sources") or []}
    seeded = _seeded(path.parent)
    tables, listed = [], {}
    for t in config.get("tables") or []:
        source = kinds.get(t.get("source_id"))
        if source is None or t.get("view_sql"):
            continue
        # A profiler's result is stated by the table it profiles, and named by its alias.
        name = t["alias"] if "profile_of" in t else t.get("table") or t["table_name"]
        place = (t["source_id"], t.get("schema") or t.get("schema_name") or "public", name)
        tables.append(
            {
                "source_id": place[0],
                "schema_name": place[1],
                "table_name": name,
                "columns": [
                    {
                        "column_name": c["name"],
                        "data_type": c.get("data_type"),
                        "listed_type": None,
                        "listed_by": None,
                        "native_filter_type": c.get("native_filter_type"),
                    }
                    for c in t.get("columns") or []
                ],
            }
        )
        if source["type"] == "sqlite":
            listed[place] = _in_sqlite(source["path"].rstrip("}"), name)
        elif source["type"] == "postgresql" and name in seeded:
            listed[place] = seeded[name]
    return tables, listed


def _kinds(tables: list[dict]) -> dict[str, str]:
    """Each source of ``tables`` with a kind of its own."""
    return {t["source_id"]: t["source_id"] for t in tables}


async def _checked(path: Path) -> tuple[list[dict], int]:
    """The configuration's tables after a first check and a second, and how many columns the
    configuration types otherwise than their source."""
    tables, listed = _model(path)

    async def listing(*place):
        return [
            SimpleNamespace(name=n, listed_by=None, **vars(column_typing(t, "postgresql")))
            for n, t in listed.get(place, {}).items()
        ]

    drifts, first = await column_drift.found(tables, listing, {}, {}, _kinds(tables))
    assert drifts == {}
    assert len(first) == sum(
        c["column_name"] in listed.get((t["source_id"], t["schema_name"], t["table_name"]), {})
        for t in tables
        for c in t["columns"]
        if c["native_filter_type"] is None
    )
    for t in tables:
        for c in t["columns"]:
            key = (t["source_id"], t["schema_name"], t["table_name"], c["column_name"])
            c["listed_type"] = first[key].type if key in first else None
    drifts, again = await column_drift.found(tables, listing, {}, first, _kinds(tables))
    assert again == {}
    column_drift.apply(tables, drifts)
    otherwise = sum(
        bool(differs(Listed(c["data_type"]), Listed(c["listed_type"])))
        for t in tables
        for c in t["columns"]
        if c["listed_type"] and c["data_type"]
    )
    return tables, otherwise


@pytest.mark.parametrize("path", _CONFIGS, ids=lambda p: f"{p.parent.name}/{p.stem}")
async def test_a_shipped_configuration_reads_every_column(path) -> None:
    tables, _otherwise = await _checked(path)
    assert [c["column_name"] for t in tables for c in t["columns"] if "drifted_to" in c] == []


async def test_shipped_configurations_do_type_columns_otherwise_than_their_source() -> None:
    """What the case above holds against: had the model's type been compared, these were refused."""
    counted = {p.parent.name: (await _checked(p))[1] for p in _CONFIGS}
    assert counted["starthere"] > 0, counted
