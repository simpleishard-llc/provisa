# Copyright (c) 2026 Kenneth Stott
# Canary: bf17ffc0-d05f-48d8-a98d-8d20617e60f0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A session's own temporary tables (REQ-615, REQ-1926, REQ-1942).

The one exception to "nothing is defined through a query protocol": a session may create, write,
read and drop temporary tables of its own. They are not model objects, no other session sees
them, they end with the session, and a write into one is not a mutation -- it never reaches a
source or the environment's data.

A temporary table is held in the serving engine's store, in a schema of the session's own, so a
statement reads it beside governed tables through the one pipeline. This module is the session's
registry and the reading of a statement: what it does to a temporary table, as a governed SELECT
giving the rows it takes (run through the pipeline as the session's role, like any read) and what
is then done with them. :mod:`provisa.pgwire.temp_exec` does it.
"""

# Requirements: REQ-615, REQ-1926, REQ-1942

from __future__ import annotations

import functools
import hashlib
import json
import uuid
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field
from typing import Any, ParamSpec, TypeVar

import sqlglot
import sqlglot.expressions as exp
from sqlglot.errors import ParseError

from provisa.compiler.definitions import (
    _LEADING_COMMENTS_RE,
    _OPENS_TEMPORARY_TABLE_RE,
    NotAvailableHere,
)
from provisa.compiler.write_admission import refuse_reads_uncarried
from provisa.core.domain_policy import refuse_reserved_name


@dataclass
class TempTable:
    name: str
    columns: list[tuple[str, str]]  # (name, type as declared or inferred)
    # A SERIAL column's last value given (0 before the first): an INSERT that omits the column
    # takes the next, as PostgreSQL's sequence gives it. Never reused within the session.
    serials: dict[str, int] = field(default_factory=dict)


@dataclass
class TempSession:
    """One session's temporary tables. ``id`` names its schema in the store."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])
    tables: dict[str, TempTable] = field(default_factory=dict)
    # Whether its store schema exists: created with its first table, dropped when it ends.
    stored: bool = False
    # Advanced each time a table of it is created, dropped or reshaped, and each time a
    # statement writes its rows (INSERT, UPDATE, DELETE, COPY): what a statement or an answer
    # kept for the session was governed and read against. A principal's graph session advances
    # it once per statement that changed it (provisa.api.graph_session).
    generation: int = 0
    # What a layer keeps beside its tables for the session, by the layer's name (REQ-2176: the
    # session's ephemeral graph). It ends with the session.
    extensions: dict[str, Any] = field(default_factory=dict)
    # REQ-2176: a session no connection holds -- a principal's graph session, durable across
    # connections and workers. Its schema is no keeper's to renew or reap: its own retention
    # sweep (provisa.api.graph_session) drops it.
    kept: bool = False


_SESSION: ContextVar[TempSession | None] = ContextVar("temp_session", default=None)


def bind(session: TempSession) -> Token[TempSession | None]:
    """Make ``session`` the one the current context's statements belong to."""
    return _SESSION.set(session)


def unbind(token: Token[TempSession | None]) -> None:
    _SESSION.reset(token)


@contextmanager
def outside_sessions() -> Iterator[None]:
    """The block reads no session's temporary tables: what it resolves is the model's -- a view's
    definition, the same for every reader -- whichever session's statement started it."""
    token = _SESSION.set(None)
    try:
        yield
    finally:
        _SESSION.reset(token)


_P = ParamSpec("_P")
_T = TypeVar("_T")


def in_no_session(
    work: Callable[_P, Coroutine[Any, Any, _T]],
) -> Callable[_P, Coroutine[Any, Any, _T]]:
    """The decorated coroutine function runs :func:`outside_sessions`, whoever started it."""

    @functools.wraps(work)
    async def run(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        with outside_sessions():
            return await work(*args, **kwargs)

    return run


def current() -> TempSession | None:
    return _SESSION.get()


def names() -> frozenset[str]:
    """The temporary tables the current session holds."""
    session = _SESSION.get()
    return frozenset(session.tables) if session is not None else frozenset()


def slot_key() -> list[tuple[str, str]]:
    """What sets a statement governed in the current session apart from the same words governed
    anywhere else: nothing while the session holds no temporary table, else the session and the
    state of its tables."""
    session = _SESSION.get()
    if session is None or not session.tables:
        return []
    return [("provisa.temp_session", f"{session.id}:{session.generation}")]


def plan_key() -> list[tuple[str, str]]:
    """What sets a statement's governed plan in the current session apart from the same words
    governed anywhere else: nothing while the session holds no temporary table, else the session
    (its store schema, the address its tables are read at) and each table's name and columns.

    A plan reads the tables by address and shape, never their rows, so -- unlike a cached answer,
    keyed by :func:`slot_key` -- it is not keyed by the generation: a principal's graph session
    advances that on every write and begins at a new one after each clear (REQ-2176), and keyed
    by it every read after a write was governed again though its tables were shaped as before."""
    session = _SESSION.get()
    if session is None or not session.tables:
        return []
    shapes = sorted((t.name, [list(c) for c in t.columns]) for t in session.tables.values())
    digest = hashlib.sha256(json.dumps(shapes).encode()).hexdigest()[:32]
    return [("provisa.temp_session", f"{session.id}:{digest}")]


def reads(tree: Any) -> bool:
    """Whether ``tree`` names one of the session's temporary tables."""
    held = names()
    return bool(held) and any(not t.db and t.name in held for t in tree.find_all(exp.Table))


@dataclass(frozen=True)
class Action:
    """What a statement does to a temporary table.

    ``select``: the governed SELECT whose rows it takes -- a CREATE ... AS SELECT's, an INSERT's
    source -- run through the pipeline as any read; a statement that takes none reads nothing.
    For an UPDATE or a DELETE (``rewrite``) it is the SELECT over the table itself giving every
    row of it as the statement leaves it, the table's columns in their order: the statement's own
    WHERE and SET expressions are in it, so whatever they read is read as the session's role,
    never with the platform's authority. ``marks_gone``: a DELETE's SELECT ends with one more
    column, whether the row is deleted.
    """

    kind: str  # create | insert | rewrite | drop
    name: str
    select: str
    columns: list[tuple[str, str]] | None = None  # declared (create) or named (insert)
    marks_gone: bool = False


#: A statement that takes no rows of its own still passes the pipeline as a read of nothing.
_NOTHING = "SELECT 1 AS n WHERE FALSE"


def _target(node: Any, what: str) -> tuple[str, list[Any]]:
    """The table a statement names and the column list it gives, refusing a qualified name."""
    table, given = (
        (node.this, list(node.expressions)) if isinstance(node, exp.Schema) else (node, [])
    )
    if not isinstance(table, exp.Table) or table.db or table.catalog:
        raise NotAvailableHere(
            f"{what}: a temporary table is named by its own name, with no schema"
        )
    return table.name, given


#: The parts of a write that are read when it is done to a temporary table. The write is rebuilt as
#: a SELECT of the rows it leaves, so a part not read here would be dropped and the statement
#: answered as done: one holding any other is refused (:func:`_refuse_unread`). ``hints`` and
#: ``only`` say how a table is read, and a temporary table is read one way.
_READ_PARTS: dict[type[exp.Expr], frozenset[str]] = {
    exp.Insert: frozenset({"this", "expression", "alternative", "ignore", "conflict", "exists"}),
    exp.Update: frozenset({"this", "expressions", "where"}),
    exp.Delete: frozenset({"this", "where"}),
    exp.Table: frozenset({"this", "alias", "hints", "only"}),
    exp.TableAlias: frozenset({"this"}),
}


def _refuse_unread(tree: exp.Insert | exp.Update | exp.Delete, target: exp.Table) -> None:
    """Refuse a write to temporary table ``target`` that holds a part not read here. A temporary
    table has no key, so no row offered to it is in conflict: OR IGNORE and ON CONFLICT DO NOTHING
    insert every row, and a form that replaces the row in conflict, or names the key, has nothing
    to go by."""
    alias = target.args.get("alias")
    held = [tree, target, *([alias] if isinstance(alias, exp.TableAlias) else [])]
    unread = {
        part
        for node in held
        for part, value in node.args.items()
        if value and part not in _READ_PARTS[type(node)]
    }
    if unread == {"tables"}:
        # DELETE t FROM t: the one table it names before FROM is the one it deletes from.
        named = tree.args["tables"]
        if len(named) == 1 and named[0] == exp.to_table(target.alias_or_name):
            unread.clear()
    read = not unread
    if isinstance(tree, exp.Insert):
        conflict = tree.args.get("conflict")
        if conflict is not None:
            action = conflict.args.get("action")
            read = (
                read
                and action is not None
                and action.name.upper() == "DO NOTHING"
                and not any(value for part, value in conflict.args.items() if part != "action")
            )
        # The other words (ABORT, FAIL, ROLLBACK) say what a conflict undoes, and there is none.
        read = read and str(tree.args.get("alternative") or "").upper() != "REPLACE"
        instead = (
            "it takes INSERT INTO ... VALUES or INSERT INTO ... SELECT, which adds rows; to "
            "replace rows, DELETE them first"
        )
    elif isinstance(tree, exp.Update):
        instead = "it takes UPDATE ... SET ... WHERE; a subquery in the WHERE reads other tables"
    else:
        instead = "it takes DELETE FROM ... WHERE; a subquery in the WHERE reads other tables"
    if not read:
        raise NotAvailableHere(
            f"temporary table {target.name} does not take this form of {tree.key.upper()}: {instead}"
        )


def _is_temporary(tree: exp.Create) -> bool:
    properties = tree.args.get("properties")
    return properties is not None and any(
        isinstance(p, exp.TemporaryProperty) for p in properties.expressions
    )


def action_of(sql: str) -> Action | None:
    """What ``sql`` does to a temporary table of the current session, or None when it does
    nothing to one -- then it is any other statement, and a definition among them is refused
    (provisa.compiler.definitions)."""
    session = _SESSION.get()
    held = names()
    # Told by its opening words before anything is parsed: the pipeline parses a statement once,
    # and every statement passes here.
    # REQ-913: walk-test -- the opening words, past leading comments, decide whether to parse.
    opening = _LEADING_COMMENTS_RE.sub("", sql, count=1)
    verb = opening.split(None, 1)[0].upper() if opening.strip() else ""
    if verb == "CREATE":
        # REQ-913: walk-test -- only CREATE TEMPORARY TABLE is read further.
        if not _OPENS_TEMPORARY_TABLE_RE.match(opening):
            return None
    elif verb not in ("INSERT", "UPDATE", "DELETE", "DROP") or not held:
        return None
    try:
        # REQ-913: client-statement -- the client's statement on a temporary table, read once;
        # its plan is the governed SELECT built from this tree (Action.select).
        tree = sqlglot.parse_one(sql, read="postgres")
    except ParseError:
        return None  # the pipeline's own parse says what is wrong with it
    if isinstance(tree, exp.Create):
        if str(tree.args.get("kind", "")).upper() != "TABLE" or not _is_temporary(tree):
            return None
        if session is None:
            raise NotAvailableHere(
                "CREATE TEMPORARY TABLE needs a session to belong to: send it on a connection, "
                "or in one request with the statements that use it"
            )
        name, given = _target(tree.this, "CREATE TEMPORARY TABLE")
        # The definition itself is no statement the V-rules judge (REQ-266); its SELECT is.
        refuse_reserved_name("Temporary table", name)
        refuse_reserved_name("Column", *(c.name for c in given))
        if name in held:
            raise ValueError(f"temporary table {name!r} already exists in this session")
        if tree.expression is not None:
            if given:
                raise NotAvailableHere(
                    "CREATE TEMPORARY TABLE ... AS takes its columns from the SELECT"
                )
            return Action("create", name, tree.expression.sql(dialect="postgres"))
        columns = [
            (c.name, c.args["kind"].sql(dialect="postgres"))
            for c in given
            if isinstance(c, exp.ColumnDef) and c.args.get("kind") is not None
        ]
        if not columns or len(columns) != len(given):
            raise NotAvailableHere(
                f"CREATE TEMPORARY TABLE {name}: give each column a name and a type, or AS SELECT"
            )
        return Action("create", name, _NOTHING, columns)
    if isinstance(tree, exp.Drop):
        if str(tree.args.get("kind", "")).upper() != "TABLE":
            return None
        dropped = [t for t in tree.find_all(exp.Table)]
        if len(dropped) == 1 and not dropped[0].db and dropped[0].name in held:
            return Action("drop", dropped[0].name, _NOTHING)
        return None
    if isinstance(tree, exp.Insert):
        target = tree.this.this if isinstance(tree.this, exp.Schema) else tree.this
        if not isinstance(target, exp.Table) or target.db or target.name not in held:
            return None
        name, given = _target(tree.this, "INSERT")
        source = tree.expression
        if source is None or tree.args.get("returning") is not None:
            raise NotAvailableHere(f"INSERT INTO {name}: give VALUES or a SELECT, no RETURNING")
        _refuse_unread(tree, target)
        table = session.tables[name] if session is not None else None
        assert table is not None  # ``name in held`` says the session holds it
        named = [c.name for c in given] or [c for c, _ in table.columns]
        unknown = [c for c in named if c not in {col for col, _ in table.columns}]
        if unknown:
            raise ValueError(f"temporary table {name!r} has no column {unknown[0]!r}")
        if isinstance(source, exp.Values):
            rows = source.copy()
            rows.set(
                "alias",
                exp.TableAlias(
                    this=exp.to_identifier("v"),
                    columns=[exp.to_identifier(c, quoted=True) for c in named],
                ),
            )
            select = exp.select(exp.Star()).from_(rows).sql(dialect="postgres")
        else:
            select = source.sql(dialect="postgres")
        return Action("insert", name, select, [(c, "") for c in named])
    if isinstance(tree, (exp.Update, exp.Delete)):
        target = tree.this
        if not isinstance(target, exp.Table) or target.db or target.name not in held:
            return None
        if target.args.get("joins") or any(
            tree.args.get(part) for part in ("from_", "using", "order", "limit")
        ):
            raise NotAvailableHere(
                f"{tree.key.upper()} of temporary table {target.name}: no FROM, USING, JOIN, "
                "ORDER BY or LIMIT; a subquery in the WHERE reads other tables"
            )
        name = target.name
        if tree.args.get("returning") is not None or tree.args.get("from_") is not None:
            raise NotAvailableHere(
                f"{tree.key.upper()} of temporary table {name}: no FROM and no RETURNING"
            )
        _refuse_unread(tree, target)
        assert session is not None
        where = tree.args.get("where")
        condition = where.this if where is not None else exp.true()
        refuse_reads_uncarried(tree)
        columns = [c for c, _ in session.tables[name].columns]

        def taken() -> exp.Expr:
            """``COALESCE((<condition>), FALSE)``: whether the statement takes a row."""
            return exp.func("COALESCE", exp.paren(condition.copy()), exp.false())

        # The table as the statement names it, its alias with it: its expressions name it so.
        if isinstance(tree, exp.Delete):
            gone = "__gone"
            while gone in columns:
                gone += "_"
            items: list[exp.Expr] = [exp.column(c, quoted=True) for c in columns]
            items.append(exp.alias_(taken(), gone, quoted=True))
        else:
            assigned = {
                e.this.name: e.expression
                for e in tree.expressions
                if isinstance(e, exp.EQ) and isinstance(e.this, exp.Column)
            }
            if len(assigned) != len(tree.expressions):
                raise NotAvailableHere(f"UPDATE {name}: each assignment is column = expression")
            unknown = [c for c in assigned if c not in columns]
            if unknown:
                raise ValueError(f"temporary table {name!r} has no column {unknown[0]!r}")
            items = [
                exp.alias_(
                    exp.Case(
                        ifs=[exp.If(this=taken(), true=exp.paren(assigned[c].copy()))],
                        default=exp.column(c, quoted=True),
                    ),
                    c,
                    quoted=True,
                )
                if c in assigned
                else exp.column(c, quoted=True)
                for c in columns
            ]
        select = exp.select(*items).from_(target.copy()).sql(dialect="postgres")
        return Action("rewrite", name, select, marks_gone=isinstance(tree, exp.Delete))
    return None
