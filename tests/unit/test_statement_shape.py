# Copyright (c) 2026 Kenneth Stott
# Canary: b8a30d5f-8e8d-4f2f-ac0f-906762414ca4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A query is prepared once per shape (REQ-1877): a value written in a statement's text is bound in
the plan kept for the text without it, on every surface that takes a statement's text."""

# Requirements: REQ-1877, REQ-913

from __future__ import annotations

import dataclasses
import datetime
import inspect
from types import SimpleNamespace

import pytest

from provisa.compiler.params import spelled
from provisa.compiler.sql_types import JoinMeta, JunctionMeta
from provisa.pgwire import statement_shape
from provisa.pgwire.statement_shape import split, value_of
from provisa.transpiler.router import Route
from tests.statement_forms import (
    ASKED,
    ASKED_MOMENTS,
    FORMS,
    EDGE_MOMENTS,
    EDGE_ROWS,
    MOMENT_FORMS,
    NOT_DUCKDB,
    MOMENT_COLUMNS,
    TABLE_ROWS,
    on_its_own_text,
)
from tests.unit.test_buffered_auto_threshold import _Source
from tests.unit.test_cache_before_route import _raw, pipe  # noqa: F401
from tests.unit.test_governed_plan_stages import _no_rebuild, pipeline, tree_work  # noqa: F401

# -- the values a text holds ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("sql", "values"),
    [
        ("SELECT 1 FROM t WHERE a = 5", [5]),
        ("SELECT 1 FROM t WHERE a >= -5 AND b <> 'it''s'", [-5, "it's"]),
        ("SELECT 1 FROM t WHERE a IN (1, 2,3) AND b BETWEEN 4 AND 5", [1, 2, 3, 4, 5]),
        ("SELECT 1 FROM t WHERE a = $1 AND b = 'x' LIMIT 10 OFFSET 5", ["x"]),
        ("SELECT 1 FROM t WHERE a = 5 -- b = 6\n /* c = 7 */ AND d = 8", [5, 8]),
        ('SELECT 1 FROM t WHERE "a = 5" = 6', [6]),
    ],
)
def test_a_text_is_split_around_the_values_it_compares_with(sql, values):
    text = split(sql, "sql")
    assert text is not None
    assert [value_of(token) for token in text.tokens] == values
    assert text.text(()).replace(" ", "") == sql.replace(" ", "")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 FROM t LIMIT 5",
        "SELECT 5, 'x' FROM t ORDER BY 1",
        "SELECT * FROM t(as_of => '2024-01-01')",
        "SELECT 1 FROM t WHERE a = E'x'",
        r"SELECT 1 FROM t WHERE a = 'x\y'",
        "SELECT 1 FROM t WHERE a = $$x$$ AND b = 5",
        "SELECT 1 FROM t WHERE a = 5 /* b /* c */ */",
        "SELECT a->>'x' FROM t",
        "SELECT 1 FROM t WHERE a = 1e5",
        "SELECT 1 FROM t WHERE a = 'unterminated",
        "SELECT 1 FROM t WHERE a IN (" + ", ".join(map(str, range(501))) + ")",
    ],
)
def test_a_text_with_no_value_to_take_out_is_its_own_key(sql):
    assert split(sql, "sql") is None


@pytest.mark.parametrize("language", ["sql", "cypher"])
@pytest.mark.parametrize("value", ["３", "1２", "-３", "٣", "1.２"])
def test_a_digit_of_another_script_is_no_number(language, value):
    """The parser reads one as a letter of a name."""
    assert split(f"SELECT 1 FROM t WHERE a = {value}", language) is None
    text = split(f"SELECT 1 FROM t WHERE b = 7 AND a = {value}", language)
    assert text is not None and text.tokens == ("7",)


async def test_a_name_of_digits_is_not_answered_as_the_number(orders):
    sql = "SELECT o.id FROM sales.orders o WHERE o.id = {}"
    for value in (1, 2, 3):
        await _sql(orders, sql.format(value))
    plan = await _sql(orders, sql.format("３"))
    assert '"３"' in plan.sql and not plan.exec_params


def test_a_cypher_text_is_split_around_its_own_forms():
    text = split(
        'MATCH (o:Orders {id: 5})-[*1..3]->(p) WHERE o.n = "a" AND o.q IN [1, 2] AND o.z = $p '
        "RETURN o // o.id = 6",
        "cypher",
    )
    assert text is not None
    assert [value_of(token) for token in text.tokens] == [5, "a", 1, 2]


# -- the raw-SQL stage ----------------------------------------------------------------------------

_COLUMNS = [
    ("id", "integer", None),
    ("region", "text", "varchar(20)"),
    ("code", "text", "char(5)"),
    ("amount", "numeric(10,2)", None),
    ("placed", "date", None),
    ("kind", "integer", None),
    ("stamp", "timestamp", None),
    ("instant", "timestamptz", None),
    ("ref", "uuid", None),
]


class _Engine:
    """The engine a statement of the pipeline runs on, of ``dialect``: what governance and
    ``statement_shape._operand_of`` read of it. ``name`` is its runtime's name and ``kind`` its
    backend's ``engine_kind`` (the product), each the dialect's own by default, as the PostgreSQL,
    DuckDB and chDB engines' are. Its runtime is built, as the engine a statement runs on has
    built it, and runs that product (``engine_kind``); ``built=False`` leaves it to be built. Its
    materialization store is an embedded DuckDB file, which the DuckDB engine reads itself."""

    def __init__(
        self, dialect: str, name: str | None = None, kind: str | None = None, *, built: bool = True
    ) -> None:
        self.dialect = dialect
        self.name = name or dialect
        store = "duckdb:///store.duckdb"
        runtime = SimpleNamespace(engine_kind=kind or dialect, _store_dsn=lambda: store)
        self.engine = SimpleNamespace(
            backend=SimpleNamespace(
                engine_kind=kind or dialect, _runtime=runtime if built else None
            ),
            materialize_store=lambda: store,
        )

    def connector_pushdown(self, source):
        from provisa.federation.connector_base import Capability

        return Capability()


#: An engine that compares a bound moment as its source does.
ENGINE = _Engine("postgres")


def _columns(*, masks=None, rls=None, p) -> None:
    p.state.federation_engine = ENGINE
    p.state.tables[0]["columns"] = [
        {"column_name": name, "data_type": kind, "visible_to": ["analyst", "clerk"]}
        for name, kind, _native in _COLUMNS
    ]
    p.state.schema_build_cache = {
        "tables": p.state.tables,
        "relationships": [],
        "column_types": {
            1: [
                SimpleNamespace(column_name=n, data_type=t, subtype=None, native_type=native)
                for n, t, native in _COLUMNS
            ]
        },
    }
    if masks is not None:
        p.state.masking_rules = masks
    if rls is not None:
        p.state.rls_contexts["analyst"] = rls


