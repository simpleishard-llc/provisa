# Copyright (c) 2026 Kenneth Stott
# Canary: 9b3e6d21-4c7a-4f58-8e0d-2a6f1c5b7e93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The SQL page's Canvas: what it draws of a statement, and its edits of the statement (REQ-2429).

The SQL text is the one source. :func:`canvas_of` parses it and returns what the Canvas can draw
-- its tables, its joins (each marked approved or not), its selected columns, a metric with its
chosen dimensions -- and lists what it cannot draw as also in the SQL. :func:`edit_statement`
applies one Canvas edit (a table added or removed, a column ticked, a join drawn, removed or
given another type, a route between tables added: REQ-2506) as
an edit of the statement: the FROM/JOIN clauses and the select list alone change, and every other
character of the text stays as written. The statement is read in the validator's dialect; the
new parts are built as SQLGlot expressions and written into the text at the parsed clause's
token offsets.
"""

# Requirements: REQ-2429, REQ-1322, REQ-2506

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, cast

import re

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError
from sqlglot.tokens import Token, TokenType

from provisa.api.engine_error_names import client_text
from provisa.compiler.naming import table_id_of
from provisa.compiler.sql_types import CompilationContext
from provisa.compiler.sql_validator import READ, relationship_keys
from provisa.compiler.stage2 import context_table_map
from provisa.compiler.table_paths import Route, joinables, junction_ways
from provisa.pgcatalog_core.pg17_overloads import PG_KEYWORDS
from provisa.pgcatalog_core.pg_text import pg_tokens

DIALECT = "postgres"
METRICS_SCHEMA = "metrics"


class CanvasEditRefused(ValueError):
    """A Canvas edit the statement cannot take as an edit (a UNION, a USING join, the only
    table): the reason is shown on the Canvas and the SQL is left as it was."""


# The tokens that end the select list or the FROM/JOIN clauses of a SELECT at its own level.
_CLAUSE_ENDS = frozenset(
    {
        TokenType.WHERE,
        TokenType.GROUP_BY,
        TokenType.HAVING,
        TokenType.ORDER_BY,
        TokenType.LIMIT,
        TokenType.OFFSET,
        TokenType.WINDOW,
        TokenType.QUALIFY,
        TokenType.UNION,
        TokenType.INTERSECT,
        TokenType.EXCEPT,
        TokenType.FETCH,
        TokenType.SEMICOLON,
        TokenType.FOR,
    }
)
# The words a join clause may begin with.
_JOIN_WORDS = frozenset(
    {
        TokenType.JOIN,
        TokenType.LEFT,
        TokenType.RIGHT,
        TokenType.FULL,
        TokenType.INNER,
        TokenType.OUTER,
        TokenType.CROSS,
        TokenType.NATURAL,
        TokenType.SEMI,
        TokenType.ANTI,
    }
)
# The join types the Canvas offers, each with the words that write it.
_JOIN_TYPES = {"inner": "JOIN", "left": "LEFT JOIN", "right": "RIGHT JOIN", "full": "FULL JOIN"}
_OPEN = frozenset({TokenType.L_PAREN, TokenType.L_BRACKET, TokenType.L_BRACE})
_CLOSE = frozenset({TokenType.R_PAREN, TokenType.R_BRACKET, TokenType.R_BRACE})


def _nesting(tok: Token) -> int:
    """How ``tok`` changes the bracket depth."""
    return int(tok.token_type in _OPEN) - int(tok.token_type in _CLOSE)


@dataclass
class _Clause:
    """A FROM item or join clause of the statement: its text span and, for a join with ON,
    the span of its condition; for one written with JOIN, the span of its words up to it
    (``LEFT OUTER JOIN``)."""

    start: int
    end: int
    on: tuple[int, int] | None = None
    words: tuple[int, int] | None = None


@dataclass
class _Layout:
    """Where the drawn SELECT's select list and FROM/JOIN clauses are in the text: each select
    item's span, and each FROM item's (the FROM table first, then each join)."""

    items: list[tuple[int, int]] = field(default_factory=list)
    clauses: list[_Clause] = field(default_factory=list)
    # REQ-1322: each GROUP BY item's span (a metric query's dimensions are grouped by), and the
    # end of the clause before GROUP BY, where a new GROUP BY is written.
    groups: list[tuple[int, int]] = field(default_factory=list)
    before_group: int = 0


@dataclass(frozen=True)
class _Relation:
    alias: str
    table_id: int | None
    node: exp.Expr


def _from_of(select: exp.Select) -> exp.From | None:
    return select.args.get("from_")


def _joins_of(select: exp.Select) -> list[exp.Join]:
    joins = select.args.get("joins")
    if joins is None:  # SQLGlot leaves the key out of a SELECT that joins nothing
        return []
    return list(joins)


# --------------------------------------------------------------------------- reading


def _first_statement(sql: str) -> tuple[int, int, list[Token]]:
    """The first statement of ``sql`` (a batch draws its first): its text span and tokens."""
    held: list[Token] = []
    depth = 0
    for tok in pg_tokens(sql):
        depth += _nesting(tok)
        if tok.token_type == TokenType.SEMICOLON and depth == 0:
            if held:
                break
            continue
        held.append(tok)
    if not held:
        return 0, 0, []
    return held[0].start, held[-1].end + 1, held


def _clause_from(tokens: list[Token], i: int) -> bool:
    """Whether the FROM at ``tokens[i]`` opens a FROM clause, not ``IS [NOT] DISTINCT FROM``."""
    return not (
        i >= 2
        and tokens[i - 1].token_type == TokenType.DISTINCT
        and tokens[i - 2].token_type in (TokenType.IS, TokenType.NOT)
    )


def _select_list_start(tokens: list[Token]) -> int:
    """The index of the statement's own SELECT list's first token (past DISTINCT [ON (...)])."""
    depth = 0
    i = 0
    n = len(tokens)
    while i < n and not (depth == 0 and tokens[i].token_type == TokenType.SELECT):
        depth += _nesting(tokens[i])
        i += 1
    i += 1
    if i < n and tokens[i].token_type in (TokenType.DISTINCT, TokenType.ALL):
        i += 1
        if i < n and tokens[i].token_type == TokenType.ON:
            i += 1
            depth = 0
            while i < n:
                depth += _nesting(tokens[i])
                i += 1
                if depth == 0:
                    break
    return i


def _layout(tokens: list[Token]) -> _Layout:
    """The select items and FROM/JOIN clauses of the statement's own SELECT, located by the
    statement's tokens at its own nesting level (a CTE's or a subquery's are inside brackets)."""
    out = _Layout()
    n = len(tokens)
    i = _select_list_start(tokens)
    depth = 0
    item: list[Token] = []
    while i < n:
        tok = tokens[i]
        if depth == 0 and (
            (tok.token_type == TokenType.FROM and _clause_from(tokens, i))
            or tok.token_type in _CLAUSE_ENDS
        ):
            break
        if depth == 0 and tok.token_type == TokenType.COMMA:
            out.items.append((item[0].start, item[-1].end + 1))
            item = []
        else:
            item.append(tok)
            depth += _nesting(tok)
        i += 1
    if item:
        out.items.append((item[0].start, item[-1].end + 1))
    if i >= n or tokens[i].token_type != TokenType.FROM:
        return out
    i += 1
    depth = 0
    groups: list[list[Token]] = [[]]
    while i < n:
        tok = tokens[i]
        if depth == 0 and (tok.token_type in _CLAUSE_ENDS or tok.token_type in _CLOSE):
            break
        current = groups[-1]
        starts_join = (
            depth == 0
            and bool(current)
            and (
                tok.token_type == TokenType.COMMA
                or (
                    tok.token_type in _JOIN_WORDS
                    and current[-1].token_type not in _JOIN_WORDS
                    and not _called(tokens, i)
                )
            )
        )
        if starts_join:
            groups.append([])
        groups[-1].append(tok)
        depth += _nesting(tok)
        i += 1
    for group in groups:
        if not group:
            continue
        clause = _Clause(group[0].start, group[-1].end + 1)
        depth = 0
        for k, tok in enumerate(group):
            if depth == 0 and tok.token_type == TokenType.JOIN and clause.words is None:
                clause.words = (group[0].start, tok.end + 1)
            if depth == 0 and tok.token_type == TokenType.ON and k + 1 < len(group):
                clause.on = (group[k + 1].start, group[-1].end + 1)
                break
            depth += _nesting(tok)
        out.clauses.append(clause)
    _group_layout(tokens, i, out)
    return out


