# Copyright (c) 2026 Kenneth Stott
# Canary: 6b1e84f7-29d5-4c03-b7a8-e0c5d3f19a42
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1679, REQ-2448: many rows of a command are bound to a statement as one value, and answer
exactly what they do written in it as literals; the statement's size does not grow with them."""

from __future__ import annotations

import json
import math
from types import SimpleNamespace
from typing import cast

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.api.data import action_exec, cypher_commands
from provisa.api.data.action_governance import govern_action_rows
from provisa.audit import pipeline
from provisa.audit.context import audit_identity_scope
from provisa.compiler import given_rows
from provisa.compiler.given_rows import Bound
from provisa.compiler.rls import RLSContext
from provisa.federation.backend import TrinoBackend
from provisa.gql.translator_types import CALL_MARKER
from provisa.graph_analytics import as_node
from provisa.transpiler.engine_functions import uncomputable
from provisa.transpiler.transpile import duckdb_lowered, lowered, trino_lowered
from tests.helpers import RendersTrees
from tests.role_state import RoleState

pytestmark = pytest.mark.asyncio(loop_scope="session")


class _Engine(RendersTrees):
    """DuckDB in process, its statements lowered as the engine's are and run with their values."""

    dialect = "duckdb"

    def __init__(self) -> None:
        self.ran_statements: list = []

    def physical_tree(self, pg, *, generated: bool):
        return duckdb_lowered(pg, generated=generated)

    async def execute_engine(self, statement, params=None, **_):
        self.ran_statements.append(statement)
        cur = duckdb.connect().execute(statement.text, list(statement.values))
        return SimpleNamespace(
            column_names=[d[0] for d in cur.description],
            column_types=[str(d[1]) for d in cur.description],
            rows=cur.fetchall(),
        )


def _mask(**mask) -> list[dict]:
    return [{"to": ["reader"], "mask": None}, {"mask": mask}]


_FN = {
    "name": "ranked",
    "domain_id": "sales",
    "output_columns": [
        {"name": "id", "type": "bigint"},
        {"name": "score", "type": "double", "alias": "theScore"},
        {"name": "region", "type": "varchar"},
        {"name": "ok", "type": "boolean"},
        {"name": "held", "type": "json"},
        {"name": "nothing", "type": "varchar"},
        {"name": "ssn", "type": "varchar", "masks": _mask(type="constant", value="***")},
        {
            "name": "phone",
            "type": "varchar",
            "masks": _mask(type="regex", pattern="[0-9]", replace="#"),
        },
        {"name": "day", "type": "varchar", "masks": _mask(type="constant", value=None)},
        {"name": "secret", "type": "varchar", "visible_to": ["reader"]},
    ],
    "visible_to": ["reader", "masked", "filtered", "capped"],
}


def _row(i: int) -> dict:
    return {
        "id": i * 2**40,
        "score": [i / 7, None, math.nan, math.inf, 1e300, 3][i % 6],
        "region": ["east", 'it\'s "west" \\ ü\n', None, ""][i % 4],
        "ok": [True, False, None][i % 3],
        "held": [{"k": [1, 2.5, "x"]}, [1, 2], None, {}][i % 4],
        "nothing": None,
        "ssn": f"{i}-22",
        "phone": f"555-{i}",
        "day": "2026-01-02",
        "secret": f"s{i}",
    }


_ROWS = [_row(i) for i in range(40)]
_STARS = {"type": "constant", "value": "***"}


def _state() -> RoleState:
    rule = RLSContext(rules={}, domain_rules={}, action_rules={"ranked": "region = 'east'"})
    return RoleState(
        roles={
            r: {"id": r, "capabilities": ["full_results"], "domain_access": ["sales"]}
            for r in ("reader", "masked", "filtered")
        }
        | {
            "capped": {
                "id": "capped",
                "capabilities": [],
                "domain_access": ["sales"],
                "max_rows": 7,
            }
        },
        role_chains={r: [r] for r in _FN["visible_to"]},
        rls_contexts={"filtered": rule},
        federation_engine=_Engine(),
        model_stamp=1,
    )


