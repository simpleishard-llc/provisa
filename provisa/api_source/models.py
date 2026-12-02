# Copyright (c) 2026 Kenneth Stott
# Canary: 31973b3d-4288-4201-a2d0-54b9c46e14de
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Pydantic models for API data sources (Phase U)."""

# Requirements: REQ-119, REQ-295, REQ-297, REQ-298, REQ-299, REQ-318, REQ-1874

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from provisa.core.auth_models import ApiAuth
from provisa.core.paging import PaginationConfig


class ApiSourceType(str, Enum):  # REQ-295, REQ-297, REQ-298
    openapi = "openapi"
    graphql_api = "graphql_api"
    grpc_api = "grpc_api"
    neo4j = "neo4j"  # REQ-1668: Cypher over the Neo4j HTTP Query API
    sparql = "sparql"  # REQ-1683: SPARQL over the SPARQL 1.1 protocol
    quickbooks = "quickbooks"  # REQ-2197: the Accounting API's query endpoint


class ParamType(str, Enum):  # REQ-299, REQ-599
    query = "query"
    path = "path"
    body = "body"
    header = "header"
    variable = "variable"  # GraphQL variable


class ApiColumnType(str, Enum):  # REQ-119, REQ-299
    string = "string"
    integer = "integer"
    number = "number"
    boolean = "boolean"
    jsonb = "jsonb"
    # A date or a timestamp, given as its ISO 8601 text (a Cypher date, an API's date field).
    date = "date"
    timestamp = "timestamp"


def operation_key(method: str, path: str) -> str:  # REQ-1874
    """How an operation is named among a source's per-operation headers: ``"GET /v1/x"``."""
    return f"{method.upper()} {path}"


class ApiSource(BaseModel):  # REQ-295, REQ-297, REQ-298
    id: str
    type: ApiSourceType
    base_url: str
    spec_url: str | None = None
    auth: ApiAuth | None = None
    # Sent with every call to the source, beside its auth. A branded source's are its brand's
    # (openapi.brands), derived when the source is loaded and never stored.
    headers: dict[str, str] = {}
    # REQ-1874: sent beside ``headers`` with one operation's calls only, by
    # ``operation_key`` ("GET /v1/x"): a brand's version as each operation declares
    # it. Derived when the source is loaded and never stored.
    operation_headers: dict[str, dict[str, str]] = {}

    def headers_for(self, method: str, path: str) -> dict[str, str]:
        """What a call of the operation ``method`` ``path`` carries beside its auth."""
        return {**self.headers, **self.operation_headers.get(operation_key(method, path), {})}


class ApiColumn(BaseModel):  # REQ-299, REQ-599
    name: str
    type: ApiColumnType
    filterable: bool = True
    param_type: ParamType | None = None
    param_name: str | None = None
    # A param whose name collides with a response field is merged into one entry carrying both
    # param_type and the response value. param_only marks the entries that carry NO response value,
    # so param_type alone must never be read as "not in the response".
    param_only: bool = False
    object_fields: list[dict] = []
    description: str | None = None


class PromotionConfig(BaseModel):  # REQ-119
    jsonb_column: str
    field: str  # dot-path e.g. "address.city"
    target_column: str
    target_type: str  # integer, numeric, boolean, timestamptz, text


class ApiEndpoint(BaseModel):  # REQ-119, REQ-295, REQ-297, REQ-298, REQ-299, REQ-318
    id: int | None = None
    source_id: str
    path: str
    method: str = "GET"
    table_name: str
    columns: list[ApiColumn]
    ttl: int = 300
    response_root: str | None = None
    error_path: str | None = None
    pk_column: str | None = None
    pagination: PaginationConfig | None = None
    max_concurrency: int | None = None  # caps parallel path-param fetches; None = unlimited
    default_params: dict = Field(
        default_factory=dict
    )  # query params used for initial cache population
    # REQ-119: JSONB field promotions → PG generated columns (registered + filterable).
    promotions: list[PromotionConfig] = Field(default_factory=list)
    # Phase AO: query-API sources (Neo4j, SPARQL)
    # "neo4j_tx": the transaction API's ``{"statements": [{"statement": …}]}`` envelope (REQ-1668)
    # "json_value": the endpoint's one body parameter is the whole JSON body (a batch operation's
    # list of keys, REQ-2100)
    body_encoding: Literal["json", "form", "neo4j_tx", "json_value"] | None = None
    query_template: str | None = None  # Cypher or SPARQL query
    response_normalizer: str | None = None  # e.g. "neo4j_tabular" or "sparql_bindings"
    # REQ-1874: sent with this endpoint's calls beside its source's headers: a brand's version as
    # its operation declares it (ApiSource.operation_headers). Derived at load, never stored.
    headers: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _endpoint_paging(self) -> "ApiEndpoint":
        # The row's pagination is copied from its table's (provisa.core.paging); an endpoint is
        # paged by a declared type, never by a connection table's row bound.
        if self.pagination is not None and not self.pagination.is_endpoint:
            raise ValueError(
                f"api endpoint {self.table_name!r}: its pagination declares no paging type"
            )
        return self
