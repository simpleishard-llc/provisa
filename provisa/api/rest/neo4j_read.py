# Copyright (c) 2026 Kenneth Stott
# Canary: 0b8e4d17-62fa-4c39-9d05-e7a1c3f4926b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The graph an export to Neo4j sends, read on the server: a query's whole answer, or the caller's
graph session.

Each statement is the caller's own Cypher read, in its graph session and through the governed
pipeline, so its masks, its row rules and its hidden columns apply. The graph is whole or it is
refused: a read a limit cut, and one past :data:`EXPORT_LIMIT`, send nothing.

A node is known in Neo4j by one label and its id, whichever label a read found it under, and each
relationship names its ends so: :meth:`_Elements.graph`. What to read is one of :data:`Asked`,
and each has its reader in :func:`gather`."""

# Requirements: REQ-352, REQ-713, REQ-2176

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import Annotated, Any, Literal

from fastapi import Request
from fastapi.responses import Response
from pydantic import BaseModel, BeforeValidator, model_validator

from provisa.api.errors import ApiError
from provisa.api.json_response import loads
from provisa.api.rest.neo4j_statements import ExportedEdge, ExportedNode, ModelTypes
from provisa.compiler.temp_tables import TempSession

#: The most rows a query of an export answers, and the most nodes and relationships it sends.
EXPORT_LIMIT = 100_000

#: The session's relationships read at a time, by their ends.
_BATCH = 500

#: The warnings of an answer that is not whole, or may not be.
_PARTIAL = frozenset(
    {
        "statement.rows_cut",
        "statement.rows_cut_unchecked",
        "statement.list_at_ceiling",
        "statement.path_cut",
        "api.answer_cut",
        "api.answer_row_cut",
    }
)


class WholeQuery(BaseModel):
    """What a Cypher read answers, whole."""

    read: Literal["query"]
    query: str
    # REQ-352: the values of its parameters, as ``/data/cypher`` takes them.
    variables: Annotated[
        dict[str, Any], BeforeValidator(lambda sent: {} if sent is None else sent)
    ] = {}

    @model_validator(mode="before")
    @classmethod
    def _params_refused(cls, sent: Any) -> Any:
        """REQ-352: a query sent with ``params`` is refused by the Cypher request's own rule."""
        from provisa.api.rest.cypher_router import CypherRequest

        # Every kind of export's body is tried as this one: only a query's own is judged.
        if isinstance(sent, dict) and sent.get("read") == "query" and "params" in sent:
            CypherRequest.model_validate(sent)
        return sent


class OwnSession(BaseModel):
    """What the caller's graph session holds: its nodes and relationships, and the model nodes it
    labels, gives properties or relates."""

    read: Literal["session"]


Asked = WholeQuery | OwnSession


@dataclass(frozen=True)
class Graph:
    nodes: list[ExportedNode]
    edges: list[ExportedEdge]
    types: ModelTypes


@dataclass(frozen=True)
class _Reader:
    """The caller an export is read as."""

    request: Request
    state: Any
    role_id: str
    #: The role's label map, and the one its graph session's reads compile over.
    model: Any
    label_map: Any
    session: TempSession | None


class _Refused(Exception):
    """A read of the export was answered with an error: ``response``."""

    def __init__(self, response: Response) -> None:
        super().__init__(response.status_code)
        self.response = response


def _over_limit() -> ApiError:
    return ApiError(
        413,
        "cypher.export_over_limit",
        f"An export holds at most {EXPORT_LIMIT} nodes and relationships, and this one has more. "
        "Nothing was exported. Narrow what is exported.",
        limit=EXPORT_LIMIT,
    )


