# Copyright (c) 2026 Kenneth Stott
# Canary: 3f6b2d8e-91c4-4a7e-b5d2-7e0c4a19f863
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""regexp_replace's flags (REQ-2236; replayed against postgres:17.11 by the function support
measure, REQ-2171).

PostgreSQL's regexp_replace replaces the first match unless its flags say ``g`` (every match), and
reads ``i`` as case-insensitive and ``c`` as case-sensitive, the last of the two winning. Trino's
and ClickHouse's three-argument form replaces every match and takes no flags: a fourth argument was
sent as written, and Trino's reading of the statement dropped it, so ``'i'`` answered every match,
case-sensitively. Here the flags are read from the call: a case-insensitive pattern is the
pattern in ``(?i:...)``; the first match is the pattern with the text before and after it held,
so the replacement is that match's alone. A flag of another kind, a flag that is no constant, and a
first match whose pattern or replacement is no constant or names the whole match (``\\0``) or a
group by number in the pattern are refused by name. The start and N forms are other rows."""

# Requirements: REQ-2236, REQ-2171

from __future__ import annotations

import functools
import re
from collections.abc import Sequence

import sqlglot.expressions as exp

from provisa.transpiler import are_re2, pg_forms_system
from provisa.transpiler.form_templates import template
from provisa.transpiler.polyfill import trino
from provisa.transpiler.polyfill.grid import Feature, Limitation, Rule, Side, written_in
from provisa.transpiler.polyfill.matching import graft, graft_once, once
from provisa.transpiler.polyfill.notation import Refusal, Refused, Rewrite, replacement
from provisa.transpiler.polyfill.numbers import ch_fail, ch_only

FAMILY = "regular expressions"

#: The meta key of a match whose pattern is the engine's own flavour, written by Provisa
#: (transpile._regex_found): it is no PostgreSQL pattern, so it is not read as one here.
ENGINE_PATTERN = "engine_pattern"

#: The dialects whose own regexp_replace replaces every match and reads no flags.
_FLAGS_READ_HERE = ("trino", "presto", "athena", "clickhouse")

#: The flags read here: every match, case-insensitive, case-sensitive, and tight syntax (the
#: default, which changes nothing).
_EVERY, _NO_CASE, _CASE, _TIGHT = "g", "i", "c", "t"


def refusal(dialect: str) -> Refusal:
    """What a call no form writes on ``dialect`` is refused with."""
    return Refusal("0A000", f"regexp_replace() has no form on {dialect}")


def said_text(value: exp.Expr) -> exp.Expr:
    """A string literal cast to text as the literal, which is what sqlglot reads a format from."""
    if isinstance(value, exp.Cast) and value.to.is_type("text") and value.this.is_string:
        return value.this
    return value


#: A group the pattern captures by number: its numbers move with the text held before it.
_BACKREFERENCE = re.compile(r"\\\d")
#: What a pattern's text can be: an escape, a bracket expression, or a group it captures by.
_PATTERN_PART = re.compile(r"\\.|\[\^?\]?(?:\\.|\[:\w+:\]|[^\]])*\]|\((?!\?)", re.DOTALL)
#: What a replacement says other than its literal text: \\, \N, or a $.
_REPLACEMENT_PART = re.compile(r"\\(\\|\d)|\$")


def _past_the_text_before(replacement: str, pattern: str, dialect: str) -> str:
    """``replacement`` for the first match's form, where the text before the match is group 1:
    PostgreSQL's \\N is the engine's $N+1, nothing for a group the pattern lacks, and a $ is
    literal."""
    groups = sum(part.group() == "(" for part in _PATTERN_PART.finditer(pattern))

    def written(part: re.Match[str]) -> str:
        said = part.group(1)
        if said is None:
            return "\\$"
        if said == "\\":
            return part.group()
        if said == "0":
            raise Refused(refusal(dialect))
        return f"${int(said) + 1}" if int(said) <= groups else ""

    return _REPLACEMENT_PART.sub(written, replacement)


def _flags(said: exp.Expr | None, dialect: str) -> tuple[bool, bool]:
    """Whether the flags say every match, and whether they say case-insensitive."""
    if said is None:
        return False, False
    written = said_text(said)
    if not (isinstance(written, exp.Literal) and written.is_string):
        raise Refused(refusal(dialect))
    every, no_case = False, False
    for flag in written.this:
        if flag == _EVERY:
            every = True
        elif flag in (_NO_CASE, _CASE):
            no_case = flag == _NO_CASE
        elif flag != _TIGHT:
            raise Refused(refusal(dialect))
    return every, no_case


def _is_null(value: exp.Expr) -> bool:
    value = value.unnest()
    return isinstance(value.this if isinstance(value, exp.Cast) else value, exp.Null)


def _no_case(pattern: exp.Expr) -> exp.Expr:
    """``pattern`` read case-insensitively: in a group of its own, so its alternatives stay in it."""
    if isinstance(pattern, exp.Literal) and pattern.is_string:
        return exp.Literal.string(f"(?i:{pattern.this})")
    return exp.DPipe(
        this=exp.DPipe(this=exp.Literal.string("(?i:"), expression=pattern),
        expression=exp.Literal.string(")"),
    )


def _first_match(value: exp.Expr, pattern: exp.Expr, replacement: exp.Expr, dialect: str):
    """The first match replaced alone, or a refusal of what no form writes."""
    if not (isinstance(pattern, exp.Literal) and isinstance(replacement, exp.Literal)):
        raise Refused(refusal(dialect))
    if _BACKREFERENCE.search(pattern.this):  # its group numbers move with the text before
        raise Refused(refusal(dialect))
    written = _past_the_text_before(replacement.this, pattern.this, dialect)
    return exp.RegexpReplace(
        this=value,
        expression=exp.Literal.string(f"(?s)^(?<before>.*?)(?:{pattern.this})(?<after>.*)$"),
        replacement=exp.Literal.string(f"${{before}}{written}${{after}}"),
    )


def _is_empty_text(value: exp.Expr) -> bool:
    return isinstance(value, exp.Literal) and value.is_string and value.this == ""


#: The empty pattern on ClickHouse (REQ-2236): it matches before each character and at the end, so
#: PostgreSQL's first match puts the replacement before the text, and every match puts it before
#: each character and after the last. ClickHouse's replaceRegexpOne and replaceRegexpAll answer the
#: text unchanged (or raise, before 26.x), so the answer is written here. $v is the text, $r the
#: replacement's literal.
_CH_EMPTY_FIRST = "concat($r, $v)"
_CH_EMPTY_EVERY = (
    "if($v IS NULL, NULL, concat(arrayStringConcat(arrayMap("
    "_i -> concat($r, substringUTF8(ifNull($v, ''), _i, 1)), "
    "range(1, toUInt64(lengthUTF8(ifNull($v, ''))) + 1))), $r))"
)


def _ch_empty_pattern(value: exp.Expr, said: exp.Expr, every: bool) -> exp.Expr:
    """regexp_replace of the empty pattern on ClickHouse (_CH_EMPTY_FIRST, _CH_EMPTY_EVERY). A
    replacement that is no literal, or that holds a backslash (an escape PostgreSQL reads), is
    refused by name."""
    if not (isinstance(said, exp.Literal) and said.is_string) or "\\" in said.this:
        raise Refused(refusal("clickhouse"))
    form = _CH_EMPTY_EVERY if every else _CH_EMPTY_FIRST
    return graft(
        replacement(form, "clickhouse", "f($v, $r)"),
        {"v": value, "r": exp.Literal.string(said.this)},
    )


#: A pattern that matches the empty text, every match on ClickHouse (REQ-2236): PostgreSQL's g flag
#: replaces an empty match and copies the next character before it searches again, where
#: ClickHouse's replaceRegexpAll stops at the first empty match (regexp_replace('abc', 'x*', '-',
#: 'g') is -a-b-c- on PostgreSQL, -abc on ClickHouse). Where the pattern is a literal and the
#: replacement a literal that holds no backslash, PostgreSQL's search is written here: at each
#: character from the first, the pattern's match there is replaced, and an empty match copies the
#: character after it; a character where nothing matches is copied. At the first character the
#: pattern is read anchored ($a, $ga); past it, behind the one character before ($b, $gb: the
#: pattern after ^(?s:.)), so a ^ or \A matches only at the text's start or after a newline as
#: the pattern says, and a word boundary sees the character before it. $v is the text, $p the
#: pattern, $e the pattern with its word boundaries matching everywhere (are_re2.Re2.loose), $r
#: the replacement's literal.
_CH_EMPTY_MATCH_EVERY = (
    "if(match('', $e), if($v IS NULL, NULL, tupleElement(arrayFold("
    "(_acc, _i, _l) -> if(_i < tupleElement(_acc, 2), _acc, if(_l < 0, "
    "tuple(concat(tupleElement(_acc, 1), substringUTF8(ifNull($v, ''), _i, 1)), toUInt64(_i + 1)), "
    "tuple(concat(tupleElement(_acc, 1), $r, "
    "if(_l = 0, substringUTF8(ifNull($v, ''), _i, 1), '')), toUInt64(_i + greatest(_l, 1))))), "
    "range(1, toUInt64(lengthUTF8(ifNull($v, ''))) + 2), "
    "arrayMap(_i -> if(if(_i = 1, match(ifNull($v, ''), $a), "
    "match(substringUTF8(ifNull($v, ''), _i - 1), $b)), toInt64(lengthUTF8(if(_i = 1, "
    "extract(ifNull($v, ''), $ga), "
    "extract(substringUTF8(ifNull($v, ''), _i - 1), $gb)))), -1), "
    "range(1, toUInt64(lengthUTF8(ifNull($v, ''))) + 2)), "
    "tuple('', toUInt64(1))), 1)), replaceRegexpAll($v, $p, $r))"
)
#: A pattern that matches the empty text where no form writes PostgreSQL's search: the pattern is
#: no literal, or the replacement is no literal or names one of the pattern's groups (a literal
#: replacement holding a backslash otherwise is _ch_every_walked's). It raises 0A000
#: where the pattern can match the empty text ($e: the pattern, its word boundaries matching
#: everywhere), and is replaceRegexpAll otherwise.
# REQ-913: template -- authored once at import of constant parts; its literals are holes
_CH_EMPTY_MATCH_RAISES = (
    "if("
    + ch_fail(
        "0A000",
        "regexp_replace() of a pattern that matches the empty text has no form on clickhouse",
    ).format(condition="match('', $e)")
    + " = 0, replaceRegexpAll($v, $p, $r), NULL)"
)


def _ch_every(value: exp.Expr, pattern: exp.Expr, said: exp.Expr, re2: are_re2.Re2 | None):
    """regexp_replace with the g flag on ClickHouse: replaceRegexpAll, or PostgreSQL's search where
    the pattern matches the empty text (_CH_EMPTY_MATCH_EVERY, else _CH_EMPTY_MATCH_RAISES).
    ``re2`` is the literal pattern as RE2 reads it (are_re2), None for a pattern that is no
    literal, which RE2 reads as it is."""
    plain = isinstance(said, exp.Literal) and said.is_string and "\\" not in said.this
    if re2 is None:
        return graft(
            replacement(_CH_EMPTY_MATCH_RAISES, "clickhouse", "f($v, $p, $r, $e)"),
            {"v": value, "p": pattern, "r": said, "e": pattern},
        )
    written = exp.Literal.string(re2.text)
    held = _ch_replacement(said, re2)
    literal = isinstance(said, exp.Literal) and said.is_string
    if not plain and literal and not _names_a_group(said.this, re2):
        return _ch_every_walked(value, written, said.this, held, re2)
    if not plain:
        return graft(
            replacement(_CH_EMPTY_MATCH_RAISES, "clickhouse", "f($v, $p, $r, $e)"),
            {"v": value, "p": written, "r": held, "e": exp.Literal.string(re2.loose)},
        )
    return graft(
        replacement(_CH_EMPTY_MATCH_EVERY, "clickhouse", "f($v, $p, $e, $r, $a, $b, $ga, $gb)"),
        {
            "v": value,
            "p": written,
            "e": exp.Literal.string(re2.loose),
            "r": said,
            "a": exp.Literal.string(f"^(?:{re2.text})"),
            "b": exp.Literal.string(f"^(?s:.)(?:{re2.text})"),
            "ga": exp.Literal.string(f"^((?:{re2.text}))"),
            "gb": exp.Literal.string(f"^(?s:.)((?:{re2.text}))"),
        },
    )


def _names_a_group(said: str, re2: are_re2.Re2) -> bool:
    """Whether the replacement ``said`` names one of the pattern's groups (\\1 to \\9)."""
    at = 0
    while at < len(said):
        if said[at] == "\\":
            following = said[at + 1 : at + 2]
            if following and following in "123456789" and int(following) <= re2.groups:
                return True
            at += 2
        else:
            at += 1
    return False


