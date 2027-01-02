# Copyright (c) 2026 Kenneth Stott
# Canary: 528d2b93-fbb6-4e85-b921-022fac4fb4cb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A pyparsing grammar that parses a Cypher expression string into a ``CypherExpr`` AST (REQ-913).

This replaces the regex text-rewrite pipeline in the translator: expressions are parsed once into an
AST, which a visitor then lowers node-to-node into ``sqlglot.exp`` — no SQL text is ever string-edited.
pyparsing is already a project dependency; ``infix_notation`` gives correct operator precedence and
associativity for free (operators listed tightest-binding first).
"""

from __future__ import annotations

import copy
import functools
import re
import sys
from typing import Any, cast

import pyparsing as pp

from provisa.gql.expr_ast import (
    Binary,
    Case,
    CypherExpr,
    FunctionCall,
    Index,
    IsNull,
    LabelPredicate,
    ListComprehension,
    ListLiteral,
    Literal,
    MapLiteral,
    MapProjection,
    Paren,
    Parameter,
    PatternComprehension,
    Property,
    Quantifier,
    Reduce,
    Slice,
    SubqueryExpr,
    Unary,
    Variable,
    walk,
)

# Each level of a nested literal is tried by every operator-precedence alternative, so a parse
# reaches the same position again through each one; pyparsing's default 128 entries forget it
# before then, and a parse grows faster than the nesting (a 40-deep literal took 200 000 tries,
# 13 times those of 15 000 a cache holding it needs). 16 384 entries hold the openCypher TCK's 40-deep literal whole (15 000), so the
# parse grows with the text; the cache is emptied after each parse (_parse_cached), so it holds
# one parse's entries at most. Unbounded, a 5 000-item list of maps held 4 GB.
_PACKRAT_CACHE_SIZE = 16384
# force: pyiceberg and matplotlib enable packrat at 128 entries as they are imported, and a later
# enable_packrat without force keeps whichever size came first. The cache is one per process.
pp.ParserElement.enable_packrat(_PACKRAT_CACHE_SIZE, force=True)


# The grammar descends about 170 Python frames per level of nesting (its operator precedence
# levels), so the default limit of 1000 refuses a literal nested six deep ([[[[[[1]]]]]]). The
# frames are Python's own, not the C stack's (Python 3.12), so the limit is raised to read the
# openCypher TCK's 40-deep literals.
_RECURSION_LIMIT = 20000
if sys.getrecursionlimit() < _RECURSION_LIMIT:
    sys.setrecursionlimit(_RECURSION_LIMIT)


class CypherExprParseError(Exception):
    """Raised when an expression fragment cannot be parsed into a CypherExpr."""


def _val(x: Any) -> Any:
    """Unwrap a single-element ``ParseResults`` to the element (pyparsing wraps named results)."""
    if isinstance(x, pp.ParseResults):
        return x[0] if len(x) == 1 else x
    return x


def _e(x: Any) -> CypherExpr:
    """Typed boundary: an unwrapped pyparsing token that is known to be a CypherExpr node."""
    return cast(CypherExpr, _val(x))


def _bracketed(inner: CypherExpr) -> CypherExpr:
    """``(inner)``: a variable in brackets is that variable, so (n).k is n.k; no precedence is lost."""
    return inner if isinstance(inner, Variable) else Paren(inner=inner)


def _opt_e(x: Any) -> CypherExpr | None:
    v = _val(x)
    return cast("CypherExpr | None", v) if v is not None else None


# --- lexical atoms -------------------------------------------------------- #

_LPAR, _RPAR = pp.Suppress("("), pp.Suppress(")")
_LBRK, _RBRK = pp.Suppress("["), pp.Suppress("]")
_LBRC, _RBRC = pp.Suppress("{"), pp.Suppress("}")

# Keywords that may not be read as identifiers/function names.
_KW = pp.MatchFirst(
    pp.CaselessKeyword(w)
    for w in (
        "AND",
        "OR",
        "XOR",
        "NOT",
        "IN",
        "IS",
        "NULL",
        "TRUE",
        "FALSE",
        "STARTS",
        "ENDS",
        "CONTAINS",
        "WITH",
        "CASE",
        "WHEN",
        "THEN",
        "ELSE",
        "END",
        "DISTINCT",
        "WHERE",
        # EXISTS / COUNT / COLLECT are deliberately absent: Cypher does not reserve them, so they
        # are ordinary identifiers except when a "{" follows (the subquery-expression form, which
        # the `subq` rule matches ahead of the variable rule). Reserving them broke `COUNT(*) AS
        # count` — every later reference to that column failed with "Expected '{'".
    )
)

_ident = ~_KW + pp.Word(pp.alphas + "_", pp.alphanums + "_")
_ident_any = pp.Word(pp.alphas + "_", pp.alphanums + "_")  # allows keyword-like fn names


def _mk_number(t: pp.ParseResults) -> Literal:
    s = str(t[0])
    if s[:2] in ("0x", "0X"):
        return Literal(int(s, 16), "number")
    if s[:2] == "0o":
        return Literal(int(s[2:], 8), "number")
    return Literal(float(s) if any(c in s for c in ".eE") else int(s), "number")


# Hexadecimal, octal and decimal numbers, as the statement tokenizer reads them (cypher/parser.py).
_number = pp.Regex(
    r"0[xX][0-9A-Fa-f]+|0o[0-7]+|(?:\d+\.\d+|\.\d+|\d+)(?:[eE][-+]?\d+)?"
).set_parse_action(_mk_number)
#: A Cypher string's escapes: \\\\ \\' \\" \\b \\f \\n \\r \\t, \\uXXXX and \\UXXXXXXXX.
_ESCAPE = re.compile(r"\\(u[0-9A-Fa-f]{4}|U[0-9A-Fa-f]{8}|.)", re.DOTALL)
_ESCAPED = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


def _unescaped(text: str) -> str:
    """A string literal's text between its quotes, its escapes read as Cypher reads them."""

    def one(m: re.Match[str]) -> str:
        code = m.group(1)
        if code[0] in "uU" and len(code) > 1:
            return chr(int(code[1:], 16))
        return _ESCAPED.get(code, code)

    return _ESCAPE.sub(one, text)


