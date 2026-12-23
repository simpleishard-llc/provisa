# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a1c62-9d4e-4b07-a5e2-7c1d0b9f6e48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2401: the ontology tables (terms, term relationships, the links from terms to tables and
columns) take as_of. A read with it returns the ontology as it stood then, restated from the
model-store commit history (REQ-1524) the drift report reads; without it, the current ontology. An
instant before the history begins, or in the future, is refused by name.

On the embedded control plane: the model is written to the org's glossary tables, projected and
committed to the org's real repository at chosen times, and read back -- through the history
reader, and through the statement stage GraphQL's as_of reaches, executed on the control plane."""

# Requirements: REQ-2401

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
import sqlglot
from graphql import parse
from sqlalchemy import insert

from provisa.api._ontology_views import ONTOLOGY_TABLE_VIEWS
from provisa.compiler.schema_gen import _add_time_travel_args
from provisa.compiler.sql_rewrite import travel_arguments
from provisa.core import env_files, env_repo, term_history
from provisa.core.env_project import project
from provisa.core.models import ADMIN_SOURCE_ID
from provisa.core.request_context import require_current_org
from provisa.core.schema_org import (
    domains,
    glossary_term_domains,
    glossary_term_edges,
    glossary_term_refs,
    glossary_terms,
    registered_tables,
    relationships,
    sources,
    table_columns,
)
from provisa.mv import time_travel
from provisa.mv.bitemporal import request_as_of
from tests.helpers import ready_org_folder

ENV = "prod"
SCHEMA = "org_default"
DAY1 = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
DAY2 = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
DAY3 = datetime(2026, 11, 3, 9, 0, tzinfo=UTC)
VIEWS = ("_domains", "_terms", "_term_refs", "_term_edges")
HISTORY = ("_terms", "_term_refs", "_term_edges")


@pytest.fixture
def repository(tmp_path, monkeypatch):
    monkeypatch.setenv("PROVISA_DATA_DIR", str(tmp_path / "data"))
    ready_org_folder(require_current_org())
    return env_repo.ensure_repo(require_current_org())


async def _commit(conn, repository, monkeypatch, at: datetime) -> str:
    """The org's model as it is now, projected and committed at ``at``."""
    files = env_files.dump(await project(conn, SCHEMA))
    monkeypatch.setattr(env_repo, "time", SimpleNamespace(time=at.timestamp))
    sha = env_repo.commit_files(repository, ENV, files, "model change", None)
    assert sha is not None
    return sha


async def _views(conn) -> None:
    for name in VIEWS:
        await conn.execute(ONTOLOGY_TABLE_VIEWS[name])


async def _live(conn, table: str) -> list[dict]:
    return [dict(r) for r in await conn.fetch(f"SELECT * FROM {table}_ontology")]


async def _columns(conn, table: str) -> list[dict]:
    rows = await conn.fetch(
        "SELECT column_name, data_type FROM information_schema.columns "
        f"WHERE table_schema = '{SCHEMA}' AND table_name = '{table}_ontology' "
        "ORDER BY ordinal_position"
    )
    return [{"column_name": r["column_name"], "data_type": r["data_type"]} for r in rows]


# --- The scenario -----------------------------------------------------------------------------


async def _scenario(conn, repository, monkeypatch) -> None:
    """REQ-2401's scenario: Revenue created on day 1, linked to orders.amount on day 2, renamed
    Net Revenue on day 3, each day committed."""
    await conn.execute_core(insert(domains).values(id="sales", description=""))
    await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
    await conn.execute_core(
        insert(glossary_terms).values(id=1, name="Revenue", definition="Money in.", approved=True)
    )
    await conn.execute_core(insert(glossary_term_domains).values(term_id=1, domain_id="sales"))
    await _commit(conn, repository, monkeypatch, DAY1)
    await conn.execute_core(
        insert(registered_tables).values(
            id=1, source_id="pg", domain_id="sales", schema_name="public", table_name="orders"
        )
    )
    await conn.execute_core(
        insert(glossary_term_refs).values(term_id=1, table_id=1, column_name="amount")
    )
    await _commit(conn, repository, monkeypatch, DAY2)
    await conn.execute(f"UPDATE {SCHEMA}.glossary_terms SET name = 'Net Revenue' WHERE id = 1")
    await _commit(conn, repository, monkeypatch, DAY3)


def _links(rows: dict[str, list[dict]]) -> set[tuple[str, str, str]]:
    names = {t["id"]: t["name"] for t in rows["_terms"]}
    return {(names[r["term_id"]], r["table_name"], r["column_name"]) for r in rows["_term_refs"]}


