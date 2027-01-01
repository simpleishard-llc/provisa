# Copyright (c) 2026 Kenneth Stott
# Canary: b83c1f60-7e25-4d9b-8a14-0c6d95e7f2a3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The effective-access explainer says what a governed statement does (REQ-2211).

Each parity test builds real roles, governs a real statement through the one pipeline -- routing
stood in for, so what is read here is the statement that would run -- and compares the columns,
masks and row predicate of that statement with what the explainer answers for the same roles,
session values and region."""

# Requirements: REQ-2211

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.auth.derived_roles import principal_session_vars, session_vars_scope
from provisa.compiler.governed_relation import SOURCE_NAME
from provisa.compiler.introspect import ColumnMetadata
from provisa.security import effective_access
from provisa.security.masking import reader_masks
from tests.region_launch import EU_US

ORDERS, PEOPLE = 1, 2
PARENT_DOMAINS: dict[str, str | None] = {"group": None, "finance": "group", "hr": None}
TYPES = {"id": "integer", "region": "varchar", "card": "varchar", "note": "varchar"}
CARD_MASK = {"type": "regex", "pattern": "[0-9]", "replace": "#"}


def _role(rid: str, **over: Any) -> dict:
    return {
        "id": rid,
        "description": rid,
        "capabilities": ["usage"],
        "domain_access": ["group"],
        "parents": [],
        "session_vars": {},
        "residency_values": [],
        **over,
    }


def _table(tid: int, domain: str, name: str, grants: dict[str, list[str]], **over: Any) -> dict:
    return {
        "id": tid,
        "domain_id": domain,
        "source_id": "pg",
        "schema_name": "public",
        "table_name": name,
        "alias": None,
        "computed_columns": [],
        "columns": [
            {
                "column_name": column,
                "data_type": TYPES[column],
                "visible_to": list(to),
                "native_filter_type": None,
            }
            for column, to in grants.items()
        ],
        "write_grants": [],
        "write_ops": ["delete", "insert", "update"],
        "write_returns_rows": True,
        "write_refused_forms": [],
        **over,
    }


def _rule(role: str, text: str, **target: Any) -> dict:
    return {
        "id": 1,
        "role_id": role,
        "table_id": None,
        "domain_id": None,
        "action_name": None,
        "tag_id": None,
        "rights": "R",
        "filter_expr": text,
        **target,
    }


SESSION_RULE = "region = current_setting('provisa.sales_region')"


class Built:
    """A model built as the runtime builds it, and the stored rows it was built from."""

    def __init__(self, state: Any, stored: effective_access.Model) -> None:
        self.state = state
        self.stored = stored

    def explain(
        self,
        roles: list[str],
        session: dict[str, str] | None = None,
        region: str | None = None,
        *,
        tables: tuple[int, ...] = (ORDERS,),
        governance: bool = True,
        readable: Any = lambda _t, _c: True,
    ) -> dict:
        return effective_access.explain(
            self.state,
            effective_access.asked(self.state, roles, session or {}),
            region=effective_access.reader_region(self.state, region),
            table_ids=tables,
            model=self.stored,
            readable=readable,
            governance=governance,
            standard=(),
        )


@pytest.fixture
def build(monkeypatch):
    """Build a model of these roles, tables, rules and masks by the runtime's own functions."""
    import provisa.api.app as appmod
    from provisa.api.app_loaders import _build_and_register_schemas
    from provisa.security import domain_tree
    from provisa.security.inheritance import (
        expand_column_grants,
        expand_write_grants,
        flatten_role_dicts,
        parent_map,
        role_chains,
        with_own_domains,
    )
    from provisa.security.row_filters import resolve_rules_by_right

    monkeypatch.setenv("PROVISA_SINGLE_DOMAIN", "false")

    def _build(
        roles: list[dict],
        tables: list[dict],
        rules: list[dict] = (),  # pyright: ignore[reportArgumentType]
        masks: dict[str, list[dict]] | None = None,
        registered: dict[int, Any] | None = None,
        sources: dict[str, Any] | None = None,
    ) -> Built:
        state = appmod.state
        runtime = state._active_runtime()
        for name in ("meta_roles", "meta_resolved_at", "meta_qualifiers", "masking_rules"):
            monkeypatch.setattr(runtime, name, {}, raising=False)
        for name in (
            "roles",
            "schemas",
            "contexts",
            "rls_contexts",
            "table_path_maps",
            "proto_files",
            "graphql_remote_sources",
        ):
            monkeypatch.setattr(state, name, {}, raising=False)
        monkeypatch.setattr(state, "source_types", {"pg": "postgresql"}, raising=False)
        monkeypatch.setattr(state, "source_catalogs", {"pg": "pg"}, raising=False)
        grants = {
            (t["id"], c["column_name"]): list(c["visible_to"]) for t in tables for c in t["columns"]
        }
        chains, parents = role_chains(roles), parent_map(roles)
        flat = flatten_role_dicts(
            domain_tree.flatten_role_domains(with_own_domains(roles), PARENT_DOMAINS)
        )
        expand_column_grants(tables, chains)
        expand_write_grants(tables, parents)
        masked = [(ORDERS, column, list(m), TYPES[column]) for column, m in (masks or {}).items()]
        for rid, chain in chains.items():
            runtime.masking_rules.update(reader_masks(masked, rid, chain))
        monkeypatch.setattr(state, "masked_columns", masked, raising=False)
        monkeypatch.setattr(state, "role_chains", chains, raising=False)
        monkeypatch.setattr(state, "tables", tables, raising=False)
        monkeypatch.setattr(state, "relationships", [], raising=False)
        _build_and_register_schemas(
            roles=flat,
            tables=tables,
            relationships=[],
            col_types_converted={
                t["id"]: [
                    ColumnMetadata(
                        column_name=c["column_name"], data_type=c["data_type"], is_nullable=False
                    )
                    for c in t["columns"]
                ]
                for t in tables
            },
            naming_rules=[],
            domains=[{"id": d} for d in PARENT_DOMAINS],
            domain_prefix=False,
            kafka_physical={},
            tracked_functions=[],
            tracked_webhooks=[],
            gql_object_cols={},
            rls_rules=resolve_rules_by_right(
                list(rules), tables, parents, [], chains, [], PARENT_DOMAINS
            ),
            metrics=[],
            withdrawn_tables=[],
            withdrawn_relationships=[],
        )
        return Built(
            state,
            effective_access.Model(
                roles=roles,
                grants=grants,
                domain_parents=PARENT_DOMAINS,
                sources=sources or {},
                tables=registered or {},
            ),
        )

    return _build


