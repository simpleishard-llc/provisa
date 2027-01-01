# Copyright (c) 2026 Kenneth Stott
# Canary: 3a9e6c27-1f48-4d5b-9e0a-7c2d8b4f6e13
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Discovery records the keys a source declares (REQ-2170).

A table's primary key, its unique (alternate) keys and its foreign keys are read from the
source's own catalog. Registration records the first two into the model, beside what the
registration's own input declares and what its relationships derive; the foreign keys are offered
as relationship candidates. A source that declares no keys records none: nothing is guessed."""

# Requirements: REQ-2170

from __future__ import annotations

import contextlib
import dataclasses
import sqlite3
from types import SimpleNamespace

import duckdb
import pytest
from sqlalchemy import insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

import provisa.api.app  # noqa: F401  (says whether the deployment holds many organizations)
from provisa.core import secrets_store
from provisa.core.models import Column, Table
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import domains, registered_tables, sources, table_columns
from provisa.discovery.declared_keys import DeclaredKeys, ForeignKey, UniqueKey, declared_keys
from provisa.executor.pool import SourcePool
from provisa.transpiler import bind_style

pytestmark = pytest.mark.asyncio

_PETS_DDL = [
    "CREATE TABLE owners (id INTEGER PRIMARY KEY, email TEXT UNIQUE)",
    "CREATE TABLE pets (id INTEGER PRIMARY KEY, tag TEXT UNIQUE, name TEXT,"
    " owner_id INTEGER REFERENCES owners(id))",
]
_PETS = DeclaredKeys(
    primary_key=("id",),
    unique=(UniqueKey("pets_tag_key", ("tag",)),),
    foreign=(ForeignKey(("owner_id",), "owners", ("id",)),),
)


def _keys(declared: DeclaredKeys | None) -> tuple:
    """A declaration with each unique key's columns; its name is the source's own, and named."""
    assert declared is not None and all(u.name for u in declared.unique)
    return declared.primary_key, tuple(u.columns for u in declared.unique), declared.foreign


@pytest.fixture(autouse=True)
def no_vault(monkeypatch):
    @contextlib.asynccontextmanager
    async def _unbound():
        yield

    monkeypatch.setattr(secrets_store, "bound_to_request_org", _unbound)


@pytest.fixture
async def sqlite_pool(tmp_path):
    path = tmp_path / "pets.db"
    with sqlite3.connect(path) as db:
        for ddl in _PETS_DDL:
            db.execute(ddl)
    pool = SourcePool()
    await pool.add("pets", "sqlite", "", 0, str(path), "", "", made_at=0)
    yield pool
    await pool.close_all()


# --- the scenario --------------------------------------------------------------------------------


async def test_a_sqlite_sources_keys_are_read_from_its_own_catalog(sqlite_pool):
    """pets declares id INTEGER PRIMARY KEY, and no relationship points at pets."""
    assert _keys(
        await declared_keys(sqlite_pool.now("a test"), "sqlite", "pets", "main", "pets")
    ) == _keys(_PETS)


@pytest.fixture
async def org_plane(control_plane):
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="zoo"))
        await conn.execute_core(insert(sources).values(id="pets", type="sqlite"))
    return db


def _pets_table(*, pk: bool = False, alternate: bool = False) -> Table:
    return Table(
        source_id="pets",
        domain_id="zoo",
        schema_name="main",
        table_name="pets",
        columns=[
            Column(name="id", data_type="integer", visible_to=["admin"], is_primary_key=pk),
            Column(name="tag", data_type="text", visible_to=["admin"], is_alternate_key=alternate),
            Column(name="name", data_type="text", visible_to=["admin"]),
        ],
    )


async def _marks(db) -> dict[str, tuple[bool, bool]]:
    async with db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(
                    table_columns.c.column_name,
                    table_columns.c.is_primary_key,
                    table_columns.c.is_alternate_key,
                )
            )
        ).fetchall()
    return {r.column_name: (r.is_primary_key, r.is_alternate_key) for r in rows}


async def _not_null(db) -> set[str]:
    async with db.acquire() as conn:
        rows = (
            await conn.execute_core(
                select(table_columns.c.column_name).where(table_columns.c.not_null)
            )
        ).fetchall()
    return {r.column_name for r in rows}


async def test_registration_records_what_the_source_declares_not_null(org_plane):
    """REQ-2190: NOT NULL is the column's as its type is: recorded when it is registered, with a
    primary key's, and kept by a registration that does not read the source."""
    declared = DeclaredKeys(primary_key=("id",), not_null=frozenset({"tag"}))
    async with org_plane.acquire() as conn:
        await table_repo.upsert(conn, _pets_table(), declared=declared)
    assert await _not_null(org_plane) == {"id", "tag"}
    async with org_plane.acquire() as conn:
        await table_repo.upsert(conn, _pets_table())
    assert await _not_null(org_plane) == {"id", "tag"}


