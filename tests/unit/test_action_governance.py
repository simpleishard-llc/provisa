# Copyright (c) 2026 Kenneth Stott
# Canary: 0c6b3e9a-2d7f-4a1e-8b5c-9e2d4f7a0c36
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1679: a function's or webhook's response is governed like a table's rows."""

from __future__ import annotations

from types import SimpleNamespace

import duckdb
import pytest

from provisa.api.data.action_governance import (
    contract_columns,
    govern_action_rows,
    synthetic_table_id,
)
from provisa.api.errors import ApiError
from provisa.compiler.rls import RLSContext
from provisa.security.inheritance import materialize_rls, parent_map
from tests.role_state import RoleState
from tests.helpers import RendersTrees
from tests.rules import rules_of


class _Engine(RendersTrees):
    """The federation engine as the governance step sees it: DuckDB in process."""

    dialect = "duckdb"

    def __init__(self) -> None:
        self.sql: list[str] = []

    def address_replicas(self, sql):
        return sql  # this stand-in's tables are all read where the statement names them

    async def execute_engine(self, statement, params=None, **_):
        sql = self.ran(statement)
        self.sql.append(sql)
        cur = duckdb.connect().execute(sql)
        # A QueryResult's shape: its columns, the engine's type for each, its rows.
        return SimpleNamespace(
            column_names=[d[0] for d in cur.description],
            column_types=[str(d[1]) for d in cur.description],
            rows=cur.fetchall(),
        )


CONTRACT = [
    {"name": "id", "type": "integer"},
    {"name": "region", "type": "varchar"},
    {
        "name": "ssn",
        "type": "varchar",
        "masks": [
            {"to": ["org_admin"], "mask": None},
            {"mask": {"type": "constant", "value": "***"}},
        ],
    },
    {"name": "amount", "type": "double", "visible_to": ["org_admin"]},
]
ROWS = [
    {"id": 1, "region": "east", "ssn": "111", "amount": 10.0},
    {"id": 2, "region": "west", "ssn": "222", "amount": 20.0},
    {"id": 3, "region": "east", "ssn": "333", "amount": 30.0},
]
# The roles the command is assigned to: a contract column that declares no grant is theirs.
FN = {
    "name": "customer_lookup",
    "domain_id": "sales",
    "output_columns": CONTRACT,
    "visible_to": ["analyst", "org_admin"],
}


def _state(rls_by_role: dict[str, RLSContext] | None = None, roles: dict | None = None):
    roles = roles or {
        "description": "Test role.",
        "analyst": {
            "id": "analyst",
            "capabilities": ["full_results"],
            "domain_access": ["sales"],
            "session_vars": {"region": "east"},
        },
        "org_admin": {
            "id": "org_admin",
            "description": "Test role.",
            "capabilities": ["admin", "full_results"],
            "domain_access": ["*"],
        },
        "junior": {
            "id": "junior",
            "capabilities": ["full_results"],
            "domain_access": ["sales"],
            "session_vars": {"region": "east"},
        },
    }
    return RoleState(
        roles=roles,
        role_chains={
            "analyst": ["analyst"],
            "org_admin": ["org_admin"],
            "junior": ["junior", "analyst"],
        },
        rls_contexts=rls_by_role or {},
        federation_engine=_Engine(),
        model_stamp=1,
    )


class TestContract:
    def test_output_columns_win(self):
        assert contract_columns(FN)[0]["name"] == "id"

    def test_naming_of_an_output_column_is_kept(self):  # REQ-1159 (amended 2026-11-25)
        fn = {
            "name": "f",
            "output_columns": [
                {"name": "ssn", "type": "varchar", "alias": "tax_id", "description": "Tax id"}
            ],
        }
        col = contract_columns(fn)[0]
        assert (col["alias"], col["description"]) == ("tax_id", "Tax id")

    def test_return_schema_array_of_objects_is_a_contract(self):
        fn = {
            "name": "f",
            "return_schema": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"id": {"type": "integer"}, "ok": {"type": "boolean"}},
                },
            },
        }
        # A JSON schema declares no masks (REQ-2059): each column's list is empty.
        assert contract_columns(fn) == [
            {"name": "id", "type": "integer", "masks": []},
            {"name": "ok", "type": "boolean", "masks": []},
        ]

    def test_json_string_column_is_read(self):
        assert contract_columns(
            {"name": "f", "output_columns": '[{"name":"x","type":"varchar"}]'}
        ) == [
            {
                "name": "x",
                "type": "varchar",
                "visible_to": None,
                "masks": [],
                "alias": None,
                "description": None,
            }
        ]

    def test_scalar_return_has_no_contract(self):
        assert contract_columns({"name": "f", "returns": "String"}) is None

    def test_synthetic_id_is_negative_and_stable(self):
        assert synthetic_table_id("a") < 0
        assert synthetic_table_id("a") == synthetic_table_id("a")
        assert synthetic_table_id("a") != synthetic_table_id("b")


