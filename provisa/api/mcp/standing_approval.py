# Copyright (c) 2026 Kenneth Stott
# Canary: 7d2e9f14-3b68-4c05-9a71-e84f06c5d2b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An agent acting under the approval a person gave it (REQ-2471; the text and what is kept are
``agents.approvals``).

:func:`act` makes one change as the person, through the pipeline and the governed dispatch every
call of theirs goes through, audited as theirs with the agent as its source. :func:`run_unattended`
is one run of the agent that a trigger started, in the same chat engine: it acts for the person of
the trigger, in the roles of the approval, as far as they hold them now, and does nothing without
one.
"""

# Requirements: REQ-2471, REQ-2054, REQ-1263

from __future__ import annotations

import contextlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Set
from contextvars import ContextVar
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, NamedTuple

from provisa.agents import approvals
from provisa.agents.approvals import Action, Approval, ModelVersion, Standing
from provisa.api.governed_model import SAVED_AT_ONCE, model_in_force
from provisa.nl.scope import Scope

if TYPE_CHECKING:
    from provisa.agents.chat_page import AgentTurn
    from provisa.auth.models import AuthIdentity

log = logging.getLogger(__name__)

#: The model calls one unattended run may take. Nobody is there to say go on, so it is more than a
#: message of a conversation has.
_ROUNDS = 24


class NoApproval(PermissionError):
    """An agent would act by itself with no approval of the person's in force."""


class TableNotRead(PermissionError):
    """An agent trigger fired on a table its person's role does not read: the run does not start
    (REQ-2471, review 6, N6)."""


class RunFailed(RuntimeError):
    """A run a trigger started did not finish. Why is kept with what the agent did, for its person
    and withheld as its words are; the trigger's record, shown to everyone who sees the trigger,
    says only this (REQ-2471, review 5, N4)."""


class NotKept(RuntimeError):
    """What an action's row was to keep, the rows it touches or how it ended, could not be kept.
    The store's refusal quotes what it was given, rows the person's role read, so it is told,
    kept and logged by this fixed text alone (REQ-2471, review 8, B2)."""


@dataclass(frozen=True)
class UnattendedRun:
    """A run a trigger started: the agent it is of, how it stands with its person's approval, the
    role it acts as and what stands for its request."""

    agent: str
    standing: Standing
    role: str
    request: Any


#: The run a trigger started that the work at hand is part of, None outside one. Bound, as the
#: person is, for all the run does: an agent it calls, by whatever language, is held to it too
#: (REQ-2471, REQ-2478).
_RUN: ContextVar[UnattendedRun | None] = ContextVar("provisa_unattended_run", default=None)


@contextlib.contextmanager
def _at_work(run: UnattendedRun) -> Iterator[None]:
    token = _RUN.set(run)
    try:
        yield
    finally:
        _RUN.reset(token)


def in_unattended_run() -> bool:
    """Whether the work at hand is part of a run a trigger started."""
    return _RUN.get() is not None


def source_of(agent: str) -> str:
    """What the audit log names as the source of what an agent does under an approval."""
    return f"agent:{agent}"


def roles_named(state: Any, role: str) -> tuple[str, ...]:
    """The roles a request acting as ``role`` names: a meta-role's members, and the derived roles
    (REQ-2057) it is qualified by."""
    from provisa.security.meta_role import acting_roles, is_meta_role_id

    qualifiers = state.meta_qualifiers.get(role, ()) if is_meta_role_id(role) else ()
    return tuple(dict.fromkeys((*acting_roles(state, role), *qualifiers)))


async def standing_of(state: Any, agent: str, person: str, role: str) -> Standing:
    """How a conversation of ``person``, acting as ``role``, stands with their approval."""
    async with state.model_db.acquire() as conn:
        held = await approvals.given(conn, agent, person)
    if held is not None and not held.in_force_for(roles_named(state, role)):
        held = None
    if held is None:
        return Standing(None)
    # REQ-2471 (review 5, B2): how the role reads, before the turn's first read; what the turn
    # keeps is shown again only if it reads the same when kept (:func:`kept_read_as`).
    return Standing(held, read_as=reads_as_every(state, role), model_at=model_now(state))


# -- one change ------------------------------------------------------------------------------------


class RowsNotKept(ValueError):
    """A write whose touched rows cannot all be read and kept first: it does not run."""


#: The parts of a statement that leave which existing rows it touches to its target and its WHERE.
#: A write with any other part (a join, a limit, an order) is refused: its rows are not derived.
_UPDATE_PARTS = frozenset({"this", "expressions", "where", "with_", "returning"})
_DELETE_PARTS = frozenset({"this", "where", "with_", "returning"})
_INSERT_PARTS = frozenset(
    {"this", "expression", "returning", "with_", "conflict", "overwrite", "where", "alternative"}
)


def _parts(node: Any) -> set[str]:
    return {k for k, v in node.args.items() if v not in (None, False, [])}


def _refused(statement: str, why: str) -> RowsNotKept:
    return RowsNotKept(
        f"this statement {why}, so the rows it touches cannot be read first and kept: it does not "
        f"run. Give it as an UPDATE or a DELETE of one table with a WHERE, or as a plain INSERT "
        f"({statement})"
    )


