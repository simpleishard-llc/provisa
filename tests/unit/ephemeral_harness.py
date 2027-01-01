# Copyright (c) 2026 Kenneth Stott
# Canary: 42b2e552-22a6-45fa-bfe2-0d151188026f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A session's ephemeral graph over one DuckDB connection, for unit tests (REQ-2176): the
session's tables are landed in it as the store holds them, the model's tables sit in its schema
``s``, and a statement runs through the seam exactly as a surface runs it."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import duckdb

from provisa.compiler.row_pairs import compared_directly
from provisa.compiler.sql_rewrite import lowered_to_catalog_physical
from provisa.compiler.sql_types import CompilationContext, TableMeta
from provisa.compiler.temp_tables import TempSession
from provisa.cypher.parser import parse_cypher
from provisa.cypher.write_translator import WriteTranslator, parse_cypher_write, written
from provisa.ephemeral import seam
from provisa.ephemeral.judge import judging
from provisa.gql.assembler import assemble_rows, to_serializable
from provisa.gql.graph_rewriter import apply_graph_rewrites
from provisa.gql.label_map import ColumnFacts, CypherLabelMap, NodeMapping
from provisa.gql.temporal import bindable
from provisa.gql.translator import cypher_to_sql
from provisa.pgwire import temp_exec
from provisa.transpiler.transpile import transpile_to_duckdb
from tests.unit import node_numbers_in_duckdb
from tests.unit.table_ids import table_id

_DUCK = {
    "text": "TEXT",
    "bigint": "BIGINT",
    "double": "DOUBLE",
    "boolean": "BOOLEAN",
    "json": "JSON",
    "date": "DATE",
    "timestamp": "TIMESTAMP",
    "timestamptz": "TIMESTAMPTZ",
    "time": "TIME",
    "zoned_time": "TIMETZ",
    "interval": "INTERVAL",
}


def _duck_type(kind: str) -> str:
    return f"{_duck_type(kind[5:-1])}[]" if kind.startswith("list<") else _DUCK[kind]


def model_node(label: str, columns: dict[str, str], domain: str | None = None) -> NodeMapping:
    return NodeMapping(
        label=f"{domain}:{label}" if domain else label,
        type_name=label,
        domain_label=domain,
        table_label=label,
        table_id=table_id(label),
        source_id="s",
        id_column="id",
        pk_columns=["id"],
        catalog_name="memory",
        schema_name="s",
        table_name=label.lower(),
        properties={c: c for c in columns},
        physical_properties={c: c for c in columns},
        property_types=tuple(columns.items()),
        column_facts=ColumnFacts(not_null=frozenset({"id"}), masked=frozenset()),
    )


