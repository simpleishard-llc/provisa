# Copyright (c) 2026 Kenneth Stott
# Canary: 2e9b6d41-7c3a-4f85-a1d0-8b5e3c7f9a26
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A GraphQL request is audited like every other transport's (REQ-074/REQ-1386).

``/data/graphql`` produced no ``query_audit_log`` row at all. Each request now hands one record to
the audit writer — a query, a query answered from its cached plan, a mutation, a refused request —
and the response does not wait for the INSERT.
"""

# Requirements: REQ-074, REQ-1386

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest
from fastapi.responses import JSONResponse

from tests.sql_text import compiled_query
from provisa.audit.context import audit_identity_scope
from provisa.api.data.endpoint import _streamed_answer as _real_streamed_answer
from provisa.audit.graphql import document_table_ids
from provisa.compiler.sql_types import CompilationContext, JoinMeta, TableMeta
from tests.unit.test_graphql_plan_cache import _endpoint_harness
from tests.helpers import stand_in_plan
from tests.timed_answers import untimed


def _table(table_id: int, name: str, type_name: str) -> TableMeta:
    return TableMeta(
        table_id=table_id,
        field_name=name,
        type_name=type_name,
        source_id="sales-pg",
        catalog_name="sales_pg",
        schema_name="public",
        table_name=name,
    )


_ORDERS = _table(7, "orders", "Orders")
_CUSTOMERS = _table(9, "customers", "Customers")
_CTX = CompilationContext(
    tables={"orders": _ORDERS, "customers": _CUSTOMERS},
    joins={
        ("Orders", "customer"): JoinMeta(
            source_column="customer_id",
            target_column="id",
            source_column_type="integer",
            target_column_type="integer",
            target=_CUSTOMERS,
            cardinality="many-to-one",
        )
    },
)


@pytest.fixture(scope="module")
def served_app():
    """The real application, with a route raising whatever ``fail_with`` holds: what a client is
    answered for an error raised out of a route."""
    from provisa.api.app import create_app

    app = create_app()
    app.state.fail_with = None

    @app.get("/_failure_probe")
    async def _probe():  # pyright: ignore[reportUnusedFunction]
        raise app.state.fail_with

    return app


@pytest.fixture
def audited(served_app, monkeypatch):
    """The endpoint harness with a tenant database, an acting principal and the audit rows the
    writer inserted. ``rows()`` waits for the writer; ``gate`` holds the INSERT back."""
    from provisa.audit.writer import audit_writer_status, flush_audit
    from provisa.encryption import NullEncryption

    written: list[dict] = []
    gate = threading.Event()
    gate.set()

    async def _log_queries(pool, batch):
        assert gate.wait(10)
        written.extend(batch)

    monkeypatch.setattr("provisa.audit.query_log.log_queries", _log_queries)
    monkeypatch.setattr("provisa.encryption.runtime.encryption_service", NullEncryption)
    # The harness's compilation context and row-filter context are opaque stand-ins, so what the
    # role's governance enforced is stood in for too — as the tables it was asked about, which is
    # what this file checks the row carries (tests/unit/test_audit_provenance.py builds it for real).
    monkeypatch.setattr(
        "provisa.audit.provenance.enforced_for_request",
        lambda _state, _role, _ctx: lambda table_ids: {"tables": list(table_ids)},
    )
    harness = _endpoint_harness(monkeypatch, exception_handlers=served_app.exception_handlers)
    harness.state.tenant_db = object()
    harness.state.record_db = harness.state.tenant_db
    harness.state.hot_counts = None  # REQ-826: no Hot-count store; counting has its own tests
    # REQ-2077: no model store, so no role grant is marked used; marking has its own tests.
    harness.state.model_db = None
    harness.state.org_id = "acme"
    harness.state.contexts = {"analyst": _CTX}
    # The model's tables, which each row names its table ids by.
    harness.state.tables = [
        {"id": 7, "source_id": "sales-pg", "schema_name": "public", "table_name": "orders"},
        {"id": 9, "source_id": "sales-pg", "schema_name": "public", "table_name": "customers"},
    ]

    def call(*args, **kwargs):
        from provisa.core.request_context import reset_current_org, set_current_org

        # acme's request, bound as the org-routing middleware binds it (REQ-1266)
        token = set_current_org("acme")
        try:
            with audit_identity_scope("alice", "http"):
                return harness.call(*args, **kwargs)
        finally:
            reset_current_org(token)

    def rows() -> list[dict]:
        assert flush_audit(5.0), audit_writer_status()
        return written

    yield SimpleNamespace(call=call, rows=rows, gate=gate, harness=harness, written=written)
    gate.set()


def _facts(row: dict) -> tuple:
    return (
        row["tenant_id"],
        row["user_id"],
        row["role_id"],
        row["table_ids"],
        row["source"],
        row["status_code"],
        row["query_text_enc"].decode(),
    )


_QUERY = "{ orders { orderId customer { name } } }"


def test_a_query_produces_exactly_one_audit_row(audited):
    audited.call(_QUERY)
    assert [_facts(r) for r in audited.rows()] == [
        ("acme", "alice", "analyst", [7, 9], "http", 200, _QUERY)
    ]


def test_a_query_answered_from_its_cached_plan_is_audited_too(audited):
    audited.call(_QUERY)
    audited.call(_QUERY)
    assert audited.harness.calls["compile"] == 1  # the second request was a plan hit
    assert [_facts(r) for r in audited.rows()] == [
        ("acme", "alice", "analyst", [7, 9], "http", 200, _QUERY)
    ] * 2


def test_a_mutation_produces_exactly_one_audit_row(audited, monkeypatch):
    from graphql import parse

    from provisa.api.data import endpoint

    mutation = 'mutation { insert_orders(objects: [{region: "eu"}]) { affected_rows } }'

    async def _mutate(*args, **kwargs):
        return JSONResponse({"data": {"insert_orders": {"affected_rows": 1}}})

    monkeypatch.setattr(
        endpoint, "parse_query", lambda schema, query, variables=None, *, ctx: parse(query)
    )
    monkeypatch.setattr(endpoint, "_handle_mutation", _mutate)
    audited.call(mutation)
    assert [_facts(r) for r in audited.rows()] == [
        ("acme", "alice", "analyst", [7], "http", 200, mutation)
    ]


def test_a_refused_request_is_audited_with_its_status(audited, monkeypatch):
    from provisa.api.data import endpoint
    from provisa.api.errors import ApiError

    async def _refuse(*args, **kwargs):
        raise ApiError(403, "data.forbidden", "role may not read orders")

    monkeypatch.setattr(endpoint, "_handle_query", _refuse)
    with pytest.raises(ApiError):
        audited.call(_QUERY)
    assert [(r["status_code"], r["table_ids"]) for r in audited.rows()] == [(403, [7, 9])]


def test_a_vector_model_error_is_audited_with_the_400_it_answers(audited, monkeypatch):
    from provisa.api.data import endpoint
    from provisa.vector.registry import VectorModelError

    async def _refuse(*args, **kwargs):
        raise VectorModelError("Vector model 'mini' is not registered (allowlist).")

    monkeypatch.setattr(endpoint, "_handle_query", _refuse)
    with pytest.raises(VectorModelError):
        audited.call(_QUERY)
    assert [r["status_code"] for r in audited.rows()] == [400]


def _redis_unreachable() -> Exception:
    from redis.exceptions import ConnectionError as RedisConnectionError

    return RedisConnectionError("Error 61 connecting to localhost:6379. Connection refused.")


def _upstream_refusal() -> Exception:
    """An upstream service's own error, carrying the status that service answered Provisa with."""
    exc = RuntimeError("rate limited")
    exc.status_code = 429  # pyright: ignore[reportAttributeAccessIssue]
    return exc


