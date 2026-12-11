# Copyright (c) 2026 Kenneth Stott
# Canary: 4e0a7b16-93cd-4f28-a5d7-c1e6f2083b94
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A catalog statement on a real control plane, for the tests of what a client reads (REQ-2190): the
model a test states is written to the store, and ``answer`` reads the real views through the real
routing. Governance is left out, as these tests are about the catalog's answers: row scope and
column rules are not exercised here."""

# Requirements: REQ-2190

from __future__ import annotations

from tests.bound_statements import duck
from typing import Any

import sqlglot
import sqlglot.expressions as exp
from psycopg.types.string import TextLoader
from sqlalchemy.engine import Engine

from provisa.api._meta_views import _META_TABLE_VIEWS
from provisa.core import schema_org
from provisa.core.pg_error import PostgresError, from_engine, postgres_error
from provisa.executor.result import QueryResult
from provisa.federation.duckdb_runtime import DuckDBFederationRuntime
from provisa.pgwire import catalog
from provisa.pgwire.client_statement import ClientStatement
from provisa.pgwire.catalog_route import addressed_statement
from provisa.transpiler.metadata_facts import CatalogFacts
from provisa.transpiler.metadata_functions import MetadataFunctionRefused
from provisa.transpiler.metadata_server_forms import RAISE_FUNCTIONS_SQL
from provisa.security.rights import Capability, has_capability
from provisa.transpiler.metadata_settings import (
    CLIENT_ROLE,
    set_statement,
    statement_settings,
)
from provisa.transpiler.transpile import transpile, transpile_to_duckdb
from provisa.transpiler.metadata_views import (
    CATALOG_VIEW_NAMES,
    NEUTRAL_VIEW_NAMES,
    SCOPE_COLUMN,
)

_SCHEMA = "org_default"
_SOURCE = "src"
_MODEL_TABLES = (
    "table_write_grants",
    "relationships",
    "table_columns",
    "registered_tables",
    "metrics",
    "tracked_functions",
    "roles",
    "domains",
    "sources",
)


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _insert(conn, table, **values) -> None:
    conn.execute(table.insert().values(**values))


def _write_tables(conn, ctx: Any, state: Any, domains: set[str]) -> None:
    t = schema_org
    col_types = state.schema_build_cache.get("column_types", {})
    pk_columns = _dict(getattr(ctx, "pk_columns", None))
    for tm in {m.table_id: m for m in ctx.tables.values()}.values():
        domain = _text(tm.domain_id) or _text(tm.schema_name) or "public"
        if domain not in domains:
            _insert(conn, t.domains, id=domain, description=f"The {domain} domain")
            domains.add(domain)
        alias = tm.table_name if _text(tm.original_table_name) else None
        _insert(
            conn,
            t.registered_tables,
            id=tm.table_id,
            source_id=_SOURCE,
            domain_id=domain,
            schema_name=_text(tm.schema_name) or "public",
            table_name=_text(tm.original_table_name) or tm.table_name,
            alias=_text(alias),
        )
        keys = pk_columns.get(tm.table_id, ())
        for column in col_types.get(tm.table_id, ()):
            _insert(
                conn,
                t.table_columns,
                table_id=tm.table_id,
                column_name=column.column_name,
                data_type=column.data_type,
                native_type=_text(column.native_type),
                subtype=_text(column.subtype),
                not_null=not column.is_nullable,
                is_primary_key=column.column_name in keys,
            )


def _write_grants(conn, state: Any, roles: set[str], tables: set[int]) -> None:
    t = schema_org
    for table in state.schema_build_cache.get("tables") or ():
        if table["id"] not in tables:
            continue
        for grant in table.get("write_grants") or ():
            if grant["role"] not in roles:
                _insert(conn, t.roles, id=grant["role"], description=grant["role"])
                roles.add(grant["role"])
            _insert(
                conn,
                t.table_write_grants,
                table_id=table["id"],
                role_id=grant["role"],
                operation=grant["operation"],
                presets=grant.get("presets") or [],
            )


def _write_joins(conn, ctx: Any) -> None:
    t = schema_org
    type_tables = {getattr(m, "type_name", ""): m.table_id for m in ctx.tables.values()}
    for n, ((source_type, _field), join) in enumerate(_dict(getattr(ctx, "joins", None)).items()):
        source = type_tables.get(source_type)
        if source is None or not join.target_column:
            continue
        _insert(
            conn,
            t.relationships,
            id=f"r{n}",
            source_table_id=source,
            source_column=join.source_column,
            target_table_id=join.target.table_id,
            target_column=join.target_column,
            cardinality=join.cardinality,
            relation_kind="related",
        )


def write_model(engine: Engine, role_id: str, state: Any) -> None:
    """The model ``state`` holds, as the store holds one."""
    t = schema_org
    ctx = state.contexts.get(role_id)
    with engine.begin() as conn:
        conn.exec_driver_sql(f"TRUNCATE {', '.join(_MODEL_TABLES)} CASCADE")
        _insert(conn, t.sources, id=_SOURCE, type="postgresql")
        roles = {role_id, *_dict(getattr(state, "roles", None))}
        for role in roles:
            _insert(conn, t.roles, id=role, description=role)
        tables: set[int] = set()
        if ctx is not None and isinstance(ctx.tables, dict):
            _write_tables(conn, ctx, state, set())
            _write_joins(conn, ctx)
            tables = {m.table_id for m in ctx.tables.values()}
        _write_grants(conn, state, roles, tables)
        config = getattr(state, "config", None)
        for metric in _list(getattr(config, "metrics", None)):
            _insert(
                conn,
                t.metrics,
                name=metric.name,
                expression=metric.expression,
                description=getattr(metric, "description", None),
            )


def _facts(state: Any, role_id: str) -> CatalogFacts:
    from provisa.pgwire.catalog_facts import role_facts

    return role_facts(role_id, state)


def plane_engine(held: Any) -> Engine:
    """An engine on control plane ``held`` with the catalog's views and what its forms call."""
    engine = held.engine(f"{held.url}?options=-csearch_path%3D{_SCHEMA},public")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA IF NOT EXISTS meta")
        for ddl in _META_TABLE_VIEWS.values():
            conn.exec_driver_sql(ddl.replace("%", "%%"))
        for name in (*NEUTRAL_VIEW_NAMES, *CATALOG_VIEW_NAMES):
            conn.exec_driver_sql(f"CREATE VIEW meta.{name} AS SELECT * FROM {_SCHEMA}.{name}")
        for statement in RAISE_FUNCTIONS_SQL:
            conn.exec_driver_sql(statement)
    return engine


