# Copyright (c) 2026 Kenneth Stott
# Canary: e7a3d0c4-59b1-4f2e-8a6d-21c9f4b870e5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A scalar column's value inside the JSON a statement builds, spelled alike by every engine
(REQ-1867, REQ-2171): one table, by engine and type.

The compiler marks each typed column it puts in a JSON object (``member_marker``): a relationship's
fields and an aggregate's ``nodes``. Where the routed dialect is known the marker becomes that
engine's own expression, so the engine writes the value and nothing corrects it afterwards. The
form is the output value's alone: a filter, a join key or an ORDER BY reads the column itself.

The form is PostgreSQL's own JSON of the value, its session in UTC: a timestamp with its T and an
offset's minutes, a BC one with its era (``0044-03-15 BC``), binary as ``\\x00ff``, NaN and the
infinities as text. Beside it, as a column of the answer itself is written: a sized decimal is the
string of its exact digits, money a number, an interval its ISO 8601 duration, and a timetz's
offset has its minutes. A sized decimal the answer writes as a number is marked ``DIGITS``.

A PostGIS value is its WKT without its SRID, as a column of the answer is (``ir_types.POSTGIS``):
PostgreSQL's own JSON of a geometry is a GeoJSON object, and of a geography its hex EWKB. A replica
holds the WKT already, so its column goes in as it is (``native_json.strip_native_json``).