def _called(tokens: list[Token], i: int) -> bool:
    """Whether ``tokens[i]`` is LEFT or RIGHT called as a function (``left(name, 2)``), not a
    join's first word."""
    return (
        tokens[i].token_type in (TokenType.LEFT, TokenType.RIGHT)
        and i + 1 < len(tokens)
        and tokens[i + 1].token_type == TokenType.L_PAREN
    )


def _group_layout(tokens: list[Token], i: int, out: _Layout) -> None:
    """The GROUP BY items of the statement's own SELECT, from ``tokens[i]`` (the clause after
    FROM/JOIN), and where a new GROUP BY goes: after WHERE, else after the FROM/JOIN clauses."""
    n = len(tokens)
    depth = 0
    if i > 0:
        out.before_group = tokens[i - 1].end + 1
    while i < n and not (depth == 0 and tokens[i].token_type == TokenType.GROUP_BY):
        if depth == 0 and tokens[i].token_type in _CLAUSE_ENDS - {TokenType.WHERE}:
            return
        depth += _nesting(tokens[i])
        out.before_group = tokens[i].end + 1
        i += 1
    i += 1
    depth = 0
    item: list[Token] = []
    while i < n:
        tok = tokens[i]
        if depth == 0 and (tok.token_type in _CLAUSE_ENDS or tok.token_type in _CLOSE):
            break
        if depth == 0 and tok.token_type == TokenType.COMMA:
            out.groups.append((item[0].start, item[-1].end + 1))
            item = []
        else:
            item.append(tok)
            depth += _nesting(tok)
        i += 1
    if item:
        out.groups.append((item[0].start, item[-1].end + 1))


def _parse(text: str) -> exp.Expr:
    return sqlglot.parse_one(text, read=READ)


def parse_error(sql: str) -> dict | None:
    """The first statement's parse error at the parser's position in ``sql`` (line, column,
    both from 1); nothing when it parses."""
    try:
        start, end, _ = _first_statement(sql)
    except TokenError as exc:
        # The tokenizer's error names no structured position: its message is shown as it is.
        return {"message": client_text(str(exc)), "line": None, "col": None}
    if start == end:
        return None
    try:
        _parse(sql[start:end])
    except ParseError as exc:
        if not exc.errors:
            return {"message": client_text(str(exc)), "line": None, "col": None}
        first = exc.errors[0]
        line, col = first["line"], first["col"]
        if line == 1:
            col += start - (sql.rfind("\n", 0, start) + 1)
        return {
            "message": client_text(_readable(first["description"])),
            "line": line + sql.count("\n", 0, start),
            "col": col,
        }
    return None


_TOKEN_REPR = re.compile(r"<Token token_type: TokenType\.(\w+), text: (.*?), line: \d+.*?>")


def _readable(description: str) -> str:
    """A parser error's description with each token it names as its text, the end of the
    statement for the parser's end marker."""
    return _TOKEN_REPR.sub(
        lambda m: "the end of the statement" if m.group(1) == "SENTINEL" else f"'{m.group(2)}'",
        description,
    )


def _relations(select: exp.Select, table_map: dict[str, int]) -> list[_Relation]:
    """The FROM table and each joined table of ``select``, by the name the statement reads it
    by, each with its registered id (None for a CTE, a subquery, a name no table holds)."""
    nodes: list[exp.Expr] = []
    from_ = _from_of(select)
    if from_ is not None:
        nodes.append(from_.this)
    nodes += [j.this for j in _joins_of(select)]
    ctes = {c.alias_or_name.lower() for c in select.find_all(exp.CTE)}
    out: list[_Relation] = []
    for node in nodes:
        tid = None
        if isinstance(node, exp.Table) and (node.db or node.name.lower() not in ctes):
            tid = table_id_of(node, table_map)
        out.append(_Relation(node.alias_or_name, tid, node))
    return out


def _columns_of(ctx: CompilationContext, table_id: int) -> dict[str, str]:
    """Table ``table_id``'s registered columns by the name a statement names each by,
    lowercased, to the column's registered name (what the Canvas card lists)."""
    stored = {s.lower(): s for t, s in ctx.column_types if t == table_id}
    # The published names keep the registered column's own letters (column_types lowercases).
    stored |= {s.lower(): s for t, s in ctx.physical_to_sql if t == table_id}
    return {ctx.written(table_id, s).lower(): s for s in stored.values()}


def _sql_columns(ctx: CompilationContext, table_id: int) -> set[str]:
    """The names, lowercased, a statement names table ``table_id``'s columns by."""
    return set(_columns_of(ctx, table_id))


def _stored(ctx: CompilationContext, rel: _Relation, name: str) -> str | None:
    """The registered column a statement's ``name`` reads of ``rel``; none for a name its table
    holds no column by."""
    if rel.table_id is None:
        return None
    return _columns_of(ctx, rel.table_id).get(name.lower())


def _written_name(ctx: CompilationContext, table_id: int, column: str) -> str:
    """The name a statement writes registered column ``column`` of table ``table_id`` by."""
    for stored in _columns_of(ctx, table_id).values():
        if stored.lower() == column.lower():
            return ctx.written(table_id, stored)
    raise CanvasEditRefused(f"no column {column} is served of table {table_id}")


def _owner(
    col: exp.Column, relations: list[_Relation], ctx: CompilationContext
) -> _Relation | None:
    """The relation a column of the select list or a join condition reads: by its qualifier,
    else the one relation holding a column of its name; none where none, or several, do."""
    if col.table:
        held = [r for r in relations if r.alias.lower() == col.table.lower()]
    elif len(relations) == 1:
        held = relations
    else:
        held = [
            r
            for r in relations
            if r.table_id is not None and col.name.lower() in _sql_columns(ctx, r.table_id)
        ]
    if len(held) != 1:
        return None
    return held[0]


def _starred(e: exp.Expr, relations: list[_Relation]) -> list[_Relation] | None:
    """The relations whose every column select item ``e`` selects: all of them for ``*``, the one
    named for ``p.*``. None for any other item."""
    if isinstance(e, exp.Star):
        return relations
    if isinstance(e, exp.Column) and isinstance(e.this, exp.Star):
        return [r for r in relations if r.alias.lower() == e.table.lower()]
    return None


def _sole_reader(
    item: exp.Expr, relations: list[_Relation], ctx: CompilationContext
) -> _Relation | None:
    """The one registered table whose columns select item ``item`` reads: its card holds the item.
    None for an item that reads no column, several tables, a name its table does not hold, or
    holds a subquery."""
    if item.find(exp.Query) is not None:
        return None
    owners: list[_Relation] = []
    for col in item.find_all(exp.Column):
        owner = _owner(col, relations, ctx)
        if owner is None or owner.table_id is None:
            return None
        if not isinstance(col.this, exp.Star) and _stored(ctx, owner, col.name) is None:
            return None
        owners.append(owner)
    if not owners or any(o is not owners[0] for o in owners):
        return None
    return owners[0]