@dataclass
class _Elements:
    """The nodes and relationships read so far, each once, by its id."""

    nodes: dict[Any, dict[str, Any]] = field(default_factory=dict)
    edges: dict[Any, dict[str, Any]] = field(default_factory=dict)

    def take(self, value: Any) -> None:
        """Every node and relationship ``value``, a column's of an answer, is or holds."""
        if isinstance(value, list):
            for item in value:
                self.take(item)
        elif isinstance(value, dict):
            if "startNode" in value:
                self.edges.setdefault(value["identity"], value)
                self.take([value["startNode"], value["endNode"]])
            elif "properties" in value:
                self.nodes.setdefault(value["id"], value)
            elif "edges" in value:  # a path
                self.take([value["nodes"], value["edges"]])
        if len(self.nodes) + len(self.edges) > EXPORT_LIMIT:
            raise _over_limit()

    def graph(self, types: ModelTypes, given: dict[Any, _Known]) -> Graph:
        """The elements as they are written, each node by the label it is known by (``given``,
        where the graph session gave it others) and each relationship by its ends' same labels."""
        known = {
            i: given[i] if i in given else _Known.as_read(node) for i, node in self.nodes.items()
        }
        edge_types = dict(types.edges)
        edges = []
        for i, edge in self.edges.items():
            start, end = known[edge["start"]], known[edge["end"]]
            read_as = (edge["type"], edge["startNode"]["label"], edge["endNode"]["label"])
            if read_as in types.edges:
                # A relationship's types are found by its ends' labels as it is written.
                written_as = (edge["type"], start.label, end.label)
                edge_types[written_as] = {
                    **edge_types.get(written_as, {}),
                    **types.edges[read_as],
                }
            edges.append(
                ExportedEdge(
                    id=i,
                    start=edge["start"],
                    end=edge["end"],
                    type=edge["type"],
                    startNodeLabel=start.table_label,
                    endNodeLabel=end.table_label,
                    startLabel=start.label,
                    endLabel=end.label,
                    properties=edge["properties"],
                )
            )
        nodes = [
            ExportedNode(
                id=i,
                label=known[i].label,
                tableLabel=known[i].table_label,
                labels=known[i].others,
                properties=node["properties"],
            )
            for i, node in self.nodes.items()
        ]
        return Graph(nodes, edges, replace(types, edges=edge_types))


@dataclass(frozen=True)
class _Known:
    """What a node is known in Neo4j by, and the other labels it is given there."""

    label: str
    table_label: str
    others: list[str] = field(default_factory=list)

    @classmethod
    def as_read(cls, node: dict[str, Any]) -> _Known:
        # A node a statement made for its own answer (REQ-2168) names every label it has.
        others = [label for label in node.get("labels", ()) if label != node["label"]]
        # One read through its domain names its table in its label alone (ExportedNode).
        return cls(node["label"], node.get("tableLabel", ""), others)


async def gather(
    request: Request, asked: Asked, domains: list[str] | None
) -> Graph | Response:  # REQ-713
    """The graph ``asked`` for, read as the caller, or the refusal. ``domains``: as on
    ``/data/cypher``, the domain filter's selection a query's wildcards reach."""
    from provisa.api.app import state
    from provisa.api.rest import cypher_session
    from provisa.api.rest.cypher_exec import _build_label_map, _resolve_role_id
    from provisa.api.rest.cypher_router import cypher_error
    from provisa.ephemeral import seam
    from provisa.security.selected_domains import wildcards_within

    role_id = _resolve_role_id(request, state)
    ctx = state.contexts.get(role_id)
    if ctx is None:
        return cypher_error(
            503, "data.no_schema_for_role", f"No schema for role '{role_id}'", role_id=role_id
        )

    async def read(held: Any) -> Graph | Response:
        model = _build_label_map(ctx, role_id, state)
        label_map = seam.label_map(model, held.session)
        reader = _Reader(request, state, role_id, model, label_map, held.session)
        try:
            if isinstance(asked, WholeQuery):
                with wildcards_within(None if domains is None else frozenset(domains)):
                    elements = await _of_query(reader, asked)
            else:
                elements = await _of_session(reader)
        except _Refused as refused:
            return refused.response
        if not elements.nodes:
            raise ApiError(
                400,
                "cypher.export_empty",
                "There is nothing to export: no node or relationship was found.",
            )
        return elements.graph(ModelTypes.of(label_map), await _given(reader))

    return await cypher_session.read(request, read, lambda answer: isinstance(answer, Response))