async def _governed(rows, role: str, limit: int, monkeypatch, *, capped: bool = True, fn=None):
    monkeypatch.setattr(given_rows, "LITERAL_ROWS", limit)
    state = _state()
    answered, enforcement = await govern_action_rows(rows, fn or _FN, role, state, capped=capped)
    assert enforcement is not None
    return answered, enforcement.as_dict(), state.federation_engine.ran_statements


class TestGovernedRows:
    @pytest.mark.parametrize("capped", [True, False])
    @pytest.mark.parametrize("role", ["reader", "masked", "filtered", "capped"])
    async def test_they_answer_as_written(self, role, capped, monkeypatch):
        written, applied, (one,) = await _governed(_ROWS, role, 1000, monkeypatch, capped=capped)
        bound, same, (other,) = await _governed(_ROWS, role, 0, monkeypatch, capped=capped)
        assert not one.values and len(other.values) == 1
        assert repr(bound) == repr(written)
        assert same == applied
        assert len(written) == {"filtered": 10, "capped": 7 if capped else 40}.get(role, 40)
        assert ("secret" in written[0]) == (role == "reader")

    async def test_the_statement_does_not_grow_with_the_rows(self, monkeypatch):
        _, _, (few,) = await _governed([_row(i) for i in range(1001)], "masked", 1000, monkeypatch)
        _, _, (many,) = await _governed([_row(i) for i in range(3000)], "masked", 1000, monkeypatch)
        assert few.text == many.text

    async def test_few_rows_are_written(self, monkeypatch):
        _, _, (ran,) = await _governed(_ROWS, "reader", given_rows.LITERAL_ROWS, monkeypatch)
        assert ran.values == ()

    @pytest.mark.parametrize("value", [2**70, b"raw"])
    async def test_rows_json_does_not_hold_are_written(self, value, monkeypatch):
        fn = {**_FN, "output_columns": [{"name": "v", "type": "varchar"}]}
        _, _, (ran,) = await _governed([{"v": value}], "reader", 0, monkeypatch, fn=fn)
        assert ran.values == ()

    async def test_no_rows(self, monkeypatch):
        answered, _, _ = await _governed([], "reader", 0, monkeypatch)
        assert answered == []


_COMMAND = {
    "name": "ranked",
    "output_columns": [
        {"name": "id", "type": "bigint"},
        {"name": "score", "type": "double"},
        {"name": "region", "type": "text"},
        {"name": "ok", "type": "boolean"},
        {"name": "held", "type": "json"},
    ],
}
_YIELDS = ["id", "score", "region", "ok", "held"]


def _composed(yields: list[str]) -> exp.Select:
    marker = exp.Anonymous(
        this=CALL_MARKER,
        expressions=[exp.Literal.string(v) for v in ("x.ranked", json.dumps(yields), "[]")],
    )
    alias = exp.TableAlias(
        this=exp.to_identifier("_c"),
        columns=[exp.to_identifier(c, quoted=True) for c in yields],
    )
    return (
        exp.select(*(exp.column(c, table="_c", quoted=True) for c in yields))
        .from_(exp.Table(this=marker, alias=alias))
        .where(
            exp.column("id", table="_c", quoted=True) > exp.Parameter(this=exp.Literal.number(1))
        )
        .order_by(exp.column("id", table="_c", quoted=True))
        .distinct()
    )