def _touched(statement: Any) -> tuple[Any, Any] | None:
    """The table ``statement`` (one parsed, quoted statement) changes rows of that exist, and its
    WHERE (None: every row): None when it touches no row that exists. :class:`RowsNotKept` when
    they cannot be told from it, or the write cannot be held to the rows read first
    (:func:`pinned`)."""
    from sqlglot import exp

    writes = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.TruncateTable)
    shown = statement.sql(dialect="postgres")[:200]
    if any(node is not statement for node in statement.find_all(*writes)):
        raise _refused(shown, "holds a write inside another statement")
    target: Any = None
    where: Any = None
    if isinstance(statement, exp.Merge):
        raise _refused(shown, "is a MERGE")
    if isinstance(statement, exp.Update):
        if extra := _parts(statement) - _UPDATE_PARTS:
            raise _refused(shown, f"has {', '.join(sorted(extra))}")
        target, where = statement.this, statement.args.get("where")
    elif isinstance(statement, exp.Delete):
        if extra := _parts(statement) - _DELETE_PARTS:
            raise _refused(shown, f"has {', '.join(sorted(extra))}")
        target, where = statement.this, statement.args.get("where")
    elif isinstance(statement, exp.TruncateTable):
        # REQ-2471 (lead decision 2026-12-26): a write runs held to the keys its read returned,
        # and a TRUNCATE takes no condition to hold it by.
        raise _refused(shown, "empties its table with no condition to hold it to the rows read")
    elif isinstance(statement, exp.Insert):
        if extra := _parts(statement) - _INSERT_PARTS:
            raise _refused(shown, f"has {', '.join(sorted(extra))}")
        conflict = statement.args.get("conflict")
        if conflict is not None:
            action = conflict.args.get("action")
            nothing = action is not None and action.name.upper() == "DO NOTHING"
            if conflict.args.get("expressions") or conflict.args.get("duplicate") or not nothing:
                raise _refused(shown, "updates the rows it conflicts with")
        if str(statement.args.get("alternative") or "").upper() == "REPLACE":
            raise _refused(shown, "replaces the rows it conflicts with")
        if statement.args.get("overwrite") or statement.args.get("where") is not None:
            # INSERT OVERWRITE replaces every row of its table, INSERT ... REPLACE WHERE the rows
            # that hold its condition: neither can be held to the rows read first.
            raise _refused(shown, "replaces existing rows, which cannot be held to the rows read")
        return None
    elif isinstance(statement, (exp.Query, exp.Values)) or (
        isinstance(statement, exp.Command) and str(statement.this).upper() == "CALL"
    ):
        # A query, and a command called, touch rows only through the governed dispatch of a
        # command, which keeps its own record.
        return None
    else:
        raise _refused(shown, "is not an INSERT, an UPDATE, a DELETE or a query")
    if not isinstance(target, exp.Table):
        raise _refused(shown, "does not name one table it changes")
    led = statement.args.get("with_")
    if (
        not target.db
        and led is not None
        and any(cte.alias_or_name.lower() == target.name.lower() for cte in led.expressions)
    ):
        # The read would read the CTE of the table's name, and the write the table.
        raise _refused(shown, f"names a CTE {target.name!r} as its table is named")
    from provisa.transpiler.function_macros import is_volatile

    if any(part is not None and is_volatile(part) for part in (where, led)):
        # REQ-2471 (review 3): a condition that answers otherwise each time it is evaluated picks
        # other rows when the write runs than when its rows were read.
        raise _refused(shown, "picks its rows by a value that differs each time it is evaluated")
    return target, where


def touched_read(statement: Any) -> str | None:
    """The SELECT of the rows that exist which ``statement`` (one parsed, quoted statement)
    touches: built from the statement itself, its target table and its WHERE, never given by the
    agent. None when it touches no row that exists. :class:`RowsNotKept` when they cannot be told
    from it."""
    from sqlglot import exp

    touched = _touched(statement)
    if touched is None:
        return None
    target, where = touched
    read = exp.Select(expressions=[exp.Star()]).from_(target.copy())
    if where is not None:
        read.set("where", where.copy())
    if statement.args.get("with_") is not None:
        read.set("with_", statement.args["with_"].copy())
    # Written without the statement's comments: a comment can ask the pipeline for a cached
    # answer or a route (compiler.directives), and this read is of the rows as they are.
    return read.sql(dialect="postgres", identify=True, normalize_functions=False, comments=False)


def registered_key(gov: Any, tables: Any, target: Any) -> tuple[tuple[str, str], ...]:
    """The names a read of ``target`` (the table a write changes) answers its registered key under,
    each with its column's registered type, for the role ``gov`` (its governance context) was
    built for; ``tables`` are the registered tables (``state.tables``). :class:`RowsNotKept` when
    the table has no registered key, or the role does not read every column of it as it is stored
    (hidden, masked or faked, or read otherwise by a member of a meta-role): the write cannot be
    held to the rows its read returns (REQ-2471, lead decision 2026-12-26)."""
    from provisa.api.mcp.column_state import column_state
    from provisa.compiler.naming import table_id_of
    from provisa.compiler.rls import PLAIN
    from provisa.compiler.stage2 import exposed_names

    name = target.sql(dialect="postgres")
    tid = table_id_of(target, gov.table_map)
    if tid is None:
        raise RowsNotKept(f"{name} is not a registered table: the write does not run")
    [table] = [t for t in tables if t["id"] == tid]
    key = [c["column_name"] for c in table["columns"] if c["is_primary_key"]]
    if not key:
        raise RowsNotKept(
            f"{name} has no registered key, so the write cannot be held to the rows read first: "
            "it does not run. Its key is registered on the table's page"
        )
    members = gov.member_reads.get(tid)

    def as_stored(column: str) -> bool:
        if column_state(gov, tid, column) != "plain":
            return False
        if members is None:
            return True
        treatment = members.resolved(column)
        return treatment is not None and treatment[0] == PLAIN

    otherwise = [k for k in key if not as_stored(k)]
    if otherwise:
        raise RowsNotKept(
            f"the role does not read the key of {name} as it is stored ({', '.join(otherwise)}), "
            "so the write cannot be held to the rows read first: it does not run"
        )
    exposed = exposed_names(gov, tid)
    types = dict(gov.all_columns[tid])
    return tuple((exposed[k], types[k]) for k in key)


