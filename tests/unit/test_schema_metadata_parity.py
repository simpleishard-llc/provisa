# Copyright (c) 2026 Kenneth Stott
# Canary: 988e1f99-b77b-45d4-99a2-7fa50b679fde
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Phase 0 gate: assert the SQLAlchemy Core metadata in schema_admin.py /
schema_org.py mirrors the authoritative DDL (schema.sql + billing + audit).

Parses the SQL to extract table -> {columns, primary key} and compares against
the metadata: same tables per bucket, same column names, same PK columns, and
type *family* parity (PG-specific types map to their portable substitutes:
JSONB/TEXT[] -> JSON, SERIAL -> int, BIGSERIAL -> bigint, TIMESTAMPTZ ->
timestamp, BYTEA -> binary, DOUBLE PRECISION -> float). pgvector's
public.vector has no portable substitute and is its own family (REQ-2185).
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    Integer,
    LargeBinary,
    Text,
    Uuid,
)

from provisa.audit.query_log import AUDIT_SCHEMA_SQL
from provisa.core import schema_admin, schema_org
from provisa.core.pgvector import Vector

SCHEMA_SQL = Path(__file__).parents[2] / "provisa" / "core" / "schema.sql"

# The org/user/invite registry is authored ONLY as portable SQLAlchemy metadata
# (schema_admin.REGISTRY_TABLES, created via metadata.create_all on the platform
# control plane, which may be any SQLAlchemy backend). It has no raw-SQL DDL to
# mirror, so it is excluded from SQL<->metadata parity and asserted structurally.
REGISTRY_ONLY_TABLES = {
    # REQ-1916: the platform state store's cluster node list. Portable metadata only.
    "cluster_nodes",
    # REQ-812: the platform state store's running client-started Kafka sinks. Portable metadata only.
    "running_sinks",
    # REQ-1900: the platform state store's open MCP sessions. Portable metadata only.
    "mcp_sessions",
    # REQ-1429: the platform state store's record of each coordinator's system catalogs.
    "engine_system_catalogs",
    "orgs",
    "user_profiles",
    # REQ-1263: each person's last sign-in. Portable metadata only.
    "user_sign_ins",
    "user_org_memberships",
    "local_users",
    # The simple provider's stored user ids (a GUID per configured username). Portable metadata only.
    "simple_user_ids",
    "org_invites",
    # REQ-1250: requests to join an org, the inverse of org_invites. Portable metadata only.
    "org_join_requests",
    # REQ-1306: the auto-join opt-out written when a user deliberately leaves an org.
    "org_auto_join_optouts",
    # Billing tables are now portable metadata too (schema_admin), created via
    # metadata.create_all — no raw SQL DDL to mirror. REQ-1355: the billing subject is ``orgs``
    # itself (already listed above); only the per-org encrypted config, ``org_config``, is separate.
    "org_config",
    # REQ-1263: personal access tokens, the cross-surface credential. Platform plane, so
    # portable metadata only.
    "personal_access_tokens",
    # REQ-2226: the minted call-scoped token a code source's worker reads its table with; retired
    # when the call ends. Platform plane (a connection reaches any node), portable metadata only.
    "minted_call_tokens",
    # REQ-2006: the demo sandboxes, each an org of its own; beside ``orgs`` on the platform plane.
    # Portable metadata only.
    "demo_sandboxes",
    # REQ-2006: the demo each ended visitor's sandbox was of. Portable metadata only.
    "ended_sandboxes",
    # REQ-2006: the visits to the live demos, kept after their sandboxes. Portable metadata only.
    "demo_visits",
    # REQ-2006: each sandbox tier's last use, which every tier on the sandbox VM counts before
    # stopping it. Portable metadata only.
    "sandbox_tier_use",
    # REQ-2006: each demo template's readiness record, beside the template org's ``orgs`` row.
    # Portable metadata only.
    "demo_template_readiness",
    # REQ-1394: the SCRAM verifier pgwire's SASL exchange reads. Keyed to the platform user
    # registry it sits beside, so portable metadata only.
    "scram_credentials",
    # REQ-1466: the deployment-wide maintenance notice, a control-plane singleton beside the
    # platform registry. Portable metadata only.
    "platform_notice",
    # REQ-1488: the per-org environment registry. It sits beside ``orgs`` on the platform plane
    # because the row must be readable to decide which schema to route to — a decision taken
    # before any org schema is open. Portable metadata only.
    "environments",
    # REQ-1504: a proposed merge names TWO environments, so it sits beside them on the platform
    # plane rather than inside either one. Portable metadata only.
    "env_merge_requests",
    # REQ-1557, REQ-1558: the org's own secrets, held beside ``orgs`` on the platform plane so
    # that a secret is resolvable before any org schema is open. Portable metadata only.
    "secrets_store",
    # REQ-1923: a source sign-in started and not yet answered by its issuer. Beside the vault
    # its credentials go to, and readable by whichever process the answer reaches. Portable
    # metadata only.
    "source_sign_ins",
    # REQ-1923: the mail platforms an organisation's sources sign in to. Beside ``orgs`` and the
    # vault its client secret is kept in. Portable metadata only.
    "org_mail_platforms",
    # REQ-1984: the package registries every Node install of an organisation goes through.
    # Beside ``orgs`` and the vault its credentials may name. Portable metadata only.
    "org_package_registries",
    # REQ-2098: the container registries a code source's built image may be pushed to. Beside
    # ``org_package_registries`` and the vault its credentials may name. Portable metadata only.
    "org_container_registries",
    # REQ-2225: the organisation's default Spark cluster. Beside ``orgs`` and the vault its
    # credential names. Portable metadata only.
    "org_spark_clusters",
    # REQ-1984: the archives uploaded as Node sources' code, by content hash. Portable metadata
    # only.
    "org_code_bundles",
    # REQ-1574: the org's key ring, held beside ``orgs`` on the platform plane so a blob is
    # decryptable before any org schema is open. Portable metadata only.
    "org_encryption_keys",
    # REQ-684, REQ-1802: the fingerprint of the key the deployment's secrets are written under,
    # beside ``secrets_store`` on the platform plane. Portable metadata only.
    "deployment_encryption_key",
    # REQ-1576: the record of what the deployment's mail transport actually delivered. Platform-
    # wide, beside the registry it reports on. Portable metadata only.
    "mail_events",
    # REQ-1910: the operator's debug-trace windows and per-role hint permission. Deployment-wide
    # operator settings read on every instance, beside the registry. Portable metadata only.
    "debug_trace_windows",
    "debug_trace_hint_roles",
    # REQ-165, REQ-1900: deployment-wide settings changed at runtime, read by every worker and
    # instance from the registry. Portable metadata only.
    "deployment_settings",
}

