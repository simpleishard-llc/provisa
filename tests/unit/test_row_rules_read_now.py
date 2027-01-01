# Copyright (c) 2026 Kenneth Stott
# Canary: 5b0c7d1e-3f62-4a89-b7e4-9c21d8f0a635
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1893, REQ-1163: the time a request or a reference is read at is of the relations the
statement reads. A table a row rule reads is read at none, in every store that keeps versions, on
the raw-SQL and the compiled entries alike.

Rows from DuckDB, through the one pipeline. Each store's ``sales.rights`` allowed 7 and 8 at first
and allows 7 since."""

# Requirements: REQ-1893, REQ-1163, REQ-372, REQ-2109

from __future__ import annotations

from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
import sqlglot
from sqlglot import exp

from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.mv.bitemporal import request_as_of
from provisa.mv.models import MVStatus
from provisa.pgwire import _pipeline
from provisa.transpiler.router import Route
from tests.unit.test_history_view_rights import (  # noqa: F401
    CUSTOMER,
    FIRST,
    HIST,
    NOW,
    PEOPLE,
    _bitemporal,
    _table,
    model,
)

pytestmark = pytest.mark.unit

#: The kept plans' own read, which the model of these tests turns off.
_KEPT_GET = CompiledQueryCache.get
#: The router itself, which the model of these tests stands in for.
_ROUTER = _pipeline._optimize_and_route

RIGHTS, GRANTS, LEDGER, HOMONYM, OFFICES, PETS, BOOK = 9, 10, 11, 12, 13, 14, 15
TERMS, REFS, APPROVED = 20, 21, 22
_THEN = "2026-01-15T00:00:00"
_LAKES = ("iceberg", "delta_lake")
#: The relation ``sales.rights`` is, by what keeps its versions; ``over``: a plain view over it.
_STORES = (*_LAKES, "versioned", "captured", "bitemporal")
_KINDS = (*_STORES, *(f"over {store}" for store in _STORES))

#: The rule, naming its table by an alias, ``p``, a statement may give a relation of its own.
_RULE = "id IN (SELECT p.id FROM sales.rights AS p WHERE p.allowed = 'yes')"
_PEOPLE = "SELECT id, name FROM sales.people"
_ALLOWED = "SELECT r.id, r.allowed FROM sales.rights AS r"

NOW_ALLOWED = [(7, "yes"), (8, "no")]
THEN_ALLOWED = [(7, "yes"), (8, "yes")]

#: A request's time: the recorded time it gives, the valid time, or both.
_TIMES = {
    "as_recorded": (None, _THEN),
    "as_of": (_THEN, None),
    "both": (_THEN, _THEN),
}


def _default(times: str = "as_recorded") -> str:
    key = request_as_of(*_TIMES[times])
    assert key is not None
    return key


def _store(con: Any, name: str, kind: str) -> None:
    """The rows ``kind`` keeps for the table ``name``, in DuckDB."""
    now, then = (f"(7, 'yes'), (8, '{second}')" for second in ("no", "yes"))
    recorded = ", ".join(
        f"({row}, {key}, '{allowed}', DATE '{at[:10]}', TIMESTAMP '{at}')"
        for row, (key, allowed, at) in enumerate(
            [(7, "yes", FIRST), (8, "yes", FIRST), (8, "no", NOW)], 1
        )
    )
    if kind in _LAKES:
        con.execute("ATTACH ':memory:' AS lake")
        con.execute("CREATE SCHEMA lake.db")
        for table, rows in ((name, now), (f"{name}_then", then)):
            con.execute(f"CREATE TABLE lake.db.{table} (id INT, allowed VARCHAR)")
            con.execute(f"INSERT INTO lake.db.{table} VALUES {rows}")
    elif kind == "versioned":
        con.execute(
            f"CREATE TABLE pg.public.{name} (row_id INT, id INT, allowed VARCHAR, "
            "valid_on DATE, recorded_at TIMESTAMP)"
        )
        con.execute(f"INSERT INTO pg.public.{name} VALUES {recorded}")
    elif kind == "captured":
        # The table as it is, and its log: one record a change, stamped when it was captured.
        kept = "id, allowed, valid_on, recorded_at"
        con.execute(
            f"CREATE TABLE pg.mv.{name}__versions AS SELECT {kept}, recorded_at AS "
            f"sys_recorded_at, 'upsert' AS sys_op FROM (VALUES {recorded}) AS "
            f"v(row_id, {kept})"
        )
        con.execute(
            f"CREATE TABLE pg.public.{name} AS SELECT {kept} FROM pg.mv.{name}__versions "
            "WHERE id = 7 OR allowed = 'no'"
        )
    else:
        # A view's kept history: every row, at each of its two recordings.
        con.execute(
            f"CREATE TABLE pg.mv.bt_{name} AS SELECT * FROM (VALUES {then}) AS v(id, allowed), "
            f"(SELECT TIMESTAMP '{FIRST}' AS sys_recorded_at)"
        )
        con.execute(
            f"INSERT INTO pg.mv.bt_{name} SELECT * FROM (VALUES {now}) AS v(id, allowed), "
            f"(SELECT TIMESTAMP '{NOW}')"
        )


def _elsewhere(con: Any, name: str, here: str) -> None:
    """``name``'s rows moved from the people's source, pg, to pg2; ``here``: what pg holds under
    that very schema and name -- every row allowed ("open"), none ("closed"), or no table."""
    con.execute("ATTACH ':memory:' AS pg2")
    con.execute("CREATE SCHEMA pg2.public")
    con.execute(f"CREATE TABLE pg2.public.{name} AS SELECT * FROM pg.public.{name}")
    if here == "none":
        con.execute(f"DROP TABLE pg.public.{name}")
    else:
        allowed = "yes" if here == "open" else "no"
        con.execute(f"UPDATE pg.public.{name} SET allowed = '{allowed}'")


def _glossary(con: Any) -> list[dict]:
    """The ontology's terms and their links as they are now, and ``sales.approved``, a view of the
    ids of the approved terms: Zeta, approved, is term 1 and Alpha, a draft, term 2."""
    from provisa.core.models import ADMIN_SOURCE_ID

    con.execute("ATTACH ':memory:' AS provisa_admin")
    con.execute("CREATE SCHEMA provisa_admin.org")
    con.execute(
        "CREATE TABLE provisa_admin.org._terms_ontology AS SELECT *, "
        "CAST(NULL AS VARCHAR) AS term_domains FROM (VALUES "
        "(1, 'zeta', 'approved'), (2, 'alpha', 'draft')) AS t(id, name, status)"
    )
    con.execute(
        "CREATE TABLE provisa_admin.org._term_refs_ontology AS SELECT *, "
        "CAST(NULL AS VARCHAR) AS term_domains FROM (VALUES "
        "(1, 1, 'zeta'), (2, 2, 'alpha')) AS r(id, term_id, column_name)"
    )
    con.execute(
        "CREATE TABLE pg.mv.approved AS SELECT 1 AS id, CAST(NULL AS VARCHAR) AS term_domains, "
        f"TIMESTAMP '{FIRST}' AS sys_recorded_at"
    )
    where = {"source_id": ADMIN_SOURCE_ID, "domain_id": "ontology", "schema_name": "org"}
    terms = _table(TERMS, "_terms", ["id", "name", "status", "term_domains"], **where)
    refs = _table(REFS, "_term_refs", ["id", "term_id", "column_name", "term_domains"], **where)
    refs["columns"][1]["data_type"] = "integer"
    return [terms, refs, _table(APPROVED, "approved", ["id", "term_domains"])]


#: The same terms and links as a commit held them, which numbers terms by name.
_COMMIT = {
    "_terms": [
        {"id": 1, "name": "alpha", "status": "draft", "term_domains": None},
        {"id": 2, "name": "zeta", "status": "approved", "term_domains": None},
    ],
    "_term_refs": [
        {"id": 1, "term_id": 1, "column_name": "alpha", "term_domains": None},
        {"id": 2, "term_id": 2, "column_name": "zeta", "term_domains": None},
    ],
}


class _Pools:
    """A direct connection to every source: what a statement of one source is routed to."""

    def has(self, _source: str) -> bool:
        return True


def _grant(
    operation: str, columns: list[str], check: str | None = None, rows: str | None = None
) -> dict:
    return {
        "role": "ruled",
        "operation": operation,
        "columns": columns,
        "rows": rows and sqlglot.parse_one(rows, read="postgres"),
        "check": check and sqlglot.parse_one(check, read="postgres"),
        "presets": {},
    }


def _registered(table_id: int, name: str, kind: str) -> dict:
    """The registered table ``name`` kept as ``kind``, or a view."""
    columns = ["id", "allowed"]
    if kind in _LAKES:
        return _table(table_id, name, columns, source_id="lake", schema_name="db")
    if kind not in ("versioned", "captured"):
        return _table(table_id, name, columns)
    columns = [*(["row_id"] if kind == "versioned" else []), *columns, "valid_on", "recorded_at"]
    table = _table(
        table_id,
        name,
        columns,
        source_id="pg",
        schema_name="public",
        business_key=["id"],
        valid_time="valid_on",
        recorded_time="recorded_at",
        withdrawn=False,
    )
    types = {"row_id": "integer", "valid_on": "date", "recorded_at": "timestamp"}
    for column in table["columns"]:
        held = column["column_name"]
        column["data_type"] = types.get(held, column["data_type"])
        column["is_primary_key"] = held == columns[0]
    return table


@pytest.fixture
def stand(model, monkeypatch) -> Iterator[Callable[..., Any]]:  # noqa: F811
    """Builds the model with ``sales.rights`` kept as ``kind`` and the role "ruled" under
    ``rule`` on the table ``on``; answers what runs a statement as that role. Not ``served``: the
    role is served no column of the tables the rule reads. ``here``: a table of versions is of
    another source than the people's, which holds that under its name (:func:`_elsewhere`), and
    the statement is routed by the router itself; "same": no move, the router itself still routes.
    ``withdrawn``: the right to 8 was withdrawn, its earlier version kept; else 8 was never
    allowed (a table of versions only). ``pets``: ``sales.pets``, an API table of the people's
    source, whose path parameter ``_nf_petId`` is read for each call. ``book``: ``sales.book``, a
    table of the people's source no rule is on, which the role writes.
    ``namesake``: the table under the view goes by
    the view's own schema and name in its source, and the role is not served it. ``check``: the
    predicate a row the role writes is to pass; ``reaches``: the one its grant to update and delete
    holds the rows to. ``glossary``: the ontology is registered too (:func:`_glossary`), its view
    read through its definition ("read") or from its kept history ("kept"). ``homonym``: the people's source serves
    a table of its own under the schema and name of the rule's, which publishes another column as
    "allowed". ``joined``: the view joins ``offices``, a table of one version, whose "allowed" it
    answers; the homonym is that table's."""
    from provisa.api import app_loaders
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.mv.bitemporal_capture import captured_table_rows, log_id, log_mv
    from provisa.security.masking import reader_masks
    from tests.sql_text import lower_to_catalog_physical

    state, engine = model.state, model.engine

    def build(
        kind: str,
        *,
        on: int = PEOPLE,
        rule: str = _RULE,
        served: bool = True,
        here: str | None = None,
        namesake: bool = False,
        check: str | None = None,
        reaches: str | None = None,
        glossary: str | None = None,
        homonym: bool = False,
        joined: bool = False,
        withdrawn: bool = True,
        pets: bool = False,
        book: bool = False,
    ) -> Any:
        over = kind.startswith("over ")
        kept = kind.removeprefix("over ")
        name, table_id = ("grants", GRANTS) if over else ("rights", RIGHTS)
        _store(engine.con, name, kept)
        added = [_registered(table_id, name, kept)]
        if not withdrawn:
            assert kept == "versioned", "only a table of versions is kept without a withdrawal"
            engine.con.execute(f"DELETE FROM pg.public.{name} WHERE id = 8 AND allowed = 'yes'")
        definition = "SELECT id, allowed FROM sales.grants"
        if here == "same":
            monkeypatch.setattr(_pipeline, "_optimize_and_route", _ROUTER)
            monkeypatch.setattr(state, "source_pools", _Pools(), raising=False)
            here = None
        if here is not None:
            _elsewhere(engine.con, name, here)
            added[0]["source_id"] = "pg2"
            monkeypatch.setattr(_pipeline, "_optimize_and_route", _ROUTER)
            monkeypatch.setattr(state, "source_pools", _Pools(), raising=False)
        if namesake:
            engine.con.execute("CREATE SCHEMA pg.sales")
            engine.con.execute(f"CREATE TABLE pg.sales.rights AS SELECT * FROM pg.public.{name}")
            added[0].update(domain_id="hr", schema_name="sales", table_name="rights", alias="held")
            definition = "SELECT id, allowed FROM hr.held"
        if joined:
            engine.con.execute(
                "CREATE TABLE pg2.public.offices AS SELECT * FROM "
                "(VALUES (7, 'yes'), (8, 'yes')) AS o(id, allowed)"
            )
            where = {"source_id": "pg2", "schema_name": "public"}
            added.append(_table(OFFICES, "offices", ["id", "allowed"], **where))
            definition = (
                "SELECT g.id, o.allowed FROM sales.grants AS g "
                "JOIN sales.offices AS o ON o.id = g.id WHERE g.allowed = 'yes'"
            )
        if over:
            added.append(_table(RIGHTS, "rights", ["id", "allowed"]))
        if not served:
            for column in (c for table in added for c in table["columns"]):
                column["visible_to"] = ["analyst"]
        if pets:
            table = _table(
                PETS, "pets", ["id", "name", "_nf_petId"], source_id="pg", schema_name="public"
            )
            table["columns"][2].update(data_type="integer", native_filter_type="path_param")
            added.append(table)
            engine.con.execute(
                "CREATE TABLE pg.public.pets AS SELECT * FROM (VALUES (70, 'x'), (80, 'y')) "
                "AS v(id, name)"
            )
        if book:
            engine.con.execute("CREATE TABLE pg.public.book (id INT, name VARCHAR, region VARCHAR)")
            table = _table(
                BOOK, "book", ["id", "name", "region"], source_id="pg", schema_name="public"
            )
            table["columns"][0]["is_primary_key"] = True
            table.update(
                write_ops=["insert", "update", "delete", "merge"],
                write_grants=[
                    _grant("insert", ["id", "name", "region"]),
                    _grant("update", ["id", "name", "region"]),
                    _grant("delete", []),
                ],
            )
            added.append(table)
        if homonym:
            other = _table(
                HOMONYM,
                "offices" if joined else name,
                ["id", "note"],
                source_id="pg",
                schema_name="public",
            )
            other.update(domain_id="hr", alias="other")
            other["columns"][1]["alias"] = "allowed"
            added.append(other)
        if kept == "bitemporal":
            # What the history was kept of: a table no rule is on.
            added.append(_table(LEDGER, "ledger", ["id", "allowed"], source_id="pg"))
        if glossary is not None:
            added.extend(_glossary(engine.con))
        tables = [*state.tables, *added]
        people = next(t for t in tables if t["id"] == PEOPLE)
        people.update(
            write_ops=["insert", "update", "delete"],
            write_grants=[
                _grant("insert", ["id", "name", "region"], check),
                _grant("update", ["name", "region"], check, reaches),
                _grant("delete", [], rows=reaches),
            ],
        )
        people["columns"][0]["is_primary_key"] = True
        monkeypatch.setattr(
            state, "source_dialects", dict.fromkeys(("pg", "pg2"), "postgres"), raising=False
        )
        monkeypatch.setattr(
            state,
            "source_types",
            {
                **state.source_types,
                "pg2": "postgresql",
                "provisa-admin": "postgresql",
                "lake": kept if kept in _LAKES else "s3",
            },
        )
        catalogs = {"pg": "pg", "pg2": "pg2", "lake": "lake", "provisa-admin": "provisa_admin"}
        monkeypatch.setattr(state, "source_catalogs", catalogs)
        reached = ["sales", "ontology", *(["hr"] if homonym else [])]
        app_loaders._build_and_register_schemas(
            roles=[
                {
                    "id": r,
                    "description": "t",
                    # No relationship is registered here: the guard on joins is not the subject.
                    "capabilities": ["usage", "write", "ignore_relationships"],
                    "domain_access": reached,
                    "own_domain_access": reached,
                    "max_rows": None,
                    "rate_limit": None,
                    "session_vars": {},
                }
                for r in ("analyst", "ruled", "masked")
            ],
            tables=tables,
            relationships=[],
            col_types_converted={
                t["id"]: [
                    ColumnMetadata(c["column_name"], data_type=c["data_type"], is_nullable=True)
                    for c in t["columns"]
                ]
                for t in tables
            },
            naming_rules=[],
            domains=[{"id": "sales"}, {"id": "hr"}, {"id": "ontology"}],
            domain_prefix=False,
            kafka_physical={},
            tracked_functions=[],
            tracked_webhooks=[],
            gql_object_cols={},
            rls_rules=[
                {
                    "table_id": on,
                    "domain_id": None,
                    "role_id": "ruled",
                    "filter_expr": sqlglot.parse_one(rule, read="postgres"),
                }
            ],
            metrics=[],
            withdrawn_tables=[],
            withdrawn_relationships=[],
        )
        monkeypatch.setattr(state, "tables", tables)
        monkeypatch.setattr(state, "schema_build_cache", {"tables": tables})
        views, reads = dict(state.view_sql_map), dict(state.bitemporal_view_reads)
        if kept == "bitemporal":
            view = f"sales.{name}"
            mv, spec, log, read = _bitemporal(
                view, f"bt_{name}", "SELECT id, allowed FROM sales.ledger", ("id", "allowed")
            )
            state.mv_registry.register(mv)
            mv.status = MVStatus.FRESH
            reads[view], views[view] = (log, spec), read
        if kept == "captured":
            row = added[0]
            mv = log_mv(
                row,
                captured_table_rows([row])[table_id],
                target_catalog="pg",
                target_schema="mv",
                catalog_qualified=True,
                refresh_interval=300,
            )
            mv.target_table = f"{name}__versions"
            assert mv.id == log_id(table_id)
            state.mv_registry.register(mv)
        monkeypatch.setattr(state, "bitemporal_view_reads", reads)
        if over:
            views["sales.rights"] = lower_to_catalog_physical(definition, state.view_context)
        if glossary is not None:
            said = "SELECT id, term_domains FROM ontology._terms WHERE status = 'approved'"
            approved = lower_to_catalog_physical(said, state.view_context)
            views["sales.approved"] = approved
            if glossary == "kept":
                columns = ("id", "term_domains")
                mv, spec, log, read = _bitemporal("sales.approved", "approved", said, columns)
                state.mv_registry.register(mv)
                reads["sales.approved"], views["sales.approved"] = (log, spec), read
        monkeypatch.setattr(state, "view_sql_map", views)
        # The people's name: read by "masked" as three stars.
        masked = [
            (
                PEOPLE,
                "name",
                [
                    {"to": ["analyst", "ruled"], "mask": None},
                    {"to": ["masked"], "mask": {"type": "constant", "value": "***"}},
                ],
                "varchar",
            )
        ]
        rules: dict = {}
        for role in ("analyst", "ruled", "masked"):
            rules.update(reader_masks(masked, role, [role]))
        monkeypatch.setattr(state, "masked_columns", masked)
        monkeypatch.setattr(state, "masking_rules", rules)
        return SimpleNamespace(rows=rows, written=written, state=state, ran=ran, con=engine.con)

    def ran(tree: Any) -> Any:
        tree = tree.copy()
        for node in tree.find_all(exp.Table):
            version = node.args.get("version")
            if version is not None:  # the snapshot current then
                assert "2026-01-15" in version.sql()
                node.set("version", None)
                node.set("this", exp.to_identifier(f"{node.name}_then", quoted=True))
        return engine.con.execute(tree.sql(dialect="duckdb"))

    async def rows(
        entry: str, sql: str, as_of: str | None = None, role: str = "ruled"
    ) -> list[tuple]:
        plan = await _plan(state, entry, sql, role, as_of)
        return sorted(ran(plan.physical_tree).fetchall())

    async def written(entry: str, sql: str, as_of: str | None = None) -> list[int]:
        """The keys of the people ``sql`` updates the name of to X, or deletes: those its key read
        answers where its rule reads another source, else those written once it has run."""
        plan = await _plan(state, entry, sql, "ruled", as_of)
        if plan.keyed_write is not None:
            _two, read, _route = plan.keyed_write
            return sorted(row[0] for row in ran(read.physical_tree).fetchall())
        ran(plan.physical_tree)
        done = engine.con.execute("SELECT id FROM pg.public.people WHERE name = 'X' ORDER BY id")
        return [row[0] for row in done.fetchall()]

    yield build
    # The model's DuckDB, and the threads it holds, end with the test.
    engine.con.close()