def _read_how(gov: Any, tid: int, values: Mapping[str, str]) -> str:
    """How the role ``gov`` (its governance context) was built for reads the registered table
    ``tid``: the role, its row rule and the session ``values`` it reads, the person's entitlement
    mask over it (REQ-2219), and each column served, masked or hidden and how."""
    import hashlib

    from sqlglot import exp

    from provisa.core.session_terms import settings_named
    from provisa.transpiler.metadata_settings import setting_expr

    rule = gov.rls_rules.get(tid)
    # A table governance knows no columns of has none, as governance itself reads it (stage2).
    columns = [name for name, _type in gov.all_columns.get(tid, ())]
    members = gov.member_reads.get(tid)
    mask = gov.entitlement_mask
    # REQ-1682 (review 5, N5): the values a rule reads are the person's attributes as bound now;
    # only those it reads, so a value no rule reads (a token's own claims) changes nothing.
    rules = [*([] if rule is None else [rule]), *([] if members is None else members.flags)]
    read = sorted({name for r in rules for name in settings_named(r)})
    # REQ-2471 (review 6, N8): a catalog view's row rule reads the role's meta row scope
    # (metadata_settings.in_scope), told to the statement from gov.meta_scope and from no session
    # value. Only such a rule's table reads it: a table registered since, which moves the scope,
    # changes how no other table reads.
    told_scope = setting_expr("scope").this
    reads_scope = any(node == told_scope for r in rules for node in r.find_all(exp.Anonymous))
    how = {
        "values": {name: values.get(name) for name in read},
        "entitled": None
        if mask is None or mask.full or not mask.knows_table(tid)
        else sorted(c for c in columns if mask.has_column(tid, c)),
        "role": gov.role_id,
        "rows": None if rule is None else rule.sql(dialect="postgres"),
        "served": None
        if gov.visible_columns.get(tid) is None
        else sorted(gov.visible_columns[tid]),
        "governed": tid in gov.visible_columns,
        "meta_scope": gov.meta_scope if reads_scope else None,
        "masks": {c: repr(gov.masking_rules.get((tid, c))) for c in columns},
        "members": None
        if members is None
        else {
            "rows": [f.sql(dialect="postgres") for f in members.flags],
            "columns": repr(sorted(members.columns.items())),
        },
    }
    return hashlib.sha256(json.dumps(how, sort_keys=True, default=str).encode()).hexdigest()


def _values(state: Any, role: str) -> dict[str, str]:
    """The session values a row rule of ``role`` resolves against now (REQ-1682)."""
    from provisa.core.request_context import session_vars_for

    return session_vars_for(state.roles.get(role))


def _reads_as_of(gov: Any, tids: set[int] | None, values: Mapping[str, str]) -> str:
    """The role ``gov`` is built for, and how it reads each table of ``tids`` (every table it
    reads when None), by each name the table is registered under."""
    hows: dict[int, str] = {}
    tables: dict[str, str] = {}
    for name, tid in gov.table_map.items():
        if tids is None or tid in tids:
            if tid not in hows:
                hows[tid] = _read_how(gov, tid, values)
            tables[name] = hows[tid]
    return json.dumps({"role": gov.role_id, "tables": tables}, sort_keys=True)


def reads_as(state: Any, role: str, gov: Any, target: Any) -> str:
    """How ``role``, whose governance context is ``gov``, reads ``target``, a registered table.
    Kept with what a write on it did, its earlier values and its words, they are shown again only
    to a read that is the same (REQ-2471, reviews 3 and 4)."""
    from provisa.compiler.naming import table_id_of

    tid = table_id_of(target, gov.table_map)
    if tid is None:
        raise RowsNotKept(f"{target.sql(dialect='postgres')} is not a registered table")
    return _reads_as_of(gov, {tid}, _values(state, role))


def reads_as_every(state: Any, role: str) -> str:
    """How ``role`` reads every table it reads: kept with what an agent says or does that names
    no one table (its closing words, a question, a command), whose words may quote any of them
    (REQ-2471, review 4)."""
    return _reads_as_of(_governance(state, role), None, _values(state, role))


class Reading(NamedTuple):
    """How a role reads every table it reads (:func:`reads_as_every`), and the id of the table
    each name is of, read from one governance context. ``with_behind``: tables by id, and those
    their rows come from: behind a view answered from its stored rows, or copied to an entity's.
    ``moved``: whether the model is another by now than the one it was read from, so that a view
    may have been read over tables ``with_behind`` does not know."""

    read_as: str
    ids: Mapping[str, int]
    with_behind: Callable[[Set[int]], Set[int]]
    moved: Callable[[], bool]


def reading_of(state: Any, role: str) -> Reading:
    """``role``'s :class:`Reading` now."""
    from provisa.mv.view_read import tables_copied_behind, views_behind

    model_at = model_now(state)  # before anything is read from it
    gov = _governance(state, role)
    views = state.view_sql_map

    def with_behind(read: Set[int]) -> Set[int]:
        found = read | views_behind(read, views, state, gov)
        return found | tables_copied_behind(found, views, state, gov)

    return Reading(
        _reads_as_of(gov, None, _values(state, role)),
        dict(gov.table_map),
        with_behind,
        lambda: model_now(state) != model_at,
    )


def model_now(state: Any) -> ModelVersion:
    """The model's version now: this process's start, its schema generation, which every rebuild
    of the model moves on and never back (``app.next_schema_version``), and the ``build`` stamp
    each part of SAVED_AT_ONCE was last saved at in the model in force. A save puts those parts
    in force at once, without a rebuild (``OrgRuntime.save_read``), and its stamp only moves on:
    lists loosened and restored before the rebuild move the version all the same (review 7,
    N7-bis)."""
    saved = model_in_force(state).saved_at
    return (
        str(state.schema_boot_id),
        int(state.schema_version),
        tuple(sorted((part, stamp) for part, stamp in saved.items() if part in SAVED_AT_ONCE)),
    )