def _own_name(
    ctx: CompilationContext, relations: list[_Relation], alias: str, stored: str, name: str
) -> bool:
    """Whether ``name`` is the name a statement writes column ``stored`` of ``alias`` by."""
    rel = relations[_relation_index(relations, alias)]
    assert rel.table_id is not None  # only a registered table's columns are named
    return ctx.written(rel.table_id, stored).lower() == name.lower()


def _expression(owner: _Relation, item: exp.Expr) -> dict:
    """Select item ``item`` as a row of its table's card: the name it is selected as (none where
    the statement gives none), what it reads, and its SQL."""
    return {
        "alias": owner.alias,
        "name": item.alias if isinstance(item, exp.Alias) else None,
        "reads": item.unalias().sql(dialect=DIALECT),
        "sql": item.sql(dialect=DIALECT),
    }


def _approved_keys(ctx: CompilationContext) -> list[tuple[int, int, list[tuple[str, str]]]]:
    """Each registered relationship key as (table, table, its registered column pairs,
    lowercased), in both directions."""
    return [
        (a, b, [(ac.lower(), bc.lower()) for ac, bc in zip(a_cols, b_cols, strict=True)])
        for a, b, a_cols, b_cols in relationship_keys(ctx)
    ]


def _conjuncts(cond: exp.Expr) -> list[exp.Expr]:
    if isinstance(cond, exp.And):
        return [*_conjuncts(cond.left), *_conjuncts(cond.right)]
    if isinstance(cond, exp.Paren) and isinstance(cond.this, exp.And):
        return _conjuncts(cond.this)
    return [cond]


@dataclass
class _Pair:
    a: _Relation
    a_col: str
    b: _Relation
    b_col: str
    node: exp.Expr

    def key(self) -> tuple[str, str, str, str]:
        return (self.a.alias.lower(), self.a_col.lower(), self.b.alias.lower(), self.b_col.lower())


def _column_pairs(
    cond: exp.Expr, relations: list[_Relation], ctx: CompilationContext
) -> tuple[list[_Pair], list[exp.Expr]]:
    """The column-equals-column conjuncts of a join condition between two drawn relations, by
    their registered columns, and the rest of the condition."""
    pairs: list[_Pair] = []
    rest: list[exp.Expr] = []
    for c in _conjuncts(cond):
        if (
            isinstance(c, exp.EQ)
            and isinstance(c.left, exp.Column)
            and isinstance(c.right, exp.Column)
        ):
            a, b = _owner(c.left, relations, ctx), _owner(c.right, relations, ctx)
            if a is not None and b is not None and a is not b:
                a_col, b_col = _stored(ctx, a, c.left.name), _stored(ctx, b, c.right.name)
                if a_col is not None and b_col is not None:
                    pairs.append(_Pair(a, a_col, b, b_col, c))
                    continue
        rest.append(c)
    return pairs, rest


def _approved(pair: _Pair, all_pairs: list[_Pair], keys: list) -> bool:
    """Whether ``pair`` is a column pair of a registered relationship key between its two tables
    whose every pair the condition holds (a composite key is joined on all of it)."""
    if pair.a.table_id is None or pair.b.table_id is None:
        return False
    held = {p.key() for p in all_pairs}
    held |= {(b, bc, a, ac) for a, ac, b, bc in held}
    a_alias, mine_a, b_alias, mine_b = pair.key()
    for ka, kb, kpairs in keys:
        if (ka, kb) != (pair.a.table_id, pair.b.table_id) or (mine_a, mine_b) not in kpairs:
            continue
        if all((a_alias, ac, b_alias, bc) in held for ac, bc in kpairs):
            return True
    return False


def _join_type(join: exp.Join) -> str | None:
    """The type of ``join`` as the Canvas names it; none for a kind it does not offer (CROSS,
    NATURAL, SEMI, ANTI)."""
    if join.method or join.kind not in ("", "INNER", "OUTER"):
        return None
    return join.side.lower() if join.side else "inner"


def _typed(join: exp.Join) -> bool:
    """Whether ``join`` matches rows under a type the Canvas offers: it has a condition."""
    return _join_type(join) is not None and bool(join.args.get("on") or join.args.get("using"))


def _read_by(node: exp.Expr, relations: list[_Relation], ctx: CompilationContext) -> set[int]:
    """The relations, by place, the columns of ``node`` read. An unqualified column of several
    possible owners reads each of them: what may be connected is never called unconnected. One
    inside a subquery reads the subquery's own tables."""
    out: set[int] = set()
    here = node.find_ancestor(exp.Select)
    for col in node.find_all(exp.Column):
        if not col.table and col.find_ancestor(exp.Select) is not here:
            continue
        for i, rel in enumerate(relations):
            if col.table:
                reads = rel.alias.lower() == col.table.lower()
            else:
                reads = rel.table_id is None or col.name.lower() in _sql_columns(ctx, rel.table_id)
            if reads:
                out.add(i)
    return out


def _clause_links(
    select: exp.Select, relations: list[_Relation], ctx: CompilationContext
) -> list[set[int]]:
    """The sets of relations, by place, the statement's join clauses tie together: each condition's
    of an ON, a USING or NATURAL join with what it joins to, and a LATERAL item or a function's
    with the relations it reads."""
    links: list[set[int]] = []
    for k, join in enumerate(_joins_of(select), start=1):
        if join.args.get("using") or join.method:
            links.append({k - 1, k})
        cond = join.args.get("on")
        if cond is not None:
            links += [_read_by(c, relations, ctx) for c in _conjuncts(cond)]
        if not isinstance(join.this, (exp.Table, exp.Subquery)):
            held = {c.table.lower() for c in join.this.find_all(exp.Column) if c.table}
            links.append({k, *(i for i in range(k) if relations[i].alias.lower() in held)})
    return links


def _tied(count: int, links: list[set[int]]) -> list[int]:
    """Per relation, the group it is in: the first relation it is tied to through ``links``."""
    group = list(range(count))
    for link in links:
        if link:
            merged = {group[i] for i in link}
            group = [min(merged) if g in merged else g for g in group]
    return group


def _connected(
    select: exp.Select, relations: list[_Relation], ctx: CompilationContext
) -> tuple[list[int], set[int]]:
    """REQ-2506: per relation the group the statement ties it into, by a join or in WHERE, and the
    relations, by place, with no join to the rest: those outside the largest group. With no one
    largest group, all."""
    links = _clause_links(select, relations, ctx)
    where = select.args.get("where")
    if where is not None:
        links += [_read_by(c, relations, ctx) for c in _conjuncts(where.this)]
    group = _tied(len(relations), links)
    sizes = {g: group.count(g) for g in group}
    if len(sizes) < 2:
        return group, set()
    largest = [g for g, n in sizes.items() if n == max(sizes.values())]
    return group, {i for i, g in enumerate(group) if len(largest) > 1 or g != largest[0]}


def _also(kind: str, node: exp.Expr) -> dict:
    return {"kind": kind, "sql": node.sql(dialect=DIALECT)}


def _metric_of(select: exp.Select, relations: list[_Relation]) -> dict | None:
    """REQ-1322: a semantic metric query (``SELECT dims, value FROM metrics.<name>``) as its
    metric and chosen dimensions."""
    if len(relations) != 1:
        return None
    node = relations[0].node
    if not (isinstance(node, exp.Table) and node.db.lower() == METRICS_SCHEMA):
        return None
    dims = [_dimension_name(e) for e in select.expressions if _is_dimension(e)]
    return {"name": node.name, "dimensions": dims}


def _is_value(e: exp.Expr) -> bool:
    """Whether select item ``e`` is a metric query's bare ``value``."""
    return isinstance(e, exp.Column) and not e.table and e.name.lower() == "value"