async def _plan(
    state: Any, entry: str, sql: str, role: str, as_of: str | None, *, kept: bool = False
) -> Any:
    """``kept``: the request asks for its answer to be kept."""
    from provisa.compiler.directives import CacheHint
    from tests.sql_text import entry_statement

    if entry == "raw":
        sql = f"-- @provisa cache=true\n{sql}" if kept else sql
        return await _pipeline._govern_and_route(sql, role, as_of=as_of)
    return await _pipeline._govern_and_route_compiled(
        entry_statement(sql),
        role,
        state=state,
        cache_hint=CacheHint(opt_in=kept, ttl=None),
        sdl_joins=False,
        as_of=as_of,
    )


each_entry = pytest.mark.parametrize("entry", ["raw", "compiled"])
each_kind = pytest.mark.parametrize("kind", _KINDS)


@each_entry
@each_kind
@pytest.mark.parametrize("times", list(_TIMES))
async def test_a_rule_reads_its_table_now_under_a_requests_time(stand, kind, entry, times):
    read = stand(kind).rows
    assert await read(entry, _PEOPLE) == [(7, "Ada")]
    assert await read(entry, _PEOPLE, _default(times)) == [(7, "Ada")]


@each_entry
@each_kind
async def test_a_mask_is_of_the_rows_a_rule_admits_now(stand, kind, entry):
    """Acting as both roles, a row the rule admits is read as "ruled" reads it, its name as it is,
    and any other as "masked" does."""
    from provisa.security.meta_role import ensure_meta_role

    stood = stand(kind)
    both = ensure_meta_role(stood.state, ["ruled", "masked"])
    read = [(7, "Ada"), (8, "***")]
    try:
        assert await stood.rows(entry, _PEOPLE, role=both) == read
        assert await stood.rows(entry, _PEOPLE, _default(), role=both) == read
    finally:
        for held in (stood.state.meta_roles, stood.state.meta_resolved_at):
            held.pop(both)