def kept_read_as(state: Any, role: str, standing: Standing) -> str | None:
    """The ``read_as`` to keep what a turn of ``standing`` says or does with: how ``role`` reads
    now, when that is how it read before the turn's first read (``standing.read_as``) and the
    model has not been rebuilt since (``standing.model_at``); None, which withholds it, when a
    rule, a mask or a value changed in between, whichever way, or the model was rebuilt, as a rule
    loosened and restored inside the turn leaves the fingerprint as it was (REQ-2471, review 5,
    B2; review 6, N7)."""
    now = reads_as_every(state, role)
    return now if now == standing.read_as and model_now(state) == standing.model_at else None


def reads_table(state: Any, role: str, table: str) -> bool:
    """Whether ``role`` reads the registered ``table`` ("source_id.schema.table"): it is among the
    tables its governance maps, and not with every column withheld. An agent trigger is saved
    only on a table its person's role reads (REQ-2471, review 5, B1)."""
    [tid] = [
        t["id"]
        for t in state.tables
        if f"{t['source_id']}.{t['schema_name']}.{t['table_name']}" == table
    ] or [None]
    if tid is None:
        return False
    gov = _governance(state, role)
    return tid in gov.table_map.values() and gov.visible_columns.get(tid) != frozenset()


def read_the_same(state: Any, role: str) -> Callable[[str | None], bool]:
    """Whether ``role`` reads every table a kept ``read_as`` (:func:`reads_as`,
    :func:`reads_as_every`) names as it was read then: only then is what was kept with it shown to
    it. A table it reads now that it did not then changes nothing; one it no longer reads
    withholds it. The role's governance is built once for every ``read_as`` asked of it."""
    try:
        gov = _governance(state, role)
    except (KeyError, PermissionError) as unread:
        # A role with no surface reads nothing as it was read: everything kept is withheld.
        log.info("what an agent kept is withheld from %s: %s", role, unread)
        return lambda _read_as: False
    values = _values(state, role)
    hows: dict[str, str | None] = {}

    def how(name: str) -> str | None:
        if name not in hows:
            tid = gov.table_map.get(name)
            hows[name] = None if tid is None else _read_how(gov, tid, values)
        return hows[name]

    def same(read_as: str | None) -> bool:
        if read_as is None:
            # Kept with no record of how it was read: it is not known to be read the same.
            return False
        then = json.loads(read_as)
        return gov.role_id == then["role"] and all(
            how(name) == was for name, was in then["tables"].items()
        )

    return same


def still_read_as(state: Any, role: str, read_as: str | None) -> bool:
    """:func:`read_the_same`, for one ``read_as``."""
    return read_the_same(state, role)(read_as)


def _governance(state: Any, role: str) -> Any:
    """``role``'s governance context: the one its statements are checked against."""
    from provisa.api.role_surface import built_surface
    from provisa.pgwire.governed_plan import role_governance

    return role_governance(state, built_surface(state.surfaces[role]), role)


def _literal(value: Any, data_type: str) -> Any:
    """A key's ``value`` as the read answered it (as JSON writes it: a decimal, a date or a time
    as its text, a UUID as itself), written back as a value of its column's ``data_type``."""
    from uuid import UUID

    from sqlglot import exp

    if value is None:
        raise RowsNotKept(
            "a row read has no key, so the write cannot be held to it: it does not run"
        )
    if isinstance(value, bool):
        return exp.Boolean(this=value)
    if isinstance(value, int):
        return exp.Literal.number(value)
    if isinstance(value, (str, float, UUID)):
        return exp.cast(exp.Literal.string(str(value)), exp.DataType.build(data_type, "postgres"))
    raise RowsNotKept(
        f"a key read as {type(value).__name__} ({value!r}) cannot hold the write to its row: it "
        "does not run"
    )


def pinned(sql: str, key: tuple[tuple[str, str], ...], rows: list[dict]) -> str:
    """``sql``, an UPDATE or a DELETE whose touched rows were read as ``rows``, held to them: its
    WHERE ANDed with their ``key`` (REQ-2471, lead decision 2026-12-26). It changes no row the
    read did not return, whatever its WHERE answers when it runs, and none that no longer holds
    its WHERE. :class:`RowsNotKept` when a row read has no key, or two rows one."""
    import sqlglot
    from sqlglot import exp

    statement = sqlglot.parse_one(sql, read="postgres")
    assert isinstance(statement, (exp.Update, exp.Delete)) and key  # _checked
    keys = [tuple(row[k] for k, _type in key) for row in rows]
    literals = [[_literal(v, t) for v, (_k, t) in zip(k, key, strict=True)] for k in keys]
    if len(set(keys)) != len(keys):
        raise RowsNotKept(
            "two rows read share a key, so the key does not tell the rows apart: it does not run"
        )
    columns = [exp.column(k, quoted=True) for k, _type in key]
    match: Any
    if not keys:
        match = exp.false()
    elif len(key) == 1:
        match = exp.In(this=columns[0], expressions=[k[0] for k in literals])
    else:
        match = exp.or_(
            *(
                exp.and_(
                    *(exp.EQ(this=c.copy(), expression=v) for c, v in zip(columns, k, strict=True))
                )
                for k in literals
            )
        )
    where = statement.args.get("where")
    terms = [*([exp.paren(where.this.copy())] if where is not None else []), exp.paren(match)]
    statement.set("where", exp.Where(this=exp.and_(*terms)))
    return statement.sql(
        dialect="postgres", identify=True, normalize_functions=False, comments=False
    )


