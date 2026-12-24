# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 3f0f4f7e-52a4-4d0b-8a0e-6b1f2c7d9e15
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A GraphQL mutation answers what it selects, whatever the role reads of the table's other columns
(REQ-032 to REQ-036, REQ-039, REQ-194).

Each mutation is a GraphQL document the endpoint's handler is given, validated against the role's
own schema, compiled, governed, routed and run by the pipeline on the table's source: a PostgreSQL
database or a DuckDB file. What it answers and what the table then holds are compared."""

# Requirements: REQ-032, REQ-033, REQ-034, REQ-035, REQ-036, REQ-039, REQ-194

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import duckdb
import psycopg
import pytest
from graphql import parse, validate

from provisa.api.errors import ApiError
from provisa.compiler import naming
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.core import engine_memory
from provisa.executor.pool import SourcePool
from provisa.security.masking import MaskingRule, MaskType
from tests.embedded_pg import PASSWORD, ROLE
from tests.governed_pg import governed_database
from tests.pgwire_pg_model import build_state
from tests.write_governance import grants_over

_TABLE_ID = 7
_TYPES = {"id": "integer", "name": "varchar", "region": "varchar"}
_ROWS = [(1, "ann", "north"), (2, "bob", "north"), (3, "cid", "south")]
_CREATE = "CREATE TABLE public.people (id integer PRIMARY KEY, name varchar, region varchar)"
_INSERT = (
    "INSERT INTO public.people VALUES (1, 'ann', 'north'), (2, 'bob', 'north'), (3, 'cid', 'south')"
)

_MASKED = MaskingRule(MaskType.constant, value="M")
_FAKED = MaskingRule(MaskType.fake, fake="email()")
_FAKED_KEY = MaskingRule(MaskType.fake, fake="uniform(min=1, max=9)")
#: Each role, with the columns it is not served and those it reads by a rule.
_ROLES: dict[str, tuple[set[str], dict[str, MaskingRule]]] = {
    "whole": (set(), {}),
    "hidden": ({"name"}, {}),
    "hidden_key": ({"id"}, {}),
    "masked": (set(), {"name": _MASKED}),
    "faked": (set(), {"name": _FAKED}),
    "faked_key": (set(), {"id": _FAKED_KEY}),
}


def _table(source: str, schema: str, preset: str | None) -> dict[str, Any]:
    return {
        "id": _TABLE_ID,
        "source_id": source,
        "domain_id": schema,
        "schema_name": schema,
        "table_name": "people",
        "gql_naming_convention": preset,
        "columns": [
            {
                "column_name": c,
                "data_type": t,
                "is_primary_key": c == "id",
                "visible_to": [r for r, (hidden, _) in _ROLES.items() if c not in hidden],
            }
            for c, t in _TYPES.items()
        ],
        "write_grants": [g for r in _ROLES for g in grants_over(r, list(_TYPES)).values()],
    }


class _Served:
    """The table on one source, served to each role by one state."""

    def __init__(self, kind: str, pool: SourcePool, schema: str, preset: str | None, rows) -> None:
        self.rows = rows
        table = _table("shop", schema, preset)
        types = {
            _TABLE_ID: [
                ColumnMetadata(column_name=c, data_type=t, is_nullable=c != "id")
                for c, t in _TYPES.items()
            ]
        }
        self.state = build_state(pool, [table], types)
        table |= {
            "write_ops": ["delete", "insert", "update"],
            "write_returns_rows": True,
            "write_refused_forms": [],
        }
        self.state.source_types = {"shop": kind}
        self.state.tracked_functions = {}
        self.state.admin_db = None
        self.state.tracked_webhooks = {}
        self.state.source_dialects = {"shop": "postgres" if kind == "postgresql" else kind}
        self.state.tables = [table]
        naming.configure(gql="apollo_graphql", sql="snake")
        self.schemas, contexts, roles = {}, {}, {}
        for role_id in _ROLES:
            role = {
                "id": role_id,
                "description": "Test role.",
                "capabilities": ["usage", "write", "full_results"],
                "domain_access": ["*"],
            }
            given = SchemaInput(
                tables=[table],
                relationships=[],
                column_types=types,
                naming_rules=[],
                role=role,
                domains=[{"id": schema, "graphql_alias": None}],
                source_types={"shop": kind},
            )
            self.schemas[role_id] = generate_schema(given)
            contexts[role_id], roles[role_id] = build_context(given), role
        self.state.contexts = contexts
        self.state.rls_contexts = {role_id: RLSContext.empty() for role_id in _ROLES}
        self.state.roles = roles
        self.state.masking_rules = {
            (_TABLE_ID, role_id): {c: (rule, _TYPES[c]) for c, rule in rules.items()}
            for role_id, (_, rules) in _ROLES.items()
            if rules
        }

    async def ask(self, role_id: str, text: str) -> Any:
        """The one field of the mutation ``text``, as the endpoint's handler answers it."""
        from provisa.api.data import table_written
        from provisa.api.data.mutations import _handle_mutation

        document = parse(text)
        assert not (wrong := validate(self.schemas[role_id], document)), wrong
        # What follows a write is not this table's answer: its cached reads, its views, its events.
        with patch.object(table_written, "after_table_written", AsyncMock()):
            answer = await _handle_mutation(
                document, self.state.contexts[role_id], self.state, None, role_id
            )
        (value,) = answer["data"].values()
        return value


