# Copyright (c) 2026 Kenneth Stott
# Canary: bf3c93ad-012b-42f5-ab8f-4dd7d96cb416
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""GraphQL variables to parameterized SQL. Never interpolates values."""

# Requirements: REQ-301, REQ-211

import functools
import math
from dataclasses import dataclass, field
import re as _re
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal
from typing import Any

import sqlglot.expressions as exp

from provisa.compiler.walk_checks import keys_marked
from provisa.core.domain_policy import trusted_mark


class ParametersDoNotFit(ValueError):
    """The values sent with a statement are not the values its placeholders number."""


# What a ``$N`` can sit inside without being a placeholder: a string, a quoted identifier, a
# comment, a dollar-quoted body (``$$…$$`` or ``$tag$…$tag$``, whose tag never starts with a
# digit). Scanned left to right; the first alternative that matches at a position wins.
PLACEHOLDER_SCAN = _re.compile(
    r"""
      '(?:[^']|'')*'                      # a string; a quote inside it is doubled
    | "(?:[^"]|"")*"                      # a quoted identifier
    | --[^\n]*                            # a line comment
    | /\*.*?\*/                           # a block comment
    | \$(?P<tag>[A-Za-z_][A-Za-z_0-9]*)?\$.*?\$(?P=tag)?\$   # a dollar-quoted body
    | \$(?P<number>\d+)                   # a placeholder
    """,
    _re.VERBOSE | _re.DOTALL,
)


@functools.lru_cache(maxsize=2048)
def statement_placeholders(sql: str) -> tuple[int, ...]:
    """The numbers of the ``$N`` placeholders ``sql`` holds, ascending, each once. A ``$5``
    inside a string, a quoted identifier, a comment or a dollar-quoted body is text, not a
    placeholder. Kept per statement text: a statement sent again with other values is not read
    again (REQ-1877)."""
    # REQ-913: client-statement -- the placeholders the client wrote, read before any parse.
    numbers = {int(found["number"]) for found in PLACEHOLDER_SCAN.finditer(sql) if found["number"]}
    return tuple(sorted(numbers))


def require_parameters_fit(sql: str, params: Sequence[object]) -> None:
    """Refuse (:class:`ParametersDoNotFit`), before anything is governed or run, a statement
    whose placeholders are not exactly ``$1`` to ``$n`` for the ``n`` values sent with it."""
    numbered = statement_placeholders(sql)
    expected = tuple(range(1, len(params) + 1))
    if numbered == expected:
        return
    missing = [f"${n}" for n in numbered if n not in expected]
    unused = [f"${n}" for n in expected if n not in numbered]
    if missing:
        detail = f"placeholder {', '.join(missing)} has no value"
    else:
        detail = f"no placeholder takes value {', '.join(unused)}"
    raise ParametersDoNotFit(
        f"the statement holds {len(numbered)} placeholder(s) and {len(params)} value(s) were "
        f"sent: {detail}"
    )


def _comment_value(val: object, index: int) -> str:  # object-ok: one bound parameter value
    """One value of the provisa-params comment: a PostgreSQL literal (the comment's grammar,
    which the UI reads back too). The comment is one line, so a value holding a line break, and
    a value the grammar has no form for, is refused by name."""
    from provisa.compiler.sql_literals import UnencodableLiteral, sql_literal

    carried = (
        val is None
        or isinstance(val, (bool, int, str))
        or (isinstance(val, float) and math.isfinite(val))
    )
    if not carried:
        raise UnencodableLiteral(val, "postgres", f"${index} has no form in the params comment")
    if isinstance(val, str) and ("\n" in val or "\r" in val):
        raise UnencodableLiteral(
            val, "postgres", f"${index} holds a line break, which the params comment cannot carry"
        )
    return sql_literal(val, "postgres")


def _parse_sql_literal(s: str) -> object:
    s = s.strip()
    if s == "NULL":
        return None
    if s == "TRUE":
        return True
    if s == "FALSE":
        return False
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        pass
    if s.startswith("'") and s.endswith("'"):
        return s[1:-1].replace("''", "'")
    return s


_COMMENT_PREFIX = "-- provisa-params:"
# Matches $N=<value> where value is NULL/TRUE/FALSE, a number, or a single-quoted string
_PARAM_RE = _re.compile(r"\$(\d+)=(NULL|TRUE|FALSE|-?\d+(?:\.\d+)?|'(?:[^']|'')*')")


def _token_char_spans(sql: str) -> list[tuple[int, int]] | None:
    """Char spans covered by sqlglot tokens (string literals, identifiers, keywords, numbers, ...).

    A SQL comment is NOT a token, so a genuine ``--`` / ``/* */`` comment start falls OUTSIDE every
    span, while the SAME directive text sitting INSIDE a string literal falls INSIDE that STRING token's
    span. This is what lets directive extraction be parse-aware and refuse a directive smuggled in a
    literal (the parser-differential where governance/params were toggled by text the engine treats as
    a string). Returns None if the SQL cannot be tokenized — the caller then FAILS SAFE (an
    unconfirmable directive is not honored)."""
    from provisa.pgcatalog_core.pg_text import pg_tokens

    try:
        toks = pg_tokens(sql)
    except Exception:
        return None
    return [(t.start, t.end) for t in toks]


def _inside_a_token(pos: int, spans: list[tuple[int, int]] | None) -> bool:
    """True if char offset ``pos`` lies within any token span (e.g. inside a string literal) — i.e. it
    is NOT a genuine top-level comment. None spans (untokenizable SQL) → treat as inside, so a
    governance/params directive we cannot confirm is a real comment is NOT honored (fail safe)."""
    if spans is None:
        return True
    return any(s <= pos <= e for s, e in spans)


_LINE_COMMENT_RE = _re.compile(r"--[^\n]*")


def line_comments(sql: str) -> list[str]:
    """The ``--`` comments of ``sql``, in order: what its directives are written in. A text like one
    inside a string literal is that literal's."""
    spans = _token_char_spans(sql)
    # REQ-913: client-statement -- the client's own comments, which no tree holds as written.
    return [
        m.group() for m in _LINE_COMMENT_RE.finditer(sql) if not _inside_a_token(m.start(), spans)
    ]