class _Routed(Exception):
    pass


def _resolve(role: str) -> None:
    """Resolve the set ``role`` spells as a request acting as it does: explaining it does not."""
    import provisa.api.app as appmod
    from provisa.security.meta_role import META_PREFIX, ensure_meta_role, is_meta_role_id

    state = appmod.state
    if is_meta_role_id(role):
        named = role.removeprefix(META_PREFIX).split("+")
        members = [n for n in named if n in state.roles]
        derived = tuple(n for n in named if n not in state.roles)
        assert ensure_meta_role(state, members, derived) == role


async def _governed(role: str, session: dict[str, str], sql: str) -> exp.Expr:
    """The governed statement the pipeline hands to routing for a request acting as ``role``."""
    from provisa.pgwire import _pipeline

    _resolve(role)
    seen: list[str] = []

    async def _route(*args: Any, **kwargs: Any) -> None:
        seen.append(str(kwargs.get("governed_sql") or args[0]))
        raise _Routed

    with (
        patch.object(_pipeline, "_optimize_and_route", new=AsyncMock(side_effect=_route)),
        session_vars_scope(principal_session_vars(None, session, role)),
        pytest.raises(_Routed),
    ):
        await _pipeline._govern_and_route(sql, role)
    return sqlglot.parse_one(seen[0], read="postgres")


def _plain(tree: exp.Expr) -> str:
    """``tree`` with no qualifier on its columns, no quoting and no parentheses round the whole."""
    tree = tree.copy()
    for column in tree.find_all(exp.Column):
        column.set("table", None)
    for identifier in tree.find_all(exp.Identifier):
        identifier.set("quoted", False)
    return tree.unnest().sql(dialect="postgres").lower()


