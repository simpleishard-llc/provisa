# Copyright (c) 2026 Kenneth Stott
# Canary: 7a14a86e-9435-4ef5-8077-902d27b746a8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The configurations the competitors are compared in, and the features priced one at a time
(REQ-2403, amended 2026-12-11).

Two configurations are published, each candidate like for like with the others:

* ``lean``: Provisa with the query audit log and OpenTelemetry off, against the candidates as they
  come: Hasura with its default logs (its query log is not one of them) and no OpenTelemetry,
  PostGraphile and Apollo with neither;
* ``observed``: the query log (Provisa's audit log, Hasura's ``query-log``, a logging plugin for
  PostGraphile and Apollo, which document one and ship none) and OpenTelemetry export on, every
  request traced.

Between them each feature is turned on alone over lean, and its cost is what it adds to lean
(feature_cost.py): the two above on every candidate, and on Provisa also the model features that
must cost nothing when they are not configured. Those sit on a table of their own
(``FEATURE_TABLE``) that no measured request reads, so what they add is the price of having them.

A feature a candidate does not have is NA with the reason, never measured as if it were on.

Governance is priced on a configuration of its own, lean with the restricted role set up: the same
row filter (card-paid trips) and one column kept from it (the fare), in each candidate's own way.
Provisa masks the column and Apollo's resolver answers null, so the request selects it; Hasura's
column subset and PostgreSQL's column grant refuse it, so there the request leaves it out
(``MASKED_IS_NULL``). Each candidate answers the same request text as both roles.
"""

# Requirements: REQ-2403

from __future__ import annotations

import copy
import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import competitor_check as cc
import competitor_volume as cv
import tlc

QUERY_LOG = "query_log"
OTEL = "otel"
# Both candidates' and Provisa's: what ``observed`` turns on.
OBSERVABILITY = (QUERY_LOG, OTEL)
# Provisa's alone: each is declared in the model, on FEATURE_TABLE.
MODEL_FEATURES = ("second_source", "replica", "materialized_view", "load_window")
FEATURES = OBSERVABILITY + MODEL_FEATURES
# A feature declared on another one: its cost is taken over that one, not over lean.
REQUIRES = {"load_window": "materialized_view"}

LEAN, OBSERVED = "lean", "observed"
PUBLISHED: dict[str, frozenset[str]] = {
    LEAN: frozenset(),
    OBSERVED: frozenset(OBSERVABILITY),
}
# Lean measured again after everything else: how far the product drifted over its runs.
LEAN_AGAIN = "lean_again"
GOVERNANCE = "governance"

NA = {
    ("hasura", OTEL): (
        "Hasura v2 Community Edition has no OpenTelemetry export: it is in the Cloud and "
        "Self-Hosted Enterprise editions"
    ),
    ("constellation", QUERY_LOG): (
        "Constellation has no query log setting: it writes one log line a request in every run"
    ),
    ("constellation", OTEL): "Constellation has no setting that exports OpenTelemetry",
}
NA_MODEL = "a Provisa model feature: the other candidates serve one PostgreSQL database"
# What the requirement also lists and this host cannot turn on.
NOT_RUN = {
    "regions": "residency needs a platform of several regions with stores in each",
    "scale_to_zero": "waking an engine needs a Kubernetes deployment that provisions shards",
}


def na_reason(product: str, feature: str) -> str | None:
    """Why ``product`` is not measured with ``feature``, None when it is."""
    if feature not in FEATURES:
        raise ValueError(f"{feature!r} is not one of {FEATURES}")
    if feature in MODEL_FEATURES and product != "provisa":
        return NA_MODEL
    return NA.get((product, feature))


# --------------------------------------------------------------------------------------------
# The matrix
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Configuration:
    """How one candidate is started: the features on. ``missing`` is what the configuration asks
    for and the candidate does not have, with the reason."""

    name: str
    product: str
    features: frozenset[str]
    missing: Mapping[str, str]
    governed: bool = False


def configuration(product: str, name: str) -> Configuration:
    """``product`` in the configuration ``name``: a published one, ``lean_again``, ``governance``
    or one feature alone (with the feature it is declared on)."""
    if product not in cc.PRODUCTS:
        raise ValueError(f"{product!r} is not a product of the comparison: {cc.PRODUCTS}")
    if name in PUBLISHED:
        wanted = PUBLISHED[name]
    elif name in (LEAN_AGAIN, GOVERNANCE):
        wanted = PUBLISHED[LEAN]
    elif name in FEATURES:
        wanted = frozenset({name, REQUIRES[name]} if name in REQUIRES else {name})
    else:
        raise ValueError(f"{name!r} is not a configuration")
    missing = {f: why for f in sorted(wanted) if (why := na_reason(product, f)) is not None}
    return Configuration(
        name, product, wanted - frozenset(missing), missing, governed=name == GOVERNANCE
    )


def matrix(product: str) -> list[Configuration]:
    """The runs of one product, in order: lean, each feature it has alone, observed, lean again,
    and the governed setup last (both roles are measured on it)."""
    alone = [f for f in FEATURES if na_reason(product, f) is None]
    return [configuration(product, n) for n in (LEAN, *alone, OBSERVED, LEAN_AGAIN, GOVERNANCE)]


def base_of(name: str) -> str:
    """The configuration a run's cost is taken over."""
    return REQUIRES.get(name, LEAN)