class _Rows:
    """The store's in-place face (provisa.federation.session_rows) on the harness's DuckDB, whose
    session tables are named alone."""

    def __init__(self, duck: Any) -> None:
        self.duck = duck
        self.calls: list[str] = []

    async def insert(self, schema, table, columns, batch):
        self.calls.append(f"insert {table}")
        names = ", ".join(f'"{c}"' for c, _ in columns)
        self.duck.register("_rows", batch)
        self.duck.execute(f'INSERT INTO "{table}" ({names}) SELECT {names} FROM _rows')
        self.duck.unregister("_rows")

    async def delete(self, schema, table, key_columns, keys):
        self.calls.append(f"delete {table}")
        held = {c: [k[i] for k in keys] for i, c in enumerate(key_columns)}
        import pyarrow as pa

        self.duck.register("_keys", pa.table(held))
        same = " AND ".join(f'k."{c}" = t."{c}"' for c in key_columns)
        self.duck.execute(
            f'DELETE FROM "{table}" t WHERE EXISTS (SELECT 1 FROM _keys k WHERE {same})'
        )
        self.duck.unregister("_keys")

    def _alter(self, table, sql):
        # DuckDB alters no table an index stands on: dropped, altered, built again.
        held = self.duck.execute(
            "SELECT index_name, sql FROM duckdb_indexes() WHERE table_name = ?", [table]
        ).fetchall()
        for name, _ in held:
            self.duck.execute(f'DROP INDEX "{name}"')
        self.duck.execute(sql)
        for _, ddl in held:
            self.duck.execute(ddl)

    async def add_column(self, schema, table, column, kind):
        self.calls.append(f"add {table}.{column}")
        self._alter(table, f'ALTER TABLE "{table}" ADD COLUMN "{column}" {_duck_type(kind)}')

    async def retype(self, schema, table, column, kind):
        self.calls.append(f"retype {table}.{column}")
        self._alter(table, f'ALTER TABLE "{table}" ALTER COLUMN "{column}" TYPE {_duck_type(kind)}')

    async def index(self, schema, table, key_columns):
        self.calls.append(f"index {table}")
        cols = ", ".join(f'"{c}"' for c in key_columns)
        self.duck.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS "key_{table}" ON "{table}" ({cols})')

    async def lookup_index(self, schema, table, columns):
        self.calls.append(f"lookup {table} {','.join(columns)}")
        cols = ", ".join(f'"{c}"' for c in columns)
        name = f"on_{table}_{'_'.join(columns)}"
        self.duck.execute(f'CREATE INDEX IF NOT EXISTS "{name}" ON "{table}" ({cols})')

    async def drop_lookup_index(self, schema, table, columns):
        self.calls.append(f"drop {table} {','.join(columns)}")
        name = f"on_{table}_{'_'.join(columns)}"
        self.duck.execute(f'DROP INDEX IF EXISTS "{name}"')