def _text(text: str) -> str:
    return _plain(sqlglot.parse_one(text, read="postgres"))


def _relation(governed: exp.Expr) -> exp.Select:
    """The governed relation of the one table: the SELECT that reads the table itself."""
    [table] = list(governed.find_all(exp.Table))
    assert table.alias == SOURCE_NAME
    select = table.find_ancestor(exp.Select)
    assert select is not None
    return select


def _read_columns(table: dict) -> dict[str, dict | None]:
    return {c["name"]: c["mask"] for c in table["columns"] if c["read"]}


def _finance(build, **over: Any) -> Built:
    return build(
        [_role("analyst", **over)],
        [
            _table(
                ORDERS,
                "finance",
                "orders",
                {"id": ["analyst"], "region": ["analyst"], "card": ["analyst"], "note": []},
            ),
            _table(PEOPLE, "hr", "people", {"id": ["analyst"]}),
        ],
        [
            _rule("analyst", SESSION_RULE, table_id=ORDERS),
            _rule("analyst", "id > 100", domain_id="group"),
        ],
        {"card": [{"to": ["analyst"], "mask": CARD_MASK}]},
    )


async def test_columns_masks_and_the_row_predicate_are_the_governed_statement_s(build):
    built = _finance(build)
    session = {"sales_region": "eu"}
    [table] = built.explain(["analyst"], session)["tables"]
    relation = _relation(await _governed("analyst", session, 'SELECT * FROM "finance"."orders"'))

    applied = {p.alias: p.unalias() for p in relation.expressions}
    explained = _read_columns(table)
    assert set(explained) == set(applied) == {"id", "region", "card"}
    for name, mask in explained.items():
        assert _plain(applied[name]) == _text(mask["expression"] if mask else name)
    assert explained["card"] is not None and explained["card"]["type"] == "regex"

    assert _text(table["row_rule"]["bound"]) == _plain(relation.args["where"].this)
    # The parent domain's filter is ANDed onto the table's own rule, and the value is bound.
    assert "'eu'" in table["row_rule"]["bound"] and "100" in table["row_rule"]["bound"]
    assert "current_setting('provisa.sales_region')" in table["row_rule"]["written"].lower()


async def test_a_value_the_request_does_not_carry_is_bound_as_the_statement_binds_it(build):
    built = _finance(build)
    explained = built.explain(["analyst"])
    relation = _relation(await _governed("analyst", {}, 'SELECT * FROM "finance"."orders"'))
    assert _text(explained["tables"][0]["row_rule"]["bound"]) == _plain(relation.args["where"].this)
    assert explained["session"] == {"sales_region": None}


async def test_a_set_reads_each_column_as_the_role_that_admits_the_row(build):
    """REQ-1620: east reads card masked on its rows and west reads it as it is on its own."""
    built = build(
        # Beside them, a role with no data surface and one that does not reach the table: neither
        # is a reader of it.
        [
            _role("east"),
            _role("aside", domain_access=["hr"]),
            _role("empty", capabilities=[]),
            _role("west"),
        ],
        [
            _table(
                ORDERS,
                "finance",
                "orders",
                {"id": ["east", "west"], "region": ["east", "west"], "card": ["east", "west"]},
            )
        ],
        [
            _rule("east", "region = 'east'", table_id=ORDERS),
            _rule("west", "region = 'west'", table_id=ORDERS),
        ],
        # REQ-2059: the first entry a reader's chain holds applies; west's is no mask.
        {"card": [{"to": ["west"], "mask": None}, {"to": ["east"], "mask": CARD_MASK}]},
    )
    explained = built.explain(["east", "aside", "empty", "west"])
    [table] = explained["tables"]
    acting = explained["acting"]
    governed = await _governed(acting, {}, 'SELECT * FROM "finance"."orders"')
    scan = _relation_of_members(governed)
    assert _text(table["row_rule"]["bound"]) == _plain(scan.args["where"].this)

    card = next(c for c in table["columns"] if c["name"] == "card")
    assert card["read"] and card["mask"] is None  # not one mask for every row
    by_role = {r["role"]: r for r in card["by_role"]}
    assert set(by_role) == {"east", "west"}
    assert by_role["west"]["mask"] is None
    assert by_role["east"]["mask"]["type"] == "regex"
    flags = {p.alias: _plain(p.unalias()) for p in scan.expressions if p.alias.startswith("__m_")}
    assert set(flags.values()) == {_text(r["rows"]["bound"]) for r in by_role.values()}
    [case] = list(governed.find_all(exp.Case))
    masked = by_role["east"]["mask"]["expression"].replace('"card"', '"__real_card"')
    assert _text(masked) in {_plain(when.args["true"]) for when in case.args["ifs"]}
    # Neither role's reads are every row's, so the difference is not lost in the other columns.
    assert next(c for c in table["columns"] if c["name"] == "id")["by_role"] is None


