# Copyright (c) 2026 Kenneth Stott
# Canary: 7643abaf-8a1a-4212-b72d-3c2e57fa4e9f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Leaf helpers for the SQL→Cypher translator.

Pure functions shared by sql_to_cypher and sql_to_cypher_agg: label resolution,
JOIN-ON parsing, and SQL expressions written as Cypher from their trees. No dependency on
either caller module.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import sqlglot.expressions as exp
from sqlglot.dialects.postgres import Postgres

from provisa.gql.label_map import RelationshipMapping
from provisa.transpiler import dialects
from provisa.transpiler.sqlglot_nodes import CypherText  # noqa: F401 -- REQ-2242


class UntranslatableSubquery(Exception):
    """A correlated subquery references a table this pass could not bind to a graph pattern.

    Raised instead of emitting the SQL alias into Cypher, where it would be an unbound variable.
    semantic_sql_to_cypher catches it and returns None (the documented "cannot translate" result).
    """


class UnresolvedRelationship(Exception):  # REQ-464
    """A join pair no one relationship type resolves: the statement has no Cypher form.

    An anonymous hop (``-[]-``) in its place would match whichever edge joins the two labels, so
    the statement is refused, naming the pair. semantic_sql_to_cypher does not catch it; its
    caller reports it.
    """

    def __init__(self, src_label: str | None, tgt_label: str | None) -> None:
        self.src_label = src_label
        self.tgt_label = tgt_label
        super().__init__(
            f"no Cypher form: no one relationship type joins {src_label or '?'} to {tgt_label or '?'}"
        )


def _resolve_label(
    tbl: exp.Table,
    domain_to_label: dict[tuple[str, str], str],
) -> str | None:
    """Map a sqlglot Table node to a Cypher node label using the domain lookup."""
    db = tbl.db or ""
    name = tbl.name or ""
    return domain_to_label.get((db, name)) or domain_to_label.get(("", name))


def _rel_type_from_on(
    on_expr: exp.Expression | None,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    join_to_rel: dict[tuple[str, str, str], RelationshipMapping | None],
    tgt_label: str | None = None,
) -> str | None:
    """Extract Cypher relationship type from a JOIN ON condition."""
    if on_expr is None:
        return None
    for eq in on_expr.find_all(exp.EQ):
        left, right = eq.this, eq.expression
        if isinstance(left, exp.Column) and isinstance(right, exp.Column):
            lc = left.name
            rc = right.name
            rel = (
                (join_to_rel.get((lc, rc, tgt_label)) or join_to_rel.get((rc, lc, tgt_label)))
                if tgt_label is not None
                else None
            )
            if rel:
                return rel.rel_type
    return None


def rel_pattern(  # REQ-464
    src_label: str | None,
    tgt_label: str | None,
    src_tgt_to_rel: dict[tuple[str, str], str | None],
    *,
    rel_type: str | None = None,
) -> str:
    """The Cypher relationship pattern joining ``src_label`` to ``tgt_label``.

    ``rel_type``, when given, is a type already resolved from the JOIN ON columns — the most
    precise source there is, and oriented source→target by construction.

    Otherwise the ORDERED PAIR decides. Keying on the target label alone (which is what the
    translator used to fall back on) has no single answer once two relationships land on the same
    label — a junction table, or two foreign keys onto one table — and the last-writer-wins map
    answered with a real-but-wrong type: a playgroup-membership join came out as
    ``(:Playgroups)-[:SHARES_ENCLOSURE]->(:Pets)``. When the pair resolves only in reverse the
    arrow flips; when it does not resolve, or the pair itself is ambiguous, the statement has no
    Cypher form and :class:`UnresolvedRelationship` names the pair.
    """
    if rel_type is not None:
        return f"-[:{rel_type}]->"
    if src_label is not None and tgt_label is not None:
        forward = src_tgt_to_rel.get((src_label, tgt_label))
        if forward is not None:
            return f"-[:{forward}]->"
        reverse = src_tgt_to_rel.get((tgt_label, src_label))
        if reverse is not None:
            return f"<-[:{reverse}]-"
    raise UnresolvedRelationship(src_label, tgt_label)