@each_entry
@each_kind
async def test_a_repeated_statement_reads_its_rules_table_now(stand, kind, entry, monkeypatch):
    """With the kept plans in force, whichever time the statement was first read at."""
    stood = stand(kind)
    kept = stood.state.compiled_query_cache
    kept.clear()
    monkeypatch.setattr(CompiledQueryCache, "get", _KEPT_GET)
    read = stood.rows
    for sql in (_PEOPLE, f"{_PEOPLE} WHERE id > 0"):
        for as_of in (_default(), _default(), None, _default()):
            assert await read(entry, sql, as_of) == [(7, "Ada")]
    kept.clear()


@each_entry
@each_kind
@pytest.mark.parametrize("as_of", [None, "then"])
async def test_a_rule_reads_a_table_its_role_is_not_served(stand, kind, entry, as_of):
    read = stand(kind, served=False).rows
    assert await read(entry, _PEOPLE, as_of and _default()) == [(7, "Ada")]


@each_entry
@each_kind
async def test_the_statements_own_reference_is_read_at_the_requests_time(stand, kind, entry):
    read = stand(kind).rows
    assert await read(entry, _ALLOWED) == NOW_ALLOWED
    assert await read(entry, _ALLOWED, _default()) == THEN_ALLOWED


@each_entry
@pytest.mark.parametrize("times", ["as_of", "both"])
@pytest.mark.parametrize("kind", ["versioned", "captured", "over versioned", "over captured"])
async def test_the_statements_own_reference_is_read_at_the_requests_valid_time(
    stand, kind, entry, times
):
    assert await stand(kind).rows(entry, _ALLOWED, _default(times)) == THEN_ALLOWED