def _relation_of_members(governed: exp.Expr) -> exp.Select:
    [table] = list(governed.find_all(exp.Table))
    select = table.find_ancestor(exp.Select)
    assert select is not None
    return select


async def test_an_update_s_rows_are_the_governed_write_s(build):
    built = build(
        [_role("editor", capabilities=["usage", "write"])],
        [
            _table(
                ORDERS,
                "finance",
                "orders",
                {"id": ["editor"], "region": ["editor"], "note": ["editor"]},
                write_grants=[
                    {
                        "role": "editor",
                        "operation": "update",
                        "columns": ["note"],
                        "rows": "id < 500",
                        "check": None,
                        "presets": [],
                    }
                ],
            )
        ],
        [
            _rule("editor", SESSION_RULE, table_id=ORDERS),
            _rule("editor", "id <> 7", table_id=ORDERS, rights="U"),
        ],
    )
    session = {"sales_region": "eu"}
    [table] = built.explain(["editor"], session)["tables"]
    [write] = table["writes"]
    assert (write["operation"], write["admitted"], write["refused"]) == ("update", True, None)
    [note] = write["columns"]
    governed = await _governed(
        "editor", session, """UPDATE "finance"."orders" SET note = 'x' WHERE id = 1"""
    )
    where = governed.args["where"].this
    for part in sqlglot.parse_one(note["rows"]["bound"], read="postgres").flatten():
        assert _plain(part) in _plain(where), (part.sql(), where.sql())
    for value in ("500", "7", "'eu'"):
        assert value in note["rows"]["bound"]


async def test_a_write_grant_without_the_write_right_is_not_admitted(build):
    built = build(
        [_role("reader")],
        [
            _table(
                ORDERS,
                "finance",
                "orders",
                {"id": ["reader"], "note": ["reader"]},
                write_grants=[
                    {
                        "role": "reader",
                        "operation": "delete",
                        "columns": [],
                        "rows": None,
                        "check": None,
                        "presets": [],
                    }
                ],
            )
        ],
    )
    [write] = built.explain(["reader"])["tables"][0]["writes"]
    assert write["admitted"] is False
    assert "'write' right" in write["refused"]


def test_each_capability_grant_and_reach_names_where_it_comes_from(build):
    built = build(
        [_role("base"), _role("child", parents=["base"], capabilities=["usage"])],
        [_table(ORDERS, "finance", "orders", {"id": ["base"], "note": []})],
    )
    explained = built.explain(["child"])
    assert explained["capabilities"] == [{"right": "usage", "from": ["base"]}]
    [table] = explained["tables"]
    columns = {c["name"]: c for c in table["columns"]}
    assert (columns["id"]["granted_by"], columns["id"]["via"]) == ("base", ["child", "base"])
    # A column the set is not granted is answered as unread, not left out.
    assert columns["note"]["read"] is False
    # finance is reached through the domain above it, which the role lists.
    assert table["reach"] == [{"role": "child", "listed": "group", "capability": None}]


def test_a_table_the_set_does_not_reach_says_so(build):
    [table] = _finance(build).explain(["analyst"], tables=(PEOPLE,))["tables"]
    assert (table["reads"], table["reason"]) == (False, "domain_not_reached")
    assert table["reach"] == [] and table["row_rule"] is None


def test_a_role_with_no_data_surface_reads_nothing(build):
    built = build(
        [_role("empty", capabilities=[]), _role("analyst")],
        [_table(ORDERS, "finance", "orders", {"id": ["analyst"]})],
    )
    explained = built.explain(["empty"])
    assert explained["acting"] is None
    [table] = explained["tables"]
    assert (table["reads"], table["reason"]) == (False, "no_data_role")