@pytest.mark.asyncio
async def test_as_of_day_two_reads_revenue_linked_to_orders_amount(
    control_plane, repository, monkeypatch
):
    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await _scenario(conn, repository, monkeypatch)
            await _views(conn)
            live_terms = await _live(conn, "_terms")
    finally:
        await db.close()
    org = require_current_org()
    day2 = term_history.ontology_at(org, ENV, DAY2 + timedelta(hours=3))
    assert [t["name"] for t in day2["_terms"]] == ["Revenue"]
    assert _links(day2) == {("Revenue", "orders", "amount")}
    day1 = term_history.ontology_at(org, ENV, DAY1 + timedelta(hours=3))
    assert [t["name"] for t in day1["_terms"]] == ["Revenue"]
    assert day1["_term_refs"] == []
    # Without as_of: the current ontology, the live view.
    assert [t["name"] for t in live_terms] == ["Net Revenue"]
    assert [t["name"] for t in term_history.ontology_at(org, ENV, DAY3)["_terms"]] == [
        "Net Revenue"
    ]


@pytest.mark.asyncio
async def test_as_of_before_the_first_commit_or_in_the_future_is_refused_by_name(
    control_plane, repository, monkeypatch
):
    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await _scenario(conn, repository, monkeypatch)
    finally:
        await db.close()
    org = require_current_org()
    with pytest.raises(ValueError, match="is before the ontology's history begins at 2026-11-01"):
        term_history.ontology_at(org, ENV, DAY1 - timedelta(seconds=1))
    with pytest.raises(ValueError, match="is in the future"):
        term_history.ontology_at(org, ENV, datetime.now(UTC) + timedelta(days=1))


def test_an_environment_with_no_history_is_refused_by_name(repository):
    with pytest.raises(ValueError, match="environment 'prod' holds no model history"):
        term_history.ontology_at(require_current_org(), ENV, DAY1)


# --- The restatement is the views' ------------------------------------------------------------


async def _model(conn) -> None:
    """Grounded and not, a draft between, a retired term, a class term grounded in two tables no
    same-entity relationship joins (an identity gap) and in one that is joined, declared domains."""
    await conn.execute_core(insert(domains).values(id="sales", description=""))
    await conn.execute_core(insert(domains).values(id="hr", description=""))
    await conn.execute_core(insert(sources).values(id="s1", type="postgres"))
    for tid, domain, name in ((1, "sales", "orders"), (2, "hr", "clients"), (3, "sales", "pay")):
        await conn.execute_core(
            insert(registered_tables).values(
                id=tid, source_id="s1", domain_id=domain, schema_name="public", table_name=name
            )
        )
    terms = (
        (1, "amount", True, False),
        (2, "price", False, False),
        (3, "revenue", True, False),
        (4, "customer", True, False),
        (5, "legacy", True, True),
        (6, "orphan", True, False),
        (7, "payer", True, False),
    )
    # orders is served as purchases and its amount as total_paid; pay and its total have no alias.
    await conn.execute(f"UPDATE {SCHEMA}.registered_tables SET alias = 'purchases' WHERE id = 1")
    for table, column, alias in ((1, "amount", "total_paid"), (3, "total", None)):
        await conn.execute_core(
            insert(table_columns).values(
                table_id=table, column_name=column, data_type="numeric", alias=alias
            )
        )
    for tid, name, approved, retired in terms:
        await conn.execute_core(
            insert(glossary_terms).values(
                id=tid, name=name, definition=f"{name}.", approved=approved, retired=retired
            )
        )
    await conn.execute_core(insert(glossary_term_domains).values(term_id=6, domain_id="sales"))
    await conn.execute_core(insert(glossary_term_domains).values(term_id=6, domain_id="hr"))
    for term, table, column in ((1, 1, "amount"), (1, 3, "total"), (5, 1, "legacy")):
        await conn.execute_core(
            insert(glossary_term_refs).values(term_id=term, table_id=table, column_name=column)
        )
    for a, b, rel in ((1, 2, "KIND_OF"), (2, 3, "KIND_OF"), (6, 3, "RELATED_TO")):
        await conn.execute_core(
            insert(glossary_term_edges).values(
                from_term_id=a, to_term_id=b, rel_type=rel, status="confirmed"
            )
        )
    await conn.execute_core(
        insert(glossary_term_edges).values(
            from_term_id=7, to_term_id=4, rel_type="KIND_OF", status="proposed"
        )
    )
    # customer is grounded in orders and clients, unjoined; payer in orders and pay, joined.
    await conn.execute(
        f"UPDATE {SCHEMA}.registered_tables SET class_term_id = 4 WHERE id IN (1, 2)"
    )
    await conn.execute(f"UPDATE {SCHEMA}.registered_tables SET class_term_id = 7 WHERE id = 3")
    await conn.execute_core(
        insert(relationships).values(
            id="pay_orders",
            source_table_id=3,
            target_table_id=1,
            source_column="order_id",
            target_column="id",
            cardinality="many-to-one",
            same_entity=True,
            relation_kind="identity",
        )
    )