def _ch_every_walked(
    value: exp.Expr, written: exp.Expr, said: str, held: exp.Expr, re2: are_re2.Re2
) -> exp.Expr:
    """regexp_replace with the g flag of a literal replacement holding a backslash and naming no
    group of the pattern: where the pattern can match the empty text (_EMPTY_MATCHED), its
    matches found as PostgreSQL finds them (_ch_replace_walk, on text of LONGEST_BOUND characters at
    most, 0A000 by name beyond); replaceRegexpAll otherwise. A replacement naming a group keeps its
    refusal (_CH_EMPTY_MATCH_RAISES): PostgreSQL chooses a group's part of an empty match by the
    group's own preference, which the match's start and length do not say."""
    replaced, parts = _ch_replaced_by(said, re2)
    return _grafted(
        _ch_every_walked_form(re2.shortest, replaced),
        {
            "s": value,
            "b": exp.Literal.number(1),
            "n": exp.Literal.number(0),
            "p": written,
            "r": held,
            **_re2_literals(re2),
            **parts,
        },
    )


@functools.cache
def _ch_every_walked_form(shortest: bool, replaced: str) -> str:
    """_ch_every_walked's form, of the replacement's form ``replaced`` (_ch_replaced_by)."""
    checks, walked = _ch_replace_walk(shortest, replaced, every=True, when=_EMPTY_MATCHED)
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    answer = f"if({_EMPTY_MATCHED}, {walked}, replaceRegexpAll($s, $p, $r))"
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    return _with_checks(checks, f"CAST({answer} AS Nullable(String))")


#: The flags of regexp_replace on ClickHouse: g, and the option letters a pattern reads
#: (are_re2), PostgreSQL's 22023 for any other.
_CH_OPTION_LETTERS = frozenset("ceimnpqstwx")


def _ch_replace_flags(said: exp.Expr | None) -> tuple[bool, str]:
    """Whether the flags say every match, and the option letters they say."""
    if said is None:
        return False, ""
    written = said_text(said)
    if not (isinstance(written, exp.Literal) and written.is_string):
        raise Refused(refusal("clickhouse"))
    every, options = False, ""
    for flag in written.this:
        if flag == _EVERY:
            every = True
        elif flag in _CH_OPTION_LETTERS or flag == "b":
            options += flag
        else:
            raise Refused(
                Refusal("22023", f'invalid regular expression option: "{flag}"'), ruling=True
            )
    return every, options


def ch_translated(function: str, pattern: str, options: str) -> are_re2.Re2:
    """``pattern`` as ClickHouse's RE2 reads it as PostgreSQL does (are_re2): PostgreSQL's error
    where it rejects the pattern, a refusal by name where RE2 cannot express it."""
    try:
        return are_re2.translated(pattern, options)
    except are_re2.AreError as error:
        raise Refused(Refusal(error.sqlstate, error.message), ruling=True) from None
    except are_re2.NoForm as missing:
        raise Refused(_ch_refusal(function, f"of {missing.why}"), ruling=True) from None


def ch_leftmost(function: str, re2: are_re2.Re2) -> None:
    """Refuses by name a pattern whose match RE2 may choose otherwise than PostgreSQL
    (are_re2.Re2.leftmost), where ``function`` answers the match itself and not only whether there
    is one."""
    if re2.leftmost is not None:
        raise Refused(_ch_refusal(function, f"of {re2.leftmost}"), ruling=True)


#: The holes of the literals a form writes of a literal pattern (_re2_literals); a replacement's
#: literal parts are $r0, $r1 ... (_ch_replaced_by). REQ-913: a form's text is authored of
#: constant parts, one per shape, and parsed once (_grafted); the pattern's own text is a string
#: literal node bound to its hole, never text written into the form.
_HOLES = "$pp, $pw, $pl, $pg, $ma, $mb, $mo, $mf, $mt, $mw"


def _re2_literals(re2: are_re2.Re2) -> dict[str, exp.Expr]:
    """The string literals the forms write of the pattern ``re2``, each by its hole (_HOLES): the
    pattern ($pp), it as a group ($pw), it with its word boundaries matching everywhere ($pl), the
    text its bound refuses ($pg), and the patterns _ch_pg_matches finds PostgreSQL's matches by."""
    p = re2.text
    said = {
        "pp": p,
        "pw": "(" + p + ")",
        "pl": re2.loose,
        "ma": "\\A(?s:(.*?))(" + p + ")",
        "mb": "\\A(?s:.)(?s:(.*?))(" + p + ")",
        "mo": "\\A" + p + "\\z",
        "mf": "\\A" + p + "(?s:.)\\z",
        "mt": "\\A(?s:.)" + p + "\\z",
        "mw": "\\A(?s:.)" + p + "(?s:.)\\z",
    }
    if re2.bound is not None:
        said["pg"] = re2.bound[0]
    return {hole: exp.Literal.string(text) for hole, text in said.items()}


# --- PostgreSQL's matches where RE2 chooses another at the same start --------------------------

#: The longest text (in characters) PostgreSQL's matches are found in where RE2 chooses another
#: at the same start (are_re2.Re2.leftmost): each match's length is found by testing every length
#: from its start, a regex call each, so a text costs some n^2 calls; beyond the bound the call
#: raises 0A000 by name (REQ-2236).
LONGEST_BOUND = 256
#: The refusal beyond LONGEST_BOUND, of every function it bounds.
LONGEST_BEYOND = Refusal(
    "0A000",
    f"a pattern RE2 matches otherwise than PostgreSQL, on text of more than {LONGEST_BOUND} "
    "characters, has no form on clickhouse",
)


def _grafted(form: str, bindings: dict[str, exp.Expr]) -> exp.Expr:
    """``form`` on ClickHouse with each hole its binding: the form's pattern names every hole
    bound, so the form's text is parsed once (notation.replacement) whatever the nodes."""
    pattern = "f(" + ", ".join("$" + hole for hole in sorted(bindings)) + ")"
    return graft(replacement(form, _CH, pattern), bindings)


def _let(bindings: tuple[tuple[str, str], ...], body: str) -> str:
    """``body`` with each name bound to its value, read once (a lambda's parameters)."""
    names = ", ".join(name for name, _ in bindings)
    values = ", ".join("[" + value + "]" for _, value in bindings)
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    return f"arrayElement(arrayMap(({names}) -> {body}, {values}), 1)"


@functools.cache
def _ch_pg_matches(shortest: bool, limit: str) -> str:
    """The matches PostgreSQL finds in the text _t (of _len characters) from the start $b, at most
    ``limit`` of them: an Array(Tuple(Int64, Int64)) of each match's start (0 the first character)
    and length. Each is found as PostgreSQL finds it: from where the search is, the leftmost start
    where the pattern matches (RE2's: the text before it the shortest a match follows), and there
    the longest text the whole pattern matches (the shortest, where the pattern is non-greedy,
    ``shortest``, are_re2.Re2.shortest), tested a length at a time with the characters on either
    side as its context, from RE2's own match's length (which is one); the search goes on from its
    end, or one character past an empty match (src/backend/utils/adt/regexp.c). The patterns it
    matches by are holes (_re2_literals: $ma ahead, $mb behind, $mo alone, $mf before, $mt after,
    $mw between)."""
    fits = (
        "multiIf(_k = 0 AND _k + _l = _len, match(_t, $mo), "
        "_k = 0, match(substringUTF8(_t, 1, _l + 1), $mf), "
        "_k + _l = _len, match(substringUTF8(_t, _k), $mt), "
        "match(substringUTF8(_t, _k, _l + 2), $mw))"
    )
    lengths = "range(0, _r + 1)" if shortest else "arrayReverse(range(_r, _len - _k + 1))"
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    length = f"arrayFirst(_l -> {fits}, arrayMap(_x -> toInt64(_x), {lengths}))"
    found = "if(_p = 0, match(_t, $ma), match(substringUTF8(_t, _p), $mb))"
    groups = "if(_p = 0, extractGroups(_t, $ma), extractGroups(substringUTF8(_t, _p), $mb))"
    kept = "tupleElement(_acc, 2)"
    advanced = _let(
        (("_l", length),),
        # REQ-913: template -- a form of constant parts, one per shape; literals are holes
        f"tuple(if(_l = 0, _k + 1, _k + _l), arrayPushBack({kept}, tuple(_k, _l)), toUInt8(0))",
    )
    at = _let(
        (("_g", groups),),
        _let(
            (
                ("_k", "_p + toInt64(lengthUTF8(_g[1]))"),
                ("_r", "toInt64(lengthUTF8(_g[2]))"),
            ),
            advanced,
        ),
    )
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    step = (
        f"(_acc, _j) -> if(tupleElement(_acc, 3) = 1 OR tupleElement(_acc, 1) > _len, "
        f"tuple(tupleElement(_acc, 1), {kept}, toUInt8(1)), "
        + _let(
            (("_p", "tupleElement(_acc, 1)"),),
            f"if({found}, {at}, tuple(_p, {kept}, toUInt8(1)))",
        )
        + ")"
    )
    # The fold's accumulator is of a type that holds no NULL: a NULL start or limit answers NULL
    # before the fold is read (_ch_with_pg_matches), so its value here is never read.
    start = "greatest(toInt64(assumeNotNull($b)), 1) - 1"
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    steps = f"range(toUInt64(greatest(least(_len + 2, assumeNotNull({limit})), 0)))"
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    initial = f"tuple({start}, CAST([], 'Array(Tuple(Int64, Int64))'), toUInt8(0))"
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    return f"tupleElement(arrayFold({step}, {steps}, {initial}), 2)"