_sstring = pp.QuotedString("'", esc_char="\\", unquote_results=False).set_parse_action(
    lambda t: _unescaped(str(t[0])[1:-1])
)
_dstring = pp.QuotedString('"', esc_char="\\", unquote_results=False).set_parse_action(
    lambda t: _unescaped(str(t[0])[1:-1])
)
_quoted_name = pp.QuotedString("`", esc_quote="``")
_string = (_sstring | _dstring).set_parse_action(lambda t: Literal(t[0], "string"))
_true = pp.CaselessKeyword("TRUE").set_parse_action(lambda: Literal(True, "boolean"))
_false = pp.CaselessKeyword("FALSE").set_parse_action(lambda: Literal(False, "boolean"))
_null = pp.CaselessKeyword("NULL").set_parse_action(lambda: Literal(None, "null"))
_param = pp.Combine(
    # A parameter's name may be a number ($0, $1) as well as a name.
    pp.Suppress("$") + pp.Word(pp.alphanums + "_")
).set_parse_action(lambda t: Parameter(str(t[0])))
_variable = _ident.copy().set_parse_action(lambda t: Variable(str(t[0])))

#: One scalar literal of a list: a number (a minus before it), a string, true, false or null; each
#: written as the grammar's own atoms read it (_number, _sstring, _dstring, _true, _false, _null).
_SCALAR = (
    r"""(?:-\s*)?(?:0[xX][0-9A-Fa-f]+|0o[0-7]+|(?:\d+\.\d+|\.\d+|\d+)(?:[eE][-+]?\d+)?)(?![\w.])"""
    r"""|'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*"|(?i:true|false|null)\b"""
)
_SCALAR_LIST = rf"\[\s*(?:(?:{_SCALAR})(?:\s*,\s*(?:{_SCALAR}))*\s*)?\]"
_SCALAR_ITEM = re.compile(_SCALAR, re.DOTALL)


def _scalar(text: str) -> CypherExpr:
    """The tree of one scalar of :data:`_SCALAR`, as the grammar's atoms make it."""
    first = text[0]
    if first == "-":
        return Unary(op="-", operand=_scalar(text[1:].lstrip()))
    if first in "'\"":
        return Literal(_unescaped(text[1:-1]), "string")
    word = text.lower()
    if word in ("true", "false"):
        return Literal(word == "true", "boolean")
    if word == "null":
        return Literal(None, "null")
    return _mk_number(cast(pp.ParseResults, [text]))


def _scalar_list(text: str) -> ListLiteral:
    return ListLiteral([_scalar(m.group()) for m in _SCALAR_ITEM.finditer(text, 1, len(text) - 1)])


