# Copyright (c) 2026 Kenneth Stott
# Canary: e3207446-f277-43e5-9f23-44fa52d021f7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2515: what a GRAPH_TABLE's pattern finds where its keys do not tell its rows apart, where a
node is named by an ontology Class, and where it finds nothing however long it is looked for; and
the record its refusal leaves (REQ-1386)."""

# Requirements: REQ-2515, REQ-1386, REQ-2135

from __future__ import annotations

import threading
import time
from unittest.mock import AsyncMock

import duckdb
import pytest

import provisa.api.app as app_mod
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.gql import pgq
from provisa.pgwire import _pipeline
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler.graph_table import GraphTableRefused
from tests.unit import graph_table_model as model
from tests.unit.graph_table_model import CUSTOMERS, ORDERS, PARTY, PEOPLE, ROLE
from tests.unit.test_graph_table_rows import _answer, _author, _graph, _saved

#: People some of whom have no manager, share a manager, or are paid what another's manager is
#: numbered: neither side of ``codes`` tells a row of the table apart.
_PEOPLE = [
    (7, "Di", 9, 70),
    (8, "Ed", 7, 80),
    (9, "Fay", 9, 90),
    (11, "Hue", 70, None),
    (12, "Ivy", 70, 12),
    (13, "Jo", 88, 88),
    (14, "Kit", 88, 88),
]
_CODES = model._relationship("codes", PEOPLE, "manager_id", PEOPLE, "salary", graphql_alias="codes")


@pytest.fixture(scope="module")
def engine():
    held = dict(model.TABLES)
    held[PEOPLE] = (*held[PEOPLE][:4], _PEOPLE)
    con = duckdb.connect()
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(model, "TABLES", held)
        model.load(con, lambda source: con.execute(f"ATTACH ':memory:' AS {source}"))
    yield con
    con.close()


@pytest.fixture
def serve(monkeypatch):
    def served(**rights):
        rights.setdefault("relationships", [*model.RELATIONSHIPS, _CODES])
        st = model.state(**rights)
        monkeypatch.setattr(app_mod, "state", st)
        return st

    return served


def _constant(value: object, kind: str) -> tuple[MaskingRule, str]:
    return MaskingRule(mask_type=MaskType.constant, value=value), kind


async def _rows(engine, body: str) -> list[tuple]:
    return (await _answer(engine, _graph(body)))[1]


# --- an edge of a table to itself, read either way ------------------------------------------------

_EITHER_WAY = "(a IS people)-[IS codes]-(b IS people) COLUMNS (a.id AS a, b.id AS b)"


@pytest.mark.asyncio
@pytest.mark.parametrize("keys", [{"id"}, {"id", "name"}], ids=["one column", "two columns"])
async def test_an_edge_read_either_way_loses_no_row(engine, serve, keys):
    """A row joined to itself is found once, and every other edge from each of its ends: where the
    other key of an end is null, and where a row and another hold the same value of it."""
    serve(keys={PEOPLE: keys})
    one_way = {(11, 7), (12, 7), (13, 13), (13, 14), (14, 13), (14, 14)}
    joined = [(s, t) for s, t in one_way] + [(t, s) for s, t in one_way if s != t]
    assert await _rows(engine, _EITHER_WAY) == sorted(joined, key=repr)


@pytest.mark.asyncio
async def test_an_edge_read_either_way_is_refused_where_no_key_tells_its_ends_apart(serve):
    for rights in ({"keys": {PEOPLE: set()}}, {"hidden": {PEOPLE: {"id"}}}):
        serve(**rights)
        with pytest.raises(GraphTableRefused, match="CODES|codes"):
            await _pipeline._govern_and_route(
                _graph("(a IS people)-[IS codes]-(b IS people) COLUMNS (a.name)"), ROLE
            )


@pytest.mark.asyncio
async def test_a_masked_key_does_not_shorten_an_edge_read_either_way(engine, serve):
    """A foreign key to it is compared as the registered join compares it, whatever a role is shown
    of it. Where no relationship is registered on it, a comparison of it is refused as by hand."""
    body = "(a IS people)-[IS {0}]-(b IS people) COLUMNS (a.name, b.name AS other)"
    masks = {(PEOPLE, ROLE): {"id": _constant(0, "integer")}}
    registered = {r["id"]: r for r in [*model.RELATIONSHIPS, _CODES]}
    for name in ("reports_to", "manages", "friend_of", "codes"):
        serve()
        whole = await _rows(engine, body.format(name))
        serve(masks=masks)
        assert whole and await _rows(engine, body.format(name)) == whole
        serve(masks=masks, relationships=[registered[name]])
        if name == "codes":
            with pytest.raises(GovernanceRefused, match="V005"):
                await _rows(engine, body.format(name))
        else:
            assert await _rows(engine, body.format(name)) == whole


# --- the search for the ways a pattern matches ----------------------------------------------------


def _hops(count: int, *, then: str = "") -> str:
    return _graph(
        "(v0)" + "".join(f"-[]-(v{i})" for i in range(1, count + 1)) + f"{then} COLUMNS (v0.id)"
    )


@pytest.mark.asyncio
async def test_a_pattern_whose_last_element_cannot_match_is_found_to_at_once(engine, serve):
    """No product is bought by a person: every way of the seven hops before it leads nowhere."""
    serve()
    began = time.monotonic()
    answered = await _answer(engine, _hops(7, then="-[IS purchased]->(z IS people)"))
    assert answered == (["id"], [])
    assert time.monotonic() - began < 5


def _round(count: int) -> str:
    """A path of ``count`` edges back to where it starts, over tables only customers join: one of
    an odd number has no match, which no two of its elements beside each other show."""
    nodes = "".join(f"-[]-(v{i} IS sales|crm)" for i in range(1, count))
    return _graph(f"(v0 IS sales|crm){nodes}-[]-(v0) COLUMNS (v0.id)")


@pytest.mark.asyncio
async def test_the_search_is_held_to_the_limit_and_not_only_what_it_finds(engine, serve):
    serve()
    assert await _answer(engine, _round(3)) == (["id"], [])
    for sql in (_hops(7), _round(11)):
        began = time.monotonic()
        with pytest.raises(GraphTableRefused, match="256 joins, the limit graph.union_limit"):
            await _pipeline.govern_statement(sql, ROLE)
        assert time.monotonic() - began < 5


@pytest.mark.asyncio
async def test_a_pattern_is_written_out_off_the_event_loop(engine, serve, monkeypatch):
    serve()
    ran: list[int] = []
    rewrite = pgq.rewrite

    def noted(*args):
        ran.append(threading.get_ident())
        return rewrite(*args)

    monkeypatch.setattr(pgq, "rewrite", noted)
    assert await _rows(engine, "(p IS people WHERE p.id = 7) COLUMNS (p.name)") == [("Di",)]
    assert ran and threading.get_ident() not in ran


# --- a node named by an ontology Class ------------------------------------------------------------

_PLACED = "(n IS party)<-[IS placed_by]-(o IS orders)"


@pytest.mark.asyncio
async def test_a_class_at_an_edges_end_is_its_tables_rows(engine, serve):
    """Its properties are the Class's, by the columns bound to them: none of the table's own."""
    serve(
        properties={
            "title": [(CUSTOMERS, "name"), (PEOPLE, "name")],
            "known_as": [(CUSTOMERS, "name"), (CUSTOMERS, "region"), (PEOPLE, "name")],
            "pay": [(PEOPLE, "salary")],
        }
    )
    body = f"{_PLACED} COLUMNS (o.id, n.title, n.known_as, n.pay, n._source_table AS t)"
    assert await _rows(engine, body) == [
        (100, "Ada", ["Ada", "EU"], None, "sales.customers"),
        (101, "Ada", ["Ada", "EU"], None, "sales.customers"),
        (102, "Bo", ["Bo", "US"], None, "sales.customers"),
    ]
    with pytest.raises(GraphTableRefused, match="n has no property region"):
        await _pipeline._govern_and_route(_graph(f"{_PLACED} COLUMNS (n.region)"), ROLE)
    # An edge that names no relationship finds the Class's tables at its ends too.
    named = await _rows(engine, "(n IS party)<-[]-(o IS orders) COLUMNS (n.title, o.id)")
    assert set(await _rows(engine, f"{_PLACED} COLUMNS (n.title, o.id)")) < set(named)


@pytest.mark.asyncio
async def test_a_node_of_a_class_and_of_a_table_is_the_tables_rows(engine, serve):
    serve()
    both = "(n IS party), (n IS {0}) COLUMNS (n.name)"
    people = [(name,) for _id, name, _boss, _pay in _PEOPLE]
    assert await _rows(engine, both.format("people")) == people
    assert await _rows(engine, both.format("orders")) == []
    serve(properties={"name": [(CUSTOMERS, "region"), (PEOPLE, "name")]})
    with pytest.raises(GraphTableRefused, match="each have a property name"):
        await _rows(engine, both.format("sales.customers"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rights", "names"),
    [
        ({"rules": {CUSTOMERS: "region = 'EU'"}}, {"Ada"}),
        ({"rules": {PARTY: "name <> 'Bo'"}}, {"Ada"}),
        ({"rules": {PARTY: "name = 'Bo'", CUSTOMERS: "region = 'EU'"}}, set()),
        ({"masks": {(CUSTOMERS, ROLE): {"name": _constant("***", "varchar")}}}, {"***"}),
        (
            {
                "rules": {PARTY: "name = 'Ada'"},
                "masks": {(CUSTOMERS, ROLE): {"name": _constant("***", "varchar")}},
            },
            set(),
        ),
        ({"hidden": {CUSTOMERS: {"name"}}}, {None}),
        ({"hidden": {CUSTOMERS: {"name"}}, "rules": {PARTY: "name IS NOT NULL"}}, set()),
    ],
    ids=[
        "a rule on its table",
        "a rule on the Class",
        "a rule on each",
        "a mask on its table",
        "a rule on the Class over a masked column",
        "a column hidden",
        "a rule on the Class over a hidden column",
    ],
)
async def test_a_class_at_an_edges_end_is_held_to_both_their_rules(engine, serve, rights, names):
    """The edge finds no row the Class read alone does not hold."""
    serve(**rights)
    found = {name for name, _id in await _rows(engine, f"{_PLACED} COLUMNS (n.name, o.id)")}
    assert found == names
    assert found <= {name for (name,) in await _rows(engine, "(n IS party) COLUMNS (n.name)")}


@pytest.mark.asyncio
async def test_a_rule_on_a_class_holds_only_the_rows_read_as_the_classes(engine, serve):
    serve(
        rules={PARTY: "code = 101"},
        properties={
            "code": [(CUSTOMERS, "id"), (PEOPLE, "id")],
            "name": [(CUSTOMERS, "name"), (PEOPLE, "name")],
        },
    )
    assert await _rows(engine, f"{_PLACED} COLUMNS (n.name)") == []
    by_table = f"{_PLACED.replace('party', 'sales.customers')} COLUMNS (o.id)"
    assert await _rows(engine, by_table) == [(100,), (101,), (102,)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key",
    [
        {"masks": {(CUSTOMERS, ROLE): {"id": _constant(0, "integer")}}},
        {"hidden": {CUSTOMERS: {"id"}}},
        {"hidden": {ORDERS: {"cust_no"}}},
        {},
    ],
    ids=["its key masked", "its key hidden", "the other key hidden", "neither"],
)
async def test_a_rule_on_a_class_leaves_the_edge_its_keys(engine, serve, key):
    """The rule takes out its own rows and no other, whatever the role is shown of the keys the
    edge joins on: refused with it as without it, where it is."""

    async def found() -> list[tuple] | str:
        try:
            return await _rows(engine, f"{_PLACED} COLUMNS (n.name, o.id)")
        except (GraphTableRefused, GovernanceRefused) as refused:
            return str(refused)

    serve(**key)
    whole = await found()
    serve(**key, rules={PARTY: "name <> 'Bo'"})
    held = await found()
    if isinstance(whole, str):
        assert held == whole
    else:
        assert whole and held == [row for row in whole if row[0] != "Bo"]


@pytest.mark.asyncio
async def test_a_rule_on_a_class_reads_a_column_served_under_another_name(engine, serve):
    """``buyer`` is bound to a column stored as cust_no and served as customer_id."""
    serve(
        rules={
            PARTY: "buyer = 1 AND EXISTS (SELECT 1 FROM sales.customers n0 WHERE n0.id = buyer)"
        },
        properties={"buyer": [(ORDERS, "cust_no")]},
        grounded=(ORDERS,),
    )
    placed = "(n IS party)-[IS placed_by]->(c IS sales.customers) COLUMNS (n.buyer, c.name)"
    assert await _rows(engine, placed) == [(1, "Ada"), (1, "Ada")]
    assert await _rows(engine, "(n IS party) COLUMNS (n.buyer)") == [(1,), (1,)]


def test_a_view_is_not_saved_over_a_classs_rows_of_one_table(serve):
    """The Class's own rules are each reader's, and the joins a definition is kept as name none."""
    from provisa.api.admin._table_ops import write_out_graph_tables

    serve()
    refused = write_out_graph_tables(_author(), _saved(_graph(f"{_PLACED} COLUMNS (n.name)")))
    assert refused is not None and "ontology Class" in refused.message
    alone = _saved(_graph("(n IS party) COLUMNS (n.name)"))
    assert write_out_graph_tables(_author(), alone) is None


def test_a_class_outside_a_persons_mask_is_outside_it_at_an_edges_end():
    """REQ-2219: the statement names the table and reads it as the Class's rows."""
    import sqlglot.expressions as exp

    from provisa.compiler.entitlement_rule import entitlement_violations
    from provisa.compiler.ontology_classes import IN_CLASS
    from provisa.compiler.stage2 import GovernanceContext

    class _Mask:
        full = False
        knows_table = staticmethod(lambda _table_id: True)
        has_table = staticmethod(lambda table_id: table_id != PARTY)
        has_column = staticmethod(lambda _table_id, _column: True)

    gov = GovernanceContext(
        table_map={"sales.customers": CUSTOMERS, "ontology.party": PARTY},
        all_columns={CUSTOMERS: [("id", "integer")]},
        visible_columns={CUSTOMERS: None},
        role_id=ROLE,
    )
    gov.entitlement_mask = _Mask()
    read = exp.select(exp.column("id")).from_(exp.table_("customers", db="sales"))
    assert entitlement_violations(read, read, gov) == []
    for table in read.find_all(exp.Table):
        table.meta[IN_CLASS] = "ontology.party"
    assert ["party" in v.message for v in entitlement_violations(read, read, gov)] == [True]