@functools.cache
def _ch_with_pg_matches(
    shortest: bool, limit: str, answer: str, when: str | None = None
) -> tuple[str, str]:
    """The check and the answer: ``answer`` of the text _t, its length _len and
    PostgreSQL's matches _m (_ch_pg_matches) in the text $s, NULL where $s is; the check raises
    0A000 by name on text longer than LONGEST_BOUND. ``when``, where the matches are found only
    under a condition (_EMPTY_MATCHED), is that condition: the check raises only where it holds,
    and the text the matches are found in is empty where it does not, so a branch not taken costs
    nothing."""
    beyond = ch_fail(LONGEST_BEYOND.sqlstate, LONGEST_BEYOND.message)
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    text = "ifNull($s, '')" if when is None else f"if({when}, ifNull($s, ''), '')"
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    body = _let(
        (("_t", text), ("_len", f"toInt64(lengthUTF8({text}))")),
        _let((("_m", _ch_pg_matches(shortest, limit)),), answer),
    )
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    longer = f"lengthUTF8($s) > {LONGEST_BOUND}"
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    check = beyond.format(condition=longer if when is None else f"{when} AND {longer}")
    # Strict: a NULL argument the matches or the answer read answers NULL.
    held = ("$s", "$b", *(hole for hole in ("$n", "$e") if hole in limit + answer))
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    read = " OR ".join(f"{hole} IS NULL" for hole in held)
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    return check, f"if({read}, NULL, {body})"


#: Whether the pattern can match the empty text anywhere in a text ($pl: are_re2.Re2.loose, its
#: word boundaries matching everywhere). RE2 skips such a match where PostgreSQL finds it
#: (countMatches, extractAll and replaceRegexpAll go past it), so PostgreSQL's matches are found
#: one by one there (_ch_pg_matches).
_EMPTY_MATCHED = "match('', $pl)"


def _ch_replaced_by(said: str, re2: are_re2.Re2) -> tuple[str, dict[str, exp.Expr]]:
    """PostgreSQL's replacement ``said`` of the match at _k of _l characters of _t: \\& the match,
    \\\\ a backslash, a backslash before anything else itself, and \\N nothing for a group the
    pattern lacks. A group the pattern has is refused by name: PostgreSQL chooses each group's part
    of the match by the group's own preference, which RE2 reads otherwise (are_re2.Re2.leftmost).
    The form, of one hole per literal part ($r0, $r1 ...), and each part's string literal."""
    parts: list[str] = []
    held: list[str] = []
    at = 0
    while at < len(said):
        c, following = said[at], said[at + 1 : at + 2]
        if c != "\\":
            held.append(c)
            at += 1
        elif following and following in "123456789":
            if int(following) <= re2.groups:
                ch_leftmost("regexp_replace", re2)
            at += 2
        elif following == "&":
            parts.append("".join(held))
            held = []
            at += 2
        else:
            held.append("\\")
            at += 2 if following == "\\" else 1
    parts.append("".join(held))
    return _ch_replaced_form(len(parts)), {
        f"r{at}": exp.Literal.string(part) for at, part in enumerate(parts)
    }


@functools.cache
def _ch_replaced_form(parts: int) -> str:
    """_ch_replaced_by's form of ``parts`` literal parts, the match between each two."""
    holes = ["$r" + str(at) for at in range(parts)]
    return "concat(" + ", substringUTF8(_t, _k + 1, _l), ".join(holes) + ")"


def _ch_replace_longest(
    value: exp.Expr,
    re2: are_re2.Re2,
    said: exp.Expr,
    start: exp.Expr,
    n: exp.Expr | None,
) -> exp.Expr:
    """regexp_replace of a pattern RE2 may match otherwise than PostgreSQL: PostgreSQL's matches
    from ``start`` (_ch_pg_matches), the Nth replaced (``n``; 0 every one), or, where ``n`` is
    None, every one. Text before ``start`` and between the matches is kept. A replacement that is
    no literal is refused by name."""
    if not (isinstance(said, exp.Literal) and said.is_string):
        raise Refused(refusal("clickhouse"))
    replaced, parts = _ch_replaced_by(said.this, re2)
    answer_node = _grafted(
        _ch_replace_longest_form(re2.shortest, replaced, n is None),
        {
            "s": value,
            "b": start,
            "n": n if n is not None else exp.Literal.number(0),
            **_re2_literals(re2),
            **parts,
        },
    )
    return _ch_bounded(value, re2, answer_node)


@functools.cache
def _ch_replace_longest_form(shortest: bool, replaced: str, every: bool) -> str:
    """_ch_replace_longest's form."""
    checks, answered = _ch_replace_walk(shortest, replaced, every=every)
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    return _with_checks(checks, f"CAST({answered} AS Nullable(String))")


@functools.cache
def _ch_replace_walk(
    shortest: bool, replaced: str, *, every: bool, when: str | None = None
) -> tuple[tuple[str, ...], str]:
    """The checks and the answer of regexp_replace by PostgreSQL's matches (_ch_pg_matches) of the
    text $s from the start $b: every one (``every``), else the Nth ($n; 0 every one), each replaced
    by the replacement's form ``replaced`` (_ch_replaced_by); ``when`` as _ch_with_pg_matches
    reads it."""
    none = "CAST([] AS Array(Tuple(Int64, Int64)))"
    if every:
        limit, chosen, checks = "_len + 2", "_m", ()
    else:
        limit = "if(toInt64($n) = 0, _len + 2, toInt64($n))"
        # REQ-913: template -- a form of constant parts, one per shape; literals are holes
        chosen = (
            f"if(toInt64($n) = 0, _m, if(length(_m) >= toInt64($n), [_m[toInt64($n)]], {none}))"
        )
        checks = (
            _invalid("start").format(condition="toInt64($b) < 1"),
            _invalid("n").format(condition="toInt64($n) < 0"),
        )
    ends = "if(_i = 1, 0, tupleElement(_c[_i - 1], 1) + tupleElement(_c[_i - 1], 2))"
    piece = _let(
        (("_k", "tupleElement(_c[_i], 1)"), ("_l", "tupleElement(_c[_i], 2)"), ("_e", ends)),
        # REQ-913: template -- a form of constant parts, one per shape; literals are holes
        f"concat(substringUTF8(_t, _e + 1, _k - _e), {replaced})",
    )
    last = "if(length(_c) = 0, 0, tupleElement(_c[-1], 1) + tupleElement(_c[-1], 2))"
    answer = _let(
        (("_c", chosen),),
        # REQ-913: template -- a form of constant parts, one per shape; literals are holes
        f"concat(arrayStringConcat(arrayMap(_i -> {piece}, arrayEnumerate(_c))), "
        f"substringUTF8(_t, {last} + 1))",
    )
    beyond, answered = _ch_with_pg_matches(shortest, limit, answer, when)
    return (*checks, beyond), answered


#: Where a pattern's character is read as itself: past no backslash, or an even run of them.
_UNESCAPED = r"(?:^|[^\\])(?:\\\\)*"
#: A locale's classes as RE2 names them in a bracket expression.
_CLASS_NAMES = "alnum|alpha|ascii|blank|cntrl|digit|graph|lower|print|punct|space|upper|word|xdigit"
#: What of a pattern that is no literal RE2 reads otherwise than PostgreSQL, or not at all: an
#: escape other than a punctuation character's, \a \d \D \f \n \r \t \v \A and the class
#: escapes \w \W \s \S (\b is a backspace in PostgreSQL's, \y \m \M \Z PostgreSQL's alone, a
#: digit a back reference ...); a (? other than (?: (lookaround, embedded options); a director; a
#: collating element, an equivalence class or a word constraint in a bracket expression; a bound
#: PostgreSQL reads otherwise ({,n}, past 255).
_OTHERWISE = (
    f"{_UNESCAPED}\\\\(?:[^!-/:-@\\[-`{{-~adDfnrtvAwWsS]|$)"
    f"|{_UNESCAPED}\\((?:\\?[^:]|\\*)"
    "|^\\*\\*\\*"
    "|\\[[^\\]]*\\[[.=]|\\[:[<>]:\\]"
    "|\\{,|\\{[0-9]*[0-9]{3}"
)
#: A class of a locale, which reads text beyond ASCII (and RE2's \\s the vertical tab) otherwise.
_LOCALE_CLASSES = f"{_UNESCAPED}\\\\[wWsS]|\\[:(?:{_CLASS_NAMES}):\\]"
_OTHER_TEXT = "[^\\x{0}-\\x{7F}]|\\x{0B}"
#: What of a pattern makes RE2's leftmost-first match differ from PostgreSQL's longest: an
#: alternative, a non-greedy quantifier, a repeated group (are_re2.Re2.leftmost, read the safe way).
_LEFTMOST = f"{_UNESCAPED}(?:\\||[*+?}}]\\?|\\)[*+?{{])"
_RUNTIME = "a pattern RE2 reads otherwise than PostgreSQL"
_RUNTIME_LEFTMOST = "a pattern of alternatives or quantifiers RE2 matches otherwise than PostgreSQL"


#: The patterns the run-time checks match a pattern that is no literal by, each a string literal
#: bound to its hole where the checks are grafted (_ch_checked, _safe).
_RUNTIME_LITERALS = {
    hole: exp.Literal.string(text)
    for hole, text in {
        "ko": _OTHERWISE,
        "kc": "[[]:",
        "kn": f"[[]:(?:{_CLASS_NAMES}):[]]",
        "kl": _LOCALE_CLASSES,
        "kt": _OTHER_TEXT,
        "kf": _LEFTMOST,
    }.items()
}