async def test_sqlite_says_what_it_declares_not_null(tmp_path):
    path = tmp_path / "strict.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE t (a INTEGER NOT NULL, b TEXT)")
    pool = SourcePool()
    await pool.add("strict", "sqlite", "", 0, str(path), "", "", made_at=0)
    try:
        declared = await declared_keys(pool.now("a test"), "sqlite", "strict", "main", "t")
    finally:
        await pool.close_all()
    assert declared is not None and declared.not_null == {"a"}


async def test_registration_records_the_keys_the_source_declares(org_plane, sqlite_pool):
    """The registration's input marks nothing; the source's declaration is recorded."""
    declared = await declared_keys(sqlite_pool.now("a test"), "sqlite", "pets", "main", "pets")
    async with org_plane.acquire() as conn:
        await table_repo.upsert(conn, _pets_table(), declared=declared)
    assert await _marks(org_plane) == {
        "id": (True, False),
        "tag": (False, True),
        "name": (False, False),
    }


async def test_a_key_the_source_no_longer_declares_drops_unless_the_input_names_it(org_plane):
    async with org_plane.acquire() as conn:
        await table_repo.upsert(conn, _pets_table(), declared=_PETS)
        # The source dropped its keys; this registration's input still names tag.
        await table_repo.upsert(conn, _pets_table(alternate=True), declared=DeclaredKeys())
    assert await _marks(org_plane) == {
        "id": (False, False),
        "tag": (False, True),
        "name": (False, False),
    }


async def test_a_registration_that_read_no_declaration_records_what_its_input_declares(
    org_plane,
):
    """A source not read (no driver held for it) says nothing of its keys: the marks are the
    input's, as the steward left them -- one the steward cleared is cleared."""
    async with org_plane.acquire() as conn:
        await table_repo.upsert(conn, _pets_table(pk=True), declared=_PETS)
        await table_repo.upsert(conn, _pets_table(alternate=True), declared=None)
    assert await _marks(org_plane) == {
        "id": (False, False),
        "tag": (False, True),
        "name": (False, False),
    }


async def _no_code(source_id: str):
    raise AssertionError(f"{source_id} is not a code source; its code is not read")


async def test_a_declared_foreign_key_is_offered_as_a_relationship_candidate(
    org_plane, sqlite_pool
):
    from provisa.discovery.collector import collect_fk_for_tables

    async with org_plane.acquire() as conn:
        for name in ("pets", "owners"):
            await conn.execute_core(
                insert(registered_tables).values(
                    source_id="pets", domain_id="zoo", schema_name="main", table_name=name
                )
            )
        ids = {
            r.table_name: r.id
            for r in (
                await conn.execute_core(
                    select(registered_tables.c.table_name, registered_tables.c.id)
                )
            ).fetchall()
        }
        candidates = await collect_fk_for_tables(
            sqlite_pool.now("a test"),
            {"pets": "sqlite"},
            conn,
            set(ids.values()),
            code_relationships=_no_code,
        )
    assert [
        (c.source_table_id, c.source_column, c.target_table_id, c.target_column, c.cardinality)
        for c in candidates
    ] == [(ids["pets"], "owner_id", ids["owners"], "id", "many-to-one")]


