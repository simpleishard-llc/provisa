# Copyright (c) 2026 Kenneth Stott
# Canary: baedee14-ebe9-4d35-99db-28df13509f7e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The glossary names and binds only columns and tables its caller reads (REQ-2152).

A term is prose its domains' people read, but the columns and tables it is bound to are model
names: a term's refs, its counts and the tables it grounds are answered as the caller is served
them, and a ref or a grounding on a column or table the caller is not served is answered as one
that does not exist.

The model: ``sales.orders`` (served: id) and ``hr.payroll`` (not served); the term ``Key`` is
bound to orders.id and payroll.salary.
"""

# Requirements: REQ-2152

from __future__ import annotations

import types
from typing import Any, cast

import pytest
from sqlalchemy import insert, update

from provisa.api.admin import glossary_router
from provisa.api.admin.read_rights import SERVICE_READER, DependentsReader
from provisa.api.errors import ApiError
from provisa.core.models import Column, Table
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import (
    domains,
    glossary_term_edges,
    metrics,
    registered_tables,
    sources,
)

pytestmark = pytest.mark.asyncio

_REQUEST = cast(Any, types.SimpleNamespace(state=types.SimpleNamespace()))


@pytest.fixture
async def model(control_plane, monkeypatch):
    db = control_plane.org()
    ids: dict[str, int] = {}
    async with db.acquire() as conn:
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
        for domain_id in ("sales", "hr"):
            await conn.execute_core(insert(domains).values(id=domain_id))
        for key, domain_id, column in (("orders", "sales", "id"), ("payroll", "hr", "salary")):
            table_id = await table_repo.upsert(
                conn,
                Table(
                    source_id="pg",
                    domain_id=domain_id,
                    schema_name="public",
                    table_name=key,
                    columns=[Column(name=column, visible_to=[], data_type="integer")],
                ),
            )
            assert table_id is not None
            ids[key] = table_id
        term = await glossary_repo.get_term_by_ref(conn, ids["orders"], "id")
        assert term is not None
        ids["term"] = term["id"]
        await glossary_repo.move_ref(conn, ids["payroll"], "salary", ids["term"])

    async def _pool():
        return db

    reader = DependentsReader(
        column=lambda table_id, column: table_id == ids["orders"] and column in (None, "id"),
        metric=lambda row: True,
        term=lambda term_domains: True,
        command=lambda name: True,
        agent=lambda row: True,
    )
    monkeypatch.setattr(glossary_router, "_pool", _pool)
    monkeypatch.setattr(glossary_router, "_require_glossary_read", lambda request: None)
    monkeypatch.setattr(glossary_router, "_require_glossary_rw", lambda request: None)
    monkeypatch.setattr(glossary_router, "_require_table_registration", lambda request: None)
    monkeypatch.setattr(glossary_router, "_require_domain", lambda request, domain: None)
    monkeypatch.setattr(glossary_router, "require_active_org_id", lambda request: "acme")
    monkeypatch.setattr(glossary_router, "_authority", lambda request: None)
    monkeypatch.setattr("provisa.api.admin.read_rights.reader_for_request", lambda r: reader)
    return db, ids


async def test_a_term_names_and_counts_only_the_refs_its_caller_is_served(model):
    _db, ids = model
    term = await glossary_router.get_term(_REQUEST, ids["term"])
    assert [(r["table_name"], r["column_name"]) for r in term["refs"]] == [("orders", "id")]
    assert term["ref_count"] == 1


async def test_the_term_list_counts_only_the_refs_its_caller_is_served(model):
    _db, ids = model
    listed = {
        t["id"]: t
        for t in await glossary_router.list_terms(
            _REQUEST, q=None, include_deprecated=True, domains=None
        )
    }
    assert listed[ids["term"]]["ref_count"] == 1


async def _listed(term_id: int) -> dict:
    terms = await glossary_router.list_terms(
        _REQUEST, q=None, include_deprecated=True, domains=None
    )
    return next(t for t in terms if t["id"] == term_id)


async def test_the_term_list_names_only_a_grounding_its_caller_is_served(model):
    """REQ-2277 (amended 2026-12-23): the list says what each term is grounded to."""
    db, ids = model
    async with db.acquire() as conn:
        hidden = await glossary_repo.create_abstract_term(conn, "Pay", domains=set())
        await glossary_repo.move_ref(conn, ids["payroll"], "salary", hidden)
        loose = await glossary_repo.create_abstract_term(conn, "Loose", domains=set())
    assert (await _listed(ids["term"]))["grounded_to"] == {
        "table_id": ids["orders"],
        "table_name": "orders",
        "alias": None,
        "domain_id": "sales",
        "column_name": "id",
        "column_alias": None,
        "edge_kind": "ref",
    }
    assert (await _listed(hidden))["grounded_to"] is None
    assert (await _listed(loose))["grounded_to"] is None


async def test_the_term_list_names_a_class_by_its_table(model):
    db, ids = model
    async with db.acquire() as conn:
        order = await glossary_repo.create_abstract_term(conn, "Order thing", domains=set())
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id == ids["orders"])
            .values(class_term_id=order)
        )
    grounded_to = (await _listed(order))["grounded_to"]
    assert (grounded_to["table_name"], grounded_to["column_name"]) == ("orders", None)


async def test_the_term_list_counts_every_relationship_but_a_rejected_one(model):
    """REQ-2277 (amended 2026-12-23): either end, any type, as the term's detail lists them."""
    db, ids = model
    async with db.acquire() as conn:
        others = [
            await glossary_repo.create_abstract_term(conn, name, domains=set())
            for name in ("A", "B", "C")
        ]
        await glossary_repo.add_edge(conn, ids["term"], others[0], "KIND_OF")
        await glossary_repo.add_edge(conn, others[1], ids["term"], "RELATED_TO")
        await conn.execute_core(
            insert(glossary_term_edges).values(
                from_term_id=ids["term"],
                to_term_id=others[2],
                rel_type="PART_OF",
                status="rejected",
            )
        )
    assert (await _listed(ids["term"]))["relationships"] == 2
    assert (await _listed(others[0]))["relationships"] == 1
    assert (await _listed(others[2]))["relationships"] == 0