async def _put(rows, limit: int, monkeypatch, dialect: str = "duckdb", yields=_YIELDS):
    async def invoke(name, args, state, role_id, *, capped=True):
        return rows

    monkeypatch.setattr(given_rows, "LITERAL_ROWS", limit)
    monkeypatch.setattr(action_exec, "invoke_tracked_function", invoke)
    monkeypatch.setattr(action_exec, "command_named", lambda *_: "ranked")
    monkeypatch.setattr(action_exec, "bind_command_args", lambda *_: {})
    state = SimpleNamespace(
        tracked_functions={"ranked": _COMMAND},
        tracked_webhooks={},
        roles={"reader": {"id": "reader"}},
        federation_engine=SimpleNamespace(dialect=dialect),
    )
    bound = Bound(["least"], {"least": 2**41})
    tree = await cypher_commands.put_command_rows(_composed(yields), "reader", state, bound=bound)
    return tree, bound


def _answer(tree: exp.Expr, bound: Bound) -> list[tuple]:
    sql = duckdb_lowered(tree.sql(dialect="postgres"), generated=True).sql("duckdb")
    return duckdb.connect().execute(sql, bound.values()).fetchall()


class TestComposedRows:
    async def test_they_answer_as_written(self, monkeypatch):
        written = await _put(_ROWS, 1000, monkeypatch)
        bound = await _put(_ROWS, 0, monkeypatch)
        assert written[1].rows == {} and len(bound[1].rows) == 1
        answered = _answer(*bound)
        assert len(answered) == 37
        decoded = [
            [(*r[:4], r[4] and json.loads(r[4])) for r in a] for a in (answered, _answer(*written))
        ]
        assert repr(decoded[0]) == repr(decoded[1])

    async def test_the_statement_does_not_grow_with_the_rows(self, monkeypatch):
        sizes = {
            sum(1 for _ in (await _put([_row(i) for i in range(n)], 1000, monkeypatch))[0].walk())
            for n in (1001, 3000)
        }
        assert len(sizes) == 1

    async def test_an_engine_that_does_not_compute_the_relation_is_given_literals(
        self, monkeypatch
    ):
        tree, bound = await _put(_ROWS, 0, monkeypatch, dialect="snowflake")
        assert bound.rows == {} and tree.find(exp.Values) is not None

    @pytest.mark.parametrize("value", [2**31, -(2**31) - 1])
    async def test_an_integer_past_its_columns_type_is_written(self, value, monkeypatch):
        """Literals of several sizes are read as the widest, where a cast refuses it."""
        monkeypatch.setitem(_COMMAND, "output_columns", [{"name": "id", "type": "integer"}])
        rows = [{**r, "id": i, "held": None} for i, r in enumerate(_ROWS)]
        _, bound = await _put(rows, 0, monkeypatch)
        assert len(bound.rows) == 1
        _, bound = await _put([*rows, {**rows[0], "id": value}], 0, monkeypatch)
        assert bound.rows == {}

    @pytest.mark.parametrize("source", ["mysql", "sqlite", "snowflake", "oracle", "tsql"])
    async def test_a_source_that_does_not_compute_it_is_not_sent_it(self, source, monkeypatch):
        """Joined to one source's table, the statement is the engine's (dialect_capabilities)."""
        tree, _ = await _put(_ROWS, 0, monkeypatch)
        assert uncomputable(tree.sql(dialect="postgres"), tree, source) == "json_items"

    async def test_each_json_cell_written_is_typed(self, monkeypatch):
        """Trino refuses a VALUES row whose string stands beside another's JSON."""
        tree, _ = await _put(_ROWS, 1000, monkeypatch, dialect="trino")
        values = tree.find(exp.Values)
        assert values is not None
        assert all(isinstance(row.expressions[4], exp.Cast) for row in values.expressions)

    async def test_a_list_column_of_no_declared_type_is_written(self, monkeypatch):
        rows = [{**r, "held": None, "region": None} for r in _ROWS]
        monkeypatch.setitem(_COMMAND, "output_columns", [{"name": "id", "type": "bigint"}])
        tree, bound = await _put([{**r, "held": [1, 2]} for r in rows], 0, monkeypatch)
        assert bound.rows == {} and tree.find(exp.Values) is not None

    @pytest.mark.parametrize("dialect", sorted(given_rows.ENGINES))
    async def test_each_engine_computes_it_in_its_own_functions(self, dialect, monkeypatch):
        tree, _ = await _put(_ROWS, 0, monkeypatch, dialect=dialect)
        text = tree.sql(dialect="postgres")
        if dialect == "trino":
            said = trino_lowered(text, generated=True).sql("trino")
        elif dialect == "duckdb":
            said = duckdb_lowered(text, generated=True).sql("duckdb")
        else:
            said = lowered(text, dialect, generated=True, engine_kind=dialect).sql(dialect)
        assert "json_items" not in said.lower()
        assert ("json_parse" in said.lower()) == (dialect == "trino")
        assert sqlglot.parse_one(said, read=dialect) is not None


