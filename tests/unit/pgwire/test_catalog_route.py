# Copyright (c) 2026 Kenneth Stott
# Canary: 19b3e7d4-62fa-4a85-b7c1-0d4f8e2a6c95
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2190: a client's catalog statement is addressed to the meta domain by name, its functions
are the compiler's forms, and nothing it asks about the session reaches the control plane."""

# Requirements: REQ-2190, REQ-127

from __future__ import annotations

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.core.pg_error import as_any_process_writes
from provisa.pgwire.catalog import classify
from provisa.pgcatalog_core.pg17 import RELATIONS
from provisa.pgwire.catalog_route import CatalogRequest, addressed_statement
from provisa.transpiler.bind_style import DOLLAR
from provisa.transpiler.metadata_facts import catalog_facts
from provisa.transpiler.metadata_functions import MetadataFunctionRefused
from provisa.transpiler.metadata_settings import CatalogViewRefused
from provisa.transpiler.metadata_views import catalog_view_name
from provisa.transpiler.router import Route
from provisa.pgwire.client_statement import ClientStatement
from tests.bound_statements import handed
from tests.bound_statements import held_remote

_REQUEST = CatalogRequest(
    role_id="reader",
    database="sales_db",
    facts=catalog_facts("reader", {1: {"SELECT"}}),
    settings={"server_version": "17.0"},
    pid=4242,
)


def _addressed(sql: str, request: CatalogRequest = _REQUEST) -> str:
    return addressed_statement(ClientStatement(sql), request)


def _tables(sql: str) -> set[str]:
    return {f"{t.db}.{t.name}" for t in sqlglot.parse_one(sql, read="postgres").find_all(exp.Table)}


@pytest.mark.parametrize(("schema", "relation"), sorted(RELATIONS))
def test_every_relation_is_addressed_to_its_view(schema, relation):
    assert _tables(_addressed(f"SELECT 1 FROM {schema}.{relation}")) == {
        f"meta.{catalog_view_name(schema, relation)}"
    }


def test_a_bare_name_is_pg_catalogs_first():
    assert _tables(_addressed("SELECT 1 FROM pg_class")) == {"meta.catalog_pg_class"}
    assert _tables(_addressed("SELECT 1 FROM routines")) == {"meta.is_routines"}


def test_the_statements_own_name_still_qualifies_its_columns():
    sql = _addressed("SELECT pg_class.oid, pg_catalog.pg_class.relname FROM pg_catalog.pg_class")
    assert "AS pg_class" in sql
    assert "pg_class.relname" in sql
    assert "pg_catalog.pg_class" not in sql


def test_a_cte_of_a_catalogs_name_stays_the_statements():
    sql = _addressed("WITH pg_class AS (SELECT 1 AS a) SELECT a FROM pg_class")
    assert "meta." not in sql


@pytest.mark.parametrize(
    "call",
    [
        "current_user",
        "session_user",
        "current_database()",
        "current_schema()",
        "current_catalog",
        "version()",
        "pg_backend_pid()",
        "current_setting('server_version')",
        "set_config('a.b', 'x', true)",
        "getpgusername()",
        "pg_catalog.current_setting('server_version')",
    ],
)
def test_a_session_function_is_answered_for_the_session(call):
    written = _addressed(f"SELECT {call} FROM pg_catalog.pg_am")
    tree = sqlglot.parse_one(written, read="postgres")
    assert not {type(n).__name__ for n in tree.walk()} & {
        "CurrentUser",
        "SessionUser",
        "CurrentDatabase",
        "CurrentSchema",
        "CurrentCatalog",
        "CurrentVersion",
    }
    assert not {f.name.lower() for f in tree.find_all(exp.Anonymous)} & {
        "version",
        "pg_backend_pid",
        "current_setting",
        "set_config",
    }


def test_the_session_is_the_requests():
    written = _addressed("SELECT current_user, current_database(), pg_backend_pid()")
    assert "'reader'" in written and "'sales_db'" in written and "4242" in written


def test_a_regclass_literal_never_reads_the_server():
    written = _addressed("SELECT 1 FROM pg_class c WHERE c.oid = 'sales.orders'::regclass")
    assert "regclass" not in written.lower()
    assert "meta.catalog_pg_class" in written
    assert "provisa_raise('postgresql-error 42p01'" in as_any_process_writes(written).lower()


def test_a_catalogs_own_relation_is_postgresqls_oid():
    assert "1259" in _addressed("SELECT 'pg_class'::regclass::oid")