@each_entry
@each_kind
async def test_one_statement_reads_the_table_then_and_its_rule_now(stand, kind, entry):
    sql = f"SELECT p.id, p.name FROM sales.people AS p UNION ALL {_ALLOWED}"
    read = stand(kind).rows
    assert await read(entry, sql, _default()) == sorted([(7, "Ada"), *THEN_ALLOWED])


@each_entry
@pytest.mark.parametrize("kind", _STORES)
async def test_a_references_own_time_is_not_its_rules_under_the_same_alias(stand, kind, entry):
    """The rule reads its table as ``p``, as the statement reads its timed reference."""
    timed = f"SELECT p.id, p.allowed FROM sales.rights(as_recorded => '{_THEN}') AS p"
    read = stand(kind).rows
    assert await read(entry, f"{timed} UNION ALL {_PEOPLE}") == sorted([(7, "Ada"), *THEN_ALLOWED])


@each_entry
@each_kind
@pytest.mark.parametrize("as_of", [None, "then"])
async def test_a_kept_views_input_rule_reads_its_table_now(stand, kind, entry, as_of):
    """The rule on ``sales.people`` filters the history ``sales.hist`` keeps of it."""
    rows = [(7, "Ada")] if as_of is None else [(7, "Ada v1")]
    sql = "SELECT h.id, h.customer_name FROM sales.hist AS h"
    assert await stand(kind).rows(entry, sql, as_of and _default()) == rows