# No admin/platform table has raw SQL DDL any longer — all are metadata-authoritative.
ADMIN_TABLES_IN_SCHEMA_SQL: set[str] = set()

# Tables authored ONLY as portable SQLAlchemy metadata (created via metadata.create_all),
# with no raw SQL DDL to mirror — excluded from SQL<->metadata parity on either module.
METADATA_ONLY_TABLES = REGISTRY_ONLY_TABLES | {
    "sla_breach_log",
    "source_catalog_cache",
    # superadmin_bootstrap: the platform superadmin singleton (schema_admin), portable
    # metadata created via metadata.create_all — no raw SQL DDL to mirror.
    "superadmin_bootstrap",
    # erased_accounts (REQ-1312): the same shape, beside it.
    "erased_accounts",
    # provisa_sources (REQ-1742): grpc_remote_router.py's own registration log, added directly
    # to schema_org.py's portable metadata (metadata.create_all) — same shape as
    # superadmin_bootstrap, never defined in raw schema.sql.
    "provisa_sources",
}

# Tables BOTH planes hold, each its own copy. The tenant plane's is mirrored in schema.sql like
# any other tenant table; the platform plane's is portable metadata only, as every platform table
# is. config_stamp (REQ-1914): one config stamp per plane.
ON_BOTH_PLANES = {"config_stamp"}

