# Copyright (c) 2026 Kenneth Stott
# Canary: 8fd9be88-75c3-413d-99b8-fec6a4c6204e
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# ruff: noqa: F811

"""What a caller is told of the tags copied to a derived column: beside a stored table's columns,
and by a form before it is saved (REQ-1375, REQ-1958)."""

# Requirements: REQ-1375, REQ-1531, REQ-1958, REQ-2281

from __future__ import annotations

import contextlib
import types

import pytest
from sqlalchemy import insert, select, update

import provisa.api.app as appmod
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import domains, registered_tables, table_columns
from tests.unit.test_source_tags import (  # noqa: F401
    ID,
    PII,
    _adopted,
    _id,
    _load,
    _raw,
    _tag,
    conn,
    golden_animal,
)
from tests.unit.test_view_source_rules import _column, _source_rules, _synced, _table

pytestmark = pytest.mark.unit


def _info(role: str):
    identity = types.SimpleNamespace(user_id=f"u-{role}", roles=[role], acting_roles=[role])
    request = types.SimpleNamespace(
        state=types.SimpleNamespace(identity=identity, role=role, active_org_id="acme")
    )
    return types.SimpleNamespace(context={"request": request})


class _Pool:
    def __init__(self, held):
        self._held = held

    @contextlib.asynccontextmanager
    async def acquire(self):
        yield self._held


async def _rows(held) -> list[dict]:
    found = await held.execute_core(
        select(registered_tables).where(registered_tables.c.retired.is_(False))
    )
    out = {r.id: {**r._mapping, "columns": []} for r in found.fetchall()}
    cols = await held.execute_core(
        select(table_columns).where(
            table_columns.c.retired.is_(False), table_columns.c.table_id.in_(list(out))
        )
    )
    for c in cols.fetchall():
        out[c.table_id]["columns"].append(dict(c._mapping))
    return list(out.values())


async def _as(monkeypatch, held, role: str, capabilities: list[str], reach: list[str]):
    """The caller's scope, its served columns those the compile's own rule gives the role."""
    from provisa.api.admin.catalog_scope import CatalogScope
    from provisa.core import domain_policy

    definition = {
        "id": role,
        "capabilities": capabilities,
        "domain_access": reach,
        "own_domain_access": reach,
    }
    monkeypatch.setattr(appmod.state, "roles", {role: definition}, raising=False)
    monkeypatch.setattr(domain_policy, "single_domain", lambda: False)
    rows = await _rows(held)
    empty = CatalogScope(
        whole=False, reach=frozenset(reach), served={}, governance=False, role=role,
        subjects=(definition,),
    )  # fmt: skip
    served = {r["id"]: s for r in rows if (s := empty.stored_columns(r))}
    scope = CatalogScope(
        whole=False,
        reach=frozenset(reach),
        served=served,
        governance="view_governance" in capabilities,
        role=role,
        compiled=frozenset(r["id"] for r in rows),
        subjects=(definition,),
    )
    import provisa.api.admin.schema_query  # noqa: F401

    async def pool():
        return _Pool(held)

    monkeypatch.setattr("provisa.api.admin.catalog_scope.catalog_scope", lambda info: scope)
    monkeypatch.setattr("provisa.api.admin.schema_query.catalog_scope", lambda info: scope)
    monkeypatch.setattr("provisa.api.admin.schema_mutation_ops._get_pool", pool)
    return rows, scope


async def _listed(golden_animal, monkeypatch, reach: list[str], hidden: str | None = None):
    """The golden record in domain hr as the reader of ``reach`` is listed it; ``hidden``: a column
    of it that reader is not served."""
    from provisa.api.admin.schema_helpers import _fetch_table_with_columns
    from provisa.api.admin.schema_query import _trim_table
    from provisa.compiler.context import TableMeta
    from provisa.compiler.view_definition import DefinitionJudge
    from provisa.core.config_loader import parse_config_dict

    held, _adopt = golden_animal
    await _source_rules(held, "animals", {})
    await _tag(held, "animals", "animal_name", PII)
    await _adopted(golden_animal)
    await _synced(held)
    await held.execute_core(insert(domains).values(id="hr"))
    golden_id = await _id(held, "golden_animal")
    await held.execute_core(
        update(registered_tables).where(registered_tables.c.id == golden_id).values(domain_id="hr")
    )
    if hidden is not None:
        await held.execute_core(
            update(table_columns)
            .where(table_columns.c.table_id == golden_id, table_columns.c.column_name == hidden)
            .values(visible_to=["steward"])
        )
    capabilities = ["query_development", "view_governance"]
    rows, scope = await _as(monkeypatch, held, "reader", capabilities, reach)
    row = next(r for r in rows if r["id"] == golden_id)
    monkeypatch.setattr("provisa.api.admin._table_paging.table_paging_kind", lambda *a: None)
    monkeypatch.setattr("provisa.executor.write_capability.table_write_ops", lambda *a, **k: [])
    monkeypatch.setattr(appmod.state, "config", parse_config_dict(_raw([], [])), raising=False)
    fetched = await _fetch_table_with_columns(held, {**row, "version": 1}, [], False)
    # As the build's model context names them (view_definitions.model_judge).
    metas = [
        TableMeta(
            table_id=r["id"],
            field_name=r["alias"] or r["table_name"],
            type_name=r["alias"] or r["table_name"],
            source_id=r["source_id"],
            catalog_name=r["source_id"],
            schema_name=r["schema_name"],
            table_name=r["table_name"],
            domain_id=r["domain_id"],
            display_name=r["alias"],
        )
        for r in rows
    ]
    table = _trim_table(scope, fetched, DefinitionJudge(rows, metas))
    assert table.view_sql is not None
    return {t.column: (t.tag_id, t.sources, t.hidden) for t in table.copied_tags}


