# Copyright (c) 2026 Kenneth Stott
# Canary: e9b2f884-ad2a-4658-909a-c0c6e82c85cf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-205 (amended 2026-11-19): a stored procedure registered as a command is called in its
source's own form, never as SELECT * FROM, its arguments bound; it answers the result set it
returns, else its OUT parameters as one row, else nothing."""

# Requirements: REQ-205

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from provisa.api.admin.actions_router import FunctionInput, _as_stored_procedure
from provisa.api.admin.introspect import DiscoveredRoutine, RoutineArg
from provisa.api.errors import ApiError
from provisa.compiler.function_gen import build_function_sql
from provisa.core.models import Function
from provisa.core.procedure import ProcedureParameter
from provisa.executor.drivers.jdbc_source import _jdbc_procedures
from provisa.executor.drivers.procedures import run_on_cursor
from provisa.executor.function_dispatch import dispatch_function
from provisa.executor.pool import SourcePool
from provisa.executor.result import QueryResult
from provisa.otel_compat import MemoryUdfTraceSink
from provisa.transpiler.bind_style import FORMAT, NUMERIC, PYFORMAT, QMARK
from provisa.transpiler.procedure_call import procedure_call

# An OUT parameter stands between the two that take a value.
_PARAMETERS = [
    {"name": "order_id", "mode": "in", "type": "int"},
    {"name": "total", "mode": "out", "type": "decimal(10, 2)"},
    {"name": "note", "mode": "inout", "type": "varchar(20)"},
]
_STYLES = {
    "postgres": PYFORMAT,
    "mysql": FORMAT,
    "db2": QMARK,
    "tsql": QMARK,
    "oracle": NUMERIC,
}


def _command(**over) -> dict:
    return {
        "name": "closeOrder",
        "source_id": "s1",
        "schema_name": "shop",
        "function_name": "close_order",
        "kind": "mutation",
        "returns": "",
        "impl_kind": "source_procedure",
        "binding": {"procedure": _PARAMETERS},
        "arguments": [{"name": "order_id", "type": "Int"}, {"name": "note", "type": "String"}],
        **over,
    }


class _Driver:
    """A connected driver that records the calls it is handed, each written for its style."""

    def __init__(self, dialect: str) -> None:
        self.bind_style = _STYLES[dialect]
        self.ran: list[tuple[str, list]] = []
        self.outputs: list[tuple[int, str]] = []

    async def call_procedure(self, call):
        last = call.last(self.bind_style)
        statements = [*call.first(self.bind_style), call.statement(self.bind_style)]
        for statement in [*statements, *([last] if last is not None else [])]:
            self.ran.append((statement.text, list(statement.values)))
        self.outputs = [(o.index, o.name) for o in call.outputs]
        return QueryResult(rows=[(5, "ok")], column_names=["total", "note"])


async def _dispatched(dialect: str, command: dict, args: dict) -> tuple[list[dict], _Driver]:
    pool, driver = SourcePool(), _Driver(dialect)
    await pool.add_driver("s1", driver, dialect, made_at=0)
    state = SimpleNamespace(
        roles={"ops": {"id": "ops", "capabilities": []}},
        source_pools=pool,
        udf_trace_sink=MemoryUdfTraceSink(),
        minted_sessions=[],
    )
    return await dispatch_function(command, args, state, "ops"), driver


_FORMS = {
    "postgres": [
        (
            'CALL "shop"."close_order"(CAST(%(p1)s AS INT), CAST(NULL AS DECIMAL(10, 2)), '
            "CAST(%(p2)s AS VARCHAR(20)))",
            [7, "x"],
        )
    ],
    "mysql": [
        ("SET @provisa_out3 = %s", ["x"]),
        ("CALL `shop`.`close_order`(%s, @provisa_out2, @provisa_out3)", [7]),
        ("SELECT @provisa_out2 AS `total`, @provisa_out3 AS `note`", []),
    ],
    "db2": [('CALL "shop"."close_order"(?, ?, ?)', [7, None, "x"])],
    "tsql": [
        (
            "DECLARE @provisa_out2 NUMERIC(10, 2), @provisa_out3 VARCHAR(20)\n"
            "SELECT @provisa_out3 = ?\n"
            "EXEC [shop].[close_order] ?, @provisa_out2 OUTPUT, @provisa_out3 OUTPUT\n"
            "SELECT @provisa_out2 AS [total], @provisa_out3 AS [note]",
            ["x", 7],
        )
    ],
    "oracle": [('BEGIN "shop"."close_order"(:1, :2, :3); END;', [7, None, "x"])],
}


@pytest.mark.asyncio
@pytest.mark.parametrize("dialect", sorted(_FORMS))
@pytest.mark.parametrize(
    "args",
    [{"order_id": 7, "note": "x"}, {"note": "x", "order_id": 7}, {"a0": 7, "a1": "x"}],
    ids=["by name", "by name, out of order", "by position"],
)
async def test_a_procedure_is_called_in_its_sources_form(dialect, args):
    rows, driver = await _dispatched(dialect, _command(), args)
    assert driver.ran == _FORMS[dialect]
    bound_by_the_driver = [(1, "total"), (2, "note")] if dialect in ("db2", "oracle") else []
    assert driver.outputs == bound_by_the_driver
    assert rows == [{"total": 5, "note": "ok"}]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "dialect,text",
    [
        ("postgres", 'CALL "shop"."purge"()'),
        ("mysql", "CALL `shop`.`purge`()"),
        ("db2", 'CALL "shop"."purge"()'),
        ("tsql", "EXEC [shop].[purge]"),
        ("oracle", 'BEGIN "shop"."purge"(); END;'),
    ],
)
async def test_a_procedure_with_no_parameters(dialect, text):
    command = _command(function_name="purge", binding={"procedure": []}, arguments=[])
    _rows, driver = await _dispatched(dialect, command, {})
    assert driver.ran == [(text, [])]


@pytest.mark.asyncio
async def test_an_argument_is_never_part_of_the_text():
    hostile = "x'); DROP TABLE orders; --"
    for dialect in _FORMS:
        _rows, driver = await _dispatched(dialect, _command(), {"order_id": 7, "note": hostile})
        assert not any("DROP" in text for text, _values in driver.ran)
        assert any(hostile in values for _text, values in driver.ran)


@pytest.mark.asyncio
async def test_an_inout_argument_left_out_starts_null_and_an_in_one_is_refused():
    _rows, driver = await _dispatched("mysql", _command(), {"order_id": 7})
    assert driver.ran[0] == ("SET @provisa_out3 = %s", [None])
    with pytest.raises(ApiError, match="needs argument 'order_id'"):
        await _dispatched("mysql", _command(), {"note": "x"})


@pytest.mark.asyncio
async def test_a_value_is_bound_as_its_arguments_type():
    """A JSON request's date is text, which Oracle and Db2 take for no date."""
    parameters = [
        {"name": n, "mode": "in", "type": t} for n, t in (("on", "DATE"), ("doc", "JSON"))
    ]
    command = _command(
        binding={"procedure": parameters},
        arguments=[{"name": "on", "type": "Date"}, {"name": "doc", "type": "JSON"}],
    )
    _rows, driver = await _dispatched("db2", command, {"on": "2026-11-19", "doc": {"a": 1}})
    assert driver.ran == [('CALL "shop"."close_order"(?, ?)', [date(2026, 11, 19), '{"a": 1}'])]
    with pytest.raises(ApiError, match="parameter 'on' takes a value of type Date"):
        await _dispatched("db2", command, {"on": "soon", "doc": None})