@pytest.mark.parametrize("reg", ["regclass", "regtype", "regnamespace", "regrole"])
def test_a_null_reg_value_reads_no_catalog(reg):
    """A reg type's input function is strict: NULL::regclass is NULL, no lookup of a name."""
    assert _tables(_addressed(f"SELECT NULL::{reg}::oid AS v")) == set()
    assert _tables(_addressed(f"SELECT NULL::text::{reg}::oid AS v")) == set()


def test_a_call_of_a_null_regclass_is_addressed_as_a_call_of_a_null_oid():
    """Function check run 42527458223: pg_partition_root(NULL::regclass) had no answer in 30s.
    The NULL was looked up as a name, a lookup that writes its operand five times, and the call's
    form and its result's name each wrote that again: 113 reads of pg_class, 70 KB, which the
    pipeline parses again at each of its steps."""

    def reads(sql: str) -> int:
        return len(list(sqlglot.parse_one(_addressed(sql), read="postgres").find_all(exp.Table)))

    by_oid = reads('SELECT pg_catalog."pg_partition_root"(NULL::oid) AS v')
    assert reads('SELECT pg_catalog."pg_partition_root"(NULL::regclass) AS v') == by_oid


@pytest.mark.parametrize(
    "sql",
    [
        'SELECT pg_catalog."pg_partition_root"(1259::regclass) AS v',
        'SELECT pg_catalog."pg_partition_root"(NULL::regclass) AS v',
        "SELECT pg_get_replica_identity_index(1259) AS v",
        "SELECT pg_filenode_relation(0, 1259) AS v",
        "SELECT to_regclass('pg_class') AS v",
        "SELECT to_regnamespace('pg_catalog') AS v",
    ],
)
def test_a_call_answering_an_oid_is_named_by_that_oid(sql):
    """A result column of a call answering a regclass or regnamespace is named by the oid its form
    answers, not looked up again as a name: that lookup wrote the call five times over, and its
    name each time again."""
    tree = sqlglot.parse_one(_addressed(sql), read="postgres")
    # The lookup of a name reads a string of digits as the oid it spells first: ``text ~ '^[0-9]+$'``.
    assert list(tree.find_all(exp.RegexpLike)) == []


def test_a_regclass_read_as_text_is_the_listed_name():
    written = _addressed("SELECT c.oid::regclass::text FROM pg_class c")
    assert "regclass" not in written.lower()
    assert written.count("catalog_pg_class") >= 2


@pytest.mark.parametrize(
    "sql",
    [
        'SELECT pg_catalog."pg_sequence_last_value"((SELECT oid FROM pg_catalog.pg_class '
        "WHERE relname = 'fixture_sequence')::regclass) AS v",
        'SELECT pg_catalog."pg_partition_tree"((SELECT oid FROM pg_catalog.pg_class '
        "WHERE relname = 'hash_fixture')::regclass) AS v",
        'SELECT pg_catalog."pg_partition_ancestors"((SELECT oid FROM pg_catalog.pg_class '
        "WHERE relname = 'hash_fixture_0')::regclass) AS v",
        "SELECT regclassout((SELECT oid FROM pg_class WHERE relname = 'x')::regclass)",
    ],
)
def test_a_catalog_read_cast_to_regclass_in_an_argument_is_metas(sql):
    """REQ-2167: the subquery a regclass is cast from is the statement's, so its relation is
    meta's view, never the control plane's own pg_class."""
    assert _tables(_addressed(sql)) <= {
        "meta.catalog_pg_class",
        "meta.catalog_pg_namespace",
    }


def test_a_row_version_column_is_no_views():
    assert "c.xmin" not in _addressed("SELECT c.xmin FROM pg_class c")


def test_a_function_on_a_catalog_is_its_form():
    written = _addressed("SELECT pg_get_constraintdef(c.oid) FROM pg_constraint c")
    assert "meta.table_keys" in written


def test_a_server_file_is_never_read_from_the_server():
    tree = sqlglot.parse_one(_addressed("SELECT pg_read_file('/etc/passwd')"), read="postgres")
    assert "pg_read_file" not in {f.name.lower() for f in tree.find_all(exp.Anonymous)}
    assert "'absolute path not allowed'" in tree.sql(dialect="postgres")