@pytest.fixture
def orders(pipeline):  # noqa: F811
    _columns(p=pipeline)
    return pipeline


async def _sql(p, sql, role="analyst", **how):
    return await p.mod._govern_and_route(sql, role, **how)


@pytest.mark.parametrize(
    ("sql", "values"),
    [
        ("SELECT o.id FROM sales.orders o WHERE o.id = {}", [1, 2, 3, 4]),
        ("SELECT id FROM sales.orders WHERE region = {}", ["'EU'", "'US'", "'o''brien'", "''"]),
        ("SELECT o.id FROM sales.orders o WHERE o.amount > {}", ["1.5", "2", "3.25", "-4"]),
        (
            "SELECT o.id FROM sales.orders o WHERE (o.id IN (7, {}) OR NOT o.region = 'x') LIMIT 5",
            [1, 2, 3, 4],
        ),
        ("SELECT o.id FROM sales.orders o WHERE o.id BETWEEN 0 AND {}", [1, 2, 3, 4]),
    ],
)
async def test_n_values_in_the_text_are_compiled_once_beside_the_proof(orders, sql, values):
    """The first value is compiled on its own text and the second with its values bound: the proof,
    which is the second request's own compile. No later value is compiled."""
    plans = [await _sql(orders, sql.format(value)) for value in values]
    assert orders.calls["govern"] == 2
    assert len({plan.sql for plan in plans[1:]}) == 1
    assert "$1" in plans[1].sql and not plans[0].exec_params
    written = [split(sql.format(value), "sql") for value in values[1:]]
    assert [plan.exec_params for plan in plans[1:]] == [
        [value_of(token) for token in text.tokens] for text in written
    ]


async def test_a_client_s_own_parameters_stand_before_the_values_its_text_writes(orders):
    sql = "SELECT o.id FROM sales.orders o WHERE o.region = '{}' AND o.id = $1"
    for region, number in (("a", 1), ("b", 2), ("c", 3)):
        plan = await _sql(orders, sql.format(region), params=[number])
    assert orders.calls["govern"] == 2
    assert plan.exec_params == [3, "c"] and "$2" in plan.sql
    from provisa.compiler.params import ParametersDoNotFit

    with pytest.raises(ParametersDoNotFit):
        await _sql(orders, sql.format("d"), params=[1, 2])


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT o.id FROM sales.orders o LIMIT {}",
        "SELECT o.id + {} AS n FROM sales.orders o",
        "SELECT o.id FROM sales.orders o WHERE o.id + 1 = {}",
        "SELECT o.id FROM sales.orders o WHERE o.kind = {} + 1",
        "SELECT o.kind = {} AS is_it FROM sales.orders o",
        # A time against a date column: not every engine reads it as the date.
        "SELECT o.id FROM sales.orders o WHERE o.placed > '2024-01-0{} 10:00:00'",
        "SELECT o.id FROM sales.orders o WHERE o.code = '{}'",
        "SELECT o.id FROM sales.orders o JOIN sales.orders p ON p.id = o.id AND p.kind = {}",
        "SELECT o.id FROM (SELECT id FROM sales.orders) o WHERE o.id = {}",
    ],
)
async def test_a_value_that_may_decide_the_plan_stays_in_the_text(orders, sql):
    if "JOIN" in sql:
        orders.state.roles["analyst"]["capabilities"] = ["ignore_relationships"]
    for value in (1, 2, 3):
        plan = await _sql(orders, sql.format(value))
        assert not plan.exec_params and "$1" not in plan.sql
    assert orders.calls["govern"] == 3


async def test_a_value_its_column_does_not_hold_is_compiled_for_itself(orders):
    sql = "SELECT o.id FROM sales.orders o WHERE o.id = {}"
    for value in (1, 2):
        await _sql(orders, sql.format(value))
    plan = await _sql(orders, sql.format(2**40))
    assert str(2**40) in plan.sql and not plan.exec_params
    plan = await _sql(orders, "SELECT o.id FROM sales.orders o WHERE o.id = 'x'")
    assert "'x'" in plan.sql and not plan.exec_params


async def test_the_other_values_of_a_shape_keep_a_plan_each(orders):
    """LIMIT is read by the row cap: each limit is a plan of its own, proven on its own."""
    sql = "SELECT o.id FROM sales.orders o WHERE o.id = {} LIMIT {}"
    for limit in (5, 6):
        for value in (1, 2, 3):
            plan = await _sql(orders, sql.format(value, limit))
            assert f"LIMIT {limit}" in plan.sql
    assert orders.calls["govern"] == 4


async def test_the_constant_a_relationship_joins_on_is_never_bound(orders):
    """``join_guard`` admits the constant a relationship names and no other: read off the text."""
    ctx = orders.state.contexts["analyst"]
    meta = ctx.tables["orders"]
    ctx.joins = {
        ("Orders", "kinds"): JoinMeta(
            "id", "kind", "integer", "integer", meta, "many-to-one", source_constant=1
        ),
    }
    for value in (1, 2, 3):
        plan = await _sql(orders, f"SELECT o.id FROM sales.orders o WHERE o.kind = {value}")
        assert f"= {value}" in plan.sql and not plan.exec_params
    assert orders.calls["govern"] == 3


async def test_a_table_that_takes_parameters_keeps_its_conditions_in_the_text(orders):
    orders.state.contexts["analyst"].parameter_names = {1: {"pet": "_nf_pet"}}
    for value in (1, 2, 3):
        plan = await _sql(orders, f"SELECT o.id FROM sales.orders o WHERE o.id = {value}")
        assert not plan.exec_params
    assert orders.calls["govern"] == 3


async def test_a_shape_whose_proof_fails_is_kept_per_text(orders, monkeypatch, caplog):
    """A stage that reads the value, as none does of a value this reading takes out, is found by
    the proof: the statement with its values bound is not the first one's."""
    from provisa.compiler import stage2

    counted = stage2.govern

    def reads_values(tree, *args, **kwargs):
        governed = counted(tree, *args, **kwargs)
        return governed.limit(77) if "= 1 " in f"{governed.sql()} " else governed

    monkeypatch.setattr(stage2, "govern", reads_values)
    with caplog.at_level("INFO", logger=statement_shape.__name__):
        plans = [
            await _sql(orders, f"SELECT o.id FROM sales.orders o WHERE o.id = {v}")
            for v in (1, 2, 3)
        ]
    assert ["LIMIT 77" in p.sql for p in plans] == [True, False, False]
    assert all(not p.exec_params for p in plans)
    assert "a rule or a writer read a value of it" in caplog.text


class StoreUnresolved(RuntimeError):
    """An error the engine's store read raises, of a type ``statement_shape`` knows nothing of."""


