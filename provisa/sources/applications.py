# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 0257f15f-8f08-4254-8456-6706ccb830ad
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which source types and brands read a business application (REQ-2282), each listed once, here.

Every source type is in one of :data:`APPLICATION_TYPES` and :data:`OTHER_TYPES`, and every brand
(a named system carried by a type) in one of :data:`APPLICATION_BRANDS` and :data:`OTHER_BRANDS`.

An application says which of its tables' columns are prose, where its connector is: a type by its
descriptor's ``supplied_tags``, a brand by its ``prose``. One whose tables are the customer's own
says which of its field types are prose (:data:`PROSE_FIELD_TYPES`). One with none says so here,
with why (:data:`NO_PROSE`). Registering one of its tables tags those columns ``natural_language``
(:mod:`provisa.core.registration_tags`). An application that does neither fails
tests/unit/test_every_application_declares_its_prose.py by name, as does a type or brand in no set.

The prose of a database, a warehouse, a file or a stream is found from a sample of its values
(:mod:`provisa.entities.prose`). A generic API (OpenAPI, GraphQL, gRPC, OData) is listed with the
applications: it is how a branded one is read, and a read of it is a call of its API, never a
sample.
"""

# Requirements: REQ-2282, REQ-2251

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from provisa.core.source_type_descriptor import descriptor

APPLICATION_TYPES: frozenset[str] = frozenset(
    {
        "airtable",
        "auth0",
        "aws_cognito",
        "calcom",
        "calendly",
        "clerk",
        "cloudops",
        "google_workspace",
        "graphql_remote",
        "gravatar",
        "grpc_remote",
        "hubspot",
        "infura",
        "jira",
        "microsoft_365",
        "notion",
        "odata",
        "openapi",
        "orb",
        "powerbi",
        "paddle",
        "quickbooks",
        "salesforce",
        "servicenow",
        "sharepoint",
        "slack",
    }
)

#: Databases, warehouses, lakes, files, streams and code; published data (``govdata``); and
#: Provisa's own (the checkers, the profiler, the derived source).
OTHER_TYPES: frozenset[str] = frozenset(
    {
        "airport",
        "athena",
        "bigquery",
        "cassandra",
        "clickhouse",
        "cloudflare_d1",
        "cockroachdb",
        "cosmosdb",
        "csv",
        "data_profiler",
        "databricks",
        "dbt",
        "delta_lake",
        "derived",
        "druid",
        "duckdb",
        "dynamodb",
        "elasticsearch",
        "exasol",
        "fabric",
        "files",
        "firebase",
        "firebird",
        "go",
        "google_sheets",
        "govdata",
        "great_expectations",
        "greenplum",
        "hive",
        "hive_s3",
        "hiveserver2",
        "iceberg",
        "ingest",
        "jdbc",
        "kafka",
        "logflare",
        "logs",
        "mariadb",
        "mongodb",
        "motherduck",
        "mysql",
        "neo4j",
        "node",
        "oracle",
        "parquet",
        "pinot",
        "postgresql",
        "prometheus",
        "python",
        "qdrant",
        "redis",
        "redshift",
        "rss",
        "rust",
        "s3_vectors",
        "saphana",
        "singlestore",
        "snowflake",
        "soda",
        "spark",
        "sparql",
        "splunk",
        "sqlite",
        "sqlserver",
        "synapse",
        "tidb",
        "traces",
        "trino",
        "websocket",
        "yugabytedb",
    }
)

APPLICATION_BRANDS: frozenset[str] = frozenset(
    {"datahub", "github", "gitlab", "looker", "openmetadata", "sap", "shopify", "stripe"}
)

#: Published data, read as files or through a SPARQL endpoint.
OTHER_BRANDS: frozenset[str] = frozenset({"wikidata", "wikipedia"})

_OPERATORS_OWN = "a generic API: its tables are its operator's, and a brand it carries has its own"
_JSON_ONLY = "its tables serve their text inside a JSON column"

#: The applications, types and brands, that declare no prose column, each with why.
NO_PROSE: Mapping[str, str] = MappingProxyType(
    {
        "auth0": "its users hold identifiers, names and states",
        "aws_cognito": "its users hold identifiers, names and states",
        "calcom": _JSON_ONLY,
        "calendly": _JSON_ONLY,
        "cloudops": "its tables are an inventory: names, identifiers and settings",
        "datahub": "every aspect of an entity is a JSON column",
        "graphql_remote": _OPERATORS_OWN,
        "grpc_remote": _OPERATORS_OWN,
        "infura": "its tables hold a blockchain's records",
        "odata": _OPERATORS_OWN,
        "openapi": _OPERATORS_OWN,
        "sap": "its entity sets are each system's own, and their metadata marks no prose",
    }
)


#: The applications whose tables are the customer's own (its bases, data sources, lists), so no
#: column of them can be named ahead: the field types, as the application itself names them, that
#: are prose. A column of such a table is prose when the type its connector gives for the column at
#: registration is one of these (:func:`provisa.core.registration_tags.prose_by_field_type`).
PROSE_FIELD_TYPES: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        # Long text, plain and formatted (the base schema's field ``type``).
        "airtable": frozenset({"multilineText", "richText"}),
        # A data source's property ``type``.
        "notion": frozenset({"rich_text"}),
        # A list field's ``TypeAsString``: Multiple lines of text.
        "sharepoint": frozenset({"Note"}),
    }
)

#: Of :data:`PROSE_FIELD_TYPES`, each whose connector does not give the field type at registration
#: yet, with what is missing. Until it does, registering its table tags no prose; giving it is
#: adding the type's ``supplied_tags`` hook, which takes the type off this list.
#: The stubs are those of REQ-2251.
FIELD_TYPE_NOT_GIVEN: Mapping[str, str] = MappingProxyType(
    {
        "airtable": (
            "no connector serves its tables (a registrable stub): one must register a "
            "base's table with each column's field type from the base's schema "
            "(GET /v0/meta/bases/{baseId}/tables, each field's type)"
        ),
        "notion": (
            "no connector serves its tables (a registrable stub whose wrapper serves "
            "pages with their properties inside a JSON column): one must register a data source "
            "(database) as a table, a column per property, with each property's type"
        ),
        "sharepoint": (
            "the Calcite adapter gives note, text and choice fields alike as varchar: it must "
            "serve, in each schema, a field list _sharepoint_fields (list_name, column_name, "
            "data_type, field_type, ordinal_position), read for one list_name at a time, each "
            "field_type the field's TypeAsString as SharePoint gives it (Note, Text, Choice, ...)"
        ),
    }
)


def prose_is_sampled(source_type: str) -> bool:
    """Whether the prose of a ``source_type`` table is found from a sample of its values: not an
    application's, and not one whose connector supplies its tables' tags (REQ-1375)."""
    return source_type not in APPLICATION_TYPES and descriptor(source_type).supplied_tags is None