#: Whether a pattern that is no literal, $p, holds what RE2 reads otherwise ($ko: _OTHERWISE), or
#: a class RE2 names not ($kc, $kn).
_READ_OTHERWISE = "match($p, $ko) OR countMatches($p, $kc) != countMatches($p, $kn)"


def ch_runtime_checks(function: str, *, leftmost: bool) -> list[str]:
    """The run-time checks of a pattern that is no literal, $p, of the text $s: 0A000 by name where
    the pattern holds what RE2 reads otherwise than PostgreSQL (_OTHERWISE, a class name RE2 has
    not), a locale's class on text beyond ASCII, and (``leftmost``, where the function answers the
    match) what RE2 matches otherwise (_LEFTMOST). Their patterns are holes (_RUNTIME_LITERALS)."""
    otherwise = ch_fail("0A000", f"{function}() of {_RUNTIME} has no form on clickhouse")
    locale = ch_fail("0A000", f"{are_re2.LOCALE_CLASS} has no form on clickhouse")
    checks = [
        otherwise.format(condition=_READ_OTHERWISE),
        locale.format(condition="match($p, $kl) AND match($s, $kt)"),
    ]
    if leftmost:
        fail = ch_fail("0A000", f"{function}() of {_RUNTIME_LEFTMOST} has no form on clickhouse")
        checks.append(fail.format(condition="match($p, $kf)"))
    return checks


def _ch_checked(value: exp.Expr, pattern: exp.Expr, checks: list[str], answer: exp.Expr):
    """``answer`` where none of ``checks`` of the text ``value`` and the pattern raises."""
    return _grafted(
        _with_checks(checks, "$a"), {"s": value, "p": pattern, "a": answer, **_RUNTIME_LITERALS}
    )


def _safe(pattern: exp.Expr) -> exp.Expr:
    """A pattern that is no literal, or the empty pattern where it holds what RE2 reads otherwise:
    ClickHouse compiles a constant pattern before its check raises (ch_runtime_checks)."""
    return _grafted(_SAFE, {"p": pattern, **_RUNTIME_LITERALS})


_SAFE = "if(" + _READ_OTHERWISE + ", '', $p)"


def _dot_all(pattern: exp.Expr, flags: str = "s") -> exp.Expr:
    """A pattern that is no literal (_safe) with PostgreSQL's default options as RE2 reads them:
    . and a complemented bracket expression match a newline (RE2's s)."""
    return exp.Anonymous(this="concat", expressions=[exp.Literal.string(f"(?{flags})"), pattern])


def _ch_replacement(said: exp.Expr, re2: are_re2.Re2) -> exp.Expr:
    """PostgreSQL's replacement as ClickHouse's replaceRegexpOne and replaceRegexpAll read it:
    \\1 to \\9 the group (nothing for a group the pattern lacks), \\& the whole match (\\0), \\\\ a
    backslash, and a backslash before anything else itself. A replacement that is no literal is
    read as it is."""
    if not (isinstance(said, exp.Literal) and said.is_string):
        return said
    text, out, at = said.this, [], 0
    while at < len(text):
        c = text[at]
        if c != "\\":
            out.append(c)
            at += 1
            continue
        following = text[at + 1 : at + 2]
        if following and following in "123456789":
            out.append(f"\\{following}" if int(following) <= re2.groups else "")
            at += 2
        elif following == "&":
            out.append("\\0")
            at += 2
        elif following == "\\":
            out.append("\\\\")
            at += 2
        else:
            out.append("\\\\")
            at += 1
    return exp.Literal.string("".join(out))


def _ch_bounded(value: exp.Expr, re2: are_re2.Re2, answer: exp.Expr) -> exp.Expr:
    """``answer``, which is PostgreSQL's on text outside the pattern's bound (are_re2.Re2.bound);
    0A000 on text within it."""
    if re2.bound is None:
        return answer
    text, why = re2.bound
    return _grafted(
        _with_checks([_beyond_bound(why, "$v")], "$a"),
        {"v": value, "pg": exp.Literal.string(text), "a": answer},
    )


def _beyond_bound(why: str, value: str) -> str:
    """The check raising 0A000 by name where the text ``value`` holds what the pattern's bound
    refuses ($pg: are_re2.Re2.bound), ``why`` its message."""
    return ch_fail("0A000", f"{why} has no form on clickhouse").format(
        condition="match(" + value + ", $pg)"
    )


def _ch_replace(value: exp.Expr, pattern: exp.Expr, said: exp.Expr, flags: exp.Expr | None):
    """regexp_replace on ClickHouse: the empty pattern written here (_ch_empty_pattern); a
    literal pattern as RE2 reads it as PostgreSQL does (are_re2), its first match by
    replaceRegexpOne or every match (_ch_every); a pattern that is no literal as RE2 reads it."""
    every, options = _ch_replace_flags(flags)
    if _is_empty_text(pattern):
        return _ch_empty_pattern(value, said, every)
    if not (isinstance(pattern, exp.Literal) and pattern.is_string):
        if set(options) - {"c", "i", "t"}:
            raise Refused(refusal("clickhouse"))
        if not every:
            raise Refused(refusal("clickhouse"))
        checks = ch_runtime_checks("regexp_replace", leftmost=True)
        safe = _safe(pattern)
        read = _no_case(safe) if [f for f in options if f in "ic"][-1:] == ["i"] else safe
        answer = _ch_every(value, _dot_all(read), said, None)
        return _ch_checked(value, pattern, checks, answer)
    re2 = ch_translated("regexp_replace", pattern.this, options)
    if re2.leftmost is not None:
        n = None if every else exp.Literal.number(1)
        return _ch_replace_longest(value, re2, said, exp.Literal.number(1), n)
    if every:
        answer = _ch_every(value, pattern, said, re2)
    elif not (isinstance(said, exp.Literal) and said.is_string):
        raise Refused(refusal("clickhouse"))
    else:
        answer = exp.Anonymous(
            this="replaceRegexpOne",
            expressions=[value, exp.Literal.string(re2.text), _ch_replacement(said, re2)],
        )
    return _ch_bounded(value, re2, answer)