class _Trino(RendersTrees):
    """Trino's statements as they are sent over Flight, their values written in them; none is run."""

    dialect = "trino"

    def __init__(self) -> None:
        self.sent: list[str] = []

    def physical_tree(self, pg, *, generated: bool):
        return trino_lowered(pg, generated=generated)

    def bound(self, physical, values, *, wrap=None):
        backend = cast("TrinoBackend", SimpleNamespace(dialect="trino"))
        return TrinoBackend.bound_physical(backend, physical, values, wrap=wrap)

    async def execute_engine(self, statement, params=None, **_):
        self.sent.append(statement.text)
        return SimpleNamespace(column_names=["id"], column_types=["BIGINT"], rows=[])


_SHAPES = {
    "name": ("varchar", lambda i: f"customer number {i:04d}"),
    "wide": ("varchar", lambda i: "x" * 60),
    "apostrophes": ("varchar", lambda i: "it's o'clock"),
    "quotes": ("varchar", lambda i: '"a" and "b" or "c"'),
    "a quote": ("varchar", lambda i: '5" pipe'),
    "two quotes": ("varchar", lambda i: '"pipe"'),
    "controls": ("varchar", lambda i: "\t\n\x01\\"),
    "json": ("json", lambda i: {"city": "Oslo", "zip": "0150", "tags": ["a", "b"], "n": i}),
    "double": ("double", lambda i: i / 7),
    "boolean": ("boolean", lambda i: i % 2 == 0),
    "nothing": ("bigint", lambda i: None),
}