def _src_alias_from_on(
    on_expr: exp.Expression | None,  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    tgt_sql_alias: str,
    default_alias: str,
    *,
    also_target: str | None = None,
) -> str:
    """Return the source table alias from a JOIN ON condition.

    Looks for column references whose table qualifier is not the join target —
    that's the source side of the relationship.  Falls back to default_alias.

    ``also_target`` names a second qualifier that is still the target side: a LATERAL subquery's
    inner WHERE qualifies its own columns by the inner TABLE name, not by the subquery alias, so
    without it the target's own name is read as the source.
    """
    if on_expr is None:
        return default_alias
    targets = {tgt_sql_alias, also_target}
    for eq in on_expr.find_all(exp.EQ):
        for col in (eq.this, eq.expression):
            if isinstance(col, exp.Column) and col.table and col.table not in targets:
                return col.table
    return default_alias


#: A regex's metacharacters: each written escaped, so a LIKE pattern's character is itself.
_REGEX_META = frozenset("\\.^$|?*+()[]{}")


def _cypher_string(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def like_regex(pattern: str, *, case_insensitive: bool) -> str:
    """A SQL LIKE pattern as the regex ``=~`` matches the same values with: ``%`` any run of
    characters (newlines among them), ``_`` any one, a backslash (LIKE's escape character) the
    character after it itself, every other character itself; anchored at both ends."""
    out = ["(?is)^" if case_insensitive else "(?s)^"]
    chars = iter(pattern)
    for c in chars:
        if c == "\\":
            c = next(chars, None)
            if c is None:
                raise UntranslatableSubquery(f"the LIKE pattern {pattern!r}, ending in its escape")
            out.append("\\" + c if c in _REGEX_META else c)
        elif c == "%":
            out.append(".*")
        elif c == "_":
            out.append(".")
        else:
            out.append("\\" + c if c in _REGEX_META else c)
    return "".join(out) + "$"


def _is_word(name: str) -> bool:
    """A name of letters, digits and underscores only: Cypher writes it bare."""
    return bool(name) and all(c.isalnum() or c == "_" for c in name)


def cypher_name(name: str) -> str:
    """``name`` as Cypher writes a name: in backticks unless it is a word."""
    if _is_word(name) and not name[0].isdigit():
        return name
    return "`" + name.replace("`", "``") + "`"


class _CypherGenerator(dialects.ProvisaPostgresGenerator):
    """An expression written as Cypher writes it: SQL's own form (PostgreSQL's spelling) for
    what the two languages share, with a string literal written as Cypher writes a string, a
    boolean in lower case, a name of word characters unquoted, ``x LIKE 'p'`` / ``x ILIKE 'p'`` /
    ``x LIKE LOWER('p')`` as ``x =~ 'regex'`` matching the same values (like_regex), and a
    CypherText as the Cypher it holds. A LIKE over anything but a literal, or with an ESCAPE
    clause, has no exact Cypher form here and is refused (UntranslatableSubquery)."""

    # A CypherText is no SQL class the generator's dispatch is built from: it is set here.
    TRANSFORMS = {**Postgres.Generator.TRANSFORMS, CypherText: lambda _self, e: e.this}

    def boolean_sql(self, expression: exp.Boolean) -> str:
        return "true" if expression.this else "false"

    def literal_sql(self, expression: exp.Literal) -> str:
        if expression.is_string:
            return _cypher_string(expression.this)
        return super().literal_sql(expression)

    def identifier_sql(self, expression: exp.Identifier) -> str:
        if _is_word(expression.name):
            return expression.name
        return super().identifier_sql(expression)

    def like_sql(self, expression: exp.Like) -> str:
        return self._cypher_like(expression, case_insensitive=False)

    def ilike_sql(self, expression: exp.ILike) -> str:
        return self._cypher_like(expression, case_insensitive=True)

    def escape_sql(self, expression: exp.Escape) -> str:
        if isinstance(expression.this, (exp.Like, exp.ILike)):
            op = "ILIKE" if isinstance(expression.this, exp.ILike) else "LIKE"
            raise UntranslatableSubquery(f"a {op} with an ESCAPE clause")
        return super().escape_sql(expression)

    def _cypher_like(self, expression: exp.Like | exp.ILike, *, case_insensitive: bool) -> str:
        pattern = expression.expression
        lowered = isinstance(pattern, exp.Lower)  # LOWER('p'): how a GraphQL ilike compiles
        if lowered:
            pattern = pattern.this
        if not (isinstance(pattern, exp.Literal) and pattern.is_string):
            raise UntranslatableSubquery(f"a LIKE whose pattern is no literal: {expression.sql()}")
        value = pattern.this.lower() if lowered else pattern.this
        regex = _cypher_string(like_regex(value, case_insensitive=case_insensitive))
        match = f"{self.sql(expression, 'this')} =~ {regex}"
        return f"NOT {match}" if expression.args.get("negate") else match


def cypher_expr(node: exp.Expression) -> str:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``node``, a SQL expression, written as Cypher (_CypherGenerator)."""
    return _CypherGenerator(dialect="postgres").generate(node)


def is_true(node: exp.Expression) -> bool:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """``node`` is the condition TRUE (in any parentheses): a condition that keeps every row."""
    while isinstance(node, exp.Paren):
        node = node.this
    return isinstance(node, exp.Boolean) and node.this is True


@dataclass(frozen=True)
class LateralPick:
    """A to-many field's own pick of each parent's rows (a LATERAL's ORDER BY, OFFSET and LIMIT):
    its order keys as (SQL column, descending), its offset and its limit."""

    order: tuple[tuple[str, bool], ...]
    offset: int | None
    limit: int | None

    def clauses(self, read: Callable[[str], str]) -> str:
        """The pick after a RETURN, each order key read as ``read`` names its column."""
        keys = ", ".join(f"{read(c)}{' DESC' if desc else ''}" for c, desc in self.order)
        order = f" ORDER BY {keys}" if keys else ""
        offset = f" SKIP {self.offset}" if self.offset is not None else ""
        return order + offset + (f" LIMIT {self.limit}" if self.limit is not None else "")


def lateral_pick(inner: exp.Select, correlation_only: bool) -> LateralPick | None:
    """``inner``'s pick of the parent's rows, or None when it picks none. Refused
    (UntranslatableSubquery) where Cypher has no exact form: a condition beside the
    correlation, DISTINCT (ON), an ordering by anything but a column, or nulls placed other than
    Cypher places them (last ascending, first descending)."""
    if not correlation_only:
        raise UntranslatableSubquery("a to-many field's condition beside its relationship")
    if inner.args.get("distinct"):
        raise UntranslatableSubquery("a to-many field's distinct_on")
    order: list[tuple[str, bool]] = []
    for item in (inner.args.get("order") or exp.Order(expressions=[])).expressions:
        key = item.this
        if not isinstance(key, exp.Column):
            raise UntranslatableSubquery(f"ordering a to-many field by {key.sql()}")
        desc = bool(item.args.get("desc"))
        if bool(item.args.get("nulls_first")) != desc:
            raise UntranslatableSubquery("a to-many field ordered with its nulls placed otherwise")
        order.append((key.name, desc))

    def _number(arg: str) -> int | None:
        node = inner.args.get(arg)
        value = getattr(node, "expression", None) if node is not None else None
        if value is None:
            return None
        if not isinstance(value, exp.Literal):
            raise UntranslatableSubquery(f"a to-many field's {arg} {value.sql()}")
        return int(value.this)

    offset, limit = _number("offset"), _number("limit")
    if not order and offset is None and limit is None:
        return None
    return LateralPick(order=tuple(order), offset=offset, limit=limit)