@pytest.fixture(scope="module")
def database(embedded_postgres):
    return governed_database(embedded_postgres, "test_mutation_answers_by_role").dsn


@pytest.fixture(params=["postgresql", "duckdb"])
def source(request, database, embedded_postgres, tmp_path, bind_org, monkeypatch):
    """A function that serves the table, holding its rows, by a naming preset."""
    import provisa.api.app as app_mod
    from provisa.fakes import digest
    from provisa.pgwire import governed_plan

    bind_org("org-a")
    monkeypatch.setattr(digest, "_key", b"k" * 32)
    monkeypatch.setattr(governed_plan, "_rebuild_in_progress", lambda: False)
    pools: list[SourcePool] = []
    on_pg = request.param == "postgresql"
    path = str(tmp_path / "shop.duckdb")
    if on_pg:
        with psycopg.connect(database, autocommit=True) as conn:
            conn.execute("DROP TABLE IF EXISTS public.people")
            conn.execute(_CREATE)
            conn.execute(_INSERT)
    else:
        with duckdb.connect(path) as conn:
            conn.execute("CREATE SCHEMA public")
            conn.execute(_CREATE)
            conn.execute(_INSERT)

    async def rows() -> list[tuple]:
        read = "SELECT id, name, region FROM public.people ORDER BY id"
        if on_pg:
            with psycopg.connect(database) as conn:
                return conn.execute(read).fetchall()
        # Opened as the source's own driver holds the file.
        with engine_memory.connect(path, read_only=True) as conn:
            return conn.execute(read).fetchall()

    async def serve(preset: str | None = None) -> _Served:
        pool = SourcePool()
        pools.append(pool)
        name = "test_mutation_answers_by_role" if on_pg else path
        host, port = ("127.0.0.1", embedded_postgres.port) if on_pg else ("", 0)
        await pool.add("shop", request.param, host, port, name, ROLE, PASSWORD, made_at=0)
        served = _Served(request.param, pool, "public", preset, rows)
        monkeypatch.setattr(app_mod, "state", served.state, raising=False)
        return served

    yield serve


#: Each mutation of Provisa's own shape, the rows it counts and what the table then holds.
_COUNTED = {
    "insert": (
        'insertPeople(input: {id: 9, name: "zed", region: "east"})',
        1,
        [*_ROWS, (9, "zed", "east")],
    ),
    "insert of another column": (
        'insertPeople(input: {id: 9, region: "east"})',
        1,
        [*_ROWS, (9, None, "east")],
    ),
    "update": (
        'updatePeople(set: {name: "new"}, where: {region: {eq: "north"}})',
        2,
        [(1, "new", "north"), (2, "new", "north"), _ROWS[2]],
    ),
    "update of another column": (
        'updatePeople(set: {region: "new"}, where: {region: {neq: "none"}})',
        3,
        [(i, n, "new") for i, n, _ in _ROWS],
    ),
    "update of no row": (
        'updatePeople(set: {region: "new"}, where: {region: {eq: "none"}})',
        0,
        _ROWS,
    ),
    "upsert of a new row": (
        'upsertPeople(input: {id: 9, name: "zed"}, on_conflict: [id])',
        1,
        [*_ROWS, (9, "zed", None)],
    ),
    "upsert of a held row": (
        'upsertPeople(input: {id: 2, name: "new"}, on_conflict: [id])',
        1,
        [_ROWS[0], (2, "new", "north"), _ROWS[2]],
    ),
    "delete": ('deletePeople(where: {region: {eq: "north"}})', 2, [_ROWS[2]]),
    "delete of no row": ('deletePeople(where: {region: {eq: "none"}})', 0, _ROWS),
}


