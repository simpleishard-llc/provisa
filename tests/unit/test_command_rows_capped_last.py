# Copyright (c) 2026 Kenneth Stott
# Canary: 3c1f7a2e-9b4d-4e6a-8f05-d2c7b1e9a463
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-005: a role's row cap bounds the final answer of a statement that composes a command's
rows, after the statement orders and limits them, as it bounds a table read; a projection is read
whole or refused by name, never built from a read the cap cut."""

# Requirements: REQ-005, REQ-1679, REQ-2448

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot

from provisa.api.data import action_governance
from provisa.api.data.action_governance import capped_by_its_statement, govern_action_rows
from provisa.api.errors import ApiError
from provisa.compiler.rls import RLSContext
from tests.role_state import RoleState
from tests.unit.test_action_governance import _Engine

pytestmark = pytest.mark.asyncio(loop_scope="session")

_FN = {
    "name": "ranked",
    "domain_id": "sales",
    "output_columns": [
        {"name": "id", "type": "integer"},
        {"name": "region", "type": "varchar"},
        {
            "name": "secret",
            "type": "varchar",
            "masks": [{"mask": {"type": "constant", "value": "***"}}],
        },
    ],
    "visible_to": ["capped"],
}
# More rows than the cap; the highest id is the last row.
_ROWS = [{"id": i, "region": "east" if i % 2 else "west", "secret": f"s{i}"} for i in range(1, 11)]


def _state(rls: dict | None = None) -> RoleState:
    return RoleState(
        roles={
            "capped": {
                "id": "capped",
                "capabilities": [],
                "domain_access": ["sales"],
                "max_rows": 3,
            }
        },
        role_chains={"capped": ["capped"]},
        rls_contexts=rls or {},
        federation_engine=_Engine(),
        model_stamp=1,
    )


def _sql(text: str):
    return sqlglot.parse_one(text, dialect="postgres")


class TestWhichStatementCapsItsAnswer:
    @pytest.mark.parametrize(
        "text",
        [
            "SELECT id FROM r ORDER BY id DESC LIMIT 3",
            "SELECT id FROM r WHERE id > 2",
            "SELECT * FROM (SELECT id FROM r ORDER BY id DESC) AS t LIMIT 2",
            "SELECT id FROM ranked() AS r ORDER BY id DESC LIMIT 2",
            "SELECT round(score, 2) AS s FROM r ORDER BY s DESC LIMIT 2",
            "WITH t AS (SELECT id FROM r) SELECT id FROM t ORDER BY id DESC",
            "SELECT id FROM r UNION ALL SELECT id FROM s",
        ],
    )
    def test_a_read_that_orders_filters_or_limits(self, text):
        assert capped_by_its_statement(_sql(text))

    @pytest.mark.parametrize(
        "text",
        [
            "SELECT count(*) FROM r",
            "WITH t AS (SELECT count(*) AS n FROM r) SELECT n FROM t",
            "SELECT array_agg(id) FROM r",
            "SELECT json_agg(id) FROM r",
            "SELECT COUNT_IF(id > 1) FROM r",
            "SELECT region FROM r GROUP BY region",
            "SELECT DISTINCT region FROM r",
            "SELECT id, row_number() OVER (ORDER BY id) FROM r",
            "SELECT id FROM r ORDER BY id OFFSET 3",
            "SELECT id FROM r UNION SELECT id FROM s",
            "SELECT id FROM r WHERE id IN (SELECT max(id) FROM r)",
            "INSERT INTO t SELECT id FROM r",
            "UPDATE t SET x = 1",
            "SELECT list(id) FROM r",
            "SELECT every(id > 1) FROM r",
            "SELECT xmlagg(id) FROM r",
            "SELECT json_arrayagg(id) FROM r",
            "SELECT cardinality(ARRAY(SELECT id FROM r))",
            "SELECT id FROM r WHERE EXISTS (SELECT 1 FROM s)",
            "SELECT some_function_of_no_known_kind(id) FROM r",
        ],
    )
    def test_a_form_that_counts_skips_or_writes(self, text):
        assert not capped_by_its_statement(_sql(text))

    @pytest.mark.parametrize("name", ["count", "collect", "sum", "string_agg"])
    def test_an_aggregate_a_translator_writes_by_its_name(self, name):
        import sqlglot.expressions as exp

        called = exp.Anonymous(this=name, expressions=[exp.column("id")])
        inner = exp.select(exp.alias_(called, "n")).from_("r")
        assert not capped_by_its_statement(exp.select("n").from_(inner.subquery("w")))


class TestGovernedRows:
    async def test_capped_by_default(self):
        rows, _ = await govern_action_rows(_ROWS, _FN, "capped", _state())
        assert len(rows) == 3

    async def test_read_whole_for_a_statement_that_caps_its_answer(self):
        rows, _ = await govern_action_rows(_ROWS, _FN, "capped", _state(), capped=False)
        assert sorted(r["id"] for r in rows) == list(range(1, 11))

    async def test_a_row_rule_and_a_mask_still_apply(self):
        rls = {"capped": RLSContext(rules={}, domain_rules={}, action_rules={"ranked": "id > 4"})}
        rows, enforcement = await govern_action_rows(
            _ROWS, _FN, "capped", _state(rls), capped=False
        )
        assert sorted(r["id"] for r in rows) == [5, 6, 7, 8, 9, 10]
        assert {r["secret"] for r in rows} == {"***"}
        assert enforcement is not None and enforcement.masking_applied == ["secret -> constant"]


class TestSqlStandaloneCall:
    """A call whose rows the statement orders or cuts is composed (localized), never answered
    as the bare call's rows."""

    def _detect(self, text: str, monkeypatch):
        from provisa.api.data import action_exec
        from provisa.pgwire.client_statement import ClientStatement
        from provisa.pgwire.function_call import detect_sql_function_call

        monkeypatch.setattr(
            action_exec, "usable_commands", lambda state, role_id, **_: {"ranked": _FN}
        )
        return detect_sql_function_call(ClientStatement(text), SimpleNamespace(), "capped")

    @pytest.mark.parametrize(
        "text",
        [
            "SELECT * FROM ranked() ORDER BY id DESC LIMIT 3",
            "SELECT * FROM ranked() LIMIT 3",
            "SELECT * FROM ranked() OFFSET 3",
            "SELECT DISTINCT * FROM ranked()",
        ],
    )
    def test_ordered_or_cut_is_composed(self, text, monkeypatch):
        assert self._detect(text, monkeypatch) is None

    def test_a_scalar_call_a_webhook_and_a_write_stay_standalone(self, monkeypatch):
        """Localization composes none of them: each is answered as the call's own rows."""
        from provisa.api.data import action_exec
        from provisa.pgwire.client_statement import ClientStatement
        from provisa.pgwire.function_call import detect_sql_function_call

        hook = {**_FN, "name": "hook"}
        write = {
            **_FN,
            "name": "write",
            "impl_kind": "source_operation",
            "kind": "mutation",
        }
        monkeypatch.setattr(
            action_exec,
            "usable_commands",
            lambda state, role_id, **_: {"ranked": _FN, "hook": hook, "write": write},
        )
        state = SimpleNamespace(tracked_webhooks={"hook": hook})
        for text, name in (
            ("SELECT ranked() LIMIT 1", "ranked"),
            ("SELECT * FROM hook() ORDER BY id DESC LIMIT 10", "hook"),
            ("SELECT * FROM write() LIMIT 100", "write"),
            ("SELECT * FROM (SELECT * FROM ranked()) AS _sample LIMIT 100", "ranked"),
        ):
            hit = detect_sql_function_call(ClientStatement(text), state, "capped")
            assert hit is not None and hit[0] == name, text

    def test_the_bare_call_is_standalone(self, monkeypatch):
        hit = self._detect("SELECT * FROM ranked()", monkeypatch)
        assert hit is not None and hit[0] == "ranked"