def _by_name(table: str, rows: list[dict], terms: list[dict], tables: dict[int, str]) -> list:
    """Rows with their ids read as names (a commit's ids are its own) and no tenant_id (a storage
    column no commit holds), so the live and the restated compare. A ``|a|b|`` domain set is read
    as the set it is: the views' STRING_AGG names no order."""
    names = {t["id"]: t["name"] for t in terms}

    def named(row: dict) -> dict:
        out = {k: v for k, v in row.items() if k not in ("id", "tenant_id")}
        for key in ("term_domains", "from_term_domains", "to_term_domains"):
            if out.get(key) is not None:
                out[key] = sorted(out[key].strip("|").split("|"))
        for key in ("term_id", "from_term_id", "to_term_id"):
            if key in out:
                out[key] = names[out[key]]
        if "table_id" in out:
            out["table_id"] = tables[out["table_id"]]
            out["column_key"] = f"{out['table_id']}:{out['column_name']}"
        return out

    return sorted((named(r) for r in rows), key=repr)


@pytest.mark.asyncio
async def test_a_commits_restatement_is_what_the_views_state_of_the_live_model(control_plane):
    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await _model(conn)
            await _views(conn)
            live = {t: await _live(conn, t) for t in HISTORY}
            tree = env_files.load(env_files.dump(await project(conn, SCHEMA)))
    finally:
        await db.close()
    restated = term_history.ontology_rows(tree)
    live_tables = {1: "orders", 2: "clients", 3: "pay"}
    restated_tables = {r["table_id"]: r["table_name"] for r in restated["_term_refs"]} | {
        tid: name for tid, name in enumerate(sorted(("clients", "orders", "pay")), 1)
    }
    for table in HISTORY:
        assert set(restated[table][0]) == set(live[table][0]), table
        assert _by_name(table, restated[table], restated["_terms"], restated_tables) == _by_name(
            table, live[table], live["_terms"], live_tables
        ), table
    # Each ref carries the names SQL serves its table and its column by, None where none is set.
    aliases = {
        (r["table_name"], r["column_name"]): (r["table_alias"], r["column_alias"])
        for r in restated["_term_refs"]
    }
    assert aliases == {
        ("orders", "amount"): ("purchases", "total_paid"),
        ("pay", "total"): (None, None),
        ("orders", "legacy"): ("purchases", None),
    }
    by_name = {t["name"]: t for t in restated["_terms"]}
    # The model exercises what each column states.
    assert {t["grounding"] for t in restated["_terms"]} == {
        "grounded",
        "grounded_pending",
        "not_grounded",
    }
    assert by_name["customer"]["identity_gap"] is True
    assert by_name["payer"]["identity_gap"] is False
    assert by_name["orphan"]["term_domains"] == "|hr|sales|"
    assert by_name["legacy"]["status"] == "retired"
    # A proposed edge is in no commit, as it is in no view.
    assert {(e["from_term"], e["to_term"]) for e in restated["_term_edges"]} == {
        ("amount", "price"),
        ("price", "revenue"),
        ("orphan", "revenue"),
    }


# --- GraphQL's as_of reaches the statement and reads the history ------------------------------


def test_the_ontology_root_fields_take_as_of_alone():
    args: dict = {}
    _add_time_travel_args(SimpleNamespace(time_travel="history"), args)
    assert set(args) == {"as_of"}


def test_the_terms_their_relationships_and_links_travel_by_history():
    rows = [
        {"id": i, "source_id": ADMIN_SOURCE_ID, "domain_id": "ontology", "table_name": name}
        for i, name in enumerate(
            ("_terms", "_term_refs", "_term_edges", "_domains", "_experts", "_axioms"), 1
        )
    ]
    rows.append({"id": 9, "source_id": "pg", "domain_id": "ontology", "table_name": "_terms"})
    state = SimpleNamespace(bitemporal_view_reads={}, tables=[], source_types={})
    assert time_travel.relation_kinds(state, rows) == {1: "history", 2: "history", 3: "history"}


def _lifted(sql: str, *, reads_history: bool = True):
    tree = sqlglot.parse_one(sql, dialect="postgres")
    return tree, time_travel.lift(tree, lambda table: "history", reads_history=reads_history)


def test_a_fields_as_of_is_compiled_onto_its_relation_and_lifted_as_its_time():
    field = parse('{ terms(as_of: "2026-11-02T12:00:00Z") { name } }').definitions[0]
    kwargs = travel_arguments(field.selection_set.selections[0], None)  # type: ignore[attr-defined]
    call = sqlglot.exp.Anonymous(this="_terms", expressions=kwargs)
    sql = f'SELECT t.name FROM "ontology".{call.sql(dialect="postgres")} AS t'
    tree, travel = _lifted(sql)
    assert travel.at("t") == request_as_of("2026-11-02T12:00:00Z", None)
    assert "=>" not in tree.sql(dialect="postgres")