def _is_dimension(e: exp.Expr) -> bool:
    """Whether select item ``e`` of a metric query is a chosen dimension: a plain column, not
    ``value``, not aliased, not a star."""
    return isinstance(e, exp.Column) and not isinstance(e.this, exp.Star) and not _is_value(e)


def _dimension_name(e: exp.Column) -> str:
    """A dimension as the metric's card names it: its identifiers' names joined by ``.``."""
    return ".".join(part.name for part in e.parts)


def _grouped_by_dimensions(select: exp.Select) -> bool:
    """Whether a metric query's GROUP BY is exactly its chosen dimensions, by name (none when
    none is chosen): then the card's dimensions say it all and an edit keeps it so."""
    group = select.args.get("group")
    grouped = [] if group is None else group.expressions
    if not all(isinstance(g, exp.Column) for g in grouped):
        return False
    dims = sorted(_dimension_name(e).lower() for e in select.expressions if _is_dimension(e))
    return sorted(_dimension_name(g).lower() for g in grouped) == dims


def _empty_canvas() -> dict[str, Any]:
    return {
        "tables": [],
        "joins": [],
        "joinTypes": [],
        "columns": [],
        "renamed": [],
        "expressions": [],
        "metric": None,
        "also": [],
        "editable": True,
        "error": None,
    }


def _clauses_also(select: exp.Select, skip: frozenset[str] = frozenset()) -> list[dict]:
    """The clauses of ``select`` the Canvas does not draw, each listed as also in the SQL."""
    also: list[dict] = []
    for key in ("where", "group", "having", "qualify", "order", "limit", "offset", "distinct"):
        node = select.args.get(key)
        if node is not None and key not in skip:
            also.append(_also(key, node))
    windows = select.args.get("windows")
    if windows is not None:
        also += [_also("window", w) for w in windows]
    return also


def canvas_of(sql: str, ctx: CompilationContext) -> dict:
    """What the Canvas draws of ``sql``: ``{"tables", "joins", "joinTypes", "columns",
    "metric", "also", "editable", "error"}``, and its ``expressions``: each select item
    that is no column and reads one table alone. ``columns`` are those selected, each one a
    ``*`` covers among them; ``renamed`` holds each one selected under another name than its own,
    with every name it is selected as (``names``). ``joinTypes`` holds each type the
    statement's joins have, once; tables of
    one ``group`` are joined to each other, and a table's ``unjoined`` says that no join ties it to
    the rest (REQ-2506). A statement that does not parse answers its ``error``
    (message, line, column) alone: the Canvas keeps what it last drew."""
    out = _empty_canvas()
    error = parse_error(sql)
    if error is not None:
        out["error"] = error  # its message told by parse_error
        return out
    start, end, _tokens = _first_statement(sql)
    if start == end:
        return out
    tree = _parse(sql[start:end])
    also: list[dict] = []
    rest = sql[end:].strip(" \t\r\n;")
    if rest:
        also.append({"kind": "statements", "sql": rest})
    select = tree
    if isinstance(tree, exp.SetOperation):
        out["editable"] = False
        also.append(_also("union", tree.expression))
        while isinstance(select, exp.SetOperation):
            select = select.this
    if not isinstance(select, exp.Select):
        return {**out, "editable": False, "also": [_also("statement", tree), *also]}
    relations = _relations(select, context_table_map(ctx))
    metric = _metric_of(select, relations)
    if metric is not None:
        # REQ-1322: its dimensions are drawn on its card, and a grouping by exactly them with it.
        with_ = select.args.get("with_")
        if with_ is not None:
            also += [_also("cte", c) for c in with_.expressions]
        also += [
            _also("select", e) for e in select.expressions if not (_is_dimension(e) or _is_value(e))
        ]
        hidden = frozenset({"group"}) if _grouped_by_dimensions(select) else frozenset()
        also += _clauses_also(select, hidden)
        return {**out, "metric": metric, "editable": False, "also": also}
    with_ = select.args.get("with_")
    if with_ is not None:
        also += [_also("cte", c) for c in with_.expressions]
    group, unjoined = _connected(select, relations, ctx)
    out["tables"] = [
        {"alias": r.alias, "tableId": r.table_id, "group": group[i], "unjoined": i in unjoined}
        for i, r in enumerate(relations)
        if r.table_id is not None
    ]
    out["joinTypes"] = sorted({str(_join_type(j)) for j in _joins_of(select) if _typed(j)})
    also += [_also("relation", r.node) for r in relations if r.table_id is None]
    columns: list[dict] = []
    named: dict[tuple[str, str], list[str]] = {}
    for e in select.expressions:
        starred = _starred(e, relations)
        if starred is not None:
            for r in starred:
                if r.table_id is not None:
                    for name, stored in _columns_of(ctx, r.table_id).items():
                        named.setdefault((r.alias, stored), []).append(name)
            columns += [
                {"alias": r.alias, "column": stored}
                for r in starred
                if r.table_id is not None
                for stored in _columns_of(ctx, r.table_id).values()
            ]
            continue
        read = e.unalias()
        if isinstance(read, exp.Column):
            owner = _owner(read, relations, ctx)
            stored = None
            if owner is not None:
                stored = _stored(ctx, owner, read.name)
            if owner is not None and stored is not None:
                columns.append({"alias": owner.alias, "column": stored})
                named.setdefault((owner.alias, stored), []).append(e.alias_or_name)
                continue
        reader = _sole_reader(e, relations, ctx)
        if reader is not None:
            out["expressions"].append(_expression(reader, e))
            continue
        also.append(_also("select", e))
    out["columns"] = columns
    out["renamed"] = [
        {"alias": alias, "column": stored, "names": list(dict.fromkeys(names))}
        for (alias, stored), names in named.items()
        if any(not _own_name(ctx, relations, alias, stored, name) for name in names)
    ]
    keys = _approved_keys(ctx)
    joins: list[dict] = []
    for join in _joins_of(select):
        if join.args.get("using"):
            also.append(_also("using", join))
        cond = join.args.get("on")
        if cond is None:
            continue
        pairs, others = _column_pairs(cond, relations, ctx)
        joins += [
            {
                "fromAlias": p.a.alias,
                "fromColumn": p.a_col,
                "toAlias": p.b.alias,
                "toColumn": p.b_col,
                "approved": _approved(p, pairs, keys),
                # The join is its clause's: every line of a composite key has the one type.
                "joined": join.this.alias_or_name,
                "type": _join_type(join),
            }
            for p in pairs
        ]
        also += [_also("on", c) for c in others]
    out["joins"] = joins
    out["also"] = also + _clauses_also(select)
    return out


# --------------------------------------------------------------------------- editing


# The words PostgreSQL reserves (pg_get_keywords' R and T): an identifier spelled so is quoted.
_KEYWORDS = frozenset(w.upper() for w, cat, *_ in PG_KEYWORDS if cat in ("R", "T"))
_PLAIN = re.compile(r"[a-z_][a-z0-9_]*")


def _ident(name: str) -> exp.Identifier:
    """``name`` as a statement writes it: bare where PostgreSQL reads it bare as written (lower
    case, no keyword), else double-quoted."""
    plain = _PLAIN.fullmatch(name) is not None and name.upper() not in _KEYWORDS
    return exp.to_identifier(name, quoted=not plain)


def _column(alias: str, column: str) -> exp.Column:
    return exp.Column(this=_ident(column), table=_ident(alias))


def table_ref(ctx: CompilationContext, table_id: int) -> exp.Table:
    """The name the statement reads table ``table_id`` by: its first two-part name in the
    reader's table map (a domain's SQL name ranks first)."""
    names = [
        n for n, tid in context_table_map(ctx).items() if tid == table_id and n.count(".") == 1
    ]
    if not names:
        raise CanvasEditRefused(f"table {table_id} is not served to this role")
    schema, name = names[0].split(".")
    return exp.Table(this=_ident(name), db=_ident(schema))