def test_the_viewer_s_own_values_and_entitlements_take_no_part(build):
    from provisa.entitlements import runtime

    built = _finance(build)
    asked = built.explain(["analyst"], {"sales_region": "eu"})
    viewer = runtime.EntitlementRequest("viewer", {"analyst": {"tables": ()}}, "h")  # pyright: ignore[reportArgumentType]
    with (
        session_vars_scope({"sales_region": "viewer-region", "user_id": "viewer"}),
        runtime.bound_request_scope(viewer),
    ):
        assert built.explain(["analyst"], {"sales_region": "eu"}) == asked
        assert built.explain(["analyst"])["session"] == {"sales_region": None}


def test_without_the_governance_right_no_grant_mask_or_rule_is_named(build):
    explained = _finance(build).explain(["analyst"], {"sales_region": "eu"}, governance=False)
    [table] = explained["tables"]
    assert explained["governance"] is False and explained["session"] is None
    assert table["row_rule"] is None and table["residency"]["grants"] is None
    assert all(
        c["mask"] is None and c["granted_by"] is None and c["via"] == [] for c in table["columns"]
    )
    assert {c["name"] for c in table["columns"] if c["read"]} == {"id", "region", "card"}


def test_only_the_columns_the_viewer_may_read_are_listed(build):
    built = _finance(build)
    [table] = built.explain(["analyst"], readable=lambda _t, c: c == "id")["tables"]
    assert [c["name"] for c in table["columns"]] == ["id"]
    assert built.explain(["analyst"], readable=lambda _t, _c: False)["tables"] == []


def test_a_secret_constant_is_shown_as_its_reference(build, monkeypatch):
    monkeypatch.setenv("P2211_REGION", "resolved-value")
    built = _finance(build, session_vars={"sales_region": "${env:P2211_REGION}"})
    explained = built.explain(["analyst"])
    assert explained["session"] == {"sales_region": "${env:P2211_REGION}"}
    assert "resolved-value" not in str(explained)


# --- residency ------------------------------------------------------------------------------------


def _source(**over: Any) -> Any:
    from provisa.core.models import Source

    return Source.settings_view("pg", over.pop("type", "postgresql"), {})


def _homed(region: str | None, **over: Any) -> Any:
    return SimpleNamespace(
        id=ORDERS,
        source_id="pg",
        schema_name="public",
        table_name="orders",
        region=region,
        row_materialize=False,
        columns=[],
        cache_ttl=300,
        change_signal=None,
        freshness_gate=None,
        landing_filter=None,
        load_protected=None,
        replicate=None,
        **over,
    )


def _regional(build, monkeypatch, region_launch, home: str | None) -> Built:
    region_launch(EU_US, requested="us")
    built = build(
        [_role("analyst", capabilities=["usage", "data_residency"], residency_values=["eu"])],
        [_table(ORDERS, "finance", "orders", {"id": ["analyst"], "region": ["analyst"]})],
        [_rule("analyst", "region = current_setting('provisa.region')", table_id=ORDERS)],
        registered={ORDERS: _homed(home)},
        sources={"pg": _source()},
    )
    monkeypatch.setattr(
        built.state._active_runtime(),
        "foreign_regions",
        {"eu": SimpleNamespace(engine_kind="duckdb")},
    )
    return built


def test_the_region_a_rule_reads_is_the_one_asked_about(build, monkeypatch, region_launch):
    """REQ-1922: a rule's provisa.region is the answering region, whatever the request carries."""
    built = _regional(build, monkeypatch, region_launch, None)
    for region, bound in ((None, "'us'"), ("eu", "'eu'"), ("us", "'us'")):
        explained = built.explain(["analyst"], {"region": "elsewhere"}, region)
        assert bound in explained["tables"][0]["row_rule"]["bound"]
        assert explained["region"] == bound.strip("'")


