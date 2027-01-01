# Copyright (c) 2026 Kenneth Stott
# Canary: 61c0d7ae-28f3-4b9e-8c54-e7f12a902515
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``CREATE PROPERTY GRAPH`` and ``DROP PROPERTY GRAPH`` on every SQL surface (REQ-2515).

A declared graph is an object of the model, so its statement is a change of the model and not a
definition sent to an engine. It is authored as a view is: under ``create_view``, in a domain of the
author's, over tables of domains that are the author's (REQ-1531); without them it becomes a request
decided by ``approve_view``. It names only what the author may read, and one that names more is
refused as one that names nothing. An edge whose join is no registered relationship asks what such a
join of a view asks (REQ-1140): a holder of ``create_relationship`` has it registered with the graph,
and for anyone else it is asked for, and the graph with it.

Who may read a graph's rows is decided when it is read, by the tables beneath it."""

# Requirements: REQ-2515, REQ-1140, REQ-1327, REQ-1531

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, NoReturn

import sqlglot
import sqlglot.expressions as exp
from sqlalchemy import and_, or_, select

from provisa.compiler.cte_utils import folded_identifier, registered_spelling
from provisa.compiler.naming import apply_gql_name, domain_to_sql_name
from provisa.core import model_change
from provisa.core.models import Cardinality, Relationship
from provisa.core.schema_org import domains as domains_table
from provisa.core.schema_org import relationships
from provisa.gql.label_map import NodeMapping
from provisa.gql.pgq.declaring import Join, Whole, refuse_reserved, registered_joins, whole
from provisa.gql.pgq.names import no_such_graph
from provisa.transpiler.property_graph import PropertyGraphRefused
from provisa.transpiler.sqlglot_nodes import CreatePropertyGraph, DropPropertyGraph, GraphName

if TYPE_CHECKING:
    from provisa.api.admin.types import MutationResult
    from provisa.core.database import Connection, Database
    from provisa.executor.result import QueryResult
    from provisa.pgwire.client_statement import ClientStatement

#: The type of the request a graph its author may not make is kept as.
REQUEST_TYPE = "property_graph"


@dataclass
class PropertyGraphInput:
    """A graph asked for: its declaration with every part written, its name and its domain."""

    domain_id: str
    name: str
    definition: str


def statement_of(statement: ClientStatement) -> CreatePropertyGraph | DropPropertyGraph | None:
    """The CREATE or DROP PROPERTY GRAPH ``statement`` is; None for any other."""
    # REQ-913: walk-test, decides only whether the statement's tree is read
    if "property" not in statement.text.lower():
        return None
    tree = statement.tree()
    return tree if isinstance(tree, (CreatePropertyGraph, DropPropertyGraph)) else None


async def run(
    tree: CreatePropertyGraph | DropPropertyGraph, text: str, role_id: str, state: Any
) -> QueryResult:
    """Carry out a graph's statement as its caller, acting as ``role_id``; it answers no rows."""
    from provisa.api.data.action_exec import recorded_statement
    from provisa.api.data_change_commands import caller_request
    from provisa.executor.result import QueryResult

    request = await caller_request(state, role_id)
    info = SimpleNamespace(context={"request": request})
    user_id = request.state.identity.user_id
    async with model_change.scope("property graph", actor=lambda: user_id):
        with recorded_statement(text, state, role_id):
            if isinstance(tree, CreatePropertyGraph):
                await _create(info, tree, text, role_id, state)
            else:
                await _drop(info, tree, role_id, state)
    return QueryResult(rows=[], column_names=[])


def _store(state: Any) -> Database:
    assert state.model_db is not None, "the org's model store is bound with its runtime"
    return state.model_db


def _served(state: Any, role_id: str) -> Any:
    """What ``role_id`` is served: its context and the domains it reaches."""
    from provisa.api.rest.cypher_plan import GraphModel
    from provisa.api.role_surface import role_surface

    surface = role_surface(state, role_id)
    if surface is None:
        raise PropertyGraphRefused(f"the role {role_id!r} is served no table")
    return surface.context, GraphModel(state, role_id, surface.context).role["domain_access"]