def _drawn(sql: str, ctx: CompilationContext) -> tuple[exp.Select, _Layout, list[_Relation]]:
    """The statement a Canvas edit changes: its SELECT, where its clauses are, its relations."""
    error = parse_error(sql)
    if error is not None:
        raise CanvasEditRefused(error["message"])
    start, end, tokens = _first_statement(sql)
    tree = _parse(sql[start:end])
    if not isinstance(tree, exp.Select):
        raise CanvasEditRefused(
            "only a single SELECT is edited on the Canvas; edit this in the SQL"
        )
    relations = _relations(tree, context_table_map(ctx))
    if _metric_of(tree, relations) is not None:
        raise CanvasEditRefused("a metric query is edited on its metric card")
    layout = _layout(tokens)
    froms = int(_from_of(tree) is not None) + len(_joins_of(tree))
    if len(layout.items) != len(tree.expressions) or len(layout.clauses) != froms:
        raise CanvasEditRefused("the statement's clauses could not be located")
    return tree, layout, relations


def _splice(sql: str, edits: list[tuple[int, int, str]]) -> str:
    """``sql`` with each (start, end, text) span replaced, the rest as written."""
    out = sql
    for s, e, text in sorted(edits, key=lambda t: t[0], reverse=True):
        out = out[:s] + text + out[e:]
    return out


def route_answer(ctx: CompilationContext, route: Route) -> dict:
    """REQ-1955: a route as the endpoint answers it, its tables and conditions named as a
    statement writes them. A table read twice has its own name each time."""
    named: list[_Relation] = []
    tables = []
    for t in route.tables:
        ref = table_ref(ctx, t.table_id)
        fresh = _fresh_alias(ref.name, named)
        alias = ref.name if fresh is None else fresh
        named.append(_Relation(alias, t.table_id, ref))
        tables.append(
            {
                "tableId": t.table_id,
                "name": ref.sql(dialect=DIALECT),
                "alias": alias,
                "asked": t.asked,
            }
        )
    steps = []
    for s in route.steps:
        a, b = route.tables[s.start].table_id, route.tables[s.end].table_id
        condition = exp.and_(
            *(
                exp.EQ(
                    this=_column(named[s.start].alias, ctx.written(a, x)),
                    expression=_column(named[s.end].alias, ctx.written(b, y)),
                )
                for x, y in zip(s.start_columns, s.end_columns, strict=True)
            )
        )
        steps.append(
            {
                "from": s.start,
                "to": s.end,
                "fromColumns": list(s.start_columns),
                "toColumns": list(s.end_columns),
                "condition": condition.sql(dialect=DIALECT),
                "cardinality": s.cardinality,
                "relationships": list(s.relationships),
            }
        )
    return {"tables": tables, "steps": steps}


def _fresh_alias(name: str, relations: list[_Relation]) -> str | None:
    """Nothing where ``name`` is no relation's alias yet, else ``name_2``, ``name_3`` ..."""
    taken = {r.alias.lower() for r in relations}
    if name.lower() not in taken:
        return None
    n = 2
    while f"{name}_{n}".lower() in taken:
        n += 1
    return f"{name}_{n}"


def _join_condition(
    new_alias: str, new_id: int, relations: list[_Relation], ctx: CompilationContext
) -> exp.Expr | None:
    """The condition joining a new table to the first drawn table a registered relationship
    joins it to, on the whole key; nothing where none does."""
    keys = sorted(relationship_keys(ctx))
    for rel in relations:
        for a, b, a_cols, b_cols in keys:
            if (a, b) != (new_id, rel.table_id):
                continue
            if a == b and a_cols == b_cols:
                continue  # a row with itself (relationship_keys): it joins nothing new
            return exp.and_(
                *(
                    exp.EQ(
                        this=_column(rel.alias, ctx.written(b, bc)),
                        expression=_column(new_alias, ctx.written(a, ac)),
                    )
                    for ac, bc in zip(a_cols, b_cols, strict=True)
                )
            )
    return None


def _junction_route(
    new_id: int, relations: list[_Relation], ctx: CompilationContext
) -> dict | None:
    """REQ-2506, REQ-1586: the route joining a new table, through a relationship's junction table,
    to the first drawn table one relates it to. Nothing where that table and the new one are
    related in more than one such way: which is meant is the reader's to say (``Not connected``)."""
    served = set(context_table_map(ctx).values())
    for rel in relations:
        if rel.table_id is None:
            continue
        ways = {
            way
            for way in junction_ways(ctx, rel.table_id, new_id)
            if way.junction in served  # one the role is not served cannot be written
        }
        if not ways:
            continue
        if len(ways) > 1:
            return None
        (way,) = ways
        return {
            "tables": [
                {"tableId": rel.table_id, "alias": rel.alias},
                {"tableId": way.junction, "alias": None},
                {"tableId": new_id, "alias": None},
            ],
            "steps": [
                {
                    "from": 0,
                    "to": 1,
                    "fromColumns": way.start_key,
                    "toColumns": way.junction_start,
                },
                {"from": 1, "to": 2, "fromColumns": way.junction_end, "toColumns": way.end_key},
            ],
        }
    return None


def _join_words(kind: str) -> str:
    """The words that write a join of type ``kind``."""
    if kind not in _JOIN_TYPES:
        raise CanvasEditRefused(f"unknown join type {kind!r}")
    return _JOIN_TYPES[kind]


def _add_table(sql: str, ctx: CompilationContext, table_id: int, kind: str) -> str:
    words = _join_words(kind)
    ref = table_ref(ctx, table_id)
    if not _first_statement(sql)[2]:
        prefix = sql.rstrip()
        sep = "\n" if prefix else ""
        return f"{prefix}{sep}SELECT *\nFROM {ref.sql(dialect=DIALECT)}"
    _tree, layout, relations = _drawn(sql, ctx)
    if not layout.clauses:
        at = layout.items[-1][1]
        return _splice(sql, [(at, at, f"\nFROM {ref.sql(dialect=DIALECT)}")])
    alias = _fresh_alias(ref.name, relations)
    written = ref.copy()
    named = ref.name
    if alias is not None:
        written.set("alias", exp.TableAlias(this=_ident(alias)))
        named = alias
    cond = _join_condition(named, table_id, relations, ctx)
    if cond is None:
        through = _junction_route(table_id, relations, ctx)
        if through is not None:
            return _RouteEdit(sql, ctx, {**through, "type": kind}).result()
        clause = f"\nCROSS JOIN {written.sql(dialect=DIALECT)}"
    else:
        clause = f"\n{words} {written.sql(dialect=DIALECT)} ON {cond.sql(dialect=DIALECT)}"
    at = layout.clauses[-1].end
    return _splice(sql, [(at, at, clause)])


def _items_removed(layout: _Layout, indexes: list[int]) -> list[tuple[int, int, str]]:
    """The edits dropping select items ``indexes`` with their separating commas; dropping every
    item leaves ``*``."""
    if not indexes:
        return []
    if len(indexes) == len(layout.items):
        return [(layout.items[0][0], layout.items[-1][1], "*")]
    first_kept = min(i for i in range(len(layout.items)) if i not in indexes)
    edits = []
    for i in indexes:
        if i < first_kept:
            edits.append((layout.items[i][0], layout.items[i + 1][0], ""))
        else:
            edits.append((layout.items[i - 1][1], layout.items[i][1], ""))
    return edits


def _reads_only(node: exp.Expr, alias: str) -> bool:
    cols = list(node.find_all(exp.Column))
    return bool(cols) and all(c.table.lower() == alias.lower() for c in cols)