async def test_a_listed_tag_names_the_source_columns_its_reader_is_served(
    golden_animal, monkeypatch
):
    told = await _listed(golden_animal, monkeypatch, ["entities", "hr"])
    assert told["display_name"] == (PII, [], 1)
    assert not [s for _tag_id, sources, _hidden in told.values() for s in sources]


async def test_a_listed_tag_names_them_to_who_reads_them(golden_animal, monkeypatch):
    held, _adopt = golden_animal
    domain = (
        await held.execute_core(
            select(registered_tables.c.domain_id).where(registered_tables.c.table_name == "animals")
        )
    ).scalar_one()
    told = await _listed(golden_animal, monkeypatch, ["entities", "hr", domain])
    tag_id, [source], hidden = told["display_name"]
    assert (tag_id, source.rsplit(".", 2)[1:], hidden) == (PII, ["animals", "animal_name"], 0)


async def test_a_tag_is_listed_with_its_column(golden_animal, monkeypatch):
    told = await _listed(golden_animal, monkeypatch, ["entities", "hr"], hidden="aliases")
    assert "display_name" in told and "aliases" not in told


@pytest.fixture
async def two_domains(conn):
    staff = {**_table("staff", _column("ssn"), _column("desk")), "domain_id": "hr"}
    customers = _table("customers", _column("email"), _column("region"))
    await _load(conn, _raw([customers, staff], []))
    await _tag(conn, "staff", "ssn", PII, ID)
    await _tag(conn, "customers", "email", PII, ID)
    return conn


async def _told(monkeypatch, held, capabilities, given):
    from provisa.api.admin.schema_mutation_ops import copied_tags

    await _as(monkeypatch, held, "reader", capabilities, ["sales"])
    return [
        (t.column, t.tag_id, t.sources, t.hidden) for t in await copied_tags(_info("reader"), given)
    ]


@pytest.mark.parametrize("read", ["ssn", "desk"])
async def test_a_form_is_answered_in_the_domain_its_table_is_stored_in(
    two_domains, monkeypatch, read
):
    """REQ-1531: refused as its save is, whatever the columns have."""
    from provisa.api.admin.types import ColumnInput, ComputedColumnInput, TableInput

    given = TableInput(
        source_id="crm",
        domain_id="sales",
        schema_name="public",
        table_name="staff",
        columns=[ColumnInput(name=read, visible_to=[])],
        computed_columns=[ComputedColumnInput(name="x", expression=f"upper({read})")],
    )
    with pytest.raises(PermissionError, match="table_registration"):
        await _told(monkeypatch, two_domains, ["table_registration"], given)


_EMAIL = "crm.public.customers.email"


@pytest.mark.parametrize("read", ["ssn", "desk"])
@pytest.mark.parametrize(
    "sql, computed, answer",
    [
        (
            "SELECT c.email || s.{read} AS x FROM sales.customers c, hr.staff s",
            None,
            [("x", PII, [_EMAIL], 0)],
        ),
        # Each value as it is, of two columns: whether the other has the tag is not told.
        (
            "SELECT email AS x FROM sales.customers UNION ALL SELECT {read} AS x FROM hr.staff",
            None,
            [("x", PII, [_EMAIL], 0)],
        ),
        ("SELECT s.{read} AS x FROM hr.staff s", None, []),
        # Nor by a column calculated from the view's own.
        ("SELECT s.{read} AS x FROM hr.staff s", "upper(x)", []),
    ],
)
async def test_who_may_only_ask_for_a_view_is_told_by_the_columns_they_read(
    two_domains, monkeypatch, read, sql, computed, answer
):
    from provisa.api.admin.types import ColumnInput, ComputedColumnInput, TableInput

    given = TableInput(
        source_id=DERIVED_SOURCE_ID,
        domain_id="sales",
        schema_name="views",
        table_name="asked",
        columns=[ColumnInput(name="x", visible_to=[])],
        computed_columns=[ComputedColumnInput(name="y", expression=computed)] if computed else [],
        view_sql=sql.format(read=read),
    )
    assert await _told(monkeypatch, two_domains, ["query_development"], given) == answer
