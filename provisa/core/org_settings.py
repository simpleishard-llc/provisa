# Copyright (c) 2026 Kenneth Stott
# Canary: 19955ff7-c3f9-44b9-8d73-3c62336e21ee
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Per-org overrides layered over the deployment config file (REQ-1349).

The deployment config is the BASE. An org may narrow a small, fixed set of top-level keys — the
ones whose subject is the org's own work, not the deployment's infrastructure — by writing a row
into its schema's ``org_settings`` table. Everything else (federation engine, cache storage,
encryption provider, auth provider) has no per-org representation at all and stays gated on
``platform_settings``.

Resolution happens at REQUEST time, not at startup: a read hits the org's table each time, so an
org administrator changing the NL provider sees it on the next query rather than after a restart.
"""

# Requirements: REQ-1349, REQ-1327

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from provisa.core.request_context import acting_naming, acting_org_overrides

if TYPE_CHECKING:
    from provisa.core.db import Database

# The only top-level config keys an org administrator owns. `ai_models` selects the vendor/model
# per LLM operation (this is what "change the LLM provider for NL" edits — sql_generation);
# `vector_models` is the embedding registry the org's own semantic search uses; `nl` carries the
# NL rate limit. Any key not listed here is deployment-wide by definition and is rejected.
# REQ-1074: catalogs is org-scoped — the catalogs an org publishes to, the credentials it publishes
# with and each one's schedules (REQ-2247) belong to that org, not to the deployment.
# REQ-1266, REQ-1327: `naming` carries the org's DOMAIN MODE (use_domains/default_domain) and its
# naming conventions (convention, sql_convention, domain_prefix), which provisa.compiler.naming
# reads for the org a compile is bound to.
# REQ-1327: `sampling`, `hot_tables`, `replication` and `graphql_remote` carry the processing
# settings an org owns, field by field in ORG_BLOCK_FIELDS; the rest of each block is the platform's.
# `redirect` (large-result delivery) and `cache` (default response TTL) govern the org's OWN query
# results, so both are org-owned. The object store they land in — bucket, endpoint, credentials —
# is the deployment's and stays in the platform env, never here.
ORG_OVERRIDABLE_KEYS: frozenset[str] = frozenset(
    {
        "ai_models",
        "vector_models",
        "ai_endpoints",  # REQ-1790
        "nl",
        "catalogs",  # REQ-2122: the catalogs the org connects to, for export and import
        "naming",
        "redirect",
        "cache",
        "derived_roles",  # REQ-2057: the attributes that become the org's derived roles
        "redaction",  # REQ-2087: the org's own redaction rules
        "classification",  # REQ-2147: the profiler's classification kinds the org disabled
        "federation",  # REQ-259: the org's subgraph and the role whose schema it publishes
        "names",  # REQ-194: how the names table settles a name clash (refuse or disambiguate)
        "requests",  # REQ-2216: how the org is told of requests: email, events only, or both
        "offer_hook",  # REQ-2180: where the org's access requests go, and the secret they are signed with
        "access_review",  # REQ-2266: when the org's scheduled access review is taken
        "columns",  # REQ-2365: the default read roles a new column's grant list starts with
        "sampling",  # REQ-1327
        "hot_tables",  # REQ-1327
        "replication",  # REQ-1327
        "graphql_remote",  # REQ-1327
        "text_scan",  # REQ-2282: the statistical entity types' handling, placement, budget, interval
        "library",  # REQ-2389: whether the org's model reads unstructured PDFs' structure
    }
)

# The `naming` sub-keys an org owns (REQ-1327): its domain mode and its conventions.
NAMING_ORG_KEYS: frozenset[str] = frozenset(
    {"use_domains", "default_domain", "convention", "sql_convention", "domain_prefix"}
)

# REQ-1327: of a block shared with the platform, the only fields an org owns.
ORG_BLOCK_FIELDS: dict[str, frozenset[str]] = {
    "naming": NAMING_ORG_KEYS,
    "sampling": frozenset({"default_sample_size"}),
    "hot_tables": frozenset({"auto_threshold", "max_rows", "max_bytes", "refresh_interval"}),
    "replication": frozenset({"hot_threshold", "hot_interval", "hot_max_rows"}),
    "graphql_remote": frozenset({"max_rows"}),
}


def graphql_remote_max_rows(deployment: int) -> int:  # REQ-1327
    """The acting org's remote GraphQL row limit, else the deployment's."""
    own = (acting_org_overrides().get("graphql_remote") or {}).get("max_rows")
    return deployment if own is None else int(own)


def merge_org_overrides(base: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
    """The deployment config with the org's overrides layered on top.

    A dict-valued key merges one level deep, so an org that overrides only ``sql_generation``
    keeps the deployment's model for every other operation. Any other shape replaces outright —
    ``vector_models`` is a list and is owned whole or not at all.
    """
    merged = dict(base)
    for key, value in overrides.items():
        current = merged.get(key)
        if isinstance(value, dict) and isinstance(current, dict):
            merged[key] = {**current, **value}
        else:
            merged[key] = value
    return merged


async def read_org_overrides(model_db: Database) -> dict[str, Any]:
    """The org's raw override rows as ``{key: value}``. Empty when the org has overridden nothing."""
    from sqlalchemy import select

    from provisa.core.schema_org import org_settings

    async with model_db.acquire() as conn:
        result = await conn.execute_core(select(org_settings.c.key, org_settings.c.value))
        rows = result.fetchall()
    return {row[0]: row[1] for row in rows}