def _relation_index(relations: list[_Relation], alias: str) -> int:
    for i, r in enumerate(relations):
        if r.alias.lower() == alias.lower():
            return i
    raise CanvasEditRefused(f"{alias} is not in the statement")


def _rejoined(join: exp.Join, clause: _Clause, kept: list[exp.Expr]) -> tuple[int, int, str]:
    """The edit giving a join clause the conditions ``kept``; none left makes it a CROSS JOIN."""
    if clause.on is None:
        raise CanvasEditRefused("that join has no ON condition")
    if kept:
        return clause.on[0], clause.on[1], exp.and_(*kept).sql(dialect=DIALECT)
    return clause.start, clause.end, f"CROSS JOIN {join.this.sql(dialect=DIALECT)}"


def _remove_table(sql: str, ctx: CompilationContext, alias: str) -> str:
    tree, layout, relations = _drawn(sql, ctx)
    index = _relation_index(relations, alias)
    if len(relations) == 1:
        # Nothing is left to read from: its statement goes with it, and the SQL is blank unless
        # the text holds another statement.
        left = _remove_statement(sql)
        return left if _first_statement(left)[2] else ""
    joins = _joins_of(tree)
    edits: list[tuple[int, int, str]] = []
    if index == 0:
        if joins[0].args.get("using"):
            raise CanvasEditRefused("a USING join is edited in the SQL")
        edits.append(
            (layout.clauses[0].start, layout.clauses[0].end, joins[0].this.sql(dialect=DIALECT))
        )
        edits.append((layout.clauses[0].end, layout.clauses[1].end, ""))
        later = list(range(2, len(joins) + 1))
    else:
        edits.append((layout.clauses[index - 1].end, layout.clauses[index].end, ""))
        later = [k for k in range(1, len(joins) + 1) if k != index]
    for k in later:
        join, clause = joins[k - 1], layout.clauses[k]
        cond = join.args.get("on")
        if cond is None:
            continue
        conjuncts = _conjuncts(cond)
        kept = [
            c
            for c in conjuncts
            if not any(col.table.lower() == alias.lower() for col in c.find_all(exp.Column))
        ]
        if len(kept) != len(conjuncts):
            edits.append(_rejoined(join, clause, kept))
    edits += _items_removed(
        layout,
        [
            i
            for i, e in enumerate(tree.expressions)
            if _reads_only(e, alias)
            or _sole_reader(e, relations, ctx) is relations[index]
            or (isinstance(e, exp.Column) and _starred(e, relations) == [relations[index]])
        ],
    )
    return _splice(sql, edits)


def _star_without(
    starred: list[_Relation], rel: _Relation, name: str, ctx: CompilationContext
) -> str:
    """What selects every column of ``starred`` but ``rel``'s ``name``: ``rel``'s others by name,
    and each other relation's as ``alias.*``. Blank where that is none."""
    written: list[exp.Expr] = []
    for r in starred:
        if r is rel:
            written += [
                _column(r.alias, _written_name(ctx, cast("int", r.table_id), stored))
                for said, stored in _columns_of(ctx, cast("int", r.table_id)).items()
                if said != name.lower()
            ]
        else:
            written.append(exp.Column(this=exp.Star(), table=_ident(r.alias)))
    return ", ".join(w.sql(dialect=DIALECT) for w in written)


def _toggle_column(sql: str, ctx: CompilationContext, alias: str, column: str) -> str:
    """``sql`` with ``alias``'s ``column`` out of the select list where it is selected, by name,
    under another name or by a ``*``, else in it. The last one out leaves ``*``: a statement selects something."""
    tree, layout, relations = _drawn(sql, ctx)
    rel = relations[_relation_index(relations, alias)]
    if rel.table_id is None:
        raise CanvasEditRefused(f"{alias} is not a registered table")
    name = _written_name(ctx, rel.table_id, column)
    held = [
        i
        for i, e in enumerate(tree.expressions)
        if isinstance(read := e.unalias(), exp.Column)
        and read.name.lower() == name.lower()
        and _owner(read, relations, ctx) is rel
    ]
    rewritten: list[tuple[int, int, str]] = []
    for i, e in enumerate(tree.expressions):
        starred = _starred(e, relations)
        if starred is None or rel not in starred:
            continue
        others = _star_without(starred, rel, name, ctx)
        if others:
            rewritten.append((*layout.items[i], others))
        else:
            held.append(i)
    if held or rewritten:
        return _splice(sql, [*_items_removed(layout, held), *rewritten])
    written = _column(rel.alias, name).sql(dialect=DIALECT)
    at = layout.items[-1][1]
    return _splice(sql, [(at, at, f", {written}")])


def _remove_expression(sql: str, ctx: CompilationContext, alias: str, written: str) -> str:
    """The select list without the expression ``written`` (as :func:`canvas_of` told its SQL) of
    ``alias``'s card; one of several alike."""
    tree, layout, relations = _drawn(sql, ctx)
    rel = relations[_relation_index(relations, alias)]
    for i, e in enumerate(tree.expressions):
        if e.sql(dialect=DIALECT) == written and _sole_reader(e, relations, ctx) is rel:
            return _splice(sql, _items_removed(layout, [i]))
    raise CanvasEditRefused(f"{written} is not in the select list")


def _anded(cond: exp.Expr, on: tuple[int, int], more: exp.Expr) -> list[tuple[int, int, str]]:
    """The edits ANDing ``more`` to the condition ``cond`` written at ``on``."""
    s, e = on
    text = more.sql(dialect=DIALECT)
    if isinstance(cond, exp.Or):
        # The written condition is kept whole: ``a OR b`` ANDed is ``(a OR b) AND c``.
        return [(e, e, f") AND {text}"), (s, s, "(")]
    return [(e, e, f" AND {text}")]


def _join_edit(sql: str, ctx: CompilationContext, edit: dict, add: bool) -> str:
    tree, layout, relations = _drawn(sql, ctx)
    a, b = edit["fromAlias"], edit["toAlias"]
    k = max(_relation_index(relations, a), _relation_index(relations, b))
    if k == 0:
        raise CanvasEditRefused("a table is not joined to itself on the Canvas")
    join, clause = _joins_of(tree)[k - 1], layout.clauses[k]
    if join.args.get("using"):
        raise CanvasEditRefused("a USING join is edited in the SQL")
    cond = join.args.get("on")
    rel_a, rel_b = (
        relations[_relation_index(relations, a)],
        relations[_relation_index(relations, b)],
    )
    if rel_a.table_id is None or rel_b.table_id is None:
        raise CanvasEditRefused("a join is drawn between registered tables")
    eq = exp.EQ(
        this=_column(rel_a.alias, _written_name(ctx, rel_a.table_id, edit["fromColumn"])),
        expression=_column(rel_b.alias, _written_name(ctx, rel_b.table_id, edit["toColumn"])),
    )
    if add:
        if cond is not None and clause.on is not None:
            return _splice(sql, _anded(cond, clause.on, eq))
        side = join.args.get("side")
        head = _join_words(edit["type"])
        if side:
            head = f"{side} JOIN"
        text = f"{head} {join.this.sql(dialect=DIALECT)} ON {eq.sql(dialect=DIALECT)}"
        if sql[clause.start] == ",":
            text = "\n" + text
        return _splice(sql, [(clause.start, clause.end, text)])
    if cond is None:
        raise CanvasEditRefused("that join is not in the statement")
    pairs, _others = _column_pairs(cond, relations, ctx)
    want = (a.lower(), edit["fromColumn"].lower(), b.lower(), edit["toColumn"].lower())
    hit = [
        p.node
        for p in pairs
        if p.key() == want or (p.key()[2], p.key()[3], p.key()[0], p.key()[1]) == want
    ]
    if not hit:
        raise CanvasEditRefused("that join is not in the statement")
    kept = [c for c in _conjuncts(cond) if not any(c is h for h in hit)]
    return _splice(sql, [_rejoined(join, clause, kept)])