``FORMS`` names a kind only where the engine's own JSON of it is not already that form (on
ClickHouse a timetz, which it holds as text). A form casts what it reads where a masked column may
stand: a mask reads as an untyped NULL."""

# Requirements: REQ-1867, REQ-2171

from __future__ import annotations

import sqlglot.expressions as exp

from provisa.core.ir_types import POSTGIS, to_ir
from provisa.transpiler.form_templates import fill

MARKER = "provisa_json_member"

#: The kinds a marker names. A column of any other type (text, an integer, a boolean, a uuid, a
#: json, an unsized numeric, which is a number) is not marked.
KINDS = frozenset(
    {
        "numeric",
        "money",
        "float",
        "double",
        "date",
        "timestamp",
        "timestamptz",
        "time",
        "timetz",
        "interval",
        "bytea",
        *POSTGIS,
    }
)


#: REQ-2135: a json or jsonb column as an RDF literal, which is its text: the text the column holds,
#: a string inside the JSON of the term, never its parsed members (whose digits a reader loses). An
#: engine with no form here holds the column as text already or hands over the JSON itself.
JSON_TEXT = "json_text"


#: REQ-1929: a field read out of a JSON column (``col -> 'key'``), the JSON it holds. An engine with
#: no form here puts JSON in a JSON object as what it is.
JSON_VALUE = "json_value"


#: REQ-2171 (JSON FORM SETTINGS): a decimal answered as the JSON number of its exact digits. Only
#: PostgreSQL's own JSON writes them all (and a NaN or an infinity as its string), so it formats
#: nothing; an engine that would round them or drop a trailing zero hands them over as its string
#: form, and the encoder writes that string's digits (ColumnRef.json_decimals).
DIGITS = "digits"


class JsonText(str):
    """A form whose answer is JSON text, not a value the engine writes as JSON."""


# ---------------------------------------------------------------- an interval's ISO 8601 duration

_DATED = (("year", "Y"), ("month", "M"), ("day", "D"))


def _duration(x: str, text: str, seconds_of: str, seconds: str) -> str:
    """``x``, an interval that is not zero, as ``ir_types.iso8601_duration`` writes it, each part
    with its own sign. ``seconds_of`` is the field that holds the seconds and their fraction,
    ``seconds`` the text of them."""

    def part(unit: str, letter: str) -> str:
        # REQ-913: template a form authored at import from this module's constants
        read = f"CAST(EXTRACT({unit} FROM {x}) AS BIGINT)"
        # REQ-913: template a form authored at import from this module's constants
        return f"CASE WHEN {read} = 0 THEN '' ELSE CAST({read} AS {text}) || '{letter}' END"

    # REQ-913: template a form authored at import from this module's constants
    untimed = " AND ".join(f"EXTRACT({u} FROM {x}) = 0" for u in ("hour", "minute", seconds_of))
    # REQ-913: template a form authored at import from this module's constants
    return (
        f"'P' || {' || '.join(part(u, letter) for u, letter in _DATED)} || "
        f"CASE WHEN {untimed} THEN '' ELSE 'T' || {part('hour', 'H')} || {part('minute', 'M')} || "
        f"CASE WHEN EXTRACT({seconds_of} FROM {x}) = 0 THEN '' "
        f"ELSE {seconds.format(x=x)} || 'S' END END"
    )


def _interval(held: str, text: str, seconds_of: str, seconds: str) -> str:
    """``held``, the value as an interval, as its duration: ``PT0S`` for none, ``-`` and the
    magnitude where no part is positive."""
    units = [*(u for u, _ in _DATED), "hour", "minute", seconds_of]
    # REQ-913: template a form authored at import from this module's constants
    zero = " AND ".join(f"EXTRACT({u} FROM {held}) = 0" for u in units)
    # REQ-913: template a form authored at import from this module's constants
    negative = " AND ".join(f"EXTRACT({u} FROM {held}) <= 0" for u in units)
    # REQ-913: template a form authored at import from this module's constants
    return (
        f"CASE WHEN __v IS NULL THEN NULL WHEN {zero} THEN 'PT0S' "
        f"WHEN {negative} THEN '-' || {_duration(f'(-{held})', text, seconds_of, seconds)} "
        f"ELSE {_duration(held, text, seconds_of, seconds)} END"
    )


# ---------------------------------------------------------------- DuckDB


def _duckdb_typed(is_type: str, written: str) -> str:
    """``written`` where the engine holds the type, else the value as it holds it: a column
    registered a timestamp that its source keeps as text is that text at the top level too."""
    # REQ-913: template a form authored at import from this module's constants
    return f"CASE WHEN {is_type} THEN to_json({written}) ELSE to_json(__v) END"


_DUCKDB_TEXT = "CAST(__v AS VARCHAR)"
#: DuckDB's text of a timestamp with the era last, the T, the fraction to the microsecond with no
#: trailing zero, and an offset's minutes.
_DUCKDB_STAMP = _DUCKDB_TEXT
for _pattern, _written in (
    (r"^(\S+) \(BC\) (.*)$", r"\1 \2 BC"),
    (r"^(\S+) (\d\d:)", r"\1T\2"),
    (r"(\.\d{6})\d+", r"\1"),
    (r"(\.\d*[1-9])0+($|[^\d])", r"\1\2"),
    (r"([+-]\d\d)($| BC$)", r"\1:00\2"),
):
    # REQ-913: template a form authored at import from this module's constants
    _DUCKDB_STAMP = f"regexp_replace({_DUCKDB_STAMP}, '{_pattern}', '{_written}')"
#: By what the value is: a date a mask truncates is a timestamp.
# REQ-913: template a form authored at import from this module's constants
_DUCKDB_INSTANT = (
    f"CASE WHEN typeof(__v) = 'DATE' THEN to_json(replace({_DUCKDB_TEXT}, '(BC)', 'BC')) "
    f"WHEN typeof(__v) LIKE 'TIMESTAMP%' THEN to_json({_DUCKDB_STAMP}) ELSE to_json(__v) END"
)
# REQ-913: template a form authored at import from this module's constants
_DUCKDB_FLOAT = (
    f"CASE WHEN {_DUCKDB_TEXT} IN ('nan', '-nan') THEN to_json('NaN') "
    f"WHEN {_DUCKDB_TEXT} = 'inf' THEN to_json('Infinity') "
    f"WHEN {_DUCKDB_TEXT} = '-inf' THEN to_json('-Infinity') "
    # A real's own shortest digits, not those of the double it widens to.
    f"WHEN typeof(__v) = 'FLOAT' THEN to_json(TRY_CAST({_DUCKDB_TEXT} AS DOUBLE)) "
    "ELSE to_json(__v) END"
)

# ---------------------------------------------------------------- Trino

_TRINO_YEAR = "IF(year(__v) < 1, 1 - year(__v), year(__v))"
# REQ-913: template a form authored at import from this module's constants
_TRINO_DAY = f"format('%04d-%02d-%02d', {_TRINO_YEAR}, month(__v), day(__v))"
_TRINO_ERA = "IF(year(__v) < 1, ' BC', '')"


def _trino_fraction(text: str) -> str:
    """A clock's text with no trailing zero in its fraction."""
    # REQ-913: template a form authored at import from this module's constants
    return rf"regexp_replace({text}, '(\.\d*?[1-9])0+(?=$|[+-])|\.0+(?=$|[+-])', '$1')"