def embed_params_comment(sql: str, params: list) -> str:
    """Prepend a provisa-params comment so the SQL is self-contained and executable."""
    if not params:
        return sql
    parts = ", ".join(f"${i + 1}={_comment_value(v, i + 1)}" for i, v in enumerate(params))
    return f"{_COMMENT_PREFIX} {parts}\n{sql}"


# REQ-603, REQ-913: the key a statement tree carries its provisa-params values under (SQLGlot's
# ``Expression.meta``, which copies with the tree). The directive is a line comment by its grammar
# and SQLGlot writes every comment it keeps as a block comment, so the values ride on the tree as
# metadata and the line comment is written only where the statement leaves as text.
PARAMS_META = trusted_mark("provisa_params")  # REQ-039: keyed, as every trusted mark is


def with_params(tree: Any, params: list) -> Any:  # noqa: ANN401 -- a sqlglot statement
    """``tree`` carrying ``params`` as its provisa-params values (:data:`PARAMS_META`); the
    statement returned is ``tree``."""
    tree.meta[PARAMS_META] = list(params)
    return tree


def params_of(tree: Any) -> list:  # noqa: ANN401 -- a sqlglot statement
    """The provisa-params values ``tree`` carries. A tree given none carries no directive: an
    empty list, as :func:`extract_params_comment` answers a statement with no comment."""
    return list(tree.meta.get(PARAMS_META, ()))


def spelled(text: str, written: Mapping[int, str]) -> str:
    """``text`` with each placeholder ``written`` numbers as what it says of it."""

    def _value(found: _re.Match[str]) -> str:
        number = int(found["number"] or 0)
        return written[number] if number in written else found.group()

    return PLACEHOLDER_SCAN.sub(_value, text)


# REQ-531, REQ-740: the key a not-null test a graph pattern implies is marked under (``meta`` of its
# ``IS``). No statement a client sends carries it: it is set where the pattern is lowered and is
# never text. Governance reads a masked column's mask in it, so it is no filter on the hidden value.
IMPLIED_VALUE = trusted_mark("provisa_implied_value")  # REQ-039: keyed

