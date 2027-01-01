# Copyright (c) 2026 Kenneth Stott
# Canary: cca0fbc5-bc3a-4f76-bf46-bcd0705aa433
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``CREATE TABLE target AS SELECT ...`` done (REQ-1926): admitted, created, filled, registered.

The query is one governed read of the person's, so the table holds only what they may read. What
is decided here is the table:

- **Who.** Registering a table by hand asks ``table_registration`` in its domain, and writing rows
  into a source asks ``write``: both are asked, before the query runs, and nothing else is.
- **Where.** In the source the domain's tables sit in. Where several that take a new table hold
  tables of it, the statement names one: ``source.domain.table``. A source that takes none is
  refused by name.
- **Registered** by the admin ``registerTable``, as the caller. Its columns name no grant, so who
  sees them is what that registration decides (REQ-2154, REQ-2365).
- **Whole or not at all.** A failure after the table is created -- its rows, its registration, the
  request's deadline, the client leaving -- removes the registration, then the table."""

# Requirements: REQ-1926, REQ-1942, REQ-1949

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import Any

from provisa.compiler.definitions import NotAvailableHere
from provisa.compiler.table_from_query import TableFromQuery
from provisa.executor.result import QueryResult

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Placed:
    """An admitted ``CREATE TABLE ... AS SELECT``: where its table is created and registered."""

    asked: TableFromQuery
    domain_id: str
    source_id: str
    schema: str

    @property
    def at(self) -> str:
        return f"{self.source_id}.{self.schema}.{self.asked.table}"

    def written(self, columns: Iterable[str]) -> dict[str, Any]:
        """What the audit record says was written (``enforced.write``), as it says of any write.
        The table is named, not numbered: it has no id before it is registered, nor if it is not.
        No row rule is on a table nobody has registered."""
        return {"table": self.at, "columns": sorted(columns), "row_filter": False}


class TableLeftBehind(RuntimeError):
    """A failed CREATE TABLE AS whose own removal failed too: what remains is named."""


async def _caller(state: Any, role_id: str) -> Any:
    """The admin resolver ``info`` carrying the caller, as a table command's (REQ-1008)."""
    from provisa.api.data_change_commands import caller_request

    return SimpleNamespace(context={"request": await caller_request(state, role_id)})


@contextmanager
def recorded_whole(sql: str) -> Iterator[None]:
    """The block governs the query of the statement ``sql``: what it records is of the statement
    the client sent, not of its query (REQ-1386)."""
    from provisa.audit.context import current_audit_identity, reader_scope

    who = current_audit_identity()
    if who is None or who.statement is not None:  # nobody's, or the surface has said what was sent
        yield
        return
    with reader_scope(replace(who, statement=sql)):
        yield


async def admitted(asked: TableFromQuery, sql: str, state: Any, role_id: str) -> Placed:
    """Where ``asked`` is created, or its refusal: before its query is governed or anything is
    written. A refusal for want of a right is recorded as the denial it is (REQ-1386)."""
    try:
        return await _placed(asked, state, role_id)
    except PermissionError:
        from provisa.audit.pipeline import write_denial

        await write_denial(sql, role_id, None, None, state)
        raise


async def _placed(asked: TableFromQuery, state: Any, role_id: str) -> Placed:
    from provisa.api.admin.capabilities import require_capability
    from provisa.security.rights import Capability, has_capability

    # The rights first: a person without them learns nothing of the domain or its sources.
    info = await _caller(state, role_id)
    require_capability(info, "table_registration")
    if not has_capability(state.roles[role_id], Capability.WRITE):
        raise PermissionError(
            f"CREATE TABLE {asked.named} AS SELECT: role {role_id!r} does not hold the 'write' "
            "right"
        )
    domain_id = _domain_of(asked, state)
    try:
        require_capability(info, "table_registration", domain_id=domain_id)
    except PermissionError:
        # By the name that was asked: a domain there is none of is answered no differently.
        raise PermissionError(
            f"No access to domain {asked.domain!r} for 'table_registration'"
        ) from None
    tables = _tables_of(asked, domain_id, state)
    if any((t.get("alias") or t["table_name"]).lower() == asked.table.lower() for t in tables):
        raise ValueError(f"table {asked.named} already exists")
    source_id = _source_of(asked, tables, state)
    _refuse_environment(asked, source_id, state)
    schemas = sorted({t["schema_name"] for t in tables if t["source_id"] == source_id})
    if len(schemas) > 1:
        raise NotAvailableHere(
            f"CREATE TABLE {asked.named} AS SELECT: the domain's tables in source {source_id!r} "
            f"sit in several schemas ({', '.join(schemas)}), so which one takes the new table is "
            "not told. Create it there and register it"
        )
    placed = Placed(asked, domain_id, source_id, schemas[0])
    if await _registration(placed) is not None:
        # Held under another domain or name, or retired: registering it again would change it.
        raise ValueError(f"table {placed.at} is already registered, in use or retired")
    return placed


