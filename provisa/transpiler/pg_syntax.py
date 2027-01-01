# Copyright (c) 2026 Kenneth Stott
# Canary: 7c1e4a92-5b3d-4f08-9e61-d2a8b0c5f317
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostgreSQL's spellings that sqlglot's own parser misreads, read by its parser (REQ-2167). Every
rewrite of a statement is made on the tree, never on its text, so what sqlglot cannot read is
taught to its parser here:

- ``bit varying [(n)]`` is a type, ``varbit``: sqlglot reads it as ``bit`` and an alias.
- ``oid[]``, ``regtype[]``, ``cstring[]`` and each other type sqlglot holds as an object
  identifier or a pseudo-type is an array type, PostgreSQL's own name of it (``_oid``): sqlglot
  reads the brackets as an empty subscript.
- ``overlaps(a, b, c, d)``, bare or pg_catalog's, is the call pg_proc names ``overlaps_timestamp``:
  sqlglot reads the bare one as a column and an alias. A PostgreSQL target writes it back as
  ``pg_catalog."overlaps"`` (``overlaps_restored``).
- ``convert(bytes, from, to)`` is PostgreSQL's call, not the CONVERT of a type or a charset.
- ``json_object('{...}')`` and ``json_object(ARRAY[...], ...)`` are PostgreSQL's calls of an
  array, not SQL's JSON_OBJECT of key and value pairs.
- a keyword after ``AS`` is a column label (``AS select``): sqlglot refuses the reserved ones; the
  label is read as a quoted identifier, so the statement writes back as PostgreSQL reads it.
- pgvector's ``a <#> b`` is its negative inner product: it tokenizes as ``<`` and ``#>``.
- ``interval '1 day 02:03'`` is the whole interval its text is (``'1 day 02:03'::interval``):
  sqlglot keeps its first amount and unit and drops the rest.
- to_date's and to_timestamp's template is read whole (``TEMPLATE``): sqlglot's own reading leaves
  a month's or a day's name (``Mon``, ``Month``, ``Dy``), ``HH`` and the meridiem as literal text.