#: REQ-603: on the root of a statement compiled from a Cypher query whose comment opts out of the
#: relationship guard, as the SQL comment does: the statement's half of the one bypass rule.
GUARD_OPTED_OUT = trusted_mark("provisa_relationship_guard_opted_out")

#: On a statement's root: which of its columns are marked as keys (:attr:`EntryStatement.unsaid`).
_KEYS_MARKED = trusted_mark("provisa_keys_marked")
_GUARD_OPT_OUT_COMMENT = _re.compile(r"(?:--)?\s*relationship-guard\s*=\s*false\s*", _re.IGNORECASE)


def comments_opt_out(comments: Sequence[str]) -> bool:  # REQ-603
    """Whether one of a Cypher query's ``//`` comments, each without its slashes, is the
    relationship guard's opt-out."""
    return any(_GUARD_OPT_OUT_COMMENT.fullmatch(c) is not None for c in comments)


@dataclass(frozen=True)
class EntryStatement:  # REQ-913, REQ-1877
    """A statement as the compiled pipeline entry takes it.

    ``tree``: the statement as its surface built it, shared with every request the surface keeps
    it for (a kept compiled query, a kept Cypher translation). The pipeline never changes it:
    governance copies it, and only when no governed plan is kept for ``text`` -- a kept-plan hit
    copies nothing. ``text``: its PostgreSQL rendering, written once where the tree was built, the
    statement's key (kept plans, the pre-key, the audit record); a hit renders nothing.
    ``params``: this request's bound values, carried beside the shared tree, never on it.
    ``implied``: whether the tree holds a condition its patterns imply (:data:`IMPLIED_VALUE`),
    part of the key beside ``text``: a statement whose asker wrote that condition reads the same,
    and is refused where this one is answered."""

    tree: Any
    text: str
    params: tuple
    #: REQ-1877: the values among ``params`` the caller wrote in its own text, by their number,
    #: the statement being its shape's: what reports the statement as it was sent says them.
    written: Mapping[int, str] = field(default_factory=dict)
    #: REQ-1877: the surface's language names no value to bind (SPARQL), so ``tree`` holds its
    #: caller's values: the pipeline governs it by its shape (statement_shape.lifted_tree).
    by_shape: bool = False
    #: What was decided of ``tree`` (``governed_plan.DecisionSlot``), kept with it: a surface that
    #: keeps its statement for a query asked again has its shape read once.
    memo: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)
    implied: bool = False
    #: REQ-2518: written in Cypher, which knows a parameter by its plain name only: a refusal of
    #: the statement names it so.
    cypher: bool = False

    @property
    def opts_out(self) -> bool:
        """Whether its query opts out of the relationship guard (:data:`GUARD_OPTED_OUT`)."""
        return GUARD_OPTED_OUT in self.tree.meta

    @property
    def unsaid(self) -> tuple[Any, ...]:
        """What governance reads of ``tree`` that ``text`` does not say, the rest of the
        statement's key: ``implied``, and which columns the graph compiler reads as a node's key
        (``walk_checks.keys_marked``) -- count(a) and count(a.id) are one text."""
        keys = self.tree.meta.get(_KEYS_MARKED)
        if keys is None:
            # Kept on the tree, which every request of a kept statement shares: read once.
            keys = self.tree.meta[_KEYS_MARKED] = tuple(keys_marked(self.tree))
        return (self.implied, *keys)

    def as_sent(self, text: str) -> str:
        """``text``, a form of this statement, with the values its caller wrote back in it."""
        if not self.written:
            return text
        return spelled(text, self.written)

    @property
    def exec_params(self) -> list | None:
        """The bound values as the pipeline's stages take them: a list, None for none."""
        return list(self.params) or None


def entry_statement(
    tree: Any,  # noqa: ANN401 -- a sqlglot statement
    params: Sequence[object] | None,
    *,
    cypher: bool = False,
) -> EntryStatement:
    """``tree`` with ``params`` as the compiled pipeline entry takes it (:class:`EntryStatement`),
    for a tree built for this request: rendered here, once. A surface that keeps its tree keeps
    its rendering with it and builds the :class:`EntryStatement` from both. ``cypher``: it was
    written in Cypher (:attr:`EntryStatement.cypher`)."""
    implied = any(test.meta.get(IMPLIED_VALUE) for test in tree.find_all(exp.Is))
    return EntryStatement(
        tree, tree.sql(dialect="postgres"), tuple(params or ()), implied=implied, cypher=cypher
    )