def unread_store_engine() -> _Engine:
    """The DuckDB engine, its runtime not built, whose store cannot be read."""

    def unresolved() -> str:
        raise StoreUnresolved("store not resolved")

    engine = _Engine("duckdb", built=False)
    engine.engine.materialize_store = unresolved
    return engine


async def test_a_store_that_cannot_be_read_fails_the_request(orders):
    """REQ-1877: the request that reads the statement's values reads the engine's store, and fails
    with that read's own error; the shape is never kept per text for it."""
    orders.state.federation_engine = unread_store_engine()
    sql = "SELECT o.id FROM sales.orders o WHERE o.placed >= '2024-01-0{}'"
    await _sql(orders, sql.format(1))  # the first is planned on its own text, unread
    for value in (2, 3):
        with pytest.raises(StoreUnresolved, match="store not resolved"):
            await _sql(orders, sql.format(value))


async def test_an_engine_url_that_cannot_be_read_fails_the_request(orders, monkeypatch):
    """REQ-1877: so does the ClickHouse engine's URL, which says the product it runs until its
    runtime is built."""

    class UrlUnresolved(RuntimeError):
        pass

    def unresolved() -> str:
        raise UrlUnresolved("engine URL not resolved")

    monkeypatch.setattr("provisa.federation.engine.configured_engine_url", unresolved)
    orders.state.federation_engine = _Engine("clickhouse", built=False)
    sql = "SELECT o.id FROM sales.orders o WHERE o.placed >= '2024-01-0{}'"
    first = await _sql(orders, sql.format(1))  # planned on its own text, unread
    assert "2024-01-01" in first.sql and not first.exec_params
    for value in (2, 3):
        with pytest.raises(UrlUnresolved, match="engine URL not resolved"):
            await _sql(orders, sql.format(value))


async def test_a_refused_proof_refuses_no_request_and_records_no_denial(orders, monkeypatch):
    from provisa.audit import pipeline as audit
    from provisa.audit.context import audit_identity_scope
    from provisa.compiler import sql_validator

    real = sql_validator.validate_sql

    def refuses_parameters(tree, *args, **kwargs):
        if "$1" in tree.sql(dialect="postgres"):
            return [sql_validator.ValidationViolation("V999", "reads the value")]
        return real(tree, *args, **kwargs)

    monkeypatch.setattr(sql_validator, "validate_sql", refuses_parameters)
    with audit_identity_scope("alice", "pgwire"):
        for value in (1, 2, 3):
            plan = await _sql(orders, f"SELECT o.id FROM sales.orders o WHERE o.id = {value}")
            assert not plan.exec_params
        audit.write_audit.assert_not_awaited()


async def test_filters_and_masks_decide_as_they_do_on_the_text_itself(pipeline):  # noqa: F811
    """A role with a row filter and a mask: every value's statement is the one governed on its own
    text, with the value bound, and each caller reads its own session's rows."""
    from provisa.compiler.rls import RLSContext
    from provisa.core.request_context import current_session_vars
    from provisa.security.masking import MaskingRule, MaskType

    _columns(
        p=pipeline,
        rls=RLSContext(rules={1: "region = current_setting('provisa.region')"}),
        masks={
            (1, "analyst"): {
                "amount": (MaskingRule(mask_type=MaskType.constant, value=0), "numeric")
            }
        },
    )
    sql = "SELECT o.id, o.amount FROM sales.orders o WHERE o.id = {}"
    token = current_session_vars.set({"region": "EU"})
    try:
        shaped = [await _sql(pipeline, sql.format(v)) for v in (1, 2, 3)]
        current_session_vars.set({"region": "US"})
        us = await _sql(pipeline, sql.format(4))
    finally:
        current_session_vars.reset(token)
    assert "'EU'" in shaped[2].sql and "'US'" in us.sql and "'EU'" not in us.sql
    assert us.exec_params == [4] and shaped[2].exec_params == [3]
    assert spelled(shaped[2].sql, {1: "1"}) == shaped[0].sql


async def test_the_audit_and_the_trace_name_each_request_s_own_text(orders, monkeypatch):
    from provisa.audit import pipeline as audit
    from provisa.audit.context import audit_identity_scope

    sent: list[str] = []
    real = audit.begin_audit
    monkeypatch.setattr(
        audit, "begin_audit", lambda sql, *a, **k: sent.append(sql) or real(sql, *a, **k)
    )
    texts = [f"SELECT o.id FROM sales.orders o WHERE o.id = {v}" for v in (1, 2, 3)]
    with audit_identity_scope("alice", "pgwire"):
        plans = [await _sql(orders, text) for text in texts]
    assert sent == texts
    assert [p.span_attrs["provisa.query_text"] for p in plans] == texts


async def test_a_prepared_statement_is_described_by_its_own_parameters(orders):
    from provisa.pgwire.client_statement import ClientStatement
    from tests.unit.test_response_cache_shared import FakeCacheStore

    orders.state.response_cache_store = FakeCacheStore()
    sql = "SELECT o.id FROM sales.orders o WHERE o.region = '{}' AND o.id = $1"
    for region in ("a", "b", "c"):
        described = await orders.mod.describe_pgwire_statement(
            ClientStatement(sql.format(region)), "analyst"
        )
        assert set(described.parameters) <= {1}
        plan = await orders.mod.plan_pgwire_statement(described.governed, [7], deliver=None)
    assert plan.exec_params == [7, "c"]
    assert orders.calls["govern"] == 2


async def test_an_explain_describes_the_text_it_was_given(orders):
    sql = "SELECT o.id FROM sales.orders o WHERE o.id = {}"
    for value in (1, 2, 3):
        await _sql(orders, sql.format(value))
    plan = await _sql(orders, sql.format(4), explain=False)
    assert "= 4" in plan.sql and not plan.exec_params


async def test_a_role_s_shape_is_never_another_s(orders):
    state = orders.state
    state.roles["clerk"] = {**state.roles["analyst"], "id": "clerk"}
    state.contexts["clerk"] = state.contexts["analyst"]
    state.rls_contexts["clerk"] = state.rls_contexts["analyst"]
    for value in (1, 2, 3):
        await _sql(orders, f"SELECT o.id FROM sales.orders o WHERE o.id = {value}")
    plan = await _sql(orders, "SELECT o.id FROM sales.orders o WHERE o.id = 4", "clerk")
    assert not plan.exec_params and orders.calls["govern"] == 3


async def test_a_new_schema_generation_proves_the_shape_again(orders):
    for value in (1, 2, 3):
        await _sql(orders, f"SELECT o.id FROM sales.orders o WHERE o.id = {value}")
    orders.state.schema_version += 1
    plan = await _sql(orders, "SELECT o.id FROM sales.orders o WHERE o.id = 4")
    assert not plan.exec_params and orders.calls["govern"] == 3


