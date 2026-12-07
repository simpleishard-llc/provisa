# Copyright (c) 2026 Kenneth Stott
# Canary: 5d1e8a37-2c4b-4f90-b6a3-9e7f0c1d2b48
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Text functions ClickHouse had no form of (REQ-2236; the function support measure, REQ-2171), each
written in ClickHouse's own functions after the form DuckDB answers it with.

btrim, ltrim and rtrim of a set of characters: ClickHouse's trimBoth reads the set as bytes, and cut
a multi-byte character in half. Here the set is a bracket expression of its characters, each escaped,
matched at the start or end of the text (ClickHouse's regular expressions read UTF-8); an empty set
trims nothing.

translate: each character of the text found in the second argument is replaced by the character at
its position in the third, or dropped where the third is shorter; the first position of a repeated
character wins. ClickHouse's translateUTF8 refuses arguments of different lengths, so each character
is mapped here.

overlay: the text before the start, the replacement, then the text from the start past the count
(the replacement's length, where no count is given). A start before 1 is PostgreSQL's 22011, and a
start and count past an integer its 22003.

string_to_array: the text's pieces between each delimiter, its characters for a NULL delimiter, the
whole text for an empty one, none of an empty text, and each piece equal to the third argument NULL.
ClickHouse holds no NULL of an array: a NULL literal text answers NULL, and a NULL text that is no
literal raises 0A000."""

# Requirements: REQ-2236, REQ-2171

from __future__ import annotations

import functools

import sqlglot.expressions as exp

from provisa.transpiler import clickhouse_case_fold as case_fold
from provisa.transpiler.polyfill import trino
from provisa.transpiler.polyfill.grid import Feature, Limitation, Rule, Side
from provisa.transpiler.polyfill.matching import graft
from provisa.transpiler.polyfill.notation import Rewrite, replacement
from provisa.transpiler.polyfill.numbers import ch_checked as _checked
from provisa.transpiler.polyfill.numbers import ch_fail, ch_once
from provisa.transpiler.polyfill.numbers import ch_only as _ch

FAMILY = "text functions"

_CH = "clickhouse"
_DUCKDB = "duckdb"


#: The characters of a set, each escaped for a bracket expression.
_SET = "replaceRegexpAll($c, '([\\\\\\\\\\\\]\\\\[^-])', '\\\\\\\\\\\\1')"


#: A regular expression that matches nothing (a character before the start): the pattern of an
#: empty or a NULL set, for ClickHouse reads every branch of a condition, an empty bracket
#: expression is its error, and the server (24.3) refuses a NULL pattern as an empty one.
_NOTHING = "'a^'"


def _trimmed(pattern: str) -> str:
    """The text with what ``pattern`` (of ``{s}``, the escaped set) matches removed. An empty set
    trims nothing; a NULL set answers NULL, as the function is strict."""
    # REQ-913: template text forms of constant pieces, authored once
    matched = f"if(ifNull($c, '') = '', {_NOTHING}, {pattern.format(s=_SET)})"
    # REQ-913: template text forms of constant pieces, authored once
    return f"if($c IS NULL, NULL, replaceRegexpAll($t, {matched}, ''))"


#: replace (varlena.c's replace_text): each occurrence of the second text replaced by the third;
#: an empty second text replaces nothing, and a NULL argument answers NULL. ClickHouse's server
#: (24.3) refuses an empty or NULL pattern of replaceAll, so neither reaches it.
_REPLACED = (
    "if($t IS NULL OR $f IS NULL OR $r IS NULL, NULL, if($f = '', $t, "
    "replaceAll($t, if(ifNull($f, '') = '', ' ', $f), $r)))"
)

REPLACE = Feature(
    "replace",
    FAMILY,
    "Text with each occurrence of a text replaced by another.",
    read=Side(rules=(Rule("replace($t::text, $f::text, $r::text)", _ch(_REPLACED)),)),
)


_TRIMS = {
    "btrim": (
        "Text without the characters of a set at its start and end.",
        "concat('^[', {s}, ']+|[', {s}, ']+$')",
    ),
    "ltrim": ("Text without the characters of a set at its start.", "concat('^[', {s}, ']+')"),
    "rtrim": ("Text without the characters of a set at its end.", "concat('[', {s}, ']+$')"),
}

# REQ-913: template text forms of constant pieces, authored once
TRIMS: tuple[Feature, ...] = tuple(
    Feature(
        name,
        FAMILY,
        summary,
        read=Side(rules=(Rule(f"{name}($t::text, $c::text)", _ch(_trimmed(pattern))),)),
    )
    for name, (summary, pattern) in _TRIMS.items()
)

#: A text's characters (ClickHouse's regular expressions read UTF-8; (?s) takes a newline too).
_CHARACTERS = "extractAll(assumeNotNull({}), '(?s).')"
_AT = "indexOf(" + _CHARACTERS.format("$f") + ", _c)"
# REQ-913: template text forms of constant pieces, authored once
_TRANSLATED = (
    "if($t IS NULL OR $f IS NULL OR $r IS NULL, NULL, arrayStringConcat(arrayMap(_c -> "
    f"if({_AT} = 0, _c, if({_AT} <= lengthUTF8(assumeNotNull($r)), "
    f"{_CHARACTERS.format('$r')}[{_AT}], '')), {_CHARACTERS.format('$t')})))"
)

TRANSLATE = Feature(
    "translate",
    FAMILY,
    "Each character found in a set replaced by the one at its place in another, or dropped.",
    read=Side(rules=(Rule("translate($t::text, $f::text, $r::text)", _ch(_TRANSLATED)),)),
)


_START = "toInt64($p)"
_NEGATIVE = ch_fail("22011", "negative substring length not allowed")
_PAST_INTEGER = ch_fail("22003", "integer out of range")


def _overlaid(count: str) -> str:
    # REQ-913: template text forms of constant pieces, authored once
    end = f"{_START} + toInt64({count})"
    # REQ-913: template text forms of constant pieces, authored once
    return _checked(
        [
            _NEGATIVE.format(condition=f"{_START} < 1"),
            _PAST_INTEGER.format(
                condition=f"{_START} >= 1 AND ({end} > 2147483647 OR {end} < -2147483648)"
            ),
        ],
        f"concat(substringUTF8($t, 1, {_START} - 1), $r, substringUTF8($t, greatest({end}, 1)))",
    )


OVERLAY = Feature(
    "overlay",
    FAMILY,
    "Text with a replacement put in place of a count of its characters from a start.",
    read=Side(
        rules=(
            Rule(
                "overlay($t::text, $r::text, $p::integer, $n::integer)",
                _ch(_overlaid("$n")),
            ),
            Rule("overlay($t::text, $r::text, $p::integer)", _ch(_overlaid("lengthUTF8($r)"))),
        )
    ),
)


def _is_null(value: exp.Expr) -> bool:
    node = value.unnest()
    while isinstance(node, exp.Cast):
        node = node.this.unnest()
    return isinstance(node, exp.Null)


def _constant(value: exp.Expr) -> str | None:
    """The text a statement writes, through casts of it; None for any other value."""
    node = value.unnest()
    while isinstance(node, exp.Cast):
        node = node.this.unnest()
    return node.this if isinstance(node, exp.Literal) and node.is_string else None


_NULL_TEXT = ch_fail(
    "0A000", "string_to_array() of a NULL text that is no literal has no form on clickhouse"
)
_TEXT = "ifNull($s, '')"
# REQ-913: template text forms of constant pieces, authored once
_PIECES = (
    f"if({_TEXT} = '', CAST([] AS Array(String)), if($d IS NULL, "
    f"{_CHARACTERS.format('$s')}, if($d = '', [{_TEXT}], "
    f"splitByString(if(ifNull($d, '') = '', ' ', assumeNotNull($d)), {_TEXT}))))"
)


@functools.cache
def _pieces(nulled: bool) -> str:
    # REQ-913: template text forms of constant pieces, authored once
    pieces = f"arrayMap(_x -> if(_x = $n, NULL, toNullable(_x)), {_PIECES})" if nulled else _PIECES
    # REQ-913: template text forms of constant pieces, authored once
    return f"if({_NULL_TEXT.format(condition='$s IS NULL')} = 0, {pieces}, {pieces})"


def _to_array(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """string_to_array: NULL of a NULL literal (ClickHouse holds no NULL of an array); else the
    text's pieces between each delimiter, its characters for a NULL delimiter, the whole text for
    an empty one, and none of an empty text; each piece equal to the third argument NULL."""
    call = trino.called(node)
    if call is None or len(call[1]) not in (2, 3):
        return None
    args = call[1]
    if _is_null(args[0]):
        return exp.null()
    holes = ("s", "d", "n")[: len(args)]
    # REQ-913: template text forms of constant pieces, authored once
    pattern = f"string_to_array({', '.join('$' + h for h in holes)})"
    form = replacement(_pieces(len(args) == 3), dialect, pattern)
    return graft(form, dict(zip(holes, args, strict=True)))


#: DuckDB's string_split splits at a NULL delimiter nowhere, at an empty one into code points, and
#: an empty text into one empty piece: PostgreSQL splits them into code points, the whole text, and
#: none.
_DUCKDB_PIECES = (
    "CASE WHEN $s IS NULL THEN NULL WHEN $s = '' THEN CAST([] AS VARCHAR[]) "
    "WHEN $d IS NULL THEN string_split($s, '') WHEN $d = '' THEN [$s] "
    "ELSE string_split($s, $d) END"
)

#: Trino's split splits an empty text into one empty piece and refuses an empty delimiter:
#: PostgreSQL splits an empty text into none, keeps the whole text for an empty delimiter and splits
#: at a NULL one into characters (REQ-2281, a column's aliases split on its separator).
_TRINO_PIECES = (
    "CASE WHEN $s IS NULL THEN NULL WHEN $s = '' THEN CAST(ARRAY[] AS ARRAY(VARCHAR)) "
    "WHEN $d IS NULL THEN regexp_extract_all($s, '(?s).') WHEN $d = '' THEN ARRAY[$s] "
    "ELSE split($s, $d) END"
)

# REQ-913: template text forms of constant pieces, authored once
STRING_TO_ARRAY = Feature(
    "string_to_array",
    FAMILY,
    "Text split at each delimiter into an array; a piece equal to a third argument is NULL.",
    read=Side(
        rules=(
            Rule(
                "string_to_array($s::text, $d::text)",
                {
                    **_ch(Rewrite(_to_array)),
                    _DUCKDB: _DUCKDB_PIECES,
                    **trino.on_trino(_TRINO_PIECES),
                },
            ),
            Rule(
                "string_to_array($s::text, $d::text, $n::text)",
                {
                    **_ch(Rewrite(_to_array)),
                    _DUCKDB: "list_transform("
                    + _DUCKDB_PIECES
                    + ", lambda _x: CASE WHEN _x = $n THEN NULL ELSE _x END)",
                    **trino.on_trino(
                        # REQ-913: template of holes the rule binds to the call's arguments
                        "transform("
                        + _TRINO_PIECES
                        + ", _x -> CASE WHEN _x = $n THEN NULL ELSE _x END)"
                    ),
                },
            ),
        ),
        limitations={
            _CH: (
                Limitation(
                    "A NULL text that is no literal raises 0A000: ClickHouse holds no NULL of an "
                    "array."
                ),
            )
        },
    ),
)

_ANY_NULL = "$s IS NULL OR $m IS NULL OR $e IS NULL"
_MOST = "(toInt64($m) - 4)"
# REQ-913: template text forms of constant pieces, authored once
_LONG = f"$m >= 4 AND lengthUTF8($s) > {_MOST}"
# REQ-913: template text forms of constant pieces, authored once
_CLIPPED = f"substringUTF8($s, 1, greatest({_MOST}, 0))"
# REQ-913: template text forms of constant pieces, authored once
_ONLY_SPACES = f"match(substringUTF8($s, greatest({_MOST}, 0) + 1), '^ *$')"


def _too_long(type_name: str) -> str:
    # REQ-913: template text forms of constant pieces, authored once
    return ch_fail("22001", f"value too long for type {type_name}").format(
        condition=f"{_LONG} AND NOT $e AND NOT {_ONLY_SPACES}"
    )


# REQ-913: template text forms of constant pieces, authored once
_VARCHAR = _checked(
    [_too_long("character varying")], f"if({_ANY_NULL}, NULL, if({_LONG}, {_CLIPPED}, $s))"
)

#: The most characters a bpchar is padded to here: PostgreSQL's longest declared length.
_MOST_PADDED = 10485760
#: PostgreSQL's most bytes of one allocation (MaxAllocSize), past which it raises XX000.
_MAX_ALLOC = 1073741823
# REQ-913: template text forms of constant pieces, authored once
_SHORT = f"$m >= 4 AND lengthUTF8($s) < {_MOST}"
# REQ-913: template text forms of constant pieces, authored once
_PAST_ALLOC = f"{_SHORT} AND {_MOST} + (length($s) - lengthUTF8($s)) + 4 > {_MAX_ALLOC}"
# REQ-913: template text forms of constant pieces, authored once
_PADDING = f"toUInt64(if({_MOST} > {_MOST_PADDED}, 0, greatest({_MOST} - lengthUTF8($s), 0)))"
# REQ-913: template text forms of constant pieces, authored once
_BPCHAR = _checked(
    [
        _too_long("character"),
        ch_fail("XX000", "invalid memory alloc request size").format(condition=_PAST_ALLOC),
        ch_fail(
            "0A000", f"bpchar() of a length past {_MOST_PADDED} has no form on clickhouse"
        ).format(condition=f"{_SHORT} AND {_MOST} > {_MOST_PADDED} AND NOT ({_PAST_ALLOC})"),
    ],
    f"if({_ANY_NULL}, NULL, if($m < 4, $s, if({_LONG}, {_CLIPPED}, "
    f"concat($s, repeat(' ', {_PADDING})))))",
)


def _held_character(value: exp.Expr) -> exp.Expr:
    """A text literal cast to character(n) as PostgreSQL holds it: its first n characters, padded
    with spaces to n (n is 1 where none is said). ClickHouse's cast to its String keeps the text
    as written. Any other value is as it stands."""
    node = value.unnest()
    if not (isinstance(node, exp.Cast) and node.to.is_type(exp.DataType.Type.CHAR)):
        return value
    text = _constant(node.this)
    if text is None:
        return value
    params = node.to.expressions
    length = int(params[0].this.this) if params else 1
    return exp.Literal.string(text[:length].ljust(length))


def _bpchar(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """bpchar of a text, a typmod and whether the cast is explicit, its character literal held as
    PostgreSQL holds it (:func:`_held_character`)."""
    call = trino.called(node)
    if call is None or len(call[1]) != 3:
        return None
    text, typmod, explicit = call[1]
    form = replacement(_BPCHAR, dialect, "bpchar($s, $m, $e)")
    return graft(form, {"s": _held_character(text), "m": typmod, "e": explicit})


LENGTH_CASTS: tuple[Feature, ...] = (
    Feature(
        "varchar",
        FAMILY,
        "Text cast to character varying of a declared length (its typmod).",
        read=Side(
            rules=(
                Rule("varchar($s, $m, $e)", _ch(_VARCHAR)),
                Rule("varchar($s::name)", _ch("CAST($s AS Nullable(String))")),
            )
        ),
    ),
    Feature(
        "bpchar",
        FAMILY,
        "Text cast to character of a declared length (its typmod), padded with spaces.",
        read=Side(
            rules=(Rule("bpchar($s, $m, $e)", _ch(Rewrite(_bpchar))),),
            limitations={
                _CH: (
                    Limitation(
                        f"A length past {_MOST_PADDED} characters that pads the text raises "
                        "0A000; past PostgreSQL's allocation it raises XX000, as PostgreSQL does."
                    ),
                )
            },
        ),
    ),
)

#: The most bytes of a name (NAMEDATALEN - 1).
_NAME_BYTES = 63
_SUFFIX = "concat('_', toString($o))"
_NAME_CHARS = _CHARACTERS.format("$n")
# REQ-913: template text forms of constant pieces, authored once
NAMECONCATOID = Feature(
    "nameconcatoid",
    FAMILY,
    "A name and an oid joined by an underscore, the name cut to fit a name's 63 bytes.",
    read=Side(
        rules=(
            Rule(
                "nameconcatoid($n, $o)",
                _ch(
                    f"if($n IS NULL OR $o IS NULL, NULL, concat(arrayStringConcat("
                    f"arrayFilter((_c, _b) -> _b <= {_NAME_BYTES} - length({_SUFFIX}), {_NAME_CHARS}, "
                    f"arrayCumSum(arrayMap(_c -> toInt64(length(_c)), {_NAME_CHARS})))), {_SUFFIX}))"
                ),
            ),
        )
    ),
)

# --- text by characters: ClickHouse's String functions read bytes, its UTF8 kin characters --------

_NULL_OF = "$t IS NULL OR $n IS NULL"

#: left and right of a count of characters (varlena.c's text_left and text_right): a negative count
#: is all but that many from the other end. right of the least integer is the whole text: its
#: negation overflows, as PostgreSQL's does, to itself.
# REQ-913: template text forms of constant pieces, authored once
LEFT_RIGHT: tuple[Feature, ...] = (
    Feature(
        "left",
        FAMILY,
        "The first characters of a text; a negative count all but the last.",
        read=Side(
            rules=(
                Rule(
                    "left($t::text, $n::integer)",
                    _ch(ch_once(f"if({_NULL_OF}, NULL, leftUTF8($t, $n))")),
                ),
            )
        ),
    ),
    Feature(
        "right",
        FAMILY,
        "The last characters of a text; a negative count all but the first.",
        read=Side(
            rules=(
                Rule(
                    "right($t::text, $n::integer)",
                    {
                        **_ch(
                            ch_once(
                                f"if({_NULL_OF}, NULL, if($n = -2147483648, $t, rightUTF8($t, $n)))"
                            )
                        ),
                        # DuckDB's right of the least integer is the empty text.
                        "duckdb": "CASE WHEN $n = -2147483648 THEN $t ELSE right($t, $n) END",
                    },
                ),
            )
        ),
    ),
)

# REQ-913: template text forms of constant pieces, authored once
REVERSE = Feature(
    "reverse",
    FAMILY,
    "A text's characters in reverse order.",
    # By its code points, as PostgreSQL's (ClickHouse's regular expressions read UTF-8): the
    # server's (24.3) reverseUTF8 reverses a four-byte character's bytes.
    read=Side(
        rules=(
            Rule(
                "reverse($t::text)",
                {
                    **_ch(
                        "if($t IS NULL, NULL, arrayStringConcat(arrayReverse("
                        + _CHARACTERS.format("$t")
                        + ")))"
                    ),
                    # DuckDB's reverse keeps a grapheme's code points together; its split of ''
                    # is the code points.
                    _DUCKDB: "array_to_string(list_reverse(string_split($t, '')), '')",
                },
            ),
        )
    ),
)

#: substr and substring of a text by characters (text_substring): from max($s, 1) to $s + $l, none
#: before 1; a negative length 22011, raised beside the length (throwIf answers 0 where it does
#: not raise). ClickHouse's max2 answers NULL of a NULL (its greatest passes over one), as a
#: Float64, which holds every integer's sum here exactly.
_FROM = "toInt64(max2($s, 1))"
_LENGTH = (
    "($l + "
    + ch_fail("22011", "negative substring length not allowed").format(condition="$l < 0")
    + ")"
)
# REQ-913: template text forms of constant pieces, authored once
_SUBSTR = f"substringUTF8($t, {_FROM})"
# REQ-913: template text forms of constant pieces, authored once
_LENGTH_CHECKED = f"substringUTF8($t, $s, {_LENGTH})"
# REQ-913: template text forms of constant pieces, authored once
_SUBSTR_FOR = f"substringUTF8($t, {_FROM}, toInt64(max2($s + {_LENGTH} - {_FROM}, 0)))"
#: The same of a length that is a constant 0 or more: nothing to raise (a range's form writes many,
#: and each raise costs ClickHouse's analysis of the statement).
# REQ-913: template text forms of constant pieces, authored once
_SUBSTR_FOR_COUNTED = f"substringUTF8($t, {_FROM}, toInt64(max2($s + $l - {_FROM}, 0)))"
#: The mark of a substring of a range's own text (its bounds' text and its brackets, ASCII), which
#: provisa.transpiler.pg_ranges writes: its bytes are its characters, so no row reads it by
#: characters.
RANGE_TEXT = "range_text"
#: The most nodes of an argument a form may name several times as it is.
_SMALL = 24


def _size(argument: exp.Expr) -> int:
    return sum(1 for _ in argument.walk())


#: A start of a constant 1 or more and a length of a constant 0 or more: ClickHouse's own reading of
#: them is PostgreSQL's, and a statement's own forms (a range's text) write many such calls.
_SUBSTR_PLAIN = "substringUTF8($t, $s)"
_SUBSTR_FOR_PLAIN = "substringUTF8($t, $s, $l)"


def _substring_of(plain: str, checked: str, pattern: str):
    def rewrite(node: exp.Expr, dialect: str) -> exp.Expr | None:
        from provisa.transpiler.function_macros import _constant

        call = trino.called(node)
        if call is None or node.meta.get(RANGE_TEXT):
            return None  # a range's own text, ASCII: the engine's substring of its bytes
        args = call[1]
        holes = "tsl"[: len(args)]
        start = _constant(args[1]) if len(args) > 1 else None
        length = _constant(args[2]) if len(args) > 2 else 0  # noqa: PLR2004 -- the length's place
        from_one = start is not None and start >= 1
        if from_one and (len(args) == 2 or (length is not None and length >= 0)):  # noqa: PLR2004
            form = plain
        elif from_one:
            form = _LENGTH_CHECKED  # only the length is read twice: whether it is negative
        elif len(args) == 3 and length is not None and length >= 0:  # noqa: PLR2004
            form = _SUBSTR_FOR_COUNTED
        else:
            form = checked
        # An argument read several times is bound once (a lambda's) only where it is a large
        # tree: a range's form nests many such calls, and ClickHouse's analysis of a lambda costs
        # more than a few nodes named twice.
        bindings = dict(zip(holes, args, strict=True))
        heavy = frozenset(
            h for h, a in bindings.items() if _size(a) > _SMALL and form.count(f"${h}") > 1
        )
        return graft(replacement(ch_once(form, heavy), dialect, pattern), bindings)

    rewrite.__doc__ = "substr of a text by characters; a constant start and length as they are."
    rewrite.__qualname__ = f"substr_of_text_{len(pattern)}"
    return Rewrite(rewrite)


_SUBSTR_PATTERN = "substr($t::text, $s::integer)"
_SUBSTR_FOR_PATTERN = "substr($t::text, $s::integer, $l::integer)"

SUBSTRINGS = Feature(
    "substr",
    FAMILY,
    "A text's characters from a position, for a count.",
    read=Side(
        rules=(
            Rule(_SUBSTR_PATTERN, _ch(_substring_of(_SUBSTR_PLAIN, _SUBSTR, _SUBSTR_PATTERN))),
            Rule(
                _SUBSTR_FOR_PATTERN,
                _ch(_substring_of(_SUBSTR_FOR_PLAIN, _SUBSTR_FOR, _SUBSTR_FOR_PATTERN)),
            ),
        )
    ),
)

#: lpad and rpad (varlena.c's lpad and rpad): a count of no characters is the empty text, a text as
#: long as the count or longer its first characters, an empty fill no padding. Past 536870911
#: characters PostgreSQL's 54000 (four bytes each overflow an integer), past 268435455 its XX000
#: (more than its allocation's bound).
_PAD_RAISES = [
    ch_fail("54000", "requested length too large").format(condition="$n > 536870911"),
    ch_fail("XX000", "invalid memory alloc request size").format(
        condition="$n > 268435455 AND $n <= 536870911"
    ),
]


def _padded(left: bool, fill: str) -> str:
    """The text, filled to $n characters by repeats of ``fill`` (ClickHouse's leftPadUTF8 reads
    only a constant fill), or its first $n characters."""
    count = "greatest(toInt64($n), 0)"
    # REQ-913: template text forms of constant pieces, authored once
    need = f"greatest({count} - toInt64(lengthUTF8($t)), 0)"
    # REQ-913: template text forms of constant pieces, authored once
    repeats = f"repeat({fill}, toUInt64(intDiv({need}, greatest(lengthUTF8({fill}), 1)) + 1))"
    # REQ-913: template text forms of constant pieces, authored once
    filling = f"leftUTF8({repeats}, {need})"
    # REQ-913: template text forms of constant pieces, authored once
    filled = f"concat({filling}, $t)" if left else f"concat($t, {filling})"
    # REQ-913: template text forms of constant pieces, authored once
    return ch_once(
        _checked(
            _PAD_RAISES,
            f"multiIf($t IS NULL OR $n IS NULL OR {fill} IS NULL, NULL, $n <= 0, '', "
            f"{fill} = '' OR $n > 268435455 OR lengthUTF8($t) >= {count}, leftUTF8($t, {count}), "
            f"{filled})",
        )
    )


def _duckdb_padded(left: bool) -> str:
    """lpad or rpad on DuckDB: guards against an empty fill string, which DuckDB raises on
    natively (REQ-2236, K26). An empty fill returns the text's first $n characters."""
    fn = "LPAD" if left else "RPAD"
    # REQ-913: template DuckDB lpad/rpad form, holes take the argument nodes
    return (
        f"CASE WHEN $t IS NULL OR $n IS NULL OR $f IS NULL THEN CAST(NULL AS VARCHAR) "
        f"WHEN $n <= 0 THEN '' "
        f"WHEN $f = '' THEN LEFT($t, $n) "
        f"ELSE {fn}($t, $n, $f) END"
    )


# REQ-913: template text forms of constant pieces, authored once
PADS: tuple[Feature, ...] = tuple(
    Feature(
        name,
        FAMILY,
        summary,
        read=Side(
            rules=(
                Rule(f"{name}($t::text, $n::integer)", _ch(_padded(left, "' '"))),
                Rule(
                    f"{name}($t::text, $n::integer, $f::text)",
                    {**_ch(_padded(left, "$f")), _DUCKDB: _duckdb_padded(left)},
                ),
            )
        ),
    )
    for name, left, summary in (
        ("lpad", True, "A text filled on the left to a count of characters."),
        ("rpad", False, "A text filled on the right to a count of characters."),
    )
)

#: ascii: the code point of a text's first character (a UTF-8 database), 0 of the empty text.
_BYTE = "toUInt32(reinterpretAsUInt8(substring($t, {}, 1)))"
_B1, _B2, _B3, _B4 = (_BYTE.format(i) for i in range(1, 5))
# REQ-913: template text forms of constant pieces, authored once
_ASCII = ch_once(
    f"if($t IS NULL, NULL, multiIf($t = '', 0, {_B1} < 0x80, {_B1}, "
    f"{_B1} < 0xE0, bitOr(bitShiftLeft(bitAnd({_B1}, 0x1F), 6), bitAnd({_B2}, 0x3F)), "
    f"{_B1} < 0xF0, bitOr(bitOr(bitShiftLeft(bitAnd({_B1}, 0x0F), 12), "
    f"bitShiftLeft(bitAnd({_B2}, 0x3F), 6)), bitAnd({_B3}, 0x3F)), "
    f"bitOr(bitOr(bitShiftLeft(bitAnd({_B1}, 0x07), 18), bitShiftLeft(bitAnd({_B2}, 0x3F), 12)), "
    f"bitOr(bitShiftLeft(bitAnd({_B3}, 0x3F), 6), bitAnd({_B4}, 0x3F)))))"
)
ASCII = Feature(
    "ascii",
    FAMILY,
    "The code point of a text's first character.",
    read=Side(rules=(Rule("ascii($t::text)", _ch(_ASCII)),)),
)

#: initcap (formatting.c's str_initcap): each character upper case after one that is no letter or
#: digit, lower case after one that is. DuckDB's own (sqlglot's form) starts a word only after a
#: listed punctuation character, where PostgreSQL starts one after any character that is not
#: alphanumeric -- a combining mark among them. The text in runs of letters and digits (Unicode's
#: L and N) and runs of the rest: a run of letters and digits is capitalized, and the first character of
#: any other run is lower case after one of letters and digits.
_INITCAP = (
    r"array_to_string(list_transform(regexp_extract_all($t, '[\pL\pN]+|[^\pL\pN]+'), "
    r"(_w, _i) -> CASE WHEN regexp_matches(_w, '^[\pL\pN]') "
    "THEN upper(left(_w, 1)) || lower(substring(_w, 2)) "
    "WHEN _i > 1 THEN lower(left(_w, 1)) || upper(substring(_w, 2)) "
    "ELSE upper(_w) END), '')"
)

INITCAP = Feature(
    "initcap",
    FAMILY,
    "A text with the first letter of each word upper case and the rest lower case.",
    read=Side(rules=(Rule("initcap($t::text)", {_DUCKDB: _INITCAP}),)),
)

#: A character(n) literal's lengths and text (varchar.c's bpcharlen, bpcharoctetlen, rtrim1 and
#: bpchar_name): its characters without trailing spaces, its bytes with them, its text without
#: them. ClickHouse holds the literal as the text written, unpadded: each is answered here of the
#: literal as PostgreSQL holds it (:func:`_held_character`).
_OF_CHARACTER = {
    "char_length": lambda held: exp.Literal.number(len(held.rstrip(" "))),
    "character_length": lambda held: exp.Literal.number(len(held.rstrip(" "))),
    "length": lambda held: exp.Literal.number(len(held.rstrip(" "))),
    "octet_length": lambda held: exp.Literal.number(len(held.encode())),
    "text": lambda held: exp.Literal.string(held.rstrip(" ")),
}
#: name of a character literal is its text clipped to NAMEDATALEN - 1 bytes at a character.
_NAME_BYTES = 63


def _name_of(held: str) -> exp.Expr:
    text = held.rstrip(" ")
    while len(text.encode()) > _NAME_BYTES:
        text = text[:-1]
    return exp.Literal.string(text)


def _of_character_literal(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """char_length, length, octet_length, text and name of a character(n) literal, as PostgreSQL
    holds it; any other argument keeps what it had."""
    call = trino.called(node)
    if call is None or len(call[1]) != 1:
        return None
    argument = call[1][0].unnest()
    if not (isinstance(argument, exp.Cast) and argument.to.is_type(exp.DataType.Type.CHAR)):
        return None
    held = _held_character(argument)
    if not (isinstance(held, exp.Literal) and held.is_string):
        return None
    for name in sorted(call[0]):
        if name in _OF_CHARACTER:
            return exp.alias_(_OF_CHARACTER[name](held.this), name)
        if name == "name":
            return exp.alias_(_name_of(held.this), name)
    return None


OF_CHARACTER = Feature(
    "character literal",
    FAMILY,
    "The lengths and text of a character(n) literal, its padding as PostgreSQL holds it.",
    read=Side(
        rules=(
            Rule(
                None,
                {
                    engine: Rewrite(
                        _of_character_literal,
                        mentions=r"\b(?:char_length|character_length|length|octet_length|text"
                        r"|name)\s*\(",
                        # Before bytea's patterns of the same names, which keep what is no bytea.
                        first=True,
                    )
                    for engine in (_CH, _DUCKDB)
                },
            ),
        )
    ),
)

#: lower(text) and upper(text) on ClickHouse (REQ-2236, amended 2026-12-05, CASE FOLDING ON
#: CLICKHOUSE): no rule, for transpile writes each per ClickHouse product (clickhouse_case_fold).
_CASE_FOLD = (
    "A ClickHouse server folds every letter ({server}). The embedded ClickHouse (chDB) has no "
    "Unicode fold, so there it folds through translateUTF8 over a stated mapping: each letter of "
    f"{case_fold.BOUND_TEXT} whose other case is one character. A letter outside that bound is "
    "left as written."
)
CASE_FOLDS = tuple(
    Feature(
        f"{name}(text)",
        FAMILY,
        summary,
        read=Side(limitations={_CH: (Limitation(_CASE_FOLD.format(server=f"{name}UTF8")),)}),
    )
    for name, summary in (
        ("lower", "A text with every letter lower case."),
        ("upper", "A text with every letter upper case."),
    )
)

#: The family's place in the grid (polyfill.GRID), which tries the rules of one function in
#: the order of their families.
#: Order: a text's rows are read before bytea's, whose rows of one name keep what is no bytea.
ORDER = 330
FEATURES: tuple[Feature, ...] = (
    *TRIMS,
    TRANSLATE,
    REPLACE,
    OVERLAY,
    STRING_TO_ARRAY,
    *LENGTH_CASTS,
    NAMECONCATOID,
    *LEFT_RIGHT,
    REVERSE,
    SUBSTRINGS,
    *PADS,
    ASCII,
    INITCAP,
    OF_CHARACTER,
    *CASE_FOLDS,
)
