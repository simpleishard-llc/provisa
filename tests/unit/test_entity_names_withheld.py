# Copyright (c) 2026 Kenneth Stott
# Canary: 0c0f7f1e-7a0a-4b1d-9f0e-5a3b1a6d2c47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-23, WHAT A READER WHO MAY NOT READ A SOURCE SEES OF A RECORD): a hub
row whose name came from a source the reader does not read is served without its name fields, and
is not withheld; a stored view that folds hub rows together answers a role reading every source.

``crm.customers`` and ``billing.accounts`` name entity ``party``. Each read is the governed SQL run
on DuckDB."""

# Requirements: REQ-2281, REQ-1620, REQ-2131

from __future__ import annotations

from types import SimpleNamespace

import duckdb
import pytest
import sqlglot

from provisa.compiler.rls import build_rls_context
from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.stage2 import GovernanceContext, _joined_as_read, build_governance_context
from provisa.entities.governance import (
    NAME_FIELDS,
    carrying_held_masks,
    held_inputs,
    held_whole,
    names_shown,
    with_held_masks,
    with_held_rules,
)
from provisa.entities.served import HUB, VALUES
from provisa.security.masking import MaskingRule, MaskType, columns_masked_for
from provisa.security.meta_role import ensure_meta_role
from tests.role_state import RoleState
from tests.sql_text import apply_governance, statement_tree

_CUSTOMERS, _ACCOUNTS, _HUB, _VALUES, _ORDERS, _VIEW = 1, 2, 11, 12, 3, 4
_IDS = {(HUB, "party"): _HUB, (VALUES, "party"): _VALUES}
_READS = {
    "whole": ("customers", "accounts"),
    "crm": ("customers",),
    "crm_too": ("customers",),
    "billing": ("accounts",),
    "none": (),
    "ruled": ("customers",),
}
_HUB_COLUMNS = ("hub_key", *NAME_FIELDS, "retired")
_HUB_ROWS = [
    ("h1", "Acme", "customers.name", "canonical", "acme", False),
    ("h2", "Zenith", "accounts.name", "survivorship:latest", "zenith", False),
    ("h3", None, None, "no_name", None, True),
]
#: Each hub row a role reading customers alone is given: every one, one of them nameless.
_CRM_ROWS = [
    ("h1", "Acme", "customers.name", "canonical", "acme", False),
    ("h2", None, None, None, None, False),
    ("h3", None, None, None, None, True),
]


@pytest.fixture(autouse=True)
def _no_surface_build(monkeypatch):
    def _register(state, role, rls):
        state.rls_contexts[role["id"]] = rls

    monkeypatch.setattr("provisa.api.app_loaders.register_role_surface", _register)


def _role(rid: str) -> dict:
    return {
        "id": rid,
        "description": "Test role.",
        "capabilities": [],
        "domain_access": ["*"],
        "own_domain_access": ["*"],
        "max_rows": None,
        "rate_limit": None,
        "session_vars": {},
    }


def _table(tid: int, domain: str, name: str, columns: tuple[str, ...], readers=tuple(_READS)):
    return {
        "id": tid,
        "source_id": "pg",
        "domain_id": domain,
        "schema_name": domain,
        "table_name": name,
        "columns": [
            {"column_name": c, "visible_to": list(readers), "data_type": "varchar"} for c in columns
        ],
        "computed_columns": [],
    }


def _tables() -> list[dict]:
    def readers(name: str) -> list[str]:
        return [r for r, read in _READS.items() if name in read]

    return [
        _table(_CUSTOMERS, "crm", "customers", ("name",), readers("customers")),
        _table(_ACCOUNTS, "billing", "accounts", ("name",), readers("accounts")),
        _table(_ORDERS, "sales", "orders", ("id", "party_key", "buyer")),
        _table(_HUB, "entities", "party", _HUB_COLUMNS),
        _table(_VALUES, "entities", "party_values", ("hub_key", "role", "value", "source_ref")),
        _table(_VIEW, "sales", "parties", ("key", "name", "orders")),
    ]


def _state(masks: dict | None = None) -> RoleState:
    """The roles' rules and masks as a schema build derives them."""
    tables, roles = _tables(), [_role(r) for r in _READS]
    declared = [
        {"entity": "party", "table_id": tid, "domain_id": d, "table_name": t,
         "column_name": "name", "role": "name", "lookup": None}
        for tid, d, t in ((_CUSTOMERS, "crm", "customers"), (_ACCOUNTS, "billing", "accounts"))
    ]  # fmt: skip
    entity = {"name": "party", "alias_lists": [], "value_sources": []}
    inputs = held_inputs([entity], declared, _IDS, tables, {})
    own = [
        {"role_id": "ruled", "table_id": _HUB, "domain_id": None, "right": "R",
         "filter_expr": sqlglot.parse_one("retired = 'false'", read="postgres")},
    ]  # fmt: skip
    given = masks or {}
    rules = with_held_rules(own, tables, inputs, roles, given)
    return RoleState(
        roles={r["id"]: r for r in roles},
        rls_contexts={r: build_rls_context(rules, r) for r in _READS},
        contexts={
            r: SimpleNamespace(
                tables={t["table_name"]: SimpleNamespace(table_id=t["id"]) for t in tables}
            )
            for r in _READS
        },
        masking_rules=with_held_masks(own, tables, inputs, roles, given),
        masked_columns=[],
        entity_link_inputs=[],
        entity_held_inputs=inputs,
        entity_held_whole=held_whole(own, tables, inputs, roles, given),
        tracked_functions={},
        tracked_webhooks={},
        meta_roles={},
        meta_resolved_at={},
        role_build_inputs={
            "role_chains": {r: [r] for r in _READS},
            "tables": tables,
            "withdrawn_tables": [],
            "metrics": [],
            "functions": [],
            "webhooks": [],
            "rls_rules": rules,
        },
    )