def _conflict() -> Exception:
    from starlette.exceptions import HTTPException

    return HTTPException(409, "conflict")


def _write_refused() -> Exception:
    from provisa.compiler.write_admission import WriteNotSupported

    return WriteNotSupported("orders", "update")


@pytest.mark.parametrize(
    ("failure", "status"),
    [
        (_redis_unreachable, 500),
        (_upstream_refusal, 500),
        (_write_refused, 400),
        (_conflict, 409),
        (lambda: PermissionError("refused"), 403),
        (lambda: TimeoutError("out of time"), 504),
    ],
)
def test_a_failure_is_audited_with_the_status_the_client_is_sent(
    audited, served_app, monkeypatch, failure, status
):
    """redis-py's errors carry ``status_code = None``, which was recorded as the answer: the
    insert failed on NOT NULL and the row was never written. An attribute of the error is not what
    the client is sent; the app's handler for it is."""
    from fastapi.testclient import TestClient

    from provisa.api.data import endpoint

    exc = failure()

    async def _fail(*args, **kwargs):
        raise exc

    monkeypatch.setattr(endpoint, "_handle_query", _fail)
    served_app.state.fail_with = exc
    client = TestClient(served_app, raise_server_exceptions=False)
    assert client.get("/_failure_probe").status_code == status
    with pytest.raises(Exception):  # noqa: B017 - whichever error the case raises
        audited.call(_QUERY)
    assert [r["status_code"] for r in audited.rows()] == [status]