def _build_grammar() -> pp.ParserElement:
    expr = pp.Forward()

    # -- primary atoms ----------------------------------------------------- #

    # function call: name( [DISTINCT] (args | *) )
    _star = pp.Literal("*")
    arg_list = pp.Optional(pp.DelimitedList(expr))
    # A namespaced name (apoc.text.join) is one name: a function's Cypher command binding.
    func_name = pp.Combine(_ident_any + pp.ZeroOrMore("." + _ident_any), adjacent=False)
    func_call = (
        func_name("name")
        + _LPAR
        + pp.Group(pp.Optional(pp.CaselessKeyword("DISTINCT"))("distinct") + (_star | arg_list))(
            "body"
        )
        + _RPAR
    )

    def _mk_func(t):
        body = list(t["body"])
        distinct = bool(body and str(body[0]).upper() == "DISTINCT")
        if distinct:
            body = body[1:]
        star = len(body) == 1 and body[0] == "*"
        args = [] if star else list(body)
        return FunctionCall(name=t["name"], args=args, distinct=distinct, star=star)

    func_call.set_parse_action(_mk_func)

    # quantifier: all/any/none/single( var IN source [WHERE predicate] )
    quant = (
        (
            pp.CaselessKeyword("ALL")
            | pp.CaselessKeyword("ANY")
            | pp.CaselessKeyword("NONE")
            | pp.CaselessKeyword("SINGLE")
        )("kind")
        + _LPAR
        + _ident("var")
        + pp.CaselessKeyword("IN").suppress()
        + expr("source")
        + pp.Optional(pp.CaselessKeyword("WHERE").suppress() + expr("pred"))
        + _RPAR
    )

    def _mk_quant(t):
        return Quantifier(
            kind=str(t["kind"]).upper(),
            var=str(_val(t["var"])),
            source=_e(t["source"]),
            predicate=_opt_e(t.get("pred")),
        )

    quant.set_parse_action(_mk_quant)

    # reduce( acc = init, var IN source | step )
    reduce_expr = (
        pp.CaselessKeyword("REDUCE").suppress()
        + _LPAR
        + _ident("acc")
        + pp.Suppress("=")
        + expr("init")
        + pp.Suppress(",")
        + _ident("var")
        + pp.CaselessKeyword("IN").suppress()
        + expr("source")
        + pp.Suppress("|")
        + expr("step")
        + _RPAR
    )

    def _mk_reduce(t):
        return Reduce(
            accumulator=str(_val(t["acc"])),
            init=_e(t["init"]),
            var=str(_val(t["var"])),
            source=_e(t["source"]),
            step=_e(t["step"]),
        )

    reduce_expr.set_parse_action(_mk_reduce)

    # CASE [subject] (WHEN cond THEN result)+ [ELSE default] END
    when = pp.Group(
        pp.CaselessKeyword("WHEN").suppress() + expr + pp.CaselessKeyword("THEN").suppress() + expr
    )
    case_expr = (
        pp.CaselessKeyword("CASE").suppress()
        + pp.Optional(~pp.CaselessKeyword("WHEN") + expr)("subject")
        + pp.Group(pp.OneOrMore(when))("whens")
        + pp.Optional(pp.CaselessKeyword("ELSE").suppress() + expr)("default")
        + pp.CaselessKeyword("END").suppress()
    )

    def _mk_case(t):
        whens = [(w[0], w[1]) for w in t["whens"]]
        return Case(subject=_val(t.get("subject")), whens=whens, default=_val(t.get("default")))

    case_expr.set_parse_action(_mk_case)

    # subquery expression: EXISTS/COUNT/COLLECT { ...balanced... }
    subq_body = pp.original_text_for(pp.nested_expr("{", "}"))
    subq = (
        (
            pp.CaselessKeyword("EXISTS")
            | pp.CaselessKeyword("COUNT")
            | pp.CaselessKeyword("COLLECT")
        )("kind")
        + pp.FollowedBy("{")
        + subq_body("body")
    )

    def _mk_subq(t):
        raw = t["body"].strip()
        inner = raw[1:-1].strip() if raw.startswith("{") else raw  # drop the outer braces
        kind = t["kind"].upper()
        return SubqueryExpr(kind=kind, body=cast(Any, _BodyText(inner)))

    subq.set_parse_action(_mk_subq)

    # list comprehension: [ var IN source [WHERE pred] [| projection] ]
    list_comp = (
        _LBRK
        + _ident("var")
        + pp.CaselessKeyword("IN").suppress()
        + expr("source")
        + pp.Optional(pp.CaselessKeyword("WHERE").suppress() + expr("pred"))
        + pp.Optional(pp.Suppress("|") + expr("proj"))
        + _RBRK
    )

    def _mk_list_comp(t):
        return ListComprehension(
            var=str(_val(t["var"])),
            source=_val(t["source"]),
            predicate=_val(t.get("pred")),
            projection=_val(t.get("proj")),
        )

    list_comp.set_parse_action(_mk_list_comp)

    # pattern comprehension: [ <pattern> [WHERE pred] | projection ]
    # The graph pattern is captured as raw text (up to WHERE or |) for the path translator; SkipTo
    # stops at the first top-level WHERE/| so the predicate is never swallowed into the pattern.
    # A ``|`` inside a relationship's brackets, ``[:T|U]``, separates its types and ends nothing:
    # the text runs over quoted strings and bracketed or parenthesised spans whole.
    pattern_text = pp.Regex(
        r"""(?:'[^']*'|"[^"]*"|\[[^\]]*\]|\((?:[^()]|\([^()]*\))*\)"""
        r"""|(?!(?<!\w)(?i:where)\b)[^|\[\('"])+"""
    )
    pattern_comp = (
        _LBRK
        + pp.Optional(_ident("pathvar") + pp.Suppress("="))  # optional path binding: [p = (…) | …]
        + pp.FollowedBy(pp.Literal("("))
        + pattern_text("pattern")
        + pp.Optional(pp.CaselessKeyword("WHERE").suppress() + expr("pred"))
        + pp.Suppress("|")
        + expr("proj")
        + _RBRK
    )

    def _mk_pattern_comp(t):
        from provisa.cypher.parser import parse_pattern

        return PatternComprehension(
            pattern=parse_pattern(t["pattern"].strip()),
            path_var=str(_val(t["pathvar"])) if "pathvar" in t else None,
            predicate=t["pred"] if "pred" in t else None,
            projection=t["proj"],
        )

    pattern_comp.set_parse_action(_mk_pattern_comp)

    # list literal: [ expr, expr, ... ]
    list_lit = (_LBRK + pp.Optional(pp.DelimitedList(expr)) + _RBRK).set_parse_action(
        lambda t: ListLiteral([_e(x) for x in t])
    )

    # A list of scalar literals only, [0, 1.5, -2, 'a', true, null], read whole by one regular
    # expression: through list_lit each element is tried by every operator-precedence level, about
    # a millisecond an element and more once the packrat cache overflows, and a session script
    # replays a write mode's scores as lists of thousands (REQ-2448, REQ-2446). It answers the
    # tree list_lit answers; a list holding anything else is list_lit's.
    scalar_list = pp.Regex(_SCALAR_LIST, flags=re.DOTALL).set_parse_action(
        lambda t: _scalar_list(str(t[0]))
    )

    # map literal: { key: value, ... }
    # A map key is a name, keyword or not ({start: a, end: b}), one in backticks, or a quoted
    # string.
    map_entry = pp.Group((_ident_any | _quoted_name | _sstring) + pp.Suppress(":") + expr)
    map_lit = (_LBRC + pp.Optional(pp.DelimitedList(map_entry)) + _RBRC).set_parse_action(
        lambda t: MapLiteral([(str(e[0]), _e(e[1])) for e in t])
    )

    paren = (_LPAR + expr + _RPAR).set_parse_action(lambda t: _bracketed(_e(t[0])))

    # A pattern written as a predicate, (n)-[:R]->(): whether it matches, EXISTS { the pattern }.
    pattern_node = r"\(\s*\w*(?:\s*:\s*\w+)*\s*(?:\{[^{}]*\})?\s*\)"
    pattern_rel = r"\s*(?:<-|-)\s*(?:\[[^\[\]]*\])?\s*(?:->|-)\s*"
    pattern_pred = pp.Regex(rf"{pattern_node}(?:{pattern_rel}{pattern_node})+").set_parse_action(
        lambda t: SubqueryExpr(kind="EXISTS", body=cast(Any, _BodyText(str(t[0]))), predicate=True)
    )

    atom = (
        _number
        | _string
        | _true
        | _false
        | _null
        | _param
        | case_expr
        | subq
        | quant
        | reduce_expr
        | func_call
        | scalar_list
        | list_comp
        | pattern_comp
        | list_lit
        | map_lit
        | pattern_pred
        | paren
        | _variable
    )

    # -- postfix chain: property .name, index/slice [..], map projection {..}, label :L -- #

    prop_suffix = pp.Group(pp.Suppress(".") + (_ident_any | _sstring))("prop")
    slice_suffix = pp.Group(
        _LBRK + pp.Optional(expr)("start") + pp.Suppress("..") + pp.Optional(expr)("stop") + _RBRK
    )("slice")
    index_suffix = pp.Group(_LBRK + expr("idx") + _RBRK)("index")
    label_suffix = pp.Group(pp.Suppress(":") + pp.DelimitedList(_ident_any, delim=":"))("label")
    mapproj_suffix = pp.Group(
        _LBRC
        + pp.DelimitedList(
            pp.Group(pp.Suppress(".") + _star)  # .*
            | pp.Group(pp.Suppress(".") + _ident_any)  # .prop
            | pp.Group(_ident + pp.Suppress(":") + expr)  # alias: expr
        )
        + _RBRC
    )("mapproj")

    primary = pp.Group(
        atom("atom")
        + pp.ZeroOrMore(mapproj_suffix | prop_suffix | slice_suffix | index_suffix | label_suffix)(
            "suffixes"
        )
    )

    def _mk_primary(t):
        g = t[0]
        node: CypherExpr = _e(g["atom"])  # MatchFirst nesting may wrap the atom — _e unwraps it
        for suf in g.get("suffixes", []):
            name = suf.get_name()
            if name == "prop":
                node = Property(obj=node, name=str(suf[0]), written=True)
            elif name == "slice":
                node = Slice(obj=node, start=_opt_e(suf.get("start")), stop=_opt_e(suf.get("stop")))
            elif name == "index":
                node = Index(obj=node, index=_e(suf["idx"]))
            elif name == "label":
                node = LabelPredicate(operand=node, labels=[str(x) for x in suf])
            elif name == "mapproj":
                node = _mk_map_projection(node, suf)
        return node

    primary.set_parse_action(_mk_primary)

    # -- operator precedence (tightest first) ------------------------------ #

    def _fold_binary(t):
        seq = list(t[0])
        node = seq[0]
        i = 1
        while i < len(seq):
            node = Binary(op=str(seq[i]).upper(), left=node, right=seq[i + 1])
            i += 2
        return node

    def _fold_comparison(t):
        # openCypher chains comparisons (oC_ComparisonExpression): a < b = c is a < b AND b = c,
        # never (a < b) = c.
        seq = list(t[0])
        node: CypherExpr | None = None
        for i in range(1, len(seq), 2):
            # The operand two comparisons share is each one's own copy.
            left = seq[i - 1] if i == 1 else copy.deepcopy(seq[i - 1])
            step = Binary(op=str(seq[i]).upper(), left=left, right=seq[i + 1])
            node = step if node is None else Binary(op="AND", left=node, right=step)
        return node

    def _fold_unary(t):
        op, operand = t[0][0], t[0][1]
        return Unary(op=str(op).upper(), operand=operand)

    starts_with = (pp.CaselessKeyword("STARTS") + pp.CaselessKeyword("WITH")).set_parse_action(
        lambda: "STARTS WITH"
    )
    ends_with = (pp.CaselessKeyword("ENDS") + pp.CaselessKeyword("WITH")).set_parse_action(
        lambda: "ENDS WITH"
    )
    cmp_op = pp.one_of("<> != <= >= = < > =~")
    # openCypher's string and list predicates bind tighter than a comparison and looser than + and
    # - (oC_StringListNullPredicateExpression): a = b IN c is a = (b IN c), a + b IN c is (a + b) IN c.
    string_list_op = (
        starts_with | ends_with | pp.CaselessKeyword("CONTAINS") | pp.CaselessKeyword("IN")
    )

    # The labeled-node test IS [NOT] :Label (the verbose form of `n:Label`; labels are Provisa's
    # fixed domain/object types), bound directly onto the primary.
    is_label = pp.Suppress(":") + pp.DelimitedList(_ident_any, delim=":")
    is_suffix = pp.Group(
        pp.CaselessKeyword("IS").suppress()
        + pp.Optional(pp.CaselessKeyword("NOT"))("neg")
        + is_label("labels")
    )("issuffix")
    predicate = primary + pp.Optional(is_suffix)

    def _mk_predicate(t):
        base = _e(t[0])
        if "issuffix" not in t:
            return base
        suf = t["issuffix"]
        node: CypherExpr = LabelPredicate(operand=base, labels=[str(x) for x in suf["labels"]])
        return Unary(op="NOT", operand=node) if "neg" in suf else node

    predicate.set_parse_action(_mk_predicate)

    # IS [NOT] NULL, a postfix at the string and list predicates' level: a + b IS NULL is
    # (a + b) IS NULL, a = b IS NULL is a = (b IS NULL).
    is_null_op = pp.Group(
        pp.CaselessKeyword("IS").suppress()
        + pp.Optional(pp.CaselessKeyword("NOT"))("neg")
        + pp.CaselessKeyword("NULL").suppress()
    )

    def _fold_is_null(t):
        seq = list(t[0])
        node = seq[0]
        for suf in seq[1:]:
            node = IsNull(operand=node, negated="neg" in suf)
        return node

    expr <<= pp.infix_notation(
        predicate,
        [
            (pp.Literal("-"), 1, pp.OpAssoc.RIGHT, _fold_unary),
            (pp.Literal("^"), 2, pp.OpAssoc.LEFT, _fold_binary),  # power (BNF: arithmetic factor)
            (pp.one_of("* / %"), 2, pp.OpAssoc.LEFT, _fold_binary),
            (pp.one_of("+ -"), 2, pp.OpAssoc.LEFT, _fold_binary),
            (string_list_op, 2, pp.OpAssoc.LEFT, _fold_binary),
            (is_null_op, 1, pp.OpAssoc.LEFT, _fold_is_null),
            (cmp_op, 2, pp.OpAssoc.LEFT, _fold_comparison),
            (pp.CaselessKeyword("NOT"), 1, pp.OpAssoc.RIGHT, _fold_unary),
            (pp.CaselessKeyword("AND"), 2, pp.OpAssoc.LEFT, _fold_binary),
            (pp.CaselessKeyword("XOR"), 2, pp.OpAssoc.LEFT, _fold_binary),
            (pp.CaselessKeyword("OR"), 2, pp.OpAssoc.LEFT, _fold_binary),
        ],
    )
    return expr