# --------------------------------------------------------------------------------------------
# How a configuration is turned on: each candidate's environment
# --------------------------------------------------------------------------------------------

# Hasura's own default (Hasura.Logging.defaultEnabledEngineLogTypes), named so that the query log
# is added to it: a list given to the server replaces the default.
AS_SHIPPED = "as_shipped"
HASURA_LOG_TYPES = ("startup", "http-log", "webhook-log", "websocket-log", "jwk-refresh-log")


def _otlp(collector_url: str | None) -> str:
    if collector_url is None:
        raise ValueError("OpenTelemetry is on: the OTLP receiver's URL is needed")
    return collector_url


def environment(conf: Configuration, collector_url: str | None = None) -> dict[str, str]:
    """The environment that turns ``conf``'s features on and every other observability feature
    explicitly off, so no default and no inherited variable decides one. ``AS_SHIPPED`` sets
    nothing: the product's own defaults are what is looked at."""
    if conf.name == AS_SHIPPED:
        return {}
    query_log, otel = QUERY_LOG in conf.features, OTEL in conf.features
    if conf.product == "provisa":
        env = {
            "PROVISA_AUDIT_QUERY_LOG": "true" if query_log else "false",
            "OTEL_SDK_DISABLED": "false" if otel else "true",
        }
        if otel:
            env |= {
                "OTEL_EXPORTER_OTLP_ENDPOINT": _otlp(collector_url),
                "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
            }
        return env
    if conf.product == "hasura":
        types = HASURA_LOG_TYPES + (("query-log",) if query_log else ())
        return {"HASURA_GRAPHQL_ENABLED_LOG_TYPES": ",".join(types)}
    if conf.product == "constellation":
        return {"CONSTELLATION_DEBUG": "false"}
    env = {
        "BENCH_QUERY_LOG": "on" if query_log else "off",
        "BENCH_OTEL": "on" if otel else "off",
        "BENCH_GOVERNANCE": "on" if conf.governed else "off",
    }
    if otel:
        env |= {
            "OTEL_SERVICE_NAME": conf.product,
            "OTEL_EXPORTER_OTLP_ENDPOINT": _otlp(collector_url),
            "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
            # Neither server writes its log through OpenTelemetry: it has no log signal to send.
            "OTEL_TRACES_EXPORTER": "otlp",
            "OTEL_METRICS_EXPORTER": "otlp",
            "OTEL_LOGS_EXPORTER": "none",
        }
    return env


# --------------------------------------------------------------------------------------------
# The restricted role
# --------------------------------------------------------------------------------------------

RESTRICTED_ROLE = "card_analyst"
FILTER_COLUMN, FILTER_VALUE = "payment_type", 1  # paid by card
MASKED_COLUMN = "fare_amount"
# Whether the restricted role reads the column as null (its request selects it) or may not name it
# (its request, and the unrestricted one it is compared with, leaves it out).
MASKED_IS_NULL = {
    "provisa": True,
    "hasura": False,
    "postgraphile": False,
    "constellation": False,
    "apollo": True,
}


def governed_columns(product: str) -> tuple[str, ...]:
    """The trip columns a governed form selects on ``product``, as both roles."""
    return tuple(c for c in cv.TRIP_FORM_COLUMNS if MASKED_IS_NULL[product] or c != MASKED_COLUMN)


def role_headers(product: str, restricted: bool) -> dict[str, str]:
    """The headers of a request as the restricted role, or as the one every other run uses."""
    if product == "provisa":
        return {"X-Provisa-Role": RESTRICTED_ROLE if restricted else cc.PROVISA_ROLE}
    if not restricted:
        return cc.headers_for(product)
    hasuras = product in ("hasura", "constellation")
    role = {"x-hasura-role" if hasuras else "x-role": RESTRICTED_ROLE}
    return cc.headers_for(product) | role


