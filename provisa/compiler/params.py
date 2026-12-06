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
from dataclasses import dataclass
import re as _re
from collections.abc import Callable, Sequence
from typing import Any


def substitute_positional_placeholders(
    sql: str, params: Sequence[object] | None, placeholder_for: Callable[[int], str]
) -> str:
    """Replace the governed pipeline's canonical 1-indexed ``@N``/``$N`` positional placeholders
    (SQLGlot's generic bind-parameter rendering — neither Trino's nor ClickHouse's SQLGlot dialect
    defines its own native placeholder syntax, so both fall back to the same spelling) with
    ``placeholder_for(i)``'s target-specific text.

    Every DIRECT-route driver needs a *different* final form here — Trino's DBAPI wants bare
    ``?``, ClickHouse's client wants a named ``%(pN)s`` dict slot, trino_flight inlines escaped
    literals — so the driver-specific rendering can't be centralized. What CAN be, and is: the
    reverse-index-order replacement itself, so ``@10`` is never corrupted by an ``@1``
    replacement running first. That exact logic was independently reimplemented per driver
    (trino.py, trino_flight.py) before this helper existed, and a since-fixed ClickHouse bug
    (confirmed live: `@N` reaching ClickHouse unsubstituted, rejected as a syntax error) was
    exactly a driver that never got its own copy written. Centralizing it here means the next new
    driver calls one shared, tested helper instead of writing a fourth copy from scratch."""
    if not params:
        return sql
    for i in range(len(params), 0, -1):
        text = placeholder_for(i)
        sql = sql.replace(f"@{i}", text)
        sql = sql.replace(f"${i}", text)
    return sql


class ParametersDoNotFit(ValueError):
    """The values sent with a statement are not the values its placeholders number."""


# What a ``$N`` can sit inside without being a placeholder: a string, a quoted identifier, a
# comment, a dollar-quoted body (``$$…$$`` or ``$tag$…$tag$``, whose tag never starts with a
# digit). Scanned left to right; the first alternative that matches at a position wins.
_PLACEHOLDER_SCAN = _re.compile(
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
    numbers = {int(found["number"]) for found in _PLACEHOLDER_SCAN.finditer(sql) if found["number"]}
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


_PLACEHOLDER_RE = _re.compile(r"[$@](\d+)")


def bind_positionally(
    sql: str, params: Sequence[object] | None, placeholder: str | Callable[[int], str]
) -> tuple[str, list[object]]:
    """Rewrite the canonical ``$N``/``@N`` placeholders for a driver that binds POSITIONALLY
    (``?``, ``%s``, Oracle ``:N`` in SQL): each occurrence becomes ``placeholder`` (or
    ``placeholder(k)`` for the k-th occurrence, 1-based) and the values are returned in OCCURRENCE
    order.

    Binding the caller's list as-is is only right when every placeholder appears once, in number
    order — true of the compiler's own output, not of a client's SQL (pgwire, REQ-589), where
    ``... $2 ... $1`` or a repeated ``$1`` silently bound the wrong values."""
    if not params:
        return sql, []
    ordered: list[object] = []

    def _sub(m: _re.Match) -> str:
        n = int(m.group(1))
        if not 1 <= n <= len(params):
            raise ValueError(f"placeholder ${n} has no bound value ({len(params)} supplied)")
        ordered.append(params[n - 1])
        return placeholder if isinstance(placeholder, str) else placeholder(len(ordered))

    bound = _PLACEHOLDER_RE.sub(_sub, sql)
    if not ordered:
        # Values with no $N to bind them to: the driver would run the statement with none bound
        # (a `?` written for it bound nothing -- SQL Server: "07002 COUNT field incorrect").
        raise ValueError(f"{len(params)} value(s) given, but the statement has no $N placeholder")
    return bound, ordered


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
    import sqlglot

    try:
        toks = sqlglot.tokenize(sql, read="postgres")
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
PARAMS_META = "provisa_params"


def with_params(tree: Any, params: list) -> Any:  # noqa: ANN401 -- a sqlglot statement
    """``tree`` carrying ``params`` as its provisa-params values (:data:`PARAMS_META`); the
    statement returned is ``tree``."""
    tree.meta[PARAMS_META] = list(params)
    return tree


def params_of(tree: Any) -> list:  # noqa: ANN401 -- a sqlglot statement
    """The provisa-params values ``tree`` carries. A tree given none carries no directive: an
    empty list, as :func:`extract_params_comment` answers a statement with no comment."""
    return list(tree.meta.get(PARAMS_META, ()))


@dataclass(frozen=True)
class BoundStatement:  # REQ-913, REQ-1877
    """A statement as the compiled pipeline entry takes it.

    ``tree``: the statement as its surface built it, shared with every request the surface keeps
    it for (a kept compiled query, a kept Cypher translation). The pipeline never changes it:
    governance copies it, and only when no governed plan is kept for ``text`` -- a kept-plan hit
    copies nothing. ``text``: its PostgreSQL rendering, written once where the tree was built, the
    statement's key (kept plans, the pre-key, the audit record); a hit renders nothing.
    ``params``: this request's bound values, carried beside the shared tree, never on it."""

    tree: Any
    text: str
    params: tuple

    @property
    def exec_params(self) -> list | None:
        """The bound values as the pipeline's stages take them: a list, None for none."""
        return list(self.params) or None


def bound_statement(tree: Any, params: Sequence[object] | None) -> BoundStatement:  # noqa: ANN401
    """``tree`` with ``params`` as the compiled pipeline entry takes it (:class:`BoundStatement`),
    for a tree built for this request: rendered here, once. A surface that keeps its tree keeps
    its rendering with it and builds the :class:`BoundStatement` from both."""
    return BoundStatement(tree, tree.sql(dialect="postgres"), tuple(params or ()))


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


class ParamCollector:
    """Collects parameter values and returns positional placeholders ($1, $2, ...)."""

    def __init__(self) -> None:
        self._params: list = []

    def add(
        self, value: object
    ) -> str:  # object-ok: accepts any SQL-serializable scalar (None, bool, int, float, str)
        """Add a parameter value and return its placeholder string."""
        self._params.append(value)
        return f"${len(self._params)}"

    @property
    def params(self) -> list:
        return list(self._params)