@pytest.mark.asyncio
async def test_an_exact_number_keeps_every_digit():
    parameters = [{"name": "id", "mode": "in", "type": "NUMBER"}]
    command = _command(
        binding={"procedure": parameters}, arguments=[{"name": "id", "type": "Float"}]
    )
    _rows, driver = await _dispatched("oracle", command, {"id": 2**53 + 1})
    ((_text, (bound,)),) = driver.ran
    assert bound == Decimal(2**53 + 1)
    assert isinstance(bound, Decimal)


@pytest.mark.asyncio
async def test_a_source_with_no_procedure_call_refuses_it():
    pool = SourcePool()
    await pool.add_driver("s1", _Driver("mysql"), "snowflake", made_at=0)
    state = SimpleNamespace(source_pools=pool, udf_trace_sink=None, minted_sessions=[])
    with pytest.raises(ApiError, match="not called on a snowflake source"):
        await dispatch_function(_command(), {"order_id": 7}, state, "ops")


def test_a_procedure_is_never_selected_from():
    command = _declared()
    with pytest.raises(ValueError, match="it is called, never selected from"):
        build_function_sql(command, [7, "x"])


# -- what the command may declare -------------------------------------------------------------------


def _declared(**over) -> Function:
    fields = {k: v for k, v in _command(**over).items() if k != "schema_name"}
    return Function(**fields, schema="shop")