def restricted_sql() -> str:
    """PostGraphile's governance, in the database: the role, its column grant and its row-level
    security policy. The server's own login owns the tables and is not subject to the policy. It
    may be run again on the same database: a run brings the governed PostGraphile up once a part
    that plays the role (nested_bench.py's restricted table, then its statements)."""
    granted = ", ".join(c.name for c in tlc.TRIP_COLUMNS if c.name != MASKED_COLUMN)
    return (
        f"DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{RESTRICTED_ROLE}') "
        f"THEN CREATE ROLE {RESTRICTED_ROLE}; END IF; END $$;\n"
        f"GRANT SELECT ON {tlc.ZONES_TABLE} TO {RESTRICTED_ROLE};\n"
        f"GRANT SELECT ({granted}) ON {tlc.TRIPS_TABLE} TO {RESTRICTED_ROLE};\n"
        f"ALTER TABLE {tlc.TRIPS_TABLE} ENABLE ROW LEVEL SECURITY;\n"
        f"DROP POLICY IF EXISTS card_only ON {tlc.TRIPS_TABLE};\n"
        f"CREATE POLICY card_only ON {tlc.TRIPS_TABLE} FOR SELECT TO {RESTRICTED_ROLE} "
        f"USING ({FILTER_COLUMN} = {FILTER_VALUE});\n"
    )


def constellation_databases(metadata: Mapping[str, Any]) -> str:
    """Hasura's ``metadata`` as the one file Constellation reads of a metadata directory,
    ``databases/databases.yaml``: the list of its sources. JSON is YAML."""
    return json.dumps(metadata["sources"], indent=2) + "\n"


def hasura_metadata(metadata: Mapping[str, Any], governed: bool) -> dict[str, Any]:
    """Hasura's metadata (competitors/hasura/metadata_tlc.json), with the restricted role's select
    permissions when governed: every zone, and the card-paid trips without the masked column."""
    out = json.loads(json.dumps(metadata))
    if not governed:
        return out
    trips = [c.name for c in tlc.TRIP_COLUMNS if c.name != MASKED_COLUMN]
    permissions = {
        tlc.ZONES_TABLE: {"columns": [c.name for c in tlc.ZONE_COLUMNS], "filter": {}},
        tlc.TRIPS_TABLE: {"columns": trips, "filter": {FILTER_COLUMN: {"_eq": FILTER_VALUE}}},
    }
    tables = {t["table"]["name"]: t for t in out["sources"][0]["tables"]}
    for name, permission in permissions.items():
        tables[name]["select_permissions"] = [{"role": RESTRICTED_ROLE, "permission": permission}]
    return out


# --------------------------------------------------------------------------------------------
# Provisa's config
# --------------------------------------------------------------------------------------------

# The model features' own table: in a schema neither PostGraphile nor Prisma reads.
FEATURE_SCHEMA, FEATURE_TABLE = "bench_feature", "labels"
FEATURE_VIEW = "label_counts"
SECOND_SOURCE = "bench-postgresql-second"
REPLICA_TTL_S = 300


def feature_sql() -> str:
    return (
        f"CREATE SCHEMA {FEATURE_SCHEMA};\n"
        f"CREATE TABLE {FEATURE_SCHEMA}.{FEATURE_TABLE} (id integer PRIMARY KEY, label text);\n"
        f"INSERT INTO {FEATURE_SCHEMA}.{FEATURE_TABLE} "
        "SELECT i, 'label ' || i FROM generate_series(1, 100) AS i;\n"
    )


def _feature_table(source_id: str, trips: Mapping[str, Any], replicate: int) -> dict[str, Any]:
    visible_to = trips["columns"][0]["visible_to"]
    # A replica is refreshed on its table's cache_ttl, and Provisa refuses one without it.
    refreshed = {"cache_ttl": REPLICA_TTL_S} if replicate == 0 else {}
    return refreshed | {
        "source_id": source_id,
        "domain_id": trips["domain_id"],
        "schema": FEATURE_SCHEMA,
        "table": FEATURE_TABLE,
        "description": "A small table no measured request reads (a model feature's own)",
        "replicate": replicate,
        "columns": [
            {
                "name": "id",
                "data_type": "integer",
                "visible_to": visible_to,
                "is_primary_key": True,
            },
            {"name": "label", "data_type": "varchar", "visible_to": visible_to},
        ],
    }