def _checked(state: Any, role: str, action: Action) -> Action:
    """``action`` ready to run: its statement quoted, the read of the rows that exist which it
    touches derived from it (:func:`touched_read`), and the key it is held to by them
    (:func:`registered_key`). ValueError where it is no one statement, or its touched rows cannot
    be told or held to."""
    if action.sql is None:
        return action
    import sqlglot

    from provisa.api.mcp.sql_quoting import quote_identifiers
    from provisa.api.mcp.statement_changes import refuse_change

    sql, error = quote_identifiers(action.sql)
    if error is not None:
        raise ValueError(f"the statement could not be read: {error}")
    statements = [s for s in sqlglot.parse(sql, read="postgres") if s is not None]
    if len(statements) != 1:
        raise ValueError(f"sql holds {len(statements)} statements: give one")
    touched = _touched(statements[0])
    if touched is None:
        return replace(action, sql=sql, reads=None, key=())
    gov = _governance(state, role)
    key = registered_key(gov, state.tables, touched[0])
    reads = touched_read(statements[0])
    assert reads is not None  # it touches rows
    # Its WHERE may call what changes data: the read is held to reading, as any is.
    refuse_change(state, role, "sql", reads)
    return replace(
        action, sql=sql, reads=reads, key=key, read_as=reads_as(state, role, gov, touched[0])
    )


#: The column the read of a write's rows counts every row its WHERE matched in, before a row cap
#: of the role's cuts what the read answers: a cut read is told from a whole one by it.
MATCHED = "provisa_rows_matched"


def counted(reads: str) -> str:
    """``reads`` with every row also counting the rows it matched (:data:`MATCHED`)."""
    import sqlglot
    from sqlglot import exp

    read = sqlglot.parse_one(reads, read="postgres")
    assert isinstance(read, exp.Select)  # touched_read builds one
    every = exp.Window(this=exp.Count(this=exp.Star()))
    read.select(exp.alias_(every, MATCHED, quoted=True), copy=False)
    return read.sql(dialect="postgres", identify=True, normalize_functions=False, comments=False)


async def _earlier(state: Any, role: str, action: Action) -> tuple[dict, list[dict]] | None:
    """The rows that exist which ``action`` touches, as they are before it, as far as ``role`` may
    see them: every one of them, as they are kept and as they were read, or :class:`RowsNotKept`
    and nothing runs."""
    from provisa.api.json_response import dumps_plain
    from provisa.api.mcp import tools as mcp_tools
    from provisa.core.statement_warnings import collecting_apart

    if action.reads is None:
        return None
    with collecting_apart() as said:
        # Read from the source the write goes to, never a copy of it (REQ-2471): rows held hot, a
        # view or a replica could list rows the write does not touch and miss rows it does.
        read = await mcp_tools.run_sql(state, role, counted(action.reads), live=True)
    if said:
        # A read answered with a warning (cut by a limit, a source's last page) is not known to
        # hold every row.
        raise RowsNotKept(
            f"the read of the rows the write touches says {said[0].message!r}, so they are not "
            "known to be all of them: it does not run"
        )
    rows = [dict(r) for r in read["rows"]]
    matched = {r.pop(MATCHED) for r in rows}
    touched = int(matched.pop()) if rows else 0
    if read.get("redirect") is not None or read["truncated"] or matched or touched != len(rows):
        raise RowsNotKept(
            f"the write touches {max(touched, read['total_rows'])} rows, more than one read of "
            "them keeps: it does not run. Make the change in parts that each touch fewer rows"
        )
    return json.loads(dumps_plain({"rows": rows, "total_rows": touched})), rows


class ChangedOtherRows(RuntimeError):
    """A write held to the keys its read returned ran, and changed another number of rows."""


async def _run(
    state: Any, role: str, action: Action, request: Any, sql: str | None, keys: int | None
) -> dict:
    """Make the change ``action``, a statement as ``sql`` runs it: what it answers. A statement
    held to ``keys`` keys (:func:`pinned`) that changed another number of rows, or did not say how
    many it changed, ends :class:`ChangedOtherRows` (REQ-2471, review 3)."""
    from provisa.api.mcp import tools as mcp_tools

    if action.command is not None:
        from provisa.api.mcp.chat import run_command

        assert action.arguments is not None  # Action.of
        arguments = dict(action.arguments)
        return await run_command(state, role, action.command, arguments, request=request)
    assert sql is not None  # Action.of
    counts: list[int | None] = []

    def counted_rows(_plan: Any, result: Any) -> None:
        # A write with RETURNING answers its rows, one per row changed, and a driver reports no
        # count beside them (executor.drivers: rowcount is None with a result set); one without
        # answers only the count.
        returning = result.rowcount is None and result.column_names
        counts.append(len(result.rows) if returning else result.rowcount)

    answer = await mcp_tools.run_sql(state, role, sql, answered=counted_rows)
    if keys is not None and counts != [keys]:
        [count] = counts or [None]
        changed = "did not say how many rows it changed" if count is None else f"changed {count}"
        raise ChangedOtherRows(
            f"the write ran and {changed}, where it was held to the {keys} rows its "
            "read returned: those rows are kept as they were before it. Do not run it again; say "
            "what happened"
        )
    return answer


