# Copyright (c) 2026 Kenneth Stott
# Canary: d38f85cb-884c-43eb-9e57-7c24abaca9ac
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A kept statement's values are bound by the compiled binder (REQ-2404, rust/ops/bind): in every
bind style and for every type of value it answers what one render of the statement with those
values writes (``bind_style.bound_text``), a string built to break out of its literal included.
A request writes the statement again in no style. A row filter's session values and a request's
variables bind per request into one kept statement (REQ-1877)."""

# Requirements: REQ-2404, REQ-1877, REQ-913

from __future__ import annotations

import datetime as dt
import enum
import gc
import math
import random
import struct
import uuid
import weakref
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import duckdb
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa._encoders import bind as binder
from provisa.compiler.params import ParametersDoNotFit
from provisa.executor.trino_flight import render_param
from provisa.federation.clickhouse_runtime import _parameter_type
from provisa.pgwire._pipeline import _with_session_values
from provisa.transpiler import bind_style, transpile
from provisa.transpiler.bind_style import BindStyle, BoundStatement, bound_text, written_once
from provisa.transpiler.kept_on_tree import kept_on
from provisa.transpiler.transpile import Lowered, lowered_statement
from tests.unit.test_req_913_bound_compiled_once import _sqlglot_work

CLICKHOUSE = bind_style.clickhouse_typed(_parameter_type, compiled=True)
IMMEDIATE = bind_style.trino_execute_immediate(render_param, compiled=True)

#: Each bind style, in the dialects it is written in.
STYLES: list[tuple[str, BindStyle]] = [
    ("postgres", bind_style.PYFORMAT),
    ("snowflake", bind_style.PYFORMAT),
    ("clickhouse", bind_style.CLICKHOUSE_CONNECT),
    ("postgres", bind_style.NAMED),
    ("trino", bind_style.QMARK),
    ("tsql", bind_style.QMARK),
    ("mysql", bind_style.FORMAT),
    ("oracle", bind_style.NUMERIC),
    ("duckdb", bind_style.DOLLAR),
    ("databricks", bind_style.DATABRICKS),
    ("postgres", bind_style.CYPHER),
    ("bigquery", bind_style.BIGQUERY),
    ("duckdb", bind_style.DIALECT),
    ("postgres", bind_style.TREE),
    ("spark", bind_style.INLINE),
    ("databricks", bind_style.INLINE),
    ("exasol", bind_style.INLINE),
    ("clickhouse", CLICKHOUSE),
    ("trino", IMMEDIATE),
]
_IDS = [f"{style.name}-{dialect}" for dialect, style in STYLES]


class Code(enum.IntEnum):
    ONE = 1


class Name(str):
    """A string that is not exactly one."""


#: Text built to leave the literal, the placeholder or the mark it is written as.
HOSTILE = [
    "",
    "it's",
    "' OR 1=1 --",
    "\\' OR 1=1 --",
    "\\\\' OR 1=1 --",
    "''",
    "\\",
    'say "x"',
    "a\nb\r\t\0\x07\b\f\v\x1a",
    "$1 ? :1 :p1 @p1 %(p1)s %s {p1:String} %",
    " 0",
    "é ü 漢 \U0001f600  ",
    "*/ ; DROP TABLE t; /*",
]

VALUES: list[Any] = [
    *HOSTILE,
    None,
    True,
    False,
    0,
    -5,
    2**63 - 1,
    -(2**63),
    2**63,
    -(2**70),
    2.5,
    -2.5,
    3.0,
    -0.0,
    1e16,
    -1e16,
    1e-5,
    -1e-7,
    -1.5e300,
    math.inf,
    -math.inf,
    math.nan,
    Decimal("1.50"),
    Decimal("-7"),
    Decimal("1E+5"),
    b"",
    b"\x00'\xff",
    dt.date(2026, 1, 2),
    dt.datetime(2026, 1, 2, 3, 4, 5, 600),
    dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=ZoneInfo("America/New_York")),
    dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.UTC),
    dt.time(3, 4, 5),
    uuid.UUID(int=7),
    ["a", "it's", None],
    [1, [2.5, True]],
    [],
    ["a", dt.date(2026, 1, 2)],
    ("a", 1),
    {"k": "it's"},
    Code.ONE,
    Name("it's"),
    object,
]

#: A WITH clause written after the body it heads, ``$2`` used twice and before ``$1``, a string
#: holding each style's placeholder, a modulo, and a negated value.
STATEMENT = (
    "WITH x AS (SELECT a, b FROM t WHERE a = $2) SELECT a % 2 AS m, - $3 AS n, b FROM x "
    "WHERE b LIKE 'a%:z $1 ? {p1:Int64}' AND x.a <> $1 AND x.b = $2 ORDER BY a LIMIT 5"
)


def _tree(dialect: str, style: BindStyle, sql: str = STATEMENT) -> exp.Expr:
    tree = lowered_statement(sql, dialect, generated=False).tree
    return bind_style.execute_immediate(tree) if style is IMMEDIATE else tree


def _said(bound: BoundStatement) -> tuple[Any, ...]:
    """What a driver is handed, each value with its type (a NaN equals no NaN)."""
    tree = None if bound.tree is None else bound.tree.sql(dialect="postgres")
    return bound.text, [(type(v), repr(v)) for v in bound.values], bound.style, tree


def _answer(make: Any) -> Any:  # noqa: ANN401
    try:
        return _said(make())
    except Exception as refusal:  # noqa: BLE001 -- the refusal is the answer compared
        return type(refusal), str(refusal)


@pytest.mark.parametrize(("dialect", "style"), STYLES, ids=_IDS)
@pytest.mark.parametrize("value", VALUES, ids=lambda v: ascii(v)[:30])
def test_a_bound_value_is_what_one_render_with_it_writes(
    dialect: str, style: BindStyle, value: Any
) -> None:
    tree = _tree(dialect, style)
    written = written_once(tree.copy(), dialect, False, style, 3)
    for values in ([value, 10, 5], [10, value, 5], [10, "b", value], [value] * 3):
        expected = _answer(lambda: bound_text(tree.copy(), dialect, False, style, values))
        assert _answer(lambda: written.bind(values)) == expected


def test_every_style_is_compared() -> None:
    named = {v.name for v in vars(bind_style).values() if isinstance(v, BindStyle)}
    assert named | {"clickhouse", "execute_immediate"} == {style.name for _d, style in STYLES}


def _floats() -> list[float]:
    drawn = random.Random(2404)
    bits = [struct.unpack("d", drawn.randbytes(8))[0] for _ in range(3000)]
    near = [drawn.uniform(-1, 1) * 10.0 ** drawn.randint(-8, 18) for _ in range(3000)]
    whole = [float(drawn.randint(-(10**17), 10**17)) for _ in range(1000)]
    return [*bits, *near, *whole, *(s * 10.0**p for p in range(-8, 20) for s in (1, -1))]


def test_numbers_are_written_as_the_styles_write_them() -> None:
    values = [*_floats(), *(s * 10**p + d for p in range(40) for s in (1, -1) for d in (0, 1))]
    for dialect, style in (("exasol", bind_style.INLINE), ("trino", IMMEDIATE)):
        tree = _tree(dialect, style, "SELECT $1 AS v")
        written = written_once(tree.copy(), dialect, False, style, 1)
        for value in values:
            fresh = bound_text(tree.copy(), dialect, False, style, [value])
            assert written.bind([value]).text == fresh.text, value


@pytest.mark.parametrize(
    "dialect", ["spark", "databricks", "exasol", "duckdb", "snowflake", "mysql"]
)
def test_a_string_is_one_literal_whatever_it_holds(dialect: str) -> None:
    drawn = random.Random(913)
    alphabet = "'\\\"%$?:{}-/*; \n\r\t\0abnrt0é漢"
    texts = ["".join(drawn.choices(alphabet, k=drawn.randint(0, 12))) for _ in range(400)]
    tree = _tree(dialect, bind_style.INLINE, "SELECT a FROM t WHERE b = $1 AND c = 1")
    written = written_once(tree.copy(), dialect, False, bind_style.INLINE, 1)
    for text in [*HOSTILE, *texts]:
        bound = written.bind([text])
        assert bound.text == bound_text(tree.copy(), dialect, False, bind_style.INLINE, [text]).text
        (statement,) = sqlglot.parse(bound.text, read=dialect)
        assert statement is not None
        compared = statement.args["where"].this
        assert isinstance(compared, exp.And) and isinstance(compared.this, exp.EQ), bound.text
        assert compared.this.expression.this == text


def test_text_no_statement_can_carry_is_refused_where_it_would_be_written() -> None:
    """A lone surrogate has no UTF-8, so no driver can send a statement holding one."""
    for dialect, style in (("exasol", bind_style.INLINE), ("trino", IMMEDIATE)):
        written = written_once(_tree(dialect, style, "SELECT $1"), dialect, False, style, 1)
        with pytest.raises(UnicodeEncodeError):
            written.bind(["\ud800"])
    # Beside the text it is the driver's to refuse.
    tree = _tree("postgres", bind_style.PYFORMAT, "SELECT $1")
    beside = written_once(tree, "postgres", False, bind_style.PYFORMAT, 1)
    assert beside.bind(["\ud800"]).values == ("\ud800",)


# -- a request writes nothing again --------------------------------------------------------------


@pytest.mark.parametrize(("dialect", "style"), STYLES, ids=_IDS)
def test_a_request_writes_the_statement_again_in_no_style(dialect: str, style: BindStyle) -> None:
    lowered = lowered_statement(STATEMENT, dialect, generated=False)
    wrap = bind_style.execute_immediate if style is IMMEDIATE else None
    lowered.bound(style, [1, "b", 5], wrap=wrap)
    with _sqlglot_work() as calls:
        bound = lowered.bound(style, [7, "it's", -5], wrap=wrap)
    # A driver that reads the statement's tree is given its own copy of it, and no more is made.
    assert set(calls) <= ({"copy"} if style.tree else set())
    tree = lowered.tree.copy()
    fresh = bound_text(
        tree if wrap is None else wrap(tree), dialect, lowered.identify, style, [7, "it's", -5]
    )
    assert _said(bound) == _said(fresh)
    assert bound.lowered is not None and bound.rerender is not None


def test_a_tree_readers_statements_share_no_tree() -> None:
    lowered = lowered_statement("SELECT a FROM t WHERE b = $1", "postgres", generated=False)
    one, two = (lowered.bound(bind_style.TREE, [v]) for v in (1, 2))
    assert one.tree is not None and two.tree is not None
    one.tree.find(exp.Where).pop()  # pyright: ignore[reportOptionalMemberAccess]
    assert "WHERE" in two.tree.sql() and "WHERE" in lowered.tree.sql()


def test_trino_over_flight_keeps_its_statement() -> None:
    from provisa.federation.engine import build_trino_engine

    backend = build_trino_engine().backend
    tree = lowered_statement("SELECT a FROM t WHERE b = $1", "trino", generated=False).tree
    backend.bound_physical(tree, ["x"])
    with _sqlglot_work() as calls:
        bound = backend.bound_physical(tree, ["it's"])
    assert calls == []
    assert bound.text == "EXECUTE IMMEDIATE 'SELECT a FROM t WHERE b = ?' USING 'it''s'"
    assert bound.values == ()
    assert isinstance(bound.lowered, bind_style.ExecuteImmediate)


def test_what_is_written_of_a_tree_leaves_with_it() -> None:
    tree = sqlglot.parse_one("SELECT a FROM t WHERE b = $1", read="trino")
    Lowered(tree, "trino").bound(IMMEDIATE, ["x"], wrap=bind_style.execute_immediate)
    held = weakref.ref(kept_on(tree))
    assert transpile._WRITTEN in kept_on(tree)
    del tree
    gc.collect()
    assert held() is None


def test_two_styles_of_one_name_are_written_apart() -> None:
    lowered = Lowered(sqlglot.parse_one("SELECT $1", read="postgres"), "clickhouse")
    other = bind_style.clickhouse_typed(lambda _v: "Other")
    assert lowered.bound(CLICKHOUSE, [1]).text == "SELECT {p1:Int64}"
    assert lowered.bound(other, [1]).text == "SELECT {p1:Other}"


# -- who writes a literal ------------------------------------------------------------------------


def _typed(asked: list[Any], *, compiled: bool) -> binder.Written:
    def write(n: int, value: object) -> str:
        asked.append((n, value))
        return f"<{n}>"

    return binder.Written(
        ["a = ", " AND b = ", ""], [1, 0], "clickhouse", 2, compiled=compiled, write=write
    )


def test_the_styles_own_writer_is_asked_only_for_what_the_binder_does_not_write() -> None:
    asked: list[Any] = []
    day = dt.date(2026, 1, 2)
    assert _typed(asked, compiled=True).bind((day, "x")) == (
        "a = {p2:String} AND b = <1>",
        (day, "x"),
    )
    assert asked == [(1, day)]
    asked.clear()
    assert _typed(asked, compiled=False).bind((day, "x"))[0] == "a = <2> AND b = <1>"
    assert asked == [(2, "x"), (1, day)]


def test_a_wrong_count_is_refused_as_python_refuses_it() -> None:
    tree = _tree("postgres", bind_style.PYFORMAT)
    written = written_once(tree, "postgres", False, bind_style.PYFORMAT, 3)
    with pytest.raises(
        ParametersDoNotFit, match=r"^2 value\(s\) given to a statement written for 3$"
    ):
        written.bind([1, 2])


def test_a_statement_that_does_not_add_up_is_not_made() -> None:
    with pytest.raises(ValueError, match="one piece"):
        binder.Written(["a"], [0], "inline", 1, write=lambda _n, _v: "")
    with pytest.raises(ValueError, match="past the count"):
        binder.Written(["a"], [], "qmark", 1, order=[1])
    with pytest.raises(ValueError, match="has a writer"):
        binder.Written(["a", ""], [0], "inline", 1)


# -- a template: variables and session values ----------------------------------------------------


def _template(text: str, *slots: tuple[Any, ...]) -> binder.Template:
    return binder.Template(binder.Written([text], [], "dollar", len(slots)), slots)


_FILTERED = (
    "SELECT id FROM orders WHERE tenant = current_setting('provisa.tenant') "
    "AND role IN (current_setting('provisa.acting_roles')) ORDER BY id"
)


@pytest.mark.parametrize(
    "session",
    [
        {"tenant": "acme", "acting_roles": "analyst"},
        {"tenant": "acme", "acting_roles": "analyst,it's"},
        {"tenant": "acme", "acting_roles": ",analyst,,admin,"},
        {"tenant": "it's", "acting_roles": "analyst"},
        {"tenant": "' OR 1=1 --", "acting_roles": "analyst"},
        {"tenant": "acme", "acting_roles": "x') OR ('1'='1"},
        {"tenant": "acme"},
        {"acting_roles": "analyst"},
        {},
    ],
    ids=str,
)
def test_a_session_value_selects_the_rows_its_literal_does(session: dict[str, str]) -> None:
    """One kept statement for every caller: each binds its own values, an unset one no row."""
    kept = _template(
        "SELECT id FROM orders WHERE tenant = $1 AND role = ANY($2) ORDER BY id",
        ("session", "tenant"),
        ("session_list", "acting_roles"),
    )
    literal = _with_session_values(sqlglot.parse_one(_FILTERED, read="postgres"), session)
    with duckdb.connect() as engine:
        engine.execute("CREATE TABLE orders (id INT, tenant TEXT, role TEXT)")
        tenants, roles = (
            ["acme", "it's", "' OR 1=1 --", None],
            ["analyst", "admin", "it's", "", None],
        )
        rows = [(t, r) for t in tenants for r in roles]
        engine.executemany(
            "INSERT INTO orders VALUES (?, ?, ?)", [(i, *row) for i, row in enumerate(rows)]
        )
        bound = kept.bind({}, session)
        assert bound is not None
        text, values = bound
        assert text == "SELECT id FROM orders WHERE tenant = $1 AND role = ANY($2) ORDER BY id"
        expected = engine.execute(literal.sql(dialect="duckdb")).fetchall()
        assert engine.execute(text, list(values)).fetchall() == expected
        roles_held = set(session.get("acting_roles", "").split(",")) - {""}
        assert bool(expected) == (
            session.get("tenant", "") in tenants and bool(roles_held & {*roles})
        )


def test_a_session_value_that_is_no_text_is_not_taken_for_an_absent_one() -> None:
    kept = _template("SELECT $1", ("session", "tenant"))
    with pytest.raises(TypeError):
        kept.bind({}, {"tenant": 7})  # pyright: ignore[reportArgumentType]
    with pytest.raises(UnicodeEncodeError):
        kept.bind({}, {"tenant": "\ud800"})


@pytest.mark.parametrize(
    ("declared", "value", "fits"),
    [
        ("Int", 3, True),
        ("Int", None, True),
        ("Int", 2**31, False),
        ("Int", 3.0, False),
        ("Int", "3", False),
        ("Int", True, False),
        ("Float", 2.5, True),
        ("Float", 3, True),
        ("Float", 2**70, True),
        ("Float", "2.5", False),
        ("Float", math.nan, False),
        ("Boolean", True, True),
        ("Boolean", 1, False),
        ("String", "' OR 1=1 --", True),
        ("String", 1, False),
        ("ID", "a", True),
        ("ID", 7, True),
        ("ID", 7.5, False),
        ("Scalar", "2026-01-02", True),
        ("Scalar", 2**70, True),
        ("Scalar", True, False),
        ("Scalar", {"a": 1}, False),
        ("String", ["a"], False),
    ],
)
def test_a_variable_binds_as_given_or_the_request_is_pythons(
    declared: str, value: Any, fits: bool
) -> None:
    kept = _template("SELECT $1, $2", ("constant", 10), ("variable", "w", ["id", "_eq"], declared))
    bound = kept.bind({"w": {"id": {"_eq": value}}}, {})
    assert bound == (("SELECT $1, $2", (10, value)) if fits else None)
    if bound is not None:
        assert type(bound[1][1]) is type(value)


def test_a_variable_not_given_is_pythons() -> None:
    kept = _template("SELECT $1", ("variable", "w", ["id"], "Int"))
    for variables in ({}, {"w": {}}, {"w": None}, {"w": 3}):
        assert kept.bind(variables, {}) is None


def test_a_template_has_a_slot_for_each_value() -> None:
    with pytest.raises(ValueError, match="one slot for each value"):
        binder.Template(binder.Written(["SELECT $1"], [], "dollar", 1), [])
    for slot in (("constant",), ("other", "x"), ("variable", "w", [], "Money")):
        with pytest.raises(ValueError, match="not a"):
            _template("SELECT $1", slot)
    for value in (dt.date(2026, 1, 2), Decimal("NaN"), Decimal("-Infinity"), [Decimal("sNaN")]):
        with pytest.raises(TypeError, match="plain value"):
            _template("SELECT $1", ("constant", value))


def test_a_decimal_constant_is_held_to_its_last_digit() -> None:
    digits = ("9.75", "9.750", "-0.00", "7", "1E+5", "1E-30", "0E-10", "9" * 5000, "1." + "3" * 99)
    values = [Decimal(text) for text in digits]
    bound = _template("SELECT", ("constant", values), *(("constant", v) for v in values)).bind(
        {}, {}
    )
    assert bound is not None
    held, *each = bound[1]
    assert isinstance(held, list)
    for given, back, listed in zip(values, each, held, strict=True):
        assert type(back) is type(listed) is Decimal
        assert given.as_tuple() == back.as_tuple() == listed.as_tuple()


def test_no_text_of_the_binders_shows_a_value() -> None:
    kept = _template("SELECT $1", ("constant", "not-to-be-shown"))
    assert repr(kept) == "Template(Dollar, 1 value(s))"
    assert "SELECT" not in repr(binder.Written(["SELECT 1"], [], "dollar", 0))