# -- the compiled stage: a statement whose language names no value to bind (SPARQL) ---------------


async def _built(p, sql, role="analyst"):
    """``sql`` as the SPARQL surface hands its statement to the pipeline."""
    from tests.sql_text import entry_statement

    from provisa.compiler.directives import NO_CACHE_HINT

    entry = dataclasses.replace(entry_statement(sql, []), by_shape=True)
    return await p.mod._govern_and_route_compiled(
        entry, role, cache_hint=NO_CACHE_HINT, sdl_joins=False
    )


def test_the_sparql_surface_hands_its_statement_by_its_shape():
    from provisa.api.rest import sparql_router

    source = inspect.getsource(sparql_router._admitted)
    assert "dataclasses.replace(entry_statement(semantic, []), by_shape=True)" in source


async def test_a_built_statement_is_governed_once_for_n_values(orders, monkeypatch):
    from provisa.audit import pipeline as audit
    from provisa.audit.context import audit_identity_scope

    sent: list[str] = []
    real = audit.begin_audit
    monkeypatch.setattr(
        audit, "begin_audit", lambda sql, *a, **k: sent.append(sql) or real(sql, *a, **k)
    )
    sql = "SELECT o.id FROM sales.orders AS o WHERE o.region = '{}' AND o.id > {} LIMIT 5"
    asked = [("a", 1), ("b", 2), ("it''s", 3), ("$1", 4)]
    with audit_identity_scope("alice", "sparql"):
        plans = [await _built(orders, sql.format(*values)) for values in asked]
    assert orders.calls["govern"] == 2
    assert [p.exec_params or [] for p in plans] == [[], ["b", 2], ["it's", 3], ["$1", 4]]
    assert len({p.sql for p in plans[1:]}) == 1
    assert sent == [sql.format(*values) for values in asked]


async def test_a_kept_built_statement_is_read_by_its_shape_once(orders, tree_work):  # noqa: F811
    """REQ-2403: the surface keeps its statement for a query asked again, and the repeat neither
    copies nor renders it. A model rebuilt since reads it again."""
    from tests.sql_text import entry_statement

    from provisa.compiler.directives import NO_CACHE_HINT

    entry = entry_statement("SELECT o.id FROM sales.orders AS o WHERE o.id = 7", [])
    entry = dataclasses.replace(entry, by_shape=True)
    tree_work.trees.append(entry.tree)

    async def _work() -> int:
        before = tree_work.copies + tree_work.renders
        await orders.mod._govern_and_route_compiled(
            entry, "analyst", cache_hint=NO_CACHE_HINT, sdl_joins=False
        )
        return tree_work.copies + tree_work.renders - before

    assert await _work() > 0
    assert [await _work() for _ in range(3)] == [0, 0, 0]
    orders.state.schema_version += 1
    assert await _work() > 0


async def test_a_built_statement_s_deciding_value_stays_in_it(orders):
    for value in (1, 2, 3):
        plan = await _built(orders, f"SELECT o.id FROM sales.orders AS o LIMIT {value}")
        assert not plan.exec_params and f"LIMIT {value}" in plan.sql
    assert orders.calls["govern"] == 3


# -- what is read of a value after the plan is found ----------------------------------------------


@pytest.mark.parametrize("ask", [_sql, _built])
async def test_filters_and_masks_hold_on_both_stages(orders, ask):
    """A masked column is answered masked, and the filter reads each caller's session."""
    from provisa.compiler.rls import RLSContext
    from provisa.core.request_context import current_session_vars
    from provisa.security.masking import MaskingRule, MaskType

    _columns(
        p=orders,
        rls=RLSContext(rules={1: "region = current_setting('provisa.region')"}),
        masks={
            (1, "analyst"): {
                "amount": (MaskingRule(mask_type=MaskType.constant, value=0), "numeric")
            }
        },
    )
    sql = "SELECT o.id, o.amount FROM sales.orders AS o WHERE o.id = {}"
    token = current_session_vars.set({"region": "EU"})
    try:
        eu = [await ask(orders, sql.format(v)) for v in (1, 2, 3)]
        current_session_vars.set({"region": "US"})
        us = await ask(orders, sql.format(4))
    finally:
        current_session_vars.reset(token)
    by_shape = [(p.exec_params, p.sql) for p in eu[1:]]
    assert len({sql for _params, sql in by_shape}) == 1
    assert "'US'" in us.sql and "'EU'" not in us.sql and "'US'" not in eu[2].sql
    for plan, value, region in ((eu[1], "2", "EU"), (eu[2], "3", "EU"), (us, "4", "US")):
        own_text = eu[0].sql.replace("id = 1", f"id = {value}").replace("'EU'", f"'{region}'")
        assert spelled(plan.sql, {1: value}) == own_text


async def test_the_approval_hook_is_asked_of_every_request(orders, monkeypatch):
    asked: list = []

    real = orders.mod._approval_stage

    async def _stage(*args, **kwargs):
        asked.append(1)
        return await real(*args, **kwargs)

    monkeypatch.setattr(orders.mod, "_approval_stage", _stage)
    for value in (1, 2, 3, 4):
        await _built(orders, f"SELECT o.id FROM sales.orders AS o WHERE o.id = {value}")
    assert len(asked) == 4


async def test_two_values_that_route_differently_do(orders, monkeypatch):
    """A junction's type column: one type's reads are answered from that type's view
    (``mv.view_reinject`` reads the literal) and another's are not."""
    ctx = orders.state.contexts["analyst"]
    meta = ctx.tables["orders"]
    via = JunctionMeta(
        table=meta,
        source_columns=("id",),
        target_columns=("id",),
        source_types=(("integer", "integer"),),
        target_types=(("integer", "integer"),),
        type_column="region",
        type_value="EU",
        label_source="column",
    )
    ctx.joins = {
        ("Orders", "eu"): JoinMeta("id", "id", "integer", "integer", meta, "many-to-many", via=via)
    }
    routed: list[str] = []

    def _by_value(exec_tree, *args, **kwargs):
        routed.append("view" if "'EU'" in exec_tree.sql() else "source")
        return object() if routed[-1] == "view" else None

    monkeypatch.setattr(orders.mod, "_view_answering", _by_value)
    sql = "SELECT o.id FROM sales.orders o WHERE o.region = '{}'"
    for region in ("US", "FR", "EU", "DE"):
        plan = await _sql(orders, sql.format(region))
        assert f"'{region}'" in plan.sql and not plan.exec_params
    assert routed == ["source", "source", "view", "source"]