async def read_org_overrides_stamped(model_db: Database) -> tuple[int, dict[str, Any]]:
    """The org's override rows and the ``settings`` config stamp they were read at (REQ-1914).

    A setting an org changes through one worker process advances that stamp, and every other
    worker's config watcher reloads its copy when the stored stamp differs from this one. The
    stamp is read BEFORE the rows, so a change stored between the two reads is reloaded once more
    rather than missed."""
    from provisa.core import config_stamp

    stamp = (await config_stamp.read(model_db))[config_stamp.SETTINGS]
    return stamp, await read_org_overrides(model_db)


async def resolve_org_config(model_db: Database) -> dict[str, Any]:
    """The deployment config with this org's overrides applied — the config a request should use.
    A sandbox-tier org's are layered on the tier's AI models (provisa.core.sandbox_ai, REQ-2006)."""
    from provisa.api.admin._config_io import read_config
    from provisa.core.request_context import current_org
    from provisa.core.sandbox_ai import defaults_for, pin_model

    org_id = current_org.get()
    base = merge_org_overrides(read_config(), defaults_for(org_id))
    return pin_model(merge_org_overrides(base, await read_org_overrides(model_db)), org_id)


async def write_org_overrides(
    model_db: Database, updates: dict[str, Any], *, updated_by: str
) -> list[str]:
    """Upsert the given override keys; a ``None`` value DELETES the row (reverting to deployment).

    Returns the keys written. Raises ValueError on a key outside :data:`ORG_OVERRIDABLE_KEYS` —
    an org must not be able to reach a deployment-wide setting through this door. Deleting a row
    reaches none, so a row of a key that is no longer a setting can still be deleted.
    """
    unknown = {key for key, value in updates.items() if value is not None} - ORG_OVERRIDABLE_KEYS
    if unknown:
        raise ValueError(f"not org-overridable: {', '.join(sorted(unknown))}")
    for block, owned in ORG_BLOCK_FIELDS.items():
        given = updates.get(block)
        if isinstance(given, dict):
            # The guarantee lives at the door, not only in the router: a block shared with the
            # platform is overridable field by field, so an org never reaches the platform's half.
            extra = sorted(set(given) - owned)
            if extra:
                raise ValueError(f"not org-overridable: {', '.join(f'{block}.{k}' for k in extra)}")

    async with model_db.acquire() as conn:
        return await _write_rows(conn, updates, updated_by=updated_by)