def test_a_procedure_is_a_mutation():
    assert _declared().kind == "mutation"
    with pytest.raises(ValidationError, match="a stored procedure is a mutation"):
        _declared(kind="query")


def test_its_arguments_are_its_input_parameters():
    _declared(arguments=[{"name": "order_id", "type": "Int"}])  # an INOUT one may be left out
    with pytest.raises(ValidationError, match="order_id"):
        _declared(arguments=[])
    with pytest.raises(ValidationError, match="total"):
        _declared(arguments=[{"name": "order_id", "type": "Int"}, {"name": "total", "type": "Int"}])


# -- what it answers, on a DB-API cursor ------------------------------------------------------------


class _Cursor:
    """A DB-API cursor whose every ``execute`` answers the next of ``answers``: a list of results,
    each (names, rows) or None for a count of changed rows."""

    def __init__(self, *answers: list) -> None:
        self._answers = list(answers)
        self._results: list = []
        self.ran: list[str] = []
        self.failing_last = False

    def execute(self, text, _values=None):
        self.ran.append(text)
        self._results = list(self._answers.pop(0))
        self._rows = list(self._results[0][1]) if self._results and self._results[0] else []

    def callproc(self, name, values):
        self.execute(name)
        return ["left" if v is None else v for v in values]

    @property
    def description(self):
        at = self._results[0] if self._results else None
        return [(n,) for n in at[0]] if at else None

    def fetchmany(self, size):
        rows, self._rows = self._rows[:size], self._rows[size:]
        return rows

    def nextset(self):
        self._results = self._results[1:]
        if not self._results and self.failing_last:
            raise RuntimeError("the procedure's last statement failed")
        self._rows = list(self._results[0][1]) if self._results and self._results[0] else []
        return bool(self._results)


def _call(dialect: str, parameters=_PARAMETERS, given=None):
    declared = tuple(ProcedureParameter(**p) for p in parameters)
    return procedure_call(
        dialect, "shop", "close_order", declared, {"order_id": 7} if given is None else given
    )


def test_a_returned_result_set_is_the_answer_past_counts_of_changed_rows():
    cursor = _Cursor([], [None, (["id"], [(1,), (2,)]), (["other"], [(9,)])])
    result = run_on_cursor(cursor, _call("mysql"), FORMAT)
    assert (result.column_names, result.rows) == (["id"], [(1,), (2,)])
    assert len(cursor.ran) == 2  # its OUT variables are not read


def test_without_one_its_out_parameters_are_one_row():
    cursor = _Cursor([], [None], [(["total", "note"], [(5, None)])])
    result = run_on_cursor(cursor, _call("mysql"), FORMAT)
    assert (result.column_names, result.rows) == (["total", "note"], [(5, None)])


def test_without_either_the_answer_is_empty():
    result = run_on_cursor(_Cursor([None]), _call("tsql", _PARAMETERS[:1]), QMARK)
    assert (result.column_names, result.rows) == ([], [])


def test_db2_gives_its_out_parameters_back_from_the_call():
    result = run_on_cursor(_Cursor([]), _call("db2"), QMARK)
    assert (result.column_names, result.rows) == (["total", "note"], [("left", "left")])


def test_a_statement_failing_after_the_first_result_set_is_told():
    cursor = _Cursor([(["id"], [(1,)])])
    cursor.failing_last = True
    with pytest.raises(RuntimeError, match="last statement failed"):
        run_on_cursor(cursor, _call("tsql"), QMARK)