async def test_a_live_only_table_s_conditions_stay_in_the_text(orders, monkeypatch):
    """The engine's read of one is cut from the statement with its values in it, and refused where
    a condition holds none (``federation.live_only.cut``)."""
    from provisa.core import source_registry

    monkeypatch.setattr(source_registry, "is_live_only", lambda kind: kind == "postgresql")
    for value in (1, 2, 3):
        plan = await _sql(orders, f"SELECT o.id FROM sales.orders o WHERE o.id = {value}")
        assert f"= {value}" in plan.sql and not plan.exec_params


async def test_one_value_s_answer_is_never_another_s(pipe):  # noqa: F811
    """The response cache holds an answer for the statement and its values, whoever wrote them."""
    _columns(p=pipe)
    pipe.state.federation_engine = _Source(lambda sql, params: [(f"{sql}|{params}",)])
    sql = "-- @provisa cache=true\nSELECT o.id FROM sales.orders o WHERE o.id = {}"
    answers = {}
    for value in (1, 2, 3, 4):
        plan, result = await _raw(pipe, sql.format(value), None)
        assert plan.route == Route.DIRECT, value
        answers[value] = result.rows
    assert len({str(rows) for rows in answers.values()}) == 4
    for value in (2, 3, 4):
        plan, result = await _raw(pipe, sql.format(value), None)
        assert plan.route == Route.CACHE and result.rows == answers[value]


# -- a model rebuild that ends while a shape is read, proven or governed --------------------------

_BY_ID = "SELECT o.id FROM sales.orders o WHERE o.id = {}"


def _rebuilt(p, filters="region = 'EU'") -> None:
    """A rebuild, as it ends: a new row filter, then the generation moved."""
    from provisa.compiler.rls import RLSContext

    p.state.rls_contexts["analyst"] = RLSContext(rules={1: filters})
    p.state.schema_version += 1


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize("step", ["operands", "split", "lifted_tree"])
async def test_a_rebuild_while_a_shape_is_read_leaves_no_old_filter(orders, monkeypatch, ask, step):
    """The plan of the request the rebuild overtook is its own; every later one is filtered."""
    real = getattr(statement_shape, step)
    done = []

    def then_rebuilt(*args):
        found = real(*args)
        if not done and orders.calls["govern"]:
            done.append(1)
            _rebuilt(orders)
        return found

    monkeypatch.setattr(statement_shape, step, then_rebuilt)
    plans = [await ask(orders, _BY_ID.format(v)) for v in range(1, 9)]
    if step == "lifted_tree" and ask is _sql or step != "lifted_tree" and ask is _built:
        assert not done  # a step of the other stage
        return
    assert done and all("'EU'" in plan.sql for plan in plans[2:]), [p.sql for p in plans]


async def test_a_rebuild_on_another_thread_while_a_second_value_is_read(orders, monkeypatch):
    """The rebuild runs on its own thread behind the rebuild flag, as the app's loop and a pgwire
    connection's are two, and is over before the second value is planned."""
    import threading

    from provisa.pgwire import governed_plan

    building = threading.Event()
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", building.is_set)
    real = statement_shape.operands
    done = []

    def rebuild():
        building.set()
        _rebuilt(orders)
        building.clear()

    def operands(*args):
        if not done:
            done.append(1)
            thread = threading.Thread(target=rebuild)
            thread.start()
            thread.join()
        return real(*args)

    monkeypatch.setattr(statement_shape, "operands", operands)
    plans = [await _sql(orders, _BY_ID.format(v)) for v in range(1, 9)]
    assert done and all("'EU'" in plan.sql for plan in plans[2:]), [p.sql for p in plans]


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize("proof_passes", [True, False])
async def test_a_rebuild_during_the_proof_leaves_no_old_filter(
    orders, monkeypatch, ask, proof_passes
):
    from provisa.compiler import stage2

    real = stage2.govern
    done = []

    def rebuild_meanwhile(tree, *args, **kwargs):
        out = real(tree, *args, **kwargs)
        if "$1" in tree.sql(dialect="postgres") and not done:
            done.append(1)
            _rebuilt(orders)
            if not proof_passes:
                return out.limit(77)
        return out

    monkeypatch.setattr(stage2, "govern", rebuild_meanwhile)
    for value in (1, 2):
        await ask(orders, _BY_ID.format(value))
    assert done
    for value in (2, 1, 3, 4, 5):
        plan = await ask(orders, _BY_ID.format(value))
        assert "'EU'" in plan.sql, f"value {value}: {plan.sql}"


async def test_a_rebuild_before_the_first_statement_is_governed_leaves_no_old_filter(
    orders, monkeypatch
):
    """The one step a statement awaits between taking its surface and looking its plan up."""
    real = orders.mod.resolve_trace_scope
    done = []

    async def then_rebuilt(*args, **kwargs):
        await real(*args, **kwargs)
        if not done:
            done.append(1)
            _rebuilt(orders)

    monkeypatch.setattr(orders.mod, "resolve_trace_scope", then_rebuilt)
    await _sql(orders, _BY_ID.format(1))
    assert done and "'EU'" in (await _sql(orders, _BY_ID.format(1))).sql


async def test_a_statement_a_rebuild_overtook_is_not_current_at_its_execute(orders, monkeypatch):
    """A prepared statement's Execute governs it again, on the filter now in force."""
    from provisa.compiler import stage2

    real = stage2.govern
    done = []

    def rebuild_meanwhile(tree, *args, **kwargs):
        out = real(tree, *args, **kwargs)
        if not done:
            done.append(1)
            _rebuilt(orders)
        return out

    monkeypatch.setattr(stage2, "govern", rebuild_meanwhile)
    overtaken = await orders.mod.govern_statement(_BY_ID.format(1), "analyst")
    assert not orders.mod.governed_statement_is_current(overtaken, orders.state)
    again = await orders.mod.govern_statement(_BY_ID.format(1), "analyst")
    assert orders.mod.governed_statement_is_current(again, orders.state)
    assert "'EU'" in again.governed_semantic


@pytest.mark.parametrize("ask", [_sql, _built])
async def test_a_statement_governed_during_a_rebuild_is_not_kept_for_its_session(
    orders, monkeypatch, ask
):
    """The generation has moved and the rebuild still lowers view bodies; it ends while the
    statement is governed. Neither the statement nor its form for the caller's session is kept."""
    from provisa.compiler import stage2
    from provisa.compiler.rls import RLSContext
    from provisa.core.request_context import current_session_vars
    from provisa.pgwire import governed_plan

    rebuilding = [True]
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: rebuilding[0])
    orders.state.rls_contexts["analyst"] = RLSContext(
        rules={1: "region = current_setting('provisa.region')"}
    )
    real = stage2.govern

    def half_built(tree, *args, **kwargs):
        out = real(tree, *args, **kwargs)
        if rebuilding[0]:
            rebuilding[0] = False
            return out.limit(77)
        return out

    monkeypatch.setattr(stage2, "govern", half_built)
    token = current_session_vars.set({"region": "EU"})
    try:
        overtaken, again = [await ask(orders, _BY_ID.format(1)) for _ in range(2)]
    finally:
        current_session_vars.reset(token)
    assert "LIMIT 77" in overtaken.sql
    assert "LIMIT 77" not in again.sql and "'EU'" in again.sql


