# Copyright (c) 2026 Kenneth Stott
# Canary: 34601813-2902-43e3-981e-037c4fd08852
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A numeric size registration measured is not one a person declared (REQ-826, A MEASURED SIZE IS
NOT A DECLARED ONE): the model records that it was measured, the column counts as having no size
wherever a copy is judged, and a size a person gives it ends that. A PostgreSQL domain registers
as its base type, with the size the base declares or the one measured of it."""

# Requirements: REQ-826, REQ-2167

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from sqlalchemy import insert, select

from provisa.api.admin import _table_ops, introspect, schema_query
from provisa.api.admin.import_typing import _typed
from provisa.api.admin.types import AvailableColumnType
from provisa.api.data.materialization import _registered_types
from provisa.cache.values_cte import inexact_columns, measured_numeric_columns
from provisa.core import store_config
from provisa.core.ir_types import ColumnTyping, landing_type, size_measured
from provisa.core.models import Column, Table
from provisa.core.native_types import natively_nested
from provisa.core.registration_tags import SuppliedTags
from provisa.core.repositories import table as table_repo
from provisa.core.schema_org import domains, sources, table_columns
from provisa.federation.exact_numeric import wide_numeric_tables
from provisa.transpiler.bind_style import PYFORMAT
from tests.bound_statements import Binds
from tests.governed_pg import governed_database

MEASURED = ColumnTyping("numeric(38,2)", native_type="numeric", native_platform="postgresql")


class _PostgreSQL(Binds):
    """The source: each statement run as its driver is given it."""

    def __init__(self, dsn: str) -> None:
        super().__init__("postgresql")
        self.dsn = dsn

    def has(self, _source_id: str) -> bool:
        return True

    async def execute(self, _source_id: str, statement: Any) -> Any:
        with psycopg.connect(self.dsn) as conn:
            return SimpleNamespace(rows=conn.execute(*statement.args(PYFORMAT)).fetchall())


@pytest.fixture(scope="module")
def source(embedded_postgres) -> _PostgreSQL:
    dsn = governed_database(embedded_postgres, "test_measured_numeric_size").dsn
    with psycopg.connect(dsn) as conn:
        for made in (
            "CREATE DOMAIN amount_dom AS numeric",
            "CREATE DOMAIN nested_amount AS amount_dom CHECK (VALUE > 0)",
            "CREATE DOMAIN price_dom AS numeric(10,2)",
            "CREATE DOMAIN nested_price AS price_dom",
            "CREATE DOMAIN count_dom AS integer",
            "CREATE DOMAIN name_dom AS varchar(20)",
            "CREATE DOMAIN tags_dom AS text[]",
            "CREATE TYPE mood AS ENUM ('glad')",
            "CREATE DOMAIN mood_dom AS mood",
            "CREATE TABLE held (plain numeric, sized numeric(10,2), amount amount_dom, "
            "nested nested_amount, price price_dom, deep nested_price, n count_dom, "
            "name name_dom, tags tags_dom, mood mood_dom)",
            "INSERT INTO held (plain, amount, nested) VALUES (0.25, 0.5, 1.125)",
        ):
            conn.execute(made)  # pyright: ignore[reportArgumentType, reportCallIssue]
    return _PostgreSQL(dsn)


async def test_registration_records_a_measured_size_and_types_a_domain_by_its_base(source):
    typings = await introspect.native_column_typings("s", "postgresql", "public", "held", source)
    assert typings is not None
    pg = "postgresql"

    def measured(scale: int) -> ColumnTyping:
        return ColumnTyping(f"numeric(38,{scale})", native_type="numeric", native_platform=pg)

    price = ColumnTyping("numeric(10,2)", native_type="numeric(10,2)", native_platform=pg)
    assert dict(typings) == {
        "plain": measured(2),
        "sized": ColumnTyping("numeric(10,2)"),
        "amount": measured(1),
        "nested": measured(3),
        "price": price,
        "deep": price,
        "n": ColumnTyping("integer"),
        "name": ColumnTyping(
            "text", native_type="character varying(20)", native_platform="postgresql"
        ),
        "tags": ColumnTyping("json", 1, "text", "text[]", pg),
        "mood": ColumnTyping("text"),
    }
    assert [n for n, t in typings if size_measured(t.data_type, t.native_type)] == [
        "plain",
        "amount",
        "nested",
    ]


@pytest.mark.parametrize("native_type", ["numeric", "numeric(10,2)"])
def test_a_numeric_native_type_is_no_nested_type(native_type):
    assert not natively_nested(native_type)
    assert natively_nested(f"{native_type}[]")


def _column(data_type: str, native_type: str | None) -> dict[str, Any]:
    return {"column_name": "ratio", "data_type": data_type, "native_type": native_type}


def test_a_measured_size_is_inexact_until_it_is_declared():
    measured = _column("numeric(38,2)", "numeric")
    assert inexact_columns([measured], [], "duckdb") == ["ratio"]
    assert measured_numeric_columns([measured], "duckdb") == ["ratio"]
    assert inexact_columns([measured], [], "postgres") == []
    for declared in (_column("numeric(38,2)", None), _column("numeric(10,2)", "numeric(10,2)")):
        assert inexact_columns([declared], [], "duckdb") == []
        assert measured_numeric_columns([declared], "duckdb") == []
    unsized = _column("numeric", None)
    assert inexact_columns([unsized], [], "duckdb") == ["ratio"]
    assert measured_numeric_columns([unsized], "duckdb") == []


def test_a_postgresql_engine_copies_a_measured_column_with_no_size():
    """It holds the column exactly with none, where the measured size would round a later value."""
    assert landing_type("numeric(38,2)", "postgres", "numeric") == "numeric"
    assert landing_type("numeric(38,2)", "postgres") == "numeric(38,2)"
    assert landing_type("numeric(10,2)", "postgres", "numeric(10,2)") == "numeric(10,2)"
    assert landing_type("numeric(38,2)", "duckdb", "numeric") == "numeric(38,2)"
    assert _registered_types({"columns": [_column("numeric(38,2)", "numeric")]}) == {
        "ratio": "numeric"
    }


def test_the_exact_reads_of_duckdb_cover_a_measured_numeric_and_a_sized_domain():
    columns = [
        {"column_name": "id", "data_type": "integer", "native_type": None},
        {"column_name": "ratio", "data_type": "numeric(38,2)", "native_type": "numeric"},
        {"column_name": "price", "data_type": "numeric(10,2)", "native_type": "numeric(10,2)"},
        {"column_name": "sized", "data_type": "numeric(10,2)", "native_type": None},
    ]
    table = {"source_id": "pg", "schema_name": "public", "table_name": "t", "columns": columns}
    state = SimpleNamespace(
        schema_build_cache={"tables": [table]},
        source_types={"pg": "postgresql"},
        catalog_for=lambda source_id: source_id,
    )
    (held,) = wide_numeric_tables(state).values()
    assert held.wide == {"ratio": "numeric(38,2)", "price": "numeric(10,2)"}


def test_a_configuration_import_records_the_measured_size():
    column = Column(name="ratio", visible_to=[])
    _typed(column, MEASURED)
    assert size_measured(str(column.data_type), column.native_type)


class _Pool:
    def acquire(self):
        return self

    async def __aenter__(self):
        return object()

    async def __aexit__(self, *exc):
        return False


@pytest.mark.parametrize(
    ("given", "measured", "native"),
    [
        ("numeric(38,2)", True, "numeric"),
        # REQ-826: the declared size is recorded over the source's numeric, so an engine that
        # cannot hold the source's numeric reads it cast to that size at its source.
        ("numeric(20,5)", False, "numeric(20,5)"),
        ("numeric", False, None),
    ],
)
async def test_the_form_declares_a_size_by_giving_one_other_than_the_measured(
    monkeypatch, given, measured, native
):
    async def _listed(*_a: Any) -> list[AvailableColumnType]:
        return [
            AvailableColumnType(
                name="ratio",
                data_type=MEASURED.data_type,
                comment=None,
                native_type=MEASURED.native_type,
                native_platform=MEASURED.native_platform,
            )
        ]

    async def _stored(*_a: Any) -> dict[str, str]:
        return {}

    monkeypatch.setattr(schema_query, "resolve_available_columns_metadata", _listed)
    monkeypatch.setattr(table_repo, "stored_column_types", _stored)
    monkeypatch.setattr(table_repo, "listed_types", _stored)
    asked = SimpleNamespace(source_id="pg", schema_name="s", table_name="t", query_template=None)
    column = Column(name="ratio", data_type=given, visible_to=[])
    assert await _table_ops._settle_nested_columns(_Pool(), asked, [column]) is None
    assert size_measured(given, column.native_type) is measured
    assert column.native_type == native


@pytest.fixture
async def org_plane(control_plane):
    db = control_plane.org()
    async with db.acquire() as conn:
        await conn.execute_core(insert(domains).values(id="net"))
        await conn.execute_core(insert(sources).values(id="pg", type="postgresql"))
    return db


async def test_the_model_keeps_the_record_until_another_size_is_declared(org_plane):
    async def _saved(data_type: str, native_type: str | None = None) -> bool:
        column = Column(
            name="ratio", data_type=data_type, native_type=native_type, visible_to=["admin"]
        )
        table = Table(
            source_id="pg",
            domain_id="net",
            schema_name="public",
            table_name="hosts",
            original_table_name="hosts",
            columns=[column],
        )
        async with org_plane.acquire() as conn:
            await table_repo.upsert(conn, table)
            row = (
                await conn.execute_core(
                    select(table_columns.c.data_type, table_columns.c.native_type)
                )
            ).one()
        return size_measured(row.data_type, row.native_type)

    assert await _saved("numeric(38,2)", "numeric") is True
    assert await _saved("numeric(38,2)") is True  # another setting saved, the type restated
    assert await _saved("numeric(20,5)") is False
    assert await _saved("numeric(38,2)") is False  # declared


async def test_a_size_declared_over_a_measured_one_is_still_read_exactly(org_plane):
    """REQ-826, REQ-1961: a person who gives a measured numeric another size declares it, and the
    model keeps the record that its source's numeric has none -- the declared size -- so DuckDB
    reads it cast to that size at its source (``exact_numeric``), not as a double. Declared
    again, the record follows; given a type that is no sized numeric, it is dropped."""

    def _amount(data_type: str, **stated: Any) -> Table:
        return _held(Column(name="ratio", data_type=data_type, visible_to=["admin"], **stated))

    def _wide(column: dict[str, Any]) -> dict[str, str]:
        table = {
            "source_id": "pg",
            "schema_name": "public",
            "table_name": "hosts",
            "columns": [column],
        }
        state = SimpleNamespace(
            schema_build_cache={"tables": [table]},
            source_types={"pg": "postgresql"},
            catalog_for=lambda source_id: source_id,
        )
        return {name: held.wide for name, held in wide_numeric_tables(state).items()}

    await _stored(
        org_plane, _amount("numeric(38,2)", native_type="numeric", native_platform="postgresql")
    )
    declared = await _stored(org_plane, _amount("numeric(20,5)"))
    assert (declared["native_type"], declared["native_platform"]) == ("numeric(20,5)", "postgresql")
    assert not size_measured(declared["data_type"], declared["native_type"])
    assert _judged(declared) == ([], [])
    assert _wide(declared) == {("pg", "public", "hosts"): {"ratio": "numeric(20,5)"}}
    again = await _stored(org_plane, _amount("numeric(18,3)"))
    assert _wide(again) == {("pg", "public", "hosts"): {"ratio": "numeric(18,3)"}}
    assert (await _stored(org_plane, _amount("integer")))["native_type"] is None


def _held(column: Column) -> Table:
    return Table(
        source_id="pg",
        domain_id="net",
        schema_name="public",
        table_name="hosts",
        original_table_name="hosts",
        columns=[column],
    )


async def _stored(db, table: Table) -> dict[str, Any]:
    """``table`` saved, and its one column as the model then holds it."""
    async with db.acquire() as conn:
        await table_repo.upsert(conn, table)
        row = await table_repo.get_by_name(conn, "pg", "public", "hosts")
    assert row is not None
    (column,) = row["columns"]
    return column


def _judged(column: dict[str, Any]) -> tuple[list[str], list[str]]:
    """What promotion refuses the table's copy for, and what its summary calls measured."""
    return inexact_columns([column], [], "duckdb"), measured_numeric_columns([column], "duckdb")