async def _made(
    state: Any,
    role: str,
    action: Action,
    kept: str,
    *,
    agent: str,
    person: str,
    request: Any,
    allowed: Callable[[], Awaitable[None]] | None,
    read_as: str | None,
    model_at: ModelVersion | None,
) -> dict:
    """Run ``action``, whose row is ``kept`` with ``read_as``, and keep how it ended. The rows it
    touches are read and kept on its row before it runs, so a write that fails after it took
    effect keeps them; a rule changed since the row was kept withholds them and the row (review 5,
    B2), and so does one changed by the time it fails, whose error the row keeps (review 9, B1).
    ``allowed``, when given, is awaited after that read and just before the change runs: an
    approval withdrawn while the rows were read stops it (REQ-2471, review 4). None when the
    person's own answer is the yes. ``model_at`` is the model's version ``read_as`` was taken at
    (:func:`model_now`): one rebuilt since withholds the rows (review 6, N7). A store refusal of
    any of these keeps is :class:`NotKept`, saying what happened and none of the store's text
    (review 8, B2)."""
    from provisa.api.mcp.chat import tool_error
    from provisa.audit.context import audit_identity_scope

    def reads_still() -> bool:
        # A model rebuilt since ``model_at`` withholds what is kept, as a rule loosened and
        # restored meanwhile leaves the fingerprint as it was (review 6, N7).
        return reads_as_every(state, role) == read_as and model_now(state) == model_at

    earlier = None
    try:
        with audit_identity_scope(person, source_of(agent)):
            read = await _earlier(state, role, action)
            sql = action.sql
            keys = None
            if read is not None:
                earlier, rows = read
                assert sql is not None  # only a statement reads
                sql = pinned(sql, action.key, rows)
                keys = len(rows)
                refused = NotKept("the rows it touches could not be kept, so it was not made")
                async with _stored_or(refused, agent, person):
                    async with state.model_db.acquire() as conn:
                        await approvals.read_before(
                            conn, kept, earlier, read_as=read_as if reads_still() else None
                        )
            if allowed is not None:
                await allowed()
            answer = await _run(state, role, action, request, sql, keys)
    except Exception as exc:
        async with _stored_or(NotKept("it failed, and why could not be kept"), agent, person):
            async with state.model_db.acquire() as conn:
                # The error may quote what was read while a rule was changed (review 9, B1). A role
                # taken meanwhile reads nothing as it was, which still_read_as answers.
                same = still_read_as(state, role, read_as) and reads_still()
                await approvals.ended(
                    conn, kept, approvals.FAILED, error=tool_error(exc), withheld=not same
                )
        raise
    made = NotKept("the change was made, but that it was could not be kept: do not make it again")
    async with _stored_or(made, agent, person):
        async with state.model_db.acquire() as conn:
            await approvals.ended(conn, kept, approvals.SUCCEEDED)
    if earlier is None:
        return answer
    # The earlier values go back only as the role reads their table still (review 4, N2-bis).
    if not still_read_as(state, role, action.read_as) or model_now(state) != model_at:
        return {**answer, "earlierWithheld": True}
    return {**answer, "earlier": earlier}


async def act(
    state: Any,
    role: str,
    agent: "AgentTurn",
    given: Mapping[str, Any],
    *,
    scope: Scope,
    request: Any,
) -> dict:
    """What a call of ``act_under_approval`` answers. The approval is read again: one withdrawn or
    edited since the turn began covers nothing more of it."""
    from provisa.security.selected_domains import within

    standing = agent.standing
    assert standing is not None and standing.approval is not None  # the tool is offered with one
    approval = standing.approval
    covered = given.get("covered_by")
    if not isinstance(covered, str) or not covered.strip():
        raise ValueError("covered_by is missing: the words of the approval that cover this")
    action = Action.of(given)
    if action is None:
        raise ValueError("name what to do: a command with its arguments, or sql")
    action = _checked(state, role, action)

    async def allowed() -> None:
        if standing.attended:
            await _unchanged(state, agent.name, approval)
        else:
            await still_acts(state)

    await allowed()
    # What it says, its statement and its error may quote any table the turn read.
    read_as = kept_read_as(state, role, standing)
    async with state.model_db.acquire() as conn:
        kept = await approvals.keep(
            conn,
            agent.name,
            approval.person,
            approvals.RUNNING,
            covered,
            action,
            trigger_id=standing.trigger_id,
            read_as=read_as,
        )
    with within(scope):
        return await _made(
            state,
            role,
            action,
            kept,
            agent=agent.name,
            person=approval.person,
            request=request,
            allowed=allowed,
            read_as=read_as,
            model_at=standing.model_at,
        )


async def _unchanged(state: Any, agent: str, approval: Approval) -> None:
    """:class:`NoApproval` when ``approval``, as stored now, is withdrawn or changed."""
    async with state.model_db.acquire() as conn:
        now = await approvals.given(conn, agent, approval.person)
    if now is None or (now.text, now.roles) != (approval.text, approval.roles):
        raise NoApproval("the person has withdrawn or changed the approval: do no more by it")


async def still_acts(state: Any) -> None:
    """In a run a trigger started, :class:`NoApproval` when the approval it runs under, as stored
    now, is withdrawn or changed, or its person no longer acts as its role. The run is the one
    bound, whichever agent takes the step: one it calls has no approval of its own (REQ-2478).
    Nobody is there to sign in again, so both are read again before each step of it (REQ-2471): an
    approval withdrawn or a role taken mid-run ends the run, and nothing after it, a read or the
    run's closing words, is done or kept for them. So is everything else bound from their identity
    at its start, their attributes and their identity provider's lists: the run's reads resolve
    what was bound then, so any of it changed since ends it too (review 7, B2; review 8, B1)."""
    run = _RUN.get()
    assert run is not None  # a step with nobody there is one of a run
    standing, role = run.standing, run.role
    assert standing.approval is not None and not standing.attended
    assert standing.bound is not None  # bound by run_unattended, the one maker of a run
    approval = standing.approval
    await _unchanged(state, run.agent, approval)
    from provisa.api.org_resolve import OrgResolutionError

    try:
        identity, held = await _identity_of(state, run.request.state.active_org_id, approval)
    except OrgResolutionError as gone:
        raise NoApproval(
            f"{approval.person!r} is no longer of this org: {run.agent} does no more for them"
        ) from gone
    if held != role:
        raise NoApproval(
            f"{approval.person!r} no longer acts as {role!r}: {run.agent} does no more for them"
        )
    from provisa.entitlements.lists import EntitlementClaimError

    # Which attribute or list, and its values, are not said: the trigger's record is shown to
    # everyone who sees the trigger.
    changed = NoApproval(
        f"what {approval.person!r} may read changed during the run: {run.agent} does no more "
        "for them"
    )
    try:
        now = bound_of(state, identity, role)
    except EntitlementClaimError:
        raise changed from None
    if now != standing.bound:
        raise changed