async def test_a_ref_the_caller_is_not_served_is_answered_as_missing(model):
    _db, ids = model
    found = await glossary_router.term_for_ref(_REQUEST, ids["orders"], "id")
    assert found["id"] == ids["term"]
    with pytest.raises(ApiError) as unserved:
        await glossary_router.term_for_ref(_REQUEST, ids["payroll"], "salary")
    assert unserved.value.code == "glossary.ref_not_found"


# --- a column's term, and the term's detail, tell one thing ---------------------------------------

_FIELDS = {
    "refs": ([("orders", "id")], [("orders", "id"), ("payroll", "salary")]),
    "ref_count": (1, 2),
    "table_count": (1, 2),
    "grounding_metrics": (["order_total"], ["order_total", "pay_total"]),
    "command_refs": (["refresh_orders"], ["close_payroll", "refresh_orders"]),
    "commands": (["refresh_orders"], ["close_payroll", "refresh_orders"]),
}


def _told(field: str, term: dict) -> Any:
    if field == "refs":
        return [(r["table_name"], r["column_name"]) for r in term["refs"]]
    if field == "command_refs":
        return [r["command_name"] for r in term["command_refs"]]
    return term[field]


@pytest.fixture
async def bound(model, monkeypatch):
    """The term ``Key`` bound on each side, the caller's and not, by every kind of thing it names."""
    db, ids = model
    async with db.acquire() as conn:
        for table, column, metric, command in (
            ("orders", "id", "order_total", "refresh_orders"),
            ("payroll", "salary", "pay_total", "close_payroll"),
        ):
            await conn.execute_core(
                insert(metrics).values(
                    name=metric, expression=f"SUM({table}.{column})", term_id=ids["term"]
                )
            )
            await glossary_repo.ground_command_column(conn, ids["term"], command, "key")
            await glossary_repo.link_command(conn, ids["term"], command)
        # Every write keeps a term that owns columns from grounding tables too (REQ-2141), so the
        # rows are set here: the count is narrowed in both answers whatever the store holds.
        await conn.execute_core(
            update(registered_tables)
            .where(registered_tables.c.id.in_([ids["orders"], ids["payroll"]]))
            .values(class_term_id=ids["term"])
        )
    readers = {
        "reader": DependentsReader(
            column=lambda table_id, column: table_id == ids["orders"] and column in (None, "id"),
            metric=lambda row: row["name"] == "order_total",
            term=lambda term_domains: True,
            command=lambda name: name == "refresh_orders",
            agent=lambda row: True,
        ),
        "steward": SERVICE_READER,
    }

    def act_as(who: str) -> None:
        monkeypatch.setattr(
            "provisa.api.admin.read_rights.reader_for_request", lambda r: readers[who]
        )

    return ids, act_as


