# Copyright (c) 2026 Kenneth Stott
# Canary: 0b9d6c42-7e1f-4a85-b3d0-92c65ea8f714
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2153: outside its domain a table does not exist but for its listed and public columns, so SQL
naming one is answered as SQL naming a table nobody made, in every statement it stands in. The
audit still records which table was named (REQ-1386)."""

# Requirements: REQ-2153, REQ-1386, REQ-444

from __future__ import annotations

import copy
import itertools
import logging
from contextlib import contextmanager
from typing import Any
from unittest.mock import AsyncMock

import pytest

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import generate_schema
from provisa.compiler.schema_types import SchemaInput
from provisa.compiler.stage2 import build_governance_context
from provisa.compiler.view_expand import VIEW_MARK
from provisa.core.models import Metric
from provisa.gql.label_map import CypherLabelMap
from provisa.security.inheritance import expand_grants
from tests.unit.test_far_end_refusal_surfaces import recorded
from tests.unit.test_far_end_served import (
    _DEPOTS,
    _ORDERS,
    _PRODUCTS,
    _ROLE,
    _TO_PRODUCT,
    _column,
    _surfaces,
    _Surfaces,
    _table,
)

pytestmark = pytest.mark.unit

#: catalog.depots: no column of it is granted to the role, and no relationship reaches it.
_TOLD_OF, _MADE_UP = "depots", "nosuch"

_STATEMENTS = [
    "SELECT * FROM catalog.depots",
    "SELECT id FROM catalog.depots",
    "SELECT depots.id FROM catalog.depots",
    "SELECT catalog.depots.id FROM catalog.depots",
    "SELECT d.id FROM catalog.depots AS d WHERE d.id = 1",
    "SELECT count(*) FROM catalog.depots",
    'SELECT * FROM "catalog"."depots"',
    "SELECT * FROM CATALOG.DEPOTS",
    "SELECT * FROM provisa.catalog.depots",
    "SELECT o.id FROM sales.orders o JOIN catalog.depots d ON o.product_id = d.id",
    "SELECT id FROM sales.orders WHERE id IN (SELECT id FROM catalog.depots)",
    "WITH d AS (SELECT * FROM catalog.depots) SELECT * FROM d",
    "SELECT id FROM sales.orders UNION SELECT id FROM catalog.depots",
    "INSERT INTO catalog.depots (id) VALUES (1)",
    "UPDATE catalog.depots SET id = 2 WHERE id = 1",
    "DELETE FROM catalog.depots WHERE id = 1",
    "SELECT * FROM catalog.depots(as_recorded => '2026-01-01')",
    "SELECT d.nothing FROM catalog.depots d",
    "SELECT upper(d) FROM catalog.depots d",
    "SELECT (d).id FROM catalog.depots d",
    "SELECT d.id.nothing FROM catalog.depots d",
    "SELECT d.* FROM catalog.depots d",
    "SELECT row_to_json(d) FROM catalog.depots d",
    "SELECT * FROM depots",
    "SELECT * FROM public.depots",
    "SELECT * FROM provisa.public.depots",
]


async def _refusal(statement: str) -> str:
    from provisa.pgwire._pipeline import _govern_and_route

    with pytest.raises(Exception) as refused:
        await _govern_and_route(statement, _ROLE)
    assert "__view_" not in repr(vars(refused.value))
    return f"{type(refused.value).__name__}: {refused.value}"


def _renamed(text: str) -> str:
    return text.replace(_TOLD_OF, _MADE_UP).replace(_TOLD_OF.upper(), _MADE_UP.upper())


@pytest.fixture(autouse=True)
def _logs_name_what_the_caller_wrote(caplog) -> Any:
    """No line a test logs, at any level, holds the mark of a hidden name."""
    caplog.set_level(logging.DEBUG)
    yield
    for phase in ("setup", "call"):
        assert not [r for r in caplog.get_records(phase) if VIEW_MARK in caplog.handler.format(r)]


@contextmanager
def _audited(surfaces: _Surfaces, monkeypatch: Any) -> Any:
    """:func:`recorded`, no audit row of which holds the mark of a hidden name."""
    with recorded(surfaces, monkeypatch) as held:
        yield held
        assert VIEW_MARK not in repr(held.records)


@pytest.fixture
def role(monkeypatch, bind_org) -> Any:
    bind_org("org_a")
    with _audited(_surfaces(), monkeypatch) as held:
        yield held


@pytest.mark.parametrize("statement", _STATEMENTS)
async def test_a_table_outside_the_roles_domains_is_answered_as_one_nobody_made(role, statement):
    named = await _refusal(statement)
    assert _renamed(named) == await _refusal(_renamed(statement))
    assert "__view_" not in named


async def test_the_refusal_says_the_name_is_no_tables(role):
    assert "V006" in await _refusal("SELECT * FROM catalog.depots")


async def test_a_view_outside_the_roles_domains_is_answered_as_one_nobody_made(role):
    role.state.view_sql_map = {"public.depots": "SELECT id FROM catalog.products"}
    for statement in ("SELECT * FROM catalog.depots", "INSERT INTO catalog.depots VALUES (1)"):
        assert _renamed(await _refusal(statement)) == await _refusal(_renamed(statement))


async def test_the_audit_records_the_table_named(role):
    await _refusal("SELECT * FROM catalog.depots")
    (record,) = role.records
    assert record[0] == 403
    assert record[-1].table_ids == [_DEPOTS]


async def test_a_neighbour_is_still_said_to_serve_the_role_no_column(role):
    """REQ-444: its relationship tells the role of it, and the refusal says why."""
    assert "V003" in await _refusal("SELECT * FROM catalog.products")
    assert role.records[0][-1].table_ids == [_PRODUCTS]


def test_what_is_untold_is_what_nothing_tells_the_role_of():
    assert _surfaces().gov.untold == {_DEPOTS}
    hidden = _surfaces(relationships=({**_TO_PRODUCT, "hide_target_meta": True},))
    assert hidden.gov.untold == {_DEPOTS, _PRODUCTS}
    assert _surfaces("public", (_ROLE,)).gov.untold == {_DEPOTS}
    assert _surfaces("listed").gov.untold == {_DEPOTS}


# --- a command's arguments, a metric, a table of no domain ----------------------------------------

_LOOSE, _REVENUE, _MARGIN = 7, 8, 9


def _model(
    tables: list[dict],
    role_id: str = _ROLE,
    domain_access: tuple[str, ...] = ("sales",),
) -> _Surfaces:
    role = {
        "id": role_id,
        "description": "",
        "domain_access": list(domain_access),
        "capabilities": ["usage", "query_development", "command_execution"],
    }
    si = SchemaInput(
        tables=tables,
        relationships=[],
        column_types={
            t["id"]: [ColumnMetadata(c["column_name"], "integer", True) for c in t["columns"]]
            for t in tables
        },
        naming_rules=[],
        role=role,
        domains=[{"id": d} for d in ("", "sales", "catalog", "entities")],
    )
    ctx = build_context(si)
    rules = RLSContext(rules={}, domain_rules={}, action_rules={})
    return _Surfaces(
        schema=generate_schema(si),
        ctx=ctx,
        gov=build_governance_context(role_id, rules, {}, ctx, tables, role),
        role=role,
        tables=tables,
        graph=CypherLabelMap.from_schema(ctx, role["domain_access"], all_tables=tables),
    )


def _tables(*, metric_schema: bool = True) -> list[dict]:
    """orders, which the role reads; catalog.depots, which it is not told of; loose, of no domain;
    and, with ``metric_schema``, two tables it is not told of stored in a schema ``metrics``."""
    own = (_ROLE,)
    tables = [
        _table(
            _ORDERS, "sales", "orders", [_column(c, visible_to=own) for c in ("id", "product_id")]
        ),
        _table(_DEPOTS, "catalog", "depots", [_column("id")]),
        _table(_LOOSE, "", "loose", [_column("id", visible_to=own)]),
    ]
    if metric_schema:
        for table_id, name in ((_REVENUE, "revenue"), (_MARGIN, "margin")):
            tables.append(
                {**_table(table_id, "catalog", name, [_column("id")]), "schema_name": "metrics"}
            )
    return tables


class _Routed(Exception):
    """The statement passed governance."""


@contextmanager
def _served(surfaces: _Surfaces, monkeypatch: Any, metrics: bool = True) -> Any:
    from provisa.compiler import prepared
    from provisa.pgwire import _pipeline

    prepared.clear()  # kept by the model's generation, which these models share
    with _audited(surfaces, monkeypatch) as held:
        state = held.state
        state.role_build_inputs = {
            "withdrawn_tables": [],
            "rls_rules": [],
            "tables": copy.deepcopy(surfaces.tables),
        }
        state.stored_view_reads = set()
        state.metrics = (
            {"revenue": Metric(name="revenue", expression="SUM(orders.product_id)")}
            if metrics
            else {}
        )
        monkeypatch.setattr(_pipeline, "_optimize_and_route", AsyncMock(side_effect=_Routed))
        yield held


async def _answer(statement: str) -> str:
    """What the role is told of ``statement``: that it is admitted, or its refusal."""
    from provisa.pgwire._pipeline import _govern_and_route

    with pytest.raises(Exception) as told:
        await _govern_and_route(statement, _ROLE)
    error: BaseException | None = told.value
    while error is not None:
        assert VIEW_MARK not in repr(error) + repr(vars(error))
        error = error.__cause__ or error.__context__
    return f"{type(told.value).__name__}: {told.value}"


_METRIC_STATEMENTS = [
    "SELECT value FROM metrics.revenue",
    "SELECT revenue.value FROM metrics.revenue",
    "SELECT r.value FROM metrics.revenue AS r",
    "SELECT value FROM provisa.metrics.revenue",
    "SELECT id, value FROM metrics.revenue WHERE id = 1 ORDER BY id LIMIT 3",
    "SELECT id, value FROM metrics.revenue WHERE metrics.revenue.id = 1",
    "SELECT id, value FROM metrics.revenue ORDER BY metrics.revenue.id",
    "SELECT * FROM (SELECT value FROM metrics.revenue) _sample LIMIT 5",
    "SELECT * FROM metrics.revenue",
    "SELECT (r).id FROM metrics.revenue r",
    "SELECT value FROM metrics.margin",
    "SELECT value FROM METRICS.REVENUE",
    "SELECT o.id FROM sales.orders o JOIN metrics.revenue r ON r.id = o.id",
    "SELECT id FROM sales.orders WHERE id IN (SELECT id FROM metrics.revenue)",
    "SELECT value FROM metrics.revenue WHERE id IN (SELECT id FROM metrics.revenue)",
    "WITH r AS (SELECT value FROM metrics.revenue) SELECT value FROM r",
    "INSERT INTO metrics.revenue (id) VALUES (1)",
    "SELECT r.value FROM metrics.revenue r JOIN echo('[{\"id\": 1}]', 'x') e ON true",
]


@pytest.fixture
def in_org(bind_org) -> None:
    bind_org("org_a")


@pytest.mark.parametrize("metrics", [True, False], ids=["a metric", "no metric"])
@pytest.mark.parametrize("statement", _METRIC_STATEMENTS)
async def test_a_hidden_table_of_a_metrics_name_changes_no_answer(
    statement, metrics, monkeypatch, in_org
):
    answers = []
    for metric_schema in (True, False):
        with _served(_model(_tables(metric_schema=metric_schema)), monkeypatch, metrics) as held:
            _commands(held, monkeypatch)
            answers.append(await _answer(statement))
    assert answers[0] == answers[1]


@pytest.fixture
def served(monkeypatch, in_org) -> Any:
    with _served(_model(_tables()), monkeypatch) as held:
        yield held


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT value FROM metrics.revenue",
        "SELECT value FROM provisa.metrics.revenue",
        "SELECT * FROM (SELECT value FROM metrics.revenue) _sample LIMIT 5",
        "SELECT id FROM public.loose",
    ],
)
async def test_what_the_role_reads_is_admitted(served, statement):
    assert (await _answer(statement)).startswith("_Routed")


def _commands(held: Any, monkeypatch: Any) -> list[Any]:
    """Two commands of the role's, and what their service is sent: ``enrich`` takes a relation,
    ``echo`` a relation and a text."""
    import provisa.executor.function_dispatch as dispatch
    from provisa.otel_compat import MemoryUdfTraceSink

    relation = {
        "name": "input",
        "type": "String",
        "arg_kind": "result_set",
        "columns": [{"name": "id", "type": "integer"}],
    }
    held.state.tracked_functions = {
        name: {
            "name": name,
            "kind": "query",
            "returns": "",
            "impl_kind": "http",
            "domain_id": "sales",
            "visible_to": [_ROLE],
            "binding": {"url": f"https://svc/{name}"},
            "materialize": False,
            "arguments": arguments,
            "output_columns": [{"name": "id", "type": "integer"}],
        }
        for name, arguments in (
            ("enrich", [relation]),
            ("echo", [relation, {"name": "label", "type": "String"}]),
        )
    }
    for name, value in {
        "udf_egress_allowlist": ["svc"],
        "minted_sessions": [],
        "record_db": None,
        "udf_trace_sink": MemoryUdfTraceSink(),
        "mutation_handling": None,
    }.items():
        setattr(held.state, name, value)
    sent: list[Any] = []

    async def _http(_method: str, _url: str, payload: Any, _timeout: Any) -> list[dict]:
        sent.append(payload)
        return [{"id": 1}]

    monkeypatch.setattr(dispatch, "_http_call", _http)
    return sent


@pytest.fixture
def commands(served, monkeypatch) -> Any:
    """The role's commands: what their service is sent, and every audit row, a command's own
    included."""
    sent = _commands(served, monkeypatch)
    calls: list[Any] = []
    monkeypatch.setattr(
        "provisa.audit.pipeline.enqueue_audit",
        lambda pending, status, *_a, **_k: calls.append((status, pending)),
    )
    served.sent, served.calls = sent, calls
    return served


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT * FROM enrich((SELECT id FROM catalog.depots))",
        "SELECT * FROM enrich((SELECT catalog.depots.id FROM catalog.depots))",
        "SELECT * FROM enrich('SELECT id FROM catalog.depots')",
        "SELECT o.id FROM sales.orders o JOIN enrich((SELECT id FROM catalog.depots)) e ON e.id = o.id",
    ],
)
async def test_a_commands_relation_is_refused_as_the_same_read_is(commands, statement):
    named = await _answer(statement)
    (record,) = commands.records
    assert record[0] == 403
    assert record[-1].table_ids == [_DEPOTS]
    assert "catalog.depots" in record[-1].query_text
    assert "V006" in named
    assert _renamed(named) == await _answer(_renamed(statement))
    assert commands.sent == []
    assert VIEW_MARK not in repr(commands.calls)


async def test_a_commands_service_is_sent_the_text_its_caller_wrote(commands, monkeypatch):
    async def _as_answered(rows: list[dict], *_a: Any, **_k: Any) -> tuple[list[dict], Any]:
        return rows, None

    # The engine governs the rows a service answers, and none runs here.
    monkeypatch.setattr("provisa.api.data.action_exec._answered", _as_answered)
    statement = """SELECT id FROM echo('[{"id": 1}]', (SELECT id FROM catalog.depots)) e"""
    assert (await _answer(statement)).startswith("_Routed")
    assert (await _answer(_renamed(statement))).startswith("_Routed")
    named, made_up = (payload["args"] for payload in commands.sent)
    assert named["label"] == "(SELECT id FROM catalog.depots)"
    assert _renamed(repr(named)) == repr(made_up)
    assert VIEW_MARK not in repr(commands.sent) + repr(commands.calls)


async def test_a_trace_of_a_metrics_statement_names_what_its_caller_wrote(served, monkeypatch):
    traced: list[str] = []
    monkeypatch.setattr(
        "provisa.observability.stage_trace.trace_stage", lambda _stage, sql: traced.append(sql)
    )
    statement = "SELECT value FROM metrics.revenue WHERE id IN (SELECT id FROM catalog.depots)"
    for _ in range(2):  # expanded, then from the kept expansion
        assert "V006" in await _answer(statement)
    assert len(traced) == 2
    assert all("catalog.depots" in sql and VIEW_MARK not in sql for sql in traced)


def test_no_table_served_to_a_role_is_untold():
    """Over each mix of a table's domain, its column's scope and grant, and the role's domains and
    kind (its own, inheriting, combined)."""
    chains = {"child": ["child", "parent"], "meta:a+parent": ["meta:a+parent", "a", "parent"]}
    untold, lost = 0, []
    for mix in itertools.product(
        ("sales", "catalog", "", "entities"),
        ("domain", "public", "listed", "own-domain"),
        ((), (_ROLE,), ("parent",)),
        (("sales",), ("*",), (), ("catalog", "sales")),
        (_ROLE, *chains),
    ):
        domain, scope, granted, access, role_id = mix
        tables = [
            _table(1, domain, "t", [_column("id", scope, granted), _column("x")]),
            _table(2, "sales", "u", [_column("id", visible_to=(role_id,))]),
        ]
        for table in tables:
            expand_grants(table["columns"], chains)
        gov = _model(tables, role_id, access).gov
        served = gov.visible_columns[1]
        untold += 1 in gov.untold
        if 1 in gov.untold and (served is None or served):
            lost.append(mix)
    assert untold
    assert lost == []
