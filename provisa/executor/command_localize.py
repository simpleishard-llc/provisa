# Copyright (c) 2026 Kenneth Stott
# Canary: b2e8c1a4-5f37-49d6-9c02-7a1e3d8f4b60
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Inline command localization for composed SQL (REQ-1159).

A registered command (tracked function) may appear INLINE in a larger SQL statement — joined,
sub-queried, or projected — not only as a standalone ``SELECT * FROM fn(args)``. A command is an
external/hosted relation the fed engine cannot plan, so it is LOCALIZED before routing: every command
call in the parsed tree is detected, executed once (via the one shared ``invoke_tracked_function``
executor, so governance + the REQ-1159 I/O contract are enforced identically to a direct call), and
its call site is rewritten to a local relation carrying the returned rows. The rest of the statement
then runs through the normal governed pipeline over that local relation.

Substitution is SIZE-ADAPTIVE: at or below ``inline_values_max_rows`` the rows inline as a typed
``VALUES`` list (portable, no engine state); above it the rows are handed to the engine as a
registered relation (scales, zero-copy) — the registration seam is injected so this module stays
pure/testable. Both forms yield the SAME typed, aliased relation, so everything downstream (routing,
governance, lineage) is substitution-agnostic.

Because a localized statement carries an inline local relation, it CANNOT be pushed whole to a remote
source; the caller forces local (engine) execution when :func:`localize_commands` reports a hit.
"""

from __future__ import annotations

import math
from collections.abc import Awaitable, Callable
from typing import cast

import sqlglot

from provisa.compiler.called_functions import name_means, written
from provisa.compiler.sql_literals import _NON_FINITE, UnencodableLiteral, literal_expr
from provisa.compiler.join_groups import put_in_place
from provisa.compiler.params import ParametersDoNotFit
from sqlglot import expressions as exp

from provisa.core.ir_types import to_physical

# Execute one command by name with positional-or-named args, returning its rows. Injected so this
# module never imports the dispatch stack directly (keeps it unit-testable with a fake executor).
CommandRunner = Callable[[str, dict], Awaitable[list[dict]]]

# Register a batch of rows as a named local relation for the active engine, returning the relation
# name to reference. Injected; only used on the large-set path.
RelationRegistrar = Callable[[str, list[dict], list[str]], Awaitable[str]]

_DEFAULT_VALUES_MAX_ROWS = 1000


def called_name(node: exp.Anonymous, command_names: frozenset[str] | dict) -> str | None:
    """The command a call ``node`` names, by its SQL command binding, or None. A call written
    qualified (``provisa.list_metrics()``, a system command's name, REQ-1008) names the command
    of the qualified name; one no command holds names the command of its bare name, as a call
    of a registered command reads with any qualifier. A name written without quotes names a
    command in any case, one in quotes exactly, as PostgreSQL reads a function's."""
    call = written(node)
    if call.schema is not None:
        for name in command_names:
            if name_means(name, f"{call.schema.name}.{call.name}", call.quoted):
                return name
    for name in command_names:
        if name_means(name, call.name, call.quoted):
            return name
    return None


def find_command_calls(tree: exp.Expr, command_names: frozenset[str]) -> list[exp.Table]:
    """Every table-position command call in ``tree`` — an ``exp.Table`` whose ``this`` is an
    ``exp.Anonymous`` naming a registered command (e.g. ``FROM enrich('x') e``).

    Detect-ALL (not first-match): a statement may compose several commands. Scalar-position calls
    (``SELECT fn(x)``) are NOT localized here — those remain the standalone direct-invocation path."""
    hits: list[exp.Table] = []
    for tbl in tree.find_all(exp.Table):
        inner = tbl.this
        if isinstance(inner, exp.Anonymous) and called_name(inner, command_names) is not None:
            hits.append(tbl)
    return hits


def refuse_agents_per_row(tree: exp.Expression, commands: dict[str, dict]) -> None:
    """REQ-2478: an agent is asked once for a statement, never once for each of its rows, as an
    external command is not (REQ-885). It is read in FROM with values the statement gives; a call
    in an expression, or with a column of another relation, is refused."""
    from provisa.agents.as_command import is_agent
    from provisa.api.errors import ApiError

    agents = frozenset(n for n, c in commands.items() if is_agent(c))
    if not agents:
        return
    once = {id(t.this) for t in find_command_calls(tree, agents)}
    for call in tree.find_all(exp.Anonymous):
        name = called_name(call, agents)
        if name is None or (id(call) in once and call.find(exp.Column) is None):
            continue
        raise ApiError(
            400,
            "agents.called_per_row",
            f"The agent {name!r} is asked once, never once for each row: call it on its own or in "
            f"FROM, with values and no column: SELECT * FROM {name}('...')",
            name=name,
        )


def _table_alias(tbl: exp.Table, index: int) -> str:
    """The alias the localized relation takes. A composed call is aliased (``fn(...) AS e``) so the
    query references its columns by that alias; a bare standalone call (``FROM fn(...)``) carries
    none, so a stable synthetic alias is minted — nothing references it in that case."""
    alias = tbl.args.get("alias")
    if alias is not None and alias.this:
        return alias.this.name
    return f"_cmd{index}"


def _placeholders(node: exp.Expr) -> list[exp.Parameter]:
    """The bound-value placeholders (``$N``) ``node`` holds."""
    return [p for p in node.find_all(exp.Parameter) if p.name.isdigit()]


def _bound_literal(placeholder: exp.Parameter, params: list | None) -> exp.Expression:
    """The value of ``params`` bound to ``placeholder`` (``$N``), as its literal. A value typed by
    its literal (a date) is its text: the argument it is given to has a type of its own."""
    number = int(placeholder.name)
    if params is None or not 1 <= number <= len(params):
        raise ParametersDoNotFit(f"placeholder ${number} has no value")
    literal = literal_expr(params[number - 1])
    return literal.this if isinstance(literal, exp.Cast) else literal


def bound_argument(node: exp.Expression, params: list | None) -> exp.Expression:
    """A call's argument ``node`` with each ``$N`` it holds as the literal of its bound value
    (REQ-913: bound on the tree, never written into the text); ``node`` itself when it holds none.

    ``CAST($N AS type)``, as a client types a value JSON carries as text, is that value: the
    command's argument is read as its own declared type. A query (a relation argument, REQ-1159)
    takes its values in place. Any other expression is refused: a command is given values, and
    its text would be taken for one."""
    if not _placeholders(node):
        return node
    if isinstance(node.unnest(), exp.Query):
        query = node.copy()
        for placeholder in _placeholders(query):
            placeholder.replace(_bound_literal(placeholder, params))
        return query
    value, to = node, None
    while isinstance(value, (exp.Cast, exp.Paren)):
        if to is None and isinstance(value, exp.Cast):
            to = value.to
        value = value.this
    if not isinstance(value, exp.Parameter):
        raise ParametersDoNotFit(
            f"a command's argument is a value: {node.sql(dialect='postgres')} computes one from "
            "a placeholder"
        )
    literal = _bound_literal(value, params)
    if to is not None and to.this in exp.DataType.TEXT_TYPES:
        # A number or a truth value cast to text is its text; a text, or null, is as it is.
        if isinstance(literal, exp.Boolean):
            return exp.Literal.string("true" if literal.this else "false")
        if isinstance(literal, exp.Neg):
            return exp.Literal.string("-" + literal.this.name)
        if isinstance(literal, exp.Literal):
            return exp.Literal.string(literal.name)
    return literal


def bind_call_arguments(tree: exp.Expr, command_names: frozenset[str], params: list) -> list | None:
    """``tree`` with each command call in it given its bound values (:func:`bound_argument`), in
    place, the placeholders left renumbered; answers the values they take, None for none. A
    command runs before the statement is governed, so its arguments are part of the statement,
    as a relation's time is (REQ-1163). ``params`` itself is answered, and ``tree`` unchanged, when
    no call takes a bound value."""
    given = [
        argument
        for call in find_command_calls(tree, command_names)
        for argument in call.this.expressions
        if _placeholders(argument)
    ]
    if not given:
        return params
    for argument in given:
        argument.replace(bound_argument(argument, params))
    # One value may be the call's and the statement's both: only those no placeholder is left
    # for are taken out.
    left = _placeholders(tree)
    used = sorted({int(p.name) for p in left})
    for placeholder in left:
        placeholder.set("this", exp.Literal.number(used.index(int(placeholder.name)) + 1))
    return [params[n - 1] for n in used] or None


def _arg_values(tbl: exp.Table) -> list:
    """Positional literal argument values of a command call (strings/numbers/bools/null)."""
    anon = tbl.this
    return [_literal(a) for a in anon.expressions]


def written_number(literal: exp.Literal) -> int | float:
    """The number a numeric literal writes."""
    try:
        return int(literal.this)
    except ValueError:
        return float(literal.this)


def _literal(node: exp.Expression):
    if isinstance(node, exp.Literal):
        if node.is_string:
            return node.this
        return written_number(node)
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal) and node.this.is_number:
        return -written_number(node.this)
    if isinstance(node, exp.Boolean):
        return bool(node.this)
    if isinstance(node, exp.Null):
        return None
    return node.sql()