async def test_a_declared_foreign_key_registration_related_is_still_found(org_plane, sqlite_pool):
    """REQ-2400 relates the two tables when they are registered; the run still reads the key, so it
    counts it as found and a junction it is a leg of is proposed (REQ-1586)."""
    from provisa.discovery.collector import collect_fk_for_tables
    from provisa.discovery.fk_introspect import auto_register_fk_relationships

    async with org_plane.acquire() as conn:
        # A key is related only when its columns are registered on both tables (REQ-2400).
        for name, columns in (("pets", ("id", "owner_id")), ("owners", ("id",))):
            await table_repo.upsert(
                conn,
                Table(
                    source_id="pets",
                    domain_id="zoo",
                    schema_name="main",
                    table_name=name,
                    columns=[
                        Column(name=c, data_type="integer", visible_to=["admin"]) for c in columns
                    ],
                ),
            )
        ids = {r.id for r in (await conn.execute_core(select(registered_tables.c.id))).fetchall()}
        related = await auto_register_fk_relationships(
            sqlite_pool.now("a test"), "sqlite", "pets", "main", "pets", conn
        )
        candidates = await collect_fk_for_tables(
            sqlite_pool.now("a test"), {"pets": "sqlite"}, conn, ids, code_relationships=_no_code
        )
    assert related == 2
    assert [(c.source_column, c.target_column) for c in candidates] == [("owner_id", "id")]


# --- each driver ---------------------------------------------------------------------------------


async def test_a_source_that_declares_no_keys_records_none(tmp_path):
    path = tmp_path / "plain.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE notes (body TEXT)")
    pool = SourcePool()
    await pool.add("plain", "sqlite", "", 0, str(path), "", "", made_at=0)
    try:
        assert (
            await declared_keys(pool.now("a test"), "sqlite", "plain", "main", "notes")
            == DeclaredKeys()
        )
    finally:
        await pool.close_all()


async def test_a_source_not_held_or_of_a_kind_with_no_reader_is_not_read():
    pool = SourcePool()
    assert await declared_keys(pool.now("a test"), "sqlite", "absent", "main", "t") is None
    assert await declared_keys(pool.now("a test"), "openapi", "absent", "main", "t") is None


async def test_duckdb_declares_its_keys_in_duckdb_constraints(tmp_path):
    path = tmp_path / "pets.duckdb"
    with duckdb.connect(str(path)) as db:
        for ddl in _PETS_DDL:
            db.execute(ddl)
    pool = SourcePool()
    await pool.add("pets", "duckdb", "", 0, str(path), "", "", made_at=0)
    try:
        assert _keys(
            await declared_keys(pool.now("a test"), "duckdb", "pets", "main", "pets")
        ) == _keys(_PETS)
    finally:
        await pool.close_all()


async def test_postgresql_declares_its_keys_in_its_catalog(control_plane):
    from tests.embedded_pg import PASSWORD, ROLE

    async with control_plane.platform.acquire() as conn:
        await conn.execute("CREATE SCHEMA zoo")
        for ddl in _PETS_DDL:
            await conn.execute(
                ddl.replace("CREATE TABLE ", "CREATE TABLE zoo.").replace(
                    "REFERENCES owners", "REFERENCES zoo.owners"
                )
            )
    pool = SourcePool()
    await pool.add(
        "pg",
        "postgresql",
        "127.0.0.1",
        control_plane.pg.port,
        control_plane.name,
        ROLE,
        PASSWORD,
        made_at=0,
    )
    try:
        keys = await declared_keys(pool.now("a test"), "postgresql", "pg", "zoo", "pets")
        # REQ-2190: PostgreSQL's catalog marks a primary key's columns NOT NULL.
        assert keys == dataclasses.replace(_PETS, not_null=frozenset({"id"}))
    finally:
        await pool.close_all()


#: The bind style and dialect of each kind's driver (its class's ``bind_style``; REQ-913).
_DRIVERS = {
    "postgresql": (bind_style.PYFORMAT, "postgres"),
    "cockroachdb": (bind_style.PYFORMAT, "postgres"),
    "mysql": (bind_style.FORMAT, "mysql"),
    "mariadb": (bind_style.FORMAT, "mysql"),
    "sqlserver": (bind_style.QMARK, "tsql"),
    "oracle": (bind_style.NUMERIC, "oracle"),
}


class _Catalog:
    """A pooled driver of ``kind`` answering each catalog statement with the rows given for it."""

    def __init__(self, answers: dict[str, list], kind: str) -> None:
        self.answers = answers
        self.style, self.dialect = _DRIVERS[kind]
        self.statements: list[str] = []

    def has(self, _source_id):
        return True

    def bind_style(self, _source_id):
        return self.style

    def dialect_for(self, _source_id):
        return self.dialect

    async def execute(self, _source_id, statement):
        sql = statement.text
        # REQ-913: the schema and the table are bound, never written into the statement.
        assert statement.values == ("zoo", "pets")
        assert "'zoo'" not in sql and "'pets'" not in sql
        self.statements.append(sql)
        found = [rows for marker, rows in self.answers.items() if marker in sql]
        assert len(found) == 1, sql
        return SimpleNamespace(rows=found[0])