def _domain_of(asked: TableFromQuery, state: Any) -> str:
    """The id of the domain ``asked`` names, by its id or its SQL name; the name itself where there
    is no such domain, which is then judged as any domain not reached."""
    from provisa.compiler.naming import domain_to_sql_name

    wanted = asked.domain.lower()
    for name_of in (str, domain_to_sql_name):
        for domain in state.schema_build_cache["domains"]:
            if name_of(domain["id"]).lower() == wanted:
                return domain["id"]
    return asked.domain


def _tables_of(asked: TableFromQuery, domain_id: str, state: Any) -> list[dict]:
    """The tables of the domain that sit in a source, views left out."""
    tables = [t for t in state.tables if not t.get("view_sql") and t["domain_id"] == domain_id]
    if not tables:
        raise ValueError(
            f"CREATE TABLE {asked.named} AS SELECT: no domain {asked.domain!r} holds a table, so "
            "no source is told for the new one"
        )
    return tables


def _source_of(asked: TableFromQuery, tables: list[dict], state: Any) -> str:
    """The one source of the domain that takes the new table."""
    held = sorted({t["source_id"] for t in tables})
    if asked.source is not None:
        from provisa.compiler.naming import source_to_catalog

        wanted = asked.source.lower()
        held = [s for s in held if wanted in (s.lower(), source_to_catalog(s).lower())]
        if not held:
            raise ValueError(
                f"CREATE TABLE {asked.named} AS SELECT: no source {asked.source!r} holds a table "
                f"of domain {asked.domain!r}"
            )
    refused = {s: why for s in held if (why := _takes_none(s, tables, state)) is not None}
    taking = [s for s in held if s not in refused]
    if len(taking) == 1:
        return taking[0]
    if taking:
        raise NotAvailableHere(
            f"CREATE TABLE {asked.named} AS SELECT: domain {asked.domain!r} has tables in "
            f"{', '.join(taking)}. Name the one that takes the new table, as "
            f'"{taking[0]}".{asked.named}'
        )
    raise NotAvailableHere(
        f"CREATE TABLE {asked.named} AS SELECT: {'; '.join(refused[s] for s in held)}"
    )


def _takes_none(source_id: str, tables: Iterable[dict], state: Any) -> str | None:
    """Why ``source_id`` takes no new table, naming it; None when it takes one."""
    from provisa.core.source_type_descriptor import declared

    if not any("insert" in t["write_ops"] for t in tables if t["source_id"] == source_id):
        return f"source {source_id!r} takes no writes"
    kind = state.source_types[source_id]
    if kind not in declared("new_table_types"):
        return f"source {source_id!r} is a {kind} source, and no table is created in one"
    if not state.source_pools.has(source_id):
        return f"source {source_id!r} has no connection of its own to create a table through"
    return None


def _refuse_environment(asked: TableFromQuery, source_id: str, state: Any) -> None:
    """REQ-1942: an environment's mutation handling holds for a new table as for a write. Only a
    Direct one creates it, in a source bound to a connection of the environment's own: a
    Reversible one keeps rows in its change log, and no table can be kept there."""
    from provisa.core.env_classes import DIRECT
    from provisa.core.environments import PROD
    from provisa.core.request_context import active_env

    env = active_env()
    if env == PROD:
        return
    handling = state._active_runtime().mutation_handling
    if handling != DIRECT:
        raise PermissionError(
            f"CREATE TABLE {asked.named} AS SELECT is refused in environment {env!r}: its "
            f"mutation handling is {handling}, and only a Direct environment creates a table"
        )
    if state.source_binding_env.get(source_id) is None:
        raise PermissionError(
            f"CREATE TABLE {asked.named} AS SELECT is refused in environment {env!r}: source "
            f"{source_id!r} is not bound to a connection of {env!r}'s own"
        )


async def _registration(placed: Placed) -> dict | None:
    """The registration held at the table's place, a retired one included."""
    from provisa.api.admin.schema_helpers import _get_pool
    from provisa.core.repositories import table as table_repo

    async with (await _get_pool()).acquire() as conn:
        return await table_repo.get_by_name(
            conn,  # pyright: ignore[reportArgumentType]  # the pool's connection is the repository's
            placed.source_id,
            placed.schema,
            placed.asked.table,
        )


def _refuse_cut(placed: Placed, plan: Any, result: QueryResult) -> None:
    """REQ-1949, REQ-005: an answer a limit cut says so in its warnings; a table of it would say
    nothing to whoever reads it. Refused, as is one that could not be told whole."""
    from provisa.compiler.list_cap import at_ceiling

    if plan.limit_outcome is not None:
        raise ValueError(
            f"CREATE TABLE {placed.asked.named} AS SELECT: the query's rows are cut at "
            f"{plan.row_limit.limit}, the row limit that bounds it, so the table would not hold "
            "them all. Narrow the query, or ask for a role that reads in full"
        )
    if plan.list_limit is not None and at_ceiling(result.rows, plan.list_limit.limit):
        raise ValueError(
            f"CREATE TABLE {placed.asked.named} AS SELECT: a list in the query's rows is cut at "
            f"{plan.list_limit.limit} entries, so the table would not hold it whole"
        )