def _set_join_type(sql: str, ctx: CompilationContext, alias: str, kind: str) -> str:
    """The join that brings in ``alias`` written as ``kind``: its own words alone change."""
    words = _join_words(kind)
    tree, layout, relations = _drawn(sql, ctx)
    k = _relation_index(relations, alias)
    if k == 0:
        raise CanvasEditRefused(f"no join brings in {alias}: the statement starts from it")
    join, clause = _joins_of(tree)[k - 1], layout.clauses[k]
    if join.args.get("using"):
        raise CanvasEditRefused("a USING join is edited in the SQL")
    held = _join_type(join)
    if clause.on is None or clause.words is None or held is None:
        raise CanvasEditRefused("that join takes no type; edit it in the SQL")
    if held == kind:
        return sql
    return _splice(sql, [(*clause.words, words)])


def _set_join_types(sql: str, ctx: CompilationContext, kind: str) -> str:
    """REQ-2506, "Keep only matches": every join of a type the Canvas offers written as ``kind``;
    their words alone change. A CROSS or NATURAL join is as written."""
    words = _join_words(kind)
    tree, layout, _relations_ = _drawn(sql, ctx)
    edits = []
    for join, clause in zip(_joins_of(tree), layout.clauses[1:], strict=True):
        if clause.words is not None and _typed(join) and _join_type(join) != kind:
            edits.append((*clause.words, words))
    return _splice(sql, edits)


@dataclass
class _RouteStep:
    """One join of a route being added, between two relations by place."""

    a: int
    a_cols: list[str]
    b: int
    b_cols: list[str]

    def ends(self) -> set[int]:
        return {self.a, self.b}


class _RouteEdit:
    """REQ-2506, "Add these tables": a route put on the statement. Its new tables are joined after
    the tables it starts from, and a table it reaches that nothing joined to them moves after the
    new ones, its CROSS JOIN now a join on the route's key. The rest stays as written."""

    def __init__(self, sql: str, ctx: CompilationContext, edit: dict):
        self.sql, self.ctx = sql, ctx
        self.words = _join_words(edit["type"])
        self.tree, self.layout, self.relations = _drawn(sql, ctx)
        self.joins = _joins_of(self.tree)
        self.written = len(self.relations)
        self.group = _tied(self.written, _clause_links(self.tree, self.relations, ctx))
        places = [self._place(t) for t in edit["tables"]]
        self.steps = [self._step(s, places) for s in edit["steps"]]
        self.placed: set[int] = set()
        self.text: list[str] = []

    def _place(self, table: dict) -> int:
        """The relation a route's table is: the one already read by its alias, else a new one."""
        table_id = int(table["tableId"])
        if table["alias"] is not None:
            at = _relation_index(self.relations, table["alias"])
            if at >= self.written or self.relations[at].table_id != table_id:
                raise CanvasEditRefused(f"{table['alias']} is not table {table_id}")
            return at
        ref = table_ref(self.ctx, table_id)
        alias = _fresh_alias(ref.name, self.relations)
        if alias is not None:
            ref.set("alias", exp.TableAlias(this=_ident(alias)))
        self.relations.append(_Relation(ref.alias_or_name, table_id, ref))
        return len(self.relations) - 1

    def _step(self, step: dict, places: list[int]) -> _RouteStep:
        """A route's step, refused unless a registered relationship declares its join."""
        a, b = places[step["from"]], places[step["to"]]
        a_cols, b_cols = list(step["fromColumns"]), list(step["toColumns"])
        want = (self.relations[a].table_id, self.relations[b].table_id)
        pairs = set(zip(a_cols, b_cols, strict=True))
        for j in joinables(self.ctx):
            held = set(zip(j.a_columns, j.b_columns, strict=True))
            if ((j.a, j.b) == want and held == pairs) or (
                (j.b, j.a) == want and {(y, x) for x, y in held} == pairs
            ):
                return _RouteStep(a, a_cols, b, b_cols)
        raise CanvasEditRefused("no approved relationship declares a join of that route")

    def _equalities(self, step: _RouteStep, to: int) -> list[exp.Expr]:
        """``step``'s join as column equalities, the relation it brings in (``to``) last."""
        near = (step.a, step.a_cols), (step.b, step.b_cols)
        (one, one_cols), (other, other_cols) = near if step.b == to else near[::-1]
        return [
            exp.EQ(this=self._col(one, x), expression=self._col(other, y))
            for x, y in zip(one_cols, other_cols, strict=True)
        ]

    def _col(self, at: int, column: str) -> exp.Column:
        rel = self.relations[at]
        assert rel.table_id is not None  # _place holds registered tables alone
        return _column(rel.alias, self.ctx.written(rel.table_id, column))

    def _holds(self, step: _RouteStep) -> bool:
        """Whether a join of the statement is on ``step``'s whole key already."""
        a, b = self.relations[step.a].alias.lower(), self.relations[step.b].alias.lower()
        want = {
            frozenset({(a, x.lower()), (b, y.lower())})
            for x, y in zip(step.a_cols, step.b_cols, strict=True)
        }
        for join in self.joins:
            cond = join.args.get("on")
            if cond is None:
                continue
            pairs, _rest = _column_pairs(cond, self.relations[: self.written], self.ctx)
            if want <= {
                frozenset({(ka, kac), (kb, kbc)}) for ka, kac, kb, kbc in (p.key() for p in pairs)
            }:
                return True
        return False

    def _members(self, group: int) -> list[int]:
        return [i for i, g in enumerate(self.group) if g == group]

    def _write(self, at: int, words: str, conds: list[exp.Expr]) -> None:
        table = self.relations[at].node.sql(dialect=DIALECT)
        self.text.append(f"\n{words} {table} ON {exp.and_(*conds).sql(dialect=DIALECT)}")
        self.placed.add(at)

    def result(self) -> str:
        existing = {i for s in self.steps for i in s.ends() if i < self.written}
        if not existing:
            raise CanvasEditRefused("a route starts from a table of the statement")
        root = self.group[min(existing)]
        moved = sorted({self.group[i] for i in existing} - {root})
        self.placed = set(self._members(root))
        last = max(self.placed)
        edits: list[tuple[int, int, str]] = []
        for g in moved:
            for k in self._members(g):
                edits.append((self.layout.clauses[k - 1].end, self.layout.clauses[k].end, ""))
        within = [s for s in self.steps if s.ends() <= self.placed]
        pending = [s for s in self.steps if s not in within]
        while pending:
            step = next((s for s in pending if len(s.ends() & self.placed) == 1), None)
            if step is None:
                raise CanvasEditRefused("that route does not connect its tables")
            (to,) = step.ends() - self.placed
            arriving = {to} if to >= self.written else set(self._members(self.group[to]))
            used = [s for s in pending if s.ends() <= self.placed | arriving]
            pending = [s for s in pending if s not in used]
            if to >= self.written:
                self._write(to, self.words, [e for s in used for e in self._equalities(s, to)])
            else:
                self._bring(to, used)
        end = self.layout.clauses[last].end
        edits.append((end, end, "".join(self.text)))
        for step in within:
            if not self._holds(step):
                edits += self._tighten(step)
        return _splice(self.sql, edits)

    def _tighten(self, step: _RouteStep) -> list[tuple[int, int, str]]:
        """The edits joining two tables already joined on ``step``'s key too, as drawing a second
        join line does."""
        at = max(step.ends())
        cond, on = self.joins[at - 1].args.get("on"), self.layout.clauses[at].on
        if cond is None or on is None:
            raise CanvasEditRefused("that join has no ON condition; edit it in the SQL")
        return _anded(cond, on, exp.and_(*self._equalities(step, at)))

    def _bring(self, to: int, used: list[_RouteStep]) -> None:
        """A written table the route reaches, with the tables joined to it, after those placed."""
        members = self._members(self.group[to])
        head = members[0]
        used = [s for s in used if s.ends() & self.placed or not self._holds(s)]
        if to == head and all(to in s.ends() and s.ends() & self.placed for s in used):
            own = self.joins[to - 1].args.get("on")
            conds = [e for s in used for e in self._equalities(s, to)]
            self._write(to, self.words, conds if own is None else [*conds, own])
            for k in members[1:]:
                before, clause = self.layout.clauses[k - 1], self.layout.clauses[k]
                self.text.append(self.sql[before.end : clause.end])
                self.placed.add(k)
            return
        self._rejoin(to, members, used)

    def _rejoin(self, to: int, members: list[int], used: list[_RouteStep]) -> None:
        """The joined tables ``members`` written again starting from ``to``, which the route
        reaches, each on the conditions that tied it to the others."""
        pool: list[tuple[exp.Expr, set[int], str]] = []
        for s in used:
            at = to if to in s.ends() else max(s.ends())
            pool += [(e, s.ends(), self.words) for e in self._equalities(s, at)]
        for k in members:
            join, clause = self.joins[k - 1], self.layout.clauses[k]
            if (
                join.args.get("using")
                or join.method
                or not isinstance(join.this, (exp.Table, exp.Subquery))
            ):
                raise CanvasEditRefused(
                    f"{self.relations[k].alias} is joined in a way only the SQL can move"
                )
            cond = join.args.get("on")
            if cond is None or clause.words is None:
                continue
            words = self.sql[slice(*clause.words)]
            relations = self.relations[: self.written]
            pool += [(c, _read_by(c, relations, self.ctx), words) for c in _conjuncts(cond)]
        waiting = [to, *(k for k in members if k != to)]
        while waiting:
            for k in waiting:
                ready = [p for p in pool if p[1] <= self.placed | {k}]
                if any(k in reads and len(reads) > 1 for _c, reads, _w in ready):
                    break
            else:
                raise CanvasEditRefused("those joins are too tied together to move; edit the SQL")
            words = next(w for _c, reads, w in ready if k in reads and len(reads) > 1)
            self._write(k, words, [c for c, _r, _w in ready])
            pool = [p for p in pool if not any(p is r for r in ready)]
            waiting.remove(k)