def _trino_stamp(held: str, offset: str) -> str:
    """``held``, a timestamp(6) of the value in UTC: its day, the T, its clock, ``offset``, era."""
    day = _TRINO_DAY.replace("__v", held)
    # REQ-913: template a form authored at import from this module's constants
    clock = _trino_fraction(f"substr(CAST({held} AS VARCHAR), -15)")
    return f"{day} || 'T' || {clock} || '{offset}' || {_TRINO_ERA.replace('__v', held)}"


def _trino_interval() -> str:
    """Either interval of Trino's as its duration, read of its text: ``1 02:03:04.005`` for days
    to seconds, ``1-2`` for years to months, a sign before it. An engine that holds a source's
    interval as text answers that text, as the top level does."""
    held = "CAST(__v AS VARCHAR)"
    # REQ-913: template a form authored at import from this module's constants
    written = (
        f"regexp_replace({held}, "
        r"'^(-?)(\d+) 0?(\d+):0?(\d+):0?(\d+\.\d+)$', '$1P$2DT$3H$4M$5S')"
    )
    for pattern, put in (
        (r"^(-?)(\d+)-(\d+)$", "$1P$2Y$3M"),
        (r"\.?0+S$", "S"),  # the seconds' fraction always has its three digits here
        (r"T0H0M0S$|(?<=[PYDTHM])0[YMDHS]", ""),
    ):
        # REQ-913: template a form authored at import from this module's constants
        written = f"regexp_replace({written}, '{pattern}', '{put}')"
    # REQ-913: template a form authored at import from this module's constants
    return (
        f"CASE WHEN typeof(__v) NOT LIKE 'interval%' THEN {held} "
        f"WHEN {held} IN ('0 00:00:00.000', '0-0') THEN 'PT0S' ELSE {written} END"
    )


# ---------------------------------------------------------------- ClickHouse (JSON text)

_CLICKHOUSE_FLOAT = JsonText(
    "multiIf(toString(__v) = 'nan', '\"NaN\"', toString(__v) = 'inf', '\"Infinity\"', "
    "toString(__v) = '-inf', '\"-Infinity\"', toJSONString(__v))"
)


def _clickhouse_stamp(held: str, offset: str) -> JsonText:
    """``held``, the text of a timestamp, with the T, ``offset`` and no trailing zero in its
    fraction, where the engine holds a timestamp; any other value its JSON."""
    # REQ-913: template a form authored at import from this module's constants
    return JsonText(
        "multiIf(match(toTypeName(__v), 'DateTime'), "
        f"concat('\"', replaceRegexpOne(replaceOne({held}, ' ', 'T'), "
        rf"'(\\.[0-9]*[1-9])0+$|\\.0+$', '\\1'), '{offset}\"'), toJSONString(__v))"
    )


#: A longer interval unit of ClickHouse's: the field of PostgreSQL's (months, days, microseconds) its
#: count fills, and how many of that field one of it is (as clickhouse_answer_types reads one).
_CLICKHOUSE_LONGER = {
    "Minute": ("u", 60000000),
    "Hour": ("u", 3600000000),
    "Day": ("d", 1),
    "Week": ("d", 7),
    "Month": ("m", 1),
    "Quarter": ("m", 3),
    "Year": ("m", 12),
}