# sqlglot dialect name -> SQLAlchemy dialect name for to_physical (they diverge: sqlglot 'postgres'
# is SQLAlchemy 'postgresql'). Same-named dialects (duckdb, mysql, sqlite) fall through unchanged.
_SA_DIALECT: dict[str, str] = {"postgres": "postgresql"}


def _literal_node(value, dialect: str) -> exp.Expression:
    """``value`` as a literal node rendered in ``dialect`` (REQ-913: built, never parsed). A
    binary value is a hex string where the dialect has one; one the dialect cannot hold is refused
    as :func:`sql_literal` refuses it."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        if dialect in ("trino", "duckdb"):
            return exp.HexString(this=bytes(value).hex())
        if dialect != "postgres":
            raise UnencodableLiteral(value, dialect, "binary values have no literal here")
    if isinstance(value, float) and not math.isfinite(value) and dialect not in _NON_FINITE:
        raise UnencodableLiteral(value, dialect, "a non-finite number has no literal here")
    return literal_expr(value)


def _cast_cell(value, ir_type: str | None, dialect: str) -> exp.Expression:
    """A single VALUES cell, cast to its IR type's physical form when known so the inline
    relation's column types are pinned (not left to the engine's literal inference)."""
    lit = _literal_node(value, dialect)
    if ir_type is None:
        return lit
    physical = to_physical(ir_type, _SA_DIALECT.get(dialect, dialect))
    return exp.Cast(this=lit, to=exp.DataType.build(physical, dialect=dialect))


def _relation_alias(alias: str, columns: list[str] | None = None) -> exp.TableAlias:
    return exp.TableAlias(
        this=exp.to_identifier(alias),
        columns=[exp.to_identifier(c) for c in columns] if columns is not None else None,
    )


def _values_source(
    rows: list[dict], alias: str, columns: list[str], types: dict[str, str], dialect: str
) -> exp.Expression:
    """Build a typed ``(VALUES …) AS alias(cols)`` relation node from executed rows.

    The FIRST row's cells are CAST to the declared IR types (physical form) to fix the relation's
    column types; later rows inherit them. Column order is the declared/first-row order."""
    tuples = [
        exp.Tuple(
            expressions=[
                _cast_cell(row.get(c), types.get(c) if i == 0 else None, dialect) for c in columns
            ]
        )
        for i, row in enumerate(rows)
    ]
    return exp.Values(expressions=tuples, alias=_relation_alias(alias, columns))


def _empty_source(
    alias: str, columns: list[str], types: dict[str, str], dialect: str
) -> exp.Expression:
    """An empty typed relation (zero returned rows): ``SELECT … WHERE FALSE`` projecting the declared
    columns, so the composed query still type-checks and yields no rows for this command."""
    projs = [exp.alias_(_cast_cell(None, types.get(c), dialect), c) for c in columns]
    body = exp.select(*projs).where(exp.false())
    return exp.Subquery(this=body, alias=_relation_alias(alias))


def _output_spec(command: dict, rows: list[dict]) -> tuple[list[str], dict[str, str]]:
    """(ordered column names, {col: ir_type}) for a command's output — from its declared
    ``output_columns`` contract (REQ-1159) when present, else inferred from the first returned row
    (names only, untyped)."""
    from provisa.core.void_command import is_void

    if is_void(command):
        raise ValueError(
            f"command {command.get('name')!r} is VOID (it declares no outputs): a call of it "
            "answers no columns, so it is no relation a statement reads from"
        )
    declared = command.get("output_columns")
    if declared:
        # REQ-1159 (amended 2026-11-25): the governed rows carry each column under the name
        # consumers query it by.
        from provisa.core.models import queried_name

        cols = [queried_name(c) for c in declared]
        types = {queried_name(c): c.get("type") for c in declared}
        return cols, types
    if rows:
        return list(rows[0].keys()), {}
    raise ValueError(
        f"command {command.get('name')!r} returned no rows and declares no output_columns — "
        "cannot determine the inline relation's columns (declare output_columns)"
    )


async def localize_commands(
    tree: exp.Expression,
    commands: dict[str, dict],
    run: CommandRunner,
    *,
    dialect: str = "duckdb",
    values_max_rows: int = _DEFAULT_VALUES_MAX_ROWS,
    register_relation: RelationRegistrar | None = None,
) -> bool:
    """Rewrite every inline command call in ``tree`` to a local relation, in place.

    Returns True when at least one command was localized (the caller must then force local execution:
    an inline local relation cannot be pushed to a remote source). Each command executes at most once
    per (name, args) within the statement — a repeated reference reuses the cached result. ``commands``
    maps command name → its registry dict (for the output contract). ``run`` executes a command via
    the shared governed executor. Large results (> ``values_max_rows``) go through ``register_relation``
    when supplied; without it, a large result still inlines as VALUES (correct, just larger SQL)."""
    hits = find_command_calls(tree, frozenset(commands))
    if not hits:
        return False
    # Cache the EXECUTED result per (name, args) — a command runs at most once per statement; each
    # call site then builds its own source node with that site's alias.
    cache: dict[tuple, tuple[list[dict], list[str], dict[str, str], str | None]] = {}
    names = frozenset(commands)
    for index, tbl in enumerate(hits):
        name = called_name(tbl.this, names)
        assert name is not None  # found by find_command_calls
        alias = _table_alias(tbl, index)
        arg_values = _arg_values(tbl)
        key = (name, tuple(arg_values))
        if key not in cache:
            args = {f"a{i}": v for i, v in enumerate(arg_values)}
            rows = await run(name, args)
            cols, types = _output_spec(commands[name], rows)
            rel: str | None = None
            if rows and register_relation is not None and len(rows) > values_max_rows:
                rel = await register_relation(name, rows, cols)
            cache[key] = (rows, cols, types, rel)
        rows, cols, types, rel = cache[key]
        if rel is not None:  # large: reference the registered relation, aliased
            source: exp.Expression = cast(exp.Expression, sqlglot.to_table(rel).as_(alias))
        elif not rows:
            source = _empty_source(alias, cols, types, dialect)
        else:
            source = _values_source(rows, alias, cols, types, dialect)
        put_in_place(tbl, source)
    return True