_CONSTRAINT_KW = {
    "unique",
    "primary",
    "check",
    "foreign",
    "constraint",
    "exclude",
}


def _strip_schema_prefix(name: str) -> str:
    return name.split(".")[-1]


def _split_top_level(body: str) -> list[str]:
    """Split a CREATE TABLE body on top-level commas (ignoring parens and single-quoted literals)."""
    parts, depth, cur, in_quote = [], 0, [], False
    for ch in body:
        if ch == "'":
            in_quote = not in_quote
        elif not in_quote and ch == "(":
            depth += 1
        elif not in_quote and ch == ")":
            depth -= 1
        if ch == "," and depth == 0 and not in_quote:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if "".join(cur).strip():
        parts.append("".join(cur))
    return parts


def _sql_type_family(coldef: str) -> str:
    # Isolate the type spec: drop the leading column name, then truncate at the
    # first non-type clause so column names, DEFAULT expressions (e.g.
    # gen_random_uuid()), and CHECK literals can't be misread as the type.
    parts = coldef.strip().split(None, 1)
    spec = parts[1] if len(parts) > 1 else parts[0]
    spec_u = spec.upper()
    for kw in (
        " DEFAULT ",
        " CHECK",
        " REFERENCES",
        " GENERATED",
        " NOT NULL",
        " NULL",
        " UNIQUE",
        " PRIMARY",
    ):
        idx = spec_u.find(kw)
        if idx != -1:
            spec_u = spec_u[:idx]
    d = spec_u
    # order matters: check array and specific types first
    if re.search(r"(?:^|\.)VECTOR\b", d.strip()):
        return "vector"
    if "[]" in d:
        return "json"
    if "JSONB" in d or "JSON" in d:
        return "json"
    if "BIGSERIAL" in d:
        return "bigint"
    if "SERIAL" in d:
        return "int"
    if "UUID" in d:
        return "uuid"
    if "BYTEA" in d:
        return "binary"
    if "BOOLEAN" in d or re.search(r"\bBOOL\b", d):
        return "bool"
    if "DOUBLE PRECISION" in d or re.search(r"\bREAL\b", d) or re.search(r"\bFLOAT\b", d):
        return "float"
    if "TIMESTAMP" in d:
        return "timestamp"
    if re.search(r"\bDATE\b", d):
        return "date"
    if re.search(r"\bBIGINT\b", d):
        return "bigint"
    if re.search(r"\bINTEGER\b", d) or re.search(r"\bINT\b", d):
        return "int"
    if "TEXT" in d or "VARCHAR" in d or "CHAR" in d:
        return "text"
    raise AssertionError(f"unrecognized SQL type in column def: {coldef!r}")


def _metadata_type_family(col) -> str:
    t = col.type
    if isinstance(t, Vector):
        return "vector"
    if isinstance(t, JSON):
        return "json"
    if isinstance(t, Uuid):
        return "uuid"
    if isinstance(t, LargeBinary):
        return "binary"
    if isinstance(t, Boolean):
        return "bool"
    if isinstance(t, Float):
        return "float"
    if isinstance(t, DateTime):
        return "timestamp"
    if isinstance(t, Date):
        return "date"
    if isinstance(t, BigInteger):
        return "bigint"
    if isinstance(t, Integer):
        return "int"
    if isinstance(t, Text):
        return "text"
    raise AssertionError(f"unrecognized metadata type for column {col.name}: {t!r}")


class ParsedTable:
    def __init__(self) -> None:
        self.columns: dict[str, str] = {}  # name -> type family
        self.pk: set[str] = set()


def _strip_comments(sql: str) -> str:
    return "\n".join(re.sub(r"--.*$", "", line) for line in sql.splitlines())