def _clickhouse_longer(unit: str, count: str) -> str:
    """An interval of a minute or longer, ``count`` of its ``unit``, as its duration: its months,
    days or microseconds as PostgreSQL's ``interval 'N unit'`` holds them, none carried into
    another."""

    def field(name: str) -> str:
        # REQ-913: template a form authored at import from this module's constants
        branches = ", ".join(
            f"match({unit}, 'Interval{u}'), {count} * {each}"
            for u, (held, each) in _CLICKHOUSE_LONGER.items()
            if held == name
        )
        # REQ-913: template a form authored at import from this module's constants
        return f"multiIf({branches}, 0)"

    def part(value: str, letter: str) -> str:
        # REQ-913: template a form authored at import from this module's constants
        return f"if({value} = 0, '', concat(toString({value}), '{letter}'))"

    # REQ-913: template a form authored at import from this module's constants
    duration = (
        "if(m = 0 AND d = 0 AND u = 0, 'PT0S', concat(if(m < 0 OR d < 0 OR u < 0, '-', ''), 'P', "
        f"{part('intDiv(abs(m), 12)', 'Y')}, {part('modulo(abs(m), 12)', 'M')}, "
        f"{part('abs(d)', 'D')}, if(u = 0, '', concat('T', "
        f"{part('intDiv(abs(u), 3600000000)', 'H')}, "
        f"{part('modulo(intDiv(abs(u), 60000000), 60)', 'M')}))))"
    )
    # REQ-913: template a form authored at import from this module's constants
    return (
        f"arrayElement(arrayMap((m, d, u) -> {duration}, "
        f"[{field('m')}], [{field('d')}], [{field('u')}]), 1)"
    )


def _clickhouse_interval() -> JsonText:
    """An interval of ClickHouse's, a count of its unit, as its duration: one of a fixed length
    as its microseconds, one of a longer unit as the field PostgreSQL holds it in. One held as text
    is that text."""
    count = "toInt64OrNull(toString(__v))"
    unit = "toTypeName(__v)"
    # REQ-913: template a form authored at import from this module's constants
    micros = (
        f"multiIf(match({unit}, 'IntervalSecond'), {count} * 1000000, "
        f"match({unit}, 'IntervalMillisecond'), {count} * 1000, "
        f"match({unit}, 'IntervalNanosecond'), "
        # Floored to the microsecond, as the top level's is.
        f"intDiv({count} - positiveModulo({count}, 1000), 1000), {count})"
    )

    def part(micros_of: int, of: int | None, letter: str) -> str:
        # REQ-913: template a form authored at import from this module's constants
        whole = f"intDiv(abs(u), {micros_of})"
        if of is not None:
            # REQ-913: template a form authored at import from this module's constants
            whole = f"modulo({whole}, {of})"
        # REQ-913: template a form authored at import from this module's constants
        return f"if({whole} = 0, '', concat(toString({whole}), '{letter}'))"

    fraction = (
        "if(modulo(abs(u), 1000000) = 0, '', concat('.', "
        "replaceRegexpOne(leftPad(toString(modulo(abs(u), 1000000)), 6, '0'), '0+$', '')))"
    )
    # REQ-913: template a form authored at import from this module's constants
    seconds = (
        "if(modulo(abs(u), 60000000) = 0, '', "
        f"concat(toString(modulo(intDiv(abs(u), 1000000), 60)), {fraction}, 'S'))"
    )
    # REQ-913: template a form authored at import from this module's constants
    duration = (
        f"if(u = 0, 'PT0S', concat(if(u < 0, '-', ''), 'P', {part(86400000000, None, 'D')}, "
        "if(modulo(abs(u), 86400000000) = 0, '', "
        f"concat('T', {part(3600000000, 24, 'H')}, {part(60000000, 60, 'M')}, {seconds}))))"
    )
    # REQ-913: template a form authored at import from this module's constants
    return JsonText(
        f"multiIf(match({unit}, 'Interval(Second|Millisecond|Microsecond|Nanosecond)'), "
        f"concat('\"', arrayElement(arrayMap(u -> {duration}, [{micros}]), 1), '\"'), "
        f"match({unit}, 'Interval({'|'.join(_CLICKHOUSE_LONGER)})'), "
        f"concat('\"', {_clickhouse_longer(unit, count)}, '\"'), "
        "toJSONString(__v))"
    )


