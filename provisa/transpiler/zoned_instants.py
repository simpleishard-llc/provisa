# Copyright (c) 2026 Kenneth Stott
# Canary: 3f9b6e20-71ac-4c58-92d4-e5a10c7d8b46
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What PostgreSQL reads of a timestamptz in the session's zone, on the engines that do not (REQ-2171).

Telling Trino or ClickHouse the zone does not move an instant: a Trino value carries its own zone,
and ClickHouse's toHour, toDate, dateTrunc and toString go by the column's. So the zone is written
into each of c::text, c::date, extract and date_trunc as the statement is transpiled, and a transpiled
form belongs to the zone it was written for (``zone_cache_key``). On UTC only the text is written,
whose engine form is not PostgreSQL's, and on ClickHouse the date and the start of a unit as well:
its own are a Date and a DateTime, which reach Arrow as counts of days and seconds.

Which values are instants is the value's type, which the engine knows and the statement's text does
not say, so each form asks the engine (typeof, toTypeName). A branch not taken must still type
check, so the instant is reached through its text, which every type has. Each engine reads what it
holds with no zone as a plain timestamp, written as it is.

to_json of an instant on Trino is written here, where the statement says the value is one (a cast
to timestamptz, as the compiler states a registered column's type, or the clock): PostgreSQL's
text of it as a JSON string. Trino refuses a cast of an instant to JSON while it types the
statement, which no branch can avoid, so an instant the statement does not say is one is refused by
name there (trino_flight), and one it says is inside an array or a row is refused by name here,
as is one json_agg or json_build_object reads: Trino's forms of them cast it to JSON too.
ClickHouse has no form of to_json."""

# Requirements: REQ-2171

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

import sqlglot.expressions as exp

from provisa.transpiler.form_templates import fill

from provisa.core.pg_error import PostgresError
from provisa.pgwire import function_types
from provisa.core.session_time_zone import (
    StatementZone,
    clickhouse_spelling,
    current_zone,
    refused_zone,
    trino_spelling,
)

_MARKED = "provisa_"
_TEXT_CALLS = frozenset({"replace", "regexp_replace", "substr", "trim", "lower", "upper"})
_NO_INSTANT = (
    exp.Literal,
    exp.Null,
    exp.Boolean,
    exp.Placeholder,
    exp.Parameter,
    exp.Interval,
    exp.DPipe,
    exp.Concat,
    exp.Lower,
    exp.Upper,
    exp.Substring,
    exp.Trim,
    exp.Replace,
)
_MENTIONED = re.compile(
    r"::|\b(?:CAST|EXTRACT|DATE_PART|DATE_TRUNC|DATE|TO_JSONB?|JSON_AGG|JSONB?_BUILD_OBJECT)\b",
    re.IGNORECASE,
)
_TEXTS = (exp.DataType.Type.TEXT, exp.DataType.Type.VARCHAR)
_JSON_CALLS = frozenset({"to_json", "to_jsonb"})
#: A json or jsonb function's answer is never an instant: its text is jsonb_out's to refuse.
_JSON_PREFIXES = ("json", "to_json")
_JSON_OBJECTS = frozenset({"json_build_object", "jsonb_build_object"})
_DAY = (exp.DataType.Type.DATE,)
#: What a zone cannot move: a count of seconds since the epoch, and a unit no offset is a part of.
_NOT_ZONED_PARTS = frozenset({"EPOCH"})
_NOT_ZONED_UNITS = frozenset(
    {"SECOND", "MILLISECOND", "MILLISECONDS", "MICROSECOND", "MICROSECONDS"}
)


_CH, _TRINO = "clickhouse", "trino"


def _ch(written: str, **holes: exp.Expr) -> exp.Expr:
    return fill(written, dialect=_CH, **holes)


def _tr(written: str, **holes: exp.Expr) -> exp.Expr:
    return fill(written, dialect=_TRINO, **holes)


def _clickhouse_declared(v: exp.Expr) -> exp.Expr:
    """The zone ``v``'s type declares, empty where it declares none: its type name's first quoted
    part. Not ClickHouse's extract(), which the function forms read as PostgreSQL's and refuse."""
    return _ch("arrayElement(splitByChar('''', toTypeName(__v)), 2)", v=v)


def _clickhouse_local(v: exp.Expr, zone: str) -> exp.Expr:
    return _ch(
        "toTimeZone(parseDateTime64BestEffortOrNull(toString(__v), 6, "
        "if(__declared = '', 'UTC', __declared)), __zone)",
        v=v,
        declared=_clickhouse_declared(v),
        zone=exp.Literal.string(zone),
    )


def _clickhouse_two_digits(count: exp.Expr) -> exp.Expr:
    return _ch("substring(toString(100 + __count), 2)", count=count)


def _clickhouse_offset(local: exp.Expr) -> exp.Expr:
    """The local instant's offset as PostgreSQL writes it: +HH, +HH:MM or +HH:MM:SS. From its count
    of seconds, not formatDateTime, which the function forms read as to_char and refuse."""
    seconds = _ch("timeZoneOffset(__local)", local=local)
    whole = _ch("abs(__seconds)", seconds=seconds)
    return _ch(
        "concat(if(__seconds < 0, '-', '+'), __hours, "
        "if(__whole % 3600 = 0, '', concat(':', __minutes)), "
        "if(__whole % 60 = 0, '', concat(':', __secs)))",
        seconds=seconds,
        whole=whole,
        hours=_clickhouse_two_digits(_ch("intDiv(__whole, 3600)", whole=whole)),
        minutes=_clickhouse_two_digits(_ch("intDiv(__whole % 3600, 60)", whole=whole)),
        secs=_clickhouse_two_digits(_ch("__whole % 60", whole=whole)),
    )


def _clickhouse_text(local: exp.Expr) -> exp.Expr:
    wall = _ch(r"replaceRegexpOne(toString(__local), '([.][0-9]*[1-9])0+$', '\\1')", local=local)
    return _ch(
        "concat(replaceRegexpOne(__wall, '[.]0+$', ''), __offset)",
        wall=wall,
        offset=_clickhouse_offset(local),
    )


def _trino_wall(local: exp.Expr) -> exp.Expr:
    """The local instant's date and time, its fraction's trailing zeros dropped."""
    wall = _tr(
        "regexp_replace(CAST(CAST(__local AS TIMESTAMP(6)) AS VARCHAR), "
        "'([.][0-9]*[1-9])0+$', '$1')",
        local=local,
    )
    return _tr("regexp_replace(__wall, '[.]0+$', '')", wall=wall)


def _trino_text(local: exp.Expr) -> exp.Expr:
    offset = _tr("regexp_replace(format_datetime(__local, 'ZZ'), '^Z$', '+00')", local=local)
    return _tr(
        "concat(__wall, regexp_replace(__offset, ':00$', ''))",
        wall=_trino_wall(local),
        offset=offset,
    )


def _trino_json(local: exp.Expr) -> exp.Expr:
    """to_json's text of the instant: the T, and an offset's minutes, as a JSON string."""
    offset = _tr("regexp_replace(format_datetime(__local, 'ZZ'), '^Z$', '+00:00')", local=local)
    return _tr(
        "json_parse(concat('\"', replace(__wall, ' ', 'T'), __offset, '\"'))",
        wall=_trino_wall(local),
        offset=offset,
    )


def _trino_trunc(v: exp.Expr, local: exp.Expr, unit: str, _zone: str) -> exp.Expr:
    """The session's start of ``unit``, as a value of ``v``'s own type: the other branch has that
    type, and one a date or a timestamp reads must not come back an instant."""
    return _tr(
        "date_add('second', date_diff('second', date_trunc('second', __local), "
        "date_trunc(__unit, __local)), date_trunc('second', __v))",
        v=v,
        local=local,
        unit=exp.Literal.string(unit),
    )


#: The units Trino's date_trunc has none of: a value held to the microsecond is its own start of a
#: microsecond, in any zone, as PostgreSQL answers.
_TRINO_OWN_START = frozenset({"MICROSECOND", "MICROSECONDS"})


def _trino_plain_trunc(v: exp.Expr, unit: str) -> exp.Expr | None:
    return v if unit in _TRINO_OWN_START else None


@dataclass(frozen=True)
class _Engine:
    """An engine's reading of a value ``v``: whether it is an instant; the instant in a zone; and
    of that local instant its text and date, and of ``v`` the start of a unit in that zone; and
    whether its own date and start of a unit are written on UTC too. ``plain_trunc`` is the start
    of a unit of a ``v`` that is no instant, None where the engine's own form answers."""

    name: str
    spelling: Callable[[StatementZone], str | None]
    is_instant: Callable[[exp.Expr], exp.Expr]
    local: Callable[[exp.Expr, str], exp.Expr]
    text: Callable[[exp.Expr], exp.Expr]
    day: Callable[[exp.Expr], exp.Expr]
    trunc: Callable[[exp.Expr, exp.Expr, str, str], exp.Expr]
    plain_trunc: Callable[[exp.Expr, str], exp.Expr | None]
    own_day_differs: bool


#: A unit shorter than a minute, in microseconds: its start is the instant's count floored, in any
#: zone, as no zone's offset has a part shorter than a second (the tz database and ClickHouse hold
#: offsets in whole seconds), so no offset can move it. ClickHouse's dateTrunc and toStartOfSecond,
#: as sqlglot writes them, are a DateTime, which drops the fraction and reaches Arrow as a count of
#: seconds; and ClickHouse 24.3's dateTrunc refuses a millisecond and a microsecond, in a branch not
#: taken too, as it types every branch.
def _clickhouse_trunc(_v: exp.Expr, local: exp.Expr, unit: str, zone: str) -> exp.Expr:
    """The session's start of ``unit`` as Provisa's instant, DateTime64(6, 'UTC'): the grid's
    builder (polyfill.clickhouse.truncated) of the wall clock in ``zone``."""
    from provisa.transpiler.polyfill import clickhouse  # read when called, as semantic_dialect's

    start = clickhouse.truncated(unit, local.copy(), zone)
    return _ch("toTimeZone(__start, 'UTC')", start=start)


def _clickhouse_plain_trunc(v: exp.Expr, unit: str) -> exp.Expr | None:
    """The start of sub-minute ``unit`` of a plain timestamp (or a date), by the grid's builder,
    its fraction kept. None for a longer unit, whose dateTrunc the same builder writes."""
    from provisa.transpiler.polyfill import clickhouse  # read when called, as semantic_dialect's

    if unit.lower() not in clickhouse.SUBMINUTE:
        return None
    return clickhouse.truncated(unit, v.copy())


_ENGINES = {
    "trino": _Engine(
        name="Trino",
        spelling=trino_spelling,
        is_instant=lambda v: _tr("typeof(__v) LIKE 'timestamp(%) with time zone'", v=v),
        local=lambda v, zone: _tr(
            "CAST(CAST(__v AS VARCHAR) AS TIMESTAMP(6) WITH TIME ZONE) AT TIME ZONE __zone",
            v=v,
            zone=exp.Literal.string(zone),
        ),
        text=_trino_text,
        day=lambda local: _tr("CAST(__local AS DATE)", local=local),
        trunc=_trino_trunc,
        plain_trunc=_trino_plain_trunc,
        own_day_differs=False,
    ),
    "clickhouse": _Engine(
        name="ClickHouse",
        spelling=clickhouse_spelling,
        is_instant=lambda v: _ch("__declared != ''", declared=_clickhouse_declared(v)),
        local=_clickhouse_local,
        text=_clickhouse_text,
        day=lambda local: _ch("toDate32(__local)", local=local),
        trunc=_clickhouse_trunc,
        plain_trunc=_clickhouse_plain_trunc,
        own_day_differs=True,
    ),
}


def _zone_named(engine: _Engine) -> str:
    zone = current_zone.get()
    if zone is None:
        return "UTC"
    named = engine.spelling(zone)
    if named is None:
        raise refused_zone(engine.name, zone)
    return named


def _may_be_instant(value: exp.Expr) -> bool:
    """False for what the statement itself says is no instant, which needs no asking: a call
    PostgreSQL types as an interval is one too (its text is the interval rows' own)."""
    if isinstance(value, exp.Paren):
        return _may_be_instant(value.this)
    if (
        isinstance(value, (exp.Func, exp.Dot))
        and function_types.call_result_type(value) == "interval"
    ):
        return False
    if isinstance(value, exp.Cast):
        return value.to.is_type(exp.DataType.Type.TIMESTAMPTZ)
    if isinstance(value, exp.Anonymous):
        name = str(value.this).lower()
        return not (name.startswith((_MARKED, *_JSON_PREFIXES)) or name in _TEXT_CALLS)
    if isinstance(value, exp.Case):
        taken = [branch.args["true"] for branch in value.args["ifs"]] + [value.args.get("default")]
        return any(_may_be_instant(branch) for branch in taken if branch is not None)
    return not isinstance(value, _NO_INSTANT)


def _instant_form(
    node: exp.Expr, value: exp.Expr, engine: _Engine, dialect: str
) -> exp.Expr | None:
    """``node``'s answer for an instant ``value``; None where the zone cannot move it. A zone the
    engine has no spelling of is refused here, where a form is written in it."""
    is_text = isinstance(node, exp.Cast) and node.to.this in _TEXTS
    is_day = _is_day(node)
    written_on_utc = is_text or (engine.own_day_differs and (is_day or _is_trunc(node, engine)))
    if current_zone.get() is None and not written_on_utc:
        return None
    v = _written(value, dialect)
    if isinstance(node, exp.Cast) and is_text:
        return engine.text(engine.local(v, _zone_named(engine)))
    if is_day:
        return engine.day(engine.local(v, _zone_named(engine)))
    if isinstance(node, exp.Extract) and node.name.upper() not in _NOT_ZONED_PARTS:
        local = engine.local(v, _zone_named(engine))
        return exp.Extract(this=node.this.copy(), expression=local)
    if _is_trunc(node, engine):
        zone = _zone_named(engine)
        return engine.trunc(v, engine.local(v, zone), node.text("unit").upper(), zone)
    return None


def _is_trunc(node: exp.Expr, engine: _Engine) -> bool:
    """A start of a unit the zone moves, or on an engine whose own is written for its type, any."""
    if not isinstance(node, exp.TimestampTrunc):
        return False
    return engine.own_day_differs or node.text("unit").upper() not in _NOT_ZONED_UNITS


def _plain_form(node: exp.Expr, value: exp.Expr, engine: _Engine, dialect: str) -> exp.Expr | None:
    """``node``'s answer for a ``value`` that is no instant, None where the engine's own answers."""
    if not isinstance(node, exp.TimestampTrunc):
        return None
    return engine.plain_trunc(_written(value, dialect), node.text("unit").upper())


#: ClickHouse's instant, which a statement's timestamp is held as (transpile.clickhouse_semantics
#: writes every other): its DateTime holds no day before 1970.
CLICKHOUSE_INSTANT = "Nullable(DateTime64(6, 'UTC'))"
_TIMESTAMPS = (exp.DataType.Type.TIMESTAMP, exp.DataType.Type.TIMESTAMPTZ)


def _written(node: exp.Expr, dialect: str) -> exp.Expr:
    """A copy of ``node`` as ``dialect`` holds it: on ClickHouse each timestamp it casts to its
    DateTime64(6), as the statement's other timestamps are written, never its DateTime."""
    if dialect != "clickhouse":
        return node.copy()
    from provisa.transpiler.polyfill import instants  # the grid's rows read this module

    def held(part: exp.Expr) -> exp.Expr:
        outside = instants.outside_cast(part)
        if outside is not None:
            return outside  # REQ-2167: a literal DateTime64 would hold at its type's end raises
        if isinstance(part, exp.DataType) and part.this in _TIMESTAMPS:
            return exp.DataType.build(CLICKHOUSE_INSTANT, dialect="clickhouse")
        return part

    return node.copy().transform(held)


#: Where a form holds a value a call computes, on ClickHouse: the value itself is grafted there.
_HELD_VALUE = f"{_MARKED}zoned_value"


def _computed(value: exp.Expr) -> bool:
    """Whether ``value`` holds a call a function's form writes later (REQ-2236): one written here
    as ClickHouse's text would lose the types the statement says of its arguments, so the grid's
    row of it would not read them, and a value outside its bound would be held at the range's end."""
    return any(
        isinstance(node, exp.Anonymous)
        or (isinstance(node, exp.Func) and not isinstance(node, exp.Cast))
        for node in value.walk()
    )


#: An operator of a json or jsonb value, whose answer is json or text.
_JSON_READS = (exp.JSONExtract, exp.JSONExtractScalar, exp.JSONBExtract, exp.JSONBExtractScalar)


def _said_no_instant(value: exp.Expr) -> bool:
    """Whether the statement says ``value``, a computed one, is of a type no instant has. Its form
    asks nothing, so it stands where it is read, its type said there: a later form or refusal reads
    that type (jsonb_out's), which a lambda's parameter would not say."""
    if isinstance(value.unnest(), _JSON_READS):
        return True
    said = function_types.argument_type(value)
    # date, timestamp, timestamptz and their arrays; a pseudo-type (anyarray) says no type.
    return said is not None and not said.startswith(("date", "time", "any", '"any'))


def _is_day(node: exp.Expr) -> bool:
    return isinstance(node, exp.Date) or (isinstance(node, exp.Cast) and node.to.this in _DAY)


def _with_value(node: exp.Expr) -> exp.Expr:
    """``node`` with its value the place :data:`_HELD_VALUE` marks."""
    marked = node.copy()
    value = marked.expression if isinstance(marked, exp.Extract) else marked.this
    value.replace(exp.column(_HELD_VALUE))
    return marked


def _read_once(form: exp.Expr, value: exp.Expr) -> exp.Expr:
    """``form`` with ``value`` where :data:`_HELD_VALUE` marks it, evaluated once (matching.once):
    written at each place, a nested form would grow by a power of its depth (REQ-913)."""
    from provisa.transpiler.polyfill import matching  # the grid's rows read this module

    def of(held: matching.Bindings) -> exp.Expr:
        return form.transform(
            lambda n: (
                held[_HELD_VALUE].copy()
                if isinstance(n, exp.Column) and n.name == _HELD_VALUE
                else n
            )
        )

    return matching.once("clickhouse", {_HELD_VALUE: value}, of, {})


def _form(node: exp.Expr, engine: _Engine, dialect: str) -> exp.Expr | None:
    if isinstance(node, exp.TimestampTrunc) and node.args.get("zone") is not None:
        return None  # the start of a unit at the zone the call names: a function's form, or none
    value = node.expression if isinstance(node, exp.Extract) else node.this
    held = dialect == "clickhouse" and _computed(value)
    read = exp.column(_HELD_VALUE) if held else value
    plain = _plain_form(node, read, engine, dialect)
    instant = _instant_form(node, read, engine, dialect) if _may_be_instant(value) else None
    if instant is None:
        return _read_once(plain, value) if held and plain is not None else plain
    asks = not (held and _said_no_instant(value))
    v = read if held else _written(value, dialect)
    if dialect == "clickhouse" and _is_day(node):
        # Its own Date (DATE(), CAST AS DATE) holds 1970 to 2149: a day is Date32's.
        otherwise = _ch("toDate32(__v)", v=v)
    elif plain is None:
        otherwise = _written(_with_value(node) if held else node, dialect)
    else:
        otherwise = plain
    form: exp.Expr = otherwise
    if asks:
        form = exp.Case(ifs=[exp.If(this=engine.is_instant(v), true=instant)], default=otherwise)
    if held:
        form = _read_once(form, value)
    if asks and isinstance(node, exp.Cast) and node.to.this in _TEXTS:
        # The text the statement says it is, which a function's overload reads (sha256(c::varchar)
        # is refused), and c::varchar(5) the text cut.
        return exp.Cast(this=form, to=node.to.copy())
    return form


def _said_instant(value: exp.Expr) -> bool:
    """Whether the statement itself says ``value`` is an instant."""
    if isinstance(value, exp.Paren):
        return _said_instant(value.this)
    if isinstance(value, exp.Cast):
        return value.to.is_type(exp.DataType.Type.TIMESTAMPTZ)
    return isinstance(value, exp.CurrentTimestamp)


def _holds_said_instant(value: exp.Expr) -> bool:
    """Whether ``value`` is an array or a row with an instant the statement says is one in it."""
    if isinstance(value, exp.Paren):
        return _holds_said_instant(value.this)
    row = isinstance(value, exp.Anonymous) and value.name.lower() == "row"
    if not (row or isinstance(value, (exp.Array, exp.Struct, exp.Tuple))):
        return False
    return any(_said_instant(m) or _holds_said_instant(m) for m in value.expressions)


def _json_of_instant(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """to_json(v) on Trino of an instant ``v`` the statement says is one, as PostgreSQL writes it;
    None for any other value, which Trino's own cast to JSON answers or refuses."""
    if not (isinstance(node, exp.Anonymous) and node.name.lower() in _JSON_CALLS):
        return None
    if dialect != "trino" or len(node.expressions) != 1:
        return None
    value = node.expressions[0]
    if _holds_said_instant(value):
        raise PostgresError(
            "0A000",
            f"{node.name.lower()} of a timestamptz in an array or a row is not available on Trino",
        )
    if not _said_instant(value):
        return None
    engine = _ENGINES[dialect]
    local = engine.local(_written(value, dialect), _zone_named(engine))
    return _trino_json(local)


def _refuse_json_of_said_instant(tree: exp.Expr) -> None:
    """json_agg and json_build_object on Trino of an instant the statement says is one, refused by
    name: their forms there (JSON_PARSE, JSON_OBJECT) cast it to JSON, which Trino refuses."""
    for node in tree.find_all(exp.JSONArrayAgg, exp.Anonymous):
        if isinstance(node, exp.JSONArrayAgg):
            name = "json_agg"
            value = node.this.this if isinstance(node.this, exp.Order) else node.this
            values = [value]
        elif node.name.lower() in _JSON_OBJECTS:
            name = node.name.lower()
            values = node.expressions[1::2]
        else:
            continue
        if any(_said_instant(v) for v in values):
            raise PostgresError("0A000", f"{name} of a timestamptz is not available on Trino")


#: The meta key marking a form written here: the engine's SQL already, which a grid row may hold
#: as it stands (polyfill.json_built.held).
WRITTEN = f"{_MARKED}zoned_written"


def written(sql: str, tree: exp.Expr, dialect: str) -> exp.Expr:
    """``tree`` (``sql`` its text) with each read of an instant
    in the session's zone, on ``dialect``; ``tree`` as it was where nothing is to be written."""
    engine = _ENGINES.get(dialect)
    if (
        engine is None or _MENTIONED.search(sql) is None
    ):  # REQ-913: walk-test, decides only the walk
        return tree
    parsed = tree
    if dialect == "trino":
        _refuse_json_of_said_instant(parsed)
    wrote = False
    nodes = parsed.find_all(exp.Cast, exp.Date, exp.Extract, exp.TimestampTrunc)
    for node in reversed(list(nodes)):  # the deepest first: a form holds its value's form
        form = _form(node, engine, dialect)
        if form is not None:
            form.meta[WRITTEN] = True
            node.replace(form)
            wrote = True
    for node in list(parsed.find_all(exp.Anonymous)):
        json = _json_of_instant(node, dialect)
        if json is not None:
            node.replace(json)
            wrote = True
    return parsed if wrote else tree