def _gov(state: RoleState, role_id: str) -> GovernanceContext:
    return build_governance_context(
        role_id,
        state.rls_contexts[role_id],
        state.masking_rules,
        CompilationContext(),
        state.role_build_inputs["tables"],
        state.roles[role_id],
    )


def _database() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    for schema in ("entities", "sales"):
        con.execute(f"CREATE SCHEMA {schema}")
    con.execute(f"CREATE TABLE entities.party ({', '.join(f'{c} VARCHAR' for c in _HUB_COLUMNS)})")
    con.executemany(
        "INSERT INTO entities.party VALUES (?, ?, ?, ?, ?, ?)",
        [(*r[:-1], str(r[-1]).lower()) for r in _HUB_ROWS],
    )
    con.execute("CREATE TABLE sales.orders (id VARCHAR, party_key VARCHAR, buyer VARCHAR)")
    con.execute(
        "INSERT INTO sales.orders VALUES ('1', 'h1', 'acme'), ('2', 'h2', 'zenith'), "
        "('3', 'h2', 'zenith')"
    )
    return con


def _read(state: RoleState, role_id: str, sql: str, gov: GovernanceContext | None = None) -> list:
    governed = apply_governance(sql, gov or _gov(state, role_id))
    sql = sqlglot.transpile(governed, read="postgres", write="duckdb")[0]
    return sorted(_database().execute(sql).fetchall(), key=str)


def _rows(state: RoleState, role_id: str) -> list[tuple]:
    return [
        (*r[:-1], r[-1] == "true") for r in _read(state, role_id, "SELECT * FROM entities.party")
    ]


# -- one role --------------------------------------------------------------------------------------


def test_a_row_named_by_a_source_not_read_is_served_without_its_name():
    state = _state()
    assert _rows(state, "whole") == _HUB_ROWS
    assert _rows(state, "crm") == _CRM_ROWS
    assert _rows(state, "none") == [(k, None, None, None, None, r) for k, *_, r in _HUB_ROWS]


def test_a_rule_of_the_roles_own_on_the_hub_still_withholds_rows():
    assert _rows(_state(), "ruled") == _CRM_ROWS[:2]


def test_joins_and_counts_reach_every_row():
    state = _state()
    joined = (
        "SELECT h.hub_key, h.display_name, count(o.id) FROM entities.party h "
        "JOIN sales.orders o ON o.party_key = h.hub_key GROUP BY h.hub_key, h.display_name"
    )
    assert _read(state, "crm", joined) == [("h1", "Acme", 1), ("h2", None, 2)]
    assert _read(state, "none", "SELECT count(*) FROM entities.party") == [(3,)]
    assert _read(state, "none", "SELECT count(display_name) FROM entities.party") == [(0,)]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT hub_key FROM entities.party WHERE display_name = 'Zenith'",
        "SELECT hub_key FROM entities.party WHERE norm_name LIKE 'z%'",
        "SELECT hub_key FROM entities.party WHERE display_source = 'accounts.name'",
        "SELECT hub_key FROM entities.party GROUP BY hub_key HAVING max(display_name) = 'Zenith'",
        "SELECT p.hub_key FROM (SELECT * FROM entities.party) p WHERE p.norm_name = 'zenith'",
        "SELECT h.hub_key FROM entities.party h JOIN sales.orders o ON o.buyer = h.norm_name "
        "WHERE o.id = '2'",
    ],
)
def test_a_condition_reads_the_name_the_role_is_shown(sql):
    state = _state()
    assert _read(state, "crm", sql) == []
    assert _read(state, "whole", sql) == [("h2",)]