class _Variable:
    def __init__(self, left) -> None:
        self.given, self._left = None, left

    def setvalue(self, _at, value):
        self.given = value

    def getvalue(self):
        return self._left


class _OracleConnection:
    """An oracledb connection's surface: a cursor that is its own context manager."""

    def __init__(self, left: list, returned: list) -> None:
        self._left, self._returned = list(left), returned
        self.variables: list[_Variable] = []
        self.ran: list = []

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return None

    def var(self, _kind, _size):
        self.variables.append(_Variable(self._left.pop(0)))
        return self.variables[-1]

    def execute(self, text, bound=None):
        self.ran.append((text, bound))

    def getimplicitresults(self):
        return self._returned


_ORACLE_PARAMETERS = [
    {"name": "ORDER_ID", "mode": "in", "type": "NUMBER"},
    {"name": "TOTAL", "mode": "out", "type": "NUMBER"},
    {"name": "NOTE", "mode": "inout", "type": "VARCHAR2"},
]


def test_oracle_binds_a_variable_for_each_out_parameter():
    oracle = pytest.importorskip("provisa.executor.drivers.oracle")
    call = _call("oracle", _ORACLE_PARAMETERS, {"ORDER_ID": 7, "NOTE": "x"})
    conn = _OracleConnection([5, "closed"], [])
    result = oracle.call_block(conn, call)
    ((text, bound),) = conn.ran
    assert text == 'BEGIN "shop"."close_order"(:1, :2, :3); END;'
    assert bound == [7, *conn.variables]
    assert [v.given for v in conn.variables] == [None, "x"]
    assert (result.column_names, result.rows) == (["TOTAL", "NOTE"], [(5, "closed")])


def test_oracle_answers_the_result_set_a_procedure_hands_back():
    oracle = pytest.importorskip("provisa.executor.drivers.oracle")
    returned = _Cursor([(["ID"], [(1,)])])
    returned.execute("")
    call = _call("oracle", _ORACLE_PARAMETERS, {"ORDER_ID": 7})
    result = oracle.call_block(_OracleConnection([5, None], [returned]), call)
    assert (result.column_names, result.rows) == (["id"], [(1,)])


# -- registration -----------------------------------------------------------------------------------


def _routine(*parameters: ProcedureParameter, procedure: bool = True) -> DiscoveredRoutine:
    return DiscoveredRoutine(
        schema_name="shop",
        routine_name="close_order",
        kind="mutation",
        returns_setof=False,
        arguments=[RoutineArg(p.name, "Int") for p in parameters if p.takes_value],
        procedure=parameters if procedure else None,
    )


_ID = ProcedureParameter("order_id", "in", "integer")
_TOTAL = ProcedureParameter("total", "out", "numeric")


def _offered(monkeypatch, *routines: DiscoveredRoutine) -> None:
    from provisa.api import app

    pools = SimpleNamespace(now=lambda _reason: None)
    state = SimpleNamespace(source_types={"s1": "postgresql"}, source_pools=pools)
    monkeypatch.setattr(app, "state", state)
    monkeypatch.setattr(
        "provisa.api.admin.introspect.native_routines", AsyncMock(return_value=list(routines))
    )


def _sent(**over) -> FunctionInput:
    given = {"name": "closeOrder", "sourceId": "s1", "schemaName": "shop", "outputColumns": []}
    return FunctionInput(**{**given, "functionName": "close_order", "kind": "query", **over})


@pytest.mark.asyncio
async def test_registering_a_procedure_takes_its_shape_from_the_catalog(monkeypatch):
    _offered(monkeypatch, _routine(_ID, _TOTAL))
    body = _sent()
    await _as_stored_procedure(body)
    assert body.kind == "mutation"
    assert body.arguments == [{"name": "order_id", "type": "Int"}]
    assert [p["name"] for p in body.binding["procedure"]] == ["order_id", "total"]
    assert body.outputColumns is None  # an empty list is a VOID command, which answers nothing