# --- the record of a refusal ----------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("rights", "body", "by_hand"),
    [
        (
            {"domain_access": ("sales",)},
            "(p IS people) COLUMNS (p.name)",
            "SELECT name FROM hr.people",
        ),
        (
            {"hidden": {CUSTOMERS: {"region"}}},
            "(c IS sales.customers) COLUMNS (c.region)",
            "SELECT region FROM sales.customers",
        ),
        (
            {"domain_access": ("sales",)},
            "(o IS orders)-[IS taken_by]->(p) COLUMNS (o.id)",
            "SELECT o.id FROM sales.orders o JOIN hr.people p ON o.taken_by = p.id",
        ),
        ({}, "(p IS nope) COLUMNS (p.name)", "SELECT name FROM hr.nope"),
    ],
    ids=["a table", "a column", "a relationship", "a name never registered"],
)
async def test_a_refusal_is_recorded_as_the_same_read_by_hand_is(
    serve, monkeypatch, rights, body, by_hand
):
    from provisa.audit import pipeline as audit
    from provisa.audit.context import AuditIdentity

    written = AsyncMock()
    monkeypatch.setattr(audit, "write_audit", written)
    monkeypatch.setattr(
        audit, "current_audit_identity", lambda: AuditIdentity(user_id="ann", surface="sql")
    )
    records = []
    for sql in (_graph(body), by_hand):
        serve(**rights)
        written.reset_mock()
        with pytest.raises((GraphTableRefused, GovernanceRefused)):
            await _pipeline._govern_and_route(sql, ROLE)
        assert written.await_count == 1
        record, status, *_ = written.await_args.args
        assert (record.query_text, record.kind, status) == (sql, "denial", 403)
        records.append(sorted(record.table_ids))
    assert records[0] == records[1]


@pytest.mark.asyncio
async def test_a_part_of_one_not_served_is_no_denial(serve, monkeypatch):
    from provisa.audit import pipeline as audit

    denied = AsyncMock()
    monkeypatch.setattr(audit, "write_denial", denied)
    serve()
    with pytest.raises(GraphTableRefused):
        await _pipeline._govern_and_route(_graph("(p IS people) COLUMNS (p AS n)"), ROLE)
    denied.assert_not_awaited()