@each_entry
@each_kind
async def test_a_views_own_rule_reads_its_table_now(stand, kind, entry):
    read = stand(kind, on=HIST).rows
    sql = "SELECT h.id, h.customer_name FROM sales.hist AS h"
    assert await read(entry, sql, _default()) == [(7, "Ada v1")]


@each_entry
@each_kind
async def test_an_expanded_views_own_rule_reads_its_table_now(stand, kind, entry):
    """``sales.customer`` is read through its definition, its own rule put in with it."""
    read = stand(kind, on=1).rows
    sql = "SELECT c.id, c.customer_name FROM sales.customer AS c"
    assert await read(entry, sql, _default()) == [(7, "Ada")]


@each_entry
@each_kind
async def test_a_writes_rule_reads_its_table_now(stand, kind, entry):
    """A session's time holds for its writes too: the rows written are those the rule allows now."""
    sql = "UPDATE sales.people SET name = 'X' WHERE id > 0"
    assert await stand(kind).written(entry, sql, _default()) == [7]


each_place = pytest.mark.parametrize("here", ["open", "closed", "none"])
two_sources = pytest.mark.parametrize("kind", ["versioned", "over versioned"])


@each_entry
@two_sources
@each_place
@pytest.mark.parametrize("served", [True, False])
async def test_a_rule_reads_its_table_in_another_source(stand, kind, here, entry, served):
    """The statement is routed where both sources are read, whatever the people's own source holds
    under the rule's table's name, and its rows are kept by the tables the rule reads."""
    stood = stand(kind, here=here, served=served)
    reads = {PEOPLE, RIGHTS, *([GRANTS] if kind.startswith("over") else [])}
    for as_of in (None, _default()):
        plan = await _plan(stood.state, entry, _PEOPLE, "ruled", as_of, kept=True)
        assert plan.route is Route.ENGINE
        assert stood.ran(plan.physical_tree).fetchall() == [(7, "Ada")]
        assert set(plan.cache_table_ids) == reads


@each_entry
@two_sources
@each_place
@pytest.mark.parametrize("served", [True, False])
@pytest.mark.parametrize("right", ["the read rule's", "the grant's"])
@pytest.mark.parametrize(
    "write", ["UPDATE sales.people SET name = 'X' WHERE id > 0", "DELETE FROM sales.people"]
)
async def test_a_write_is_of_the_rows_another_sources_table_allows(
    stand, kind, here, entry, served, right, write
):
    """The rule's table is in another source than the rows, so their keys are read first."""
    if right == "the grant's":
        stood = stand(kind, here=here, served=served, reaches=_RULE, rule="id > 0")
    else:
        stood = stand(kind, here=here, served=served)
    plan = await _plan(stood.state, entry, write, "ruled", None)
    assert plan.keyed_write is not None
    assert await stood.written(entry, write) == [7]


@each_entry
@two_sources
@pytest.mark.parametrize("here", ["open", None])
@pytest.mark.parametrize("check", [None, _RULE])
@pytest.mark.parametrize(
    ("write", "refusal"),
    [
        (
            "INSERT INTO sales.people (id, name, region) VALUES (7, 'X', 'east')",
            "cannot be decided before writing",
        ),
        (
            "INSERT INTO sales.people (id, name, region) SELECT id, name, region FROM sales.people",
            "cannot be applied to the rows of an INSERT",
        ),
        (
            "MERGE INTO sales.people AS t USING (SELECT 8 AS n) AS s ON t.id = s.n "
            "WHEN MATCHED THEN UPDATE SET name = 'X'",
            "MERGE into 'people'",
        ),
    ],
)
async def test_a_write_its_rule_cannot_judge_is_refused_by_name(
    stand, kind, here, entry, check, write, refusal
):
    from provisa.compiler.write_admission import WriteNotAdmitted

    stood = stand(kind, here=here, check=check)
    with pytest.raises(WriteNotAdmitted, match=refusal) as refused:
        await _plan(stood.state, entry, write, "ruled", None)
    assert "grants" not in str(refused.value) and "rights" not in str(refused.value)


@each_entry
@two_sources
@pytest.mark.parametrize("served", [True, False])
@each_place
async def test_combined_roles_read_a_mask_by_another_sources_table(
    stand, kind, here, entry, served
):
    from provisa.security.meta_role import ensure_meta_role

    stood = stand(kind, here=here, served=served)
    both = ensure_meta_role(stood.state, ["ruled", "masked"])
    try:
        for as_of in (None, _default()):
            read = await stood.rows(entry, _PEOPLE, as_of, role=both)
            assert read == [(7, "Ada"), (8, "***")]
    finally:
        for held in (stood.state.meta_roles, stood.state.meta_resolved_at):
            held.pop(both)


@each_entry
@two_sources
@pytest.mark.parametrize("served", [True, False])
@pytest.mark.parametrize("here", ["open", "none", None])
async def test_an_approval_filter_reads_its_table_now(
    stand, kind, here, entry, served, monkeypatch
):
    from provisa.audit.context import audit_identity_scope
    from provisa.auth.approval_hook import ApprovalHookConfig, ApprovalResponse

    class Hook:
        async def evaluate(self, _request: Any) -> ApprovalResponse:
            return ApprovalResponse(True, "", _RULE)

    stood = stand(kind, here=here, served=served)
    for name, value in (
        ("approval_hook", Hook()),
        ("approval_hook_config", ApprovalHookConfig(scope="")),
        ("table_approval_hooks", {PEOPLE: True}),
        ("source_approval_hooks", {}),
    ):
        monkeypatch.setattr(stood.state, name, value, raising=False)
    with audit_identity_scope("dana@x", "http"):
        for as_of in (None, _default()):
            assert await stood.rows(entry, _PEOPLE, as_of, role="analyst") == [(7, "Ada")]