def bound_of(state: Any, identity: "AuthIdentity", role: str) -> str:
    """A hash of everything :func:`~provisa.auth.derived_roles.principal_scope` binds from
    ``identity`` acting as ``role``: its session variables (attributes, user and roles) and the
    lists its identity provider sends, as ``entitlements_scope`` binds them. Raises
    :class:`~provisa.entitlements.lists.EntitlementClaimError` when the lists cannot be read."""
    import hashlib

    from provisa.auth.derived_roles import principal_of, principal_session_vars
    from provisa.entitlements.lists import idp_lists_hash, parse_idp_entitlements
    from provisa.security.rights import role_ids_from_claims

    attributes, _held = principal_of(state, identity)
    bound = {
        "session": principal_session_vars(identity.user_id, attributes, role),
        "lists": idp_lists_hash(
            parse_idp_entitlements(identity.raw_claims, identity.entitlements_claim)
        ),
        "acting": sorted(role_ids_from_claims(identity.acting_roles or ())),
    }
    return hashlib.sha256(json.dumps(bound, sort_keys=True, default=str).encode()).hexdigest()


async def ask(state: Any, role: str, agent: "AgentTurn", given: Mapping[str, Any]) -> dict:
    """What a call of ``leave_question`` answers: the question waits for the person."""
    standing = agent.standing
    assert standing is not None and standing.approval is not None  # as for act
    question = given.get("question")
    if not isinstance(question, str) or not question.strip():
        raise ValueError("question is missing")
    action = Action.of(given)
    if action is not None:
        action = _checked(state, role, action)
    async with state.model_db.acquire() as conn:
        await approvals.keep(
            conn,
            agent.name,
            standing.approval.person,
            approvals.WAITING,
            question,
            action,
            trigger_id=standing.trigger_id,
            read_as=kept_read_as(state, role, standing),
        )
    return {"waiting": "The question is kept for the person. Go on with the rest."}


async def answer(
    state: Any, role: str, question: Mapping[str, Any], *, scope: Scope, request: Any
) -> dict:
    """Make the change a waiting question (its row, taken as running) is about, as the person who
    answers it."""
    from provisa.api.mcp.chat import tool_error
    from provisa.security.selected_domains import within

    asked = Action(
        command=question["command"], arguments=question["arguments"], sql=question["statement"]
    )
    try:
        # The read of the rows it touches is derived again from the statement, never the kept one.
        action = _checked(state, role, asked)
    except ValueError as exc:
        async with state.model_db.acquire() as conn:
            await approvals.ended(conn, question["id"], approvals.FAILED, error=tool_error(exc))
        raise
    with within(scope):
        return await _made(
            state,
            role,
            action,
            question["id"],
            agent=question["agent_name"],
            person=question["user_id"],
            request=request,
            # The person answering is the yes: no approval is looked at.
            allowed=None,
            # The model's version, taken before the read it goes with (review 6, N7).
            model_at=model_now(state),
            # The question may have waited days, and a table registered since changes nothing
            # (read_the_same): the role's read now, while it still reads what the question did.
            read_as=reads_as_every(state, role)
            if still_read_as(state, role, question["read_as"])
            else None,
        )


# -- a run a trigger started -----------------------------------------------------------------------


async def _identity_of(state: Any, org_id: str, approval: Approval) -> tuple["AuthIdentity", str]:
    """The person of ``approval`` as they stand now, and the role a run acts as: the approval's
    roles, each still held. They are not signed in, so they are read as the owner of a personal
    access token is (REQ-1263), its scopes the approval's roles. PermissionError when they are
    no longer of the org, no longer hold a role, or cannot be read."""
    from provisa.api.admin._platform_guard import is_unsecured_user
    from provisa.audit.context import ANONYMOUS_USER
    from provisa.auth.bearer import auth_active
    from provisa.auth.models import NO_END, AuthIdentity, OwnerListsUnread
    from provisa.security.meta_role import resolve_requested_role

    named = ",".join(approval.roles)
    if not auth_active(state, "agents"):
        if not is_unsecured_user(approval.person):
            raise NoApproval(f"{approval.person!r} does not sign in to this deployment")
        # REQ-535: its one caller acts as whatever roles a request names.
        role = resolve_requested_role(state, set(approval.roles), named)
        return AuthIdentity(
            user_id=ANONYMOUS_USER,
            email=None,
            display_name=None,
            roles=list(approval.roles),
            acting_roles=[role],
        ), role

    from provisa.api.org_resolve import resolve_session_org
    from provisa.auth.derived_roles import principal_of
    from provisa.auth.held_assignments import (
        may_act_cross_org,
        roles_held,
        settle_acting,
        sign_in_roles,
    )
    from provisa.auth.wiring import build_auth_provider

    provider = build_auth_provider(state.auth_config, admin_pool=state.admin_db)
    try:
        identity = await provider.with_owner_lists(
            AuthIdentity(
                user_id=approval.person,
                email=None,
                display_name=None,
                roles=[],
                raw_claims={
                    "pat": True,
                    "scopes": list(approval.roles),
                    "token_name": f"approval of {approval.agent}",
                },
                active_org_id=org_id,
                credential="pat",
                proven_until=NO_END,
            )
        )
    except (OwnerListsUnread, ValueError) as unread:
        raise NoApproval(
            f"what {approval.person!r} may do cannot be read now, so {approval.agent} does "
            "nothing for them: they sign in again"
        ) from unread
    await resolve_session_org(
        state,
        user_id=approval.person,
        can_act_any_org=await may_act_cross_org(state, identity),
        credential_org=org_id,
    )
    _, held = await sign_in_roles(state, identity, org_id)
    role = resolve_requested_role(state, set(held), named, lambda: principal_of(state, identity)[1])
    acting = replace(identity, acting_roles=[role])
    settle_acting(state, acting, role, named, roles_held(state, identity, held))  # REQ-1528
    return acting, role