def _domain_said(name: GraphName) -> exp.Expr:
    """The domain a graph's name says it is made in: no domain is chosen for it."""
    said = name.args.get("db")
    if said is None:
        raise PropertyGraphRefused(
            f"a graph is made in a domain: name it domain.{name.this.name} instead of "
            f"{name.this.name}"
        )
    return said


async def _domain_of(conn: Connection, said: exp.Expr) -> str | None:
    """The domain in service that ``said`` names, or None."""
    live = select(domains_table.c.id).where(domains_table.c.retired.is_(False))
    for (domain_id,) in (await conn.execute_core(live)).fetchall():
        if registered_spelling(said, (domain_to_sql_name(domain_id),)) is not None:
            return domain_id
    return None


def _no_such_domain(name: str) -> NoReturn:
    raise PropertyGraphRefused(f"there is no domain {name}")


async def _domain_for(info: Any, conn: Connection, said: exp.Expr) -> str:
    """The domain ``said`` names, as the caller may be told of it: one it does not reach is the name
    as it was written, whether or not there is such a domain."""
    from provisa.api.admin.capabilities import require_domain

    written = folded_identifier(said)
    domain_id = await _domain_of(conn, said)
    try:
        require_domain(info, written if domain_id is None else domain_id)
    except PermissionError:
        return written
    return _no_such_domain(said.name) if domain_id is None else domain_id


def _may_relate(info: Any, missing: list[Join]) -> bool:
    """Whether the caller may make every relationship of ``missing``: each is its source table's
    domain's, as one made by itself is (REQ-1531, REQ-1944)."""
    from provisa.api.admin.capabilities import require_domain, require_right_in_domains

    try:
        for join in missing:
            assert join.left.domain_id is not None  # a registered table is of a domain
            require_right_in_domains(info, "create_relationship", [join.left.domain_id])
            require_domain(info, join.left.domain_id)
    except PermissionError:
        return False
    return True


async def _create(
    info: Any, said: CreatePropertyGraph, text: str, role_id: str, state: Any
) -> None:
    from provisa.api.admin.capabilities import require_capability, require_domain
    from provisa.api.admin.domain_guard import require_domains
    from provisa.pgwire.call_rights import refuse_calls

    refuse_reserved(said.this.this)
    domain_said = _domain_said(said.this)
    ctx, _reached = _served(state, role_id)
    await refuse_calls(said, text, role_id, state, ctx=ctx)
    async with _store(state).acquire() as conn:
        domain_id = await _domain_for(info, conn, domain_said)
        made = await _whole(conn, said, domain_id, state, ctx)
        missing = await _unregistered(conn, made)
    asked = _input(made, domain_id)
    try:
        require_capability(info, "create_view", domain_id)
        require_domain(info, domain_id)
        require_domains(info, _domains_read(made))
    except PermissionError:
        await _queue(info, asked, [])
    if missing:
        async with _store(state).acquire() as conn:
            await _require_registrable(conn, missing)
        if not _may_relate(info, missing):
            await _queue(info, asked, missing)
    async with _store(state).acquire() as conn:
        await _keep(conn, asked, missing)
    await _rebuilt()


async def carry_out(info: Any, payload: dict) -> MutationResult:
    """An approved request, on the approval's authority (REQ-1327): the graph it holds, held to the
    model as it is now. One whose relationships are not approved yet waits for them."""
    from provisa.api.admin.types import MutationResult
    from provisa.api.app import state

    asked = PropertyGraphInput(**payload)
    # REQ-913: admin-rule -- a request holds its graph as the store does, read once to carry it out.
    said = sqlglot.parse_one(asked.definition, read="postgres")
    assert isinstance(said, CreatePropertyGraph)
    async with _store(state).acquire() as conn:
        # A request for a domain its author does not reach holds the name as it was written.
        domain_id = await _domain_of(
            conn, exp.to_identifier(domain_to_sql_name(asked.domain_id), quoted=True)
        )
        if domain_id is None:
            _no_such_domain(asked.domain_id)
        made = await _whole(conn, said, domain_id, state, state.view_context)
        missing = await _unregistered(conn, made)
        if missing:
            joins = ", ".join(sorted(f"{j.left.type_name}->{j.right.type_name}" for j in missing))
            return MutationResult(
                success=False,
                message=(
                    f"Property graph {asked.name!r} joins over relationships not yet approved "
                    f"({joins}); approve them, then carry out this request again"
                ),
                code="schema.view_relationships_unapproved",
                params={"view": asked.name, "relationships": joins},
            )
        await _keep(conn, _input(made, domain_id), [])
    await _rebuilt()
    return MutationResult(success=True, message=f"Created property graph {asked.name!r}")


