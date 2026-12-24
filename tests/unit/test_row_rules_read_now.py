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

from types import SimpleNamespace
from typing import Any

import pytest
import sqlglot
from sqlglot import exp

from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler.stage2 import GovernanceContext, _own_rule
from provisa.mv.bitemporal import request_as_of
from provisa.mv.models import MVStatus
from tests.unit.test_history_view_rights import (  # noqa: F401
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

RIGHTS, GRANTS, LEDGER = 9, 10, 11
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
def stand(model, monkeypatch):  # noqa: F811
    """Builds the model with ``sales.rights`` kept as ``kind`` and the role "ruled" under
    ``rule`` on the table ``on``; answers what runs a statement as that role. Not ``served``: the
    role is served no column of the tables the rule reads."""
    from provisa.api import app_loaders
    from provisa.compiler.introspect import ColumnMetadata
    from provisa.mv.bitemporal_capture import captured_table_rows, log_id, log_mv
    from provisa.security.masking import reader_masks
    from tests.sql_text import lower_to_catalog_physical

    state, engine = model.state, model.engine

    def build(kind: str, *, on: int = PEOPLE, rule: str = _RULE, served: bool = True) -> Any:
        over = kind.startswith("over ")
        kept = kind.removeprefix("over ")
        name, table_id = ("grants", GRANTS) if over else ("rights", RIGHTS)
        _store(engine.con, name, kept)
        added = [_registered(table_id, name, kept)]
        if over:
            added.append(_table(RIGHTS, "rights", ["id", "allowed"]))
        if not served:
            for column in (c for table in added for c in table["columns"]):
                column["visible_to"] = ["analyst"]
        if kept == "bitemporal":
            # What the history was kept of: a table no rule is on.
            added.append(_table(LEDGER, "ledger", ["id", "allowed"], source_id="pg"))
        tables = [*state.tables, *added]
        people = next(t for t in tables if t["id"] == PEOPLE)
        people.update(
            write_ops=["update"],
            write_grants=[
                {
                    "role": "ruled",
                    "operation": "update",
                    "columns": ["name"],
                    "rows": None,
                    "check": None,
                    "presets": {},
                }
            ],
        )
        people["columns"][0]["is_primary_key"] = True
        monkeypatch.setattr(state, "source_dialects", {"pg": "postgres"}, raising=False)
        monkeypatch.setattr(
            state, "source_types", {**state.source_types, "lake": kept if kept in _LAKES else "s3"}
        )
        monkeypatch.setattr(state, "source_catalogs", {"pg": "pg", "lake": "lake"})
        app_loaders._build_and_register_schemas(
            roles=[
                {
                    "id": r,
                    "description": "t",
                    # No relationship is registered here: the guard on joins is not the subject.
                    "capabilities": ["usage", "write", "ignore_relationships"],
                    "domain_access": ["sales"],
                    "own_domain_access": ["sales"],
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
            domains=[{"id": "sales"}],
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
            views["sales.rights"] = lower_to_catalog_physical(
                "SELECT id, allowed FROM sales.grants", state.view_context
            )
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
        return SimpleNamespace(rows=rows, written=written, state=state)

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

    async def written(entry: str, sql: str, as_of: str | None) -> list[int]:
        """The keys of the people ``sql``, an UPDATE of the name to X, writes: those its key read
        answers where its rule reads another source, else those written once it has run."""
        plan = await _plan(state, entry, sql, "ruled", as_of)
        if plan.keyed_write is not None:
            _two, read, _route = plan.keyed_write
            return sorted(row[0] for row in ran(read.physical_tree).fetchall())
        ran(plan.physical_tree)
        done = engine.con.execute("SELECT id FROM pg.public.people WHERE name = 'X' ORDER BY id")
        return [row[0] for row in done.fetchall()]

    return build


async def _plan(state: Any, entry: str, sql: str, role: str, as_of: str | None) -> Any:
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.pgwire import _pipeline
    from tests.sql_text import entry_statement

    if entry == "raw":
        return await _pipeline._govern_and_route(sql, role, as_of=as_of)
    return await _pipeline._govern_and_route_compiled(
        entry_statement(sql),
        role,
        state=state,
        cache_hint=NO_CACHE_HINT,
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


async def test_a_rules_ontology_table_is_read_now_beside_one_read_at_an_instant(monkeypatch):
    from provisa.core import term_history
    from provisa.core.request_context import require_current_org
    from provisa.mv.time_travel import read_history

    asked = []

    def ontology_at(org, _env, at):
        asked.append((org, at.isoformat()))
        return {"_terms": [{"id": 1}]}

    monkeypatch.setattr(term_history, "ontology_at", ontology_at)
    monkeypatch.setattr(term_history, "is_history_table", lambda _row: True)
    row = {
        "id": 1,
        "domain_id": "ontology",
        "table_name": "_terms",
        "columns": [{"column_name": "id", "data_type": "integer"}],
    }
    meta = SimpleNamespace(table_id=1, catalog_name="admin", schema_name="org", table_name="_terms")
    state, ctx = SimpleNamespace(tables=[row]), SimpleNamespace(tables={"t": meta})
    travel = request_as_of(_THEN, None)
    tree = sqlglot.parse_one("SELECT t.id FROM admin.org._terms AS t", read="postgres")
    gov = GovernanceContext()
    gov.table_map = {"admin.org._terms": 1}
    gov.all_columns = {1: [("id", "integer")]}
    rule = sqlglot.parse_one("id IN (SELECT r.id FROM admin.org._terms AS r)", read="postgres")
    tree.set("where", exp.Where(this=_own_rule(gov, 1, rule, "t")))

    assert await read_history(tree, state, ctx, travel)
    assert asked == [(require_current_org(), f"{_THEN}+00:00")]
    assert [t.name for t in tree.args["where"].find_all(exp.Table)] == ["_terms"]
    assert tree.args["from_"].find(exp.Table) is None