# -- an expression the engine reads by how it is written ------------------------------------------


def _duck():
    import duckdb

    db = duckdb.connect()
    # Not UTC: a value read in the session's zone would show it.
    db.execute("SET TimeZone = 'America/Sao_Paulo'")
    for schema in ("sales", "public"):
        db.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
        db.execute(
            f"CREATE TABLE {schema}.orders (id int, region varchar, code varchar,"
            f" amount decimal(10,2), placed date, kind int, {MOMENT_COLUMNS})"
        )
        db.execute(f"INSERT INTO {schema}.orders VALUES {TABLE_ROWS}")
    return db


_HAS = "EXISTS (SELECT 1 FROM sales.orders p WHERE p.id = o.id AND p.region = '{0}')"
_MOST = "(SELECT max(p.id) FROM sales.orders p WHERE p.region = '{0}' AND p.kind = o.kind)"
_COUNT = "count(*) FILTER (WHERE o.region = '{0}')"


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT {_HAS} AS h, count(*) AS n FROM sales.orders AS o GROUP BY {_HAS}",
        f"SELECT DISTINCT o.kind, {_MOST} AS m FROM sales.orders AS o ORDER BY {_MOST}",
        f"SELECT DISTINCT {_COUNT} AS n FROM sales.orders AS o ORDER BY {_COUNT}",
        f"SELECT o.kind, {_COUNT} AS n FROM sales.orders AS o GROUP BY o.kind",
        f"SELECT * FROM (SELECT {_HAS} AS h FROM sales.orders AS o GROUP BY {_HAS}) AS t",
        # No name of its own: the engine names the column by the expression's text.
        f"SELECT {_COUNT} FROM sales.orders AS o",
        f"SELECT {_HAS}, o.id FROM sales.orders AS o",
        f"SELECT * FROM (SELECT {_COUNT} FROM sales.orders AS o) AS t",
    ],
)
async def test_a_kept_statement_answers_as_its_text_does(orders, ask, sql):
    """Its rows, and the names its columns have."""
    orders.state.roles["analyst"]["capabilities"] = ["ignore_relationships"]
    db = _duck()

    def answered(text, values):
        ran = db.execute(text, values)
        return [column[0] for column in ran.description], sorted(map(str, ran.fetchall()))

    for value in ("a", "b", "c", "a"):
        text = sql.format(value)
        plan = await ask(orders, text)
        names, rows = answered(plan.sql, plan.exec_params or [])
        own_names, own_rows = answered(text, [])
        assert rows == own_rows, value
        assert not any("$" in name for name in names), names
        if "AS t" not in sql:
            assert len(names) == len(own_names)
            assert [n for n in names if value in n] == [n for n in names if "'" in n]


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize("form", sorted(FORMS.keys() - NOT_DUCKDB))
async def test_every_form_answers_as_its_text_does(orders, ask, form):
    """Repeated, grouped, ordered, windowed, combined: DuckDB answers each as it is written."""
    orders.state.roles["analyst"]["capabilities"] = ["ignore_relationships"]
    db = _duck()

    def answered(plan):
        ran = db.execute(plan.sql, plan.exec_params or [])
        return [column[0] for column in ran.description], sorted(map(str, ran.fetchall()))

    for values in ASKED:
        sql = FORMS[form].format(*values)
        own = answered(await on_its_own_text(orders, ask, sql))
        assert answered(await ask(orders, sql)) == own, values


@pytest.mark.parametrize(
    ("form", "bound"),
    [
        ("ordinal_once", ["b"]),
        ("alias_once_ordered", ["b"]),
        ("order_by_expr", ["b"]),
        ("union_all_same", ["b", "b"]),
        ("cte_two", ["b", "b"]),
        ("having_ids", [2]),
        ("ordinal_two_same", None),
        ("ordinal_having", None),
        ("cte_ordinal_having", None),
        ("where_in_ordinal_two_same", None),
    ],
)
async def test_a_value_is_bound_where_its_expression_stands_once(orders, form, bound):
    orders.state.roles["analyst"]["capabilities"] = ["ignore_relationships"]
    for values in ASKED[:2]:
        plan = await _sql(orders, FORMS[form].format(*values))
    assert (plan.exec_params or None) == bound


async def test_an_aggregate_s_named_condition_is_bound(orders):
    sql = f"SELECT o.kind, {_COUNT} AS n FROM sales.orders o GROUP BY o.kind"
    plans = [await _sql(orders, sql.format(value)) for value in ("a", "b", "c")]
    assert orders.calls["govern"] == 2
    assert [plan.exec_params for plan in plans[1:]] == [["b"], ["c"]]


# -- every form a value is written in: bound, it is the statement its text is ----------------------


def _spelled_back(plan) -> str:
    values = {
        n: "'" + v.replace("'", "''") + "'" if isinstance(v, str) else str(v)
        for n, v in enumerate(plan.exec_params or [], 1)
    }
    return spelled(plan.sql, values)