def _request_of(identity: "AuthIdentity", org_id: str, role: str) -> Any:
    """What the tools that act as the person read of a request, for a run that has none. Its app
    serves no route: an unattended agent has none of the admin API."""
    from fastapi import FastAPI

    return SimpleNamespace(
        headers={},
        app=FastAPI(),
        state=SimpleNamespace(identity=identity, active_org_id=org_id, role=role),
    )


async def run_unattended(
    state: Any,
    org_id: str,
    agent: str,
    person: str,
    *,
    trigger_id: str,
    on_table: str | None,
    fired_by: str | None,
    given: Mapping[str, Any],
) -> None:
    """One run of ``agent`` for ``person``, started by the trigger ``trigger_id`` with nobody there;
    ``on_table`` is the table whose change or event fires it (None: a schedule does). Called with
    ``org_id`` bound. Raises when they gave it no approval, when they may no longer act as it says,
    when their role does not read ``on_table``, and when the agent could not finish."""
    from provisa.agents.chat_page import AgentTurn
    from provisa.api.admin.agents_admin import agent_at_mcp_address
    from provisa.api.mcp.chat import run_chat
    from provisa.audit.context import audit_identity_scope
    from provisa.auth.derived_roles import principal_scope
    from provisa.core.request_context import current_acting_role

    async with state.model_db.acquire() as conn:
        approval = await approvals.given(conn, agent, person)
    if approval is None:
        raise NoApproval(f"{person!r} has given {agent} no approval, so it does nothing by itself")
    identity, role = await _identity_of(state, org_id, approval)
    request = _request_of(identity, org_id, role)
    # What principal_scope binds below, with no await between: still_acts compares it before
    # each step (review 7, B2; review 8, B1).
    bound = bound_of(state, identity, role)
    said = ""
    acting = current_acting_role.set(role)
    try:
        with principal_scope(state, identity, role), audit_identity_scope(person, source_of(agent)):
            if on_table is not None and not reads_table(state, role, on_table):
                # REQ-2471 (review 6, N6): a trigger written by config, or saved before the role
                # lost the table, does not run: its run would tell when a table they cannot read
                # changes.
                raise TableNotRead(
                    f"{person!r} acting as {role!r} does not read {on_table}, so {agent} does not "
                    "run on its changes"
                )
            served = await agent_at_mcp_address(request, agent)
            # How the role reads, and the model's version, before the run's first read (review 5,
            # B2; review 6, N7).
            standing = Standing(
                approval,
                trigger_id,
                reads_as_every(state, role),
                model_now(state),
                bound=bound,
            )
            with _at_work(UnattendedRun(agent, standing, role, request)):
                turn = run_chat(
                    state,
                    role,
                    [
                        {
                            "role": "user",
                            "content": approvals.started_by(trigger_id, fired_by, given),
                        }
                    ],
                    max_iterations=_ROUNDS,
                    request=request,
                    domains=sorted(served.scope()),
                    agent=AgentTurn(served, standing=standing),
                )
                try:
                    async with contextlib.aclosing(turn) as events:
                        async for event in events:
                            if event["type"] == "error":
                                raise RuntimeError(event["error"])
                            if event["type"] == "text":
                                if event.get("unanswered"):
                                    raise RuntimeError(event["text"].strip())
                                said += event["text"]
                except PermissionError:
                    # An approval withdrawn or a role taken (NoApproval, _identity_of): it says who
                    # and which role, and nothing the run read.
                    raise
                except Exception as ended:  # allow-ble: re-raised as RunFailed below; why it ended may quote what the run read, so it is kept for the person under the run's read_as
                    async with _kept_or_not(agent, person):
                        async with state.model_db.acquire() as conn:
                            await approvals.keep(
                                conn,
                                agent,
                                person,
                                approvals.FAILED,
                                said.strip(),
                                trigger_id=trigger_id,
                                read_as=kept_read_as(state, role, standing),
                                error=str(ended) or type(ended).__name__,
                            )
                    raise RunFailed(
                        f"{agent} did not finish its run for {person!r}: why is kept with what it did"
                    ) from None
                # A role taken after the run's last step: its closing words are not kept for them.
                await still_acts(state)
                # Inside the person's scope, as the run's first fingerprint was taken: their mask and
                # values are bound.
                read_as = kept_read_as(state, role, standing)
    finally:
        current_acting_role.reset(acting)
    async with _kept_or_not(agent, person):
        async with state.model_db.acquire() as conn:
            await approvals.keep(
                conn,
                agent,
                person,
                approvals.SAID,
                said.strip(),
                trigger_id=trigger_id,
                read_as=read_as,
            )


@contextlib.asynccontextmanager
async def _kept_or_not(agent: str, person: str) -> AsyncIterator[None]:
    """Keep what a run did, or end it with :class:`RunFailed` saying only that it could not be
    kept. The store's refusal quotes what it was given, the run's words, which quote what the
    person's role read; the trigger's record, which everyone who sees the trigger sees, and the
    log carry none of it (review 7, B1)."""
    failed = RunFailed(
        f"{agent} did not finish its run for {person!r}: what it did could not be kept"
    )
    async with _stored_or(failed, agent, person):
        yield


@contextlib.asynccontextmanager
async def _stored_or(failed: Exception, agent: str, person: str) -> AsyncIterator[None]:
    """Raise ``failed``, a fixed text, when the store refuses what the block keeps for what
    ``agent`` did for ``person``. The store's refusal quotes what it was given, which may quote
    what the person's role read, so only its kind is logged (review 7, B1; review 8, B2)."""
    try:
        yield
    except Exception as refused:  # allow-ble: re-raised as a fixed text; the driver's text quotes what it refused, so only its kind is logged
        log.error("what %s did for %r could not be kept: %s", agent, person, type(refused).__name__)
        raise failed from None