class TestTheStatementTrinoIsSent:
    """Trino refuses a statement over its ``query.max-length``, by default 1,000,000 characters."""

    @pytest.mark.parametrize("shape", sorted(_SHAPES))
    async def test_governed_rows_are_no_longer_bound_than_written(self, shape, monkeypatch):
        kind, value = _SHAPES[shape]
        fn = {
            "name": "ranked",
            "domain_id": "sales",
            "visible_to": ["reader"],
            "output_columns": [{"name": "id", "type": "bigint"}, {"name": "v", "type": kind}],
        }
        rows = [{"id": i, "v": value(i)} for i in range(10_000)]
        sent = []
        for limit in (10_000, 1000):
            monkeypatch.setattr(given_rows, "LITERAL_ROWS", limit)
            state = _state()
            state.federation_engine = _Trino()
            await govern_action_rows(rows, fn, "reader", state)
            (text,) = state.federation_engine.sent
            sent.append(len(text))
        written, bound = sent
        assert bound <= written

    @pytest.mark.parametrize("shape", sorted(_SHAPES))
    async def test_composed_rows_are_no_longer_bound_than_written(self, shape, monkeypatch):
        kind, value = _SHAPES[shape]
        columns = [{"name": "id", "type": "bigint"}, {"name": "held", "type": kind}]
        monkeypatch.setitem(_COMMAND, "output_columns", columns)
        rows = [{"id": i, "held": value(i)} for i in range(10_000)]
        sent = []
        for limit in (10_000, 1000):
            tree, bound = await _put(
                rows, limit, monkeypatch, dialect="trino", yields=["id", "held"]
            )
            engine = _Trino()
            physical = engine.physical_tree(tree.sql(dialect="postgres"), generated=True)
            sent.append(len(engine.bound(physical, bound.values()).text))
        written, given = sent
        assert given <= written

    @pytest.mark.parametrize("nodes", ["ids", "lists"])
    async def test_nodes_put_beside_them_are_no_longer_bound_than_written(self, nodes, monkeypatch):
        """gds.util.asNode's, added to the rows as a JSON column."""
        monkeypatch.setitem(_COMMAND, "output_columns", [{"name": "id", "type": "bigint"}])
        rows = [{"id": i} for i in range(10_000)]
        one = [{"id": i, "label": "Pet", "properties": {"name": f'"{i}"'}} for i in range(10_000)]
        values = one if nodes == "ids" else [{"nodes": [n, n]} for n in one]
        sent = []
        for limit in (10_000, 1000):
            tree, bound = await _put(rows, limit, monkeypatch, dialect="trino", yields=["id"])
            source = tree.find(exp.Values) or tree.find(exp.Subquery)
            held = exp.column("id", table="_c", quoted=True)
            tree.append("expressions", as_node._added(held, source, "_node_id", values, bound))
            engine = _Trino()
            physical = engine.physical_tree(tree.sql(dialect="postgres"), generated=True)
            sent.append(len(engine.bound(physical, bound.values()).text))
            assert len(bound.rows) == (1 if limit == 1000 else 0)
        written, given = sent
        assert given <= written

    @pytest.mark.parametrize("nodes", ["ids", "lists"])
    @pytest.mark.parametrize("odd", [math.nan, "\ud800"])
    async def test_a_node_json_cannot_hold_as_a_document_is_not_lost(self, odd, nodes, monkeypatch):
        """Its text is given instead, for the engine to answer of as it does of a literal."""
        monkeypatch.setitem(_COMMAND, "output_columns", [{"name": "id", "type": "bigint"}])
        one: list = [{"id": i, "label": "Pet", "properties": {"v": i}} for i in range(1001)]
        one[7]["properties"]["v"] = odd
        one[9] = None
        values = one if nodes == "ids" else [n and {"nodes": [n, None]} for n in one]
        rows = [{"id": i} for i in range(1001)]
        tree, bound = await _put(rows, 1000, monkeypatch, dialect="trino", yields=["id"])
        held = exp.column("id", table="_c", quoted=True)
        as_node._added(held, tree.find(exp.Subquery), "_node_id", values, bound)
        (text,) = bound.rows.values()
        cells = given_rows.cells(text, 1)
        assert cells == [as_node._node_text(v) for v in values]
        said = trino_lowered(tree.sql(dialect="postgres"), generated=True).sql("trino")
        assert "JSON_PARSE(JSON_EXTRACT_SCALAR(_given._row, '$[1]')) AS \"_node_id\"" in said

    async def test_a_value_is_written_once(self, monkeypatch):
        tree, bound = await _put([_row(i) for i in range(1001)], 1000, monkeypatch, dialect="trino")
        physical = _Trino().physical_tree(tree.sql(dialect="postgres"), generated=True)
        text = _Trino().bound(physical, bound.values()).text
        assert len(bound.rows) == 1 and text.count("555-7") == 0
        assert text.count(f"[{7 * 2**40},") == 1

    @pytest.mark.parametrize(
        "held", ['1],["x"', "bare", "", {"k": math.nan}, '{"k": "\\ud800"}', "[1e999]"]
    )
    async def test_a_json_cell_that_is_no_document_is_written(self, held, monkeypatch):
        """It is never read as more of the value it would stand in."""
        rows = [*_ROWS, {**_ROWS[0], "held": held}]
        _, bound = await _put(rows, 0, monkeypatch, dialect="trino")
        assert bound.rows == {}

    async def test_a_json_cell_is_given_as_the_document_it_is(self, monkeypatch):
        rows = [{**_ROWS[0], "held": v} for v in (None, "null", {"k": ['"']}, "[1, 2]")]
        tree, bound = await _put(rows, 0, monkeypatch, dialect="trino")
        (text,) = bound.rows.values()
        assert [row[4] for row in json.loads(text)] == [None, [None], [{"k": ['"']}], [[1, 2]]]
        assert given_rows.cells(text, 4) == [None, "null", '{"k": ["\\""]}', "[1, 2]"]
        said = trino_lowered(tree.sql(dialect="postgres"), generated=True).sql("trino")
        assert "JSON_EXTRACT(JSON_EXTRACT(_given._row, '$[4]'), '$[0]')" in said


