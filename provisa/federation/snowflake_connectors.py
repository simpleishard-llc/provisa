# Copyright (c) 2026 Kenneth Stott
# Canary: e0d62002-4bc1-4d47-a253-a2e9e24c04e2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Snowflake object/lake ATTACH connectors — zero-copy external links (REQ-988).

Snowflake reads object/lake data on cloud storage IN PLACE via an EXTERNAL STAGE + EXTERNAL TABLE
(``CREATE STAGE … URL=… CREDENTIALS=…`` then ``CREATE EXTERNAL TABLE … LOCATION=@stage FILE_FORMAT=…``),
and Iceberg via native Iceberg tables. So parquet/csv/json/iceberg/delta sources attach as a live
``ATTACH_R`` → SCAN — no landing. Credentials + the cloud location come from the source config; the
runtime INSTALLS the stage and VALIDATES the attach (reads a row) before exposing it.

Not live-verified: no Snowflake account is available in this environment. The connector shape, DDL,
and validation mirror the Databricks/BigQuery external-link connectors, which are live-verified.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from provisa.federation.connector_base import Capability, Connector, Mechanism

if TYPE_CHECKING:
    from provisa.core.models import Source

# source_type → Snowflake FILE_FORMAT TYPE.
_SF_FORMAT = {
    "parquet": "PARQUET",
    "csv": "CSV",
    "json": "JSON",
    "iceberg": "ICEBERG",
    "delta_lake": "DELTA",
}


class _SnowflakeObjectLinkConnector(Connector):
    """A Snowflake external-table link over cloud object/lake storage (ATTACH_R → SCAN)."""

    engine = "snowflake"
    mechanism = Mechanism.SCAN  # external table reads the object/lake in place — no copy (REQ-951)

    def capability(self) -> Capability:
        return Capability(predicate_pushdown=True, aggregate_pushdown=True, write=False)

    def details(self, source: "Source") -> dict:
        hints = getattr(source, "federation_hints", {}) or {}
        return {
            "format": _SF_FORMAT[self.source_type],
            "location": getattr(source, "path", None),  # s3:// / gcs:// / azure:// URI
            "credential": {
                "access_key_id": hints.get("access_key_id"),
                "secret_access_key": hints.get("secret_access_key"),
                "endpoint": hints.get("endpoint"),  # S3-compatible (e.g. R2) endpoint, if any
            },
        }


class SnowflakeParquetLinkConnector(_SnowflakeObjectLinkConnector):
    source_type = "parquet"
    key = "snowflake_parquet_link"


class SnowflakeCsvLinkConnector(_SnowflakeObjectLinkConnector):
    source_type = "csv"
    key = "snowflake_csv_link"


class SnowflakeJsonLinkConnector(_SnowflakeObjectLinkConnector):
    source_type = "json"
    key = "snowflake_json_link"


class SnowflakeIcebergLinkConnector(_SnowflakeObjectLinkConnector):
    source_type = "iceberg"
    key = "snowflake_iceberg_link"


class SnowflakeDeltaLinkConnector(_SnowflakeObjectLinkConnector):
    source_type = "delta_lake"
    key = "snowflake_delta_link"


def snowflake_object_link_connectors() -> list[Connector]:
    return [
        SnowflakeParquetLinkConnector(),
        SnowflakeCsvLinkConnector(),
        SnowflakeJsonLinkConnector(),
        SnowflakeIcebergLinkConnector(),
        SnowflakeDeltaLinkConnector(),
    ]


def stage_and_external_table_ddl(
    database: str, schema: str, table: str, stage: str, details: dict
) -> list[str]:
    """The SQL to INSTALL an external stage + EXTERNAL TABLE over the source's cloud location, plus a
    validation SELECT. A single-file URI is split into its directory (the stage URL) and file name
    (an external-table PATTERN). Credentials ride the stage; an S3-compatible ENDPOINT (e.g. R2) is
    passed when present. A source with no ``location`` is a config error (never a guessed URI)."""
    location = details.get("location")
    if not location:
        raise ValueError("snowflake external-link source has no 'path' (cloud URI)")
    fmt = details["format"]
    cred = details.get("credential") or {}
    # dir vs file: a URI ending in a file name stages the directory and PATTERN-matches the file.
    last = location.rsplit("/", 1)[-1]
    if "." in last:
        url, pattern = location.rsplit("/", 1)[0] + "/", last
    else:
        url, pattern = location.rstrip("/") + "/", None
    import sqlglot.expressions as exp

    from provisa.federation.sql_nodes import create_schema, select_all
    from provisa.federation.sql_nodes import table as table_node

    def prop(key: str, value: exp.Expr) -> exp.Property:
        return exp.Property(this=exp.var(key), value=value)

    stage_props: list[exp.Expr] = []
    if cred.get("access_key_id"):
        stage_props.append(
            exp.CredentialsProperty(
                expressions=[
                    prop("AWS_KEY_ID", exp.Literal.string(cred["access_key_id"])),
                    prop("AWS_SECRET_KEY", exp.Literal.string(cred["secret_access_key"])),
                ]
            )
        )
    # An S3-compatible ENDPOINT (R2, MinIO, ...) requires the s3compat:// URL scheme rather than
    # s3:// — Snowflake rejects ENDPOINT on the default (real AWS S3) storage type with "Endpoint
    # cannot be used with storage type S3". STORAGE_PROVIDER is a STORAGE INTEGRATION property, not
    # a CREATE STAGE property, so it does not appear here (credentials ride the stage directly).
    # ENDPOINT is a bare host (no scheme) — Snowflake rejects a URL-shaped value.
    if cred.get("endpoint"):
        url = url.replace("s3://", "s3compat://", 1)
        stage_props.append(
            prop("ENDPOINT", exp.Literal.string(cred["endpoint"].split("://", 1)[-1]))
        )
    stage_props.insert(0, prop("URL", exp.Literal.string(url)))
    fq = table_node(database, schema, table)
    stage_fq = table_node(database, schema, stage)
    # A stage is named by ``@`` and its quoted name, as SQLGlot reads LOCATION = @stage.
    located: list[exp.Expr] = [
        exp.ExternalProperty(),
        exp.LocationProperty(this=exp.var("@" + stage_fq.sql("snowflake"))),
    ]
    if pattern:
        located.append(prop("PATTERN", exp.Literal.string(f".*{pattern}")))
    located += [
        exp.FileFormatProperty(expressions=[prop("TYPE", exp.var(fmt))]),
        prop("AUTO_REFRESH", exp.false()),
    ]
    statements: list[exp.Expr] = [
        exp.Create(this=table_node(database), kind="DATABASE", exists=True),
        create_schema(table_node(database, schema)),
        exp.Create(
            this=stage_fq,
            kind="STAGE",
            replace=True,  # REQ-1914: one left there is of the connection it was made with
            properties=exp.Properties(expressions=stage_props),
        ),
        exp.Create(
            this=fq.copy(),
            kind="TABLE",
            replace=True,
            properties=exp.Properties(expressions=located),
        ),
        select_all(fq.copy()).limit(1),  # validate the external attach (creds + reachability)
    ]
    return [statement.sql("snowflake") for statement in statements]