def grant_catalog_client(engine: Engine) -> None:
    """REQ-2190: what the product's seed grants the client role (startup_seed._seed_catalog_client)
    on the views this plane carries. The admin terminal runs every client statement as that role
    (``SET LOCAL ROLE``); without USAGE on the org schema and SELECT on the views, PostgreSQL
    refuses the read ("permission denied for schema org_default"). The full seed also grants the
    ontology and ops relations, which a plane built off the template does not hold."""
    views = ", ".join(f"{_SCHEMA}.{name}" for name in (*NEUTRAL_VIEW_NAMES, *CATALOG_VIEW_NAMES))
    with engine.begin() as conn:
        conn.exec_driver_sql(f"GRANT USAGE ON SCHEMA {_SCHEMA} TO {CLIENT_ROLE}")
        conn.exec_driver_sql(f"GRANT SELECT ON {views} TO {CLIENT_ROLE}")


class Plane:
    """``answer``'s read of meta, on ``engine``: a state's model is written the first time a
    statement of that state reads it."""

    def __init__(self, engine: Engine, *, engine_is_postgres: bool = False) -> None:
        self.engine = engine
        self._written: tuple[int, str] | None = None
        self._runtime: DuckDBFederationRuntime | None = None
        # The PostgreSQL engine: a statement reading no table runs on a PostgreSQL, which the
        # plane's own server stands in for, rather than on DuckDB.
        self.engine_is_postgres = engine_is_postgres

    def read(
        self, statement: ClientStatement, role_id: str, state: Any, session: Any, _run: Any
    ) -> QueryResult:
        sql = statement.text.strip().rstrip(";")
        written = (id(state), role_id)
        if self._written != written:
            write_model(self.engine, role_id, state)
            self._written = written
        request = catalog._catalog_request(statement, role_id, state, session)
        try:
            addressed = addressed_statement(ClientStatement(_bare(sql)), request)
        except MetadataFunctionRefused as exc:
            raise PostgresError("0A000", str(exc)) from exc
        if not reads_a_table(addressed):
            return self._read_on_the_engine(statement, addressed)
        settings = statement_settings(
            role_id,
            _can_write(role_id, state),
            request.database,
            False,
            masked=(),
            session=request.session,
        )
        setting, values = set_statement(settings)
        positional = dict(zip([f"p{i}" for i in range(len(values))], values))
        with self.engine.begin() as conn:
            conn.connection.driver_connection.adapters.register_loader("json", TextLoader)
            conn.exec_driver_sql(_named(setting), positional)
            try:
                result = conn.exec_driver_sql(addressed.replace("%", "%%"))
            except Exception as exc:
                answered = postgres_error(exc)
                if answered is not None:
                    raise answered from exc
                raise
            described = [int(d[1]) for d in result.cursor.description]
            names = list(result.keys())
            rows = [tuple(r) for r in result.fetchall()]
        # Governance leaves a view's scope out of a star; this read is not governed.
        kept = [i for i, name in enumerate(names) if name != SCOPE_COLUMN]
        return catalog._as_declared(
            statement,
            QueryResult(
                rows=[tuple(row[i] for i in kept) for row in rows],
                column_names=[names[i] for i in kept],
                column_type_oids=[described[i] for i in kept],
            ),
        )

    def _read_on_the_engine(self, statement: ClientStatement, addressed: str) -> QueryResult:
        """A statement reading no table, as the pipeline routes it: the engine's, never the plane's
        (REQ-2190)."""
        if self.engine_is_postgres:
            return self._read_on_postgres(statement, addressed)
        if self._runtime is None:
            self._runtime = DuckDBFederationRuntime()
        try:
            answer = self._runtime.run_sync(duck(transpile_to_duckdb(addressed, generated=False)))
        except Exception as exc:
            answered = from_engine(exc)
            if answered is not None:
                raise answered from exc
            raise
        return catalog._as_declared(
            statement,
            QueryResult(
                rows=[tuple(r) for r in answer.rows],
                column_names=list(answer.column_names),
                column_types=list(answer.column_types or ()),
            ),
        )

    def _read_on_postgres(self, statement: ClientStatement, addressed: str) -> QueryResult:
        written = transpile(
            addressed, "postgres", generated=False
        )  # as the PostgreSQL engine is given it
        with self.engine.begin() as conn:
            conn.connection.driver_connection.adapters.register_loader("json", TextLoader)
            try:
                result = conn.exec_driver_sql(written.replace("%", "%%"))
            except Exception as exc:
                answered = postgres_error(exc)
                if answered is not None:
                    raise answered from exc
                raise
            described = [int(d[1]) for d in result.cursor.description]
            names = list(result.keys())
            rows = [tuple(r) for r in result.fetchall()]
        return catalog._as_declared(
            statement, QueryResult(rows=rows, column_names=names, column_type_oids=described)
        )


def reads_a_table(addressed: str) -> bool:
    """Whether the statement, as addressed, names any relation that is not its own CTE."""
    tree = sqlglot.parse_one(addressed, read="postgres")
    own = {c.alias.lower() for c in tree.find_all(exp.CTE)}
    return any(t.name.lower() not in own for t in tree.find_all(exp.Table) if t.name)


def _can_write(role_id: str, state: Any) -> bool:
    roles = _dict(getattr(state, "roles", None))
    return role_id in roles and has_capability(roles[role_id], Capability.WRITE)


def _bare(sql: str) -> str:
    import re

    return re.sub(r"\$\d+", "NULL", sql)


def _named(setting: str) -> str:
    import re

    return re.sub(r"\$(\d+)", lambda m: f"%(p{int(m[1]) - 1})s", setting)


def _text(value: Any) -> str | None:
    """A test's stated text; a stand-in's unset attribute is none."""
    return value if isinstance(value, str) else None