def _feature_view(trips: Mapping[str, Any], windowed: bool) -> dict[str, Any]:
    visible_to = trips["columns"][0]["visible_to"]
    domain = trips["domain_id"].replace("-", "_")
    view = {
        "source_id": "__derived__",
        "domain_id": trips["domain_id"],
        "schema": "views",
        "table": FEATURE_VIEW,
        "description": "A materialized view no measured request reads (a model feature's own)",
        "materialize": True,
        "view_sql": f'SELECT "label", COUNT("id") AS "n" FROM "{domain}"."{FEATURE_TABLE}" '
        'GROUP BY "label"',
        "columns": [
            {"name": "label", "data_type": "varchar", "visible_to": visible_to},
            {"name": "n", "data_type": "bigint", "visible_to": visible_to},
        ],
    }
    if windowed:
        view["off_peak_window"] = "00:00-23:59"
    return view


def provisa_config(perf_config: Mapping[str, Any], conf: Configuration) -> dict[str, Any]:
    """The TLC config (competitor_volume.provisa_tlc_config) for ``conf``. The measured tables are
    never replicated in any configuration: left at the default, a table as busy as these is served
    from a replica after the first hundred requests, and the lean baseline has no replica."""
    config = copy.deepcopy(cv.provisa_tlc_config(perf_config))
    by_name = {t["table"]: t for t in config["tables"]}
    zones, trips = by_name[tlc.ZONES_TABLE], by_name[tlc.TRIPS_TABLE]
    for table in (zones, trips):
        table["replicate"] = -1
    on = conf.features & frozenset(MODEL_FEATURES)
    if on:
        source = cc.PROVISA_SOURCE
        if "second_source" in on:
            source = SECOND_SOURCE
            config["sources"].append({**config["sources"][0], "id": source})
        replicate = 0 if "replica" in on else -1
        config["tables"].append(_feature_table(source, trips, replicate))
    if "materialized_view" in on:
        config["tables"].append(_feature_view(trips, "load_window" in on))
    if conf.governed:
        _restrict(config, (zones, trips))
    return config


def _restrict(config: dict[str, Any], tables: Sequence[dict[str, Any]]) -> None:
    """The restricted role on ``config``: it reads both tables, the card-paid trips only, the
    masked column as null."""
    for table in tables:
        for column in table["columns"]:
            column["visible_to"] = [*column["visible_to"], RESTRICTED_ROLE]
            if column["name"] == MASKED_COLUMN:
                column["masks"] = [
                    {"to": [RESTRICTED_ROLE], "mask": {"type": "constant", "value": None}},
                    {"mask": None},
                ]
    config["roles"] = [
        *config["roles"],
        {
            "id": RESTRICTED_ROLE,
            "description": "Reads card-paid trips only, without their fare.",
            # No other product caps a role's rows; without full_results Provisa answers the first
            # 100 (the default row limit), which is not the same work.
            "capabilities": ["usage", "full_results"],
            "domain_access": sorted({t["domain_id"] for t in tables}),
        },
    ]
    config["rls_rules"] = [
        {
            "table_id": tlc.TRIPS_TABLE,
            "role_id": RESTRICTED_ROLE,
            "filter": f"{FILTER_COLUMN} = {FILTER_VALUE}",
            "description": "Card-paid trips only.",
        }
    ]


# --------------------------------------------------------------------------------------------
# The right answers, read from PostgreSQL
# --------------------------------------------------------------------------------------------


def truth_sql(
    shape: str,
    rows: int,
    zone_id: int,
    columns: Sequence[str],
    restricted: bool = False,
    null_columns: Collection[str] = (),
) -> str:
    """The statement whose rows a mixed-workload form (mixed_workload.cell_form) must return:
    ``columns`` of the trips, those in ``null_columns`` read as null, the restricted role's row
    filter applied. Candidates are configured one at a time, so each is checked against this
    rather than against the others."""

    def cols(prefix: str) -> str:
        return ", ".join(f"NULL AS {c}" if c in null_columns else prefix + c for c in columns)

    mine = f"{FILTER_COLUMN} = {FILTER_VALUE}" if restricted else "TRUE"
    tail = f"ORDER BY {tlc.TRIP_KEY} LIMIT {rows}"
    trips = f"FROM {tlc.TRIPS_TABLE} WHERE {mine}"
    if shape == "flat":
        return f"SELECT {cols('')} {trips} {tail}"
    in_zone = f"{trips} AND {tlc.TRIP_ZONE} = {zone_id} {tail}"
    if shape == "filter":
        return f"SELECT {cols('')} {in_zone}"
    if shape == "join":
        zone = ", ".join(f"z.{c}" for c in cv.ZONE_FORM_COLUMNS)
        return (
            f"SELECT {zone}, {cols('t.')} FROM {tlc.ZONES_TABLE} z "
            f"LEFT JOIN (SELECT * {in_zone}) t ON TRUE "
            f"WHERE z.{tlc.ZONE_KEY} = {zone_id}"
        )
    raise ValueError(f"shape {shape!r} is not one the mixed workload plays")