@pytest.mark.parametrize(
    ("argument", "refusal"),
    [
        ("as_recorded => '2026-11-02'", "takes as_of, not as_recorded"),
        ("as_of => '2026-11-01/2026-11-02'", "as_of is one instant here, not a range"),
    ],
)
def test_an_ontology_table_takes_one_instant_of_as_of(argument, refusal):
    with pytest.raises(ValueError, match=f"ontology._terms.*{refusal}"):
        _lifted(f'SELECT t.name FROM "ontology"."_terms"({argument}) AS t')


def test_a_surface_that_reads_no_history_refuses_as_of_on_an_ontology_table_by_name():
    with pytest.raises(ValueError, match="ontology._terms: as_of on the ontology tables is read"):
        _lifted(
            'SELECT t.name FROM "ontology"."_terms"(as_of => \'2026-11-02\') AS t',
            reads_history=False,
        )


async def _history_stage(conn) -> tuple[SimpleNamespace, SimpleNamespace]:
    """The state and context the statement stage reads: the three tables registered as the seed
    registers them (provisa-admin, the ontology schema, each view's columns), and each named by its
    view in the catalog-physical statement."""
    tables, metas = [], {}
    for tid, name in enumerate(HISTORY, 1):
        tables.append(
            {
                "id": tid,
                "source_id": ADMIN_SOURCE_ID,
                "domain_id": "ontology",
                "table_name": name,
                "columns": await _columns(conn, name),
            }
        )
        metas[name] = SimpleNamespace(
            table_id=tid,
            catalog_name="provisa_admin",
            schema_name=SCHEMA,
            table_name=f"{name}_ontology",
        )
    return SimpleNamespace(tables=tables), SimpleNamespace(tables=metas)


_TERMS_AND_LINKS = (
    'SELECT t.name, r.table_name, r.column_name FROM "provisa_admin"."{s}"."_terms_ontology" AS t '
    'LEFT JOIN "provisa_admin"."{s}"."_term_refs_ontology" AS r ON r.term_id = t.id '
    "ORDER BY t.name"
).format(s=SCHEMA)


async def _read(conn, state, ctx, travel) -> list[tuple]:
    tree = sqlglot.parse_one(_TERMS_AND_LINKS, dialect="postgres")
    await time_travel.read_history(tree, state, ctx, travel)
    for table in tree.find_all(sqlglot.exp.Table):
        table.set("catalog", None)
    return [tuple(r) for r in await conn.fetch(tree.sql(dialect="postgres"))]


@pytest.mark.asyncio
async def test_a_root_fields_as_of_reads_the_ontology_then_and_its_links_at_the_same_instant(
    control_plane, repository, monkeypatch
):
    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await _scenario(conn, repository, monkeypatch)
            await _views(conn)
            state, ctx = await _history_stage(conn)
            day2 = time_travel.Travel(
                by_alias={"t": request_as_of((DAY2 + timedelta(hours=3)).isoformat(), None)}
            )
            then = await _read(conn, state, ctx, day2)
            now = await _read(conn, state, ctx, time_travel.plain(None))
            before = time_travel.Travel(
                by_alias={"t": request_as_of((DAY1 - timedelta(days=1)).isoformat(), None)}
            )
            with pytest.raises(ValueError, match="ontology._term_refs, ontology._terms: as_of"):
                await _read(conn, state, ctx, before)
            two = time_travel.Travel(
                by_alias={
                    "t": request_as_of(DAY2.isoformat(), None),
                    "r": request_as_of(DAY3.isoformat(), None),
                }
            )
            with pytest.raises(ValueError, match="read at one as_of"):
                await _read(conn, state, ctx, two)
    finally:
        await db.close()
    # The link, read through the root's instant: the terms' ids are that commit's.
    assert then == [("Revenue", "orders", "amount")]
    assert now == [("Net Revenue", "orders", "amount")]


@pytest.mark.asyncio
async def test_an_instant_with_no_terms_reads_no_rows_typed_as_the_tables_columns(
    control_plane, repository, monkeypatch
):
    db = control_plane.org()
    try:
        async with db.acquire() as conn:
            await conn.execute_core(insert(domains).values(id="sales", description=""))
            await _commit(conn, repository, monkeypatch, DAY1)
            await _views(conn)
            state, ctx = await _history_stage(conn)
            day1 = time_travel.Travel(by_alias={"t": request_as_of(DAY2.isoformat(), None)})
            assert await _read(conn, state, ctx, day1) == []
    finally:
        await db.close()