def render_with_params(tree: Any, dialect: str = "postgres") -> str:  # noqa: ANN401
    """``tree`` written as text, its provisa-params values (:func:`params_of`) as the directive's
    line comment ahead of it -- the one place the directive is written, where the statement
    leaves the tree as text (a client's display, a golden)."""
    return embed_params_comment(tree.sql(dialect=dialect), params_of(tree))


def extract_params_comment(sql: str) -> tuple[str, list]:  # REQ-603
    """Strip the provisa-params comment and return (sql, params_list).

    Searches all lines — the comment may be embedded inside a subquery wrapper
    added by the UI (e.g. SELECT * FROM (<comment>\n...) _sample LIMIT N).
    """
    spans = _token_char_spans(sql)
    lines = sql.split("\n")
    offset = 0
    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(_COMMENT_PREFIX):
            # Parse-aware: honor the directive ONLY when this ``--`` is a genuine comment, never when
            # the line lives inside a (multi-line) string literal — else a literal could inject params.
            prefix_pos = offset + (len(line) - len(line.lstrip()))
            if not _inside_a_token(prefix_pos, spans):
                matches = _PARAM_RE.findall(stripped)
                remaining = "\n".join(lines[:i] + lines[i + 1 :])
                if not matches:
                    return remaining, []
                indexed = sorted((int(idx), _parse_sql_literal(val)) for idx, val in matches)
                return remaining, [v for _, v in indexed]
        offset += len(line) + 1  # +1 for the '\n' consumed by split
    return sql, []


_RELATIONSHIP_GUARD_RE = _re.compile(r"--\s*relationship-guard\s*=\s*false", _re.IGNORECASE)


def extract_relationship_guard_comment(sql: str) -> tuple[str, bool]:  # REQ-603
    """Strip --relationship-guard=false comment and return (sql, opted_out).

    opted_out is True only when the comment is present. Both the role flag
    AND this comment must be present to bypass V002.
    """
    spans = _token_char_spans(sql)
    opted_out = False
    out_parts: list[str] = []
    last = 0
    # REQ-913: client-statement -- the client's own opt-out comment, which no tree holds.
    for m in _RELATIONSHIP_GUARD_RE.finditer(sql):
        # Parse-aware: the same text inside a string literal is inert — only a real comment opts out
        # (and only then does the role flag decide whether V002 is actually bypassed).
        if _inside_a_token(m.start(), spans):
            continue
        opted_out = True
        # A ``--`` comment runs to end of line; strip from the directive start to EOL, preserving any
        # code BEFORE it on the same line (the old line-drop deleted that code too).
        eol = sql.find("\n", m.start())
        eol = len(sql) if eol == -1 else eol
        out_parts.append(sql[last : m.start()])
        last = eol
    out_parts.append(sql[last:])
    return "".join(out_parts), opted_out


#: What the compiler makes of a request's value to bind it: the value as its slot takes it, or a
#: ValueError refusing it. Compared by value, so two compiles of one shape read alike.
ValueRead = Callable[[Any], Any]


# -- which of a request's values decide its statement (REQ-1877, REQ-2404) -------------------------


@dataclass(eq=False)
class ValueUse:
    """One use of one of a request's values: the variable it came by (None: written in the text),
    the value, whether it was bound as a parameter, and the step it was bound by (``ValueRead``;
    None: as given)."""

    variable: str | None
    value: Any
    bound: bool = False
    read: ValueRead | None = None


@dataclass(frozen=True)
class ValueUses:
    """Every use a compile made of its request's values."""

    uses: list[ValueUse]

    def deciding(self) -> list[ValueUse]:
        """The uses whose value the compiler read: a constant folded, a literal written, an
        operator or a branch chosen. Each use that did not end as a bound parameter is one, so a
        new place that reads a value is counted with nothing added to it."""
        return [use for use in self.uses if not use.bound]

    def not_as_given(self) -> list[ValueUse]:
        """:meth:`deciding`, and the uses bound by a step that may change or refuse the value: what
        binds another value exactly as a request gives it may bind none of these."""
        return [use for use in self.uses if not use.bound or use.read is not None]