async def _write_rows(conn: Any, updates: dict[str, Any], *, updated_by: str) -> list[str]:
    """Upsert each row of ``updates`` on ``conn``; a ``None`` value deletes the row."""
    from datetime import datetime, timezone

    from sqlalchemy import delete as _delete

    from provisa.core.schema_org import org_settings as _org_settings_t

    written: list[str] = []
    for key, value in updates.items():
        if value is None:
            await conn.execute_core(_delete(_org_settings_t).where(_org_settings_t.c.key == key))
        else:
            # SQLAlchemy Core upsert, not raw PG SQL: NOW()/::jsonb/$n only exist on
            # PostgreSQL, and the demo/dev control plane is SQLite (REQ-1074 settings
            # must save on every dialect the control plane supports).
            await conn.upsert(
                _org_settings_t,
                {
                    "key": key,
                    "value": value,
                    "updated_at": datetime.now(timezone.utc),
                    "updated_by": updated_by,
                },
                index_elements=["key"],
                update_columns=["value", "updated_at", "updated_by"],
            )
        written.append(key)
    return written


def declared_org_naming(config: Any) -> dict[str, Any] | None:  # REQ-1327
    """The naming fields an org owns (:data:`NAMING_ORG_KEYS`) that ``config`` (a
    ``ProvisaConfig``) declares, as the org's ``naming`` settings row holds them; None when it
    declares none."""
    if "naming" not in config.model_fields_set:
        return None
    naming = config.naming
    owned = {k: getattr(naming, k) for k in sorted(naming.model_fields_set & NAMING_ORG_KEYS)}
    return owned or None


def own_naming(overrides: dict[str, Any]) -> dict[str, Any]:  # REQ-1327
    """The naming (:data:`NAMING_ORG_KEYS`) the org whose settings rows are ``overrides`` runs
    under: its own settings only, never a node's configuration file. A key the org did not set has
    its ``NamingConfig`` default."""
    from provisa.core.models import NamingConfig

    naming = overrides.get("naming") or {}
    fields = NamingConfig.model_fields
    return {key: naming.get(key, fields[key].default) for key in NAMING_ORG_KEYS}


def own_domain_policy(overrides: dict[str, Any]) -> tuple[bool | None, str]:  # REQ-1327, REQ-1266
    """The domain policy (``use_domains``, ``default_domain``) of :func:`own_naming`."""
    naming = own_naming(overrides)
    return naming["use_domains"], naming["default_domain"]


async def stored_org_naming(conn: Any) -> dict[str, Any]:  # REQ-1327
    """The naming keys the org states in its own settings; empty when it states none."""
    from sqlalchemy import select

    from provisa.core.schema_org import org_settings

    own = (
        await conn.execute_core(select(org_settings.c.value).where(org_settings.c.key == "naming"))
    ).scalar_one_or_none()
    return own or {}


def exported_naming(
    deployment: dict[str, Any], own: dict[str, Any]
) -> dict[str, Any]:  # REQ-1919, REQ-1327
    """The ``naming`` block an org's export writes: of the keys an org owns, those the org states
    (``own``) and no other, since an apply writes each one a file declares into the org's settings;
    of the rest, what the ``deployment``'s file states."""
    return {**{k: v for k, v in deployment.items() if k not in NAMING_ORG_KEYS}, **own}


async def write_declared_naming(conn: Any, config: Any) -> None:  # REQ-1327, REQ-1919
    """At the seed of an org from a configuration file, the file's naming as the org's own.

    An org's naming is read from its settings only, on every node that builds it, so one org has
    one schema everywhere; the naming a file declares reaches the org it seeds here. A file that
    declares none leaves the org none, as the rest of a seeded model is the file's."""
    await _write_rows(conn, {"naming": declared_org_naming(config)}, updated_by="platform")


@asynccontextmanager
async def declared_naming_applied(
    conn: Any, config: Any, *, applied_by: str
) -> AsyncIterator[None]:  # REQ-1919, REQ-1327
    """An explicit apply of ``config``, within the caller's transaction: the naming keys it
    declares are written into the org's settings, every other key keeps the org's value, and the
    block registers the model under the naming the org then has. A refusal rolls both back.

    A configuration that states no domain mode changes none: the org's own mode is the one its
    model is registered under."""
    from provisa.core import domain_policy

    naming = await stored_org_naming(conn)
    declared = declared_org_naming(config)
    if declared is not None:
        naming = {**naming, **declared}
        await _write_rows(conn, {"naming": naming}, updated_by=applied_by)
    domain_policy.configure(*own_domain_policy({"naming": naming}))
    with acting_naming(naming):
        yield