- the collation after ``COLLATE`` is a collation's name (``COLLATE pg_catalog.default``,
  ``COLLATE pg_catalog."C"``): sqlglot reads a schema-qualified one as a column, which governance
  then refuses as naming no relation (REQ-2204, psql's ``\\dt`` pattern)."""

# Requirements: REQ-039, REQ-2167, REQ-423

from __future__ import annotations

from typing import Any

from sqlglot import exp
from sqlglot.dialects.postgres import Postgres
from sqlglot.time import format_time
from sqlglot.tokens import Token, TokenType
from sqlglot.trie import new_trie

from provisa.core.domain_policy import trusted_mark
from provisa.transpiler import interval_input
from provisa.transpiler.sqlglot_nodes import NegativeInnerProduct  # noqa: F401 -- REQ-2242

#: The routine pg_proc names for overlaps: what a call of it reads as (function_macros' form).
OVERLAPS = "overlaps_timestamp"
#: The array types sqlglot reads ``[]`` after as a subscript, and the name of each.
_ARRAYED = (exp.PseudoType, exp.ObjectIdentifier)


def _varbit(parser: Any) -> exp.DataType:
    """``varbit`` with the length ``bit varying`` gave, which follows it in parentheses."""
    sizes: list[exp.Expr] = []
    if parser._match(TokenType.L_PAREN):
        sizes = parser._parse_csv(lambda: exp.DataTypeParam(this=parser._parse_primary()))
        parser._match_r_paren()
    return exp.DataType(
        this=exp.DataType.Type.USERDEFINED, kind=exp.to_identifier("varbit"), expressions=sizes
    )


def types_read(parser: Any, this: exp.Expr | None) -> exp.Expr | None:
    """The type sqlglot's ``_parse_types`` read (``this``), as PostgreSQL reads it: ``bit varying``
    and an object identifier's or pseudo-type's array. Called by Provisa's parsers' override
    (provisa.transpiler.sqlglot_ext) after sqlglot's own reading."""
    if (
        isinstance(this, exp.DataType)
        and this.is_type(exp.DataType.Type.BIT)
        and not this.expressions
        and parser._curr is not None
        and parser._curr.token_type == TokenType.VAR
        and parser._curr.text.upper() == "VARYING"
    ):
        parser._advance()
        return _varbit(parser)
    if isinstance(this, _ARRAYED) and parser._match_pair(TokenType.L_BRACKET, TokenType.R_BRACKET):
        while parser._match_pair(TokenType.L_BRACKET, TokenType.R_BRACKET):
            pass
        return exp.DataType(
            this=exp.DataType.Type.USERDEFINED, kind=exp.to_identifier(f"_{this.name.lower()}")
        )
    return this


def collation_name(name: exp.Expr) -> exp.Expr:
    """A collation's name as the tree holds it: a quoted name its identifier, a bare one a
    variable, a schema-qualified one the dotted pair of them, never a column."""
    if isinstance(name, exp.Column):
        parts = [
            p if isinstance(p, exp.Identifier) and p.quoted else exp.var(p.name) for p in name.parts
        ]
        return exp.Dot.build(parts) if len(parts) > 1 else parts[0]
    return name


#: The meta key of an interval sqlglot read whose text PostgreSQL reads otherwise: the expression
#: PostgreSQL's reading is. Set by Provisa's parsers' ``_parse_interval_span``, which must return
#: sqlglot's Interval, and swapped in by their ``_parse_column_ops``, which sqlglot calls on the
#: interval it read next (``Parser._parse_type``) and which may return any expression.
INTERVAL_READ_AS = "provisa_interval_read_as"


def interval_read_as(text: str | None, span: exp.Expr | None) -> exp.Expr | None:
    """``interval 'text'`` is ``'text'::interval`` (REQ-2167): sqlglot keeps the first amount and
    its unit of the text and drops the rest ('1 day 02:03' is read as 1 day, '1 day ago' as
    1 day), and writes a unit word as it is ('3 mons' is no unit of an engine). The text is read
    here as PostgreSQL's interval input reads it (interval_input): one whole amount of a unit every
    engine reads alike stays sqlglot's INTERVAL 'n' UNIT; any other interval it reads is the cast
    of its fields' text, which each engine reads exactly; a text it does not read (ISO 8601, the
    SQL standard's) is the cast of the text, as the statement's ``::interval`` would be. A unit
    written after the text (``interval '1' day``) is read by sqlglot, as before: None, sqlglot's
    ``span`` stands."""
    if text is None or not isinstance(span, exp.Interval) or span.this is None:
        return None
    if span.args.get("unit") is not None and span.this.name == text:
        return None  # the unit is written after the text
    one = interval_input.one_amount(text)
    if one is not None:
        return exp.Interval(this=exp.Literal.string(one[0]), unit=exp.Var(this=one[1]))
    read = interval_input.interval_read(text)
    written = text if read is None else interval_input.canonical(*read)
    return exp.Cast(this=exp.Literal.string(written), to=exp.DataType.build("interval"))


def intervals_read(this: exp.Expr | None) -> exp.Expr | None:
    """``this`` (what ``_parse_interval`` read: an interval, or a sum of intervals) with each
    interval :data:`INTERVAL_READ_AS` marks replaced by PostgreSQL's reading of it."""
    if isinstance(this, exp.Interval):
        return this.meta.get(INTERVAL_READ_AS, this)
    if isinstance(this, exp.Add) and isinstance(this.this, (exp.Interval, exp.Add)):
        this.set("this", intervals_read(this.this))
        this.set("expression", intervals_read(this.expression))
    return this


def _overlaps(args: list[exp.Expr]) -> exp.Anonymous:
    return exp.Anonymous(this=OVERLAPS, expressions=args)


def _qualified(name: str, call: exp.Anonymous) -> exp.Expr | None:
    """pg_catalog's ``call``, as its bare call reads."""
    if name == "overlaps":
        return _overlaps(call.expressions)
    return None


def column_ops_read(this: exp.Expr | None) -> exp.Expr | None:
    """What sqlglot's ``_parse_column_ops`` read (``this``), with pg_catalog's qualified call read
    as its bare call reads."""
    if (
        isinstance(this, exp.Dot)
        and isinstance(this.expression, exp.Anonymous)
        and isinstance(this.this, (exp.Column, exp.Identifier, exp.Var))
        and this.this.name.lower() == "pg_catalog"
    ):
        return _qualified(this.expression.name.lower(), this.expression) or this
    return this


def of_array(current: Token | None, following: Token | None) -> bool:
    """Whether json_object's arguments, beginning ``current`` then ``following``, are of an array
    (``'{...}'``, ``ARRAY[...]``): the call is PostgreSQL's, read as a plain call."""
    return current is not None and (
        (current.token_type == TokenType.STRING and current.text.startswith("{"))
        or (
            current.token_type == TokenType.ARRAY
            and following is not None
            and following.token_type == TokenType.L_BRACKET
        )
    )


def _of_cast_to_array(tokens: list[Token], index: int) -> bool:  # REQ-913
    """Whether json_object's first argument is a cast to an array type (``NULL::text[]`` or
    ``CAST(NULL AS TEXT[])``): a scan of the upcoming tokens finds ``L_BRACKET R_BRACKET`` at
    depth 0 after a ``DCOLON`` (the ``::`` cast operator), or inside the first argument's parentheses
    — indicating the argument's type ends with ``[]``."""
    depth = 0
    saw_dcolon = False
    for i in range(index, len(tokens)):
        tt = tokens[i].token_type
        if tt == TokenType.L_PAREN:
            depth += 1
        elif tt == TokenType.R_PAREN:
            if depth == 0:
                break  # end of json_object's argument list
            depth -= 1
        elif tt == TokenType.COMMA and depth == 0:
            break  # multi-arg: stop after checking for the first arg's array type
        elif tt == TokenType.COLON and depth == 0:
            break  # ':' is a key/value separator in JSON_OBJECT('key': value) syntax; the
            # first argument is a string key, not an array cast.
        elif tt == TokenType.DCOLON and depth == 0:
            saw_dcolon = True
        elif tt == TokenType.L_BRACKET:
            nxt = tokens[i + 1].token_type if i + 1 < len(tokens) else None
            if nxt != TokenType.R_BRACKET:
                continue
            if depth == 0 and saw_dcolon:
                # ``NULL::text[]``: :: at depth 0 followed by type name then [].
                return True
            if depth == 1:
                # ``CAST(NULL AS TEXT[])``: the [] is at depth 1 (directly inside the CAST
                # parentheses); the next token after ] is ) closing the CAST.  depth > 1 means
                # the [] is nested inside another call (e.g. ARRAY_CAT(CAST(ARRAY[a,b] AS
                # JSON[]), ...)) and must not trigger.
                after = tokens[i + 2].token_type if i + 2 < len(tokens) else None
                if after == TokenType.R_PAREN:
                    return True
    return False


def _pg_json_object(self: Any) -> exp.Expr:
    """json_object of an array (``'{...}'``, ``ARRAY[...]``, or a cast to an array type such as
    ``NULL::text[]`` or ``CAST(NULL AS TEXT[])``): PostgreSQL's call; any other as sqlglot reads
    SQL's."""
    if of_array(self._curr, self._next) or _of_cast_to_array(self._tokens, self._index):
        return exp.Anonymous(
            this="json_object", expressions=self._parse_csv(self._parse_assignment)
        )
    return _JSON_OBJECT(self)


def inner_product_after(parser: Any) -> bool:
    """``a <#> b``, which tokenizes as ``<`` then ``#>``: sqlglot refused it. Whether the parser is
    at the operator, consumed when it is. Provisa's PostgreSQL parsers' ``_parse_bitwise``
    (provisa.transpiler.sqlglot_ext) loops on it in its own frame."""
    current, following = parser._curr, parser._next
    if (
        current is None
        or following is None
        or current.token_type != TokenType.LT
        or following.token_type != TokenType.HASH_ARROW
        or current.end + 1 != following.start
    ):
        return False
    parser._advance(2)
    return True


def keyword_label(parser: Any, this: exp.Expr | None) -> exp.Expr | None:
    """``expr AS <keyword>``: PostgreSQL takes any keyword as a label after AS. A word token
    sqlglot does not take as an identifier becomes one, quoted and folded to lower case as
    PostgreSQL folds it. None when the parser is at no such label: sqlglot's ``_parse_alias``
    reads what follows."""
    current, following = parser._curr, parser._next
    if (
        this is not None
        and current is not None
        and current.token_type == TokenType.ALIAS
        and following is not None
        and following.text.isalpha()
        and following.token_type not in parser.ID_VAR_TOKENS
        and following.token_type != TokenType.STRING
    ):
        parser._advance(2)
        label = exp.to_identifier(following.text.lower(), quoted=True)
        return parser.expression(exp.Alias(this=this, alias=label))
    return None


#: PostgreSQL's template patterns, as to_date and to_timestamp read them, by the strptime
#: specifier of each (formatting.c's keywords): sqlglot's own, with the names, HH and the meridiem
#: it lacks, and its day names for parsing (its lower-case ones are to_char's).
TEMPLATE: dict[str, str] = {
    **Postgres.TIME_MAPPING,
    **{name: "%b" for name in ("Mon", "MON", "mon")},
    **{name: "%B" for name in ("Month", "MONTH", "month")},
    **{name: "%a" for name in ("Dy", "DY", "dy")},
    **{name: "%A" for name in ("Day", "DAY", "day")},
    **{name: "%I" for name in ("HH", "hh", "hh12")},
    "hh24": "%H",
    "us": "%f",
    **{name: "%p" for name in ("AM", "PM", "am", "pm")},
}
_TEMPLATE_TRIE = new_trie(TEMPLATE)


def template(written: str) -> str:
    """PostgreSQL's template ``written``, as the strptime format of it."""
    return format_time(written, TEMPLATE, _TEMPLATE_TRIE) or written


def _formatted(kind: type[exp.StrToDate] | type[exp.StrToTime]) -> Any:
    def build(args: list[exp.Expr]) -> exp.Expr:
        value, format_ = args[0], args[1] if len(args) > 1 else None
        if isinstance(format_, exp.Literal) and format_.is_string:
            format_ = exp.Literal.string(template(format_.this))
        return kind(this=value, format=format_)

    return build


_TO_TIMESTAMP = Postgres.Parser.FUNCTIONS["TO_TIMESTAMP"]


def _to_timestamp(args: list[exp.Expr], dialect: Any) -> exp.Expr:
    """to_timestamp: of one argument, the epoch's; of two, a text read by its template."""
    if len(args) == 1:
        return _TO_TIMESTAMP(args, dialect)
    return _formatted(exp.StrToTime)(args)


_TO_CHAR = Postgres.Parser.FUNCTIONS["TO_CHAR"]
#: The key of a to_char call's meta that holds its template as the statement wrote it.
TO_CHAR_TEMPLATE = "pg_template"


#: The key of the strftime text sqlglot wrote of that template, as it read it.
_TO_CHAR_STRFTIME = "pg_template_strftime"


def _to_char(args: list[exp.Expr], dialect: Any) -> exp.Expr:
    """to_char as sqlglot reads it, its template as the statement wrote it kept in the call's meta:
    sqlglot's strftime text of it no longer tells PostgreSQL's YYYY from a literal %Y."""
    call = _TO_CHAR(args, dialect)
    written = args[1] if len(args) > 1 else None
    strftime = call.args.get("format")
    if isinstance(written, exp.Literal) and written.is_string and isinstance(strftime, exp.Literal):
        call.meta[TO_CHAR_TEMPLATE] = written.this
        call.meta[_TO_CHAR_STRFTIME] = strftime.this
    return call


#: The key of a call's meta that holds the name the statement calls it by, which PostgreSQL names
#: its column by, where sqlglot reads calls of several names as one node.
CALLED_AS = trusted_mark("pg_called_as")  # REQ-039: keyed, as every mark read outside here is

#: The names of such calls, and the node sqlglot reads each as.
CALLED: dict[str, type[exp.Func]] = {
    "now": exp.CurrentTimestamp,
    "var_samp": exp.Variance,
    "variance": exp.Variance,
    "char_length": exp.Length,
    "character_length": exp.Length,
}


class _CalledAs:
    """What a function's entry in sqlglot's table is bound to, in the place of its node's class:
    each call it builds holds the name it is called by. sqlglot reads the entry two ways:
    ``exp.func`` builds a call of no arguments by what ``from_arg_list`` is bound to."""

    def __init__(self, name: str, node: type[exp.Func]) -> None:
        self._name = name
        self._node = node

    def _told(self, call: exp.Func) -> exp.Func:
        call.meta[CALLED_AS] = self._name
        return call

    def __call__(self, **args: Any) -> exp.Func:
        return self._told(self._node(**args))

    def from_arg_list(self, args: list[exp.Expr]) -> exp.Func:
        return self._told(self._node.from_arg_list(args))


_TIME_TO_STR_SQL = Postgres.Generator.TRANSFORMS[exp.TimeToStr]


def _to_char_sql(self: Any, expression: exp.TimeToStr) -> str:
    """to_char written back in PostgreSQL's SQL with the template the statement wrote, where its
    strftime text is still the one sqlglot read: sqlglot's own writes that text back as a template,
    in which a literal %Y is YYYY and SSSS is SS twice."""
    strftime = expression.args.get("format")
    template = expression.meta.get(TO_CHAR_TEMPLATE)
    if (
        template is None
        or not isinstance(strftime, exp.Literal)
        or strftime.this != expression.meta.get(_TO_CHAR_STRFTIME)
    ):
        return _TIME_TO_STR_SQL(self, expression)
    return self.func("TO_CHAR", expression.this, exp.Literal.string(template))


_JSON_OBJECT = Postgres.Parser.FUNCTION_PARSERS["JSON_OBJECT"]

# REQ-2242: the readings above that replace a parser method are Provisa's parsers' overrides
# (provisa.transpiler.sqlglot_ext), as is the call reading of overlaps(...) and describe(...)
# (FUNC_TOKENS there). The function tables below are sqlglot's shared tables, which those parsers
# read as sqlglot's own do.
Postgres.Parser.FUNCTIONS["OVERLAPS"] = _overlaps
Postgres.Parser.FUNCTIONS["TO_DATE"] = _formatted(exp.StrToDate)
Postgres.Parser.FUNCTIONS["TO_TIMESTAMP"] = _to_timestamp
Postgres.Parser.FUNCTIONS["TO_CHAR"] = _to_char
for _name, _node in CALLED.items():
    Postgres.Parser.FUNCTIONS[_name.upper()] = _CalledAs(_name, _node).from_arg_list
Postgres.Parser.FUNCTION_PARSERS.pop("CONVERT", None)
Postgres.Parser.FUNCTIONS["CONVERT"] = lambda args: exp.Anonymous(this="convert", expressions=args)
Postgres.Parser.FUNCTION_PARSERS["JSON_OBJECT"] = _pg_json_object
Postgres.Generator.TRANSFORMS[NegativeInnerProduct] = lambda self, e: self.binary(e, "<#>")
Postgres.Generator.TRANSFORMS[exp.TimeToStr] = _to_char_sql


def quoted_call_sql(generator: Any, expression: exp.Anonymous) -> str | None:
    """A call by a quoted name keeps the name's case: PostgreSQL resolves a quoted name as written,
    so ``pg_catalog."json_to_record"`` in FROM is not ``"JSON_TO_RECORD"``. None for any other
    call, which is written as sqlglot writes it (Provisa's generators' ``anonymous_sql``,
    provisa.transpiler.dialects)."""
    name = expression.this
    if isinstance(name, exp.Identifier) and name.quoted:
        return generator.func(
            generator.sql(expression, "this"), *expression.expressions, normalize=False
        )
    return None


def overlaps_restored(tree: exp.Expr) -> exp.Expr:
    """``tree`` with each call of overlaps PostgreSQL's own, ``pg_catalog."overlaps"``: it has no
    function of the routine's name. ``tree`` is the caller's to change (``transpile._lowered``'s)
    and is changed in place; a statement that calls none is returned as it is, uncopied
    (REQ-2403)."""
    if not any(call.name.lower() == OVERLAPS for call in tree.find_all(exp.Anonymous)):
        return tree

    def restored(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Anonymous) and node.name.lower() == OVERLAPS:
            called = exp.Anonymous(
                this=exp.to_identifier("overlaps", quoted=True), expressions=node.expressions
            )
            return exp.Dot(this=exp.to_identifier("pg_catalog"), expression=called)
        return node

    return tree.transform(restored, copy=False)