class Session:
    """One session: its DuckDB, its model and its temporary tables. ``in_place``: the store
    writes them in place (provisa.federation.session_rows); else each is landed whole."""

    def __init__(
        self,
        monkeypatch: Any,
        model: dict[str, tuple[dict[str, str], str]],
        *,
        in_place: bool = True,
        relationships: list[Any] | None = None,
        domain: str = "",
    ) -> None:
        """``domain``: named before each label in its type's name, as a served model's types are
        (``S__Person`` of the label ``Person``)."""

        def typed(label: str) -> str:
            return f"{domain}__{label}" if domain else label

        self.duck = duckdb.connect()
        node_numbers_in_duckdb.register(self.duck)
        self.duck.execute("SET TimeZone = 'UTC'")
        self.duck.execute("CREATE SCHEMA s")
        nodes = {}
        for label, (columns, values) in model.items():
            ddl = ", ".join(f"{c} {t}" for c, t in columns.items())
            self.duck.execute(f"CREATE TABLE s.{label.lower()} ({ddl})")
            if values:
                self.duck.execute(f"INSERT INTO s.{label.lower()} VALUES {values}")
            nodes[typed(label)] = replace(model_node(label, columns), type_name=typed(label))
        rels = {
            r.field_name: replace(
                r, source_label=typed(r.source_label), target_label=typed(r.target_label)
            )
            for r in relationships or []
        }
        aliases: dict[str, list[Any]] = {}
        for r in rels.values():
            aliases.setdefault(r.rel_type.upper(), []).append(r)
        self.model = CypherLabelMap(
            nodes=nodes,
            relationships=rels,
            aliases=aliases,
            nodes_by_table={label: [typed(label)] for label in model},
        )
        #: Whether each read is judged by the relationship guard (REQ-603), as a role that does
        #: not ignore relationships is held to it.
        self.guarded = False
        self.session = TempSession()
        #: Each SQL statement the governed write path sent, in order.
        self.sent: list[str] = []
        #: What a write is refused by before it is sent, as the pipeline's admission refuses one.
        self.admit: Callable[[str], None] = lambda sql: None
        self.state = SimpleNamespace(
            federation_engine=SimpleNamespace(
                engine=SimpleNamespace(name="duckdb", materialize_store=lambda: "duck")
            )
        )
        duck = self.duck

        async def drop_table(_dsn, _schema, table):
            duck.execute(f'DROP TABLE IF EXISTS "{table}"')

        async def drop_schema(_dsn, _schema):
            # The session's tables are the ones outside the model's schema ``s``.
            for (table,) in duck.execute(
                "SELECT table_name FROM duckdb_tables() WHERE schema_name = 'main'"
            ).fetchall():
                duck.execute(f'DROP TABLE "{table}"')

        monkeypatch.setattr("provisa.federation.store_scope.drop_temp_table", drop_table)
        monkeypatch.setattr("provisa.federation.store_scope.drop_temp_schema", drop_schema)

        async def land(state, session, name, batch, columns):
            ddl = ", ".join(f'"{c}" {_duck_type(k)}' for c, k in columns)
            duck.execute(f'CREATE OR REPLACE TABLE "{name}" ({ddl})')
            duck.register("_batch", batch)
            duck.execute(f'INSERT INTO "{name}" SELECT * FROM _batch')
            duck.unregister("_batch")
            session.stored = True

        async def address(state, session, name):
            return f'"{name}"'

        def system_rows(state, sql, name):
            result = duck.execute(sql)
            return [d[0] for d in result.description], result.fetchall()

        self.rows = _Rows(duck) if in_place else None
        monkeypatch.setattr(temp_exec, "in_place", lambda state: self.rows)
        monkeypatch.setattr(temp_exec, "_land", land)
        monkeypatch.setattr(temp_exec, "_store_address", address)
        monkeypatch.setattr(temp_exec, "_system_rows", system_rows)
        from provisa.core import settings_registry

        limits = {"temp_tables.max_per_session": 50, "temp_tables.max_rows": 1000}
        real = settings_registry.value
        monkeypatch.setattr(
            settings_registry, "value", lambda key: limits[key] if key in limits else real(key)
        )

    def _lowered(self, ast: Any) -> Any:
        """``ast`` as the pipeline lowers it before an engine reads it: two hops of one MATCH held
        apart by comparing their rows (row_pairs, REQ-603), and a model table's column, read by
        the name it is published under (REQ-040), by the name it is stored by."""
        ctx = CompilationContext(
            tables={
                label: TableMeta(
                    table_id=nm.table_id,
                    field_name=nm.table_name,
                    type_name=label,
                    source_id=nm.source_id,
                    catalog_name=nm.catalog_name,
                    schema_name=nm.schema_name,
                    table_name=nm.table_name,
                )
                for label, nm in self.model.nodes.items()
            },
            physical_to_sql={
                (nm.table_id, stored): nm.properties[prop]
                for nm in self.model.nodes.values()
                for prop, stored in nm.physical_properties.items()
            },
        )
        return lowered_to_catalog_physical(compared_directly(ast), ctx)

    def _judge(self, ast: Any) -> None:
        """Refuse ``ast`` where it reads two model tables together along no relationship the model
        registers, as the pipeline does (sql_validator, V002)."""
        from provisa.compiler.join_guard import unrelated_tables
        from provisa.compiler.sql_validator import RegisteredJoins
        from provisa.compiler.sql_types import key_list
        from provisa.cypher.key_relationships import by_key

        at = {nm.table_name: nm for nm in self.model.nodes.values()}
        of = {nm.table_id: nm for nm in self.model.nodes.values()}

        def table_of(table: Any) -> int | None:
            return at[table.name].table_id if table.db == "s" else None

        keys = set()
        for r in self.model.relationships.values():
            if by_key(r):
                a = self.model.nodes[r.source_label].table_id
                b = self.model.nodes[r.target_label].table_id
                ac, bc = tuple(key_list(r.source_read)), tuple(key_list(r.target_read))
                keys |= {(a, b, ac, bc), (b, a, bc, ac)}
        joins = RegisteredJoins.of(keys)
        found = unrelated_tables(
            ast,
            resolve_table_id=table_of,
            columns_of=lambda i: {
                *of[i].physical_properties.values(),
                *of[i].properties.values(),
                *(c for a, _, held, _ in keys if a == i for c in held),
            },
            registered=joins.pairs,
            exempt_table=lambda i: False,
            same_remote_source=lambda a, b: False,
            primary_keys={i: frozenset(nm.pk_columns) for i, nm in of.items()},
            composite=joins.composite,
        )
        if found:
            pair = found[0]
            # In the order the test gives its tables: the guard's own is by table id, and an id
            # here is by which test of the process named the table first (table_ids).
            names = " and ".join(
                of[i].table_name
                for i in sorted((pair.left_table, pair.right_table), key=[*of].index)
            )
            raise PermissionError(f"Invalid JOIN: {names} ({pair.reason}): {ast.sql('postgres')}")

    def sql(self, query: str, params: dict[str, Any] | None = None) -> str:
        params = params or {}
        lm = seam.label_map(self.model, self.session)
        ast, _, graph_vars = cypher_to_sql(parse_cypher(query, lm), lm, params)
        ast = apply_graph_rewrites(ast, graph_vars, lm)
        return seam.expand(ast, lm, self.model, self.session).sql(dialect="postgres")

    async def read(self, query: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        lm = seam.label_map(self.model, self.session)
        ast, ordered, graph_vars = cypher_to_sql(parse_cypher(query, lm), lm, params)
        ast = apply_graph_rewrites(ast, graph_vars, lm)
        ast = seam.expand(ast, lm, self.model, self.session)
        if self.guarded:
            self._judge(ast)
        result = self.duck.execute(
            transpile_to_duckdb(self._lowered(ast).sql(dialect="postgres"), generated=True),
            [bindable(params[n]) for n in ordered],
        )
        columns = [d[0] for d in result.description]
        rows = assemble_rows([dict(zip(columns, r)) for r in result.fetchall()], graph_vars)
        return [to_serializable(r, keep_values=True) for r in rows]

    async def write(self, statement: str, params: dict[str, Any]) -> None:
        """The governed write path, as a surface runs it (written): its reads through the read
        path, each translated write sent to the source."""
        await self.written(parse_cypher_write(statement), params)

    async def written(self, ast: Any, params: dict[str, Any]) -> None:
        """The write planner run on ``ast`` (a Cypher write's, or a SPARQL update's): its reads
        through the read path, each translated write sent to the source."""

        async def read(query: str, values: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
            rows = await self.read(query, values)
            columns = list(rows[0]) if rows else []
            return columns, [[r[c] for c in columns] for r in rows]

        async def send(
            statement: Any, bound: list[Any]
        ) -> tuple[list[str], list[list[Any]], int | None]:
            sql = statement.sql(dialect="postgres")
            self.admit(sql)
            if judging():
                return [], [], 1  # admitted, as the pipeline admits it, and not done
            self.sent.append(sql)
            result = self.duck.execute(sql.replace('"memory".', ""), bound)
            columns = [d[0] for d in result.description or []]
            rows = [list(r) for r in result.fetchall()] if columns else []
            if columns == ["Count"] and " RETURNING " not in sql:
                # DuckDB answers a write with no RETURNING by its row count, as one row.
                return [], [], int(rows[0][0])
            return columns, rows, None

        await written(ast, WriteTranslator(self.model), params, read, send)

    def run(self, statement: str, **params: Any) -> Any:
        made = asyncio.run(
            seam.write(
                statement, params, self.model, self.session, self.state, self.read, self.write
            )
        )
        if made is not None:
            return made
        return asyncio.run(self.read(statement, params))

    def answer(self, statement: str, **params: Any) -> Any:
        """A read's rows as a surface answers the client (Bolt, HTTP): the session's own nodes
        as the session holds them, without their _id (ephemeral.seam.answered). The reads of a
        statement's own RUN keep it (run): a write finds the node again by it."""
        return seam.answered(self.run(statement, **params), self.session)