async def _whole(
    conn: Connection, said: CreatePropertyGraph, domain_id: str, state: Any, ctx: Any
) -> Whole:
    name = GraphName(
        this=exp.to_identifier(folded_identifier(said.this.this), quoted=True),
        db=exp.to_identifier(domain_to_sql_name(domain_id), quoted=True),
    )
    return whole(said, name, state.property_graphs.served(ctx), await _registered(conn))


def _input(made: Whole, domain_id: str) -> PropertyGraphInput:
    name = made.tree.this
    return PropertyGraphInput(
        domain_id=domain_id,
        name=f"{name.args['db'].name}.{name.this.name}",
        definition=made.tree.sql("postgres"),
    )


def _domains_read(made: Whole) -> set[str]:
    return {nm.domain_id for nm in made.tables if nm.domain_id is not None}


async def _registered(conn: Connection) -> list[dict]:
    from provisa.api.admin.schema_mutation_ops import (
        _approved_relationships,  # pyright: ignore[reportPrivateUsage]
    )

    return await _approved_relationships(conn)


async def _unregistered(conn: Connection, made: Whole) -> list[Join]:
    """The joins of ``made`` no registered relationship makes, each once."""
    registered = registered_joins(await _registered(conn))
    return list({j.pairs: j for j in made.joins if j.pairs not in registered}.values())


def _relationship(join: Join) -> Relationship:
    """The relationship ``join`` is: many edges to one row, as a foreign key's. Its id and its field
    say both tables and the columns it joins on: no two relationships have one id, and no two of a
    table are one field."""
    left, right = ",".join(join.left_columns), ",".join(join.right_columns)
    of, to = _called(join.left), _called(join.right)
    return Relationship(
        id=f"graph_{of}_{left}_to_{to}_{right}",
        source_table_id=str(join.left.table_id),
        target_table_id=str(join.right.table_id),
        source_column=left,
        target_column=right,
        cardinality=Cardinality.many_to_one,
        graphql_alias=apply_gql_name(
            f"{to}_{'_'.join(join.right_columns)}_by_{'_'.join(join.left_columns)}"
        ),
    )


def _called(nm: NodeMapping) -> str:
    """A table's name in the whole model: two domains may each have one of a name."""
    assert nm.domain_id is not None  # a registered table is of a domain
    return f"{domain_to_sql_name(nm.domain_id)}_{nm.table_name}"


def _ends(join: Join) -> dict[str, int]:
    return {"Source": join.left.table_id, "Target": join.right.table_id}


async def _require_registrable(conn: Connection, missing: list[Join]) -> None:
    """Refuse a join the model cannot hold as a relationship, as saving one is (REQ-2400,
    REQ-826): a model it could not be built with is never stored."""
    from provisa.core.repositories import relationship as relationship_repo
    from provisa.core.repositories.key_size import (
        KeyColumnUnsized,
        require_relationship_keys_sized,
    )

    try:
        for join in missing:
            await _refuse_taken(conn, _relationship(join), join.left.table_id)
            await relationship_repo.require_registered_columns(
                conn, _relationship(join), resolved=_ends(join)
            )
            await require_relationship_keys_sized(
                conn,
                (
                    (join.left.table_id, join.left_columns),
                    (join.right.table_id, join.right_columns),
                ),
            )
    except (relationship_repo.ColumnNotRegistered, KeyColumnUnsized) as refused:
        raise PropertyGraphRefused(str(refused)) from refused


