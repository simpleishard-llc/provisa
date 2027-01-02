# Copyright (c) 2026 Kenneth Stott
# Canary: 4b9d1f72-6e05-4a38-b2c9-8f0a5d7e3c16
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The admin catalog reads answer by the caller's grants (REQ-1958, REQ-2152).

``tables``, ``relationships``, ``domains``, ``sources`` and ``metrics`` used to answer every
signed-in caller with the whole registered catalog, grant lists included. Every caller reads what
the role the request acts as is served, from the one narrowing the Flight and MCP catalogs use; a
table in no compiled context -- saved since the last build, or withdrawn and answered to its
stewards -- by the same rule applied to its stored columns. No
capability widens it (REQ-2152): ``table_registration`` or a hiding right (REQ-1944) opens the
feature, never more of the catalog. Grant lists and mask settings need ``view_governance``
(REQ-1134).

The model: two domains. ``sales`` holds ``orders`` (id, region, margin) and ``customers`` (id,
name), with orders.customer_id → customers.id; ``hr`` holds ``staff`` (id, salary), with
orders.rep_id → staff.id. The analyst is served orders(id, region, customer_id) and customers.
"""

# Requirements: REQ-1958, REQ-1134, REQ-1944, REQ-1337, REQ-1327, REQ-2152

from __future__ import annotations

import types

import pytest

import provisa.api.app as appmod
from provisa.api.admin import schema_query
from provisa.api.admin.catalog_scope import catalog_scope
from provisa.api.admin.schema_query import Query
from tests.unit.gate_identity import serve_every_column

# Rows as registered_tables stores them (schema_name included): the build publishes these as
# state.tables, which the per-reader definition judge (REQ-2426) spells every table by.
_TABLES = [
    {
        "id": 1,
        "domain_id": "sales",
        "source_id": "pg",
        "schema_name": "public",
        "table_name": "orders",
        "computed_columns": [],
    },
    {
        "id": 2,
        "domain_id": "sales",
        "source_id": "pg",
        "schema_name": "public",
        "table_name": "customers",
        "computed_columns": [],
    },
    {
        "id": 3,
        "domain_id": "hr",
        "source_id": "hrdb",
        "schema_name": "hr",
        "table_name": "staff",
        "computed_columns": [],
    },
]
_COLUMNS = {
    1: ["id", "region", "margin", "customer_id", "rep_id"],
    2: ["id", "name"],
    3: ["id", "salary"],
}
_ANALYST_SERVED = {1: ["id", "region", "customer_id"], 2: ["id", "name"]}
_ROLES = {
    "analyst": {"capabilities": ["query_development"], "domain_access": ["sales"]},
    "registrar": {"capabilities": ["table_registration"], "domain_access": ["sales"]},
    "masker": {"capabilities": ["masking_config"], "domain_access": ["hr"]},
    "auditor": {
        "capabilities": ["query_development", "view_governance"],
        "domain_access": ["sales"],
    },
    "registrar_all": {
        "capabilities": ["table_registration", "view_governance", "source_registration"],
        "domain_access": ["*"],
    },
    "platform": {"capabilities": ["cross_org"], "domain_access": ["*"]},
}
# REQ-2153: the build keeps each role's own domain access beside its reach; no domain tree here.
for _definition in _ROLES.values():
    _definition["own_domain_access"] = list(_definition["domain_access"])
# (table id, column) → the grant of a stored column a test sets on a table no build compiled.
_STORED_GRANTS: dict[tuple[int, str], list[str]] = {}

_METRICS = [
    # REQ-2153: '*' names no role -- a metric for everyone names the roles it is for.
    {"name": "everyone", "visible_to": ["*"]},
    {"name": "both", "visible_to": ["analyst", "masker"]},
    {"name": "analysts", "visible_to": ["analyst", "auditor"]},
    {"name": "maskers", "visible_to": ["masker"]},
]


def _context(served: dict[int, list[str]]):
    return types.SimpleNamespace(
        tables={f"t{i}": types.SimpleNamespace(table_id=i, type_name=f"T{i}") for i in served},
        physical_to_sql={(i, c): c for i, cols in served.items() for c in cols},
        joins={},
    )


class _Rows:
    def __init__(self, rows):
        self._rows = [types.SimpleNamespace(_mapping=r, **r) for r in rows]

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)


def _relationship(rel_id, source, source_column, target, target_column, **extra):
    return {
        "id": rel_id,
        "source_table_id": source,
        "target_table_id": target,
        "source_column": source_column,
        "target_column": target_column,
        "via_table_id": None,
        **extra,
    }


_RELATIONSHIPS = [
    _relationship("orders-customers", 1, "customer_id", 2, "id"),
    _relationship("orders-staff", 1, "rep_id", 3, "id"),
    _relationship("orders-fn", 1, "id", None, None),  # to a function: no target table
]


class _Conn:
    _extra: list[dict] = []  # rows a test adds to registered_tables

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return None

    async def execute_core(self, stmt):
        sql = str(stmt)
        if "sources.withdrawn" in sql and "FROM registered_tables" in sql:
            return _Rows([])  # REQ-1921: no table here is withdrawn, itself or by its source
        if "registered_tables.retired IS true" in sql:
            return _Rows([])  # no table here is retired
        if "domains.retired IS true" in sql:
            return _Rows([])  # no domain here is retired
        if "FROM entitlements" in sql:
            return _Rows([])  # no Steward field names anyone here (REQ-2219)
        if "FROM glossary_term" in sql or "class_term_id AS term_id" in sql:
            return _Rows([])  # no glossary term here, in a domain or out of one (REQ-1591)
        if "table_columns.scope" in sql:
            # REQ-2153: the listed columns, outside the domains the query names as reached.
            reached = [v for v in stmt.compile().params.values() if isinstance(v, list)]
            return _Rows([r for r in _LISTED if not any(r["domain_id"] in d for d in reached)])
        if "FROM relationships" in sql:
            return _Rows(_RELATIONSHIPS)
        if "FROM sources" in sql:
            wanted = [{"id": "pg"}, {"id": "hrdb"}]
            params = stmt.compile().params
            if params:
                wanted = [s for s in wanted if s["id"] in params.values()]
            return _Rows(wanted)
        if "FROM domains" in sql:
            return _Rows(
                [{"id": d, "parent_domain_id": None} for d in ("hr", "marketing", "sales")]
            )
        return _Rows(
            _TABLES + [{k: v for k, v in t.items() if k != "columns"} for t in self._extra]
        )


_LISTED = [
    {"domain_id": "hr", "table_name": "staff", "column_name": "id"},
    {"domain_id": "sales", "table_name": "orders", "column_name": "region"},
]


class _Pool:
    def acquire(self):
        return _Conn()


@pytest.fixture(autouse=True)
def _model(monkeypatch):
    contexts = {
        "analyst": _context(_ANALYST_SERVED),
        "auditor": _context(_ANALYST_SERVED),
        "registrar": _context(_ANALYST_SERVED),
        "registrar_all": _context(_COLUMNS),
        "masker": _context({3: ["id"]}),
        # "platform" has none: a control-plane role is given no data surface (REQ-1327).
    }
    for name, value in (
        ("roles", _ROLES),
        ("contexts", contexts),
        ("role_build_inputs", {"withdrawn_tables": []}),
        ("tables", _TABLES),  # what the last schema build compiled
    ):
        monkeypatch.setattr(appmod.state, name, value, raising=False)
    monkeypatch.setattr("provisa.core.domain_policy.single_domain", lambda: False)
    monkeypatch.setattr(appmod.state, "model_db", _Pool(), raising=False)
    monkeypatch.setattr(schema_query, "_resolve_admin_context", lambda info: None)

    async def _listing(conn, rows):  # noqa: ARG001
        return None

    monkeypatch.setattr(schema_query, "table_listing", _listing)

    async def _table(conn, row, all_tables=None, user_can_deploy=True, listing=None):  # noqa: ARG001
        return types.SimpleNamespace(
            id=row["id"],
            domain_id=row["domain_id"],
            table_name=row["table_name"],
            view_sql="SELECT 1",
            copied_tags=[],
            columns=[
                types.SimpleNamespace(
                    column_name=c,
                    scope="domain",
                    native_filter_type=None,
                    # A table no build compiled carries its stored grants.
                    visible_to=_STORED_GRANTS.get((row["id"], c), ["analyst"]),
                    masks=[
                        {"to": ["registrar"], "mask": None},
                        {"mask": {"type": "constant", "value": "***"}},
                    ],
                )
                for c in _COLUMNS[row["id"]]
            ],
        )

    monkeypatch.setattr(schema_query, "_fetch_table_with_columns", _table)
    monkeypatch.setattr(
        schema_query, "_rel_from_row", lambda row, convention=None: types.SimpleNamespace(**row)
    )

    async def _no_synthetic(conn):  # noqa: ARG001
        return []

    monkeypatch.setattr(schema_query, "_has_table_synthetic_relationships", _no_synthetic)
    monkeypatch.setattr(
        schema_query, "_source_from_row", lambda row, connection: types.SimpleNamespace(**row)
    )
    monkeypatch.setattr(
        schema_query,
        "_domain_from_row",
        lambda row, _stewards, _effective_stewards, _field: types.SimpleNamespace(**row),
    )

    async def _no_stewards(conn, kind, *, exact=False):  # noqa: ARG001
        return {}  # REQ-2219: who stewards a domain is not what scoping decides

    from provisa.entitlements import owners

    monkeypatch.setattr(owners, "holders", _no_stewards)

    async def _metrics(conn):  # noqa: ARG001
        return [
            {
                **m,
                "expression": "COUNT(orders.id)",
                "datatype": None,
                "description": None,
                "ai_context": None,
                "from_fact": None,
                "public": False,  # REQ-2319
                "term": None,  # REQ-2243: the real repo read always joins the term name
                "term_id": None,
            }
            for m in _METRICS
        ]

    monkeypatch.setattr("provisa.core.repositories.metric.list_all", _metrics)

    async def _registered(conn):  # noqa: ARG001
        # The registered tables a metric's dimensions are computed from (REQ-1319).
        return [
            {
                **t,
                "view_metrics": None,
                "columns": [
                    {"column_name": c, "is_primary_key": c == "id"} for c in _COLUMNS[t["id"]]
                ],
            }
            for t in _TABLES
        ]

    async def _relationships(conn):  # noqa: ARG001
        return [
            {
                "source_table_id": 1,
                "source_column": "customer_id",
                "target_table_id": 2,
                "target_column": "id",
                "cardinality": "many-to-one",
                "via_table_id": None,
            }
        ]

    monkeypatch.setattr("provisa.core.repositories.table.list_all", _registered)
    monkeypatch.setattr("provisa.core.repositories.relationship.list_all", _relationships)
    monkeypatch.setattr(
        appmod.state, "global_gql_naming_convention", "apollo_graphql", raising=False
    )


def _caller(*roles: str, acting: str | None = None, anonymous: bool = False):
    """The GraphQL ``info`` of a signed-in caller holding ``roles``, acting as ``acting``. An
    ``anonymous`` one is a request to a deployment with no auth provider, acting as the roles it
    names (X-Provisa-Role), as the middleware binds it."""
    if anonymous:
        identity = types.SimpleNamespace(
            user_id="anonymous", roles=list(roles), acting_roles=list(roles)
        )
    else:
        identity = types.SimpleNamespace(user_id="u1", roles=list(roles), acting_roles=list(roles))
    state = types.SimpleNamespace(identity=identity, role=acting or (roles[0] if roles else None))
    return types.SimpleNamespace(context={"request": types.SimpleNamespace(state=state)})


async def _tables(info) -> dict[str, list[str]]:
    return {t.table_name: [c.column_name for c in t.columns] for t in await Query().tables(info)}


# --- tables ---------------------------------------------------------------------------------------


async def test_an_analyst_is_answered_the_tables_and_columns_its_role_is_served():
    assert await _tables(_caller("analyst")) == {
        "orders": ["id", "region", "customer_id"],  # not margin, not rep_id
        "customers": ["id", "name"],
    }


async def test_a_catalog_right_never_widens_what_a_registrar_is_answered():
    """REQ-2152: table_registration opens the feature; the registrar is answered what its role
    is served, not the whole of the domains it administers."""
    assert await _tables(_caller("registrar")) == {
        "orders": ["id", "region", "customer_id"],  # not margin, not rep_id
        "customers": ["id", "name"],
    }
    assert await _tables(_caller("registrar_all")) == {
        "orders": _COLUMNS[1],
        "customers": _COLUMNS[2],
        "staff": _COLUMNS[3],
    }


async def test_a_hiding_right_never_widens_what_is_answered():
    """REQ-2152: masking_config in hr answers what the masker's role is served in hr (staff.id),
    not staff.salary; acting as the analyst answers what the analyst is served."""
    assert await _tables(_caller("masker")) == {"staff": ["id"]}
    assert await _tables(_caller("masker", "analyst", acting="analyst")) == {
        "orders": ["id", "region", "customer_id"],
        "customers": ["id", "name"],
    }


def _withdrawn(columns: list[dict]) -> dict:
    return {
        "id": 4,
        "domain_id": "sales",
        "source_id": "pg",
        "table_name": "leads",
        "columns": columns,
    }


def _as_built(monkeypatch) -> None:
    """The roles as the build holds them: each with its acting chain (REQ-2188), itself."""
    built = {rid: {**r, "id": rid, "acting_chain": [rid]} for rid, r in _ROLES.items()}
    monkeypatch.setattr(appmod.state, "roles", built, raising=False)


def test_a_withdrawn_table_is_answered_by_its_stored_columns_to_its_stewards_alone(monkeypatch):
    """REQ-1921, REQ-2152: a withdrawn table is in no compiled context; it is answered only to a
    role that may preview it (table registration reaching its domain), and of it what
    column_served gives that role from its stored columns. A grant names its roles (REQ-2153)."""
    withdrawn = _withdrawn(
        [
            {"column_name": "id", "visible_to": ["registrar", "auditor"], "scope": "domain"},
            {"column_name": "score", "visible_to": ["auditor"], "scope": "domain"},
        ]
    )
    monkeypatch.setattr(appmod.state, "role_build_inputs", {"withdrawn_tables": [withdrawn]})
    _as_built(monkeypatch)
    assert catalog_scope(_caller("registrar")).served[4] == {"id"}
    # Granted every column, but holding no table registration: not one of its stewards.
    assert 4 not in catalog_scope(_caller("auditor")).served
    assert 4 not in catalog_scope(_caller("masker")).served  # hr only: sales out of reach


def test_a_withdrawn_table_whose_grants_exclude_its_steward_is_not_answered(monkeypatch):
    """REQ-1921, REQ-2152: the right to preview it does not widen the columns: a withdrawn table
    granted to another role only is answered to nobody who may preview it."""
    withdrawn = _withdrawn([{"column_name": "id", "visible_to": ["auditor"], "scope": "domain"}])
    monkeypatch.setattr(appmod.state, "role_build_inputs", {"withdrawn_tables": [withdrawn]})
    _as_built(monkeypatch)
    assert 4 not in catalog_scope(_caller("registrar")).served
    assert 4 not in catalog_scope(_caller("auditor")).served


async def test_a_table_saved_since_the_last_build_is_answered_by_its_stored_columns(monkeypatch):
    """REQ-2152: a table the last schema build did not compile -- saved since, not withdrawn -- is
    answered from the moment it is saved, by the rule the compile will apply to it."""
    fresh = {"id": 5, "domain_id": "sales", "source_id": "pg", "table_name": "fresh"}
    monkeypatch.setattr(_Conn, "_extra", [fresh], raising=False)
    _COLUMNS[5] = ["id", "score"]
    _STORED_GRANTS.update({(5, "id"): ["registrar", "auditor"], (5, "score"): ["auditor"]})
    try:
        assert (await _tables(_caller("registrar")))["fresh"] == ["id"]
        assert (await _tables(_caller("auditor")))["fresh"] == ["id", "score"]
        assert "fresh" not in await _tables(_caller("masker"))  # hr only
    finally:
        del _COLUMNS[5]
        _STORED_GRANTS.clear()


async def test_a_table_only_a_sql_catalog_reads_is_listed_to_no_person(monkeypatch):
    """REQ-2190: meta's catalog views are for a SQL catalog; the admin catalog, and the tables page
    and ERD built on it, list neither them nor a table of the same name in another domain less."""
    catalog = {"id": 6, "domain_id": "meta", "source_id": "pg", "table_name": "table_keys"}
    business = {"id": 7, "domain_id": "sales", "source_id": "pg", "table_name": "table_keys"}
    monkeypatch.setattr(_Conn, "_extra", [catalog, business], raising=False)
    _COLUMNS[6] = _COLUMNS[7] = ["id"]
    _STORED_GRANTS.update({(6, "id"): ["auditor"], (7, "id"): ["auditor"]})
    try:
        listed = await Query().tables(_caller("auditor"))
        assert [t.id for t in listed if t.table_name == "table_keys"] == [7]
    finally:
        del _COLUMNS[6], _COLUMNS[7]
        _STORED_GRANTS.clear()


async def test_a_control_plane_role_is_answered_no_data_catalog():
    assert await _tables(_caller("platform")) == {}


async def test_with_no_auth_provider_the_catalog_is_the_named_roles():
    """With no auth provider no right is enforced, but the catalog is still the one the role the
    request names is answered (the role picker's selection), never the whole of it."""
    assert await _tables(_caller("analyst", anonymous=True)) == {
        "orders": ["id", "region", "customer_id"],
        "customers": ["id", "name"],
    }
    info = _caller("registrar_all", anonymous=True)
    assert await _tables(info) == {
        "orders": _COLUMNS[1],
        "customers": _COLUMNS[2],
        "staff": _COLUMNS[3],
    }
    (orders, *_rest) = await Query().tables(info)
    assert orders.columns[0].visible_to == ["analyst"] and orders.view_sql == "SELECT 1"


async def test_a_request_with_no_identity_is_answered_nothing():
    """A request the auth middleware resolved nobody for is answered no catalog at all."""
    state = types.SimpleNamespace(identity=None, role=None)
    info = types.SimpleNamespace(context={"request": types.SimpleNamespace(state=state)})
    assert await _tables(info) == {}
    assert [d.id for d in await Query().domains(info)] == []


async def test_the_process_own_call_with_no_request_is_not_narrowed():
    """The boot's warmup queries run with no request: the process asks, nobody to narrow for."""
    info = types.SimpleNamespace(context={})
    assert await _tables(info) == {
        "orders": _COLUMNS[1],
        "customers": _COLUMNS[2],
        "staff": _COLUMNS[3],
    }


# --- grant lists and mask settings (REQ-1134) -----------------------------------------------------


@pytest.mark.parametrize("role", ["analyst", "registrar", "masker"])
async def test_grant_lists_and_masks_are_withheld_without_view_governance(role):
    for table in await Query().tables(_caller(role)):
        assert table.view_sql is None
        for column in table.columns:
            assert column.visible_to is None
            assert column.masks is None
        assert table.write_grants is None  # REQ-2074: who may write is governance too


@pytest.mark.parametrize("role", ["auditor", "registrar_all"])
async def test_view_governance_reads_them(role):
    tables = await Query().tables(_caller(role))
    assert tables, role
    for table in tables:
        assert table.view_sql == "SELECT 1"
        for column in table.columns:
            assert column.visible_to == ["analyst"]
            assert (
                column.masks[0]["to"] == ["registrar"] and column.masks[1]["mask"]["value"] == "***"
            )


async def test_view_governance_does_not_widen_what_is_listed():
    assert await _tables(_caller("auditor")) == await _tables(_caller("analyst"))


async def test_lists_column_true_for_uncompiled_tables_only_to_governance_callers():
    """REQ-1958: a governance caller (view_governance) sees uncompiled tables in relationship and
    read-rights checks immediately; a non-governance caller does not (REQ-2152)."""
    from provisa.api.admin.catalog_scope import CatalogScope

    compiled = frozenset({1, 2, 3})
    uncompiled_id = 5

    governance_scope = CatalogScope(
        whole=False,
        reach=None,
        served={},
        governance=True,
        role="registrar_all",
        compiled=compiled,
    )
    non_governance_scope = CatalogScope(
        whole=False,
        reach=None,
        served={},
        governance=False,
        role="registrar",
        compiled=compiled,
    )

    # Governance caller sees an uncompiled table's column.
    assert governance_scope.lists_column(uncompiled_id, "bird_id") is True
    # Non-governance caller does not.
    assert non_governance_scope.lists_column(uncompiled_id, "bird_id") is False
    # Neither sees a compiled table they are not served.
    assert governance_scope.lists_column(1, "id") is False
    assert non_governance_scope.lists_column(1, "id") is False


# --- relationships --------------------------------------------------------------------------------


async def _relationship_ids(info, everything: bool = False) -> list[str]:
    query = Query().all_relationships if everything else Query().relationships
    return [r.id for r in await query(info)]


async def test_an_analyst_is_answered_the_relationships_among_what_it_is_served():
    # orders.rep_id → staff is not: the analyst is served neither rep_id nor staff.
    assert await _relationship_ids(_caller("analyst")) == ["orders-customers", "orders-fn"]
    assert await _relationship_ids(_caller("analyst"), everything=True) == [
        "orders-customers",
        "orders-fn",
    ]


async def test_a_registrar_is_answered_the_relationships_among_what_it_is_served():
    # REQ-2152: administering sales does not serve rep_id, so orders → staff is not answered.
    assert await _relationship_ids(_caller("registrar")) == ["orders-customers", "orders-fn"]
    assert await _relationship_ids(_caller("registrar_all")) == [
        "orders-customers",
        "orders-staff",
        "orders-fn",
    ]


async def test_a_has_table_row_is_answered_with_the_table_it_anchors(monkeypatch):
    # A HAS_TABLE row anchors a table to its registered_tables row by the table's own id, a
    # literal: no column of the table is served for it, so it is answered as its table is.
    async def _synthetic(conn):  # noqa: ARG001
        return [
            types.SimpleNamespace(
                **_relationship(f"meta:has_table:{t}", t, schema_query._HAS_TABLE_KEY, 2, "id")
            )
            for t in (1, 3)
        ]

    monkeypatch.setattr(schema_query, "_has_table_synthetic_relationships", _synthetic)
    ids = await _relationship_ids(_caller("analyst"), everything=True)
    # orders is served to the analyst; staff is not.
    assert [i for i in ids if i.startswith("meta:has_table:")] == ["meta:has_table:1"]


async def test_a_control_plane_role_is_answered_no_relationships():
    assert await _relationship_ids(_caller("platform")) == []


# --- domains, sources, metrics -------------------------------------------------------------------


async def test_domains_are_the_ones_the_callers_roles_reach():
    async def _ids(info):
        return [d.id for d in await Query().domains(info)]

    assert await _ids(_caller("analyst")) == ["sales"]
    assert await _ids(_caller("masker")) == ["hr"]
    assert await _ids(_caller("registrar_all")) == ["hr", "marketing", "sales"]
    assert await _ids(_caller("registrar_all", anonymous=True)) == ["hr", "marketing", "sales"]
    assert await _ids(_caller("analyst", anonymous=True)) == ["sales"]


async def test_a_source_is_named_to_a_caller_answered_a_table_from_it():
    async def _ids(info):
        return [s.id for s in await Query().sources(info)]

    assert await _ids(_caller("analyst")) == ["pg"]
    assert await _ids(_caller("masker")) == ["hrdb"]
    assert await _ids(_caller("platform")) == []
    # Its registrar reads every source.
    assert await _ids(_caller("registrar_all")) == ["pg", "hrdb"]
    assert (await Query().source(_caller("analyst"), "pg")).id == "pg"
    assert await Query().source(_caller("analyst"), "hrdb") is None


async def test_a_metric_is_listed_by_its_own_visibility():
    async def _names(info):
        return [m.name for m in await Query().metrics(info)]

    assert await _names(_caller("analyst")) == ["both", "analysts"]
    assert await _names(_caller("masker")) == ["both", "maskers"]
    assert await _names(_caller("platform")) == []  # no data surface
    # REQ-2152: table_registration does not widen it, and '*' names no role (REQ-2153).
    assert await _names(_caller("registrar_all")) == []
    # Who a metric is granted to is a grant list, read with view_governance.
    assert all(m.visible_to is None for m in await Query().metrics(_caller("analyst")))
    assert (await Query().metrics(_caller("auditor")))[0].visible_to == ["analyst", "auditor"]


async def test_a_metric_names_only_the_dimensions_the_caller_is_served():
    """REQ-1319: the server's dimension list (the degenerate columns and the dimension reached
    many-to-one, never a key), narrowed to the columns the caller is answered (REQ-1958)."""
    both = {m.name: m for m in await Query().metrics(_caller("analyst"))}["both"]
    # Not orders.margin nor orders.rep_id: the analyst is not served them.
    assert both.dimensions == ["orders.region", "customers.name"]
    maskers = {m.name: m for m in await Query().metrics(_caller("masker"))}["both"]
    assert maskers.dimensions == []
    # REQ-2259: nor does what its panel links to name more: COUNT(orders.id) is text to a caller
    # served no orders.
    assert [d.column for d in both.dimension_columns] == ["region", "name"]
    assert [p.table_id for p in both.expression_parts if p.table_id is not None] == [1, 1]
    assert (maskers.dimension_columns, maskers.listed_domains) == ([], [])
    assert [p.table_id for p in maskers.expression_parts] == [None]


async def test_a_metric_is_listed_with_the_domains_of_the_tables_it_reads():
    """REQ-1319 (amended 2026-12-04): a metric's domains are derived from the tables it reads,
    never declared; COUNT(orders.id) reads a sales table."""
    both = {m.name: m for m in await Query().metrics(_caller("analyst"))}["both"]
    assert both.domains == ["sales"]


# --- listed names (REQ-2153) ------------------------------------------------------------------------


async def test_a_reader_outside_the_domain_is_answered_the_listed_names_and_nothing_more():
    named = await Query().listed_names(_caller("analyst"))
    assert [(n.domain_id, n.table_name, n.column_names) for n in named] == [
        ("hr", "staff", ["id"])  # not sales.orders.region: the analyst reaches sales
    ]
    # names only: the listed table is not otherwise described to it.
    assert "staff" not in await _tables(_caller("analyst"))


async def test_a_reader_reaching_every_domain_has_no_listed_name_outside_its_reach():
    assert await Query().listed_names(_caller("registrar_all")) == []


# --- the rule itself ------------------------------------------------------------------------------


def test_the_scope_is_decided_by_rights_and_reach_never_by_a_role_id(monkeypatch):
    """REQ-1337: rename every role and the answers do not change."""
    renamed = {f"r{i}": definition for i, definition in enumerate(_ROLES.values())}
    by_old = dict(zip(_ROLES, renamed))
    monkeypatch.setattr(appmod.state, "roles", renamed, raising=False)
    monkeypatch.setattr(
        appmod.state,
        "contexts",
        {by_old[old]: ctx for old, ctx in appmod.state.contexts.items()},
        raising=False,
    )
    registrar = catalog_scope(_caller(by_old["registrar"]))
    assert set(registrar.served) == {1, 2} and registrar.reach == frozenset({"sales"})
    analyst = catalog_scope(_caller(by_old["analyst"]))
    assert set(analyst.served) == {1, 2}
    platform = catalog_scope(_caller(by_old["platform"]))
    assert platform.served == {}


# --- observability (REQ-2152, ruling Q3) ----------------------------------------------------------


def _install_two_mvs(monkeypatch) -> None:
    """A view over orders (sales) and one over staff (hr)."""

    def _mv(mv_id, source_tables):
        return types.SimpleNamespace(
            id=mv_id,
            table_id=None,  # declared on its own, no registered view's
            region=None,
            source_tables=source_tables,
            target_table="",
            refresh_interval=60,
            enabled=True,
            status=types.SimpleNamespace(value="fresh"),
            last_refresh_at=None,
            row_count=0,
            last_error=None,
            allowed_lateness=None,
        )

    views = [_mv("mv_orders", ["orders"]), _mv("mv_staff", ["staff"])]
    registry = types.SimpleNamespace(all=lambda: list(views))
    monkeypatch.setattr(appmod.state, "mv_registry", registry, raising=False)
    monkeypatch.setattr("provisa.mv.bitemporal_capture.logged_table_id", lambda mv_id: None)


async def test_a_registrar_lists_only_the_materialized_views_over_tables_it_reads(monkeypatch):
    """REQ-1327 (2026-11-09): table_registration opens the list under the real gate, and the
    REQ-2152 row limit holds for it (the sales registrar reads orders, not staff)."""
    _install_two_mvs(monkeypatch)
    assert [m.id for m in await Query().mv_list(_caller("registrar"))] == ["mv_orders"]


async def test_the_store_count_excludes_views_over_tables_the_caller_cannot_read(monkeypatch):
    """REQ-1327 (2026-11-09): the store tile's count agrees with the list beside it (the sales
    registrar reads orders, not staff); a caller served the whole catalog counts both."""
    _install_two_mvs(monkeypatch)
    monkeypatch.setattr(
        appmod.state,
        "federation_engine",
        types.SimpleNamespace(
            name="duckdb", materialize_store_dsn=lambda: "postgresql://store-host/provisa"
        ),
        raising=False,
    )
    assert (await Query().materialize_store_info(_caller("registrar"))).mv_count == 1

    serve_every_column(monkeypatch)
    assert (await Query().materialize_store_info(_caller("registrar"))).mv_count == 2


async def test_observability_lists_only_the_tables_its_caller_reads(monkeypatch):
    """The cache and materialized-view lists name tables; a caller is told only of those it is
    served a column of (the analyst reads orders and customers, not staff)."""

    class _Cache:
        async def table_entry_counts(self, place):
            return {1: 3, 3: 5}

    monkeypatch.setattr(appmod.state, "response_cache_store", _Cache(), raising=False)
    monkeypatch.setattr("provisa.cache.tenancy.cache_place", lambda state: "p")
    monkeypatch.setattr(schema_query, "require_capability", lambda info, cap: None)
    monkeypatch.setattr(schema_query, "has_capability", lambda info, cap: True)
    stats = await Query().cache_table_stats(_caller("analyst"))
    assert [s.table_id for s in stats] == [1]

    _install_two_mvs(monkeypatch)
    assert [m.id for m in await Query().mv_list(_caller("analyst"))] == ["mv_orders"]


def test_a_withdrawn_tables_name_is_read_by_the_caller_it_is_served_to():
    """A withdrawn table is in no compiled context; the scope serves it by its stored columns to
    its stewards, so the observability lists name it (its kept builds) to that caller too."""
    from provisa.api.admin.catalog_scope import CatalogScope

    state = types.SimpleNamespace(
        tables=[{"id": 1, "table_name": "orders"}],
        role_build_inputs={"withdrawn_tables": [{"id": 9, "table_name": "withdrawn_one"}]},
    )
    scope = CatalogScope(
        whole=False, reach=None, served={1: {"id"}, 9: {"id"}}, governance=False, role="registrar"
    )
    reads = schema_query._names_read(state, scope)
    assert reads("orders") and reads("public.withdrawn_one")
    unserved = CatalogScope(
        whole=False, reach=None, served={1: {"id"}}, governance=False, role="registrar"
    )
    assert not schema_query._names_read(state, unserved)("withdrawn_one")


# --- REQ-2253: an AI-assisted call (an MCP chat tool call, admin_query) ----------------------------


async def test_an_ai_assisted_call_is_answered_only_the_selected_domains_tables():
    """Under a selection in the domain filter, bound for an MCP chat tool call, the admin catalog
    answers the tables of the selected domains alone, signed in or not; unbound it is unchanged."""
    from provisa.security.selected_domains import within

    for info in (_caller("registrar_all"), _caller("registrar_all", anonymous=True)):
        with within(frozenset({"hr"})):
            assert await _tables(info) == {"staff": _COLUMNS[3]}
        assert set(await _tables(info)) == {"orders", "customers", "staff"}


async def test_an_ai_assisted_call_is_answered_only_the_selected_domains():
    from provisa.security.selected_domains import within

    async def _ids(info):
        return [d.id for d in await Query().domains(info)]

    for info in (_caller("registrar_all"), _caller("registrar_all", anonymous=True)):
        with within(frozenset({"sales"})):
            assert await _ids(info) == ["sales"]
        assert await _ids(info) == ["hr", "marketing", "sales"]
    # A selection never widens authority: the analyst reaches sales alone.
    with within(frozenset({"hr"})):
        assert await _ids(_caller("analyst")) == []


async def test_admin_query_answers_only_the_selected_domains():
    """The chat's admin_query runs the admin schema's own resolvers, so it reads what the catalog
    narrowed above answers."""
    from provisa.api.mcp import admin_api
    from provisa.security.selected_domains import within

    request = _caller("registrar_all").context["request"]
    query = "{ tables { tableName } }"
    with within(frozenset({"hr"})):
        narrowed = await admin_api.run_query(query, None, request=request)
    whole = await admin_api.run_query(query, None, request=request)
    assert narrowed["errors"] == [] and whole["errors"] == []
    assert [t["tableName"] for t in narrowed["data"]["tables"]] == ["staff"]
    assert {t["tableName"] for t in whole["data"]["tables"]} == {"orders", "customers", "staff"}