async def _columns(placed: Placed, plan: Any, result: QueryResult, state: Any) -> list[Any]:
    from provisa.core.domain_policy import refuse_reserved_name
    from provisa.core.source_type_descriptor import declared
    from provisa.executor.new_table import new_columns
    from provisa.transpiler.router import Route

    refuse_reserved_name("Column", *result.column_names)
    platform = (
        state.source_types[plan.source_id]
        if plan.route == Route.DIRECT
        else state.federation_engine.engine.backend.dialect
    )
    shape = None if plan.result_shape is None else await plan.result_shape()
    return new_columns(
        result.column_names,
        None if shape is None else [kind for _, kind in shape],
        result.column_types,
        result.rows,
        platform=platform,
        spelled=declared("new_table_types")[state.source_types[placed.source_id]],
    )


async def make(
    placed: Placed, plan: Any, result: QueryResult, state: Any, role_id: str
) -> QueryResult:
    """Create the table, fill it with ``result`` -- the rows the statement's governed query gave
    ``role_id`` -- and register it: all of it, or none. Answers the count of its rows."""
    from provisa.api.org_runtime import sources_of
    from provisa.audit.context import current_audit_identity
    from provisa.api.admin._platform_guard import is_unsecured_user
    from provisa.core import model_change
    from provisa.core.request_deadline import to_its_end
    from provisa.executor.direct import load_direct
    from provisa.executor.new_table import create_tree, held_rows

    _refuse_cut(placed, plan, result)
    columns = await _columns(placed, plan, result, state)
    rows = held_rows(columns, result.rows)
    sources = state.source_pools.of(sources_of(state))
    dialect = sources.dialect_for(placed.source_id)
    created = False

    async def create() -> None:
        nonlocal created
        tree = create_tree(placed.schema, placed.asked.table, columns, dialect)
        await sources.execute_ddl(placed.source_id, sources.bound(placed.source_id, tree, ()))
        created = True

    def actor() -> str | None:
        caller = current_audit_identity()
        if caller is None or is_unsecured_user(caller.user_id):
            return None
        return caller.user_id

    async with model_change.scope(f"make table {placed.asked.named} from a query", actor=actor):
        try:
            # Each to its end: what it did is known, whenever the request is given up.
            await to_its_end(create())
            if rows:
                await load_direct(
                    sources,
                    placed.source_id,
                    placed.schema,
                    placed.asked.table,
                    [c.name for c in columns],
                    rows,
                    served=state.contexts.get(role_id),
                )
            await to_its_end(_register(placed, columns, state, role_id))
        except BaseException as failed:
            if created:
                await _undo(placed, sources, state, failed)
            raise
    return QueryResult(rows=[], column_names=[], rowcount=len(rows))


async def _register(placed: Placed, columns: list[Any], state: Any, role_id: str) -> None:
    """The admin ``registerTable``, as the caller, of the table as its source lists it."""
    from provisa.api.admin.schema_mutation import Mutation
    from provisa.api.admin.types import ColumnInput, TableInput

    table = TableInput(
        source_id=placed.source_id,
        domain_id=placed.domain_id,
        schema_name=placed.schema,
        table_name=placed.asked.table,
        # No grant named: the registration's default one (REQ-2154, REQ-2365).
        columns=[ColumnInput(name=c.name, visible_to=[]) for c in columns],
    )
    info = await _caller(state, role_id)
    done = await Mutation().register_table(info, table)  # pyright: ignore[reportCallIssue]
    if not done.success:
        raise ValueError(f"table {placed.asked.named} could not be registered: {done.message}")


async def _undo(placed: Placed, sources: Any, state: Any, failed: BaseException) -> None:
    """Remove what ``failed`` left: the registration, then the table. Run to its end, whatever
    became of the request."""
    from provisa.core.request_deadline import to_its_end

    try:
        await to_its_end(_remove(placed, sources, state))
    except Exception as left:
        log.error("CREATE TABLE %s AS: %s was not removed", placed.asked.named, placed.at)
        raise TableLeftBehind(
            f"CREATE TABLE {placed.asked.named} AS SELECT failed ({failed}), and removing the "
            f"table it had created, {placed.at}, failed too ({left}): remove it by hand"
        ) from failed


async def _remove(placed: Placed, sources: Any, state: Any) -> None:
    from provisa.api.admin.schema_helpers import _get_pool, _rebuild_schemas
    from provisa.cache.tenancy import invalidate_tables
    from provisa.core.repositories import table as table_repo
    from provisa.executor.new_table import drop_tree

    try:
        held = await _registration(placed)
        if held is not None:
            # None was held when the statement was admitted, and its table did not exist: this one
            # is the statement's own, and no one was ever told of it. It is discarded, not retired,
            # which would keep its name.
            async with (await _get_pool()).acquire() as conn, conn.transaction():
                await table_repo.discard(
                    conn,  # pyright: ignore[reportArgumentType]  # as _registration
                    held["id"],
                )
            await invalidate_tables(state, [held["id"]])
            await _rebuild_schemas()
    finally:
        tree = drop_tree(placed.schema, placed.asked.table)
        await sources.execute_ddl(placed.source_id, sources.bound(placed.source_id, tree, ()))
