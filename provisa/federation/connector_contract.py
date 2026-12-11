# Copyright (c) 2026 Kenneth Stott
# Canary: 2485c918-8efa-46f5-83f5-c9a62464dcac
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The source contract every connector Provisa calls itself provides, other than a SQL database's
(REQ-1756, REQ-863): its capabilities, the plan of a read and the call.

A plan is made before any call: the arguments the call is given and whether the rows it returns
are the read's complete dataset -- every condition, the ordering, the limit and every column
handled, with no row rule or mask of the role's on it. A complete dataset is the answer; any other
read's rows are landed and the engine runs the statement over them, the arguments a pre-filter
only. Routing's trusted_to_answer gate reads the plan and nothing else of the connector.

Provisa's own connectors implement the contract in their own code (Qdrant, the API caller's
sources, SPARQL). A code source's function cannot, so its proxy implements it on its behalf
(codesource.proxy). A SQL database is read through its driver, judged by the dialect capability
list, and a source the engine reads through its own connector is the engine's: neither has one.

v1: Qdrant reports a complete dataset for what it answers exactly (a similarity top-k, a
retrieve by id, a scroll); a code source for any statement over its own tables (DuckDB answers it
over their functions' rows, codesource.proxy); every other connector declares no capability and
lands. The target
shape of a capability, for later: the comparators it evaluates exactly, per data type; the
ordering, by one key or several, in which directions; and the limit, as offset and length."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from sqlglot import exp


@dataclass(frozen=True)
class Read:
    """One read of a table by a statement (REQ-913): the governed statement as its tree.

    The tree is the caller's: a connector reads it and never changes it, copying it before any
    change of its own. None is a call made for its arguments alone -- an API endpoint, a remote
    GraphQL field, a remote gRPC method -- which the connector plans from ``arguments``."""

    table: dict
    name: str  # the name the statement reads it by
    statement: exp.Expr | None
    source_id: str = ""
    arguments: dict | None = None  # the arguments the statement names for the read itself
    # The connector's own registration of what it calls, when the caller holds it: an API
    # endpoint and its source, a remote GraphQL field's request, a gRPC method's.
    registration: Any = None


@dataclass(frozen=True)
class Plan:
    """What a connector's call is given for a read, and whether its rows are the read's answer."""

    read: Read
    arguments: dict = field(default_factory=dict)
    complete_dataset: bool = False
    incomplete_because: str | None = None  # named in the route's reason


class SourceContract(ABC):
    """A connector's side of the source contract."""

    @abstractmethod
    async def plan(self, state: Any, read: Read, ctx: Any = None) -> Plan:
        """The read's plan, before any call."""

    @abstractmethod
    async def call(self, state: Any, plan: Plan) -> Any:
        """The rows the plan's call returns."""


class Lands(SourceContract):
    """A connector that declares no capability (v1): every read is incomplete and lands. Its
    call is its own (api_source.contract, graphql_remote.contract,
    source_adapters.grpc_remote_contract): the one place its remote is called."""

    def __init__(self, kind: str) -> None:
        self.kind = kind

    async def plan(self, state: Any, read: Read, ctx: Any = None) -> Plan:
        return Plan(
            read=read,
            arguments=dict(read.arguments or {}),
            incomplete_because=f"a {self.kind} source declares no capability",
        )


_CONTRACTS: dict[str, SourceContract] = {}


def contract_for(source_type: str) -> SourceContract | None:
    """``source_type``'s contract, or None for a SQL database or a source the engine reads."""
    if not _CONTRACTS:
        from provisa.api_source.contract import ApiEndpointContract
        from provisa.codesource.languages import CODE_SOURCE_TYPES
        from provisa.codesource.proxy import CodeProxy
        from provisa.graphql_remote.contract import GraphqlRemoteContract
        from provisa.qdrant.contract import QdrantContract
        from provisa.source_adapters.grpc_remote_contract import GrpcRemoteContract

        _CONTRACTS.update(
            {
                **{t: CodeProxy() for t in CODE_SOURCE_TYPES},
                "qdrant": QdrantContract(),
                "openapi": ApiEndpointContract("REST"),
                "graphql_api": ApiEndpointContract("GraphQL API"),
                "grpc_api": ApiEndpointContract("gRPC"),
                "sparql": ApiEndpointContract("SPARQL"),
                "neo4j": ApiEndpointContract("Neo4j"),
                "graphql_remote": GraphqlRemoteContract("GraphQL remote"),
                "grpc_remote": GrpcRemoteContract("gRPC remote"),
                "quickbooks": ApiEndpointContract("QuickBooks Online"),  # REQ-2197
            }
        )
    return _CONTRACTS.get(source_type)