async def _refuse_taken(conn: Connection, rel: Relationship, source_table_id: int) -> None:
    """Refuse ``rel`` where a relationship has its id -- a retired one, or one not approved -- or
    another of its table has its field."""
    held = await conn.execute_core(
        select(relationships.c.id).where(
            or_(
                relationships.c.id == rel.id,
                and_(
                    relationships.c.source_table_id == source_table_id,
                    relationships.c.graphql_alias == rel.graphql_alias,
                ),
            )
        )
    )
    taken = held.scalars().first()
    if taken is not None:
        raise PropertyGraphRefused(
            f"an edge joins as the relationship {rel.id} would, and the relationship {taken}, which "
            "is not of that join or is not in service, has its name"
        )


async def _keep(conn: Connection, asked: PropertyGraphInput, missing: list[Join]) -> None:
    """Store the graph with the relationships it is the first to join over, or neither."""
    from provisa.core.repositories import property_graph as graph_repo
    from provisa.core.repositories import relationship as relationship_repo

    async with conn.transaction():
        for join in missing:
            await relationship_repo.upsert(conn, _relationship(join), resolved=_ends(join))
        if not await graph_repo.insert(conn, asked.name, asked.domain_id, asked.definition):
            raise PropertyGraphRefused(
                f"there is a property graph {asked.name} already; drop it first"
            )


async def _queue(info: Any, asked: PropertyGraphInput, missing: list[Join]) -> NoReturn:
    """Ask for the graph in its author's place, and for each relationship ``missing`` it joins over,
    and answer the statement saying so: nothing of the name can be read yet, so the statement did
    not succeed."""
    from provisa.api.admin.schema_common import (
        _queue_creation_request,  # pyright: ignore[reportPrivateUsage]
    )
    from provisa.api.admin.types import RelationshipInput
    from provisa.api.errors import ApiError

    for rel in map(_relationship, missing):
        await _queue_creation_request(
            info,
            "relationship",
            RelationshipInput(
                id=rel.id,
                source_table_id=rel.source_table_id,
                target_table_id=rel.target_table_id,
                source_column=rel.source_column,
                target_column=rel.target_column,
                cardinality=rel.cardinality.value,
                graphql_alias=rel.graphql_alias,
            ),
        )

    queued = await _queue_creation_request(info, REQUEST_TYPE, asked)
    raise ApiError(
        403,
        "schema.property_graph_requested",
        f"Property graph {asked.name} was not created: making it needs a right this role has not. "
        f"{queued.message}",
        graph=asked.name,
        reason=queued.params,
    )


async def _drop(info: Any, said: DropPropertyGraph, role_id: str, state: Any) -> None:
    """Drop a graph: an act in its domain, by who may author one there. One in a domain the caller
    does not reach is answered as one that is not there."""
    from provisa.api.admin.capabilities import require_capability, require_domain
    from provisa.api.errors import ApiError
    from provisa.core.repositories import property_graph as graph_repo
    from provisa.security.rights import reaches_domain

    refuse_reserved(said.this.this)
    _ctx, reached = _served(state, role_id)

    def reaches(domain_id: str) -> bool:
        return reaches_domain(reached, domain_id)

    if said.args.get("exists") and not state.property_graphs.reached(said.this, reaches):
        return
    graph = state.property_graphs.named(said.this, reaches)
    try:
        require_capability(info, "create_view", graph.domain_id)
        require_domain(info, graph.domain_id)
    except PermissionError as refused:
        raise ApiError(
            403,
            "schema.property_graph_drop_refused",
            f"Property graph {graph.called} was not dropped: {refused}",
            graph=graph.called,
        ) from refused
    async with _store(state).acquire() as conn:
        async with conn.transaction():
            # Another worker may have dropped it since this one's model was built.
            dropped = await graph_repo.delete(conn, graph.called)
    if not dropped and not said.args.get("exists"):
        no_such_graph(said.this)
    await _rebuilt()


async def _rebuilt() -> None:
    """The model in force holds what was kept: the next statement reads it."""
    from provisa.api.app import _rebuild_schemas  # pyright: ignore[reportPrivateUsage]

    await _rebuild_schemas()