def test_a_refused_mutation_is_audited_as_the_403_it_answers(audited, monkeypatch):
    """A mutation's PermissionError reaches the app's handler as raised: 403, which the
    policy_denials report reads."""
    from graphql import parse

    from provisa.api.data import endpoint

    async def _refuse(*args, **kwargs):
        raise PermissionError("role may not write orders")

    monkeypatch.setattr(
        endpoint, "parse_query", lambda schema, query, variables=None, *, ctx: parse(query)
    )
    monkeypatch.setattr(endpoint, "_handle_mutation", _refuse)
    with pytest.raises(PermissionError):
        audited.call('mutation { insert_orders(objects: [{region: "eu"}]) { affected_rows } }')
    assert [r["status_code"] for r in audited.rows()] == [403]


def test_a_normalized_read_is_audited(audited, monkeypatch):
    from provisa.api.data import endpoint

    async def _normalized(*args, **kwargs):
        return JSONResponse({"normalized": {}})

    monkeypatch.setattr(endpoint, "_handle_normalized", _normalized)
    audited.call(_QUERY, x_provisa_normalized="true")
    assert [(r["status_code"], r["table_ids"]) for r in audited.rows()] == [(200, [7, 9])]


def test_opening_a_subscription_is_audited(audited, monkeypatch):
    from graphql import parse

    import provisa.api.data.subscription_sse as sse
    from provisa.api.data import endpoint

    subscription = "subscription { orders { orderId } }"

    async def _open(*args, **kwargs):
        return JSONResponse({"stream": "opened"})

    monkeypatch.setattr(
        endpoint, "parse_query", lambda schema, query, variables=None, *, ctx: parse(query)
    )
    monkeypatch.setattr(sse, "handle_subscription_sse", _open)
    audited.call(subscription)
    assert [_facts(r) for r in audited.rows()] == [
        ("acme", "alice", "analyst", [7], "http", 200, subscription)
    ]


def test_an_action_field_request_is_one_row_the_actions_governed_statement(audited, monkeypatch):
    """An action's rows are governed by a statement of their own, which is audited like a table
    read. That row IS the request's record: the request writes no second one."""
    from provisa.api.data import endpoint
    from provisa.audit.pipeline import PendingAudit, write_audit
    from provisa.audit.context import note_statement_audited

    async def _action_request(*args, **kwargs):
        # What action_governance._audit does when the action's governed statement has run.
        pending = PendingAudit(
            "alice",
            "http",
            "analyst",
            "SELECT * FROM send_invoice",
            [],
            0.0,
            1,
            {},
            language="sql",
        )
        await write_audit(pending, 200, audited.harness.state, route="engine", row_count=2)
        note_statement_audited()
        return JSONResponse({"data": {"send_invoice": [{"ok": True}, {"ok": True}]}})

    monkeypatch.setattr(endpoint, "_handle_query", _action_request)
    audited.call("{ send_invoice(id: 1) { ok } }")
    assert [(r["query_text_enc"].decode(), r["route"], r["row_count"]) for r in audited.rows()] == [
        ("SELECT * FROM send_invoice", "engine", 2)
    ]