def test_statistics_answer_nothing_of_the_server():
    written = _addressed("SELECT pg_stat_get_db_numbackends(1)")
    assert written.lower().startswith("select cast(0 as ")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT query_to_xml('select * from pg_stat_activity', true, true, '')",
        "SELECT * FROM query_to_xml('select 1', true, true, '') t",
        "SELECT ts_stat('select 1')",
        "SELECT pg_terminate_backend(1)",
    ],
)
def test_what_runs_sql_on_the_server_is_refused_by_name(sql):
    with pytest.raises(MetadataFunctionRefused):
        _addressed(sql)


def test_a_table_form_keeps_the_statements_alias():
    tree = sqlglot.parse_one(_addressed("SELECT t.name FROM pg_ls_waldir() AS t"), read="postgres")
    assert not list(tree.find_all(exp.Anonymous))
    subquery = tree.find(exp.Subquery)
    assert subquery is not None and subquery.alias == "t"


def test_an_array_cast_sqlglot_cannot_read_is_read():
    assert "_oid" in _addressed("SELECT 1 FROM pg_class WHERE oid = ANY(NULL::oid[])").lower()


async def test_a_catalog_statements_route_is_never_kept_for_its_shape(monkeypatch):
    """A form can read exactly as a client's own statement does (pg_last_xact_replay_timestamp() is
    CAST(NULL AS TIMESTAMPTZ)): a route kept for that shape would send the client's statement to
    the control plane."""
    from unittest.mock import MagicMock

    from provisa.api.data import materialization
    from provisa.pgwire import _pipeline
    from provisa.pgwire.catalog_route import current_request

    async def routed(*_args, **_kwargs):
        return "routed as itself"

    monkeypatch.setattr(_pipeline, "_optimize_and_route", routed)
    monkeypatch.setattr(materialization, "would_materialize_optimize", lambda *a, **k: False)
    monkeypatch.setattr(_pipeline, "_view_answering", lambda *a, **k: None)
    state = MagicMock()
    token = current_request.set(_REQUEST)
    try:
        answer = await _pipeline._optimize_and_route_cached(
            sqlglot.parse_one("SELECT 1", read="postgres"),
            "SELECT 1",
            MagicMock(),
            MagicMock(),
            state,
            "reader",
            governed_tree=sqlglot.parse_one("SELECT 1", read="postgres"),
            table_ids=(),
            views_read=(),
        )
    finally:
        current_request.reset(token)
    assert answer == "routed as itself"
    assert state.compiled_query_cache.mock_calls == []


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT has_column_privilege('customers', 'email', 'SELECT')",
        "SELECT pg_catalog.has_column_privilege('customers', 'email', 'SELECT')",
        "SELECT has_any_column_privilege('customers', 'SELECT')",
    ],
)
def test_a_column_privilege_alone_is_the_catalogs_and_not_the_engines(sql):
    """DuckDB has these, and answers TRUE: only the form knows what the role is not served."""
    assert classify(ClientStatement(sql)) == "INTERCEPT"


_CATALOG_VIEW, _USER_TABLE = 90, 7


def _meta_and_a_source():
    from provisa.compiler.sql_gen import CompilationContext
    from provisa.compiler.sql_types import TableMeta

    ctx = CompilationContext()
    ctx.tables = {
        "catalog_pg_class": TableMeta(
            table_id=_CATALOG_VIEW,
            field_name="meta__catalog_pg_class",
            type_name="MetaCatalogPgClass",
            source_id="provisa-admin",
            catalog_name="provisa_admin",
            schema_name="meta",
            table_name="catalog_pg_class",
            domain_id="meta",
        ),
        "orders": TableMeta(
            table_id=_USER_TABLE,
            field_name="sales__orders",
            type_name="SalesOrders",
            source_id="sales",
            catalog_name="sales",
            schema_name="public",
            table_name="orders",
            domain_id="sales",
        ),
    }
    return ctx


def _two_stores():
    from types import SimpleNamespace

    from provisa.federation.replica_address import ReplicaRoutes
    from provisa.mv.registry import MVRegistry

    return SimpleNamespace(
        _active_runtime=lambda: SimpleNamespace(unbound_sources=frozenset()),
        mv_registry=MVRegistry(),
        hot_manager=None,
        api_endpoints={},
        graphql_remote_sources=held_remote({}),
        source_types={"provisa-admin": "postgresql", "sales": "postgresql"},
        source_dialects={"provisa-admin": "postgres", "sales": "postgres"},
        source_dsns={},
        source_pools=handed(
            SimpleNamespace(
                source_ids={"provisa-admin", "sales"},
                bind_style=lambda _sid: DOLLAR,
                has=lambda _: True,
            )
        ),
        replica_routes=ReplicaRoutes(),
        federation_engine=SimpleNamespace(engine=None),
        tables=[],
    )