def test_an_order_reads_the_name_the_role_is_shown():
    state = _state()
    last = "SELECT hub_key FROM entities.party ORDER BY display_name DESC NULLS LAST LIMIT 1"
    assert (_read(state, "crm", last), _read(state, "whole", last)) == ([("h1",)], [("h2",)])


def test_a_condition_on_a_name_is_admitted_by_the_validator():
    from provisa.compiler.sql_validator import _check_masked_in_predicate

    state = _state({(_HUB, "crm"): {"norm_name": (_STARS, "varchar")}})
    gov = _gov(state, "crm")

    def refused(column: str) -> list[str]:
        tree = statement_tree(f"SELECT hub_key FROM entities.party WHERE {column} = 'x'")
        return [v.code for v in _check_masked_in_predicate(tree, gov)]

    # One the role's own mask reads another way is refused, as any masked column is.
    assert (refused("display_name"), refused("norm_name")) == ([], ["V005"])


def test_a_relationship_on_a_name_relates_rows_by_the_name_shown():
    on_name = {(_ORDERS, _HUB, "buyer", "norm_name"), (_HUB, _ORDERS, "norm_name", "buyer")}
    on_key = {(_ORDERS, _HUB, "party_key", "hub_key"), (_HUB, _ORDERS, "hub_key", "party_key")}
    joined = (
        "SELECT o.id FROM sales.orders o JOIN entities.party h ON o.buyer = h.norm_name "
        "WHERE h.retired = 'false'"
    )
    state = _state()
    for role, rows in (("crm", [("1",)]), ("whole", [("1",), ("2",), ("3",)])):
        gov = _gov(state, role)
        gov.join_keys = on_name | on_key
        _joined_as_read(gov)
        assert _read(state, role, joined, gov) == rows
        assert on_key <= gov.join_keys


_STARS = MaskingRule(mask_type=MaskType.constant, value="***")


def test_a_mask_of_the_roles_own_applies_to_the_names_it_is_shown():
    state = _state({(_HUB, "crm"): {"display_name": (_STARS, "varchar")}})
    names = _read(state, "crm", "SELECT hub_key, display_name FROM entities.party")
    assert names == [("h1", "***"), ("h2", None), ("h3", None)]


def test_a_faked_name_reads_its_fake():
    fake = MaskingRule(mask_type=MaskType.fake, fake="name()")
    state = _state({(_HUB, "crm"): {"display_name": (fake, "varchar")}})
    held = state.masking_rules[(_HUB, "crm")]
    assert held["display_name"][0] is fake and held["norm_name"][0].only_from is not None


def test_masks_loaded_again_for_a_copy_still_withhold_names():
    model = _state().masking_rules
    fake = (MaskingRule(mask_type=MaskType.fake, fake="name()"), "varchar")
    loaded = {(_HUB, "crm"): {"display_name": fake}, (_CUSTOMERS, "crm"): {"name": fake}}
    copied = carrying_held_masks(loaded, model)
    assert copied[(_HUB, "crm")]["display_name"] == fake
    assert copied[(_HUB, "crm")]["norm_name"] == model[(_HUB, "crm")]["norm_name"]
    assert copied[(_HUB, "none")] == model[(_HUB, "none")]
    assert copied[(_CUSTOMERS, "crm")] == {"name": fake}


# -- a person acting as several roles ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("members", "rows"),
    [
        (["crm", "crm_too"], _CRM_ROWS),
        (["crm", "none"], _CRM_ROWS),
        # Each reads one of the sources, and both every row: together, every name.
        (["crm", "billing"], [*_HUB_ROWS[:2], ("h3", None, None, None, None, True)]),
        (["crm", "whole"], [*_HUB_ROWS[:2], ("h3", None, None, None, None, True)]),
        # ``ruled`` reads the rows in force alone, and customers' names of them.
        (
            ["ruled", "billing"],
            [*_HUB_ROWS[:2], ("h3", None, None, None, None, True)],
        ),
        (["ruled", "none"], _CRM_ROWS),
    ],
)
def test_members_are_shown_the_names_of_the_sources_they_read(members, rows):
    state = _state()
    assert _rows(state, ensure_meta_role(state, members)) == rows