@pytest.mark.parametrize("field", list(_FIELDS))
async def test_a_columns_term_tells_a_role_only_what_the_terms_detail_does(bound, field):
    ids, act_as = bound
    for who, expected in zip(("reader", "steward"), _FIELDS[field], strict=True):
        act_as(who)
        by_ref = await glossary_router.term_for_ref(_REQUEST, ids["orders"], "id")
        detail = await glossary_router.get_term(_REQUEST, ids["term"])
        assert _told(field, detail) == expected
        assert _told(field, by_ref) == expected


async def test_every_field_a_columns_term_answers_is_the_details(bound):
    ids, act_as = bound
    for who in ("reader", "steward"):
        act_as(who)
        by_ref = await glossary_router.term_for_ref(_REQUEST, ids["orders"], "id")
        detail = await glossary_router.get_term(_REQUEST, ids["term"])
        assert by_ref == {field: detail[field] for field in by_ref}


async def test_a_table_the_caller_is_not_served_is_not_grounded(model):
    db, ids = model
    async with db.acquire() as conn:
        with pytest.raises(ApiError) as unserved:
            await glossary_router.ground_term_table(conn, ids["term"], ids["payroll"], _REQUEST)
    assert unserved.value.code == "glossary.table_not_found"


async def test_a_glossary_refusal_names_only_the_tables_its_caller_reads(model):
    from provisa.api.admin.read_rights import reader_for_request, told_glossary_refusal

    db, ids = model
    reader = reader_for_request(_REQUEST)
    both = glossary_repo.TermIsClass("Key", ["pg.public.orders", "pg.public.payroll"])
    hidden = glossary_repo.TermIsClass("Key", ["pg.public.payroll"])
    async with db.acquire() as conn:
        said, tables = await told_glossary_refusal(conn, reader, both)
        assert tables == "pg.public.orders" and "payroll" not in said
        said, tables = await told_glossary_refusal(conn, reader, hidden)
    assert tables == "outside your grants" and "payroll" not in said
    assert said.startswith("term 'Key' grounds tables"), "the refusal stands"


async def test_a_retired_terms_history_names_only_what_its_caller_reads(model):
    from provisa.core.env_files import table_path

    _db, _ids = model
    orders, payroll = table_path("sales", "orders"), table_path("hr", "payroll")
    history = {
        "retired_in": "b",
        "as_of": "a",
        "columns": [
            {"table": orders, "column": "id"},
            {"table": payroll, "column": "salary"},
            {"table": table_path("sales", "gone"), "column": "x"},
        ],
        "tables": [orders, payroll],
    }
    told = await glossary_router._history_as_read(_REQUEST, history)
    assert told["columns"] == [{"table": orders, "column": "id"}]
    assert told["tables"] == [orders]


async def test_a_term_with_no_retirement_in_its_history_is_an_empty_answer(model, monkeypatch):
    """REQ-2144 (amended 2026-11-20): no retirement in the history answers success, not 404."""
    _db, ids = model
    monkeypatch.setattr(
        "provisa.core.term_history.applied_history", lambda org, env, term_id, name: None
    )
    told = await glossary_router.applied_history(_REQUEST, ids["term"])
    assert told == {"retired_in": None, "as_of": None, "columns": [], "tables": []}