@pytest.mark.parametrize(
    ("home", "how", "readable", "decided_by"),
    [
        (None, None, True, "no_home"),
        ("us", None, True, "at_home"),
        ("eu", "keyed", False, "keyed"),
        ("eu", "replica", True, "replica"),
    ],
)
def test_residency_is_decided_as_a_read_is(
    build, monkeypatch, region_launch, home, how, readable, decided_by
):
    built = _regional(build, monkeypatch, region_launch, home)
    monkeypatch.setattr("provisa.federation.replica_routing.read_from_home", lambda *_a: how)
    [table] = built.explain(["analyst"], region="us")["tables"]
    assert table["residency"] == {
        "readable": readable,
        "decided_by": decided_by,
        "home": home,
        "grants": ["analyst"] if home == "eu" else [],
    }


async def test_the_role_set_region_and_values_are_answered_together(
    build, monkeypatch, region_launch
):
    """The requirement's scenario: a role set, the value its rule reads, a table homed in eu with
    a residency grant for eu, read from us."""
    region_launch(EU_US, requested="us")
    built = build(
        [
            _role("analyst"),
            _role(
                "steward",
                domain_access=["hr"],
                capabilities=["usage", "data_residency"],
                residency_values=["eu"],
            ),
        ],
        [
            _table(
                ORDERS,
                "finance",
                "orders",
                {"id": ["analyst"], "region": ["analyst"], "card": ["analyst"]},
            ),
            _table(PEOPLE, "hr", "people", {"id": ["steward"]}),
        ],
        [
            _rule("analyst", SESSION_RULE, table_id=ORDERS),
            _rule("analyst", "id > 100", domain_id="group"),
        ],
        {"card": [{"to": ["analyst"], "mask": CARD_MASK}]},
        registered={ORDERS: _homed("eu")},
        sources={"pg": _source()},
    )
    monkeypatch.setattr(
        built.state._active_runtime(),
        "foreign_regions",
        {"eu": SimpleNamespace(engine_kind="snowflake")},
    )
    session = {"sales_region": "eu"}
    explained = built.explain(["analyst", "steward"], session, "us")
    [table] = explained["tables"]
    relation = _relation(
        await _governed(explained["acting"], session, 'SELECT * FROM "finance"."orders"')
    )
    assert _text(table["row_rule"]["bound"]) == _plain(relation.args["where"].this)
    assert "'eu'" in table["row_rule"]["bound"] and "100" in table["row_rule"]["bound"]
    applied = {p.alias: _plain(p.unalias()) for p in relation.expressions}
    for name, mask in _read_columns(table).items():
        assert applied[name] == _text(mask["expression"] if mask else name)
    # Snowflake keeps a replica of a PostgreSQL table, and us reads it there.
    assert table["residency"] == {
        "readable": True,
        "decided_by": "replica",
        "home": "eu",
        "grants": ["steward"],
    }


@pytest.mark.parametrize(("reader", "readable"), [("duckdb", True), ("snowflake", False)])
def test_another_region_s_read_of_a_table_kept_here_is_judged_by_its_engine(
    build, monkeypatch, region_launch, reader, readable
):
    """us (this node, DuckDB) reads PostgreSQL in place and keeps no replica of the table, so eu
    reads it only where eu's own engine reads the source in place."""
    built = _regional(build, monkeypatch, region_launch, "us")
    runtime = built.state._active_runtime()
    monkeypatch.setattr(runtime, "foreign_regions", {"eu": SimpleNamespace(engine_kind=reader)})
    monkeypatch.setattr(runtime, "federation_engine", SimpleNamespace(selected_key="duckdb"))
    [table] = built.explain(["analyst"], region="eu")["tables"]
    residency = table["residency"]
    assert (residency["decided_by"], residency["readable"]) == ("in_place", readable)


def test_a_table_its_home_keeps_by_key_is_the_one_a_read_is_refused(monkeypatch):
    from provisa.federation import replica_routing

    region = SimpleNamespace(engine_kind="duckdb")
    asked: list[str] = []
    monkeypatch.setattr(
        replica_routing, "home_keeps_by_key", lambda *_a: asked.append("key") or True
    )
    assert replica_routing.read_from_home(_source(), _homed("eu"), region) == "keyed"
    monkeypatch.setattr(replica_routing, "home_keeps_by_key", lambda *_a: False)
    monkeypatch.setattr(replica_routing, "home_keeps_replica", lambda *_a: True)
    assert replica_routing.read_from_home(_source(), _homed("eu"), region) == "replica"
    monkeypatch.setattr(replica_routing, "home_keeps_replica", lambda *_a: False)
    assert replica_routing.read_from_home(_source(), _homed("eu"), region) == "in_place"
    assert asked == ["key"]