@pytest.mark.parametrize("left", [True, False], ids=["a write's", "the pipeline's"])
def test_a_refusal_after_an_audited_statement_is_one_denial(audited, monkeypatch, left):
    """REQ-1386: a write refused after another statement of the request wrote its row is the
    request's row; so is a refusal the pipeline records of a statement the request runs (the
    approval hook's denial of an action's governed statement): one refusal is one row."""
    import sqlglot
    from graphql import parse

    from provisa.api.data import endpoint
    from provisa.audit.context import note_statement_audited
    from provisa.audit.pipeline import write_denial, write_refusals_recorded

    async def _refuse(*args, **kwargs):
        note_statement_audited()
        state = audited.harness.state
        if not left:
            await write_denial("SELECT * FROM send_invoice", "analyst", None, None, state)
            raise PermissionError("role may not call send_invoice")
        tree = sqlglot.parse_one("DELETE FROM orders")
        with write_refusals_recorded("DELETE FROM orders", "analyst", tree, None, state):
            raise PermissionError("role may not write orders")

    monkeypatch.setattr(
        endpoint, "parse_query", lambda schema, query, variables=None, *, ctx: parse(query)
    )
    monkeypatch.setattr(endpoint, "_handle_mutation", _refuse)
    mutation = "mutation { delete_orders { affected_rows } }"
    with pytest.raises(PermissionError):
        audited.call(mutation)
    assert [(r["query_text_enc"].decode(), r["status_code"]) for r in audited.rows()] == [
        (mutation, 403)
    ]


def test_a_query_records_the_rows_it_returned(audited):
    audited.call(_QUERY)
    (row,) = audited.rows()
    assert row["row_count"] == 1  # the harness's field returns one row


def test_a_response_cache_hit_records_the_cache_route(audited, monkeypatch):
    """The streamed answer (REQ-2399) over a pipeline whose rows the response cache keeps: the
    second request is answered from the kept parts, and its row names the cache and the rows."""
    import asyncio

    import fakeredis

    from provisa.api.data import endpoint
    from provisa.cache.parts import Keep
    from provisa.cache.store import RedisCacheStore
    from provisa.core.redis_factory import SharedRedis
    from provisa.pgwire import _pipeline
    from provisa.transpiler.router import Route

    plan = stand_in_plan(
        route=Route.ENGINE,
        sources=frozenset(),
        source_id="",
        dialect=None,
        route_reason="",
        sql="",
        cache_hit=None,
    )
    opened: list[int] = []

    async def _govern(*args, **kwargs):
        return plan

    async def _rows():
        yield [(1,), (2,)]

    async def _open(plan, state):
        opened.append(1)
        return _pipeline.PlanRows(["order_id"], None, _rows())

    async def _audited(*args, **kwargs):
        return None

    from provisa.compiler.sql_types import ColumnRef
    from tests.unit import test_graphql_plan_cache

    # The field's one column, which the rows hold (the encoder writes each by its column).
    monkeypatch.setattr(
        test_graphql_plan_cache,
        "_cq",
        lambda params: compiled_query(
            sql='SELECT "order_id" FROM "sales"."orders"',
            params=list(params),
            root_field="orders",
            columns=[ColumnRef(None, "order_id", "orderId", None)],
            sources={"sales-pg"},
        ),
    )
    store = RedisCacheStore(None)
    store._redis = SharedRedis(fakeredis.FakeRedis(server=fakeredis.FakeServer()))
    audited.harness.state.response_cache_store = store
    monkeypatch.setattr(endpoint, "_streamed_answer", _real_streamed_answer)
    monkeypatch.setattr(_pipeline, "govern_graphql_stream", _govern)
    monkeypatch.setattr(_pipeline, "open_plan_rows", _open)
    monkeypatch.setattr(
        _pipeline, "graphql_part_keep", lambda plan, state: Keep("orders", 60, frozenset({7}))
    )
    monkeypatch.setattr(_pipeline, "finalize_audit", _audited)
    monkeypatch.setattr(_pipeline, "_response_cache_org_id", lambda state: "acme")
    monkeypatch.setattr(endpoint, "_record_per_source_stats", lambda *a, **k: None)

    async def _sent(response) -> bytes:
        return b"".join([chunk async for chunk in response.body_iterator])

    missed = asyncio.run(_sent(audited.call(_QUERY)))  # sent whole: the answer is kept
    hit = audited.call(_QUERY)
    assert hit.headers["X-Provisa-Cache"] == "HIT"
    # Each answer carries its own request's phase timings (REQ-2441): the rest is the kept answer.
    assert untimed(json.loads(asyncio.run(_sent(hit)))) == untimed(json.loads(missed))
    assert opened == [1]  # the hit opened no cursor
    assert [(r["route"], r["row_count"]) for r in audited.rows()] == [
        ("engine", 2),
        ("cache", 2),
    ]