@two_sources
@pytest.mark.parametrize("served", [True, False])
@pytest.mark.parametrize("here", ["open", "none", None])
async def test_a_subscription_reads_what_its_rule_allows_now(
    stand, kind, here, served, monkeypatch
):
    """Each poll runs the statement anew: a right withdrawn between two is gone from the second."""
    from provisa.audit.context import SystemReader
    from provisa.core.request_context import require_current_org
    from provisa.executor.result import QueryResult
    from provisa.live.governed import GovernanceKey, governed_rows

    stood = stand(kind, here=here, served=served)

    async def run(plan: Any) -> QueryResult:
        return QueryResult(
            rows=stood.ran(plan.physical_tree).fetchall(), column_names=["id", "name"]
        )

    monkeypatch.setattr(_pipeline, "_execute_plan", run)
    key = GovernanceKey(require_current_org(), "ruled", (), reader=SystemReader.LIVE_OUTPUT)
    assert await governed_rows(_PEOPLE, key) == [{"id": 7, "name": "Ada"}]
    name = "grants" if kind.startswith("over") else "rights"
    stood.con.execute(
        f"INSERT INTO {'pg' if here is None else 'pg2'}.public.{name} "
        f"VALUES (4, 7, 'no', DATE '{NOW[:10]}', TIMESTAMP '{NOW}' + INTERVAL 1 DAY)"
    )
    assert await governed_rows(_PEOPLE, key) == []


@each_entry
@pytest.mark.parametrize("as_of", [None, "then"])
async def test_a_view_named_like_the_table_under_it_is_read_through_it(stand, entry, as_of):
    """``sales.rights`` is a view over a table its source keeps as ``sales.rights`` too, which the
    role is not served."""
    stood = stand("over versioned", namesake=True)
    assert await stood.rows(entry, _PEOPLE, as_of and _default()) == [(7, "Ada")]
    sql = "UPDATE sales.people SET name = 'X' WHERE id > 0"
    assert await stood.written(entry, sql, as_of and _default()) == [7]


@each_entry
@pytest.mark.parametrize(
    "name", ["pg2.public.grants", "public.grants", "sales.grants", "pg.public.grants"]
)
async def test_a_rules_table_is_no_name_of_the_role(stand, entry, name):
    """A table the rule alone reads is refused by every name, in a statement the rule is on too."""
    stood = stand("over versioned", here="open", served=False)
    for sql in (
        f"SELECT g.id, g.allowed FROM {name} AS g",
        f"SELECT p.id FROM sales.people AS p JOIN {name} AS g ON g.id = p.id",
    ):
        with pytest.raises(Exception, match="grants|not visible to this role") as refused:
            await _plan(stood.state, entry, sql, "ruled", None)
        assert isinstance(refused.value, (PermissionError, ValueError))


@each_entry
@pytest.mark.parametrize("as_of", [None, "then"])
async def test_a_clients_name_for_the_table_under_a_view_reads_no_more(stand, entry, as_of):
    """The rule reads the source's ``sales.rights``; a statement that names it is refused."""
    stood = stand("over versioned", namesake=True)
    sql = "SELECT r.id, r.allowed FROM pg.sales.rights AS r"
    with pytest.raises((PermissionError, ValueError), match="rights"):
        await stood.rows(entry, sql, as_of and _default())


@each_entry
@two_sources
@pytest.mark.parametrize("served", [True, False])
async def test_a_rule_reads_its_own_table_not_one_of_the_same_name(stand, kind, entry, served):
    """The people's source serves another table by that schema and name, whose "allowed" is
    another column."""
    stood = stand(kind, here="open", homonym=True, served=served)
    for as_of in (None, _default()):
        assert await stood.rows(entry, _PEOPLE, as_of) == [(7, "Ada")]


@each_entry
@pytest.mark.parametrize("homonym", [True, False])
@pytest.mark.parametrize("served", [True, False])
async def test_a_table_the_view_joins_is_read_as_its_own_too(stand, entry, homonym, served):
    stood = stand("over versioned", here="open", joined=True, homonym=homonym, served=served)
    for as_of in (None, _default()):
        plan = await _plan(stood.state, entry, _PEOPLE, "ruled", as_of, kept=True)
        assert stood.ran(plan.physical_tree).fetchall() == [(7, "Ada")]
        assert set(plan.cache_table_ids) == {PEOPLE, RIGHTS, GRANTS, OFFICES}


_REFS = "SELECT r.column_name FROM ontology._term_refs AS r"


@pytest.fixture
def commit(monkeypatch):
    """The model's one commit, which holds the ontology at every instant asked."""
    from provisa.core import term_history

    monkeypatch.setattr(term_history, "ontology_at", lambda _org, _env, _at: _COMMIT)


@pytest.mark.parametrize("glossary", ["read", "kept"])
@pytest.mark.parametrize(
    "rule",
    [
        "term_id IN (SELECT t.id FROM ontology._terms AS t WHERE t.status = 'approved')",
        "EXISTS (SELECT 1 FROM ontology._terms AS t WHERE t.status = 'approved' AND t.id = term_id)",
        "term_id = (SELECT MIN(a.id) FROM sales.approved AS a)",
        "term_id IN (SELECT a.id FROM sales.approved AS a)",
        "NOT term_id NOT IN (SELECT a.id FROM sales.approved AS a) OR column_name = 'none'",
    ],
)
async def test_ids_of_two_instants_are_not_compared(stand, commit, rule, glossary):
    """A commit numbers its terms for itself: its term 1 is not the live term 1."""
    stood = stand("versioned", on=REFS, rule=rule, glossary=glossary)
    assert await stood.rows("compiled", _REFS) == [("zeta",)]
    for sql in (
        _REFS,
        f"SELECT c.column_name FROM ({_REFS}) AS c",
        f"WITH c AS ({_REFS}) SELECT c.column_name FROM c",
        f"{_REFS} UNION ALL SELECT p.name FROM sales.people AS p",
    ):
        with pytest.raises(ValueError, match="ontology._term_refs: as_of is not read here") as no:
            await stood.rows("compiled", sql, _default("as_of"))
        assert "_terms" not in str(no.value) and "approved" not in str(no.value)


