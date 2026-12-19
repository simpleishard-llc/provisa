# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2e8a61-7f3c-4b19-9e0a-c4b7d2f81a36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A view over one of two tables that share a physical ``schema.table`` is read by a role whose
domain holds it (REQ-1366, REQ-1921, REQ-005).

Two sources each hold a ``public.customers`` (retail's EU and US subsidiaries). Their shared
``schema.table`` names neither table (stage2._domain_names_first), so the view's body, lowered to
catalog-physical names when the model is built, names each by its catalog. The domain-access
check reads every table the expanded statement names as governance does (naming.table_id_of): by
its catalog where it carries one. A statement naming the shared ``public.customers`` itself, or
the catalog-physical name of a table outside the role's surface, is still refused."""

# Requirements: REQ-005, REQ-1366, REQ-1921

from __future__ import annotations

import copy
import dataclasses
from unittest.mock import AsyncMock, patch

import pytest

from provisa.compiler.compiled_query_cache import CompiledQueryCache
from provisa.compiler.rls import RLSContext
from provisa.compiler.sql_gen import CompilationContext, TableMeta
from provisa.federation.replica_address import ReplicaRoutes
from tests.role_state import RoleState

_COLUMNS = ["customer_id", "country"]


def _meta(table_id: int, catalog: str, alias: str) -> TableMeta:
    return TableMeta(
        table_id=table_id,
        field_name=alias,
        type_name=alias.title().replace("_", ""),
        source_id=catalog,
        catalog_name=catalog,
        schema_name="public",
        table_name="customers",
        domain_id="retail",
    )


def _row(table_id: int, catalog: str, alias: str, readers: list[str]) -> dict:
    return {
        "id": table_id,
        "source_id": catalog,
        "schema_name": "public",
        "table_name": "customers",
        "alias": alias,
        "domain_id": "retail",
        "columns": [
            {"column_name": c, "data_type": "varchar", "visible_to": readers} for c in _COLUMNS
        ],
    }


_VIEW = "SELECT u.customer_id, u.country FROM retail.us_customers AS u"


class _Routed(Exception):
    """The statement cleared governance and reached routing."""


def _state(eu_on_surface: bool) -> RoleState:
    """``retail.us_customers`` (us.public.customers), ``retail.eu_customers``
    (eu.public.customers), and the view ``retail.v`` over the first. The analyst reads the US
    table and the view; the EU table only where ``eu_on_surface``."""
    from provisa.api.app_rebuild import compile_view_sql_to_physical

    ctx = CompilationContext()
    us, eu = _meta(1, "us", "us_customers"), _meta(2, "eu", "eu_customers")
    view = dataclasses.replace(
        _meta(3, "us", "v"), schema_name="retail", table_name="v", source_id="us"
    )
    ctx.tables = {"us_customers": us, "v": view, **({"eu_customers": eu} if eu_on_surface else {})}
    view_row = _row(3, "us", "v", ["analyst"])
    view_row.update(schema_name="retail", table_name="v", alias=None)
    tables = [
        _row(1, "us", "us_customers", ["analyst"]),
        _row(2, "eu", "eu_customers", ["analyst"] if eu_on_surface else []),
        view_row,
    ]
    state = RoleState(
        contexts={"analyst": ctx},
        rls_contexts={"analyst": RLSContext.empty()},
        roles={"analyst": {"id": "analyst", "capabilities": [], "domain_access": ["retail"]}},
        masking_rules={},
        tables=copy.deepcopy(tables),
        source_types={"us": "postgresql", "eu": "postgresql"},
        source_catalogs={},
        relationships=[],
        metrics={},
        federation_engine=None,
        security_high=False,
        schema_boot_id="test-boot",
        schema_version=1,
        compiled_query_cache=CompiledQueryCache(),
        routing_cache=CompiledQueryCache(),
        replica_routes=ReplicaRoutes(),
        model_stamp=1,
        view_context=ctx,
        org_id="root",
        role_build_inputs={"withdrawn_tables": []},
    )
    # As the model is built (app_rebuild): the view's body lowered to catalog-physical names.
    state.view_sql_map = {"retail.v": compile_view_sql_to_physical(_VIEW, ctx)}
    return state


async def _govern(monkeypatch, sql: str, *, eu_on_surface: bool = True) -> None:
    import provisa.api.app as app_mod
    from provisa.pgwire import _pipeline

    state = _state(eu_on_surface)
    monkeypatch.setattr(app_mod, "state", state, raising=False)

    async def _routing(*_args, **_kwargs):
        raise _Routed

    with patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=_routing)):
        await _pipeline._govern_and_route(sql, "analyst")


def test_the_views_body_names_its_table_by_its_catalog():
    """The premise: lowered, the body names ``us.public.customers``, whose ``public.customers``
    alone is the EU table's too."""
    import sqlglot
    import sqlglot.expressions as exp

    body = _state(True).view_sql_map["retail.v"]
    (table,) = sqlglot.parse_one(body, read="postgres").find_all(exp.Table)
    assert (table.catalog, table.db, table.name) == ("us", "public", "customers")


@pytest.mark.asyncio
@pytest.mark.parametrize("eu_on_surface", [True, False])
@pytest.mark.parametrize(
    "sql",
    [
        "SELECT customer_id, country FROM retail.v",
        "SELECT v.country FROM retail.v AS v WHERE v.customer_id = '7'",
    ],
)
async def test_a_view_over_a_table_sharing_its_physical_name_is_read(
    monkeypatch, sql, eu_on_surface
):
    with pytest.raises(_Routed):
        await _govern(monkeypatch, sql, eu_on_surface=eu_on_surface)


@pytest.mark.asyncio
async def test_the_shared_physical_name_itself_names_no_table(monkeypatch):
    with pytest.raises(PermissionError, match=r"V00[06].*public\.customers"):
        await _govern(monkeypatch, "SELECT customer_id FROM public.customers")


@pytest.mark.asyncio
async def test_a_catalog_physical_name_outside_the_surface_is_refused(monkeypatch):
    with pytest.raises(PermissionError, match=r"V00[06].*customers"):
        await _govern(
            monkeypatch, "SELECT customer_id FROM eu.public.customers", eu_on_surface=False
        )