def test_a_refused_request_records_no_route_and_no_rows(audited, monkeypatch):
    from provisa.api.data import endpoint
    from provisa.api.errors import ApiError

    async def _refuse(*args, **kwargs):
        raise ApiError(403, "data.forbidden", "role may not read orders")

    monkeypatch.setattr(endpoint, "_handle_query", _refuse)
    with pytest.raises(ApiError):
        audited.call(_QUERY)
    (row,) = audited.rows()
    assert (row["route"], row["row_count"], row["status_code"]) == (None, None, 403)


def test_the_route_a_field_was_answered_by_is_noted_where_it_is_decided():
    """The executed-field path notes its route on the request's audit outcome right after the
    route decision (the harness above stubs that function out)."""
    import inspect

    from provisa.api.data import endpoint

    source = inspect.getsource(endpoint._execute_one_field)
    decided = source.index("plan = await _govern_and_route_compiled(")
    noted = source.index("note_request_route(")
    assert decided < noted < source.index("await _executed(plan, state, root_field)")


def test_the_response_does_not_wait_for_the_insert(audited):
    audited.gate.clear()  # the INSERT cannot complete
    response = audited.call(_QUERY)
    assert response.status_code == 200  # the request returned regardless
    assert audited.written == []
    audited.gate.set()
    assert len(audited.rows()) == 1


def test_a_request_with_no_acting_principal_records_nothing(audited):
    audited.harness.call(_QUERY)  # no identity bound: not a user request
    assert audited.rows() == []


def test_table_ids_follow_relationships_fragments_and_mutation_roots():
    assert document_table_ids("{ orders { id } customers { id } }", _CTX) == (7, 9)
    assert document_table_ids(
        "query { orders { ...F } } fragment F on Orders { customer { name } }", _CTX
    ) == (7, 9)
    assert document_table_ids(
        "mutation { delete_customers(where: {}) { affected_rows } }", _CTX
    ) == (9,)
    assert document_table_ids("mutation { send_invoice(id: 1) { ok } }", _CTX) == ()  # an action
    assert document_table_ids("{ orders { ", _CTX) == ()  # does not parse: reached no table


class _CountedJoins(dict):
    """A context's joins, counting the lookups in them: one per field read under a table."""

    looked_up = 0

    def get(self, key, default=None):
        self.looked_up += 1
        return super().get(key, default)


def test_each_fragment_is_read_once_per_document():
    levels = 10
    joins = _CountedJoins(_CTX.joins)
    ctx = CompilationContext(tables=_CTX.tables, joins=joins)
    document = " ".join(
        [
            "{ orders { ...F0 ...F0 } }",
            *(f"fragment F{n} on Orders {{ id ...F{n + 1} ...F{n + 1} }}" for n in range(levels)),
            f"fragment F{levels} on Orders {{ customer }}",
        ]
    )
    assert document_table_ids(document, ctx) == (7, 9)
    assert joins.looked_up == levels + 1  # each fragment's one field, once


def test_fragments_that_spread_each_other_still_answer_their_tables():
    assert document_table_ids(
        "{ orders { ...F } } fragment F on Orders { ...G customer { name } } "
        "fragment G on Orders { ...F }",
        _CTX,
    ) == (7, 9)


def test_a_fragment_spread_under_two_tables_answers_the_tables_of_both():
    regions = _table(11, "regions", "Regions")
    to_region = JoinMeta(
        source_column="region_id",
        target_column="id",
        source_column_type="integer",
        target_column_type="integer",
        target=regions,
        cardinality="many-to-one",
    )
    ctx = CompilationContext(
        tables=_CTX.tables, joins={**_CTX.joins, ("Customers", "region"): to_region}
    )
    document = "{ orders { ...F } customers { ...F } } fragment F on Any { region { id } }"
    assert document_table_ids(document, ctx) == (7, 9, 11)


# -- Guaranteed (REQ-2410): the request is recorded before any of it runs ---------------------------