async def test_a_measured_size_is_declared_as_it_stands(org_plane):
    """REQ-826, A MEASURED SIZE CAN BE DECLARED."""

    def _ratio(**stated: Any) -> Table:
        return _held(
            Column(name="ratio", data_type="numeric(38,2)", visible_to=["admin"], **stated)
        )

    registered = await _stored(
        org_plane, _ratio(native_type="numeric", native_platform="postgresql")
    )
    assert _judged(registered) == (["ratio"], ["ratio"])
    assert _judged(await _stored(org_plane, _ratio())) == (["ratio"], ["ratio"])
    declared = await _stored(org_plane, _ratio(declare_size=True))
    assert _judged(declared) == ([], [])
    assert declared["data_type"] == "numeric(38,2)"
    assert landing_type("numeric(38,2)", "postgres", declared["native_type"]) == "numeric(38,2)"
    # Another setting saved later: the declaration stands.
    assert _judged(await _stored(org_plane, _ratio())) == ([], [])


async def test_a_measured_size_is_declared_at_registration(org_plane):
    column = Column(
        name="ratio",
        data_type=MEASURED.data_type,
        native_type=MEASURED.native_type,
        native_platform=MEASURED.native_platform,
        declare_size=True,
        visible_to=["admin"],
    )
    assert _judged(await _stored(org_plane, _held(column))) == ([], [])