# REQ-913: template each a form authored from constants, its one hole ``__v`` taking a node
FORMS: dict[str, dict[str, str]] = {
    "postgres": {
        "numeric": "CAST(__v AS TEXT)",
        "money": "CAST(__v AS NUMERIC)",
        JSON_TEXT: "CAST(__v AS TEXT)",
        **dict.fromkeys(POSTGIS, "ST_AsText(__v)"),
        "timetz": r"regexp_replace(CAST(__v AS TEXT), '([+-]\d\d)$', '\1:00')",
        "interval": _interval(
            "CAST(__v AS INTERVAL)",
            "TEXT",
            "second",
            # Every database of this dialect's: CockroachDB and Greenplum have no
            # trim_scale, and read the seconds as a double.
            r"regexp_replace(CAST(CAST(EXTRACT(second FROM {x}) AS DECIMAL(8, 6)) AS TEXT), "
            r"'\.?0+$', '')",
        ),
    },
    "duckdb": {
        "numeric": _duckdb_typed(
            "typeof(__v) LIKE 'DECIMAL%' OR typeof(__v) = 'HUGEINT'", _DUCKDB_TEXT
        ),
        "float": _DUCKDB_FLOAT,
        "double": _DUCKDB_FLOAT,
        "date": _DUCKDB_INSTANT,
        "timestamp": _DUCKDB_INSTANT,
        "timestamptz": _DUCKDB_INSTANT,
        "timetz": rf"to_json(regexp_replace({_DUCKDB_TEXT}, '([+-]\d\d)$', '\1:00'))",
        "interval": _duckdb_typed(
            "typeof(__v) = 'INTERVAL'",
            # DuckDB's microsecond field holds the seconds with their fraction.
            _interval(
                "TRY_CAST(__v AS INTERVAL)",
                "VARCHAR",
                "microsecond",
                r"regexp_replace(CAST(CAST(EXTRACT(microsecond FROM {x}) AS DECIMAL(18, 0)) "
                r"* 0.000001 AS VARCHAR), '\.?0+$', '')",
            ),
        ),
        JSON_TEXT: _DUCKDB_TEXT,
        "bytea": _duckdb_typed("typeof(__v) = 'BLOB'", r"'\x' || lower(hex(__v))"),
    },
    "trino": {
        "numeric": "CAST(__v AS VARCHAR)",
        JSON_VALUE: JsonText("json_format(__v)"),
        # format() writes a NULL argument as its name.
        "date": f"IF(__v IS NULL, NULL, {_TRINO_DAY} || {_TRINO_ERA})".replace(
            "__v", "CAST(__v AS DATE)"
        ),
        "timestamp": _trino_stamp("CAST(__v AS TIMESTAMP(6))", ""),
        "timestamptz": _trino_stamp(
            "CAST(CAST(__v AS TIMESTAMP(6) WITH TIME ZONE) AT TIME ZONE 'UTC' AS TIMESTAMP(6))",
            "+00:00",
        ),
        "time": _trino_fraction("CAST(__v AS VARCHAR)"),
        "timetz": _trino_fraction("CAST(__v AS VARCHAR)"),
        "interval": _trino_interval(),
        "bytea": r"'\x' || lower(to_hex(__v))",
    },
    "clickhouse": {
        # Its raw text of a key the object has not is empty.
        JSON_VALUE: JsonText("nullIf(__v, '')"),
        "numeric": JsonText(
            "if(match(toTypeName(__v), 'Decimal'), concat('\"', toJSONString(__v), '\"'), "
            "toJSONString(__v))"
        ),
        "float": _CLICKHOUSE_FLOAT,
        "double": _CLICKHOUSE_FLOAT,
        "timestamp": _clickhouse_stamp("toString(__v)", ""),
        "timestamptz": _clickhouse_stamp(
            # In UTC, whatever zone the column names. A cast of any value, for a branch not taken
            # is typed too.
            r"toString(accurateCastOrNull(__v, 'DateTime64(6, \'UTC\')'))",
            "+00:00",
        ),
        # A time, with a zone or without, is text but for ClickHouse's own Time and Time64.
        "time": JsonText(
            "multiIf(match(toTypeName(__v), 'Time64'), concat('\"', replaceRegexpOne("
            r"toString(__v), '(\\.[0-9]*[1-9])0+$|\\.0+$', '\\1'), '\"'), toJSONString(__v))"
        ),
        "interval": _clickhouse_interval(),
        "bytea": JsonText(r"""concat('"\\\\x', lower(hex(__v)), '"')"""),
    },
}