@pytest.fixture
def guaranteed(audited, monkeypatch):
    """``audited`` at Guaranteed: ``starts`` is what was committed, ``down`` says the store takes
    none, ``said`` the order the start and the handler happened in."""
    from provisa.audit import start

    held = SimpleNamespace(audited=audited, starts=[], down=False, said=[])

    async def _log_starts(pool, batch):
        if held.down:
            raise ConnectionError("store unreachable")
        held.starts.extend(batch)
        held.said.append("start")
        return list(range(500, 500 + len(batch)))

    monkeypatch.setenv("PROVISA_AUDIT_FAILURE_LEVEL", "guaranteed")
    monkeypatch.setattr("provisa.audit.query_log.log_starts", _log_starts)
    lane = start.StartLane(commit_s=1.0, probe_s=0.05).start()
    monkeypatch.setattr(start, "_lane", lane)
    yield held
    lane.close(5.0)


_MUTATION = 'mutation { insert_orders(objects: [{region: "eu"}]) { affected_rows } }'


def _handles_mutations(monkeypatch, said: list[str]) -> None:
    from graphql import parse

    from provisa.api.data import endpoint

    async def _mutate(*args, **kwargs):
        said.append("ran")
        return JSONResponse({"data": {"insert_orders": {"affected_rows": 1}}})

    monkeypatch.setattr(
        endpoint, "parse_query", lambda schema, query, variables=None, *, ctx: parse(query)
    )
    monkeypatch.setattr(endpoint, "_handle_mutation", _mutate)


def test_a_write_is_recorded_before_it_runs_and_its_outcome_joins_it(guaranteed, monkeypatch):
    _handles_mutations(monkeypatch, guaranteed.said)
    guaranteed.audited.call(_MUTATION)
    assert guaranteed.said == ["start", "ran"]
    (start,) = guaranteed.starts
    assert (start["tenant_id"], start["user_id"], start["query_text_enc"].decode()) == (
        "acme",
        "alice",
        _MUTATION,
    )
    (row,) = guaranteed.audited.rows()
    assert (row["id"], row["status_code"]) == (500, 200)


def test_nothing_of_a_request_runs_while_its_start_cannot_be_saved(guaranteed, monkeypatch):
    from provisa.audit.start import AuditUnavailable

    _handles_mutations(monkeypatch, guaranteed.said)
    guaranteed.down = True
    with pytest.raises(AuditUnavailable):
        guaranteed.audited.call(_MUTATION)
    assert guaranteed.said == [] and guaranteed.audited.rows() == []


def test_a_request_whose_statement_has_a_row_of_its_own_still_has_an_outcome(
    guaranteed, monkeypatch
):
    from provisa.api.data import endpoint
    from provisa.audit.context import note_statement_audited

    async def _action(*args, **kwargs):
        note_statement_audited()
        return JSONResponse({"data": {}})

    monkeypatch.setattr(endpoint, "_handle_query", _action)
    guaranteed.audited.call(_QUERY)
    assert [row["id"] for row in guaranteed.audited.rows()] == [500]


def test_a_refusal_answered_by_its_own_code_is_one_denial_naming_its_tables(audited, monkeypatch):
    """REQ-1386: the complexity guard's refusal of a field's statement is answered 413, and the
    request's one row is its denial (403), naming the table the statement read though the
    document's field names none."""
    from types import SimpleNamespace as _Score

    from provisa.api.data import endpoint
    from provisa.audit.pipeline import write_denial
    from provisa.compiler.complexity import ComplexityLimitExceeded

    async def _over_the_limit(*args, **kwargs):
        await write_denial(
            "SELECT * FROM customers", "analyst", None, None, audited.harness.state, named=[9]
        )
        raise ComplexityLimitExceeded(_Score(score=9, describe=lambda: "9 joins"), 1, "role")  # type: ignore[arg-type]

    monkeypatch.setattr(endpoint, "_handle_query", _over_the_limit)
    query = "{ send_invoice(id: 1) { ok } }"
    with pytest.raises(ComplexityLimitExceeded):
        audited.call(query)
    assert [
        (r["query_text_enc"].decode(), r["status_code"], r["table_ids"]) for r in audited.rows()
    ] == [(query, 403, [9])]