def test_a_name_is_shown_only_on_the_rows_its_member_admits():
    state = _state()
    state.rls_contexts["ruled"].rules[_HUB] = sqlglot.parse_one("hub_key <> 'h1'", read="postgres")
    rows = _rows(state, ensure_meta_role(state, ["ruled", "none"]))
    assert rows[0] == ("h1", None, None, None, None, False)


def test_a_meta_roles_catalog_and_corrections_know_the_names_withheld():
    state = _state()
    meta = ensure_meta_role(state, ["crm", "none"])
    masked = {c for t, c in columns_masked_for(state.masking_rules, meta) if t == _HUB}
    assert masked == set(NAME_FIELDS)
    assert not names_shown(state, meta, _gov(state, meta), _HUB, ("display_name",))
    assert names_shown(state, "whole", _gov(state, "whole"), _HUB, ("display_name",))


# -- a stored view over the hub ----------------------------------------------------------------------

_NAMED = "SELECT p.hub_key AS key, p.display_name AS name FROM entities.party AS p"
_FOLDED = (
    "SELECT max(p.hub_key) AS key, max(p.display_name) AS name, count(*) AS orders "
    "FROM entities.party AS p GROUP BY p.retired"
)
_COMMANDED = "SELECT r.key FROM rank_parties('entities.party') AS r"
_COMMAND = {
    "name": "rank_parties",
    "impl_kind": "code_command",
    "kind": "query",
    "arguments": [{"name": "parties", "arg_kind": "table_ref"}],
    "output_columns": [{"name": "key", "type": "varchar"}],
}


def _stored(state: RoleState, role_id: str, definition: str, *, history: bool = False) -> list:
    """The view's stored rows, as a build under the model's rules keeps them, as ``role_id`` reads
    them."""
    from provisa.mv import transform_view_rules as rules

    state.relationships = []
    state.column_transforms = {}
    gov = _gov(state, role_id)
    gov.table_map = {
        "entities.party": _HUB,
        "sales.orders": _ORDERS,
        "sales.parties": _VIEW,
    }
    kept = [] if history else rules.kept_inputs(definition, gov.table_map, rules.roles_rules(state))
    con = _database()
    if "rank_parties" in definition:
        built = "SELECT hub_key AS key FROM entities.party"
    else:
        built = rules.with_rule_inputs(definition, kept, lambda _table_id, column: column)
    con.execute(
        "CREATE TABLE sales.parties AS "
        + sqlglot.transpile(built, read="postgres", write="duckdb")[0]
    )
    outputs = [r[0] for r in con.execute("DESCRIBE sales.parties").fetchall()]
    gov.all_columns[_VIEW] = [
        (c, "varchar") for c in outputs if not c.startswith(rules.RULE_INPUT_PREFIX)
    ]
    read = rules.reader_rows(
        "parties",
        _VIEW,
        sqlglot.parse_one("SELECT * FROM sales.parties", read="postgres").args["from_"].this,
        definition,
        gov,
        state,
        {},
        {"rank_parties": _COMMAND},
        frozenset(outputs),
        history=history,
    )
    return sorted(con.execute(read.sql(dialect="duckdb")).fetchall(), key=str)


def test_a_stored_view_is_read_without_the_names_withheld():
    state = _state()
    assert _stored(state, "crm", _NAMED) == [("h1", "Acme"), ("h2", None), ("h3", None)]
    assert _stored(state, "none", _NAMED) == [("h1", None), ("h2", None), ("h3", None)]
    assert _stored(state, "whole", _NAMED) == [("h1", "Acme"), ("h2", "Zenith"), ("h3", None)]


def test_a_stored_view_of_two_hub_rows_shows_a_name_where_both_are_read():
    both = (
        "SELECT p.hub_key AS key, p.display_name || q.display_name AS name FROM entities.party p "
        "JOIN entities.party q ON q.hub_key = p.hub_key"
    )
    assert _stored(_state(), "crm", both) == [("h1", "AcmeAcme"), ("h2", None), ("h3", None)]


@pytest.mark.parametrize(
    "chosen",
    [
        "SELECT p.hub_key AS key FROM entities.party p WHERE p.display_name >= 'A'",
        "SELECT p.hub_key AS key FROM entities.party p JOIN sales.orders o "
        "ON o.buyer = p.norm_name AND o.id <> '3'",
        "SELECT hub_key AS key FROM entities.party WHERE display_name IS NOT NULL",
    ],
)
def test_a_stored_view_choosing_its_rows_by_name_gives_those_of_names_shown(chosen):
    state = _state()
    assert [r[0] for r in _stored(state, "crm", chosen)] == ["h1"]
    assert [r[0] for r in _stored(state, "none", chosen)] == []
    assert [r[0] for r in _stored(state, "whole", chosen)] == ["h1", "h2"]