@pytest.mark.asyncio
class TestGovern:
    async def test_no_contract_passes_through(self):
        rows, enf = await govern_action_rows(
            [{"n": 1}], {"name": "f", "returns": "Int"}, "analyst", _state()
        )
        assert rows == [{"n": 1}] and enf is None

    async def test_off_contract_row_refused(self):
        with pytest.raises(ApiError) as exc:
            await govern_action_rows([{"id": 1, "extra": 2}], FN, "analyst", _state())
        assert exc.value.status_code == 502

    async def test_rls_mask_visibility_for_analyst(self):
        st = _state(
            {
                "analyst": RLSContext(
                    rules={},
                    domain_rules={},
                    action_rules={"customer_lookup": "region = current_setting('provisa.region')"},
                )
            }
        )
        rows, enf = await govern_action_rows(ROWS, FN, "analyst", st)
        assert [r["id"] for r in rows] == [1, 3]
        assert all(r["ssn"] == "***" for r in rows)
        assert "amount" not in rows[0]
        assert enf.rls_filters_applied == ["region = current_setting('provisa.region')"]
        assert enf.columns_excluded == ["amount"]
        assert enf.masking_applied == ["ssn -> constant"]

    async def test_domain_rule_covers_the_action(self):
        st = _state({"analyst": RLSContext(rules={}, domain_rules={"sales": "id > 2"})})
        rows, _ = await govern_action_rows(ROWS, FN, "analyst", st)
        assert [r["id"] for r in rows] == [3]

    async def test_a_contract_column_is_served_by_the_one_column_rule(self):
        """REQ-2152: a contract column goes through column_served in the action's domain: a
        grant to analyst serves junior, who inherits it; a grant to org_admin alone does not."""
        fn = {
            **FN,
            "output_columns": [
                {"name": "id", "type": "integer"},
                {"name": "bonus", "type": "double", "visible_to": ["analyst"]},
                {"name": "audit", "type": "varchar", "visible_to": ["org_admin"]},
            ],
        }
        rows = [{"id": 1, "bonus": 2.0, "audit": "x"}]
        governed, enf = await govern_action_rows(rows, fn, "junior", _state())
        assert governed == [{"id": 1, "bonus": 2.0}]
        assert enf.columns_excluded == ["audit"]

    async def test_a_result_column_comes_back_under_its_alias(self):
        """REQ-1159 (amended 2026-11-25): the SQL alias is the name consumers query the column
        by, so the governed rows carry it under the alias, masked as before."""
        fn = {
            **FN,
            "output_columns": [
                {"name": "id", "type": "integer", "alias": "customer_id"},
                {**CONTRACT[2], "alias": "tax_id"},
                {"name": "region", "type": "varchar"},
            ],
        }
        rows = [{"id": 1, "ssn": "111", "region": "east"}]
        governed, enf = await govern_action_rows(rows, fn, "analyst", _state())
        assert governed == [{"customer_id": 1, "tax_id": "***", "region": "east"}]
        assert enf.masking_applied == ["ssn -> constant"]

    async def test_a_name_with_capitals_and_a_json_column_come_back_as_declared(self):
        """REQ-1679: gds.graph.project declares nodeCount, and maps."""
        columns = [
            {"name": "nodeCount", "type": "bigint"},
            {"name": "nodeProjection", "type": "json"},
            {"name": "tags", "type": "json"},
        ]
        rows = [
            {"nodeCount": 2, "nodeProjection": {"Pet": {"label": "it's"}}, "tags": ["a", 1]},
            {"nodeCount": 3, "nodeProjection": None, "tags": "plain"},
        ]
        fn = {**FN, "output_columns": columns}
        out, _ = await govern_action_rows(rows, fn, "org_admin", _state())
        assert out == rows

    async def test_admin_sees_everything_unmasked(self):
        rows, enf = await govern_action_rows(ROWS, FN, "org_admin", _state())
        assert len(rows) == 3 and rows[0]["ssn"] == "111" and rows[0]["amount"] == 10.0
        assert enf.masking_applied == [] and enf.columns_excluded == []

    async def test_missing_session_var_denies_all(self):
        st = _state(
            {
                "analyst": RLSContext(
                    rules={},
                    domain_rules={},
                    action_rules={"customer_lookup": "region = current_setting('provisa.tenant')"},
                )
            }
        )
        rows, _ = await govern_action_rows(ROWS, FN, "analyst", st)
        assert rows == []

    async def test_inherited_action_rule_reaches_child(self):
        rules = [
            {
                "description": "Test rule.",
                "id": 1,
                "role_id": "analyst",
                "table_id": None,
                "domain_id": None,
                "action_name": "customer_lookup",
                "filter_expr": "region = 'west'",
            }
        ]
        parents = parent_map([{"id": "analyst"}, {"id": "junior", "parents": ["analyst"]}])
        out = materialize_rls(rules, [], parents, [FN], domain_parents={})
        from provisa.compiler.rls import build_rls_context

        junior = build_rls_context(out, "junior")
        assert junior.action_rules == rules_of({"customer_lookup": "region = 'west'"})
        st = _state({"junior": junior})
        rows, _ = await govern_action_rows(ROWS, FN, "junior", st)
        assert [r["id"] for r in rows] == [2]