async def _routed(sql: str, table_ids: tuple[int, ...], *, catalog_statement: bool):
    from provisa.compiler.rls import RLSContext
    from provisa.compiler.stage2 import build_governance_context
    from provisa.pgwire._pipeline import _optimize_and_route
    from provisa.pgwire.catalog_route import current_request
    from tests.helpers import unscoped_role

    ctx = _meta_and_a_source()
    gov = build_governance_context(
        "reader", RLSContext.empty(), {}, ctx, tables=[], role=unscoped_role("reader")
    )
    token = current_request.set(_REQUEST) if catalog_statement else None
    try:
        return await _optimize_and_route(
            sqlglot.parse_one(sql, read="postgres"),
            sql,
            gov,
            ctx,
            _two_stores(),
            governed_tree=sqlglot.parse_one(sql, read="postgres"),
            table_ids=table_ids,
            views_read=(),
            nf_args={},
        )
    finally:
        if token is not None:
            current_request.reset(token)


@pytest.mark.parametrize("catalog_statement", [True, False])
async def test_a_catalog_view_read_with_a_user_table_is_refused_by_name(catalog_statement):
    """Row scope reads CURRENT_SETTING, which only the admin terminal gives a statement: on the
    engine it would fail as an engine's error about a function, and no client could tell why."""
    with pytest.raises(CatalogViewRefused, match="meta.catalog_pg_class") as refused:
        await _routed(
            "SELECT c.relname FROM meta.catalog_pg_class c JOIN sales.orders o ON o.id = c.oid",
            (_CATALOG_VIEW, _USER_TABLE),
            catalog_statement=catalog_statement,
        )
    assert refused.value.sqlstate == "0A000"
    assert refused.value.params == {"view": "meta.catalog_pg_class"}


async def test_a_catalog_statement_alone_is_the_admin_terminals():
    _, decision, *_ = await _routed(
        "SELECT c.relname FROM meta.catalog_pg_class c",
        (_CATALOG_VIEW,),
        catalog_statement=True,
    )
    assert (decision.route, decision.source_id) == (Route.DIRECT, "provisa-admin")


@pytest.mark.parametrize("catalog_statement", [True, False])
async def test_a_statement_with_no_table_is_the_engines(catalog_statement):
    """REQ-2190: a statement with no table is the engine's, catalog statement or not: no source is
    not one source, and the empty set is a subset of every set."""
    _, decision, *_ = await _routed(
        "SELECT inet_server_port(), CAST(NULL AS BIGINT)", (), catalog_statement=catalog_statement
    )
    assert decision.route == Route.ENGINE
    assert decision.source_id != "provisa-admin"


def test_a_refused_catalog_read_keeps_its_name_on_http_sql():
    from provisa.api.data.endpoint_dev import _sql_error
    from provisa.transpiler.metadata_functions import MetadataFunctionRefused

    for refused in (CatalogViewRefused("meta.catalog_pg_class"), MetadataFunctionRefused("f")):
        assert _sql_error(refused) is refused


def test_system_user_is_how_the_session_authenticated():
    request = CatalogRequest(
        role_id="reader",
        database="sales_db",
        facts=catalog_facts("reader", {1: {"SELECT"}}),
        settings={},
        session={"system_user": "scram-sha-256:alice"},
    )
    assert "scram-sha-256:alice" in _addressed("SELECT system_user()", request)


def test_system_user_is_null_where_nothing_authenticated():
    assert "scram" not in _addressed("SELECT system_user()").lower()


@pytest.mark.parametrize(
    "function", ["pg_stat_get_bgwriter_stat_reset_time", "pg_stat_get_checkpointer_stat_reset_time"]
)
def test_the_servers_statistics_began_when_it_did(function):
    addressed = _addressed(f"SELECT {function}()")
    assert "NULL" not in addressed.upper()


@pytest.mark.parametrize("wrap", ["80::integer", "true::boolean", "NULL::boolean"])
def test_a_view_definition_at_a_wrap_column_is_a_statement_governance_can_read(wrap):
    """REQ-2167: pg_get_viewdef(view, wrap) was 117,000 nodes, which governance did not finish in
    300 s; each view's wrapped definition is now one literal, unnested."""
    written = _addressed(f'SELECT pg_catalog."pg_get_viewdef"(NULL::oid, {wrap}) AS v')
    assert sum(1 for _ in sqlglot.parse_one(written, read="postgres").walk()) < 10_000