# --- what a query answers -----------------------------------------------------------------------


async def _of_query(reader: _Reader, asked: WholeQuery) -> _Elements:
    from provisa.api.mcp.statement_changes import (
        ChangeNotRun,
        NotJudged,
        refuse_no_query_commands,
    )
    from provisa.api.rest.registered_call import is_call
    from provisa.cypher.command_call import CommandCallRefused
    from provisa.cypher.parser import split_cypher_statements, writes_in

    # The one statement, less what ends or surrounds it, as the graph page's own run of it is
    # split. Several are refused as /data/cypher refuses them: by the text as it was sent.
    split = split_cypher_statements(asked.query)
    query = split[0] if len(split) == 1 else asked.query
    if writes_in(query):
        # Asked before anything runs: an export does not make a statement's changes again.
        raise ApiError(
            400,
            "cypher.export_writes",
            "This statement changes data, and an export only reads. Export a query that reads "
            "what it wrote.",
        )
    if is_call(query, asked.variables):
        raise _no_graph()
    try:
        # Planning a query runs the commands it calls, so they are looked for before it is planned.
        refuse_no_query_commands(reader.state, reader.role_id, query, asked.variables)
    except (CommandCallRefused, NotJudged) as exc:
        # A call that cannot be made, or that hands a command what cannot be told to be a read.
        raise ApiError(400, "cypher.command_call_refused", str(exc), reason=str(exc)) from exc
    except ChangeNotRun as exc:
        raise ApiError(
            400,
            "cypher.export_runs_command",
            "This query calls a command that is not a query, and an export only reads. Nothing "
            "was run. Export a query that calls no such command.",
        ) from exc
    elements = _Elements()
    await _take_answer(reader, query, asked.variables, elements.take)
    return elements


def _no_graph() -> ApiError:
    return ApiError(
        400,
        "cypher.export_no_graph",
        "This query returns no node, relationship or path, so there is nothing to export. Return "
        "one of them in a column of its own.",
    )


async def _take_answer(
    reader: _Reader, query: str, params: dict[str, Any], take: Callable[[Any], None]
) -> None:
    """Give ``take`` each node, relationship and path ``query`` answers, read as ``/data/cypher``
    reads it; an answer that is not whole is refused."""
    from provisa.api.rest import cypher_router
    from provisa.core.statement_warnings import collecting_apart

    body = cypher_router.CypherRequest(query=query, variables=params)
    with collecting_apart() as said:
        planned = await cypher_router.planned_read(body, reader.request, row_bound=EXPORT_LIMIT + 1)
        if isinstance(planned, Response):
            raise _Refused(planned)
        if not planned.drawn:
            raise _no_graph()
        answer = await cypher_router._answered_read(  # pyright: ignore[reportPrivateUsage]
            planned,
            body,
            None,
            reader.state,
            internal=False,
            for_write=False,
            sql_shown=cypher_router.sql_shown_to(reader.state, reader.role_id),
        )
    if answer.status_code != 200:
        raise _Refused(answer)
    cut = next((w for w in said if w.code in _PARTIAL), None)
    if cut is not None:
        raise ApiError(
            413,
            "cypher.export_cut",
            f"An export is whole or not made, and this answer is not whole: {cut.message} "
            "Nothing was exported.",
            reason=cut.message,
        )
    rows = loads(bytes(answer.body))["rows"]
    if len(rows) > EXPORT_LIMIT:
        raise _over_limit()
    for row in rows:
        for column in planned.drawn:
            take(row[column])