def _offers(role_id: str, field: str) -> bool:
    """Whether the role's schema takes the mutation: none names a column the role is not served."""
    hidden, _ = _ROLES[role_id]
    return not any(f"{c}:" in field or f"[{c}]" in field for c in hidden)


@pytest.mark.parametrize(
    ("role_id", "case"), [(r, c) for r in _ROLES for c in _COUNTED if _offers(r, _COUNTED[c][0])]
)
async def test_a_mutation_counts_the_rows_it_wrote(source, role_id, case):
    field, counted, held = _COUNTED[case]
    served = await source()
    assert await served.ask(role_id, f"mutation {{ {field} {{ affected_rows }} }}") == {
        "affected_rows": counted
    }
    assert await served.rows() == held


#: Each mutation of Hasura's shape that selects no column of a faked or masked one's.
_HASURA = {
    "insert": (
        'insert_people(objects: [{id: 8, name: "y"}, {id: 9, region: "z"}])'
        " { affected_rows returning { region } }",
        {"affected_rows": 2, "returning": [{"region": None}, {"region": "z"}]},
    ),
    "insert counted": (
        'insert_people(objects: [{id: 8, name: "y"}, {id: 9, name: "z"}]) { affected_rows }',
        {"affected_rows": 2},
    ),
    "insert_one": ('insert_people_one(object: {id: 9, name: "z"}) { region }', {"region": None}),
    "insert_one named by type": (
        'insert_people_one(object: {id: 9, name: "z"}) { __typename }',
        {"__typename": "people"},
    ),
    "update": (
        'update_people(_set: {name: "new"}, where: {region: {_eq: "north"}})'
        " { affected_rows returning { region } }",
        {"affected_rows": 2, "returning": [{"region": "north"}] * 2},
    ),
    "update counted": (
        'update_people(_set: {name: "new"}, where: {region: {_eq: "north"}}) { affected_rows }',
        {"affected_rows": 2},
    ),
    "update_by_pk of no row": (
        'update_people_by_pk(pk_columns: {id: 9}, _set: {name: "new"}) { __typename }',
        None,
    ),
    "delete": (
        'delete_people(where: {region: {_eq: "north"}}) { affected_rows returning { region } }',
        {"affected_rows": 2, "returning": [{"region": "north"}] * 2},
    ),
    "delete counted": (
        'delete_people(where: {region: {_eq: "north"}}) { n: affected_rows __typename }',
        {"n": 2, "__typename": "people_mutation_response"},
    ),
    "delete_by_pk": ("delete_people_by_pk(id: 3) { region }", {"region": "south"}),
}


@pytest.mark.parametrize("case", _HASURA)
@pytest.mark.parametrize("role_id", ["whole", "masked", "faked"])
async def test_a_mutation_returns_the_columns_it_selects(source, role_id, case):
    text, answer = _HASURA[case]
    served = await source("hasura_graphql")
    assert await served.ask(role_id, f"mutation {{ {text} }}") == answer


async def test_a_hidden_column_is_no_part_of_a_deletes_answer(source):
    served = await source("hasura_graphql")
    text = "mutation { delete_people(where: {id: {_lt: 3}}) { affected_rows returning { id } } }"
    assert await served.ask("hidden", text) == {
        "affected_rows": 2,
        "returning": [{"id": 1}, {"id": 2}],
    }
    assert await served.rows() == [_ROWS[2]]


@pytest.mark.parametrize(
    "text",
    [
        "delete_people(where: {id: {_eq: 1}}) { returning { name } }",
        'insert_people_one(object: {id: 9, region: "z"}) { name }',
        'update_people_by_pk(pk_columns: {id: 1}, _set: {region: "z"}) { id name }',
    ],
)
async def test_a_selected_column_is_answered_as_the_role_reads_it(source, text):
    """The whole one as it is, a masked one as its mask; a faked one is refused by name, and the
    write it would answer with it."""
    served = await source("hasura_graphql")
    with pytest.raises(ApiError) as refused:
        await served.ask("faked", f"mutation {{ {text} }}")
    assert refused.value.status_code == 403 and "'name'" in str(refused.value.detail)
    assert await served.rows() == _ROWS
    masked = await served.ask("masked", f"mutation {{ {text} }}")
    row = masked["returning"][0] if "returning" in masked else masked
    assert row["name"] == "M"