_uses: ContextVar[ValueUses | None] = ContextVar("value_uses", default=None)


@contextmanager
def recorded_uses() -> Iterator[ValueUses]:
    """Record what the compiles within do with the values of their requests. A statement kept for
    other values binds none that ``deciding`` names: another value may be another statement."""
    held = ValueUses([])
    token = _uses.set(held)
    try:
        yield held
    finally:
        _uses.reset(token)


class _Used:
    """A value on its way through the compiler, with its use. Whatever is made of it is a plain
    value, so only the value itself, reaching ``ParamCollector.add``, counts as bound."""

    use: ValueUse


class _UsedText(_Used, str):
    pass


class _UsedInt(_Used, int):
    pass


class _UsedFloat(_Used, float):
    pass


class _UsedDecimal(_Used, Decimal):
    pass


_USED: dict[type, Any] = {
    str: _UsedText,
    int: _UsedInt,
    float: _UsedFloat,
    Decimal: _UsedDecimal,
}


_PLAIN: dict[type, Any] = {used: plain for plain, used in _USED.items()}


def _with_use(value: Any, use: ValueUse) -> Any:  # noqa: ANN401 -- a str, int, float or Decimal
    used = _USED[type(value)](value)
    used.use = use
    return used


def used_value(variable: str | None, value: Any) -> Any:  # noqa: ANN401 -- a request's value
    """``value`` as the compiler is given it for one use: itself, or while uses are recorded
    (:func:`recorded_uses`) one whose use is recorded, as is each within a list or an object."""
    held = _uses.get()
    if held is None:
        return value
    if isinstance(value, dict):
        return {key: used_value(variable, item) for key, item in value.items()}
    if isinstance(value, list):
        return [used_value(variable, item) for item in value]
    if type(value) not in _USED:
        return value
    use = ValueUse(variable, value)
    held.uses.append(use)
    return _with_use(value, use)


def value_as_given(_variable: str | None, value: Any) -> Any:  # noqa: ANN401 -- a request's value
    """``value`` itself, for a reader that uses none of it: one after its names alone, or one that
    hands it on to be used (a variable's default)."""
    return value


def same_use(value: Any, read: Any) -> Any:  # noqa: ANN401 -- a value and what it spells
    """``read`` in the place of ``value``, which spells it: binding it binds ``read`` as the use of
    ``value``. For a reading that is the same for every value the statement is kept for."""
    return _with_use(read, value.use) if isinstance(value, _Used) else read


def whole_number(value: Any) -> int:  # noqa: ANN401 -- a limit or an offset as the request gave it
    """``value`` as an integer to bind."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return int(value)


class ParamCollector:
    """Collects parameter values and returns positional placeholders ($1, $2, ...)."""

    def __init__(self) -> None:
        self._params: list = []
        self._reads: list[tuple[int, ValueRead]] = []

    def add(
        self,
        value: object,  # object-ok: accepts any SQL-serializable scalar (None, bool, int, float, str)
        read: ValueRead | None = None,
    ) -> str:
        """Add a parameter value and return its placeholder string. ``read``: how a request's
        value becomes the one bound, applied here and kept beside the parameter, so a kept
        statement binds another request's value by the same step (REQ-1877); None: as given."""
        if isinstance(value, _Used):
            value.use.bound, value.use.read = True, read
            # What the compiler made of the value (``same_use``: a decimal its digits spell), as a
            # plain value.
            value = _PLAIN[type(value)](value)
        if read is not None:
            self._reads.append((len(self._params), read))
            value = read(value)
        self._params.append(value)
        return f"${len(self._params)}"

    @property
    def value_reads(self) -> tuple[tuple[int, ValueRead], ...]:
        """The index of each parameter bound through a ``read``, and that read."""
        return tuple(self._reads)

    @property
    def params(self) -> list:
        return list(self._params)
