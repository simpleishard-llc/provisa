# Copyright (c) 2026 Kenneth Stott
# Canary: 2ae8ef6d-2550-4cb3-bd42-e938c6f76e26
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Pure row-mapper and input-mapper helpers extracted from schema.py."""

# complexity-gate: allow-ble=1 reason="grandfathered bare-except in _parse_mapping_json relocated from schema.py; JSON decode errors are intentionally swallowed here"

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from provisa.api.admin.types import (
    DomainType,
    OwnerFieldType,
    RelationshipParameterType,
    RelationshipType,
    RLSRuleType,
    LlmLimitType,
    LlmWindowsType,
    RoleRateLimitType,
    RoleType,
    SessionVarType,
    SetupQueryOutcome,
    SetupRelationshipsOutcome,
    SetupTablesOutcome,
    SourceCdcConfigType,
    SourceInput,
    SourceSetupOutcomesType,
    SourceType,
)

if TYPE_CHECKING:
    from provisa.entitlements.owners import Named


def _parse_mapping_json(mapping_json: str | None) -> dict:
    if not mapping_json:
        return {}
    import json as _json

    try:
        return _json.loads(mapping_json)
    except Exception:
        return {}


def _federation_hints_from_input(input: SourceInput) -> dict[str, str]:
    """Parse SourceInput.federation_hints_json into the Source model's hints map.

    Unlike ``_parse_mapping_json`` this does NOT swallow a decode error: a hint that fails to
    parse is a connection parameter that silently goes missing, and the source then attaches with
    the wrong certificate pin / account / schema instead of refusing.
    """
    raw = getattr(input, "federation_hints_json", None)
    if not raw:
        return {}
    import json as _json

    hints = _json.loads(raw)
    if not isinstance(hints, dict):
        raise ValueError(f"federationHintsJson must be a JSON object, got {type(hints).__name__}")
    return {str(k): str(v) for k, v in hints.items()}


# REQ-1951: how a source's schema registry is reached (SourceCdcConfig).
_REGISTRY_FIELDS = (
    "schema_registry_auth",
    "schema_registry_username",
    "schema_registry_password",
    "schema_registry_token",
    "schema_registry_client_cert",
    "schema_registry_client_key",
    "schema_registry_ca",
)


def _cdc_from_row(row):  # REQ-824
    """Deserialize the sources.cdc JSONB column into a SourceCdcConfigType."""
    import json as _json

    raw = row.get("cdc")
    if not raw:
        return None
    data = _json.loads(raw) if isinstance(raw, str) else raw
    return SourceCdcConfigType(
        bootstrap_servers=data["bootstrap_servers"],
        topic_prefix=data["topic_prefix"],
        schema_registry_url=data.get("schema_registry_url"),
        **{name: data[name] for name in _REGISTRY_FIELDS if data.get(name) is not None},
        consumer_group_id=data.get("consumer_group_id", "provisa-debezium"),
    )


def _cdc_model_from_input(input: SourceInput):  # REQ-824
    """Map SourceCdcConfigInput → core SourceCdcConfig model, or None when absent."""
    from provisa.core.models import SourceCdcConfig

    if input.cdc is None:
        return None
    return SourceCdcConfig(
        bootstrap_servers=input.cdc.bootstrap_servers,
        topic_prefix=input.cdc.topic_prefix,
        schema_registry_url=input.cdc.schema_registry_url,
        **{name: getattr(input.cdc, name) for name in _REGISTRY_FIELDS},
        consumer_group_id=input.cdc.consumer_group_id,
    )


def _source_from_row(row, *, connection: bool) -> SourceType:
    """``connection`` False nulls every field that locates or authenticates to the source (host,
    port, database, username, path, mapping, federation hints, vault reference, CDC brokers and
    registry); only a caller holding source_registration is given them."""
    import json as _json

    from provisa.api.app import state
    from provisa.core import source_indexes

    raw_mapping = row.get("mapping") or {}
    mapping_json = _json.dumps(raw_mapping) if isinstance(raw_mapping, dict) else str(raw_mapping)
    raw_hints = row.get("federation_hints") or {}
    if row["type"] == "neo4j" and (row.get("base_url") or "").startswith("https://"):
        # REQ-295: a configuration may say HTTPS by base_url, which the form does not show.
        from provisa.neo4j.source import USE_HTTPS

        raw_hints = {**raw_hints, USE_HTTPS: "true"}
    federation_hints_json = (
        _json.dumps(raw_hints) if isinstance(raw_hints, dict) else str(raw_hints)
    )
    return SourceType(
        id=row["id"],
        type=row["type"],
        host=row["host"] if connection else None,
        port=row["port"] if connection else None,
        database=row["database"] if connection else None,
        username=row["username"] if connection else None,
        dialect=row["dialect"],
        cache_enabled=row.get("cache_enabled", True),
        cache_ttl=row.get("cache_ttl"),
        replicate=row["replicate"],  # REQ-826
        region=row["region"],  # REQ-1921
        withdrawn=row["withdrawn"],  # REQ-1921
        load_protected=bool(row.get("load_protected", False)),  # REQ-1141
        off_peak_window=row.get("off_peak_window"),  # REQ-1141
        off_peak_tz=row.get("off_peak_tz") or "UTC",  # REQ-1141
        max_live_concurrency=row.get("max_live_concurrency"),  # REQ-1909
        sentinel_path=row.get("sentinel_path"),  # REQ-1148
        download_from=row.get("download_from"),  # REQ-2113
        freshness_gate=bool(row.get("freshness_gate", False)),  # REQ-860
        approval_hook=row["approval_hook"],  # REQ-204
        gql_naming_convention=row.get("gql_naming_convention"),
        path=row.get("path") if connection else None,
        allowed_domains=list(row.get("allowed_domains") or []),
        description=row.get("description") or "",
        mapping_json=mapping_json if connection else None,
        federation_hints_json=federation_hints_json if connection else None,
        # What the password field holds, as entered: the value, or a reference someone typed.
        password_ref=(row.get("password_ref") or "") if connection else None,
        change_signal=row.get("change_signal") or "ttl",  # REQ-929
        is_system=bool(row.get("is_system", False)),
        cdc=_cdc_from_row(row) if connection else None,
        indexes_unread=source_indexes.unread(state, row["id"]) if connection else None,  # REQ-2404
        engine_unattached=_unattached(state, row["id"]),  # REQ-1914
        setup_outcomes=setup_outcomes_type(row["setup_outcomes"]),  # REQ-2262
    )


def _unattached(state: Any, source_id: str) -> str | None:  # REQ-1914
    """Why the engine could not attach ``source_id`` at its last save or change; None where it did
    (``model_reload.record_unattached``)."""
    return state._active_runtime().attach_failures.get(source_id)


def setup_outcomes_type(stored: dict) -> SourceSetupOutcomesType:  # REQ-2262
    """A ``sources.setup_outcomes`` value as the API reads it."""
    from provisa.core.models import SourceSetupOutcomes

    held = SourceSetupOutcomes.model_validate(stored)
    return SourceSetupOutcomesType(
        tables=SetupTablesOutcome(held.tables) if held.tables else None,
        relationships=(
            SetupRelationshipsOutcome(held.relationships) if held.relationships else None
        ),
        query=SetupQueryOutcome(held.query) if held.query else None,
        decided_at=held.decided_at,
    )


def _domain_from_row(
    row,
    stewards: tuple[str, ...],
    effective_stewards: tuple[str, ...],
    field: Named,
) -> DomainType:
    """``stewards``: the people whose domain_steward rows name the domain; ``effective_stewards``
    those naming it or a domain above it (``entitlements.owners.holders``); ``field`` what its
    Steward field names, people and roles as entered (``entitlements.owners.fields_of``). The
    caller reads each for every domain at once."""
    from provisa.core.domain_policy import is_system_like_domain

    return DomainType(
        id=row["id"],
        description=row["description"],
        steward_field=OwnerFieldType(people=list(field.people), roles=list(field.roles)),
        graphql_alias=row["graphql_alias"],
        parent_domain_id=row["parent_domain_id"],  # REQ-1363
        stewards=list(stewards),  # REQ-609, REQ-2219
        effective_stewards=list(effective_stewards),
        is_system=is_system_like_domain(row["id"]),  # REQ-2281
    )


def _role_from_row(row, *, detail: bool, effective: dict[str, list[str]]) -> RoleType:
    """``detail`` False returns the id alone: no capabilities, domain access, limits or parent.
    ``effective`` is what the role holds (inheritance.held_by_role, REQ-2155)."""
    from provisa.core.db import STANDARD_ROLES

    if not detail:
        return RoleType(
            id=row["id"],
            description=row["description"],  # REQ-2080
            capabilities=None,
            domain_access=None,
            demonstrated=None,
            residency_values=None,
            session_vars=None,
        )
    # REQ-1174: surface the per-role rate + query-complexity limits (JSON column) to the admin API.
    rl = row.get("rate_limit")
    rate_limit = None
    if isinstance(rl, dict):
        windows = rl.get("llm_windows") or {}
        rate_limit = RoleRateLimitType(
            requests_per_second=rl.get("requests_per_second"),
            max_query_complexity=rl.get("max_query_complexity"),
            max_query_time_ms=rl.get("max_query_time_ms"),
            llm_call_cap=_llm_limit(rl.get("llm_call_cap")),
            llm_windows=LlmWindowsType(**{w: _llm_limit(windows.get(w)) for w in _WINDOWS})
            if windows
            else None,
        )
    return RoleType(
        id=row["id"],
        description=row["description"],  # REQ-2080
        capabilities=list(row["capabilities"]),
        effective_capabilities=effective["capabilities"],  # REQ-2155
        effective_domains=effective["domains"],
        effective_residency_values=effective["regions"],
        domain_access=list(row["domain_access"]),
        # REQ-1602: the rights this role is shown but does not hold.
        demonstrated=list(row["demonstrated"]),
        rate_limit=rate_limit,
        parents=list(row["parents"]),  # REQ-2155
        standard=row["id"] in STANDARD_ROLES,  # REQ-2155
        residency_values=list(row["residency_values"]),  # REQ-1921
        session_vars=[  # REQ-1682
            SessionVarType(name=name, value=value)
            for name, value in sorted(row["session_vars"].items())
        ],
        inactivity_days=row["inactivity_days"],  # REQ-2077
        default_entitlements=row.get("default_entitlements"),  # REQ-2219
    )


def _shape(row) -> str:
    """REQ-1586 (amended 2026-11-22): the relationship's model type. A junction's two keys are two
    of its columns (each refers to one end); a shared dimension's are its one key, which both ends
    refer to (provisa.core.join_through.qualify, provisa.discovery.dimension.through)."""
    if row.get("via_table_id") is None:
        return "direct"
    if row["via_source_column"] == row["via_target_column"]:
        return "shared_dimension"
    return "junction"


def _properties(row, via_columns: Sequence[str]) -> list[str]:
    """REQ-1586: the edge's properties, as the label map serves them on a junction-backed edge
    (provisa.gql.label_map JunctionMapping.attributes): every column of the middle table that is
    no key of the join and no discriminator. A direct relationship has none."""
    if row.get("via_table_id") is None:
        return []
    from provisa.compiler.sql_types import key_list

    keys = {*key_list(row["via_source_column"]), *key_list(row["via_target_column"])}
    if row.get("via_type_column"):
        keys.add(row["via_type_column"])
    return [c for c in via_columns if c not in keys]


def _rel_from_row(row, via_columns: Sequence[str]) -> RelationshipType:
    """``via_columns``: the registered columns of the table the relationship goes through, in
    order (none for a direct relationship)."""
    cardinality = row["cardinality"]
    target_table_name = row.get("target_table_name") or ""
    source_column = row.get("source_column") or ""
    alias = row.get("alias")
    # REQ-351: the effective names as stored on the row (core.relationship_names): the GraphQL
    # field and Cypher type every other reader -- the schema build, the meta domain -- reads too.
    graphql_alias = row.get("graphql_alias") or row["graphql_field"]
    computed_cypher_alias = None if alias else row["cypher_type"]
    return RelationshipType(
        id=row["id"],
        source_table_id=row["source_table_id"],
        target_table_id=row.get("target_table_id"),
        source_table_name=row.get("source_table_name", ""),
        source_domain_id=row.get("source_domain_id") or "",
        target_table_name=target_table_name,
        source_column=source_column,
        target_column=row.get("target_column"),
        cardinality=cardinality,
        materialize=row.get("materialize", False),
        refresh_interval=row.get("refresh_interval", 300),
        target_function_name=row.get("target_function_name"),
        function_arg=row.get("function_arg"),
        relation_kind=row["relation_kind"],  # REQ-2371
        relation_kind_confirmed=row["relation_kind_confirmed"],
        needs_review=row["needs_review"],  # REQ-1531
        alias=alias,
        graphql_alias=graphql_alias,
        computed_cypher_alias=computed_cypher_alias,
        cypher_type=row["cypher_type"],
        disable_cypher=row.get("disable_cypher", False),
        same_entity=row["same_entity"],  # REQ-2141
        code_resolver=row.get("code_resolver"),  # REQ-2249
        # REQ-1586: the junction declaration is part of the edge the UI reads back.
        via_table_id=row.get("via_table_id"),
        via_table_name=row.get("via_table_name"),
        via_source_column=row.get("via_source_column"),
        via_target_column=row.get("via_target_column"),
        via_type_column=row.get("via_type_column"),
        via_type_value=row.get("via_type_value"),
        via_label_source=row.get("via_label_source"),
        shape=_shape(row),
        properties=_properties(row, via_columns),
        parameters=[
            RelationshipParameterType(parameter=k, source_column=v)
            for k, v in row["parameters"].items()
        ],
        generated=row.get("generated", False),  # REQ-2281: a stored row is none
    )


def _rls_from_row(row) -> RLSRuleType:
    return RLSRuleType(
        id=row["id"],
        table_id=row["table_id"],
        domain_id=row["domain_id"],
        role_id=row["role_id"],
        filter_expr=row["filter_expr"],
        description=row["description"],  # REQ-2081
        action_name=row.get("action_name"),  # REQ-1679
        tag_id=row["tag_id"],  # REQ-1384
        why=row.get("why"),  # REQ-2094
        rights=list(row["rights"]),  # REQ-2188
    )


def _live_strategy_from_raw(raw: dict) -> str:  # REQ-813
    """Read live.strategy, mapping the legacy delivery=poll|cdc field for back-compat."""
    if raw.get("strategy"):
        return raw["strategy"]
    # Legacy rows: delivery=poll → poll; delivery=cdc → native (PG/Mongo push).
    return "poll" if raw.get("delivery", "poll") == "poll" else "native"


def _live_type_from_row(raw):  # REQ-565, REQ-813
    """Build a LiveDeliveryConfigType from a persisted JSONB dict (None when unset)."""
    from provisa.api.admin.types import (
        LiveDeliveryConfigType,
        LiveKafkaParamsType,
        LiveOutputConfigType,
    )

    if not raw:
        return None
    kafka_raw = raw.get("kafka")
    return LiveDeliveryConfigType(
        strategy=_live_strategy_from_raw(raw),
        watermark_column=raw.get("watermark_column"),
        poll_interval=int(raw.get("poll_interval", 10)),
        kafka=(
            LiveKafkaParamsType(
                topic=kafka_raw["topic"],
                format=kafka_raw.get("format", "json"),
                key_column=kafka_raw.get("key_column"),
                landing_time_column=kafka_raw.get("landing_time_column"),
            )
            if kafka_raw
            else None
        ),
        query_id=raw.get("query_id"),
        outputs=[
            LiveOutputConfigType(
                type=o["type"],
                topic=o.get("topic"),
                key_column=o.get("key_column"),
                bootstrap_servers=o.get("bootstrap_servers"),
                role=o.get("role"),
            )
            for o in raw.get("outputs", [])
        ],
    )


def _delta_type_from_row(raw):  # REQ-874
    """Build a DeltaConfigType from a persisted JSONB dict (None when unset or stored as JSON null).

    The control plane stores an unset JSONB column as the text ``"null"`` on some paths, which
    reads back as the string; treat any non-dict as "no delta", never ``DeltaConfigType(**"null")``.
    """
    from provisa.api.admin.types import DeltaConfigType

    if not isinstance(raw, dict):
        return None
    return DeltaConfigType(
        query=raw.get("query"),
        apply=raw.get("apply", "upsert"),
        deletes=raw.get("deletes", "none"),
        tombstone_column=raw.get("tombstone_column"),
        rebuild_every=raw.get("rebuild_every"),
    )


def _view_metrics_type_from_row(raw):  # REQ-1318
    """Build a ViewMetricsType from a persisted JSONB dict (None when unset)."""
    from provisa.api.admin.types import ViewMetricsType

    if not raw:
        return None
    return ViewMetricsType(
        metrics=list(raw["metrics"]),
        dimensions=list(raw["dimensions"]),
        filters=list(raw.get("filters") or []),
    )


_WINDOWS = ("hour", "day", "week", "month")


def _llm_limit(raw: dict | None) -> LlmLimitType | None:  # REQ-1174
    return None if not raw else LlmLimitType(amount=raw["amount"], unit=raw["unit"])