@pytest.mark.parametrize(
    "where",
    [
        "o.id = {}",
        "o.id =- {}",
        "o.id = - {}",
        "o.id = -{}",
        "o.id = - -{}",
        "o.id = {}::text::int",
        "o.id = ({})",
        "o.id = +{}",
        "o.id = {} /* ' */ AND o.region = 'x'",
        "o.id = {} -- it's\n AND o.region = 'x'",
        "o.id = {}\r\n AND o.region = 'a''b'",
        "o.region = 'a' 'b{}'",
        "o.region = 'a'\n'b{}'",
        "o.region = N'{}'",
        "o.region = U&'{}'",
        "o.region = '{}' COLLATE \"C\"",
        "o.region = '{}' || 'x'",
        "o.region = 'é{}ü'",
        "o.region = '$1{}'",
        "o.region = '--{}'",
        "o.region = '/*{}*/'",
        "o.region = '%{}:x?'",
        "o.id IN ({}, {})",
        "o.id IN ({}) AND o.id NOT IN (1,2)",
        "o.id BETWEEN -{} AND {}",
        "o.id BETWEEN SYMMETRIC {} AND 1",
        "{} = o.id",
        "o.id = {} OR o.id = {}",
        "o.id <> {}",
        "NOT (o.id = {})",
        "(o.id = {}) IS TRUE",
        "(o.id = {}) = true",
        "o.amount = {}.50",
        "o.amount > -{}.5",
        "o.amount = .{}",
        "o.amount = {}.",
        "o.id = {}e0",
        "o.region = {}",
        "o.id = '{}'",
        "o.region ~ '{}'",
        "o.region LIKE '{}%'",
        "o.id = ANY(ARRAY[{}])",
        "(o.id, o.kind) = ({}, 1)",
        "o.id = {} % 2",
        "o.id = {} IS NULL",
        "o.id IN (SELECT p.id FROM sales.orders p WHERE p.region = 'r{}' AND p.id <> {})",
    ],
)
async def test_the_bound_statement_is_the_one_written(orders, where):
    orders.state.roles["analyst"]["capabilities"] = ["ignore_relationships"]

    async def governed(sql, **how):
        try:
            return _spelled_back(await _sql(orders, sql, **how))
        except Exception as refused:  # noqa: BLE001 -- compared: a refusal is the text's own too
            return type(refused).__name__

    for value in (1, 2, 3, 4):
        sql = "SELECT o.id FROM sales.orders o WHERE " + where.replace("{}", str(value))
        assert (await governed(sql, explain=False)).endswith(await governed(sql)), value


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize(
    "where",
    [
        "o._name_ = '{0}'",
        "o.region = '{0}' OR o._name_ = '{0}'",
        "o._name_ = '{0}' OR o.region = '{0}'",
        "o.region = '{0}' AND o._domain_ <> '{0}'",
        "o._domain_ IN ('{0}', 'x') AND o.region = '{0}'",
        "o.region = '{0}' AND '{0}' = 'orders'",
    ],
)
async def test_a_value_compared_with_a_name_or_a_constant_is_its_own_statement_s(
    orders, ask, where
):
    """One value written where a column decides and where it is bound (REQ-1877)."""

    async def outcome(made):
        try:
            return _spelled_back(await made)
        except Exception as refused:  # noqa: BLE001 -- compared: a refusal is the text's own too
            return f"{type(refused).__name__}: {refused}"

    for value in ("foo", "bar", "baz", "orders", "sales", "Orders", "sales_analytics", "qq"):
        sql = f"SELECT o.id FROM sales.orders AS o WHERE {where.format(value)}"
        own = await outcome(on_its_own_text(orders, ask, sql))
        assert await outcome(ask(orders, sql)) == own, value


# -- a date or a timestamp is a value too (REQ-1877, amended 2026-12-14) -------------------------

_DAY = datetime.date
_AT = datetime.datetime
_ID = "550e8400-e29b-41d4-a716-44665544000{}"


