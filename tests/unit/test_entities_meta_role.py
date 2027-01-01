# Copyright (c) 2026 Kenneth Stott
# Canary: b0b0fac2-c14b-4818-82dc-6184bfc12827
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 GOVERNANCE, acting as a set of roles (REQ-1620): a meta-role reads a domain's link
table through the rules and masks derived from its inputs, exactly as each member does.

``crm.customers`` feeds ``crm.entity_links``. ``ruled`` reads no customer with id 1, ``masked``
reads customer emails masked, ``open`` is under a domain rule on ``crm`` naming a column the link
table lacks and reads its links unruled and unmasked. Each read is the governed SQL run on DuckDB.
"""

# Requirements: REQ-2281, REQ-1620

from __future__ import annotations

from types import SimpleNamespace

import duckdb
import pytest
import sqlglot

from provisa.compiler.rls import build_rls_context
from provisa.compiler.sql_gen import CompilationContext
from provisa.compiler.stage2 import GovernanceContext, build_governance_context
from tests.sql_text import apply_governance
from provisa.entities.governance import LinkInput, with_link_masks, with_link_rules
from tests.unit.test_entities_governance import _roles
from provisa.security.masking import reader_masks
from provisa.security.meta_role import ensure_meta_role
from tests.role_state import RoleState

_CUSTOMERS = 1
#: The registered id of domain crm's link view (REQ-2281, amended 2026-12-01).
_LINK = 9001
_MEMBERS = ("ruled", "masked", "masked_too", "open")
_MASK = "*masked*"
_INPUTS = [LinkInput(_LINK, _CUSTOMERS, "crm", "customers", "email")]
_LINKS = "SELECT source_ref, raw_value FROM crm.entity_links"


@pytest.fixture(autouse=True)
def _no_surface_build(monkeypatch):
    def _register(state, role, rls):
        state.rls_contexts[role["id"]] = rls

    monkeypatch.setattr("provisa.api.app_loaders.register_role_surface", _register)


def _role(rid: str) -> dict:
    return {
        "description": "Test role.",
        "id": rid,
        "capabilities": [],
        "domain_access": ["crm"],
        "own_domain_access": ["crm"],
        "max_rows": None,
        "rate_limit": None,
        "session_vars": {},
    }


def _tables() -> list[dict]:
    def col(name: str, data_type: str = "varchar") -> dict:
        return {"column_name": name, "visible_to": list(_MEMBERS), "data_type": data_type}

    return [
        {
            "id": _CUSTOMERS,
            "source_id": "pg",
            "domain_id": "crm",
            "schema_name": "crm",
            "table_name": "customers",
            "columns": [col("id", "integer"), col("region"), col("email")],
            "computed_columns": [],
        },
        {
            "id": _LINK,
            "source_id": "pg",
            "domain_id": "crm",
            "schema_name": "crm",
            "table_name": "entity_links",
            "columns": [col("entity"), col("source_ref"), col("raw_value")],
            "computed_columns": [],
        },
    ]


def _state() -> RoleState:
    """The members' rules and masks, built as a schema build builds them: resolved, then each
    link table's derived from its inputs (with_link_rules, with_link_masks)."""
    tables = _tables()
    resolved = [
        {"role_id": "ruled", "table_id": _CUSTOMERS, "domain_id": None, "right": "R",
         "filter_expr": sqlglot.parse_one("id <> 1", read="postgres")},
        # A domain rule names the domain's tables' columns; the link table has no region.
        {"role_id": "open", "table_id": None, "domain_id": "crm", "right": "R",
         "filter_expr": sqlglot.parse_one("region IN ('EU', 'US')", read="postgres")},
    ]  # fmt: skip
    rules = with_link_rules(resolved, tables, _INPUTS, _roles(*_MEMBERS))
    email_masks = [
        {"to": ["masked", "masked_too"], "mask": {"type": "constant", "value": _MASK}},
        {"mask": None},
    ]
    masked = [(_CUSTOMERS, "email", email_masks, "varchar")]
    masking: dict = {}
    for r in _MEMBERS:
        masking.update(reader_masks(masked, r, [r]))
    return RoleState(
        roles={r: _role(r) for r in _MEMBERS},
        rls_contexts={r: build_rls_context(rules, r) for r in _MEMBERS},
        contexts={
            r: SimpleNamespace(
                tables={
                    "customers": SimpleNamespace(table_id=_CUSTOMERS),
                    "entity_links": SimpleNamespace(table_id=_LINK),
                }
            )
            for r in _MEMBERS
        },
        masking_rules=with_link_masks(masking, _INPUTS),
        masked_columns=masked,
        entity_link_inputs=_INPUTS,
        tracked_functions={},
        tracked_webhooks={},
        meta_roles={},
        meta_resolved_at={},
        role_build_inputs={
            "role_chains": {r: [r] for r in _MEMBERS},
            "tables": tables,
            "withdrawn_tables": [],
            "metrics": [],
            "functions": [],
            "webhooks": [],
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


def _read(state: RoleState, role_id: str) -> list[tuple]:
    con = duckdb.connect()
    con.execute("CREATE SCHEMA crm")
    con.execute("CREATE TABLE crm.customers (id INTEGER, region VARCHAR, email VARCHAR)")
    con.execute("INSERT INTO crm.customers VALUES (1, 'EU', 'Bob@X.com'), (2, 'US', 'ann@y.com')")
    con.execute(
        "CREATE TABLE crm.entity_links (entity VARCHAR, source_ref VARCHAR, raw_value VARCHAR)"
    )
    con.execute(
        "INSERT INTO crm.entity_links VALUES "
        "('party', 'customers.email', 'Bob@X.com'), ('party', 'customers.email', 'ann@y.com')"
    )
    return sorted(con.execute(apply_governance(_LINKS, _gov(state, role_id))).fetchall())


_BOTH = [("customers.email", "Bob@X.com"), ("customers.email", "ann@y.com")]


def test_each_member_alone_reads_the_links_its_inputs_admit():
    state = _state()
    assert _read(state, "ruled") == [("customers.email", "ann@y.com")]
    assert _read(state, "masked") == [("customers.email", _MASK), ("customers.email", _MASK)]
    assert _read(state, "open") == _BOTH


def test_a_member_with_no_derived_link_rule_reads_every_link_not_its_domain_rule():
    state = _state()
    meta = ensure_meta_role(state, ["open", "ruled"])
    assert _read(state, meta) == _BOTH


def test_members_masking_an_input_read_its_links_masked():
    state = _state()
    meta = ensure_meta_role(state, ["masked", "masked_too"])
    assert _read(state, meta) == [("customers.email", _MASK), ("customers.email", _MASK)]


def test_a_link_one_member_admits_is_masked_as_that_member_reads_it():
    state = _state()
    meta = ensure_meta_role(state, ["masked", "ruled"])
    # Customer 1's link is admitted by `masked` alone, which reads it masked; customer 2's by
    # both, read as the least restrictive (`ruled`, unmasked).
    assert _read(state, meta) == [("customers.email", _MASK), ("customers.email", "ann@y.com")]