for _dialect in ("duckdb", "trino", "clickhouse"):
    FORMS[_dialect][DIGITS] = FORMS[_dialect]["numeric"]


def _duckdb_digits(depth: int) -> str:
    dims = "[]" * depth
    # REQ-913: template a form authored at import from this module's constants
    return _duckdb_typed(f"typeof(__v) LIKE 'DECIMAL%{dims}'", f"CAST(__v AS VARCHAR{dims})")


#: The JSON of an array of decimals with each in quotes, spaced as json spaces an array's. The value
#: is the array, or the JSON of it with its digits in quotes already (``native_json``, a replica's).
_POSTGRES_DECIMALS = (
    "CAST(regexp_replace(replace(CAST(to_jsonb(__v) AS TEXT), ', ', ','), "
    r"""'([[,])(-?[0-9][0-9.eE+-]*)', '\1"\2"', 'g') AS JSON)"""
)

#: REQ-2171: an array of sized decimals (its kind its element's and a ``[]`` for each dimension),
#: on the engines that read one as their own array (``ir_arrays.read_natively``): each element as a
#: decimal of its own is written. Any other engine hands the array over as JSON written so already
#: (``native_json``).
for _depth in range(1, 7):  # six dimensions: the most PostgreSQL's own arrays have
    FORMS["postgres"]["numeric" + "[]" * _depth] = _POSTGRES_DECIMALS
    for _kind in ("numeric", DIGITS):
        FORMS["duckdb"][_kind + "[]" * _depth] = _duckdb_digits(_depth)

#: CockroachDB's text of an exponent where PostgreSQL writes its digits: below 1e-6 a sized decimal
#: is 1.0E-9. One more than it has the digits after its point.
_COCKROACH_DIGITS = (
    "CASE WHEN CAST(__v AS TEXT) LIKE '%E-%' THEN "
    "CASE WHEN CAST(__v AS DECIMAL) < 0 THEN '-0' ELSE '0' END "
    "|| substr(CAST(abs(CAST(__v AS DECIMAL)) + 1 AS TEXT), 2) ELSE CAST(__v AS TEXT) END"
)
#: A timestamp's text where it is PostgreSQL's and the database's own JSON of it is not: the T and,
#: of one with a zone, the offset's minutes are the JSON form's. CockroachDB's JSON leaves out the
#: era, openGauss's is the text itself.
_TEXT_STAMP = "regexp_replace(CAST(__v AS TEXT), ' ', 'T')"
# REQ-913: template a form authored at import from this module's constants
_TEXT_INSTANT = f"regexp_replace({_TEXT_STAMP}, '([+-][0-9][0-9])( BC)?$', '\\1:00\\2')"

#: The forms of a product whose JSON is not that of the dialect it shares (the ``engine_kind`` a
#: statement is written for), beside its dialect's others.
PRODUCT_FORMS: dict[str, dict[str, str]] = {
    "cockroachdb": {
        "numeric": _COCKROACH_DIGITS,
        # REQ-2171: its JSON number has that exponent too, so it hands the digits over.
        DIGITS: _COCKROACH_DIGITS,
        "date": "CAST(__v AS TEXT)",
        "timestamp": _TEXT_STAMP,
        "timestamptz": _TEXT_INSTANT,
    },
    "opengauss": {"timestamp": _TEXT_STAMP, "timestamptz": _TEXT_INSTANT},
}