@pytest.mark.parametrize("kind", ["mysql", "mariadb", "sqlserver", "cockroachdb"])
async def test_mysql_sql_server_and_cockroachdb_declare_their_keys_in_information_schema(kind):
    foreign_marker = (
        "referenced_table_name" if kind in ("mysql", "mariadb") else "referential_constraints"
    )
    catalog = _Catalog(
        {
            "constraint_type IN": [
                ("PRIMARY KEY", "PRIMARY", "id"),
                ("UNIQUE", "pets_tag", "tag"),
                ("UNIQUE", "pets_pair", "a"),
                ("UNIQUE", "pets_pair", "b"),
            ],
            foreign_marker: [
                ("pets_owner_fk", "owner_id", "owners", "id"),
                # Two keys of two columns to one table: two keys, not one of four columns.
                ("pets_day_pen", "site", "pens", "site"),
                ("pets_day_pen", "day_pen", "pens", "no"),
                ("pets_night_pen", "site", "pens", "site"),
                ("pets_night_pen", "night_pen", "pens", "no"),
            ],
            "is_nullable = 'NO'": [("id",), ("tag",)],
        },
        kind,
    )
    keys = await declared_keys(catalog, kind, "src", "zoo", "pets")
    assert keys == DeclaredKeys(
        primary_key=("id",),
        unique=(UniqueKey("pets_tag", ("tag",)), UniqueKey("pets_pair", ("a", "b"))),
        foreign=(
            ForeignKey(("owner_id",), "owners", ("id",)),
            ForeignKey(("site", "day_pen"), "pens", ("site", "no")),
            ForeignKey(("site", "night_pen"), "pens", ("site", "no")),
        ),
        not_null=frozenset({"id", "tag"}),
    )
    # Only a one-column unique key is an alternate key of its own.
    assert keys is not None and keys.alternate_columns == frozenset({"tag"})
    assert catalog.statements


async def test_oracle_declares_its_keys_in_its_dictionary_views():
    catalog = _Catalog(
        {
            "IN ('P', 'U')": [
                ("P", "SYS_C001", "ID"),
                ("U", "PETS_PAIR", "A"),
                ("U", "PETS_PAIR", "B"),
            ],
            "constraint_type = 'R'": [
                ("PETS_OWNER_FK", "OWNER_ID", "OWNERS", "ID"),
                ("PETS_PEN_FK", "SITE", "PENS", "SITE"),
                ("PETS_PEN_FK", "PEN", "PENS", "NO"),
            ],
            "nullable = 'N'": [("ID",)],
        },
        "oracle",
    )
    assert await declared_keys(catalog, "oracle", "src", "zoo", "pets") == DeclaredKeys(
        primary_key=("ID",),
        unique=(UniqueKey("PETS_PAIR", ("A", "B")),),
        foreign=(
            ForeignKey(("OWNER_ID",), "OWNERS", ("ID",)),
            ForeignKey(("SITE", "PEN"), "PENS", ("SITE", "NO")),
        ),
        not_null=frozenset({"ID"}),
    )


async def test_a_composite_primary_key_is_read_in_key_order_and_a_unique_index_is_not_a_key(
    tmp_path,
):
    """A key's columns come in the key's order, not the table's; a CREATE UNIQUE INDEX is an
    index, not a constraint the table declares."""
    path = tmp_path / "visits.db"
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE visits (vet_id INTEGER, pet_id INTEGER, note TEXT,"
            " PRIMARY KEY (pet_id, vet_id))"
        )
        db.execute("CREATE UNIQUE INDEX visits_note ON visits (note)")
    pool = SourcePool()
    await pool.add("vet", "sqlite", "", 0, str(path), "", "", made_at=0)
    try:
        keys = await declared_keys(pool.now("a test"), "sqlite", "vet", "main", "visits")
    finally:
        await pool.close_all()
    assert keys == DeclaredKeys(primary_key=("pet_id", "vet_id"))