# --- what the caller's graph session holds ------------------------------------------------------


async def _of_session(reader: _Reader) -> _Elements:  # REQ-2176
    from provisa.api.rest.graph_tools_router import imputed_reads
    from provisa.ephemeral import store
    from provisa.graph_analytics import nodes

    state, session = reader.state, reader.session
    assert session is not None, "the caller's graph session is bound for the read"
    graph = store.graph(session)
    rels = sorted(
        await _held(reader, store.RELS), key=lambda r: (r["type"], r["from_id"], r["to_id"])
    )
    props = [
        row[store.NODE_ID]
        for type_name in sorted(graph.model_props)
        for row in await _held(reader, store.props_table(type_name))
    ]
    touched = dict.fromkeys(
        [
            *graph.node_keys,
            *(row[store.NODE_ID] for row in await _held(reader, store.NODE_LABELS)),
            *props,
            *(rel[end] for rel in rels for end in ("from_id", "to_id")),
        ]
    )
    if len(touched) + len(rels) > EXPORT_LIMIT:
        raise _over_limit()
    numbers = await nodes.ids_of(state, touched)

    elements = _Elements()
    known = await nodes.identities_of(state, numbers.values())
    for asked in nodes.statements_for(state, reader.role_id, known):
        params = {f"i{n}": i for n, i in enumerate(asked.ids)}
        listed = ", ".join(f"${name}" for name in params)
        await _take_answer(
            reader,
            f"MATCH ({asked.pattern}) WHERE id(n) IN [{listed}] RETURN n",
            params,
            elements.take,
        )

    own = {store.session_node_number(rel[store.REL_ID]) for rel in rels}

    def take_own(edge: dict[str, Any]) -> None:
        # The model's relationships of a type the session holds too are read by its name.
        if edge["identity"] in own:
            elements.take(edge)

    for batch in _batches(rels, _BATCH):
        ends = dict.fromkeys(numbers[rel[end]] for rel in batch for end in ("from_id", "to_id"))
        _model, reads = await imputed_reads(list(ends), reader.model, state, "r")
        for _rel_type, statement in reads:
            await _take_answer(reader, statement, {}, take_own)
    return elements


def _batches[T](items: list[T], size: int) -> Iterable[list[T]]:
    return (items[at : at + size] for at in range(0, len(items), size))


async def _held(reader: _Reader, table: str) -> list[dict[str, Any]]:
    """The rows the session's own ``table`` holds."""
    from provisa.pgwire import temp_exec

    session = reader.session
    if session is None or table not in session.tables:
        return []  # nothing of its kind was ever written to the session
    names = [name for name, _ in session.tables[table].columns]
    rows = await temp_exec.held_rows(reader.state, session, table)
    return [dict(zip(names, row, strict=True)) for row in rows]


async def _given(reader: _Reader) -> dict[Any, _Known]:  # REQ-2176
    """What each node the graph session made, or gave a label, is known by: one it made by the
    first label it was given, a model node by its own."""
    from provisa.ephemeral import store
    from provisa.graph_analytics import nodes

    if reader.session is None:
        return {}
    graph = store.graph(reader.session)
    out: dict[Any, _Known] = {}
    for key, labels in graph.node_keys.items():
        first, *others = labels
        out[store.session_node_number(key)] = _Known(first, first, others)
    tags: dict[str, list[str]] = {}
    for row in await _held(reader, store.NODE_LABELS):
        if row[store.NODE_ID] not in graph.node_keys:
            tags.setdefault(row[store.NODE_ID], []).append(row["label"])
    tables = {nm.label: nm.table_label for nm in reader.model.nodes.values()}
    for identity, number in (await nodes.ids_of(reader.state, tags)).items():
        own = identity.partition("|")[0]
        if own in tables:  # a type the role is served; it reads no node of another
            out[number] = _Known(own, tables[own], sorted(set(tags[identity]) - {own}))
    return out