@pytest.mark.asyncio
async def test_registering_a_function_leaves_it_a_function(monkeypatch):
    _offered(monkeypatch, _routine(_ID, procedure=False))
    body = _sent(binding={"procedure": []})
    await _as_stored_procedure(body)
    assert (body.kind, body.binding, body.outputColumns) == ("query", {}, [])


@pytest.mark.asyncio
async def test_a_routine_the_catalog_does_not_list_is_left_as_sent(monkeypatch):
    _offered(monkeypatch)
    body = _sent(kind="mutation", binding={"procedure": _PARAMETERS})
    await _as_stored_procedure(body)
    assert body.binding == {"procedure": _PARAMETERS}


@pytest.mark.asyncio
async def test_an_overload_is_told_by_its_argument_names(monkeypatch):
    _offered(monkeypatch, _routine(_ID), _routine(_TOTAL))
    body = _sent(arguments=[{"name": "order_id", "type": "Int"}])
    await _as_stored_procedure(body)
    assert [p["name"] for p in body.binding["procedure"]] == ["order_id"]
    with pytest.raises(ApiError, match="more than one routine named 'close_order'"):
        await _as_stored_procedure(_sent(arguments=[{"name": "other", "type": "Int"}]))


# -- a jdbc: source's listing -----------------------------------------------------------------------


class _Listed:
    """A JDBC result set over ``rows``, each a mapping of its columns."""

    def __init__(self, *rows: dict) -> None:
        self._rows, self._at = rows, -1

    def next(self):
        self._at += 1
        return self._at < len(self._rows)

    def getString(self, column):
        return self._rows[self._at][column]

    getInt = getString

    def getMetaData(self):
        labels = list(self._rows[0])
        return SimpleNamespace(
            getColumnCount=lambda: len(labels), getColumnLabel=lambda at: labels[at - 1]
        )

    def close(self):
        return None


def _listed(name: str, schema: str = "A_B", **over) -> dict:
    return {"PROCEDURE_SCHEM": schema, "PROCEDURE_NAME": name, "REMARKS": None, **over}


def _column(name: str, parameter: str, kind: int, schema: str = "A_B", **over) -> dict:
    sized = {"TYPE_NAME": "INTEGER", "PRECISION": 10, "SCALE": 0}
    given = {"COLUMN_NAME": parameter, "COLUMN_TYPE": kind, **sized}
    return {"PROCEDURE_SCHEM": schema, "PROCEDURE_NAME": name, **given, **over}


def test_jdbc_overloads_and_look_alike_schemas_are_kept_apart():
    procedures = _Listed(
        _listed("P", SPECIFIC_NAME="S1"),
        _listed("P", SPECIFIC_NAME="S2"),
        _listed("P", "AXB", SPECIFIC_NAME="S3"),  # A_B is a pattern AXB is of
    )
    columns = _Listed(
        _column("P", "ONE", 1, SPECIFIC_NAME="S1"),
        _column("P", "TWO", 4, SPECIFIC_NAME="S2"),
        _column("P", "ROW", 3, SPECIFIC_NAME="S2"),  # a column of its result set
        _column("P", "OTHER", 1, "AXB", SPECIFIC_NAME="S3"),
    )
    md = SimpleNamespace(
        getProcedures=lambda *_a: procedures, getProcedureColumns=lambda *_a: columns
    )
    assert _jdbc_procedures(md, "A_B") == [
        ("S1", "P", None, "ONE", "IN", "INTEGER", 10, 10, 0),
        ("S2", "P", None, "TWO", "OUT", "INTEGER", 10, 10, 0),
    ]


def test_a_tsql_drivers_numbered_names_are_read_as_the_names():
    md = SimpleNamespace(
        getProcedures=lambda *_a: _Listed(_listed("close_order;1"), _listed("purge;1")),
        getProcedureColumns=lambda *_a: _Listed(
            _column("close_order;1", "@RETURN_VALUE", 5), _column("close_order;1", "@total", 2)
        ),
    )
    assert _jdbc_procedures(md, "A_B") == [
        ("close_order;1", "close_order", None, "@total", "INOUT", "INTEGER", 10, 10, 0),
        ("purge;1", "purge", None, None, None, None, None, None, None),
    ]