def test_a_platform_with_no_regions_has_no_residency_to_decide(build):
    built = _finance(build)
    [table] = built.explain(["analyst"])["tables"]
    assert table["residency"]["decided_by"] == "not_regional"
    with pytest.raises(effective_access.RegionNotServed):
        built.explain(["analyst"], region="eu")


def test_a_region_the_organisation_is_not_served_in_is_refused(build, monkeypatch, region_launch):
    built = _regional(build, monkeypatch, region_launch, None)
    with pytest.raises(effective_access.RegionNotServed, match="'apac'") as refused:
        built.explain(["analyst"], region="apac")
    assert "'eu'" not in str(refused.value) and "eu, us" not in str(refused.value)


# --- POST /admin/security/effective-access --------------------------------------------------------


class _Rows:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def fetchall(self) -> list[Any]:
        return [SimpleNamespace(**r, _mapping=r) for r in self._rows]


@pytest.fixture
def endpoint(build, monkeypatch):
    from provisa.api.admin import roles_router, security_router

    built = _finance(build)

    class _Conn:
        async def execute_core(self, statement: Any) -> _Rows:
            if "table_columns" in str(statement):
                return _Rows(
                    [
                        {"table_id": t, "column_name": c, "visible_to": v}
                        for (t, c), v in built.stored.grants.items()
                    ]
                )
            return _Rows(built.stored.roles)

        async def __aenter__(self) -> _Conn:
            return self

        async def __aexit__(self, *_exc: Any) -> bool:
            return False

    async def _none(*_a: Any, **_k: Any) -> list[Any]:
        return []

    async def _domains(*_a: Any, **_k: Any) -> list[dict]:
        return [{"id": d, "parent_domain_id": p} for d, p in PARENT_DOMAINS.items()]

    monkeypatch.setattr(roles_router, "_pool", lambda _r: SimpleNamespace(acquire=_Conn))
    monkeypatch.setattr("provisa.core.repositories.domain.list_all", _domains)
    monkeypatch.setattr("provisa.federation.registry_view.registered_sources", _none)
    monkeypatch.setattr("provisa.federation.registry_view.registered_tables", _none)
    monkeypatch.setattr(
        security_router, "role_definitions_visible", lambda *_a: lambda r: r == "analyst"
    )
    monkeypatch.setattr(
        "provisa.api.admin.catalog_scope.catalog_scope",
        lambda _info: SimpleNamespace(
            whole=False, served={ORDERS: {"id", "card"}}, governance=True
        ),
    )

    async def _ask(**body: Any) -> dict:
        request = SimpleNamespace(state=SimpleNamespace(active_org_id="acme", identity=None))
        return await security_router.explain_effective_access(
            request,  # pyright: ignore[reportArgumentType]
            security_router.EffectiveAccessBody(**body),
        )

    return _ask


async def test_the_endpoint_answers_on_the_columns_the_caller_reads(endpoint):
    explained = await endpoint(roles=["analyst"], session={"Sales-Region": "eu"}, tables=[ORDERS])
    [table] = explained["tables"]
    assert [c["name"] for c in table["columns"]] == ["id", "card"]
    assert "'eu'" in table["row_rule"]["bound"]


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"roles": ["ghost"], "tables": [ORDERS]}, "roles.not_found"),
        ({"roles": ["analyst"], "tables": [PEOPLE]}, "schema.table_not_found"),
        ({"roles": ["analyst"], "tables": [404]}, "schema.table_not_found"),
        ({"roles": ["analyst"], "tables": [ORDERS], "region": "eu"}, "regions.refused"),
    ],
)
async def test_the_endpoint_refuses_what_the_caller_may_not_ask_about(endpoint, body, code):
    from provisa.api.errors import ApiError

    with pytest.raises(ApiError) as refused:
        await endpoint(**body)
    assert refused.value.code == code