#: The forms a statement's JSON is written with, by the dialect it is of or, where its product has
#: forms of its own, by that product.
WRITTEN_WITH: dict[str, dict[str, str]] = {
    **FORMS,
    **{product: FORMS["postgres"] | own for product, own in PRODUCT_FORMS.items()},
}


def member_kind(data_type: str | None, subtype: str | None) -> str | None:
    """The kind of a column registered ``data_type`` (and ``subtype``), None for one that goes in
    as it is."""
    if subtype in KINDS:
        return subtype
    if data_type is None or subtype is not None:
        return None
    kind = to_ir(data_type)
    if kind == "numeric" and "(" not in data_type:
        return None  # an unsized numeric is a number (REQ-1961)
    return kind if kind in KINDS else None


def array_kind(array_type: str, *, exact: bool) -> str | None:
    """The kind of a typed array column (``numeric(18,2)[]``) of sized decimals, written as
    strings where ``exact``; None for an array of anything else."""
    element, _, dims = array_type.partition("[")
    if not element.startswith("numeric("):
        return None
    return ("numeric" if exact else DIGITS) + f"[{dims}"


def member_marker(value: exp.Expr, kind: str) -> exp.Anonymous:
    """The marker the compiler writes for ``value``, a column of ``kind``, in a JSON object."""
    return exp.Anonymous(this=MARKER, expressions=[value, exp.Literal.string(kind)])


def marked_member(node: exp.Expr | None) -> tuple[exp.Expr, str] | None:
    """The value and the kind a marker carries; None for any other node."""
    if not isinstance(node, exp.Anonymous) or str(node.this).lower() != MARKER:
        return None
    if len(node.expressions) != 2:
        return None  # a client's own call of the name: no function the engine knows
    value, kind = node.expressions
    return value, kind.name


def reads_its_array(node: exp.Expr, dialect: str, product: str | None = None) -> bool:
    """Whether ``node``, a column's read as JSON, is the value of a member that reads the column's
    own array: a PostgreSQL source's array of sized decimals. Its type records no dimensions, so
    its JSON read element by element would hold one (``native_json``); its own JSON keeps every
    one it has, each decimal's exact digits a number (``DIGITS``) or, by the form, a string."""
    marked = marked_member(node.parent)
    return (
        dialect == "postgres"
        and product is None
        and marked is not None
        and marked[0] is node
        and marked[1].endswith("[]")
        and marked[1].startswith(("numeric", DIGITS))
    )


def member_form(
    value: exp.Expr, kind: str, dialect: str, product: str | None = None
) -> tuple[exp.Expr, bool]:
    """``value``, a column of ``kind``, as ``dialect`` (and the ``product`` of it, where one is
    named) puts it in a JSON object, and whether that is JSON text."""
    own = {} if product is None else PRODUCT_FORMS.get(product, {})
    form = own.get(kind, FORMS.get(dialect, {}).get(kind))
    if form is None:
        return value, False
    written = fill(form, v=value, dialect=dialect)
    if dialect == "clickhouse":
        from provisa.transpiler.polyfill.bytea import own_hex

        # The bytes' digits, not to_hex's, whose leading zeros ClickHouse's lowering drops.
        written = written.transform(own_hex)
    return written, isinstance(form, JsonText)


def resolve_members(tree: exp.Expr, dialect: str, product: str | None = None) -> None:
    """Each marker in ``tree`` (to be written in ``dialect``, for ``product`` where one is named)
    its value in that dialect's form, in place."""
    for node in list(tree.find_all(exp.Anonymous)):
        marked = marked_member(node)
        if marked is None:
            continue
        written, json_text = member_form(*marked, dialect, product)
        node.replace(exp.FormatJson(this=written) if json_text else written)