@pytest.mark.parametrize("declared", [True, False])
async def test_a_configuration_carries_whether_the_size_is_declared(org_plane, declared):
    """Exported, and applied to a model that holds the opposite."""

    def _ratio(declare: bool) -> Table:
        return _held(
            Column(
                name="ratio",
                data_type="numeric(38,2)",
                native_type="numeric",
                native_platform="postgresql",
                declare_size=declare,
                visible_to=["admin"],
            )
        )

    await _stored(org_plane, _ratio(declared))
    async with org_plane.acquire() as conn:
        row = await table_repo.get_by_name(conn, "pg", "public", "hosts")
    assert row is not None
    # No tag of its source's removed, and none that was copied to it.
    exported = store_config._table(row, None, SuppliedTags(), {})
    await _stored(org_plane, _ratio(not declared))
    imported = await _stored(org_plane, Table.model_validate(exported))
    assert size_measured(imported["data_type"], imported["native_type"]) is not declared


@pytest.mark.parametrize("data_type", [None, "text", "numeric", "numeric(5,9)"])
def test_a_size_the_type_does_not_give_cannot_be_declared(data_type):
    with pytest.raises(ValueError, match=r"column 'ratio': declaring its size needs"):
        Column(name="ratio", data_type=data_type, declare_size=True, visible_to=[])


def test_the_registration_form_is_told_which_sizes_are_measured():
    def _offered(data_type: str, native_type: str | None) -> Any:
        return AvailableColumnType(
            name="ratio", data_type=data_type, comment=None, native_type=native_type
        ).measured_type()

    assert _offered("numeric(38,2)", "numeric") == "numeric(38,2)"
    assert _offered("numeric(10,2)", "numeric(10,2)") is None
    assert _offered("numeric(10,2)", None) is None
    assert _offered("text", "varchar(20)") is None