async def test_combined_roles_compare_no_ids_of_two_instants(stand, commit):
    from provisa.security.meta_role import ensure_meta_role

    rule = "term_id IN (SELECT t.id FROM ontology._terms AS t WHERE t.status = 'approved')"
    stood = stand("versioned", on=REFS, rule=rule, glossary="read")
    both = ensure_meta_role(stood.state, ["ruled", "masked"])
    try:
        # A row "masked" reads, whatever the rule says of it.
        assert await stood.rows("compiled", _REFS, role=both) == [("alpha",), ("zeta",)]
        read = await stood.rows("compiled", _REFS, _default("as_of"), role=both)
        assert read == [("alpha",), ("zeta",)]
    finally:
        for held in (stood.state.meta_roles, stood.state.meta_resolved_at):
            held.pop(both)


@pytest.mark.parametrize("glossary", ["read", "kept"])
async def test_a_rule_comparing_a_name_reads_the_ontology_now(stand, commit, glossary):
    rule = "column_name IN (SELECT t.name FROM ontology._terms AS t WHERE t.status = 'approved')"
    stood = stand("versioned", on=REFS, rule=rule, glossary=glossary)
    assert await stood.rows("compiled", _REFS) == [("zeta",)]
    assert await stood.rows("compiled", _REFS, _default("as_of")) == [("zeta",)]
    stood.con.execute("UPDATE provisa_admin.org._terms_ontology SET status = 'draft'")
    assert await stood.rows("compiled", _REFS, _default("as_of")) == []


async def test_another_tables_rule_reads_the_ontology_beside_one_read_at_an_instant(stand, commit):
    """The rule compares the people's ids, which no commit numbers."""
    rule = "id - 6 IN (SELECT a.id FROM sales.approved AS a)"
    stood = stand("versioned", rule=rule, glossary="read")
    sql = f"{_REFS} UNION ALL SELECT p.name FROM sales.people AS p"
    read = await stood.rows("compiled", sql, _default("as_of"))
    assert read == [("Ada",), ("alpha",), ("zeta",)]


@each_entry
@pytest.mark.parametrize(
    ("kind", "served", "withdrawn"),
    [
        ("over versioned", True, True),
        ("over versioned", True, False),
        ("bitemporal", False, True),
        ("over bitemporal", False, True),
    ],
)
async def test_a_parameters_values_are_read_as_the_statement_governed_them(
    stand, monkeypatch, kind, served, withdrawn, entry
):
    """REQ-1986, REQ-1893: the ids ``sales.customer`` gives the parameter are read as the statement
    governed them. The view's own rule reads ``sales.rights``, a view over the table of versions
    ``sales.grants``, which governance put in its place: governed again, that table's own name was
    refused. Not ``served``: the rule's table is no table of the role's, which was looked for among
    them. The values are the view's rows as the statement reads them."""
    stood = stand(kind, on=CUSTOMER, here="same", served=served, withdrawn=withdrawn, pets=True)
    read = await stood.rows(entry, "SELECT c.id FROM sales.customer AS c")
    if served:
        assert read == [(7,)]

    async def execute(plan: Any, *_state: Any) -> Any:
        return SimpleNamespace(rows=_run(stood, plan).fetchall())

    from provisa.api.data import materialization

    bind, bound = materialization.bind_statement, []

    async def binding(*given: Any) -> Any:
        bound.append(await bind(*given))
        return bound[-1]

    monkeypatch.setattr(_pipeline, "_execute_plan", execute)
    monkeypatch.setattr(materialization, "bind_statement", binding)
    await _plan(stood.state, entry, _BY_KEY, "ruled", None)
    # Each call the source is asked for: one an id of the view's.
    calls = [
        call
        for b in bound
        for call in ([b.nf_args] if b.nf_args else [a for _t, a in b.reads.values()])
    ]
    assert calls == [{"petId": id_} for (id_,) in read], bound


_BY_KEY = (
    'SELECT k.id FROM sales.pets AS k WHERE k."_nf_petId" IN (SELECT c.id FROM sales.customer AS c)'
)


def _run(stood: Any, plan: Any) -> Any:
    """The rows of ``plan``, on DuckDB: a statement routed to its source is run as its text."""
    if plan.route is Route.DIRECT:
        stood.con.execute("USE pg.public")
        text = sqlglot.transpile(plan.exec_sql or plan.sql, read="postgres", write="duckdb")[0]
        return stood.con.execute(text, list(plan.exec_params or []))
    return stood.ran(plan.physical_tree)


@two_sources
@pytest.mark.parametrize("served", [True, False])
@pytest.mark.parametrize(
    "write",
    [
        "INSERT INTO sales.book (id, name, region) SELECT id, name, region FROM sales.people",
        "MERGE INTO sales.book AS t USING (SELECT p.id, p.name FROM sales.people AS p) AS s "
        "ON t.id = s.id WHEN MATCHED THEN UPDATE SET name = s.name",
    ],
)
async def test_a_refused_write_names_no_source_its_statement_does_not(stand, kind, served, write):
    """REQ-039: a compiled write that may not be carried across sources is refused, and what the
    refusal names of the sources read is what the statement names: the rule on the people reads
    ``sales.rights`` in pg2, through a view of its own source or directly."""
    stood = stand(kind, here="open", served=served, book=True)
    with pytest.raises(PermissionError, match=r"\[V006\]") as refused:
        await _plan(stood.state, "compiled", write, "ruled", None)
    said = str(refused.value)
    assert "another source through a row rule" in said
    assert "pg2" not in said and "__derived__" not in said