def _mk_map_projection(node: CypherExpr, suf) -> MapProjection:
    if not isinstance(node, Variable):
        raise CypherExprParseError("map projection must apply to a variable")
    proj = MapProjection(var=node.name)
    for entry in suf:
        items = list(entry)
        if len(items) == 1 and items[0] == "*":
            proj.all_props = True
        elif len(items) == 1:
            proj.properties.append(str(items[0]))
        else:
            proj.literal_entries.append((str(items[0]), items[1]))
    return proj


_GRAMMAR = _build_grammar()


class _BodyText(str):
    """A subquery's body as written, parsed once the expression holding it is (_parse_cached)."""


# The grammar is a pure function of the fragment's text and costs about a millisecond per call
# (pyparsing, pure Python); a request parses half a dozen fragments, the same ones on every request
# of the same statement shape. Bounded, so a client generating unbounded distinct text cannot grow
# it; a failed parse raises and is not cached.
_PARSE_CACHE_SIZE = 4096


@functools.lru_cache(maxsize=_PARSE_CACHE_SIZE)
def _parse_cached(text: str) -> CypherExpr:
    try:
        result = _GRAMMAR.parse_string(text, parse_all=True)
    except pp.ParseBaseException as exc:  # noqa: BLE001 — normalize to our error type
        raise CypherExprParseError(f"cannot parse Cypher expression {text!r}: {exc}") from exc
    finally:
        # REQ-2149: the packrat cache keeps each failed alternative's exception, and one raised
        # again from it takes the frames it passes through, the caller's included (a request's,
        # holding its surface and so a whole model). Its entries answer only this text, which
        # the lru_cache above answers from now on, so it is emptied as the parse ends rather
        # than at the next one's start.
        pp.ParserElement.reset_cache()
    from provisa.cypher.parser import subquery_statement

    expr = _e(result[0])
    # A subquery's body is parsed after the expression around it, not inside that parse: inside
    # it, each nesting level's grammar frames would stack on the level's around it.
    for node in walk(expr):
        if isinstance(node, SubqueryExpr) and isinstance(node.body, _BodyText):
            node.body = subquery_statement(node.kind, node.body)
    return expr


def parse_expression(text: str) -> CypherExpr:
    """Parse a Cypher expression fragment into a ``CypherExpr`` AST.

    Raises ``CypherExprParseError`` on malformed input — the caller decides whether to fall back.
    The caller owns the returned tree: the nodes are mutable, so each call gets its own copy of the
    parsed fragment.
    """
    return copy.deepcopy(_parse_cached(text))