#: Each rule the engine reads over a column with no value in any row, and the column's type.
_ALL_NULL_RULES = [
    ("bigint", "h IS NULL OR h > 5", True),
    ("bigint", "coalesce(h, 0) + 1 = 1", True),
    ("bigint", "h > 5", False),
    ("integer", "h > 5", False),
    ("double", "h > 5", False),
    ("double", "h >= 0.1", False),
    ("numeric", "h > 5", False),
    ("numeric(10,2)", "h > 5", False),
    ("date", "h > DATE '2026-06-01'", False),
    ("boolean", "h IS NOT TRUE", True),
    ("varchar", "h LIKE 'x%'", False),
]


class TestAColumnWithNoValue:
    @pytest.mark.parametrize("count", [1000, 1001, 60_000])
    @pytest.mark.parametrize("missing", [False, True])
    @pytest.mark.parametrize(("kind", "rule", "kept"), _ALL_NULL_RULES)
    async def test_a_rule_reads_it_as_the_null_it_is(self, kind, rule, kept, missing, count):
        fn = {
            "name": "ranked",
            "domain_id": "sales",
            "visible_to": ["reader"],
            "output_columns": [
                {"name": "id", "type": "bigint"},
                {"name": "h", "type": kind, "visible_to": ["other"]},
            ],
        }
        state = _state()
        rules = RLSContext(rules={}, domain_rules={}, action_rules={"ranked": rule})
        state.rls_contexts = {"reader": rules}
        rows = [{"id": i} if missing else {"id": i, "h": None} for i in range(count)]
        answered, _ = await govern_action_rows(rows, fn, "reader", state)
        (ran,) = state.federation_engine.ran_statements
        assert len(ran.values) == (1 if count > given_rows.LITERAL_ROWS else 0)
        assert answered == ([{"id": i} for i in range(count)] if kept else [])


class TestTheAuditRecord:
    async def test_it_holds_none_of_the_rows(self, monkeypatch):
        """Neither a value the role is shown nor one hidden or masked is in the record's text."""
        recorded = []

        async def write_audit(pending, status, state, **said):
            recorded.append((pending, status, said))

        monkeypatch.setattr(pipeline, "write_audit", write_audit)
        fn = {
            "name": "ranked",
            "domain_id": "sales",
            "visible_to": ["reader"],
            "output_columns": [
                {"name": "id", "type": "bigint"},
                {"name": "shown", "type": "varchar"},
                {"name": "hidden", "type": "varchar", "visible_to": ["other"]},
                {"name": "ssn", "type": "varchar", "masks": [{"mask": _STARS}]},
            ],
        }
        rows = [
            {"id": i, "shown": f"seen-{i}", "hidden": f"secret-{i}", "ssn": f"number-{i}"}
            for i in range(given_rows.LITERAL_ROWS + 1)
        ]
        state = _state()
        with audit_identity_scope("alice", "http"):
            answered, _ = await govern_action_rows(rows, fn, "reader", state)
        assert answered[7] == {"id": 7, "shown": "seen-7", "ssn": "***"}
        ((pending, status, said),) = recorded
        assert status == 200 and said["row_count"] == len(rows)
        assert "$1" in pending.query_text and "_action_ranked" in pending.query_text
        for marker in ("seen-", "secret-", "number-"):
            assert marker not in repr(pending) and marker not in repr(said)