@pytest.mark.parametrize(
    "chosen",
    [
        "SELECT hub_key AS key FROM entities.party WHERE display_name IS NOT NULL LIMIT 9",
        "SELECT p.hub_key AS key, (SELECT o.id FROM sales.orders o WHERE o.buyer = "
        "p.norm_name AND o.id <> '3') AS n FROM entities.party p WHERE p.retired = 'false'",
    ],
)
def test_a_stored_view_not_plainly_choosing_its_rows_is_refused_where_names_are_withheld(chosen):
    """REQ-2131 (amended 2026-12-24): a role a withheld name narrows reads a plain definition."""
    state = _state()
    for role in ("crm", "none"):
        with pytest.raises(PermissionError, match="V003.*entities.party"):
            _stored(state, role, chosen)
    assert [r[0] for r in _stored(state, "whole", chosen)] == ["h1", "h2"]


@pytest.mark.parametrize("definition", [_FOLDED, _COMMANDED])
def test_a_stored_view_folding_hub_rows_answers_a_role_reading_every_source(definition):
    state = _state()
    given = _stored(state, "whole", definition)
    assert len(given) == (2 if definition == _FOLDED else 3)
    assert _stored(state, ensure_meta_role(state, ["whole", "crm"]), definition) == given
    for role in ("crm", "none", "ruled", ensure_meta_role(state, ["crm", "none"])):
        with pytest.raises(PermissionError, match="entities.party"):
            _stored(state, role, definition)


def test_a_rule_of_the_roles_own_is_no_rule_of_the_sources():
    # ``ruled`` given every source is still held to its own rule: the rows cannot be told apart.
    state = _state()
    for table in state.role_build_inputs["tables"]:
        for column in table["columns"]:
            column["visible_to"].append("ruled")
    tables = state.role_build_inputs["tables"]
    own = [
        {"role_id": "ruled", "table_id": _HUB, "domain_id": None, "right": "R",
         "filter_expr": sqlglot.parse_one("retired = 'false'", read="postgres")},
    ]  # fmt: skip
    inputs, roles = state.entity_held_inputs, [state.roles["ruled"]]
    state.entity_held_whole = held_whole(own, tables, inputs, roles, {})
    state.masking_rules = with_held_masks(own, tables, inputs, roles, {})
    state.rls_contexts["ruled"] = build_rls_context(
        with_held_rules(own, tables, inputs, roles, {}), "ruled"
    )
    with pytest.raises(PermissionError, match="entities.party"):
        _stored(state, "ruled", _FOLDED)


def test_a_stored_view_numbering_hub_rows_by_name_is_refused_where_names_are_withheld():
    ranked = (
        "SELECT p.hub_key AS key, row_number() OVER (ORDER BY p.display_name) AS name "
        "FROM entities.party p"
    )
    with pytest.raises(PermissionError, match="entities.party"):
        _stored(_state(), "crm", ranked)
    assert len(_stored(_state(), "whole", ranked)) == 3


def test_a_kept_history_of_hub_rows_answers_a_role_reading_every_source():
    state = _state()
    for definition in (_NAMED, _FOLDED):
        assert _stored(state, "whole", definition, history=True)
        with pytest.raises(PermissionError, match="entities.party"):
            _stored(state, "crm", definition, history=True)
    beside = f"{_NAMED}".replace(" AS name", " AS name, p.display_source AS source")
    assert _stored(state, "crm", beside, history=True)[1] == ("h2", None, None)


def test_a_stored_view_is_read_once_it_keeps_the_names_sources():
    from provisa.mv import transform_view_rules as rules

    state = _state()
    state.relationships, state.column_transforms = [], {}
    gov = _gov(state, "crm")
    gov.table_map = {"entities.party": _HUB, "sales.parties": _VIEW}
    gov.all_columns[_VIEW] = [("key", "varchar"), ("name", "varchar")]
    assert rules.filters_rows(_NAMED, gov)
    node = sqlglot.parse_one("SELECT * FROM sales.parties", read="postgres").args["from_"].this
    with pytest.raises(rules.ViewAwaitsRuleRebuild):
        rules.reader_rows(
            "parties", _VIEW, node, _NAMED, gov, state, {}, {}, frozenset({"key", "name"})
        )