def flagged(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """regexp_replace with PostgreSQL's flags read: the first match or every one, its case."""
    if not isinstance(node, exp.RegexpReplace):
        return None
    said = node.args.get("modifiers")
    if said is not None and _is_null(said):
        return exp.Cast(this=exp.Null(), to=exp.DataType.build("TEXT"))  # strict
    value = node.this
    pattern = said_text(node.expression)
    replacement = said_text(node.args["replacement"])
    if dialect == "clickhouse":
        # The text and the replacement each evaluated once: the forms read them many times.
        return once(
            dialect,
            {"v": value, "r": replacement},
            lambda held: _ch_replace(held["v"], pattern, held["r"], said),
            {"p": pattern},
        )
    every, no_case = _flags(said, dialect)
    if no_case:
        pattern = _no_case(pattern)
    if every:
        return exp.RegexpReplace(this=value, expression=pattern, replacement=replacement)
    return _first_match(value, pattern, replacement, dialect)


#: The flags DuckDB's every-match form reads here: g with i or c (the last winning) and t.
_DUCKDB_FLAGS = frozenset((_EVERY, _NO_CASE, _CASE, _TIGHT))
#: A replacement's part that is the empty text on an empty match: \1 to \9 and \&.
_EMPTY_ON_EMPTY = re.compile(r"\\[1-9&]")


def _empty_on_empty_match(replacement: str) -> bool:
    """Whether ``replacement`` is the empty text where the match and each group are."""
    return _EMPTY_ON_EMPTY.sub("", replacement) == ""


def _duckdb_every(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """With the g flag, a pattern matching the empty text searched as PostgreSQL searches it.

    The form is pg_forms_system.duckdb_every_match. None (DuckDB's own,
    which is PostgreSQL's) for another flag, flags that are no literal, and a literal replacement
    that is the empty text on an empty match: RE2's search differs only in an empty match that
    ends where a non-empty match ended, and replacing it with nothing changes nothing."""
    if not isinstance(node, exp.RegexpReplace):
        return None
    said = node.args.get("modifiers")
    if said is None or _is_null(said):
        return None
    flags = said_text(said)
    if not (isinstance(flags, exp.Literal) and flags.is_string):
        return None
    if _EVERY not in flags.this or not set(flags.this) <= _DUCKDB_FLAGS:
        return None
    said_replacement = said_text(node.args["replacement"])
    if (
        isinstance(said_replacement, exp.Literal)
        and said_replacement.is_string
        and _empty_on_empty_match(said_replacement.this)
    ):
        return None
    _, no_case = _flags(said, dialect)
    pattern = said_text(node.expression)
    # Each operand evaluated once: the form reads each many times, a nested call's every level.
    return graft_once(
        replacement(pg_forms_system.duckdb_every_match(), "duckdb", "f($v, $p, $r)"),
        {
            "v": node.this,
            "p": _no_case(pattern) if no_case else pattern,
            "r": node.args["replacement"],
        },
        dialect,
    )


#: What a literal pattern on ClickHouse is answered within: text without the characters a locale
#: classes by the database's locale (are_re2.Re2.bound), each refused at run time by name.
_CH_LOCALE_BOUNDS = (
    Limitation(
        "A locale's class (\\w, \\W, [[:alpha:]] and the like) or a word constraint (\\y, \\Y, "
        "\\m, \\M) reads the ASCII characters as PostgreSQL does in every locale; on text "
        "beyond ASCII the call is refused when it runs (0A000), as PostgreSQL's locale decides.",
        Refusal("0A000", f"{are_re2.LOCALE_CLASS} has no form on clickhouse"),
    ),
    Limitation(
        "A space class (\\s, \\S, [[:space:]], [[:blank:]]) on text holding a space beyond ASCII "
        "is refused when it runs (0A000), as PostgreSQL's locale decides.",
        Refusal("0A000", f"{are_re2.LOCALE_SPACE} has no form on clickhouse"),
    ),
)


def _ch_longest_bound() -> Limitation:
    """The bound of PostgreSQL's matches found where RE2 chooses another (_ch_pg_matches)."""
    return Limitation(
        "Where RE2 would choose another match than PostgreSQL at the same start (alternatives, "
        "quantifiers of mixed greediness, a group repeated a varying number of times), and where "
        "the pattern can match the empty text (which RE2's search goes past), each match is "
        "PostgreSQL's: the longest at the leftmost start, or the shortest where the "
        "pattern's first quantifier is non-greedy, found by testing each length from that start. "
        f"That costs some n^2 regex calls on a text of n characters: on text of more than "
        f"{LONGEST_BOUND} characters the call raises 0A000 when it runs.",
        LONGEST_BEYOND,
    )


#: What RE2 cannot express of a literal pattern, refused by name (are_re2.NoForm).
_CH_NO_RE2 = (
    "A literal pattern is read as PostgreSQL reads it (each escape, class, constraint, director "
    "and embedded option, and the option letters of the flags). A back reference, lookahead and "
    "lookbehind, a basic or extended expression (b, e), a named collating element, \\m or \\M "
    "beside what may not be a word character, and \\S in a complemented bracket expression are "
    "refused by name: RE2 has no form of them."
)

#: DuckDB's every match (_duckdb_every).
_DUCKDB_EVERY = Limitation(
    "With the g flag, a pattern that matches the empty text is searched as PostgreSQL searches it "
    "where the text holds a match that is not empty: each empty match replaced, one at the end of "
    "a non-empty match among them, which RE2's search goes past. There a replacement holding \\0, "
    "which RE2 reads as the match and PostgreSQL copies as written, raises 0A000 when it runs.",
    Refusal("0A000", "regexp_replace does not read this value"),
)

_LIMITATIONS = {
    dialect: (
        Limitation(
            "A flag other than g, i, c and t, a flag that is no constant, and a first match whose "
            "pattern or replacement is no constant, whose replacement names the whole match "
            "(\\0) or whose pattern names a group by number are refused.",
            refusal(dialect),
        ),
    )
    for dialect in _FLAGS_READ_HERE
    if dialect != "clickhouse"
} | {
    "clickhouse": (
        Limitation(
            "A flag that is no constant, and a first match whose pattern or replacement is no "
            "constant, are refused; so is the empty pattern's replacement that is no literal or "
            "holds a backslash. " + _CH_NO_RE2,
            refusal("clickhouse"),
        ),
        Limitation(
            "With the g flag, a pattern that matches the empty text is searched as PostgreSQL "
            "searches it (each empty match replaced, then the search going on one character "
            "past it) where the pattern is a literal and the replacement a literal naming none "
            "of the pattern's groups; one holding a backslash (\\&, \\\\) is answered on text "
            f"of {LONGEST_BOUND} characters at most, and raises 0A000 beyond. A pattern that is "
            "no literal, and a replacement that is no literal or names one of the pattern's "
            "groups (PostgreSQL chooses a group's part of an empty match by the group's own "
            "preference), raise 0A000 when such a pattern runs.",
            Refusal(
                "0A000",
                "regexp_replace() of a pattern that matches the empty text has no form on "
                "clickhouse",
            ),
        ),
        _ch_longest_bound(),
        Limitation(
            "Where RE2 would choose another match than PostgreSQL, a replacement naming one of "
            "the pattern's groups (\\1 to \\9) is refused by name: PostgreSQL chooses each "
            "group's part of the match by the group's own preference.",
        ),
        *_CH_LOCALE_BOUNDS,
    ),
    "duckdb": (_DUCKDB_EVERY,),
}

REGEXP_REPLACE = Feature(
    "regexp_replace",
    FAMILY,
    "The first match replaced, or every one with the g flag; i and c set the case.",
    read=Side(
        rules=(
            # The flags are text: an integer fourth argument is the start, another row's. A call
            # the statement gives no flags is given none ('') before the grid reads it
            # (transpile._no_flags_said): one of three arguments a rewrite writes is every match.
            Rule(
                "regexp_replace($s, $p, $r, $f::text)",
                dict.fromkeys(_FLAGS_READ_HERE, Rewrite(flagged))
                | {"duckdb": Rewrite(_duckdb_every)},
            ),
        ),
        limitations=_LIMITATIONS,
    ),
)

# --- regexp_count, regexp_instr, regexp_substr, regexp_like, regexp_split_to_array on ClickHouse ---

_CH = "clickhouse"
#: The functions written here on ClickHouse, each by its PostgreSQL name.
_ON_CLICKHOUSE = (
    "regexp_count",
    "regexp_instr",
    "regexp_substr",
    "regexp_like",
    "regexp_split_to_array",
)


def _ch_refusal(function: str, why: str) -> Refusal:
    return Refusal("0A000", f"{function}() {why} has no form on clickhouse")


def _re2_pattern(function: str, pattern: exp.Expr, options: str) -> are_re2.Re2:
    """A literal pattern, read with the flags' option letters, as RE2 reads it as PostgreSQL does
    (ch_translated). A pattern that is no literal is refused by name."""
    written = said_text(pattern)
    if not (isinstance(written, exp.Literal) and written.is_string):
        raise Refused(_ch_refusal(function, "of a pattern that is no literal"))
    return ch_translated(function, written.this, options)


def _ch_flags(function: str, said: exp.Expr | None) -> str | None:
    """The option letters the flags say (are_re2); None for a NULL (a strict call answers NULL).
    The global flag is PostgreSQL's 22023 for these functions, and so is a letter that is no
    option; flags that are no literal are refused by name."""
    if said is None:
        return ""
    if _is_null(said):
        return None
    written = said_text(said)
    if not (isinstance(written, exp.Literal) and written.is_string):
        raise Refused(_ch_refusal(function, "of flags that are no literal"))
    for flag in written.this:
        if flag == _EVERY and function != "regexp_split_to_array":
            raise Refused(
                Refusal(
                    "22023",
                    f'{function}() does not support the "global" option',
                ),
                ruling=True,
            )
        if flag == _EVERY:
            raise Refused(_ch_refusal(function, f"of the flag {flag!r}"))
        if flag not in _CH_OPTION_LETTERS and flag != "b":
            raise Refused(
                Refusal("22023", f'invalid regular expression option: "{flag}"'), ruling=True
            )
    return written.this


def _invalid(parameter: str) -> str:
    return ch_fail("22023", f'invalid value for parameter "{parameter}"')


#: The text from the start (1 where no start is said).
_FROM = "substringUTF8($s, toInt64($b))"
#: The pattern matching the empty text: a count, a position or a split of it is not RE2's.
_EMPTY_MATCH = ch_fail("0A000", "a pattern that matches the empty text has no form on clickhouse")


def _with_checks(checks: Sequence[str], answer: str) -> str:
    """``answer`` where none of ``checks`` raises (each 0 where it does not)."""
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    return f"if({' + '.join(checks)} = 0, {answer}, NULL)"


@functools.cache
def _ch_form(
    function: str, leftmost: bool, shortest: bool, empty_pattern: bool, bound: str | None
) -> str:
    """The ClickHouse form of ``function``, its holes $s (the text), $b (the start), $n (the
    occurrence), $e (the end option) and $x (the subexpression), and the pattern's literals
    (_re2_literals), of a pattern RE2 may match otherwise than PostgreSQL (``leftmost``,
    ``shortest``: are_re2.Re2.leftmost, .shortest); ``empty_pattern`` when the statement's pattern
    is the empty text. Text within the pattern's bound (are_re2.Re2.bound, ``bound`` its message)
    raises 0A000."""
    form = _ch_form_unbounded(function, leftmost, shortest, empty_pattern)
    if bound is None:
        return form
    return _with_checks([_beyond_bound(bound, "$s")], form)


def _ch_form_longest(function: str, shortest: bool) -> str:
    """_ch_form of a pattern RE2 may match otherwise than PostgreSQL (are_re2.Re2.leftmost):
    PostgreSQL's matches found one by one (_ch_pg_matches), on text of LONGEST_BOUND characters at
    most. An empty match is one of them, as PostgreSQL finds it."""
    return _with_checks(*_ch_longest_parts(function, shortest))


@functools.cache
def _ch_longest_parts(
    function: str, shortest: bool, when: str | None = None
) -> tuple[tuple[str, ...], str]:
    """The checks and the answer of _ch_form_longest; ``when`` as _ch_with_pg_matches reads it."""
    start = _invalid("start").format(condition="toInt64($b) < 1")
    occurrence = _invalid("n").format(condition="toInt64($n) < 1")
    subexpression = _invalid("subexpr").format(condition="toInt64($x) < 0")
    nth = "_m[toInt64($n)]"
    if function == "regexp_count":
        checks: tuple[str, ...] = (start,)
        limit, answer = "_len + 2", "CAST(length(_m) AS Nullable(Int32))"
    elif function == "regexp_substr":
        checks = (start, occurrence, subexpression)
        # REQ-913: template -- a form of constant parts, one per shape; literals are holes
        found = f"substringUTF8(_t, tupleElement({nth}, 1) + 1, tupleElement({nth}, 2))"
        limit = "toInt64($n)"
        # REQ-913: template -- a form of constant parts, one per shape; literals are holes
        answer = f"CAST(if(length(_m) >= toInt64($n), {found}, NULL) AS Nullable(String))"
    else:  # regexp_instr
        end = _invalid("endoption").format(condition="toInt64($e) NOT IN (0, 1)")
        checks = (start, occurrence, end, subexpression)
        # REQ-913: template -- a form of constant parts, one per shape; literals are holes
        past = f"if(toInt64($e) = 1, tupleElement({nth}, 2), 0)"
        # REQ-913: template -- a form of constant parts, one per shape; literals are holes
        position = f"tupleElement({nth}, 1) + 1 + {past}"
        limit = "toInt64($n)"
        # REQ-913: template -- a form of constant parts, one per shape; literals are holes
        answer = f"CAST(if(length(_m) >= toInt64($n), {position}, 0) AS Nullable(Int32))"
    beyond, answered = _ch_with_pg_matches(shortest, limit, answer, when)
    return (*checks, beyond), answered


def _ch_form_unbounded(function: str, leftmost: bool, shortest: bool, empty_pattern: bool) -> str:
    """_ch_form, on any text. The pattern is $pp, it as a group $pw (_re2_literals)."""
    if leftmost and function != "regexp_like":
        return _ch_form_longest(function, shortest)
    # A pattern that can match the empty text anywhere: its word boundaries matching everywhere.
    empty = _EMPTY_MATCH.format(condition=_EMPTY_MATCHED)
    start = _invalid("start").format(condition="toInt64($b) < 1")
    if function == "regexp_like":
        return "CAST(match($s, $pp) AS Nullable(Bool))"
    if function == "regexp_count":
        # REQ-913: template -- a form of constant parts, one per shape; literals are holes
        return _ch_or_walked(
            function, shortest, f"CAST(countMatches({_FROM}, $pp) AS Nullable(Int32))"
        )
    if function == "regexp_split_to_array":
        null = ch_fail(
            "0A000",
            "regexp_split_to_array() of a NULL text that is no literal has no form on clickhouse",
        )
        pieces = "splitByRegexp($pp, ifNull($s, ''))"
        # REQ-913: template -- a form of constant parts, one per shape; literals are holes
        return f"if({null.format(condition='$s IS NULL')} + {empty} = 0, {pieces}, {pieces})"
    occurrence = _invalid("n").format(condition="toInt64($n) < 1")
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    matches = f"extractAll({_FROM}, $pw)"
    if function == "regexp_substr":
        subexpression = _invalid("subexpr").format(condition="toInt64($x) < 0")
        if empty_pattern:
            # PostgreSQL's empty pattern matches the empty text before each character from the
            # start and at the end: its nth match is '' where there are n such places. extractAll
            # skips an empty match, so the answer is written here.
            found = "if(toInt64($n) <= toInt64(lengthUTF8($s)) - toInt64($b) + 2, '', NULL)"
            return _with_checks(
                # REQ-913: template -- a form of constant parts, one per shape; literals are holes
                [start, occurrence, subexpression],
                f"CAST({found} AS Nullable(String))",
            )
        # REQ-913: template -- a form of constant parts, one per shape; literals are holes
        found = f"if(length({matches}) >= toInt64($n), {matches}[toInt64($n)], NULL)"
        # REQ-913: template -- a form of constant parts, one per shape; literals are holes
        return _ch_or_walked(function, shortest, f"CAST({found} AS Nullable(String))")
    # regexp_instr: the text before the nth match, in characters, past the start
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    pieces = f"splitByRegexp($pp, {_FROM})"
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    before = (
        f"arraySum(arrayMap(_p -> lengthUTF8(_p), arraySlice({pieces}, 1, toInt64($n)))) + "
        f"arraySum(arrayMap(_m -> lengthUTF8(_m), arraySlice({matches}, 1, toInt64($n) - 1)))"
    )
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    past = f"if(toInt64($e) = 1, lengthUTF8({matches}[toInt64($n)]), 0)"
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    position = f"if(length({matches}) >= toInt64($n), toInt64($b) + {before} + {past}, 0)"
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    return _ch_or_walked(function, shortest, f"CAST({position} AS Nullable(Int32))")


def _ch_or_walked(function: str, shortest: bool, answer: str) -> str:
    """``answer`` (RE2's matches) where the pattern cannot match the empty text; where it can
    (_EMPTY_MATCHED), PostgreSQL's matches found one by one (_ch_longest_parts), empty ones too,
    on text of LONGEST_BOUND characters at most. The checks of the arguments are the walk's."""
    checks, walked = _ch_longest_parts(function, shortest, _EMPTY_MATCHED)
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    return _with_checks(checks, f"if({_EMPTY_MATCHED}, {walked}, {answer})")


#: Each function's arguments by position past the text and the pattern, and what each is.
_SHAPES = {
    "regexp_count": ("b", "f"),
    "regexp_instr": ("b", "n", "e", "f", "x"),
    "regexp_substr": ("b", "n", "f", "x"),
    "regexp_like": ("f",),
    "regexp_split_to_array": ("f",),
}
_DEFAULTS = {"b": "1", "n": "1", "e": "0", "x": "0"}


def _ch_regexp(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """A regexp function of a literal pattern and literal flags on ClickHouse (_ch_form)."""
    if node.meta.get(ENGINE_PATTERN):
        return None  # a pattern in the engine's own flavour (transpile._regex_found)
    if isinstance(node, exp.RegexpILike):
        # ~*: regexp_like case-insensitive, the pattern's embedded options read after it.
        if not _is_literal_text(node.expression):
            return _ch_like_at_run_time(node.this, node.expression, "si")
        call = (frozenset({"regexp_like"}), [node.this, node.expression, exp.Literal.string("i")])
    else:
        call = trino.called(node)
    if call is None:
        return None
    names, args = call
    function = next((n for n in _ON_CLICKHOUSE if n in names), None)
    if function is None or not 2 <= len(args) <= 2 + len(_SHAPES[function]):
        return None
    said = dict(zip(_SHAPES[function], args[2:], strict=False))
    if function == "regexp_split_to_array" and node.find_ancestor(exp.Unnest) is not None:
        # The rows of its pieces (a server form's, oidvectortypes'): ClickHouse runs no UNNEST
        # WITH ORDINALITY of them, so the call is refused by name, as it was.
        raise Refused(_ch_refusal(function, "of pieces read as a set of rows"), ruling=True)
    if function == "regexp_like" and len(args) == 2 and not _is_literal_text(args[1]):
        if _is_null(args[1]):
            return exp.cast(exp.null(), exp.DataType.build("Nullable(Bool)", dialect=dialect))
        return _ch_like_at_run_time(args[0], args[1], "s")
    # regexp_count of a literal pattern takes the form of its start of 1: countMatches skips an
    # empty match (regexp_count('abc', '') is 4 on PostgreSQL, 0 on ClickHouse), so such a
    # pattern's matches are found as PostgreSQL finds them (_ch_or_walked), and a newline is an
    # ordinary character, as PostgreSQL reads it.
    if any(_is_null(a) for a in args[:2]) or any(_is_null(a) for a in said.values()):
        typed = {
            "regexp_like": "Nullable(Bool)",
            "regexp_substr": "Nullable(String)",
            "regexp_split_to_array": None,
        }.get(function, "Nullable(Int32)")
        if typed is None:
            return exp.null()  # strict; ClickHouse holds no NULL of an array
        return exp.cast(exp.null(), exp.DataType.build(typed, dialect=dialect))
    options = _ch_flags(function, said.get("f"))
    assert options is not None  # a NULL flag is a NULL argument
    subexpression = said.get("x")
    if subexpression is not None and _constant_integer(subexpression) != 0:
        raise Refused(_ch_refusal(function, "of a subexpression"))
    re2 = _re2_pattern(function, args[1], options)
    if function == "regexp_split_to_array":
        ch_leftmost(function, re2)
    bindings = {"s": args[0], **_re2_literals(re2)}
    for hole in ("b", "n", "e", "x"):
        bindings[hole] = said.get(hole) or exp.Literal.number(_DEFAULTS[hole])
    form = _ch_form(
        function,
        re2.leftmost is not None,
        re2.shortest,
        said_text(args[1]).this == "",
        None if re2.bound is None else re2.bound[1],
    )
    return _grafted(form, bindings)


def _ch_like_at_run_time(value: exp.Expr, pattern: exp.Expr, flags: str) -> exp.Expr:
    """Whether a pattern that is no literal matches, as RE2 reads it with PostgreSQL's options
    ``flags``, where its checks pass (ch_runtime_checks): whether there is a match is the same
    whichever match RE2 chooses."""
    matched = exp.cast(
        exp.Anonymous(this="match", expressions=[value, _dot_all(_safe(pattern), flags)]),
        exp.DataType.build("Nullable(Bool)", dialect="clickhouse"),
    )
    return _ch_checked(value, pattern, ch_runtime_checks("regexp_like", leftmost=False), matched)


def _is_literal_text(value: exp.Expr) -> bool:
    written = said_text(value)
    return isinstance(written, exp.Literal) and written.is_string


def _constant_integer(value: exp.Expr) -> int | None:
    node = value.unnest()
    while isinstance(node, exp.Cast):
        node = node.this.unnest()
    negative = False
    while isinstance(node, (exp.Neg, exp.Paren)):
        negative ^= isinstance(node, exp.Neg)
        node = node.this
    if isinstance(node, exp.Literal) and not node.is_string and node.is_int:
        return -int(node.this) if negative else int(node.this)
    return None


# --- substring(text FROM pattern), SIMILAR TO, regexp_replace's Nth match on ClickHouse -------------


def _literal_text(value: exp.Expr) -> str | None:
    """The text of a literal (cast to text or not); None for anything else."""
    written = said_text(value)
    if isinstance(written, exp.Literal) and written.is_string:
        return written.this
    return None


def _said_text_type(value: exp.Expr) -> bool:
    """Whether the statement says ``value`` is a text: a literal, or a cast to a text type."""
    node = value.unnest()
    if isinstance(node, exp.Literal):
        return node.is_string
    return isinstance(node, exp.Cast) and node.to.is_type("text", "varchar", "char")


def _null_of(type_name: str) -> exp.Expr:
    return exp.cast(exp.null(), exp.DataType.build(type_name, dialect=_CH))


def _sql_refusal(subject: str, why: str) -> Refusal:
    return Refusal("0A000", f"{subject} {why} has no form on clickhouse")


def _similar_are(subject: str, pattern: str, escape: str) -> str:
    """PostgreSQL's ARE of a SQL regular expression (are_re2.similar_to), its errors raised."""
    try:
        return are_re2.similar_to(pattern, escape)
    except are_re2.AreError as error:
        raise Refused(Refusal(error.sqlstate, error.message), ruling=True) from None
    except are_re2.NoForm as missing:
        raise Refused(_sql_refusal(subject, f"of {missing.why}"), ruling=True) from None


#: substring of a pattern: the first group where the pattern has one, else the match, as
#: ClickHouse's extract answers; NULL where nothing matches. $s the text, $p the pattern.
_SUBSTRING = "if(match($s, $p), extract($s, $p), NULL)"
#: The same where the first group may take no part in the match: PostgreSQL answers NULL there,
#: and ClickHouse's extract '' as of an empty group, so an empty answer raises 0A000.
_SUBSTRING_OPTIONAL = "substring() of a first group that may take no part in the match"


def _ch_substring_of(value: exp.Expr, re2: are_re2.Re2) -> exp.Expr:
    answer = _grafted(
        _ch_substring_form(re2.first_group_optional),
        {"s": value, "p": exp.Literal.string(re2.text)},
    )
    return _ch_bounded(value, re2, answer)


@functools.cache
def _ch_substring_form(first_group_optional: bool) -> str:
    """_ch_substring_of's form: _SUBSTRING, where the first group may take no part in the match
    raising 0A000 on an empty answer."""
    form = _SUBSTRING
    if first_group_optional:
        fail = ch_fail("0A000", f"{_SUBSTRING_OPTIONAL} has no form on clickhouse")
        condition = "match($s, $p) AND extract($s, $p) = ''"
        form = _with_checks([fail.format(condition=condition)], form)
    # REQ-913: template -- a form of constant parts, one per shape; literals are holes
    return f"CAST({form} AS Nullable(String))"


#: _ch_substring_longest's answer: the first of PostgreSQL's matches _m of the text _t.
_SUBSTRING_FIRST = (
    "CAST(if(length(_m) >= 1, "
    "substringUTF8(_t, tupleElement(_m[1], 1) + 1, tupleElement(_m[1], 2)), NULL) "
    "AS Nullable(String))"
)


def _ch_substring_longest(value: exp.Expr, re2: are_re2.Re2) -> exp.Expr:
    """substring of a pattern of no group that RE2 may match otherwise than PostgreSQL: its first
    match as PostgreSQL finds it (_ch_pg_matches)."""
    check, answer = _ch_with_pg_matches(re2.shortest, "1", _SUBSTRING_FIRST)
    form = _with_checks([check], answer)
    answered = _grafted(form, {"s": value, "b": exp.Literal.number(1), **_re2_literals(re2)})
    return _ch_bounded(value, re2, answered)


def _ch_substring(node: exp.Expr) -> exp.Expr | None:
    """substring(text FROM pattern) and substring(text FROM pattern FOR escape) on ClickHouse: a
    start or a length the statement does not say is a text is the substr row's."""
    pattern, escape = node.args.get("start"), node.args.get("length")
    if pattern is None or not _said_text_type(pattern):
        return None
    if escape is not None and not _said_text_type(escape):
        return None
    if _is_null(node.this) or _is_null(pattern) or (escape is not None and _is_null(escape)):
        return _null_of("Nullable(String)")
    written = _literal_text(pattern)
    if written is None:
        raise Refused(_ch_refusal("substring", "of a pattern that is no literal"), ruling=True)
    if escape is None:
        re2 = ch_translated("substring", written, "")
        if re2.leftmost is not None and re2.groups == 0:
            return _ch_substring_longest(node.this, re2)
        # A group's part of the match PostgreSQL chooses by each part's own preference.
        ch_leftmost("substring", re2)
        return _ch_substring_of(node.this, re2)
    said = _literal_text(escape)
    if said is None:
        raise Refused(_ch_refusal("substring", "of an escape that is no literal"), ruling=True)
    are = _similar_are("substring()", written, said)
    if said and f"{said}{are_re2.SEPARATOR}" in written:
        # Its three parts, the first matched as little as it can: RE2 reads no such preference.
        raise Refused(_ch_refusal("substring", "of escape-double-quote separators"), ruling=True)
    # Anchored at both ends, of no group: the text where all of it matches.
    re2 = ch_translated("substring", are, "")
    return _ch_substring_of(node.this, re2)


def _ch_similar(node: exp.Expr) -> exp.Expr | None:
    """text SIMILAR TO pattern [ESCAPE escape] on ClickHouse: whether the text matches the ARE
    PostgreSQL writes of the pattern (are_re2.similar_to)."""
    escape: exp.Expr | None = None
    if isinstance(node, exp.Escape) and isinstance(node.this, exp.SimilarTo):
        escape, node = node.expression, node.this
    if not isinstance(node, exp.SimilarTo):
        return None
    value, pattern = node.this, node.expression
    if any(_is_null(v) for v in (value, pattern, *([] if escape is None else [escape]))):
        return _null_of("Nullable(Bool)")
    written = _literal_text(pattern)
    if written is None:
        raise Refused(_sql_refusal("SIMILAR TO", "of a pattern that is no literal"), ruling=True)
    said = "\\" if escape is None else _literal_text(escape)
    if said is None:
        raise Refused(_sql_refusal("SIMILAR TO", "of an escape that is no literal"), ruling=True)
    are = _similar_are("SIMILAR TO", written, said)
    try:
        re2 = are_re2.translated(are)
    except are_re2.AreError as error:
        raise Refused(Refusal(error.sqlstate, error.message), ruling=True) from None
    except are_re2.NoForm as missing:
        raise Refused(_sql_refusal("SIMILAR TO", f"of {missing.why}"), ruling=True) from None
    matched = graft(
        replacement("CAST(match($s, $p) AS Nullable(Bool))", _CH, "f($s, $p)"),
        {"s": value, "p": exp.Literal.string(re2.text)},
    )
    return _ch_bounded(value, re2, matched)


#: Each engine's match of a text ($s) against the anchored RE2 pattern ($p) written here: DuckDB's
#: regexp_matches reads it as RE2; Trino's (and Presto's, Athena's) regexp_like and MySQL's
#: (case-sensitive by 'c' whatever the collation) read Java's and ICU's syntax, the same for it
#: once its POSIX classes are written as ranges (_JAVA_CLASSES).
_SIMILAR_FORMS = {
    "duckdb": "regexp_matches($s, $p)",
    "trino": "regexp_like($s, $p)",
    "presto": "regexp_like($s, $p)",
    "athena": "regexp_like($s, $p)",
    "mysql": "REGEXP_LIKE($s, $p, 'c')",
}
#: The dialects whose regular expressions read Java's or ICU's syntax.
_JAVA_SYNTAX = ("trino", "presto", "athena", "mysql")
#: The POSIX classes an anchored pattern holds outside its bound (are_re2._CLASSES), as the ranges
#: PostgreSQL reads: Java reads [[:digit:]] as a set of its letters, ICU as Unicode's digits.
_JAVA_CLASSES = {
    "[:digit:]": "0-9",
    "[:xdigit:]": "0-9A-Fa-f",
    "[:ascii:]": "\\x{0}-\\x{7F}",
}


def _engine_refusal(subject: str, why: str, dialect: str) -> Refusal:
    return Refusal("0A000", f"{subject} {why} has no form on {dialect}")


def _anchored_re2(pattern: str, escape: str, dialect: str) -> str:
    """The RE2 pattern of PostgreSQL's ARE of SIMILAR TO ``pattern`` (are_re2.similar_to), its
    anchors \\A and \\z: Java's and ICU's $ match before a final newline too, PostgreSQL's ^ and $
    of an ARE are its \\A and \\Z. A pattern PostgreSQL rejects raises its error; what has no
    exact form on ``dialect`` is refused by name."""
    try:
        are = are_re2.similar_to(pattern, escape)
        # similar_escape_internal's ^(?: ... )$, PostgreSQL's \A and \Z without the n option.
        re2 = are_re2.translated(f"\\A{are[1:-1]}\\Z")
    except are_re2.AreError as error:
        raise Refused(Refusal(error.sqlstate, error.message), ruling=True) from None
    except are_re2.NoForm as missing:
        raise Refused(
            _engine_refusal("SIMILAR TO", f"of {missing.why}", dialect), ruling=True
        ) from None
    if re2.bound is not None:
        raise Refused(_engine_refusal("SIMILAR TO", f"of {re2.bound[1]}", dialect), ruling=True)
    text = re2.text
    if dialect in _JAVA_SYNTAX:
        if "\\D" in text:
            # RE2's \D in a bracket is no ASCII digit; ICU's no Unicode digit.
            raise Refused(
                _engine_refusal("SIMILAR TO", "of a complemented class in a bracket", dialect),
                ruling=True,
            )
        for name, written in _JAVA_CLASSES.items():
            text = text.replace(name, written)
    return text


def _engine_similar(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """text SIMILAR TO pattern [ESCAPE escape] on DuckDB, Trino and MySQL: whether the text
    matches the ARE PostgreSQL writes of the pattern (are_re2.similar_to), anchored at both ends.
    The engine's own SIMILAR TO (DuckDB's) reads the pattern as a full regular expression."""
    escape: exp.Expr | None = None
    if isinstance(node, exp.Escape) and isinstance(node.this, exp.SimilarTo):
        escape, node = node.expression, node.this
    if not isinstance(node, exp.SimilarTo):
        return None
    value, pattern = node.this, node.expression
    if any(_is_null(v) for v in (value, pattern, *([] if escape is None else [escape]))):
        return exp.cast(exp.null(), exp.DataType.build("boolean"))
    written = _literal_text(pattern)
    if written is None:
        raise Refused(
            _engine_refusal("SIMILAR TO", "of a pattern that is no literal", dialect), ruling=True
        )
    said = "\\" if escape is None else _literal_text(escape)
    if said is None:
        raise Refused(
            _engine_refusal("SIMILAR TO", "of an escape that is no literal", dialect), ruling=True
        )
    text = _anchored_re2(written, said, dialect)
    return graft(
        replacement(_SIMILAR_FORMS[dialect], written_in(dialect), "f($s, $p)"),
        {"s": value, "p": exp.Literal.string(text)},
    )


def _no_similar(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """SIMILAR TO on Snowflake, refused by name: its regular expressions are POSIX ERE, which
    read none of the forms written here (non-capturing groups, \\A and \\z, \\x{...})."""
    similar = node.this if isinstance(node, exp.Escape) else node
    if isinstance(similar, exp.SimilarTo):
        raise Refused(Refusal("0A000", f"SIMILAR TO has no form on {dialect}"), ruling=True)
    return None


#: The catalog's functions of the match operators: ~ (regexeq), !~, ~* and !~*, of a text, a
#: name and a bpchar (its text).
_MATCH_FUNCTIONS = {
    f"{kind}{suffix}": (suffix.startswith("ic"), suffix.endswith("ne"), kind == "bpchar")
    for kind in ("text", "name", "bpchar")
    for suffix in ("regexeq", "regexne", "icregexeq", "icregexne")
}


def _ch_similar_escape(name: str, args: list[exp.Expr]) -> exp.Expr | None:
    """similar_to_escape(pattern [, escape]) and similar_escape(pattern, escape) of literals: the
    ARE PostgreSQL writes (are_re2.similar_to). similar_escape reads a NULL escape as the default;
    similar_to_escape is strict. A pattern or escape that is no literal is refused by name."""
    if _is_null(args[0]) or (name == "similar_to_escape" and any(_is_null(a) for a in args)):
        return _null_of("Nullable(String)")
    pattern = _literal_text(args[0])
    escape = "\\" if len(args) == 1 or _is_null(args[1]) else _literal_text(args[1])
    if pattern is None or escape is None:
        raise Refused(_ch_refusal(name, "of a pattern or escape that is no literal"), ruling=True)
    return exp.Literal.string(_similar_are(f"{name}()", pattern, escape))


def _ch_sql_patterns(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """substring of a pattern, and SIMILAR TO, on ClickHouse: its substring reads a position, and
    it has no SIMILAR TO. The catalog's functions of them (textregexsubstr, similar_to_escape,
    similar_escape) and of the match operators (textregexeq ...) are read as the call they name."""
    if isinstance(node, exp.Substring):
        return _ch_substring(node)
    if isinstance(node, (exp.SimilarTo, exp.Escape)):
        return _ch_similar(node)
    if not isinstance(node, exp.Anonymous):
        return None
    name, args = node.name.lower(), list(node.expressions)
    if name == "textregexsubstr" and len(args) == 2:  # noqa: PLR2004 -- text, pattern
        return _ch_substring(exp.Substring(this=args[0], start=args[1]))
    if name in ("similar_to_escape", "similar_escape") and len(args) in (1, 2):
        if name == "similar_escape" and len(args) == 1:
            return None
        return _ch_similar_escape(name, args)
    if name in _MATCH_FUNCTIONS and len(args) == 2:  # noqa: PLR2004 -- value, pattern
        no_case, negated, padded = _MATCH_FUNCTIONS[name]
        value = exp.cast(args[0], "text") if padded else args[0]
        kind = exp.RegexpILike if no_case else exp.RegexpLike
        matched = _ch_regexp(kind(this=value, expression=args[1]), dialect)
        if matched is None:
            return None
        return exp.Not(this=exp.Paren(this=matched)) if negated else matched
    return None


@functools.cache
def _ch_nth_form() -> exp.Expr:
    """regexp_replace's Nth match on ClickHouse, its parameters columns of their names."""
    from provisa.transpiler.function_macros import _thrown

    return template(pg_forms_system.CLICKHOUSE_REGEXP_REPLACE_NTH, _CH).transform(_thrown)


def _ch_nth(value, pattern, said, start, n) -> exp.Expr:
    """The Nth-match form with each parameter its argument."""
    from provisa.transpiler.function_macros import _argument

    values = dict(zip(pg_forms_system.REGEXP_PARAMS, (value, pattern, said, start, n), strict=True))

    def bound(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and not node.table and node.name in values:
            return _argument(values[node.name]).copy()
        return node

    return _ch_nth_form().copy().transform(bound)


def _ch_replace_nth(node: exp.Expr, dialect: str) -> exp.Expr | None:
    """regexp_replace(text, pattern, replacement, start [, n [, flags]]) on ClickHouse: the Nth
    match's form (pg_forms_system), of a literal pattern read as PostgreSQL reads it (are_re2) with
    the flags' option letters; n 1 where it is not said. A constant pattern that is no literal
    (lower('')) is read as RE2 reads it where its run-time checks pass (ch_runtime_checks); one
    that varies is refused by name before (pg_forms_enum, REQ-2167)."""
    if not isinstance(node, exp.RegexpReplace):
        return None
    value, pattern = node.this, said_text(node.expression)
    said, start = said_text(node.args["replacement"]), node.args["position"]
    n = node.args.get("occurrence") or exp.Literal.number(1)
    flags = node.args.get("modifiers")
    if _is_null(pattern) or (flags is not None and _is_null(flags)):
        return _null_of("Nullable(String)")
    _, options = _ch_replace_flags(flags)  # g beside N changes nothing, as in PostgreSQL
    if not (isinstance(pattern, exp.Literal) and pattern.is_string):
        if set(options) - {"c", "i", "t"}:
            raise Refused(
                _ch_refusal("regexp_replace", "of a pattern that is no literal"), ruling=True
            )
        safe = _safe(pattern)
        read = _no_case(safe) if [f for f in options if f in "ic"][-1:] == ["i"] else safe
        checks = ch_runtime_checks("regexp_replace", leftmost=True)
        return _ch_checked(value, pattern, checks, _ch_nth(value, _dot_all(read), said, start, n))
    re2 = ch_translated("regexp_replace", pattern.this, options)
    if re2.leftmost is not None:
        return _ch_replace_longest(value, re2, said, start, n)
    answer = _ch_nth(value, exp.Literal.string(re2.text), said, start, n)
    return _ch_bounded(value, re2, answer)


_NTH_PATTERNS = (
    "regexp_replace($s, $p, $r, $b::integer)",
    "regexp_replace($s, $p, $r, $b::integer, $n::integer)",
    "regexp_replace($s, $p, $r, $b::integer, $n::integer, $f::text)",
)

CH_NTH_REPLACE = Feature(
    "regexp_replace from a start",
    FAMILY,
    "regexp_replace from a start: its first match, or its Nth (0 every match), with flags or "
    "without.",
    read=Side(
        rules=tuple(Rule(p, ch_only(Rewrite(_ch_replace_nth))) for p in _NTH_PATTERNS),
        limitations={
            _CH: (
                Limitation(
                    "A literal pattern is read as PostgreSQL reads it, with the flags' option "
                    "letters (g beside n changes nothing, as in PostgreSQL). A constant pattern "
                    "that is no literal (lower('...')) is read as RE2 reads it, and raises 0A000 "
                    "when it runs where it holds what RE2 reads otherwise or matches otherwise; a "
                    "pattern that varies and flags that are no literal are refused by name. "
                    + _CH_NO_RE2
                    + " A constraint (\\A, \\y, \\Y, \\m, \\M), a replacement holding \\& or "
                    "\\\\, a start below 1 and a negative n raise 0A000 when the call runs: the Nth "
                    "match is replaced apart from the text around it. Where RE2 would choose "
                    "another match than PostgreSQL, the matches are PostgreSQL's (below), and a "
                    "replacement naming one of the pattern's groups is refused by name.",
                    Refusal("0A000", "regexp_replace does not read this value"),
                ),
                _ch_longest_bound(),
                *_CH_LOCALE_BOUNDS,
            )
        },
    ),
)


def _engine_similar_limitations(dialect: str) -> tuple[Limitation, ...]:
    """SIMILAR TO's limitations on ``dialect``, one of _SIMILAR_FORMS: what it refuses by name."""
    limitations = [
        Limitation(
            "SIMILAR TO matches the expression PostgreSQL writes of its pattern (% any text, _ "
            "any character), anchored at both ends. A pattern or an escape that is no literal is "
            "refused by name.",
            _engine_refusal("SIMILAR TO", "of a pattern that is no literal", dialect),
        ),
        Limitation(
            "A locale's class (\\w, \\s, [[:alpha:]] and the like) is refused by name: the "
            "engine reads the characters beyond ASCII otherwise than PostgreSQL's locale.",
            _engine_refusal("SIMILAR TO", f"of {are_re2.LOCALE_CLASS}", dialect),
        ),
    ]
    if dialect in _JAVA_SYNTAX:
        limitations.append(
            Limitation(
                "A complemented class in a bracket expression ([\\D]) is refused by name.",
                _engine_refusal("SIMILAR TO", "of a complemented class in a bracket", dialect),
            )
        )
    return tuple(limitations)


SQL_PATTERNS = Feature(
    "substring of a pattern, SIMILAR TO",
    FAMILY,
    "substring(text FROM pattern [FOR escape]) and text SIMILAR TO pattern [ESCAPE escape].",
    read=Side(
        rules=(
            Rule(
                None,
                {
                    _CH: Rewrite(
                        _ch_sql_patterns,
                        mentions=r"\bsimilar\b|\bsimilar_(?:to_)?escape\b|\bsubstring\b"
                        r"|\bsubstr\b|\btextregexsubstr\b|\b(?:text|name|bpchar)(?:ic)?regex(?:eq|ne)\b",
                        first=True,
                    )
                },
            ),
            Rule(
                None,
                {
                    **{
                        d: Rewrite(_engine_similar, mentions=r"\bsimilar\b", first=True)
                        for d in _SIMILAR_FORMS
                    },
                    "snowflake": Rewrite(_no_similar, mentions=r"\bsimilar\b", first=True),
                },
            ),
        ),
        limitations={
            **{d: _engine_similar_limitations(d) for d in _SIMILAR_FORMS},
            "snowflake": (
                Limitation(
                    "SIMILAR TO is refused by name: Snowflake's regular expressions are POSIX "
                    "ERE, which read no form of PostgreSQL's pattern written here.",
                    Refusal("0A000", "SIMILAR TO has no form on snowflake"),
                ),
            ),
            _CH: (
                Limitation(
                    "substring's pattern is read as PostgreSQL reads it (see the regular "
                    "expressions on ClickHouse); SIMILAR TO's is the expression PostgreSQL writes "
                    "of it (% any text, _ any character), anchored at both ends. A pattern or an "
                    "escape that is no literal is refused by name, and so is substring's of "
                    "escape-double-quote separators, whose first part PostgreSQL matches as little "
                    "as it can. Where substring's first group may take no part in the match and "
                    "the match leaves it empty, the call raises 0A000 when it runs. Where RE2 "
                    "would choose another match than PostgreSQL, a pattern of no group is "
                    "answered with PostgreSQL's match (below), and one of a group is refused by "
                    "name: PostgreSQL chooses the group's part by its own preference.",
                    Refusal("0A000", f"{_SUBSTRING_OPTIONAL} has no form on clickhouse"),
                ),
                _ch_longest_bound(),
                *_CH_LOCALE_BOUNDS,
            ),
        },
    ),
)


CH_REGEXPS = Feature(
    "regular expressions on ClickHouse",
    FAMILY,
    "regexp_count, regexp_instr, regexp_substr, regexp_like and regexp_split_to_array of a literal "
    "pattern and literal flags.",
    read=Side(
        rules=(
            Rule(
                None,
                {
                    _CH: Rewrite(
                        _ch_regexp,
                        mentions=r"\bregexp_(?:count|instr|substr|like|split_to_array)\b|~",
                    )
                },
            ),
        ),
        limitations={
            _CH: (
                Limitation(
                    "The pattern and the flags are literals, but for ~, ~* and a two-argument "
                    "regexp_like: a pattern of those that is no literal is read as RE2 reads it, "
                    "and the call raises 0A000 when it runs where the pattern holds what RE2 reads "
                    "otherwise or a locale's class meets text beyond ASCII. Any other function of "
                    "a pattern or flags that is no literal is refused by name. "
                    + _CH_NO_RE2
                    + " A subexpression other than 0 is refused by name; a pattern "
                    "that matches the empty text raises 0A000 where it splits, and a NULL text "
                    "that is no literal raises 0A000 in regexp_split_to_array "
                    "(ClickHouse holds no NULL of an array). Where RE2 would choose another match "
                    "than PostgreSQL, regexp_split_to_array is refused by name. regexp_count, "
                    "regexp_instr and regexp_substr find PostgreSQL's matches (below) where RE2 "
                    "would choose another or the pattern can match the empty text, empty ones "
                    "too.",
                ),
                _ch_longest_bound(),
                *_CH_LOCALE_BOUNDS,
            )
        },
    ),
)

#: The family's place in the grid (polyfill.GRID), which tries the rules of one function in
#: the order of their families.
ORDER = 80
FEATURES: tuple[Feature, ...] = (REGEXP_REPLACE, CH_REGEXPS, CH_NTH_REPLACE, SQL_PATTERNS)