@pytest.mark.parametrize("kind", ["sqlite", "duckdb"])
async def test_a_file_database_declares_a_composite_foreign_key_as_one_key(tmp_path, kind):
    path = str(tmp_path / f"pens.{kind}")
    if kind == "sqlite":
        connect = sqlite3.connect
    else:
        import duckdb

        connect = duckdb.connect
    db = connect(path)
    db.execute("CREATE TABLE pens (site INTEGER, no INTEGER, PRIMARY KEY (site, no))")
    db.execute(
        "CREATE TABLE pets (id INTEGER PRIMARY KEY, pen INTEGER, site INTEGER,"
        " FOREIGN KEY (site, pen) REFERENCES pens (site, no))"
    )
    db.commit()
    db.close()
    pool = SourcePool()
    await pool.add("zoo", kind, "", 0, path, "", "", made_at=0)
    try:
        declared = await declared_keys(pool.now("a test"), kind, "zoo", "main", "pets")
    finally:
        await pool.close_all()
    assert declared is not None
    assert declared.foreign == (ForeignKey(("site", "pen"), "pens", ("site", "no")),)


async def test_a_composite_foreign_key_keeps_its_pairing_column_by_column(control_plane):
    """PostgreSQL's catalog query: one key of two pairs, never one key paired with another table's; and a
    composite key's columns in the key's order, not the table's."""
    from tests.embedded_pg import PASSWORD, ROLE

    async with control_plane.platform.acquire() as conn:
        for ddl in (
            "CREATE SCHEMA s",
            "CREATE TABLE s.parent (a INT, b INT, c INT, PRIMARY KEY (b, a), UNIQUE (c, a))",
            "CREATE TABLE s.other (a INT, b INT, PRIMARY KEY (a, b))",
            "CREATE TABLE s.child (id INT PRIMARY KEY, pb INT, pa INT,"
            " FOREIGN KEY (pa, pb) REFERENCES s.parent (a, b))",
        ):
            await conn.execute(ddl)
    pool = SourcePool()
    await pool.add(
        "pg",
        "postgresql",
        "127.0.0.1",
        control_plane.pg.port,
        control_plane.name,
        ROLE,
        PASSWORD,
        made_at=0,
    )
    try:
        child = await declared_keys(pool.now("a test"), "postgresql", "pg", "s", "child")
        parent = await declared_keys(pool.now("a test"), "postgresql", "pg", "s", "parent")
    finally:
        await pool.close_all()
    assert child is not None and child.primary_key == ("id",)
    assert child.foreign == (ForeignKey(("pa", "pb"), "parent", ("a", "b")),)
    assert child.foreign[0].pairs == (("pa", "a"), ("pb", "b"))
    assert parent == DeclaredKeys(
        primary_key=("b", "a"),
        unique=(UniqueKey("parent_c_a_key", ("c", "a")),),
        not_null=frozenset({"a", "b"}),
    )


async def test_postgresql_keys_are_read_from_pg_catalog_by_the_tables_name():
    """information_schema computes every constraint in the database before a name narrows it: on
    a database of tens of thousands of tables each read took seconds and the boot that read every
    registered table's keys never answered. The catalog is read by the schema's and table's names."""
    catalog = _Catalog(
        {
            "c.contype IN": [("PRIMARY KEY", "pets_pkey", "id")],
            "c.contype = 'f'": [("pets_owner_fk", "owner_id", "owners", "id")],
            "a.attnotnull": [("id",)],
        },
        "postgresql",
    )
    keys = await declared_keys(catalog, "postgresql", "src", "zoo", "pets")
    assert keys == DeclaredKeys(
        primary_key=("id",),
        foreign=(ForeignKey(("owner_id",), "owners", ("id",)),),
        not_null=frozenset({"id"}),
    )
    assert len(catalog.statements) == 3
    for sql in catalog.statements:
        assert "information_schema" not in sql
        assert "n.nspname = %(p1)s" in sql and "t.relname = %(p2)s" in sql