class TestGraphqlField:
    """A command field's where, order_by and limit choose from every row the role may read; the
    role's cap bounds what the field answers."""

    async def _field(self, monkeypatch, args: str, related=None) -> tuple[list[dict], list[bool]]:
        from graphql import parse

        from provisa.api.data import mutations

        asked: list[bool] = []

        async def invoke(name, bound, state, role_id, *, capped=True):
            asked.append(capped)
            rows, _ = await govern_action_rows(_ROWS, _FN, role_id, state, capped=capped)
            return rows

        async def as_they_are(rows, *_a, **_k):
            return rows

        monkeypatch.setattr(mutations, "invoke_tracked_function", invoke)
        monkeypatch.setattr(mutations, "_maybe_resolve_relationships", related or as_they_are)
        monkeypatch.setattr(mutations, "bind_named_args", lambda name, args, s, r: args)
        state = _state()
        state.tracked_functions = {"ranked": _FN}
        state.tracked_webhooks = {}
        field = parse(f"{{ ranked{args} {{ id }} }}").definitions[0].selection_set.selections[0]
        rows = await mutations._execute_action_field(  # pyright: ignore[reportPrivateUsage]
            "ranked", field, state, None, role_id="capped"
        )
        return rows, asked

    async def test_order_by_and_limit_rank_every_row(self, monkeypatch):
        rows, asked = await self._field(monkeypatch, '(order_by: "id desc", limit: 2)')
        assert [r["id"] for r in rows] == [10, 9]
        assert asked == [False]

    async def test_the_answer_is_capped(self, monkeypatch):
        rows, _ = await self._field(monkeypatch, '(order_by: "id desc", limit: 50)')
        assert [r["id"] for r in rows] == [10, 9, 8]
        rows, _ = await self._field(monkeypatch, "")
        assert len(rows) == 3

    async def test_a_command_of_no_contract_is_not_cut(self, monkeypatch):
        from provisa.api.data import mutations

        bare = {"name": "ranked", "returns": "Int"}

        async def invoke(name, bound, state, role_id, *, capped=True):
            return [dict(r) for r in _ROWS]

        async def related(rows, *_a, **_k):
            return rows

        monkeypatch.setattr(mutations, "invoke_tracked_function", invoke)
        monkeypatch.setattr(mutations, "_maybe_resolve_relationships", related)
        monkeypatch.setattr(mutations, "bind_named_args", lambda name, args, s, r: args)
        state = _state()
        state.tracked_functions = {"ranked": bare}
        state.tracked_webhooks = {}
        from graphql import parse

        field = parse("{ ranked { id } }").definitions[0].selection_set.selections[0]
        rows = await mutations._execute_action_field(  # pyright: ignore[reportPrivateUsage]
            "ranked", field, state, None, role_id="capped"
        )
        assert len(rows) == 10

    async def test_related_rows_are_read_for_the_rows_answered(self, monkeypatch):
        seen: list[list[int]] = []

        async def related(rows, *_a, **_k):
            seen.append([r["id"] for r in rows])
            return rows

        rows, _ = await self._field(monkeypatch, '(order_by: "id desc", limit: 2)', related)
        assert seen == [[10, 9]] and [r["id"] for r in rows] == [10, 9]

    async def test_offset_reads_the_capped_rows(self, monkeypatch):
        rows, asked = await self._field(monkeypatch, "(offset: 3)")
        assert rows == [] and asked == [True]


