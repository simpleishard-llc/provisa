# Copyright (c) 2026 Kenneth Stott
# Canary: 03635ca5-bb42-4908-ad4e-5d3b7a800113
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a SAP HANA federation engine reaches (REQ-1922, REQ-2236): only its own store. It reads no
source in place (no Smart Data Access remote source or virtual table is created), every reachable
source lands into it as a replica, it reads no other region's replicas, and a source it cannot
land is refused by name."""

# Requirements: REQ-1922, REQ-2236, REQ-841

from __future__ import annotations

import pytest

from provisa.core.engine_kinds import REGION_READERS
from provisa.core.models import Source, SourceType
from provisa.federation import engine as engine_mod
from provisa.federation.engine import DriverClass, UnreachableSource, build_engine


@pytest.fixture
def hana(monkeypatch: pytest.MonkeyPatch) -> engine_mod.FederationEngine:
    monkeypatch.setattr(engine_mod, "require_engine_extra", lambda kind: None)
    monkeypatch.setenv("PROVISA_ENGINE_URL", "hana+hdbcli://u:p@h:39015/db")
    return build_engine("saphana")


def test_saphana_engine_is_self_only(hana: engine_mod.FederationEngine) -> None:
    assert hana.dialect == "saphana"
    assert hana.driver_class() is DriverClass.SELF_ONLY
    assert not any(c.reads_in_place for c in hana.connectors.values())


def test_saphana_engine_lands_a_relational_source(hana: engine_mod.FederationEngine) -> None:
    assert hana.reachable("postgresql") is True
    assert hana.connector_for("postgresql").reads_in_place is False


def test_saphana_engine_lands_a_hana_source_too(hana: engine_mod.FederationEngine) -> None:
    # A HANA source is replicated like any other: no remote source is attached in place.
    assert hana.reachable("saphana") is True
    assert hana.connector_for("saphana").reads_in_place is False


def test_saphana_engine_refuses_a_source_it_cannot_land_by_name(
    hana: engine_mod.FederationEngine,
) -> None:
    hubspot = Source(id="crm", type=SourceType.hubspot, host="h", port=443, database="d")
    assert hana.reachable("hubspot") is False
    with pytest.raises(UnreachableSource, match="'saphana'.*'hubspot'"):
        hana.resolve(hubspot)


def test_saphana_engine_reads_no_other_regions_replicas(hana: engine_mod.FederationEngine) -> None:
    assert hana.backend.reads_other_regions is False
    assert "saphana" not in REGION_READERS


def test_saphana_engine_names_tables_schema_qualified(hana: engine_mod.FederationEngine) -> None:
    # A three-part name reaches another tenant database only with cross-database access enabled.
    assert hana.catalog_qualified is False


def test_a_schema_is_made_by_the_name_its_tables_are_made_in(monkeypatch) -> None:
    """HANA and Exasol fold an unquoted name to upper case, and a replica's table is quoted: run
    49207650997 made PROVISA_VALUES, then refused a table of "provisa_values". The dialect here folds a name
    as theirs do, so this runs with neither engine's driver."""
    import sqlalchemy
    from sqlalchemy.engine.default import DefaultDialect

    from provisa.core.schema_create import create_schema_sync
    from provisa.federation.materialize_exec import build_table
    from provisa.federation.sqlalchemy_runtime import _ensure_schema, _ensure_table

    class _Folding(DefaultDialect):
        requires_name_normalize = True

    dialect = _Folding()
    asked: list[str] = []
    ran: list[str] = []

    class _Inspector:
        def has_schema(self, schema: str) -> bool:
            asked.append(dialect.denormalize_name(schema))
            return False

        def has_table(self, table: str, schema: str) -> bool:
            asked.append(dialect.denormalize_name(schema))
            return False

    class _Conn:
        def execute(self, statement) -> None:
            ran.append(str(statement.compile(dialect=dialect)))

    conn = _Conn()
    conn.dialect = dialect
    monkeypatch.setattr(sqlalchemy, "inspect", lambda _conn: _Inspector())
    _ensure_schema(conn, "provisa_values")
    _ensure_table(conn, build_table("provisa_values", "items", [("id", "integer")]))
    assert asked == ["provisa_values", "provisa_values"]
    assert ran[0] == 'CREATE SCHEMA "provisa_values"'
    assert 'TABLE "provisa_values"."items"' in ran[1]
    create_schema_sync(conn, "provisa_values")
    assert ran[2] == 'CREATE SCHEMA IF NOT EXISTS "provisa_values"'


def _hana_table(pk: tuple[str, ...] = ()):
    from provisa.federation.materialize_exec import build_table

    columns = [("id", "integer"), ("name", "text"), ("doc", "json")]
    return build_table("replicas", "items", columns, pk, dialect_name="hana")


def test_text_is_landed_as_the_nvarchar_hana_compares() -> None:
    """HANA compares no NCLOB, which its SQLAlchemy dialect makes a text column (run 49211294796:
    "inconsistent datatype: lob type comparison")."""
    from sqlalchemy.schema import CreateTable

    ddl = str(CreateTable(_hana_table()).compile())
    assert '"name" NVARCHAR(5000)' in ddl
    assert '"name" NVARCHAR(255)' in str(CreateTable(_hana_table(("name",))).compile())


@pytest.mark.parametrize(("char", "fits"), [("x", 5000), ("\U0001f989", 2500)])
def test_a_longer_text_is_refused_by_its_columns_name(char: str, fits: int) -> None:
    """HANA counts a character outside the Basic Multilingual Plane as two."""
    import sqlalchemy

    from provisa.federation.materialize_exec import TextNotHeld

    table = _hana_table()
    # Any driver binds a row through the column's type: the one here is SQLite's.
    engine = sqlalchemy.create_engine("sqlite://")
    with engine.connect() as conn:
        conn.exec_driver_sql("ATTACH ':memory:' AS replicas")
        table.create(conn)
        conn.execute(table.insert(), [{"id": 1, "name": char * fits}, {"id": 2, "name": None}])
        with pytest.raises(TextNotHeld, match="column 'name' .* at most 5000 characters"):
            conn.execute(table.insert(), [{"id": 3, "name": char * fits + char}])
        rows = conn.execute(table.select().order_by(table.c.id)).all()
    assert [row.name for row in rows] == [char * fits, None]