async def test_the_admin_save_reads_the_keys_its_source_declares(monkeypatch, sqlite_pool):
    """A table saved from the editor or Register Table is registered with what its source
    declares; a built-in source with no type here (the derived views') is not read."""
    from provisa.api.admin._declared_keys import registration_keys
    from provisa.api.app import state

    monkeypatch.setattr(type(state), "source_types", property(lambda _s: {"pets": "sqlite"}))
    monkeypatch.setattr(type(state), "source_pools", property(lambda _s: sqlite_pool))
    keys = await registration_keys(_pets_table())
    assert keys is not None and keys.primary_key == ("id",)
    assert keys.alternate_columns == frozenset({"tag"})
    derived = _pets_table().model_copy(update={"source_id": "__derived__"})
    assert await registration_keys(derived) is None


async def test_the_boot_pass_records_the_keys_of_a_table_registered_before_its_source_was_read(
    monkeypatch, org_plane, sqlite_pool
):
    """A configuration is applied before the source pools are built, so its tables are registered
    with no declaration read; the pass after the pools records what each source declares."""
    from provisa.api import startup_seed
    from provisa.api.app import state
    from provisa.federation import replica_routing

    async with org_plane.acquire() as conn:
        await table_repo.upsert(conn, _pets_table(), declared=None)

    async def _none_kept(_state):
        return frozenset()

    monkeypatch.setattr(replica_routing, "kept_sources", _none_kept)
    monkeypatch.setattr(type(state), "source_pools", property(lambda _s: sqlite_pool))
    monkeypatch.setattr(state, "model_db", org_plane, raising=False)
    await startup_seed._resolve_pk_from_sources()
    assert await _marks(org_plane) == {
        "id": (True, False),
        "tag": (False, True),
        "name": (False, False),
    }


async def _register_admin_table(db, table_name: str) -> None:
    """``table_name`` registered on the control plane's own source, as the ops seed registers it."""
    from provisa.core.environments import org_schema

    async with db.acquire() as conn:
        # The template's control plane may already hold the built-in domain and source.
        await conn.execute_core(
            pg_insert(domains).values(id="ops").on_conflict_do_nothing(index_elements=["id"])
        )
        await conn.execute_core(
            pg_insert(sources)
            .values(id="provisa-admin", type="postgresql")
            .on_conflict_do_update(index_elements=["id"], set_={"type": "postgresql"})
        )
        table_id = (
            await conn.execute_core(
                insert(registered_tables)
                .values(
                    source_id="provisa-admin",
                    domain_id="ops",
                    schema_name=org_schema("default"),
                    table_name=table_name,
                )
                .returning(registered_tables.c.id)
            )
        ).scalar_one()
        await conn.execute_core(
            insert(table_columns).values(
                table_id=table_id,
                domain_id="ops",
                column_name="id",
                visible_to=["org_admin"],
                data_type="text",
            )
        )


async def test_the_boot_pass_reads_an_ops_view_registered_over_another_tables_keys(
    monkeypatch, control_plane
):
    """``ops.requests`` is registered under the name ``requests`` and shows ``creation_requests``:
    no relation of the registered name exists, and its key is that table's (REQ-2216)."""
    from provisa.api import startup_seed
    from provisa.api.app import state
    from provisa.federation import replica_routing

    db = control_plane.org()
    await _register_admin_table(db, "requests")

    async def _none_kept(_state):
        return frozenset()

    monkeypatch.setattr(replica_routing, "kept_sources", _none_kept)
    monkeypatch.setattr(type(state), "source_pools", property(lambda _s: SourcePool()))
    monkeypatch.setattr(state, "model_db", db, raising=False)
    await startup_seed._resolve_pk_from_sources()
    assert await _marks(db) == {"id": (True, False)}


async def test_the_boot_pass_names_an_admin_table_that_has_no_relation(monkeypatch, control_plane):
    """A table registered on the control plane with nothing to read is a defect of the seed, not a
    source that cannot be reached now: it stops the pass, naming the table."""
    from provisa.api import startup_seed
    from provisa.api.app import state
    from provisa.federation import replica_routing

    db = control_plane.org()
    await _register_admin_table(db, "no_such_relation")

    async def _none_kept(_state):
        return frozenset()

    monkeypatch.setattr(replica_routing, "kept_sources", _none_kept)
    monkeypatch.setattr(type(state), "source_pools", property(lambda _s: SourcePool()))
    monkeypatch.setattr(state, "model_db", db, raising=False)
    with pytest.raises(RuntimeError, match="no_such_relation"):
        await startup_seed._resolve_pk_from_sources()