def test_a_typed_literal_is_one_value_of_its_own_kind():
    text = split(
        "SELECT 1 FROM t WHERE d = DATE '2024-01-01' AND e IN (timestamp '2024-01-01 10:00:00',"
        " DATE  '2024-01-02') AND f BETWEEN DATE '2024-01-01' AND '2024-02-01' AND g = x.date",
        "sql",
    )
    assert text is not None
    assert [value_of(token) for token in text.tokens] == [
        statement_shape.Typed("date", "2024-01-01"),
        statement_shape.Typed("timestamp", "2024-01-01 10:00:00"),
        statement_shape.Typed("date", "2024-01-02"),
        statement_shape.Typed("date", "2024-01-01"),
        "2024-02-01",
    ]
    assert text.text(range(5)).endswith("e IN ($2, $3) AND f BETWEEN $4 AND $5 AND g = x.date")
    plain = split("SELECT 1 FROM t WHERE d = '2024-01-01'", "sql")
    typed = split("SELECT 1 FROM t WHERE d = DATE '2024-01-01'", "sql")
    stamp = split("SELECT 1 FROM t WHERE d = TIMESTAMP '2024-01-01'", "sql")
    assert plain and typed and stamp
    assert len({plain.key(), typed.key(), stamp.key()}) == 3


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1 FROM t WHERE d = DATE'2024-01-01'",
        "SELECT 1 FROM t WHERE d = DATE /* c */ '2024-01-01'",
    ],
)
def test_a_typed_literal_in_another_spelling_keeps_its_statement_per_text(sql):
    assert split(sql, "sql") is None


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize(
    ("where", "values", "bound"),
    [
        (
            "o.placed = '{}'",
            ["2024-01-01", "2024-01-02", "2024-02-29", "0001-01-01"],
            [_DAY(2024, 1, 2), _DAY(2024, 2, 29), _DAY(1, 1, 1)],
        ),
        (
            "o.placed >= DATE '{}'",
            ["2024-01-01", "2024-01-02", "2024-12-31"],
            [_DAY(2024, 1, 2), _DAY(2024, 12, 31)],
        ),
        (
            "o.stamp > '{}'",
            [
                "2024-01-01 10:00:00",
                "2024-01-01T10:00:00.5",
                "2024-01-02",
                "2024-01-01 23:59:59.999999",
            ],
            [
                _AT(2024, 1, 1, 10, 0, 0, 500000),
                _AT(2024, 1, 2),
                _AT(2024, 1, 1, 23, 59, 59, 999999),
            ],
        ),
        (
            "o.stamp <= TIMESTAMP '{}'",
            ["2024-01-01 10:00:00", "2024-01-01 11:00:00", "2024-01-03"],
            [_AT(2024, 1, 1, 11), _AT(2024, 1, 3)],
        ),
        (
            "o.stamp < DATE '{}'",
            ["2024-01-01", "2024-01-02", "2024-01-03"],
            [_AT(2024, 1, 2), _AT(2024, 1, 3)],
        ),
    ],
)
async def test_a_date_or_a_timestamp_is_bound_as_its_column_s_type(
    orders, ask, where, values, bound
):
    """Statements that differ only in it share one plan, proven once."""
    sql = "SELECT o.id FROM sales.orders AS o WHERE " + where
    plans = [await ask(orders, sql.format(value)) for value in values]
    assert orders.calls["govern"] == 2
    assert not plans[0].exec_params and len({plan.sql for plan in plans[1:]}) == 1
    assert [plan.exec_params for plan in plans[1:]] == [[value] for value in bound]
    assert all(type(p.exec_params[0]) is type(value) for p, value in zip(plans[1:], bound))


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize(
    ("where", "values"),
    [
        (
            "o.instant >= '{}'",
            ["2024-01-01 10:00:00+05", "2024-01-01T01:00:00Z", "2024-01-01 06:00:00-01:30"],
        ),
        ("o.ref = '{}'", [_ID.format(1), _ID.format(2), _ID.format(3).upper()]),
    ],
)
async def test_an_instant_or_a_uuid_stays_in_the_text(orders, ask, where, values):
    """Not every engine's driver binds a uuid or an aware datetime yet: each statement is planned
    on its own text, with its value written in it."""
    sql = "SELECT o.id FROM sales.orders AS o WHERE " + where
    plans = [await ask(orders, sql.format(value)) for value in values]
    assert orders.calls["govern"] == len(values)
    for plan, value in zip(plans, values):
        assert not plan.exec_params and value in plan.sql, plan.sql


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize(
    ("where", "asked", "odd"),
    [
        ("o.placed = '{}'", ("2024-01-01", "2024-01-02"), "today"),
        ("o.placed = '{}'", ("2024-01-01", "2024-01-02"), "infinity"),
        ("o.placed = '{}'", ("2024-01-01", "2024-01-02"), "epoch"),
        ("o.placed = '{}'", ("2024-01-01", "2024-01-02"), "2024-1-1"),
        ("o.placed = '{}'", ("2024-01-01", "2024-01-02"), "01/02/2024"),
        ("o.placed = '{}'", ("2024-01-01", "2024-01-02"), "20240103"),
        ("o.placed = '{}'", ("2024-01-01", "2024-01-02"), "2024-02-30"),
        ("o.placed = '{}'", ("2024-01-01", "2024-01-02"), "2024-01-03 10:00:00"),
        ("o.placed = '{}'", ("2024-01-01", "2024-01-02"), " 2024-01-03"),
        ("o.placed = DATE '{}'", ("2024-01-01", "2024-01-02"), "today"),
        ("o.placed = DATE '{}'", ("2024-01-01", "2024-01-02"), "2024-01-03 10:00:00"),
        ("o.stamp = '{}'", ("2024-01-01 10:00:00", "2024-01-02 10:00:00"), "now"),
        ("o.stamp = '{}'", ("2024-01-01 10:00:00", "2024-01-02 10:00:00"), "2024-01-03 10:00"),
        (
            "o.stamp = '{}'",
            ("2024-01-01 10:00:00", "2024-01-02 10:00:00"),
            "2024-01-03 10:00:00+05",
        ),
        ("o.stamp = '{}'", ("2024-01-01 10:00:00", "2024-01-02 10:00:00"), "2024-01-03 10:00:00Z"),
        (
            "o.stamp = '{}'",
            ("2024-01-01 10:00:00", "2024-01-02 10:00:00"),
            "2024-01-03 10:00:00.1234567",
        ),
        ("o.stamp = '{}'", ("2024-01-01 10:00:00", "2024-01-02 10:00:00"), "2024-01-03 24:00:00"),
        ("o.stamp = '{}'", ("2024-01-01 10:00:00", "2024-01-02 10:00:00"), "2024-01-03 23:59:60"),
        (
            "o.stamp = TIMESTAMP '{}'",
            ("2024-01-01 10:00:00", "2024-01-02 10:00:00"),
            "2024-01-03 10:00:00+05",
        ),
        (
            "o.instant = '{}'",
            ("2024-01-01 10:00:00+05", "2024-01-02 10:00:00+05"),
            "2024-01-03 10:00:00",
        ),
        ("o.instant = '{}'", ("2024-01-01 10:00:00+05", "2024-01-02 10:00:00+05"), "2024-01-03"),
        (
            "o.instant = '{}'",
            ("2024-01-01 10:00:00+05", "2024-01-02 10:00:00+05"),
            "2024-01-03 10:00:00+15",
        ),
        (
            "o.instant = '{}'",
            ("2024-01-01 10:00:00+05", "2024-01-02 10:00:00+05"),
            "2024-01-03 10:00:00 America/New_York",
        ),
        ("o.ref = '{}'", (_ID.format(1), _ID.format(2)), "550e8400e29b41d4a716446655440003"),
        ("o.ref = '{}'", (_ID.format(1), _ID.format(2)), "{550e8400-e29b-41d4-a716-446655440003}"),
    ],
)
async def test_a_moment_read_by_a_setting_or_unlike_on_engines_stays_in_the_text(
    orders, ask, where, asked, odd
):
    sql = "SELECT o.id FROM sales.orders AS o WHERE " + where
    for value in asked:
        await ask(orders, sql.format(value))
    plan = await ask(orders, sql.format(odd))
    assert not plan.exec_params and odd in plan.sql


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize(
    "where",
    [
        "o.instant = '2024-01-0{} 10:00:00'",
        "o.instant = DATE '2024-01-0{}'",
        "o.instant = TIMESTAMP '2024-01-0{} 10:00:00+05'",
        "o.placed = TIMESTAMP '2024-01-0{} 00:00:00'",
        "o.region = DATE '2024-01-0{}'",
        "o.region = '2024-01-0{}'::date",
    ],
)
async def test_a_moment_no_engine_reads_alike_is_never_bound(orders, ask, where):
    for value in (1, 2, 3):
        plan = await ask(orders, "SELECT o.id FROM sales.orders AS o WHERE " + where.format(value))
        assert not plan.exec_params, plan.sql
    assert orders.calls["govern"] == 3


def test_a_moment_of_a_column_another_source_type_holds_is_not_bound():
    from provisa.compiler.result_shape import registered_type

    def of(registered):
        return statement_shape._operand_of(registered, "postgresql", ENGINE)

    assert of(registered_type("date", None)) == statement_shape.Operand("date")
    assert of(registered_type("timestamp", "timestamp(3) without time zone")) is not None
    # Not every engine's driver binds an aware datetime or a uuid yet.
    assert of(registered_type("timestamptz", "timestamp with time zone")) is None
    assert of(registered_type("timestamptz", None)) is None
    assert of(registered_type("uuid", "uuid")) is None
    assert of(registered_type("uuid", None)) is None
    # Oracle's DATE holds a time; a uuid as char(36) compares as text.
    assert of(registered_type("timestamp", "date")) is None
    assert of(registered_type("uuid", "char(36)")) is None
    assert of(registered_type("date", "varchar")) is None


@pytest.mark.parametrize("ask", [_sql, _built])
@pytest.mark.parametrize("form", sorted(MOMENT_FORMS))
async def test_every_moment_form_answers_as_its_text_does(orders, ask, form):
    """A DuckDB source on the DuckDB engine, in a session not on UTC: rows, or the refusal, of
    each value's own text, on and beyond the edges of other engines' date types too."""
    orders.state.source_types["pg"] = "duckdb"
    orders.state.federation_engine = _Engine("duckdb")
    db = _duck()
    db.execute(f"INSERT INTO sales.orders VALUES {EDGE_ROWS}")

    async def answered(plan):
        try:
            made = await plan
            ran = db.execute(made.sql, made.exec_params or [])
            return sorted(map(str, ran.fetchall()))
        except Exception as refused:  # noqa: BLE001 -- compared: a refusal is the text's own too
            return type(refused).__name__

    for values in (*ASKED_MOMENTS, *EDGE_MOMENTS):
        sql = MOMENT_FORMS[form].format(*values)
        own = await answered(on_its_own_text(orders, ask, sql))
        assert await answered(ask(orders, sql)) == own, values