@each_entry
async def test_a_parameters_values_are_read_under_the_roles_time_limit(stand, monkeypatch, entry):
    """REQ-1174, REQ-1905: the read of a parameter's values runs before the statement, under a
    record of its own, so the role's time limit holds on it as on any statement it sends."""
    from provisa.audit.context import audit_identity_scope
    from provisa.core import request_deadline

    stood = stand("over versioned", on=CUSTOMER, here="same", pets=True)
    role = stood.state.roles["ruled"]
    limit = {**(role["rate_limit"] or {}), "max_query_time_ms": 5000}
    monkeypatch.setitem(role, "rate_limit", limit)
    left: list[float | None] = []

    async def read(plan: Any, _state: Any) -> Any:
        deadline = request_deadline.current()
        left.append(None if deadline is None else deadline.remaining())
        return SimpleNamespace(rows=_run(stood, plan).fetchall())

    monkeypatch.setattr(_pipeline, "_execute_plan_bound", read)
    with audit_identity_scope("ada", "http"):
        await _plan(stood.state, entry, _BY_KEY, "ruled", None)
    assert left and all(seconds is not None and seconds <= 5 for seconds in left), left


@each_entry
async def test_a_rules_kept_history_is_read_now_under_a_requests_time(stand, monkeypatch, entry):
    """REQ-1893, REQ-2131: ``sales.rights`` keeps its history of the ledger, which a rule of the
    role narrows; its log holds versions of an earlier definition before February. Read by the
    rule on the people, it is read now, whatever time the request says; read by the statement
    itself at that time, it is refused."""
    stood = stand("bitemporal")
    rules = stood.state.rls_contexts["ruled"].rules
    monkeypatch.setitem(rules, LEDGER, sqlglot.parse_one("id > 0", read="postgres"))
    monkeypatch.setattr("provisa.mv.coordination.log_since", AsyncMock(return_value=NOW))
    assert await stood.rows(entry, _PEOPLE, _default()) == [(7, "Ada")]
    with pytest.raises(PermissionError, match="earlier definition"):
        await stood.rows(entry, _ALLOWED, _default())


@each_entry
async def test_a_statement_the_hook_denies_reads_no_parameters_values(stand, monkeypatch, entry):
    """REQ-203, REQ-1986: the approval hook is asked for the statement before the values of its
    parameters are read: one it denies reads nothing, those values included."""
    from provisa.audit.context import audit_identity_scope
    from provisa.auth.approval_hook import ApprovalHookConfig, ApprovalResponse

    stood = stand("over versioned", on=CUSTOMER, here="same", pets=True)
    asked: list[tuple[str, ...]] = []

    class Hook:
        async def evaluate(self, request: Any) -> ApprovalResponse:
            asked.append(tuple(sorted(map(str, request.tables))))
            return ApprovalResponse(False, "not today")

    for name, value in (
        ("approval_hook", Hook()),
        ("approval_hook_config", ApprovalHookConfig(scope="")),
        ("table_approval_hooks", {PETS: True}),
        ("source_approval_hooks", {}),
    ):
        monkeypatch.setattr(stood.state, name, value, raising=False)
    reads: list[Any] = []

    async def read(plan: Any, _state: Any) -> Any:
        reads.append(plan)
        return SimpleNamespace(rows=_run(stood, plan).fetchall())

    monkeypatch.setattr(_pipeline, "_execute_plan_bound", read)
    with (
        audit_identity_scope("ada", "http"),
        pytest.raises(_pipeline.ApprovalDenied, match="not today"),
    ):
        await _plan(stood.state, entry, _BY_KEY, "ruled", None)
    assert asked and not reads, (asked, reads)


@each_entry
async def test_a_parameters_values_are_read_under_the_orgs_caps(stand, monkeypatch, entry):
    """REQ-1044, REQ-1909: the read of a parameter's values is a plan the pipeline mints, before
    the statement's own plan exists, so it carries the org's tier ceilings and the capped sources
    it reads live as the statement does."""
    from provisa.core import commerce, request_context
    from provisa.federation import live_concurrency

    stood = stand("over versioned", on=CUSTOMER, here="same", pets=True)
    tier = object()
    monkeypatch.setattr(request_context, "require_current_org", lambda: "org1")

    async def caps_for_org(_state: Any, _org: Any) -> Any:
        return {"marker": 1}, tier

    async def live_caps_for_plan(_state: Any, _plan: Any) -> Any:
        return "org1", [("pg", 3)]

    monkeypatch.setattr(commerce, "caps_for_org", caps_for_org)
    monkeypatch.setattr(commerce, "tier_session_hints", lambda caps: {})
    monkeypatch.setattr(live_concurrency, "live_caps_for_plan", live_caps_for_plan)
    keys: list[Any] = []

    async def execute(plan: Any, *_state: Any) -> Any:
        keys.append((plan.tier_caps, plan.tier_plan, tuple(plan.live_caps), plan.live_caps_org))
        return SimpleNamespace(rows=_run(stood, plan).fetchall())

    monkeypatch.setattr(_pipeline, "_execute_plan", execute)
    outer = await _plan(stood.state, entry, _BY_KEY, "ruled", None)
    assert (outer.tier_caps, tuple(outer.live_caps)) == ({"marker": 1}, (("pg", 3),))
    assert keys == [({"marker": 1}, tier, (("pg", 3),), "org1")], keys


@each_entry
async def test_a_parameters_values_are_read_no_further_than_the_calls_cap(
    stand, monkeypatch, entry
):
    """REQ-1986: the read of a parameter's values asks its source for no more rows than the calls
    cap needs to refuse the statement: the cap and two (a NULL among its distinct rows asks
    nothing). The people the customer view reads are 24, the cap 2: four are read, and the
    statement is refused by the cap as it would be had all 24 been read."""
    from provisa.core import settings_registry
    from provisa.core.parameter_binding import CALLS_SETTING, ParameterCallsOverCap

    stood = stand("over versioned", on=CUSTOMER, here="same", pets=True, rule="id > 0")
    stood.con.execute(
        "INSERT INTO pg.public.people SELECT i, 'p' || i, 'east' FROM range(9, 31) AS r(i)"
    )
    value = settings_registry.value
    monkeypatch.setattr(
        settings_registry, "value", lambda key: 2 if key == CALLS_SETTING else value(key)
    )
    read: list[int] = []

    async def execute(plan: Any, *_state: Any) -> Any:
        rows = _run(stood, plan).fetchall()
        read.append(len(rows))
        return SimpleNamespace(rows=rows)

    monkeypatch.setattr(_pipeline, "_execute_plan", execute)
    with pytest.raises(ParameterCallsOverCap):
        await _plan(stood.state, entry, _BY_KEY, "ruled", None)
    assert read == [4], read
