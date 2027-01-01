# Copyright (c) 2026 Kenneth Stott
# Canary: ed4571f3-e956-4c5c-845c-4d4a0a922037
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A mutation kept in a Reversible environment's change log (REQ-1942).

The governed, admitted mutation is never run on the source. What it would write is read first,
through the one pipeline as the same role -- so the row filter and the environment's already kept
mutations apply -- under what the approval hook answered for the mutation, which is asked for once
and whose filter holds on every table read (REQ-203) -- and kept in the table's change log
(:mod:`provisa.core.env_changes`):

* INSERT: each row it supplies, as a new version of its key;
* UPDATE: each row its WHERE reaches, with its SET expressions applied, as a new version;
* DELETE: each key its WHERE reaches, as a deletion;
* TRUNCATE: one marker -- every row read before it is deleted (its admission requires the write
  right and no row filter on the table);
* MERGE: what each WHEN clause would do, read in clause order -- a matched row takes the first
  matched clause whose condition holds (an update as a new version, a delete as a deletion, DO
  NOTHING as nothing), an unmatched source row the first unmatched clause (an insert as a new
  version). One in which two source rows would write one target row is refused as PostgreSQL
  refuses it (SQLSTATE 21000), with nothing kept.

A table written this way needs a primary key, by which the versions are applied.
"""

# Requirements: REQ-203, REQ-1942

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlglot import exp

from provisa.compiler.cte_utils import lead_with
from provisa.core.pg_error import MERGE_WRITES_A_ROW_TWICE, PostgresError


@dataclass(frozen=True)
class KeptMutation:
    # The governed, admitted mutation as its tree (REQ-913): read here, never changed (a governed
    # statement kept for its repeats serves many).
    statement: exp.Expr
    table_id: int
    role_id: str
    params: list | None
    # REQ-203: the row rules the approval hook's filter gave the mutation, by table; None where it
    # added none. ``statement`` holds the target's alone: its reads are governed with them all.
    approval_rules: Mapping[int, Any] | None = None
    # The session variables the mutation's caller gave out of band; None: the role's own.
    session_vars: dict[str, str] | None = None


#: A read that says what a write gives: its statement (None: nothing to read), the kept op, the
#: columns it gives.
_Read = tuple[exp.Expr | None, str, list[str]]


#: What the read of a MERGE's matched rows gives each key column of the target row as it stood by, a
#: number after it: a SET may give the row another key. No source column is registered under one
#: (``domain_policy.OWN_RELATIONS``).
_MATCHED_KEY = "_provisa_merge_key"


def _matched_keys(key: list[str]) -> list[str]:
    return [f"{_MATCHED_KEY}{n}" for n in range(len(key))]


def _named(name: str) -> exp.Identifier:
    return exp.to_identifier(name, quoted=True)


def _given(columns: list[str], sets: dict[str, exp.Expr], table: str | None = None) -> list:
    """Each column as the write leaves it: its SET value under its name, or the column as it is."""
    return [
        exp.alias_(sets[c].copy(), _named(c))
        if c in sets
        else exp.column(_named(c), table=None if table is None else _named(table))
        for c in columns
    ]


def _filtered(select: exp.Select, where: exp.Expr | None) -> exp.Select:
    if where is not None:
        select.set("where", where.copy())
    return select


def _reads(tree: Any, columns: list[str], key: list[str]) -> _Read:
    """The read that says what ``tree`` writes: (its statement, the kept op, the columns it
    gives)."""
    from provisa.core.env_changes import DELETE, TRUNCATE, UPSERT

    if tree.args.get("from_") or tree.args.get("using"):
        raise PermissionError(
            f"{tree.key.upper()} ... {'USING' if tree.args.get('using') else 'FROM'} is not kept in "
            "an environment's change log; name the rows it writes in a query in its WHERE"
        )
    for part, named in (("order", "ORDER BY"), ("limit", "LIMIT")):
        if tree.args.get(part):
            raise PermissionError(
                f"{tree.key.upper()} ... {named} is not kept in an environment's change log; name "
                "the rows it writes in a query in its WHERE"
            )
    if isinstance(tree, exp.TruncateTable):
        return None, TRUNCATE, []  # one marker: nothing to read
    if isinstance(tree, exp.Insert):
        target = tree.this
        listed = [c.name for c in target.expressions] if isinstance(target, exp.Schema) else columns
        missing = [k for k in key if k not in listed]
        if missing:
            raise PermissionError(
                "a kept INSERT names every key column, so its row can be applied by its key: "
                + ", ".join(missing)
            )
        alias = exp.TableAlias(this=exp.to_identifier("__v"), columns=[_named(c) for c in listed])
        rows = exp.Subquery(this=tree.expression.copy(), alias=alias)
        return exp.select("*").from_(rows), UPSERT, listed
    if isinstance(tree, exp.Update):
        sets = {e.this.name: e.expression for e in tree.expressions}
        unknown = sorted(set(sets) - set(columns))
        if unknown:
            raise PermissionError(f"UPDATE sets no column of the table: {', '.join(unknown)}")
        select = exp.Select(expressions=_given(columns, sets)).from_(tree.this.copy())
        return _filtered(select, tree.args.get("where")), UPSERT, columns
    if isinstance(tree, exp.Delete):
        select = exp.Select(expressions=[exp.column(_named(k)) for k in key])
        select = select.from_(tree.this.copy())
        return _filtered(select, tree.args.get("where")), DELETE, key
    raise PermissionError(
        f"{type(tree).__name__.upper()} is not kept in an environment's change log; use INSERT, "
        "UPDATE, DELETE, MERGE or TRUNCATE"
    )


def _fails(condition: exp.Expr) -> exp.Expr:
    """That ``condition`` does not hold: it is false, or null."""
    held = exp.If(this=condition.copy(), true=exp.Literal.number(1))
    told = exp.Case(ifs=[held], default=exp.Literal.number(0))
    return exp.EQ(this=told, expression=exp.Literal.number(0))


def _merge_steps(tree: Any, columns: list[str], key: list[str]) -> list[_Read]:
    """The reads that say what a MERGE writes, one per WHEN clause, in clause order: (statement,
    kept op, columns it gives). The read of a matched clause gives its target row's key too, as it
    stood (:data:`_MATCHED_KEY`)."""
    from provisa.core.env_changes import DELETE, UPSERT

    target, source, on = tree.this, tree.args["using"], tree.args["on"]
    alias = target.alias_or_name
    stood = _matched_keys(key)
    matched_keys = [
        exp.alias_(exp.column(_named(k), _named(alias)), _named(name))
        for k, name in zip(key, stood, strict=True)
    ]
    steps: list[_Read] = []
    earlier: dict[bool, list[exp.Expr]] = {True: [], False: []}  # a row takes the first
    for when in tree.args["whens"].expressions:
        if when.args.get("source"):
            raise PermissionError(
                "MERGE ... WHEN NOT MATCHED BY SOURCE is not kept in an environment's change log"
            )
        matched = bool(when.args.get("matched"))
        condition = when.args.get("condition")
        holds = condition if condition is not None else exp.true()
        guard = exp.and_(
            exp.Paren(this=holds.copy()),
            *(_fails(c) for c in earlier[matched]),
        )
        earlier[matched].append(holds)
        then = when.args["then"]
        if matched:
            if not isinstance(then, exp.Update) and then.name.upper() == "DO NOTHING":
                continue
            joined = exp.select().from_(target.copy()).join(source.copy(), on=on.copy())
            joined = joined.where(guard)
            if isinstance(then, exp.Update):
                sets = {e.this.name: e.expression for e in then.expressions}
                unknown = sorted(set(sets) - set(columns))
                if unknown:
                    raise PermissionError(
                        f"MERGE sets no column of the table: {', '.join(unknown)}"
                    )
                joined.set("expressions", [*_given(columns, sets, alias), *matched_keys])
                steps.append((joined, UPSERT, [*columns, *stood]))
            else:  # DELETE
                keys = [exp.column(_named(k), table=_named(alias)) for k in key]
                joined.set("expressions", [*keys, *matched_keys])
                steps.append((joined, DELETE, [*key, *stood]))
            continue
        if not isinstance(then, exp.Insert):
            raise PermissionError("MERGE ... WHEN NOT MATCHED takes an INSERT")
        listed = [c.name for c in then.this.expressions] if then.this is not None else columns
        missing = [k for k in key if k not in listed]
        if missing:
            raise PermissionError(
                "a kept MERGE inserts every key column, so its row can be applied by its key: "
                + ", ".join(missing)
            )
        values = [
            exp.alias_(v.copy(), _named(c))
            for c, v in zip(listed, then.expression.expressions, strict=True)
        ]
        matching = exp.select(exp.Literal.number(1)).from_(target.copy()).where(on.copy())
        unmatched = exp.Not(this=exp.Exists(this=matching))
        select = exp.Select(expressions=values).from_(source.copy())
        conjuncts = guard.flatten(unnest=False) if isinstance(guard, exp.And) else [guard]
        steps.append((select.where(exp.and_(unmatched, *conjuncts)), UPSERT, listed))
    return steps


def _refuse_a_row_twice(found: list[tuple[str, list[dict[str, Any]]]], stood: list[str]) -> None:
    """Refuse a MERGE whose matched clauses write one target row for two source rows, as PostgreSQL
    does; the key each matched row was read with, under the names ``stood``, is taken out of it."""
    written: set[str] = set()
    for _op, rows in found:
        for row in rows:
            key = [row.pop(name) for name in stood if name in row]
            if not key:
                continue  # an insert's
            told = repr(key)  # a key may be of a type that does not hash (an array)
            if told in written:
                raise PostgresError(*MERGE_WRITES_A_ROW_TWICE)
            written.add(told)


def log_types(columns: Any, store: Any, state: Any) -> list[tuple[str, str]]:
    """The (stored name, IR type) of each column of a change log held in the state store ``store``:
    typed as that store lands it, a decimal with its declared size (REQ-826, A COPY KEEPS A
    DECIMAL'S SIZE). An embedding is typed as the engine's replica holds it (REQ-424): a read puts
    the log's rows and the replica's in one column, and PostgreSQL unites no JSON with a vector."""
    from provisa.federation.residency import landed_type

    return [
        (
            c["column_name"],
            landed_type(
                c["data_type"],
                state.federation_engine.dialect if c["embedding"] else store.capabilities.dialect,
                native_type=c["native_type"],
                embedding=c["embedding"],
            ),
        )
        for c in columns
    ]


async def keep(mutation: KeptMutation, state: Any) -> Any:
    """Keep ``mutation`` in its table's change log; the result a write gives: the rows affected."""
    from provisa.api.app import _rebuild_schemas
    from provisa.core import env_changes
    from provisa.core.environments import org_schema
    from provisa.core.request_context import active_env, require_current_org
    from provisa.executor.result import QueryResult
    from provisa.federation.replica_target import vector_text
    from provisa.pgwire._pipeline import _execute_plan
    from provisa.pgwire.own_statement import govern_own_statement

    table = next(t for t in state.tables if t["id"] == mutation.table_id)
    columns = [c["column_name"] for c in table["columns"]]
    key = [c["column_name"] for c in table["columns"] if c.get("is_primary_key")]
    if not key:
        raise PermissionError(
            f"{table['table_name']!r} declares no primary key, and a mutation kept in a "
            f"Reversible environment is applied by it"
        )
    tree = mutation.statement
    steps = (
        _merge_steps(tree, columns, key)
        if isinstance(tree, exp.Merge)
        else [_reads(tree, columns, key)]
    )
    for read, _op, _given in steps:
        if read is not None:
            lead_with(read, tree.args.get("with_"))  # REQ-039: each reads the write's own CTEs
    # Every read before any write: the statement sees the table as it stood.
    found: list[tuple[str, list[dict[str, Any]]]] = []
    for read, op, given in steps:
        rows: list[dict[str, Any]] = []
        if read is not None:
            # A view's own rules stand in it under governance's names: Provisa's own (REQ-266).
            # REQ-203: the mutation was asked for, and any filter the hook added to it holds on
            # every table read here.
            plan = await govern_own_statement(
                read,
                mutation.role_id,
                params=mutation.params,
                session_vars=mutation.session_vars,
                approved=True,
                approval_rules=mutation.approval_rules,
            )
            result = await _execute_plan(plan, state)
            rows = [dict(zip(given, r, strict=True)) for r in result.rows]
        found.append((op, rows))
    _refuse_a_row_twice(found, _matched_keys(key))
    types = log_types(table["columns"], state.tenant_db, state)
    typed = dict(types)
    as_text = [
        c["column_name"]
        for c in table["columns"]
        if c["embedding"] and typed[c["column_name"]] == "text"
    ]
    for _op, rows in found:
        for row in rows:
            row.update({c: vector_text(row[c]) for c in as_text if c in row})
    schema = org_schema(require_current_org(), active_env())
    first = mutation.table_id not in state._active_runtime().kept
    kept = 0
    async with state.tenant_db.acquire() as conn:
        for op, rows in found:
            kept += await env_changes.keep(
                conn, schema, mutation.table_id, types, op, rows, by=mutation.role_id
            )
    if first:
        # The table's reads now apply its log: rebuilt, so every compiled read reads through it.
        await _rebuild_schemas()
    return QueryResult(rows=[], column_names=[], rowcount=kept)