def edit_statement(sql: str, ctx: CompilationContext, edit: dict) -> str:
    """``sql`` with one Canvas ``edit`` applied to its FROM/JOIN clauses and select list:
    ``addTable`` (tableId, type), ``removeTable`` (alias), ``toggleColumn`` (alias, column),
    ``removeExpression`` (alias, its card's table; sql, the expression as the Canvas was told it),
    ``addJoin`` (fromAlias, fromColumn, toAlias, toColumn, type), ``removeJoin`` (the same less
    type), ``setJoinType`` (alias, the table the join brings in; type), ``setJoinTypes`` (type,
    every join's), ``addRoute`` (tables, each a tableId and the alias it is read by already or
    none; steps, each from and to a place in tables on fromColumns and toColumns; type);
    a ``type`` is that of the joins the edit writes; on a metric query
    (REQ-1322) ``toggleDimension`` (dimension), and ``removeStatement``, which removes the drawn
    statement alone."""
    op = edit["op"]
    if op == "addTable":
        return _add_table(sql, ctx, int(edit["tableId"]), edit["type"])
    if op == "removeTable":
        return _remove_table(sql, ctx, edit["alias"])
    if op == "toggleColumn":
        return _toggle_column(sql, ctx, edit["alias"], edit["column"])
    if op == "removeExpression":
        return _remove_expression(sql, ctx, edit["alias"], edit["sql"])
    if op in ("addJoin", "removeJoin"):
        return _join_edit(sql, ctx, edit, op == "addJoin")
    if op == "setJoinType":
        return _set_join_type(sql, ctx, edit["alias"], edit["type"])
    if op == "setJoinTypes":
        return _set_join_types(sql, ctx, edit["type"])
    if op == "addRoute":
        return _RouteEdit(sql, ctx, edit).result()
    if op == "toggleDimension":
        return _toggle_dimension(sql, ctx, edit["dimension"])
    if op == "removeStatement":
        return _remove_statement(sql)
    raise CanvasEditRefused(f"unknown Canvas edit {op!r}")


def _dimension(dimension: str) -> exp.Column:
    """A metric dimension the server lists (``table.column``, ``path.table.column``) as the
    semantic query names it."""
    parts = [_ident(p) for p in dimension.split(".")]
    column = exp.Column(this=parts[-1])
    for key, part in zip(("table", "db", "catalog"), reversed(parts[:-1]), strict=False):
        column.set(key, part)
    return column


def _toggle_dimension(sql: str, ctx: CompilationContext, dimension: str) -> str:
    """REQ-1322: a metric query with ``dimension`` chosen or no longer chosen: the select list
    and GROUP BY change, every other clause as written."""
    error = parse_error(sql)
    if error is not None:
        raise CanvasEditRefused(error["message"])
    start, end, tokens = _first_statement(sql)
    tree = _parse(sql[start:end])
    if not isinstance(tree, exp.Select) or (
        _metric_of(tree, _relations(tree, context_table_map(ctx))) is None
    ):
        raise CanvasEditRefused("a dimension is chosen on a metric query")
    if not _grouped_by_dimensions(tree):
        raise CanvasEditRefused(
            "the statement groups by more than its chosen dimensions; edit this in the SQL"
        )
    layout = _layout(tokens)
    groups = tree.args.get("group")
    grouped = [] if groups is None else list(groups.expressions)
    if len(layout.items) != len(tree.expressions) or len(layout.groups) != len(grouped):
        raise CanvasEditRefused("the statement's clauses could not be located")
    node = _dimension(dimension)
    said = dimension.lower()
    chosen = [
        i
        for i, e in enumerate(tree.expressions)
        if _is_dimension(e) and _dimension_name(e).lower() == said
    ]
    in_group = [i for i, g in enumerate(grouped) if _dimension_name(g).lower() == said]
    if chosen:
        edits = _items_removed(layout, chosen)
        if len(in_group) == len(layout.groups) and in_group:
            edits.append((layout.before_group, layout.groups[-1][1], ""))
        elif in_group:
            edits += _items_removed(_Layout(items=layout.groups), in_group)
        return _splice(sql, edits)
    written = node.sql(dialect=DIALECT)
    values = [i for i, e in enumerate(tree.expressions) if _is_value(e)]
    if values:
        at = layout.items[values[0]][0]
        edits = [(at, at, f"{written}, ")]
    else:
        # No bare value to write it before: it goes last in the select list.
        at = layout.items[-1][1]
        edits = [(at, at, f", {written}")]
    if layout.groups:
        edits.append((layout.groups[-1][1], layout.groups[-1][1], f", {written}"))
    else:
        edits.append((layout.before_group, layout.before_group, f"\nGROUP BY {written}"))
    return _splice(sql, edits)


def _remove_statement(sql: str) -> str:
    """``sql`` without its first statement (and the ``;`` ending it); the rest as written."""
    start, end, _tokens = _first_statement(sql)
    after = end
    rest = sql[end:]
    stripped = rest.lstrip()
    if stripped.startswith(";"):
        after = end + (len(rest) - len(stripped)) + 1
        after += len(sql[after:]) - len(sql[after:].lstrip())
    return sql[:start] + sql[after:]