def _parse_sql(*sql_blobs: str) -> dict[str, ParsedTable]:
    tables: dict[str, ParsedTable] = {}
    combined = _strip_comments("\n".join(sql_blobs))

    # CREATE TABLE [IF NOT EXISTS] <name> ( <body> );
    create_re = re.compile(
        r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?([\w.]+)\s*\((.*?)\)\s*;",
        re.IGNORECASE | re.DOTALL,
    )
    for m in create_re.finditer(combined):
        name = _strip_schema_prefix(m.group(1))
        pt = tables.setdefault(name, ParsedTable())
        for raw in _split_top_level(m.group(2)):
            item = raw.strip()
            if not item:
                continue
            first = item.split()[0].lower().strip('"')
            if first in _CONSTRAINT_KW:
                # table-level constraint
                if first == "primary":
                    cols = re.findall(r"\(([^)]*)\)", item)
                    if cols:
                        pt.pk.update(c.strip().strip('"') for c in cols[0].split(","))
                continue
            col_name = first
            pt.columns[col_name] = _sql_type_family(item)
            if re.search(r"\bPRIMARY\s+KEY\b", item, re.IGNORECASE):
                pt.pk.add(col_name)

    # ALTER TABLE <name> ADD COLUMN [IF NOT EXISTS] <col> <type...>
    alter_re = re.compile(
        r"ALTER\s+TABLE\s+([\w.]+)\s+ADD\s+COLUMN\s+(?:IF\s+NOT\s+EXISTS\s+)?"
        r"(\w+)\s+([^;]+?)(?:;|$)",
        re.IGNORECASE,
    )
    for m in alter_re.finditer(combined):
        name = _strip_schema_prefix(m.group(1))
        if name not in tables:
            continue
        col_name = m.group(2)
        # stop the type text before a trailing statement fragment
        type_text = m.group(3).split("\n")[0]
        tables[name].columns[col_name] = _sql_type_family(f"{col_name} {type_text}")

    return tables


@pytest.fixture(scope="module")
def parsed() -> dict[str, ParsedTable]:
    return _parse_sql(SCHEMA_SQL.read_text(), AUDIT_SCHEMA_SQL)


def _bucket(parsed: dict[str, ParsedTable], admin: bool) -> set[str]:
    return {n for n in parsed if (n in ADMIN_TABLES_IN_SCHEMA_SQL) == admin}


@pytest.mark.parametrize(
    "meta_module, is_admin",
    [(schema_org, False), (schema_admin, True)],
)
def test_table_set_matches(parsed, meta_module, is_admin):
    expected = _bucket(parsed, is_admin)
    # Metadata-only tables have no parsed SQL counterpart; compare on the raw-DDL-mirrored set.
    actual = set(meta_module.metadata.tables.keys()) - METADATA_ONLY_TABLES
    if is_admin:
        actual -= ON_BOTH_PLANES
    assert actual == expected, (
        f"table mismatch (admin={is_admin}): missing={expected - actual}, extra={actual - expected}"
    )


@pytest.mark.parametrize("meta_module", [schema_org, schema_admin])
def test_columns_and_pk_match(parsed, meta_module):
    for tname, table in meta_module.metadata.tables.items():
        if tname in METADATA_ONLY_TABLES:
            continue  # metadata-authoritative; no SQL counterpart
        pt = parsed[tname]
        meta_cols = set(table.columns.keys())
        sql_cols = set(pt.columns.keys())
        assert meta_cols == sql_cols, (
            f"{tname} column mismatch: missing={sql_cols - meta_cols}, extra={meta_cols - sql_cols}"
        )
        meta_pk = {c.name for c in table.primary_key.columns}
        assert meta_pk == pt.pk, f"{tname} PK mismatch: sql={pt.pk} meta={meta_pk}"


@pytest.mark.parametrize("meta_module", [schema_org, schema_admin])
def test_type_families_match(parsed, meta_module):
    for tname, table in meta_module.metadata.tables.items():
        if tname in METADATA_ONLY_TABLES:
            continue  # metadata-authoritative; no SQL counterpart
        pt = parsed[tname]
        for col in table.columns:
            expected = pt.columns[col.name]
            actual = _metadata_type_family(col)
            assert actual == expected, (
                f"{tname}.{col.name} type family: sql={expected} meta={actual}"
            )