class TestProjectionRead:
    async def test_a_read_the_cap_cut_is_refused_by_name(self, monkeypatch):
        from provisa.bolt import session
        from provisa.compiler.row_limit import ROLE, RowLimit, cut_warning
        from provisa.core.statement_warnings import warn
        from provisa.graph_analytics import projection
        from provisa.graph_analytics.columnar import Reading

        async def execute(cypher, params, role, roles=None, columnar=None):
            warn(cut_warning(RowLimit(2, ROLE)))
            return ["id"], [[1], [2]], None

        monkeypatch.setattr(session, "_execute_cypher", execute)
        with pytest.raises(ApiError) as caught:
            await projection.read(SimpleNamespace(), "capped", "MATCH (n:Pet) RETURN id(n)", {})
        assert caught.value.code == "gds.projection_over_row_cap"
        assert caught.value.status_code == 400
        with pytest.raises(ApiError) as by_column:  # as a projection is read
            await projection.read_columns("capped", "MATCH (n) RETURN id(n)", {}, Reading())
        assert by_column.value.code == "gds.projection_over_row_cap"

    async def test_a_cut_is_seen_where_the_request_already_holds_its_warning(self, monkeypatch):
        from provisa.bolt import session
        from provisa.compiler.row_limit import ROLE, RowLimit, cut_warning
        from provisa.core.statement_warnings import collecting, warn
        from provisa.graph_analytics import projection

        async def execute(cypher, params, role, roles=None, columnar=None):
            warn(cut_warning(RowLimit(2, ROLE)))
            return ["id"], [[1], [2]], None

        monkeypatch.setattr(session, "_execute_cypher", execute)
        with collecting():
            warn(cut_warning(RowLimit(2, ROLE)))
            with pytest.raises(ApiError) as caught:
                await projection.read(SimpleNamespace(), "capped", "MATCH (n) RETURN id(n)", {})
        assert caught.value.code == "gds.projection_over_row_cap"

    async def test_a_read_within_the_cap_is_whole(self, monkeypatch):
        from provisa.bolt import session
        from provisa.graph_analytics import projection

        async def execute(cypher, params, role, roles=None):
            return ["id"], [[1], [2]], None

        monkeypatch.setattr(session, "_execute_cypher", execute)
        rows = await projection.read(SimpleNamespace(), "capped", "MATCH (n) RETURN id(n)", {})
        assert rows == [{"id": 1}, {"id": 2}]


def test_answer_cap_is_the_roles():
    assert action_governance.answer_cap(_state(), "capped") == 3
