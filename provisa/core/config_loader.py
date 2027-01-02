# Copyright (c) 2026 Kenneth Stott
# Canary: 998f7261-e877-4341-a621-634d0c8011ff
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Config loader: YAML → validate → resolve secrets → upsert PG → create the engine catalogs."""

# Requirements: REQ-012, REQ-013, REQ-016, REQ-250, REQ-251, REQ-275, REQ-282, REQ-283, REQ-285
# complexity-gate: allow-ble=6 reason="per-source config registration is best-effort: source-driver register, OpenAPI spec load, SQLite migration post-step, OpenAPI cache, a MongoDB change-stream check (an unreachable server), and CBO analyze each log their own failure and continue, so one bad source never fails the whole config load"

import logging
from collections.abc import Awaitable, Callable, Collection
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import AliasChoices, BaseModel

import yaml
from sqlalchemy import insert, select, update

from provisa.codesource.languages import CODE_SOURCE_TYPES
from provisa.core.repositories.identity import TableInIdentity
from provisa.core.models import (
    DERIVED_SOURCE_ID,
    ControlPlaneConfig,
    DataProduct,
    Domain,
    Function,
    FunctionArgument,
    STORED_MODEL,
    ProvisaConfig,
    RLSRule,
    Source,
    GlossaryTermConfig,
    Table,
    TagAssignment,
)
from provisa.core import domain_policy
from provisa.core.schema_org import (
    api_endpoints,
    model_seed,
    naming_rules,
    registered_tables,
)
from provisa.api_source.openapi_endpoint import normalize_op_id
from provisa.core.nested_columns import settle_declared_columns
from provisa.core.secrets import resolve_secrets
from provisa.core import source_type_descriptor as std
from provisa.security.rights import SYSTEM_ROLE_IDS
from provisa.core.repositories.key_size import KeyColumnUnsized
from provisa.core.repositories import (
    source as source_repo,
    domain as domain_repo,
    data_product as data_product_repo,
    glossary as glossary_repo,
    table as table_repo,
    metric as metric_repo,
    relationship as rel_repo,
    role as role_repo,
    rls as rls_repo,
    function as function_repo,
    tag as tag_repo,
)

if TYPE_CHECKING:
    from provisa.compiler.rls_validate import RuleNaming
    from provisa.core.database import Connection
    from provisa.core.freshness_contract import ContractRight, RunsAsRole

log = logging.getLogger(__name__)


def _merge_fragment(
    base: dict, fragment: dict, fragment_path: Path, overrides: frozenset[str]
) -> None:  # REQ-1669
    """Merge an included fragment into ``base`` in place.

    List-valued sections (sources, tables, domains, relationships, roles, …) append — the fragment's
    entries follow the including file's. A scalar or mapping key the including file does not set is
    taken from the fragment. A key in ``overrides`` — the including file's own non-list keys — keeps
    the including file's value (REQ-1669, amended 2026-12-17). Two fragments setting one key to
    different values is a conflict and the load fails.
    """
    for key, value in fragment.items():
        if key not in base:
            base[key] = value
        elif isinstance(base[key], list) and isinstance(value, list):
            base[key] = base[key] + value
        elif key in overrides:
            continue
        elif base[key] != value:
            raise ValueError(
                f"config include {fragment_path}: key {key!r} conflicts with another include; "
                "only list sections merge"
            )


def own_overrides(raw: dict) -> frozenset[str]:  # REQ-1669
    """The keys an including file overrides its fragments on: its own top-level non-list keys."""
    return frozenset(k for k, v in raw.items() if k != "includes" and not isinstance(v, list))


def _read_mapping(file_path: Path) -> dict:
    with open(file_path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"config {file_path}: top level must be a mapping")
    return raw


def _include_paths(raw: dict, file_path: Path) -> list[Path]:
    """The fragment paths ``raw``'s ``includes:`` names, resolved relative to ``file_path``."""
    includes = raw.get("includes") or []
    if not isinstance(includes, list) or not all(isinstance(i, str) for i in includes):
        raise ValueError(f"config {file_path}: includes must be a list of paths")
    return [Path(i) if Path(i).is_absolute() else file_path.parent / i for i in includes]


def _fragments_given(
    file_path: Path, includes: list[Path], seen: frozenset[Path], read: list[Path] | None
) -> dict:
    """What the fragments ``includes`` give, spliced in order, before the including file's own."""
    given: dict = {}
    for inc_path in includes:
        fragment = read_config_spliced(inc_path, seen | {file_path}, read)
        _merge_fragment(given, fragment, inc_path, frozenset())
    return given


def read_config_spliced(
    path: str | Path, _seen: frozenset[Path] = frozenset(), read: list[Path] | None = None
) -> dict:  # REQ-1669
    """Read a YAML config and splice in its ``includes:`` fragments, recursively: the file as the
    start reads it, with nothing else done to it.

    Paths resolve relative to the including file. A file that includes itself (directly or through
    another fragment) is refused. The ``includes`` key never survives into the returned dict.
    ``read``, when given, is appended every file read: the file and each fragment.
    """
    file_path = Path(path).resolve()
    if file_path in _seen:
        raise ValueError(f"config include cycle at {file_path}")
    raw = _read_mapping(file_path)
    if read is not None:
        read.append(file_path)
    includes = _include_paths(raw, file_path)
    raw.pop("includes", None)
    _merge_fragment(
        raw,
        _fragments_given(file_path, includes, _seen, read),
        file_path,
        own_overrides(raw),
    )
    return raw


def included_config_to_write(path: Path, cfg: dict) -> dict:  # REQ-1669
    """What a save of the spliced config ``cfg`` writes into ``path`` (amended 2026-12-17).

    A file without ``includes:`` takes ``cfg`` whole. A file with ``includes:`` keeps it and holds
    only the top-level sections whose value differs from what its fragments give; a fragment is
    never edited. A list section a fragment gives cannot be changed or removed by a save, nor can
    a section a fragment gives be removed: each is refused by name.
    """
    if not path.exists():
        return cfg
    file_path = path.resolve()
    raw = _read_mapping(file_path)
    includes = _include_paths(raw, file_path)
    if not includes:
        return cfg
    given = _fragments_given(file_path, includes, frozenset(), None)
    for key in given:
        if key not in cfg:
            raise ValueError(
                f"config {file_path}: section {key!r} comes from an included file; "
                "a save cannot remove it"
            )
    out: dict = {"includes": raw["includes"]}
    for key, value in cfg.items():
        if key == "includes":
            continue
        if key in given and (isinstance(given[key], list) or isinstance(value, list)):
            own = raw.get(key)
            spliced = (
                (own if isinstance(own, list) else []) + given[key]
                if isinstance(given[key], list)
                else given[key]
            )
            if value != spliced:
                raise ValueError(
                    f"config {file_path}: list section {key!r} comes from an included file; "
                    "a save cannot change it"
                )
            if key in raw:
                out[key] = own
        elif key not in given or value != given[key]:
            out[key] = value
    return out


def read_config_with_includes(path: str | Path) -> dict:  # REQ-1669
    """Load a config file (:func:`read_config_spliced`): parsed copies held in memory are
    replaced at their next use, and its ``views:`` become tables."""
    from provisa.core.config_location import note_config_changed

    # A config file is being (re)loaded — startup, a rebuild: parsed copies held in memory
    # (the request path's platform config) are replaced at their next use.
    note_config_changed()
    raw = read_config_spliced(path)
    commit_time_columns(views_as_tables(raw))
    return raw


#: A ``views:`` entry's keys that carry over to the table entry it becomes, by table-entry name.
_VIEW_KEYS = {
    "domain_id": "domain_id",
    "sql": "view_sql",
    "materialize": "materialize",
    "refresh_interval": "mv_refresh_interval",
    "description": "description",
    "alias": "alias",
    "columns": "columns",
    "preprocess": "mv_preprocess",
    "hold_on_failing_checks": "mv_hold_on_failing_checks",  # REQ-2133
    "mdm_mapping": "mdm_mapping",  # REQ-2281: an external MDM's crosswalk, translated by a view
    # REQ-2009: a view offers the GraphQL Aggregate and GroupBy root fields as a table does.
    "enable_aggregates": "enable_aggregates",
    "enable_group_by": "enable_group_by",
    # REQ-2109: the bitemporal declaration -- business key, valid time and recorded time, all
    # three or none; a materialized view declaring them keeps every version of its rows.
    "business_key": "business_key",
    "valid_time": "valid_time",
    "recorded_time": "recorded_time",
    # REQ-2066: a materialized view's load management window, when consumers may read it.
    "off_peak_window": "off_peak_window",
    "off_peak_tz": "off_peak_tz",
    # REQ-1921: a view naming a region is built and refreshed there alone.
    "region": "region",
    # REQ-2120: a materialized view's snapshot schedule, as a table entry's mv_* keys (REQ-961/962).
    "calendar": "mv_calendar",
    "grain": "mv_grain",
    "business_day_grain": "mv_business_day_grain",
    "allowed_lateness": "mv_allowed_lateness",
    "expected_events": "mv_expected_events",
}


def kafka_topics_as_tables(raw: dict) -> dict:  # REQ-147, REQ-1919
    """``raw`` with each Kafka source's topics declared as tables of the source, and each Kafka
    source declared as a source (a registered table names its source). A table or source the raw
    configuration already holds — the store's own, read back after the seed — is not declared
    again. Returns a new dict; ``raw`` is not changed."""
    kafka = raw.get("kafka_sources") or []
    if not kafka:
        return raw
    from provisa.kafka.security import declared_settings

    out = dict(raw)
    sources = list(out.get("sources") or [])
    tables = list(out.get("tables") or [])
    held_sources = {s.get("id") for s in sources}
    held_tables = {
        (
            t.get("source_id"),
            t.get("schema") or t.get("schema_name"),
            t.get("table") or t.get("table_name"),
        )
        for t in tables
    }
    for ks in kafka:
        source_id = ks["id"]
        if source_id not in held_sources:
            # REQ-147: as the source reads the topics (a landing, a listener), so it reaches them.
            settings = declared_settings(ks)
            sources.append(
                {
                    "id": source_id,
                    "type": "kafka",
                    "host": ks.get("bootstrap_servers", ""),
                    "username": settings["username"],
                    "password": settings["password"],
                    "federation_hints": settings["hints"],
                }
            )
            held_sources.add(source_id)
        for topic in ks.get("topics", []):
            name = topic.get("table_name") or topic.get("id", "").replace("-", "_")
            if (source_id, "default", name) in held_tables:
                continue
            tables.append(
                {
                    "source_id": source_id,
                    "domain_id": topic.get("domain_id", "support"),
                    "schema": "default",
                    "table": name,
                    "description": topic.get("description", ""),
                    "columns": [
                        {
                            "name": col.get("name", col) if isinstance(col, dict) else col,
                            # REQ-1426: the topic's declared type is the registered column's.
                            "data_type": col.get("data_type") if isinstance(col, dict) else None,
                            "visible_to": col.get("visible_to", ["org_admin", "analyst"])
                            if isinstance(col, dict)
                            else ["org_admin", "analyst"],
                            "description": col.get("description", "")
                            if isinstance(col, dict)
                            else "",
                        }
                        for col in topic.get("columns", [])
                    ],
                }
            )
            held_tables.add((source_id, "default", name))
    out["sources"] = sources
    out["tables"] = tables
    return out


def views_as_tables(raw: dict) -> dict:
    """Turn the config's ``views:`` block into the table entries it declares (REQ-133).

    A view is a table of the derived source whose rows its SQL defines — the spelling a ``tables:``
    entry with ``view_sql`` already has, which the load stores and the schema build registers
    (inline, and also materialized when it says so). Declared under ``views:``, a view used to be
    registered for refresh but never stored as a table, so nothing could read it. One spelling,
    one path: each entry becomes a table entry here, where the raw config is read."""
    from provisa.core.glossary import VIEW_TABLE_PREFIX
    from provisa.core.models import DERIVED_SOURCE_ID

    views = raw.pop("views", None) or []
    if not isinstance(views, list):
        raise ValueError("config views: must be a list")
    if not views:
        return raw  # nothing declared: the config is left exactly as written
    tables = raw.setdefault("tables", [])
    for view in views:
        unknown = set(view) - set(_VIEW_KEYS) - {"id"}
        if unknown:
            raise ValueError(f"view {view.get('id')!r}: unknown keys {sorted(unknown)}")
        if view.get("off_peak_window") and not view.get("materialize"):
            # REQ-2066: the window says when a stored view may be read; a view not stored is read
            # through its SQL from what it reads, each with its own load management.
            raise ValueError(
                f"view {view.get('id')!r}: off_peak_window applies to a materialized view "
                "(materialize: true)"
            )
        entry: dict[str, Any] = {
            "source_id": DERIVED_SOURCE_ID,
            "schema": "views",
            "table": f"{VIEW_TABLE_PREFIX}{view['id'].replace('-', '_')}",
        }
        entry.update({_VIEW_KEYS[k]: v for k, v in view.items() if k in _VIEW_KEYS})
        if entry.get("business_key") and entry.get("columns"):
            # REQ-2064: a bitemporal view answers each version's times beside its own columns.
            from provisa.mv.bitemporal import with_read_columns

            entry["columns"] = with_read_columns(
                entry["columns"], entry.get("valid_time"), entry.get("recorded_time")
            )
        tables.append(entry)
    return raw


def commit_time_columns(raw: dict) -> dict:
    """``raw`` with each table kept by change data capture given ``source_committed_at``, the
    commit time its landing carries (REQ-1163, federation/commit_time.py). Returns ``raw``."""
    from provisa.federation.commit_time import carries, with_column

    sources = {s.get("id"): s for s in raw.get("sources") or [] if isinstance(s, dict)}
    for table in raw.get("tables") or []:
        source = sources.get(table.get("source_id"))
        if source is None or not table.get("columns"):
            continue
        signal = table.get("change_signal") or source.get("change_signal")
        if carries(source.get("type"), signal):
            table["columns"] = with_column(table["columns"])
    return raw


def parse_config(path: str | Path) -> ProvisaConfig:  # REQ-250, REQ-1669
    """Parse and validate a YAML config file (with its ``includes:``). Does NOT resolve secrets."""
    return ProvisaConfig.model_validate(read_config_with_includes(path))


def load_control_plane(config_path: str | Path | None) -> ControlPlaneConfig:  # REQ-837
    """Read just the ``control_plane`` config section (or defaults).

    The control-plane database connections must be available before the full
    config is loaded (the admin UI needs the DB on first start, possibly before a
    config file exists), so this is parsed independently of ``parse_config``. It
    is the config layer — env/secret resolution happens here, not in callers."""
    from provisa.core.sandbox_pg_budget import CHILD_POOL_STEADY, this_child_pool

    if config_path and Path(config_path).exists():
        # REQ-1669: a wrapper config that only ``includes:`` the real one carries its
        # control_plane section through the same merge the full parse uses.
        raw = read_config_with_includes(config_path)
        cp = ControlPlaneConfig.model_validate(raw.get("control_plane", {}))
    else:
        cp = ControlPlaneConfig()
    pool = this_child_pool()
    if pool is None:
        return cp
    # REQ-2006: a sandbox process's pools open at most its share of the tier's connections, so the
    # tier's processes together stay under the server's limit, and keep only the steady few of it,
    # the rest overflow, so an idle process holds little.
    return cp.model_copy(update={"pool_min": CHILD_POOL_STEADY, "pool_max": pool})


def parse_config_dict(data: dict, *, stored: bool = False) -> ProvisaConfig:  # REQ-250
    """Parse and validate a config dict.

    Resolve secret references (``${provider:ref}``) on the raw dict BEFORE pydantic
    validation so they work for every field, not just the string fields re-resolved
    at use time. Without this, a ``${env:PG_PORT}`` in an ``int`` field (a source
    ``port``) reaches pydantic as the literal template and fails int-parsing.
    Resolution is idempotent, so the later per-field ``resolve_secrets(...)`` calls
    stay no-ops.

    ``stored``: ``data`` is the model the store holds (:func:`parse_store_raw`), parsed with the
    ``STORED_MODEL`` validation context.
    """
    from provisa.core.secrets import resolve_secrets_in_dict

    config = ProvisaConfig.model_validate(
        kafka_topics_as_tables(
            commit_time_columns(
                views_as_tables(_code_secrets_as_written(data, resolve_secrets_in_dict))
            )
        ),
        context={STORED_MODEL: stored},
    )
    # What is STORED is the config as written: a credential stays the reference the file gave,
    # and its value is resolved where it is used.
    config._written = _as_written(
        config, kafka_topics_as_tables(commit_time_columns(views_as_tables(data)))
    )
    return config


def sections_as_written(data: dict) -> dict:  # REQ-1557
    """``data`` with its sections as :func:`parse_config_dict` reads them (views and Kafka
    topics as tables), and nothing resolved: what a caller's rights are asked of before a
    reference in the document is read."""
    import copy

    return kafka_topics_as_tables(commit_time_columns(views_as_tables(copy.deepcopy(data))))


def invalid_text(refusal: ValueError, data: dict) -> str:  # REQ-1557
    """What to tell the caller whose config ``data`` was refused by ``refusal``, carrying no
    value a ``${env:...}`` in it resolved to: a validation's errors without the input each
    refused (the resolved document), and any such value the remaining text holds replaced by
    the name of the variable that gave it."""
    import os

    from pydantic import ValidationError

    from provisa.core.env_reference_guard import env_names

    if isinstance(refusal, ValidationError):
        errors = refusal.errors(include_input=False, include_url=False, include_context=False)
        text = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in errors)
    else:
        text = str(refusal)
    for name in sorted(set(env_names(data))):
        value = os.environ.get(name)
        if value:
            text = text.replace(value, f"(the value of {name})")
    return text


def _code_secrets_as_written(data: dict, resolve: Any) -> dict:
    """``resolve(data)``, but the mapping values resolved at use kept as the references written:
    a code source's declared secrets (REQ-2104), each resolved only when the code reads it,
    through Provisa's services (provisa/codesource/services.py), so a config naming a secret not
    yet in the vault loads; and a data-quality checker's whole connection (REQ-1443), resolved at
    each scan from the stored mapping (dq.scan.checker_connection), so a password the deployment
    has not set fails that scan by its name rather than every load of the org's model."""
    from provisa.codesource.source import CODE_SOURCE_TYPES
    from provisa.dq.contract import CHECKERS

    held: dict[int, dict[str, Any]] = {}
    sources = data.get("sources")
    if isinstance(sources, list):
        for i, source in enumerate(sources):
            mapping = source.get("mapping") if isinstance(source, dict) else None
            if not isinstance(mapping, dict):
                continue
            if source.get("type") in CHECKERS:
                held[i] = dict(mapping)
            elif source.get("type") in CODE_SOURCE_TYPES and "secrets" in mapping:
                held[i] = {"secrets": mapping["secrets"]}
    if not held:
        return resolve(data)
    resolved = resolve(
        {
            **data,
            "sources": [
                {**s, "mapping": {k: v for k, v in s["mapping"].items() if k not in held[i]}}
                if i in held
                else s
                for i, s in enumerate(sources)  # type: ignore[arg-type]
            ],
        }
    )
    for i, written in held.items():
        resolved["sources"][i]["mapping"].update(written)
    return resolved


_REFERENCE = "${"
#: A table's fields that name its data where it is: stored resolved (_as_written). Its live
#: block names the Kafka topic it follows, and the broker a change is published to.
_TABLE_NAMES = frozenset({"schema_name", "table_name", "alias", "query_template", "live"})


def _raw_of(raw: dict, model: BaseModel, name: str) -> Any:
    """The value a config dict gave the model field ``name`` (under its name or an alias)."""
    field = type(model).model_fields[name]
    keys = [name]
    if field.alias:
        keys.append(field.alias)
    if isinstance(field.validation_alias, str):
        keys.append(field.validation_alias)
    elif isinstance(field.validation_alias, AliasChoices):
        keys += [c for c in field.validation_alias.choices if isinstance(c, str)]
    for key in keys:
        if key in raw:
            return raw[key]
    return None


def _as_written(resolved: Any, raw: Any) -> Any:
    """``resolved`` (a validated config value) with every text value the file gave as a reference
    put back as that reference. ``raw`` is the same value in the file's own, unresolved, form.

    A value that is not text (a port given as ``${env:PG_PORT}``) stays resolved: it has no
    text form to store. A list the two forms disagree on in length cannot be paired, and is
    refused rather than stored resolved."""
    if isinstance(resolved, str):
        return raw if isinstance(raw, str) and _REFERENCE in raw else resolved
    if isinstance(resolved, BaseModel):
        if not isinstance(raw, dict):
            return resolved
        # What names a table's data is no credential: stored as resolved, it is read wherever the
        # table is, as its source's fields are not (resolved_source). A demo's shared stores name
        # its data by a variable its launcher sets (``catalog${env:REVIEWS_MONGO_NS}``).
        named = _TABLE_NAMES if isinstance(resolved, Table) else frozenset()
        update = {
            name: _as_written(getattr(resolved, name), _raw_of(raw, resolved, name))
            for name in type(resolved).model_fields
            if name not in named
        }
        return resolved.model_copy(update=update)
    if isinstance(resolved, dict):
        if not isinstance(raw, dict):
            return resolved
        return {key: _as_written(value, raw.get(key)) for key, value in resolved.items()}
    if isinstance(resolved, list):
        if not isinstance(raw, list):
            return resolved
        if len(raw) != len(resolved):
            raise ValueError(
                "the config as written and as validated disagree on a list's length; its "
                "references cannot be kept, so it is not loaded"
            )
        return [_as_written(value, raw[i]) for i, value in enumerate(resolved)]
    return resolved


def _record_config_tables(config: ProvisaConfig, source_id: str, mapping: dict) -> None:
    """REQ-2489: the tables the config registers on the Redis source ``source_id`` recorded in
    its ``mapping`` (in place) for its code to serve from the apply, so the first schema build
    finds its code serving them already. A column the config gives no type is recorded by that
    build, from the type it registers the column with (codesource.attach._records_registered)."""
    from provisa.redis.code_source import SERVED_TABLES, served_tables

    registered = [
        {
            "table_name": table.table_name,
            "columns": [
                {
                    "column_name": column.name,
                    "data_type": column.data_type,
                    "native_filter_type": column.native_filter_type,
                }
                for column in table.columns
                if column.data_type is not None
            ],
        }
        for table in config.tables
        if table.source_id == source_id
    ]
    wanted = served_tables(mapping, registered)
    if wanted is not None:
        mapping[SERVED_TABLES] = wanted


async def _record_builtin_code(config: ProvisaConfig) -> dict[str, dict]:  # REQ-2267, REQ-1914
    """The mapping of each built-in source (OpenAPI, remote GraphQL, OData) the config declares,
    by source id, with its code written and recorded as a save of it records it
    (``codesource.builtin.write``). Recorded at the apply, the store holds it: the schema build
    after the source's first table registration finds the code recorded and writes nothing to
    the model, so the ``model`` stamp it loads at is the one the control plane holds. A built
    source's code runs on its remote host and is not written here (REQ-2098).

    A source whose code cannot be written now (its spec or endpoint unreachable) is logged by
    name and stored as declared: REQ-2267 has an unreachable built-in source never stop a start,
    and the schema build writes its code once it can (codesource.attach._prepare_dev)."""
    from provisa.codesource.attach import graphql_remote_limits, seed_config_declared_builtin
    from provisa.codesource.builtin import ADDRESSED_TYPES, Reached, REACHED_TYPES
    from provisa.codesource.bundle import BundleRefused

    def reached_of(source_type: str, src: Any) -> Reached | None:
        """REQ-2486, REQ-2487, REQ-2491: where a source of a reached or addressed type (Trino,
        Elasticsearch, gRPC) is reached; None for another."""
        if source_type in REACHED_TYPES | ADDRESSED_TYPES:
            return Reached.of_source(src)
        return None

    from provisa.codesource.builtin import written_at_save
    from provisa.codesource.remote_sources import BUILT, mode_of

    from provisa.api.app import state
    from provisa.codesource.attach import reads_natively

    # REQ-2491: a Cosmos DB, Qdrant or Neo4j source's code is written by the schema build where an
    # engine attaches it, from its registered tables, never at the apply.
    declared = [
        src
        for src in config.written.sources
        if written_at_save(src.type.value)
        and mode_of(src.mapping) != BUILT
        # REQ-2486 (amended 2026-12-26): a type the engine reads with its own connector has no code.
        and not reads_natively(state, src.type.value)
    ]
    if not declared:
        return {}
    from provisa.codesource.source import context_for, forget

    ctx = await context_for(state)
    limits = graphql_remote_limits(state)
    recorded: dict[str, dict] = {}
    for src in declared:
        mapping = dict(src.mapping)
        if src.type.value == "redis":
            _record_config_tables(config, src.id, mapping)
        forget(src.id)  # whatever was prepared for the code an earlier apply or save wrote
        try:
            await seed_config_declared_builtin(
                src.id,
                src.type.value,
                mapping,
                src.path,
                ctx,
                limits,
                base_url=src.base_url,
                reached=reached_of(src.type.value, src),
            )
        except BundleRefused as refused:
            log.warning(
                "source %r: its built-in code could not be written at the apply: %s; "
                "the schema build writes it once it can",
                src.id,
                refused,
            )
            continue
        recorded[src.id] = mapping
    return recorded


async def _check_procedures(
    config: ProvisaConfig, conn: "Connection", *, connected: bool
) -> None:  # REQ-205
    """Hold each command of ``config`` that calls a stored procedure to its source's catalog, as
    its registration is: its binding and its arguments' types become the catalog's, and one the
    catalog does not list, or the database's own, refuses the configuration. A source that cannot be
    read now keeps its commands as declared, and each call of them is held to it
    (``executor.procedure_catalog``). ``connected``: the org's sources are, as they are stored; a
    seed or a rebuild precedes its connections. Read before the apply's transaction, which no
    source holds open."""
    from provisa.core.procedure import BINDING_KEY

    calling = {
        f.name: f
        for f in config.functions
        if f.impl_kind == "source_procedure" and BINDING_KEY in f.binding
    }
    if not calling:
        return
    from provisa.api.app import state
    from provisa.executor.procedure_catalog import checked

    stored = await source_repo.get_many(conn, sorted({f.source_id for f in calling.values()}))
    declared = {s.id: s for s in config.written.sources}
    moved = {i for i, s in declared.items() if source_repo.reconnects(stored.get(i), s)}
    types = {i: row["type"] for i, row in stored.items()}
    types |= {i: s.type.value for i, s in declared.items()}
    pool = state.source_pools.now("a load checks its procedures") if connected else None
    found, problems = await checked(
        [
            {**f.model_dump(), "arguments": [a.stored() for a in f.arguments]}
            for f in calling.values()
        ],
        types,
        pool,
        moved,
    )
    if problems:
        raise ValueError("; ".join(problems))
    for name, held in found.items():
        calling[name].binding = held.binding
        calling[name].arguments = [FunctionArgument.model_validate(a) for a in held.arguments]


async def _upsert_sources(  # REQ-012, REQ-250, REQ-2267
    conn: "Connection", config: ProvisaConfig, recorded: dict[str, dict]
) -> None:
    """Add each source the config declares to the store, or replace its definition. Stored as
    written: a credential's reference, never its value. ``recorded``: the mappings of the
    built-in sources whose code the apply recorded (:func:`_record_builtin_code`), stored in
    place of the mapping as declared."""
    for src in config.written.sources:
        if src.id in recorded:
            src = src.model_copy(update={"mapping": recorded[src.id]})
        # REQ-1921: a configuration carries a withdrawn source as withdrawn; REQ-2262: and its
        # setup outcomes as the store held them.
        await source_repo.upsert(
            conn, src, withdrawn=src.withdrawn, setup_outcomes=src.setup_outcomes
        )


def resolved_source(source: Source) -> Source:  # REQ-1919
    """A stored source with every reference it holds resolved, as the engine and the pools are
    given it. The store keeps the reference; the value is resolved here, at use."""
    from provisa.core.secrets import resolve_secrets_in_dict

    return Source.model_validate(resolve_secrets_in_dict(source.model_dump(by_alias=True)))


def register_sources(  # REQ-012, REQ-1266, REQ-1730, REQ-1919
    engine: Any,
    sources: list[Source],
    catalog_names: dict[str, str] | None = None,
    *,
    made_at: int,
) -> list[str]:
    """(Re)issue the engine catalog of each source. Returns the ids whose catalog failed.

    ``sources`` are resolved (:func:`resolved_source`). A failure is REPORTED, not swallowed:
    boot tolerates it (an unreachable source must not brick startup) but a wake does not,
    because on a wake this IS the catalog the next query reads. The caller decides which it is.
    ``catalog_names`` (REQ-1266) supplies the org-prefixed physical catalog name for a
    non-default org so the source attaches under its own namespace. ``made_at`` (REQ-1914): the
    ``model`` stamp the sources were read no earlier than.
    """
    return list(attach_failures(engine, sources, catalog_names, made_at=made_at))


def attach_failures(  # REQ-1914
    engine: Any,
    sources: list[Source],
    catalog_names: dict[str, str] | None = None,
    *,
    made_at: int,
) -> dict[str, str]:
    """:func:`register_sources`, with why each catalog that failed did, by source id."""
    failed: dict[str, str] = {}
    for src in sources:
        try:
            engine.register_source(
                src,
                resolve_secrets(src.password, credential=True),
                catalog_name=(catalog_names or {}).get(src.id),
                made_at=made_at,
            )
        except Exception as err:
            log.exception(
                "registering source %r on the engine catalog %r failed",
                src.id,
                (catalog_names or {}).get(src.id) or src.id,
            )
            failed[src.id] = str(err) or type(err).__name__
    return failed


from provisa.core.naming_rule_check import refuse_divergent_rule  # noqa: E402


async def _upsert_naming_rules(conn: "Connection", config: ProvisaConfig) -> None:
    """Add each naming rule the config declares, or replace the replacement of the rule with
    its pattern (REQ-1919: an apply removes nothing)."""
    for rule in config.naming.rules:
        # REQ-2190: the catalog's views apply the rule too, in PostgreSQL's regex engine.
        await refuse_divergent_rule(
            conn, rule.pattern, rule.replace, (t.table_name for t in config.tables)
        )
        held = (
            await conn.execute_core(
                select(naming_rules.c.id).where(naming_rules.c.pattern == rule.pattern)
            )
        ).fetchone()
        if held is None:
            await conn.execute_core(
                insert(naming_rules).values(pattern=rule.pattern, replacement=rule.replace)
            )
        else:
            await conn.execute_core(
                update(naming_rules)
                .where(naming_rules.c.id == held.id)
                .values(replacement=rule.replace)
            )


def _load_openapi_specs(config: ProvisaConfig) -> dict[str, dict]:
    """Pre-load OpenAPI specs once per source (avoid repeated HTTP fetches)."""
    openapi_specs: dict[str, dict] = {}
    for src in config.sources:
        if src.type.value == "openapi" and src.path:
            try:
                from provisa.openapi.exclusions import load_source_spec

                # REQ-1957: without what the source's own exclusions name.
                # REQ-2265: read with the credential the source's calls carry.
                openapi_specs[src.id] = load_source_spec(
                    resolve_secrets(src.path), src.mapping, source_id=src.id, auth=src.auth
                )
            except Exception as _e:
                log.warning("Failed to load OpenAPI spec for %s: %s", src.id, _e)
    return openapi_specs


def _enrich_openapi_table_columns(
    tbl: Table,
    spec: dict,
) -> None:
    """Update table columns with descriptions from the OpenAPI spec (in-place).

    REQ-1426: descriptions only. A column's data_type is design-time metadata carried by the
    config; nothing types a column while loading it.
    """
    from provisa.openapi.mapper import parse_spec
    from provisa.openapi.register import _schema_to_columns

    queries, _ = parse_spec(spec)
    match = next(
        (q for q in queries if normalize_op_id(q.operation_id) == normalize_op_id(tbl.table_name)),
        None,
    )
    if not match:
        return
    spec_col_map = {c["name"]: c for c in _schema_to_columns(match.response_schema)}
    for col in tbl.columns:
        if col.name in spec_col_map and not col.description:
            col.description = spec_col_map[col.name].get("description")


async def _handle_openapi_table(
    conn: "Connection",
    tbl: Table,
    src: Source,
    spec: dict,
) -> None:
    """The endpoint a config-declared OpenAPI table is served from, derived by the same function
    the admin registration uses (REQ-316, REQ-318). REQ-1915: nothing is fetched here. A table
    whose spec has no operation of its name fails the load: it would have nothing to be read
    from. The source's ``auth``, when it declares one, is what the caller sends."""
    from provisa.api_source.openapi_endpoint import (
        register_openapi_endpoint,
        register_openapi_source,
        store_openapi_auth,
    )

    assert src.base_url is not None
    # ``src`` is the source as written: a reference in its base URL or auth is stored as the
    # reference and resolved at each call (api_source.caller).
    await register_openapi_source(conn, src.id, src.base_url)
    if src.auth is not None:
        await store_openapi_auth(conn, src.id, src.auth.model_dump())
    await register_openapi_endpoint(conn, tbl, spec=spec, ttl=src.cache_ttl or 300)


def _validate_seeded_sources(config: ProvisaConfig) -> None:  # REQ-2251
    """A source of a seeded type is Provisa's own; a configuration declaring one is refused."""
    for src in config.sources:
        refusal = std.seeded_type_refusal(src.type.value)
        if refusal is not None:
            raise ValueError(f"source {src.id!r}: {refusal}")


_LOCAL_MACHINE = "local machine"
_LOOPBACK_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})


def _host_identities(host: str | None) -> frozenset[str]:  # REQ-2387
    """What ``host`` names, as this process reaches it: the local machine for a loopback name or
    address, a socket directory, or no host (libpq's local socket); otherwise the name itself and
    every address it resolves to here, so a compose service name, its container name and its
    address are one host."""
    import ipaddress
    import socket

    name = (host or "").strip().strip("[]").lower()
    if not name or name.startswith("/") or name in _LOOPBACK_NAMES:
        return frozenset({_LOCAL_MACHINE})
    identities = {name}
    try:
        infos = socket.getaddrinfo(name, None)
    except socket.gaierror:
        # REQ-2387: a name this process cannot resolve reaches no address from here, so it is
        # compared by name alone; the source's own connection reports it as unreachable.
        infos = []
    for info in infos:
        address = str(info[4][0])
        identities.add(_LOCAL_MACHINE if ipaddress.ip_address(address).is_loopback else address)
    return frozenset(identities)


def control_plane_login() -> tuple[str | None, int, str | None, str | None]:  # REQ-2387
    """(host, port, database, login) of this process's control-plane database."""
    from provisa.core.config_location import config_path_str

    host, port, database, user, _ = load_control_plane(config_path_str()).tenant_parts()
    return host, port, database, user


def control_plane_source_refusal(  # REQ-2387
    plane: tuple[str | None, int, str | None, str | None],
    source_id: str,
    source_type: str,
    host: str,
    port: int,
    database: str,
    username: str,
) -> str | None:
    """The refusal of a PostgreSQL source that connects to the control plane's own database
    (``plane``, :func:`control_plane_login`) as the control plane's login, or None. ``host``,
    ``database`` and ``username`` may be references; they are resolved here, as the source's
    connection resolves them."""
    if source_type != "postgresql":
        return None
    cp_host, cp_port, cp_database, cp_user = plane
    if (
        port != cp_port
        or resolve_secrets(database) != cp_database
        or resolve_secrets(username) != cp_user
    ):
        return None
    if not _host_identities(resolve_secrets(host)) & _host_identities(cp_host):
        return None
    return (
        f"source {source_id!r} connects to the control plane's own database ({cp_database!r} on "
        f"port {cp_port}) as the control plane's login {cp_user!r}; give the source its own "
        "database or its own login"
    )


def _validate_control_plane_sources(config: ProvisaConfig) -> None:  # REQ-2387
    """No PostgreSQL source the configuration declares is the control plane's database reached
    with the control plane's login."""
    postgresql = [src for src in config.sources if src.type.value == "postgresql"]
    if not postgresql:
        return
    plane = control_plane_login()
    for src in postgresql:
        # The host, database and login are resolved by the check, as the source's connection
        # resolves them (resolved_source); its other references are not read here.
        refusal = control_plane_source_refusal(
            plane, src.id, src.type.value, src.host, src.port, src.database, src.username
        )
        if refusal is not None:
            raise ValueError(refusal)


def _validate_neo4j_sources(config: ProvisaConfig) -> None:  # REQ-1668, REQ-1683
    """A neo4j source names host, port and database; a sparql source's host is its endpoint URL;
    a table under either carries the query it runs, and no other table carries one."""
    sources_by_id = {s.id: s for s in config.sources}
    for src in config.sources:
        if src.type.value == "neo4j":
            missing = [f for f in ("host", "port", "database") if not getattr(src, f)]
            if missing:
                raise ValueError(
                    f"neo4j source {src.id!r}: {', '.join(missing)} required (the HTTP transaction "
                    "endpoint is http://host:port/db/<database>/tx/commit)"
                )
        elif src.type.value == "sparql":
            if not (src.host or "").startswith(("http://", "https://")):
                raise ValueError(
                    f"sparql source {src.id!r}: host must be the SPARQL endpoint URL "
                    "(e.g. http://fuseki:3030/ds/query)"
                )
            from provisa.sparql.reasoning import source_reasoner

            source_reasoner(src.id, src.mapping)  # REQ-2138
    for tbl in config.tables:
        src = sources_by_id.get(tbl.source_id)
        stype = src.type.value if src is not None else None
        # REQ-1668, REQ-1683: a type whose tables each carry their query (its descriptor).
        is_query_api = stype in std.types_with("query_template_required")
        if is_query_api and not tbl.query_template:
            raise ValueError(
                f"table {tbl.table_name!r}: a table under {stype} source {tbl.source_id!r} requires "
                "query_template (the query that produces its rows)"
            )
        if stype == "sparql" and src is not None:
            from provisa.sparql.reasoning import inferred_iri, source_reasoner

            if inferred_iri(tbl.query_template) and source_reasoner(src.id, src.mapping) is None:
                raise ValueError(
                    f"table {tbl.table_name!r}: its query names one IRI, an inferred class or "
                    f"property, and sparql source {src.id!r} names no reasoner"
                )
        if stype == "cosmosdb":
            # REQ-1982: a container table, or a query table; its parameters checked either way.
            from provisa.cosmosdb.table import check_table as check_cosmos_table

            check_cosmos_table(tbl)
            continue
        if stype == "qdrant":
            # REQ-1983: a collection table, or a search; its arguments checked either way.
            from provisa.qdrant.table import check_table as check_qdrant_table

            check_qdrant_table(tbl)
            continue
        if stype in CODE_SOURCE_TYPES:
            # REQ-1984, REQ-1993, REQ-2200: a code table names its function; checked against the code when
            # the table is registered (its manifest is the code's, read in the worker's sandbox).
            from provisa.codesource.table import check_table as check_code_table

            check_code_table(tbl)
            continue
        if tbl.query_template and stype == "mongodb":
            # REQ-1980: a MongoDB table with a native query is a pipeline table.
            from provisa.mongodb.native_query import check_table

            check_table(tbl)
            continue
        if tbl.query_template and stype == "elasticsearch":
            # REQ-2017: an Elasticsearch table with a native query is a native search.
            from provisa.elasticsearch.native_query import check_table as check_search_table

            check_search_table(tbl)
            continue
        if tbl.query_template and not is_query_api:
            raise ValueError(
                f"table {tbl.table_name!r}: query_template is only valid under a neo4j, sparql, "
                "mongodb, elasticsearch, cosmosdb, qdrant, node or python source"
            )


def takes_arguments(source_type: str | None) -> bool:
    """REQ-2061: whether a ``source_type`` table takes arguments by name, which a table may fix
    (its descriptor's ``takes_arguments``). REQ-2069: a Jira table's arguments are its form's
    project and issue type."""
    return source_type in std.types_with("takes_arguments")


def _validate_table_arguments(config: ProvisaConfig) -> None:  # REQ-2061, REQ-2069
    """A table fixes arguments only where its source takes them by name: a GraphQL root field's
    arguments, an OpenAPI operation's parameters, a Jira form's project and issue type. Anywhere
    else it is refused by name; a Jira table fixing anything but its form is refused too."""
    from provisa.federation.jira import form_of

    types = {s.id: s.type.value for s in config.sources}
    for tbl in config.tables:
        stype = types.get(tbl.source_id)
        if stype == "jira":
            form_of(tbl)
        elif tbl.arguments and not takes_arguments(stype):
            raise ValueError(
                f"table {tbl.table_name!r}: arguments are fixed only on a table of a "
                f"graphql_remote, openapi or jira source, not {stype!r}"
            )


#: REQ-1986 (amended 2026-12-08): the source types whose config-declared parameterized table has
#: its read derived at load, and whose config read is named as its operation.
_READ_SOURCE_TYPES = frozenset({"openapi", "graphql_remote"})


def _validate_read_names(config: ProvisaConfig) -> None:  # REQ-1986
    """A read of an OpenAPI or remote GraphQL source has one name, its operation's (ONE FIELD,
    BASE OBJECTS): a config read declared under another is refused, naming both."""
    from provisa.compiler.operation_function import is_operation_function

    types = {s.id: s.type.value for s in config.sources}
    for func in config.functions:
        if types.get(func.source_id) not in _READ_SOURCE_TYPES:
            continue
        if not is_operation_function(
            {"impl_kind": func.impl_kind, "kind": func.kind, "returns": func.returns}
        ):
            continue
        if normalize_op_id(func.name) != normalize_op_id(func.function_name):
            raise ValueError(
                f"function {func.name!r}: the read of operation {func.function_name!r} of source "
                f"{func.source_id!r} is named as its operation, {func.function_name!r}, "
                f"not {func.name!r}"
            )


def _openapi_operation_id(spec: dict, tbl: Table) -> str:
    """The id of the operation of ``spec`` that ``tbl`` is read from, as its endpoint is matched
    (:func:`provisa.api_source.openapi_endpoint.openapi_operation`); refused, naming the table,
    when the spec has none."""
    from provisa.openapi.mapper import parse_spec

    queries, _ = parse_spec(spec)
    wanted = normalize_op_id(tbl.table_name)
    found = next((q for q in queries if normalize_op_id(q.operation_id) == wanted), None)
    if found is None:
        raise ValueError(
            f"table {tbl.table_name!r} of openapi source {tbl.source_id!r} requires a parameter, "
            "and its spec has no operation of its name to read it"
        )
    return found.operation_id


def _registered_type(column: Any) -> str:
    """A parameter's type, as its column is registered: the table is stored first, and the
    repository refuses a column the config left untyped (REQ-1426)."""
    assert column.data_type is not None, column.name
    return column.data_type


def derived_reads(config: ProvisaConfig, openapi_specs: dict[str, dict]) -> list[Function]:
    """REQ-1986 (amended 2026-12-08): the read of each parameterized table of an OpenAPI or
    remote GraphQL source that no config read returns, derived as Register Table derives it:
    named as the table, its operation the source's for the table, its arguments the table's
    parameters, its table on. ``config``'s tables carry the names they are registered under.

    An OpenAPI table's operation is the spec's operation of its name. A remote GraphQL table is
    the root field of its own name, which the source offers as the operation of the table's SQL
    name (``graphql_remote.mapper``)."""
    from provisa.compiler.naming import apply_sql_name
    from provisa.core.parameters import is_parameter, parameter_name, required_parameters
    from provisa.executor.source_operation import OPERATION_SCHEMA

    types = {s.id: s.type.value for s in config.sources}
    declared = {
        (f.source_id, normalize_op_id(f.returns))
        for f in config.functions
        if types.get(f.source_id) in _READ_SOURCE_TYPES and f.returns
    }
    derived: list[Function] = []
    for tbl in config.tables:
        source_type = types.get(tbl.source_id)
        if source_type not in _READ_SOURCE_TYPES or not required_parameters(tbl.columns):
            continue
        returns = f"{tbl.schema_name}.{tbl.table_name}"
        if (tbl.source_id, normalize_op_id(returns)) in declared:
            continue
        if source_type == "openapi":
            spec = openapi_specs.get(tbl.source_id)
            if not spec:
                # REQ-1986: the table itself is loaded without an endpoint when its source's spec
                # could not be read (_load_openapi_specs warns; _upsert_single_table skips its
                # endpoint), so there is no operation to name its read by.
                log.error(
                    "openapi source %s: spec not read; the read of table %s is not derived",
                    tbl.source_id,
                    tbl.table_name,
                )
                continue
            operation = _openapi_operation_id(spec, tbl)
        else:
            operation = apply_sql_name(tbl.table_name)
        derived.append(
            Function(
                name=tbl.table_name,
                source_id=tbl.source_id,
                schema_name=OPERATION_SCHEMA[source_type],
                function_name=operation,
                returns=returns,
                arguments=[
                    FunctionArgument(name=parameter_name(c), type=_registered_type(c))
                    for c in tbl.columns
                    if is_parameter(c)
                ],
                domain_id=tbl.domain_id,
                description=tbl.description,
                kind="query",
                impl_kind="source_operation",
                exposed_as_table=True,
            )
        )
    return derived


async def _handle_neo4j_table(conn: "Connection", tbl: Table, src: Source) -> None:  # REQ-1668
    """Persist the config table's Cypher as an api_endpoints row (plus its api_sources row)."""
    from provisa.neo4j.persist import persist_neo4j_table

    assert tbl.query_template is not None  # _validate_neo4j_sources
    await persist_neo4j_table(
        conn,
        source_id=src.id,
        host=src.host,
        port=src.port,
        database=src.database,
        base_url=src.base_url or None,  # as written; resolved at each call
        hints=src.federation_hints,  # REQ-295: whether it is reached over HTTPS
        username=src.username,  # REQ-295: the login, as written too
        password=src.password,
        table_name=tbl.table_name,
        query_template=tbl.query_template,
        columns=tbl.columns,
        ttl=tbl.cache_ttl or src.cache_ttl or 300,
    )


async def _handle_sparql_table(conn: "Connection", tbl: Table, src: Source) -> None:  # REQ-1683
    """Persist the config table's SPARQL as an api_endpoints row (plus its api_sources row)."""
    from provisa.sparql.persist import persist_sparql_table

    assert tbl.query_template is not None  # _validate_neo4j_sources
    await persist_sparql_table(
        conn,
        source_id=src.id,
        endpoint_url=src.host,  # as written; resolved at each call
        table_name=tbl.table_name,
        query_template=tbl.query_template,
        columns=tbl.columns,
        ttl=tbl.cache_ttl or src.cache_ttl or 300,
        options=src.mapping,  # REQ-2138: its reasoner and its credential's kind
        username=src.username,  # REQ-2138: the credential, as held (resolved at each call)
        password=src.password,
        default_graph_uri=src.federation_hints.get("default_graph_uri"),  # REQ-1740
    )


async def _source_kind(conn: "Connection", tbl: Table, src: Source | None) -> str | None:
    """The kind of ``tbl``'s source, whose spelling its declared column types are (REQ-1965):
    the config's source, else the one the control plane holds (a source registered there only).
    None for a derived view, which no source stores (REQ-1328)."""
    if src is not None:
        return src.type.value
    if tbl.source_id == DERIVED_SOURCE_ID:
        return None
    row = await source_repo.get(conn, tbl.source_id)
    if row is None:
        raise ValueError(
            f"table {tbl.table_name!r} names the source {tbl.source_id!r}, which is not declared "
            "and not registered"
        )
    return row["type"]


async def _upsert_single_table(
    conn: "Connection",
    engine: Any,
    tbl: Table,
    src: Source | None,
    openapi_specs: dict[str, dict],
    foreign_keys: frozenset[str],
) -> None:
    """Upsert one table and run source-type-specific post-upsert steps. ``foreign_keys``:
    :func:`config_foreign_keys` of the table."""
    if src and src.type.value == "openapi" and src.base_url:
        spec = openapi_specs.get(src.id, {})
        if spec:
            _enrich_openapi_table_columns(tbl, spec)

    # REQ-1426: data_type is design-time metadata — the config carries it and nothing infers it
    # here. A column that reaches this point untyped means the design was never completed; the
    # repository refuses it rather than persisting a hole the catalog renders as "unknown".
    # REQ-1965: a column declared natively nested registers as json with its hidden attributes,
    # as admin registration records it.
    kind = await _source_kind(conn, tbl, src)
    settle_declared_columns(tbl.columns, kind)
    from provisa.discovery.declared_keys import canonical_keys

    # REQ-1921: a configuration carries a withdrawn table as withdrawn.
    await table_repo.upsert(
        conn,
        tbl,
        declared=canonical_keys(kind, tbl),  # REQ-1923, REQ-2282
        withdrawn=tbl.withdrawn,
        config_foreign_keys=foreign_keys,
    )

    if src and src.type.value == "openapi" and src.base_url:
        spec = openapi_specs.get(src.id, {})
        if spec:
            await _handle_openapi_table(conn, tbl, src, spec)

    if src and src.type.value == "neo4j":
        await _handle_neo4j_table(conn, tbl, src)

    if src and src.type.value == "sparql":
        await _handle_sparql_table(conn, tbl, src)


async def _analyze_sources(  # REQ-275
    engine: Any, config: ProvisaConfig, catalog_names: dict[str, str] | None = None
) -> None:
    """Prime federation CBO stats after tables are registered — through the engine seam.

    ``catalog_names`` (REQ-1266) is the same map ``_upsert_sources`` registers under: the source
    lives at the org-prefixed catalog on a non-default org, so analyzing the bare name asked an
    isolated coordinator about a catalog it does not have and every ANALYZE died TABLE_NOT_FOUND.
    """
    for src in config.sources:
        try:
            engine.analyze(src, config.tables, catalog_name=(catalog_names or {}).get(src.id))
        except Exception:
            # Stats are an optimization — a source whose catalog cannot be analyzed still serves
            # queries — so this does not join the failed-catalog list. It is reported, never
            # silently dropped.
            log.exception("priming CBO stats for source %r failed", src.id)


def _expand_view_metrics(config: ProvisaConfig) -> None:  # REQ-1318
    """Compile each table's metric-composed view definition to SQL, in place on ``config``."""
    # REQ-1318: compile metric-composed view definitions to SQL at registration, so the
    # generated SELECT flows everywhere view_sql does (registered_tables.view_sql →
    # view_sql_map / MV registration). Free-hand view_sql with metric() calls is inlined
    # the same way. Config relationships key tables by table_name, so the registry ids
    # here ARE the semantic table names.
    from provisa.compiler import pivot
    from provisa.compiler.metric_expand import (
        expand_metric_calls_in_sql,
        generate_view_metrics_sql,
    )

    metric_registry = {m.name: m for m in config.metrics}
    semantic_tables: dict[str, dict] = {}
    _virtual_to_name: dict[str, str] = {}
    for t in config.tables:
        entry = {"id": t.table_name, "columns": [c.name for c in t.columns]}
        semantic_tables[t.table_name] = entry
        _virtual_to_name[t.table_name] = t.table_name
        _alias = getattr(t, "alias", None)
        if _alias:
            # Config relationships address tables by virtual name (alias when set) —
            # normalize both the registry key and the relationship ids to table_name.
            semantic_tables[_alias] = entry
            _virtual_to_name[_alias] = t.table_name
    semantic_rels = [
        {
            "source_table_id": _virtual_to_name.get(r.source_table_id, r.source_table_id),
            "target_table_id": _virtual_to_name.get(r.target_table_id, r.target_table_id),
            "source_column": r.source_column,
            "target_column": r.target_column,
        }
        for r in config.relationships
    ]
    for tbl in config.tables:
        if tbl.view_metrics is not None:
            tbl.view_sql = generate_view_metrics_sql(
                tbl.view_metrics, metric_registry, semantic_tables, semantic_rels
            )
        elif tbl.view_sql is not None:
            tbl.view_sql, _ = expand_metric_calls_in_sql(tbl.view_sql, metric_registry)
            _refuse_graph_table(tbl.table_name, tbl.view_sql)
            if pivot.mentions(tbl.view_sql):  # REQ-2474
                tbl.view_sql = pivot.plain_definition(
                    tbl.view_sql, [_registry_row(t) for t in config.tables]
                )


def _refuse_graph_table(view: str, sql: str) -> None:  # REQ-2515
    """A GRAPH_TABLE is read over the graph of the whole model, which is not built when a config is
    read: a view declared here holds its joins, and one saved in the admin has them written out."""
    from sqlglot.errors import SqlglotError

    from provisa.compiler.view_expand import parsed_view
    from provisa.transpiler.graph_table import GraphTableRefused
    from provisa.transpiler.sqlglot_nodes import GraphTable

    if "graph_table" not in sql.lower():
        return
    try:
        held = parsed_view(sql).find(GraphTable)
    except SqlglotError:
        return  # a definition not read is answered where it is, as it was
    if held is not None:
        raise GraphTableRefused(
            f"the view {view!r} declared in a config holds one; write its joins there, or save "
            "the view in the admin, which writes them"
        )


def _registry_row(table: Table) -> dict[str, Any]:
    """What ``pivot.registered_columns`` reads of a table's stored row, of one declared."""
    return {
        "table_name": table.table_name,
        "alias": table.alias,
        "domain_id": table.domain_id,
        "schema_name": table.schema_name,
        "source_id": table.source_id,
        "columns": [
            {"column_name": c.name, "alias": c.alias, "data_type": c.data_type}
            for c in table.columns
        ],
    }


def _settle_table_names(engine: Any, config: ProvisaConfig) -> None:  # REQ-471
    """Give each declared table the name it is registered under, in place on ``config``.

    Semantic-SQL naming authority (REQ-471): a source the engine cannot ATTACH in place is
    materialized into the store, so its registered/physical name is a semantic alias — not a
    source-physical name — and MUST be normalized through the central naming authority so all
    data in the store follows one convention. Attach sources keep their source-physical name
    (it must match the real table). Never rename inline — always route through apply_sql_name.

    A source read through its own SQL driver (Oracle on DuckDB, :func:`_read_by_its_name`) also
    keeps the name declared: its table is a named object in the source, and the landing read
    names it as registered, every Oracle identifier quoted (REQ-1730). The replica's own name in
    the store is :func:`federation.replica_address.replica_table_name`'s (REQ-1912), not this one.
    """
    from provisa.compiler.naming import apply_sql_name
    from provisa.federation.strategy import engine_attaches
    from provisa.jdbc_source.attach import reach_type

    if engine is None:
        return
    sources_by_id = {src.id: src for src in config.sources}
    settled: dict[str, str] = {}
    for tbl in config.tables:
        src = sources_by_id.get(tbl.source_id)
        if src is None or _read_by_its_name(src.type.value):
            continue
        if not engine_attaches(engine, reach_type(src, engine)):
            declared = f"{tbl.source_id}.{tbl.schema_name}.{tbl.table_name}"
            tbl.table_name = apply_sql_name(tbl.table_name)
            settled[declared] = f"{tbl.source_id}.{tbl.schema_name}.{tbl.table_name}"
    # A tag names its table as declared ("source.schema.table"): it follows the table to the
    # name the table is registered under.
    for ta in config.tag_assignments:
        if ta.table_ref in settled:
            ta.table_ref = settled[ta.table_ref]


def _read_by_its_name(source_type: str) -> bool:  # REQ-1730
    """Whether a table of ``source_type`` is read from its source by the name it is registered
    under: the type has a direct SQL driver of its own (``SourceDescriptor.driver`` or
    ``sqlalchemy_driver``) and no adapter that fetches its rows (``adapter_fetch``), so its
    landing is a SQL read of the table as named (``events.source_loader.direct_relation``); or
    it is a built-in whose code serves each table as the function of its own name in the source
    (``codesource.builtin.REACHED_TYPES``: a Pinot table, REQ-2491)."""
    from provisa.codesource.builtin import REACHED_TYPES
    from provisa.core.source_type_descriptor import descriptor

    if source_type in REACHED_TYPES:
        return True
    d = descriptor(source_type)
    return bool(d.driver or d.sqlalchemy_driver) and not d.adapter_fetch


async def _upsert_tables(  # REQ-013, REQ-016, REQ-251
    conn: "Connection",
    engine: Any,
    config: ProvisaConfig,
    openapi_specs: dict[str, dict],
    *,
    replace: bool,
) -> None:
    """``replace``: a demo rebuild (REQ-1919, DEMO ORGANISATIONS ARE THEIR CONFIG): a declared
    table takes its columns as declared. Otherwise an apply removes nothing, a column included."""

    from provisa.entities.adopted import with_own_record

    async def declared(tbl: Table) -> Table:
        tbl = await with_own_record(conn, tbl)  # REQ-2281
        return tbl if replace else await _keep_unlisted_columns(conn, tbl)

    _expand_view_metrics(config)
    # REQ-2052: a profile result named by its member takes the member's stored id where the member
    # is stored already; one whose member this apply registers first is resolved after it is.
    await _resolve_profile_results(conn, config, required=False)
    await _place_in_control_plane(conn, config)
    _settle_table_names(engine, config)
    if replace:
        await _rename_replaced_registrations(conn, config)
    await _refuse_published_name_clash(conn, config)

    # The rows a table's source-specific step writes (its API source and endpoint) are stored
    # from the source as written: a credential in its address stays a reference.
    written_by_id = {src.id: src for src in config.written.sources}
    pending = [t for t in config.tables if _profile_result_pending(t)]
    ready = [t for t in config.tables if not _profile_result_pending(t)]
    # REQ-2141 (A view registered before its source is resynced after it) and REQ-1919 (a model
    # is the same after every load): the views register after every other table, whatever order
    # the file lists them in -- an export lists the derived source's views first -- so a keyed
    # view's Class is derived against the terms its sources' columns already hold, as a file's
    # views: block (appended after its tables) always has it.
    for tbl in [t for t in ready if t.view_sql is None] + [t for t in ready if t.view_sql]:
        src = written_by_id.get(tbl.source_id)
        await _upsert_single_table(
            conn,
            engine,
            await declared(tbl),
            src,
            openapi_specs,
            config_foreign_keys(config, tbl),
        )
    await _resolve_profile_results(conn, config, required=True)
    for tbl in pending:
        src = written_by_id.get(tbl.source_id)
        await _upsert_single_table(
            conn,
            engine,
            await declared(tbl),
            src,
            openapi_specs,
            config_foreign_keys(config, tbl),
        )


def config_foreign_keys(config: ProvisaConfig, tbl: Table) -> frozenset[str]:
    """The columns of ``tbl`` that a relationship ``config`` declares makes foreign keys
    (:func:`provisa.core.repositories.relationship.foreign_key_end`). REQ-2141 (amended
    2026-12-08, VIEW CONCEPT AND EMPTIED TERMS): the table's first registration, which runs before
    the relationships are saved, tags none of them. A relationship reaches a table by its alias,
    else its table name, or as ``source.schema.table`` (:func:`declared_table_names`)."""
    names = _names_of(tbl)
    out: set[str] = set()
    for rel in config.relationships:
        end = rel_repo.foreign_key_end(rel)
        if end is None:
            continue
        side, columns = end
        if (rel.source_table_id if side == "source" else rel.target_table_id) in names:
            out.update(columns)
    return frozenset(out)


def _profile_result_pending(tbl: Table) -> bool:  # REQ-2052
    from provisa.core.models import pending_profile_result_name

    member, kind = tbl.profile_of, tbl.profile_kind
    if member is None or kind is None:
        return False
    return tbl.table_name == pending_profile_result_name(member, kind)


async def _resolve_profile_results(  # REQ-2052
    conn: "Connection", config: ProvisaConfig, *, required: bool
) -> None:
    """Name each result table the configuration names by its member (``profile_of``, ``kind``)
    by the member's stored id: ``<member>_<id>_profile_<kind>``. A member not stored yet is left
    pending unless ``required``, which refuses it by name; two members of one profiler sharing
    the name are refused, naming both."""
    from provisa.profiler.schema import result_table_name

    for tbl in config.tables:
        member, kind = tbl.profile_of, tbl.profile_kind
        if member is None or kind is None or not _profile_result_pending(tbl):
            continue
        rows = (
            await conn.execute_core(
                select(registered_tables.c.id, registered_tables.c.source_id).where(
                    registered_tables.c.table_name == tbl.profile_of,
                    registered_tables.c.profiler_source_id == tbl.source_id,
                )
            )
        ).fetchall()
        if len(rows) > 1:
            raise ValueError(
                f"profile_of {tbl.profile_of!r}: profiler {tbl.source_id!r} has more than one "
                f"member of that name ({', '.join(r.source_id for r in rows)})"
            )
        if not rows:
            if required:
                raise ValueError(
                    f"profile_of {tbl.profile_of!r}: no table of that name is a member of "
                    f"profiler {tbl.source_id!r}"
                )
            continue
        tbl.table_name = result_table_name(member, rows[0].id, kind)


async def _place_in_control_plane(conn: "Connection", config: ProvisaConfig) -> None:
    """A table of a kind that writes its own rows into the org's control plane (ingest, a
    profiler's results, a checker's scans: ``NO_REPLICA_TYPES``) is registered under the org's
    control-plane schema, the one location the compiler reaches it through (provisa_admin), as the
    admin path registers it (REQ-1771, REQ-1934, REQ-1443). A checker table's result relation is
    created there, empty until its first scan."""
    from provisa.core.environments import active_org_schema  # noqa: PLC0415
    from provisa.core.request_context import require_current_org  # noqa: PLC0415
    from provisa.dq.registration import is_checker_source_type  # noqa: PLC0415
    from provisa.dq.scan import ensure_relation  # noqa: PLC0415
    from provisa.federation.replica_routing import NO_REPLICA_TYPES  # noqa: PLC0415

    types = {s.id: str(getattr(s.type, "value", s.type)) for s in config.sources}
    for tbl in config.tables:
        stype = types.get(tbl.source_id)
        if stype not in NO_REPLICA_TYPES:
            continue
        tbl.schema_name = active_org_schema(require_current_org(), "")
        if is_checker_source_type(stype):
            await ensure_relation(conn, tbl.table_name)


async def registered_identities(  # REQ-2282
    conn: "Connection", config: ProvisaConfig
) -> frozenset[tuple[str, str, str]]:
    """The tables the store holds of the sources ``config``'s tables name, each as (source,
    schema, table). Read before an apply, it says which of the configuration's tables the apply
    registers for the first time (:func:`first_registered`)."""
    if not config.tables:
        return frozenset()
    t = registered_tables.c
    rows = await conn.execute_core(
        select(t.source_id, t.schema_name, t.table_name).where(
            t.source_id.in_({tbl.source_id for tbl in config.tables})
        )
    )
    return frozenset((r.source_id, r.schema_name, r.table_name) for r in rows.fetchall())


def first_registered(  # REQ-2282
    config: ProvisaConfig, held: frozenset[tuple[str, str, str]]
) -> list[Table]:
    """The tables an apply of ``config`` registered for the first time, in its order. ``held`` is
    :func:`registered_identities` from before the apply; ``config`` is the one applied, whose
    tables the apply has given the names they are registered under."""
    return [t for t in config.tables if (t.source_id, t.schema_name, t.table_name) not in held]


async def _rename_replaced_registrations(  # REQ-1919: DEMO ORGANISATIONS ARE THEIR CONFIG
    conn: "Connection", config: ProvisaConfig
) -> None:
    """A rebuild replaces a source's own earlier registration of a table it declares under
    another identity: a stored table of a declared table's source, publishing the same name in the
    same domain, that the configuration does not declare, is that table registered before (by an
    earlier release, or under another engine's naming, REQ-471). It takes the declared identity in
    place, keeping its id and everything that refers to it, so the upsert after it updates it
    rather than registering a second table under the name. Only one such row is renamed, never a
    retired one (REQ-2248: restoring it is its own act), and only when the declared identity is not
    stored already: anything else is a clash, refused by :func:`_refuse_published_name_clash`."""
    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.source_id,
                registered_tables.c.schema_name,
                registered_tables.c.table_name,
                registered_tables.c.alias,
                registered_tables.c.domain_id,
                registered_tables.c.retired,
            )
        )
    ).fetchall()
    stored = {(r.source_id, r.schema_name, r.table_name) for r in rows}
    declared = {(t.source_id, t.schema_name, t.table_name) for t in config.tables}
    renamed: set[int] = set()
    for tbl in config.tables:
        identity = (tbl.source_id, tbl.schema_name, tbl.table_name)
        if identity in stored:
            continue
        published = (
            domain_policy.table_domain_id(tbl.domain_id, tbl.table_name),
            tbl.alias or tbl.table_name,
        )
        earlier = [
            r
            for r in rows
            if r.source_id == tbl.source_id
            and r.id not in renamed
            and not r.retired
            and (r.source_id, r.schema_name, r.table_name) not in declared
            and (r.domain_id, r.alias or r.table_name) == published
        ]
        if len(earlier) != 1:
            continue
        (row,) = earlier
        await table_repo.update_values(
            conn, row.id, {"schema_name": tbl.schema_name, "table_name": tbl.table_name}
        )
        # The endpoint a remote table is served from is keyed by its source and table name
        # (table_repo.discard): it follows the table's name.
        await conn.execute_core(
            update(api_endpoints)
            .where(
                api_endpoints.c.source_id == row.source_id,
                api_endpoints.c.table_name == row.table_name,
            )
            .values(table_name=tbl.table_name)
        )
        renamed.add(row.id)
        stored.discard((row.source_id, row.schema_name, row.table_name))
        stored.add(identity)


class PublishedNameClash(ValueError):  # REQ-1919
    """An apply would register a second table under a name a table already has in its domain."""


async def _refuse_published_name_clash(  # REQ-1919
    conn: "Connection", config: ProvisaConfig
) -> None:
    """Refuse, naming both, an apply after which two tables would share a published name (alias,
    else table name) in one domain. An apply removes nothing, so a table the file moved to another
    schema, or a second source's table of the same name, would otherwise stand beside the one
    already registered and every lookup by that name would be ambiguous."""
    rows = (
        await conn.execute_core(
            select(
                registered_tables.c.source_id,
                registered_tables.c.schema_name,
                registered_tables.c.table_name,
                registered_tables.c.alias,
                registered_tables.c.domain_id,
            )
        )
    ).fetchall()
    final: dict[tuple[str, str, str], tuple[str, str]] = {
        (r.source_id, r.schema_name, r.table_name): (r.domain_id, r.alias or r.table_name)
        for r in rows
    }
    for tbl in config.tables:
        final[(tbl.source_id, tbl.schema_name, tbl.table_name)] = (
            domain_policy.table_domain_id(tbl.domain_id, tbl.table_name),
            tbl.alias or tbl.table_name,
        )
    holders: dict[tuple[str, str], list[str]] = {}
    for (source_id, schema_name, table_name), key in final.items():
        holders.setdefault(key, []).append(f"{source_id}.{schema_name}.{table_name}")
    clashes = {key: sorted(found) for key, found in holders.items() if len(found) > 1}
    if clashes:
        detail = "; ".join(
            f"{domain}.{name}: {' and '.join(found)}"
            for (domain, name), found in sorted(clashes.items())
        )
        raise PublishedNameClash(
            "the configuration would register two tables under one name in one domain — "
            f"{detail}. Delete one of them, or give one an alias, and apply again"
        )


async def _keep_unlisted_columns(conn: "Connection", tbl: Table) -> Table:  # REQ-1919
    """``tbl`` with the registered columns its declaration no longer lists added back as they are
    stored: an apply adds and updates and removes nothing, a column included."""
    from provisa.core.models import Column as ColumnModel

    held = (
        await conn.execute_core(
            select(registered_tables.c.id).where(
                registered_tables.c.source_id == tbl.source_id,
                registered_tables.c.schema_name == tbl.schema_name,
                registered_tables.c.table_name == tbl.table_name,
            )
        )
    ).fetchone()
    if held is None:
        return tbl
    listed = {c.name for c in tbl.columns}
    kept = [
        ColumnModel.model_validate(
            {
                **{k: v for k, v in col.items() if k in ColumnModel.model_fields and v is not None},
                "name": col["column_name"],
            }
        )
        for col in await table_repo.load_columns(conn, held.id)
        if col["column_name"] not in listed
    ]
    if not kept:
        return tbl
    return tbl.model_copy(update={"columns": [*tbl.columns, *kept]})


async def _upsert_relationships(
    conn: "Connection", config: ProvisaConfig, *, defer_unregistered: bool
) -> None:  # REQ-018, REQ-019, REQ-020
    """Upsert the relationships the file declares. Nothing is removed here (REQ-1919): one the
    file no longer declares is judged with everything else at the end of the load.

    ``defer_unregistered``: a relationship naming a table the file does not declare -- one a
    remote source's registration brings later in the same boot -- is left for that registration's
    retry (:func:`register_waiting_relationships`); the caller that passes it retries. One on a
    column such a table, registered by an earlier boot, came without is left out and its source
    named in the log (REQ-2400), as is one keyed on a numeric column that such a table declares no
    size for (REQ-826). Every other failure fails the load, naming the relationship."""
    declared = declared_table_names(config)
    for rel in config.relationships:
        try:
            waiting = await upsert_declared_relationship(conn, rel, declared)
        except rel_repo.ColumnNotRegistered as absent:
            if not defer_unregistered or absent.table_name in declared:
                raise
            log.error("source %r: %s", absent.source_id, absent)
            continue
        except KeyColumnUnsized as unsized:  # REQ-826: left out on the same terms
            if not defer_unregistered or unsized.table_name in declared:
                raise
            log.error("source %r: relationship %r: %s", unsized.source_id, rel.id, unsized)
            continue
        if waiting is not None and not defer_unregistered:
            raise ValueError(
                f"relationship {rel.id!r} names {waiting!r}, which no registration holds"
            )


def declared_table_names(config: ProvisaConfig) -> frozenset[str]:
    """The names a relationship reaches the file's own tables by: each one's alias, else its
    table name, and its ``source.schema.table`` (table_repo.find_by_table_name)."""
    return frozenset(name for t in config.tables for name in _names_of(t))


def _names_of(tbl: Table) -> frozenset[str]:  # REQ-014
    """The names a reference reaches ``tbl`` by: its virtual name, and its source.schema.table."""
    return frozenset(
        (tbl.alias or tbl.table_name, f"{tbl.source_id}.{tbl.schema_name}.{tbl.table_name}")
    )


async def upsert_declared_relationship(
    conn: "Connection", rel: Any, declared: frozenset[str]
) -> str | None:
    """Upsert one relationship the configuration declares. None once it is registered; the table
    it is waiting for when that table is not one the file declares (a remote source registers it)
    and is not registered yet. Anything else -- a table the file declares that did not register,
    a column its table does not have registered (REQ-2400), a type its table already has --
    raises, naming the relationship."""
    try:
        await rel_repo.require_registered_columns(conn, rel)
        await rel_repo.upsert(conn, rel)
    except rel_repo.TableNotRegistered as exc:
        if exc.table_name not in declared:
            return exc.table_name
        raise ValueError(f"relationship {rel.id!r}: {exc}") from exc
    except (rel_repo.ColumnNotRegistered, KeyColumnUnsized):
        raise  # each names the table and the column itself, and has its own code
    except ValueError as exc:
        raise ValueError(f"relationship {rel.id!r}: {exc}") from exc
    return None


async def register_waiting_relationships(
    conn: "Connection", config: ProvisaConfig
) -> list[tuple[str, str]]:  # REQ-2400
    """Upsert the configuration's relationships again once remote sources have registered tables,
    so those that waited for one are registered. Returns the ones still waiting, each with the
    table it waits for.

    The load has checked every column of the tables the file declares, so a column found not
    registered here is a remote source's table's: the relationship is left out and the source is
    named in the log, and the server goes on (REQ-2400, amended 2026-12-12). Any other failure
    raises, naming the relationship."""
    declared = declared_table_names(config)
    waiting: list[tuple[str, str]] = []
    for rel in config.relationships:
        try:
            table_name = await upsert_declared_relationship(conn, rel, declared)
        except rel_repo.ColumnNotRegistered as absent:
            log.error("source %r: %s", absent.source_id, absent)
            continue
        except KeyColumnUnsized as unsized:  # REQ-826
            log.error("source %r: relationship %r: %s", unsized.source_id, rel.id, unsized)
            continue
        if table_name is not None:
            waiting.append((rel.id, table_name))
    return waiting


async def _upsert_metrics(conn: "Connection", config: ProvisaConfig) -> None:  # REQ-1317, REQ-1320
    """Upsert the metrics the file declares. Nothing is removed here (REQ-1919): one the file no
    longer declares is judged at the end of the load. Fact-derived metrics (``from_fact`` set,
    REQ-1320) are parts of their fact table and are never judged by the file's list."""
    for m in config.metrics:
        if m.from_fact is None:
            await metric_repo.upsert(conn, m)
        else:
            await metric_repo.upsert_of_fact(conn, m)


async def _resolve_tag_assignment_table(
    conn: "Connection", ta: TagAssignment
) -> TagAssignment:  # REQ-1377, REQ-1266
    """The assignment with ``table_id`` resolved in THIS org's registry.

    ``table_ref`` ("source.schema.table") is the config-vocabulary identity and wins whenever it
    is present: a serial ``table_id`` is local to one org's ``registered_tables``. The demo config
    object is shared by every demo org, and the default org's runtime rewrites its assignments
    from its own rows — serial included — so a second org honouring that serial inserts a
    ``table_id`` its registry never issued and the FK rejects the whole org build.
    """
    if ta.table_ref is None:
        return ta
    parts = ta.table_ref.split(".")
    if len(parts) != 3:
        raise ValueError(
            f"tag assignment {ta.tag_id!r}: table_ref {ta.table_ref!r} "
            "must be 'source.schema.table'"
        )
    resolved = await tag_repo.resolve_table_id(conn, *parts)
    if resolved is None:
        raise ValueError(
            f"tag assignment {ta.tag_id!r}: table_ref {ta.table_ref!r} "
            "names a table that is not registered"
        )
    return ta.model_copy(update={"table_id": resolved})


async def set_product_members(  # REQ-1634
    conn: "Connection", config: ProvisaConfig, *, defer_unregistered: bool = False
) -> None:
    """Each declared data product's members become exactly the tables and commands it lists: the
    product owns its membership, so its declaration is the whole of it. A table is named by its
    virtual name (its alias, else its table name) in the product's domain, or as
    ``source.schema.table`` where that name is not unique there; a name no registered table of
    that domain answers fails the load, naming the product.

    ``defer_unregistered``: a product naming a table the file does not declare -- a seeded table,
    which a remote source's registration brings later in the same boot -- is left whole for the
    caller's retry once that registration is done, as a relationship is (see
    :func:`_upsert_relationships`); a name the file itself declares that did not register still
    fails the load."""
    declared = declared_table_names(config)
    for dp in config.data_products:
        table_ids = []
        waiting = None
        for name in dp.tables:
            row = await _product_table(conn, name, dp.domain_id)
            if row is None or row["domain_id"] != dp.domain_id:
                if defer_unregistered and name not in declared:
                    waiting = name
                    break
            if row is None:
                raise ValueError(
                    f"data product {dp.id!r} lists table {name!r}, which no registration holds"
                )
            table_ids.append(int(row["id"]))
        if waiting is not None:
            continue
        try:
            await data_product_repo.set_members(
                conn, dp.id, table_ids=table_ids, commands=dp.commands
            )
        except data_product_repo.MembershipRefused as refused:
            raise ValueError(f"data product {dp.id!r}: {refused}") from refused
        await _save_declared_offers(conn, dp)


async def _product_table(conn: "Connection", name: str, domain_id: str) -> dict | None:
    """The registered table a data product of ``domain_id`` names: by its alias, else its table
    name, in that domain, or as ``source.schema.table``; one of another domain when its own has
    none, and None when no registration holds the name."""
    parts = name.split(".")
    if len(parts) == 3:
        return await table_repo.get_by_name(conn, *parts)
    return await table_repo.find_member(conn, name, domain_id)


async def _save_declared_offers(conn: "Connection", dp: DataProduct) -> None:  # REQ-2180
    """Each offer ``dp`` declares added, or replacing the product's offer of its name; a sample's
    views named as the product's tables are. An offer the store refuses fails the load, naming the
    product. A sample's views are checked against the published build by the build the load is
    followed by, which lists a sample that does not hold for review (REQ-2180, amended
    2026-11-16), and derives their contracts."""
    from provisa.core.models import DataProductOffer
    from provisa.core.repositories import data_product_offer as offer_repo

    held = {o["name"]: o["id"] for o in await offer_repo.list_offers(conn, dp.id)}
    for declared in dp.offers:
        views = []
        for name in declared.sample_views:
            row = await _product_table(conn, name, dp.domain_id)
            if row is None:
                raise ValueError(
                    f"data product {dp.id!r}: offer {declared.name!r} names view {name!r}, "
                    "which no registration holds"
                )
            views.append(int(row["id"]))
        offer = DataProductOffer.model_validate({**declared.model_dump(), "sample_views": views})
        try:
            await offer_repo.save_declared(conn, dp.id, offer, offer_id=held.get(offer.name))
        except offer_repo.OfferRefused as refused:
            raise ValueError(
                f"data product {dp.id!r}: offer {declared.name!r}: {refused}"
            ) from refused


async def _upsert_column_rules(conn: "Connection", config: ProvisaConfig) -> None:  # REQ-2278
    """Save each column rule the config declares, replacing the rule its key and role hold. A rule
    names a tag the store holds (or a code-defined one), a classification kind, and a role."""
    from provisa.core.repositories import column_rule as column_rule_repo
    from provisa.core.schema_org import roles
    from provisa.profiler.classify import kind_of

    for rule in config.column_rules:
        if rule.tag_id is not None and await tag_repo.get(conn, rule.tag_id) is None:
            raise ValueError(
                f"column rule of role {rule.role_id!r} names tag {rule.tag_id!r}, which does not "
                "exist"
            )
        if rule.classification is not None:
            try:
                kind_of(rule.classification)
            except KeyError as exc:
                raise ValueError(
                    f"column rule of role {rule.role_id!r} names classification "
                    f"{rule.classification!r}, which is no classification kind"
                ) from exc
        held = await conn.execute_core(select(roles.c.id).where(roles.c.id == rule.role_id))
        if held.fetchone() is None:
            raise ValueError(
                f"column rule on {rule.tag_id or rule.classification!r} names role "
                f"{rule.role_id!r}, which does not exist"
            )
        await column_rule_repo.upsert(conn, rule)


async def _row_rule_targets(  # REQ-1676, REQ-1384, REQ-1679
    conn: "Connection", rule: RLSRule, registry: list[dict]
) -> list[dict]:
    """The registered rows (with ``columns``) the row rule ``rule`` is applied to: its table, every
    table of its domain and of the domains below it (REQ-1363) or carrying its tag, or its action's
    rows as its output contract declares them."""
    if rule.action_name:
        from provisa.api.data.action_governance import contract_columns

        action = await function_repo.get_function(
            conn, rule.action_name
        ) or await function_repo.get_webhook(conn, rule.action_name)
        if action is None:
            raise ValueError(
                f"row rule of role {rule.role_id!r} names action {rule.action_name!r}, which is "
                "not registered"
            )
        contract = contract_columns(action)
        if contract is None:
            raise ValueError(
                f"row rule of role {rule.role_id!r} is on action {rule.action_name!r}, which "
                "declares no output columns for it to read"
            )
        return [
            {
                "table_name": rule.action_name,
                "domain_id": action["domain_id"],
                "columns": [{"column_name": c["name"], "data_type": c["type"]} for c in contract],
            }
        ]
    if rule.tag_id:
        from provisa.security.row_filters import tagged_table_ids

        carrying = tagged_table_ids(await tag_repo.list_assignments(conn)).get(rule.tag_id, set())
        return [t for t in registry if t["id"] in carrying]
    if rule.domain_id:
        from provisa.compiler.rls_validate import domain_rule_targets
        from provisa.security.domain_tree import parent_map

        parents = parent_map(await domain_repo.list_all(conn))
        return domain_rule_targets(rule.domain_id, registry, parents)
    assert rule.table_id is not None  # rls_repo.upsert has refused a rule with no target
    named = await rls_repo.rule_table(conn, rule)
    assert named is not None  # rls_repo.upsert has refused a table that is not registered
    table = await table_repo.get(conn, named["id"])
    assert table is not None
    return [table]


async def _rule_naming(
    conn: "Connection", registry: list[dict]
) -> "tuple[RuleNaming, dict[str, str]]":  # REQ-1676, REQ-1366
    """How the model this apply builds names its tables' fields, and each source's catalog, read
    in the apply's transaction as the schema build reads them (api.apply_dry_run): a row rule the
    configuration declares names a table by exactly the names its save and its queries do."""
    from provisa.api.app import _load_build_domains, state
    from provisa.api.app_loaders import catalog_name_for_source
    from provisa.api.app_schema_build import org_domain_prefix
    from provisa.api.model_reload import registered_source_rows
    from provisa.compiler.rls_validate import RuleNaming
    from provisa.graphql_remote.relation_columns import table_columns_outside_relation

    rules = [
        dict(r._mapping)
        for r in (
            await conn.execute_core(
                select(naming_rules.c.pattern, naming_rules.c.replacement).order_by(
                    naming_rules.c.id
                )
            )
        ).fetchall()
    ]
    sources = await registered_source_rows(conn)
    inputs = {
        "naming_rules": rules,
        "domain_prefix": org_domain_prefix(),
        "domains": await _load_build_domains(conn),
        "columns_outside_relation": table_columns_outside_relation(
            dict(state.graphql_remote_sources),
            {(t["source_id"], t["table_name"]): t["id"] for t in registry},
        ),
    }
    catalogs = {
        **state.source_catalogs,
        **{
            sid: catalog_name_for_source(state, row["type"], sid, row["federation_hints"])
            for sid, row in sources.items()
            if row.get("type")
        },
    }
    return RuleNaming.of(inputs, sources, _calls_judged), catalogs


def _calls_judged(rule: Any, source_types: Collection[str]) -> str | None:  # REQ-001
    """``call_rights.model_calls_refused`` for the deployment's engine."""
    from provisa.api.app import state
    from provisa.pgwire.call_rights import model_calls_refused

    return model_calls_refused(rule, source_types, state)


async def _check_row_predicates(  # REQ-1676, REQ-2074
    conn: "Connection", config: ProvisaConfig
) -> None:
    """Hold each row rule and each write grant's rows and check that the config declares to what
    the admin surface holds one to when it is saved (:func:`validate_rls_predicate`): every name in
    it is one of the model's. Run once the tables, tags and commands are in place, in the apply's
    transaction, so a refusal leaves nothing of the configuration behind."""
    from provisa.compiler.rls_validate import RowRuleRefused, validate_rls_predicate

    granted = [t for t in config.tables if any(g.rows or g.check for g in t.write_grants)]
    if not config.rls_rules and not granted:
        return
    registry = await table_repo.list_all(conn)
    naming, catalogs = await _rule_naming(conn, registry)
    for rule in config.rls_rules:
        targets = await _row_rule_targets(conn, rule, registry)
        if rule.action_name:
            # An action's rule reads its action's rows alone, as it is saved (REQ-1366).
            from provisa.compiler.rls_validate import validate_action_rls_predicate

            (target,) = targets
            problem = validate_action_rls_predicate(rule.filter, target, catalogs, _calls_judged)
        else:
            problem = validate_rls_predicate(
                rule.filter, targets, registry, catalogs, naming=naming
            )
        if problem is not None:
            on = rule.table_id or rule.domain_id or rule.action_name or rule.tag_id
            raise RowRuleRefused(f"row rule of role {rule.role_id!r} on {on!r}: {problem}")
    for tbl in granted:
        held = await table_repo.get_by_name(conn, tbl.source_id, tbl.schema_name, tbl.table_name)
        assert held is not None  # _upsert_tables has registered it
        for grant in tbl.write_grants:
            for stated in (grant.rows, grant.check):
                if stated is None:
                    continue
                problem = validate_rls_predicate(stated, [held], registry, catalogs, naming=naming)
                if problem is not None:
                    raise RowRuleRefused(
                        f"{grant.operation} grant for {grant.role!r} on "
                        f"{tbl.alias or tbl.table_name!r}: {problem}"
                    )


async def _load_after_tables(  # REQ-1919
    conn: "Connection", config: ProvisaConfig, *, refs_before: Any, defer_unregistered: bool
) -> None:
    """The apply's steps after the tables: what refers to tables."""

    # 5.9 Tags (REQ-1373/REQ-1377): registry rows, then the assignments on columns -- before the
    # relationships, since a column the config tags identifier keeps the tag and is given no key
    # by a relationship (REQ-2141, amended 2026-12-07: a tag the config sets is kept over the
    # derived key). System tags are code-defined intrinsics (models.SYSTEM_TAGS) and never
    # stored, so a config naming one upserts nothing.
    from provisa.core.models import SYSTEM_TAG_IDS, TAG_PARAM_SEPARATOR, base_tag_id

    for tg in config.tags:
        # REQ-1467: a registry id is a base id, refused here as the admin save refuses it: one
        # with the separator parses as a tag carrying a value, so nothing would ever match it.
        if TAG_PARAM_SEPARATOR in tg.id:
            base, _, value = tg.id.partition(TAG_PARAM_SEPARATOR)
            raise ValueError(
                f"Tag id {tg.id!r} may not contain {TAG_PARAM_SEPARATOR!r} — the separator "
                f"introduces a parameter value on an assignment; declare the tag as {base!r} "
                f"and assign it as {tg.id!r} to carry the value {value!r}"
            )
        # A config naming a system tag (`entity`) names the code-defined one, and storing it
        # would shadow the intrinsic with a user row (REQ-1467).
        if base_tag_id(tg.id) in SYSTEM_TAG_IDS:
            continue
        await tag_repo.upsert(conn, tg)
    for ta in config.tag_assignments:
        if ta.object_type == "column":
            await tag_repo.assign(conn, await _resolve_tag_assignment_table(conn, ta))

    # 6. Relationships (tables must exist first).
    await _upsert_relationships(conn, config, defer_unregistered=defer_unregistered)

    # 6.5 Metrics (REQ-1317/REQ-1320): governed metric definitions; fact-derived ones preserved.
    await _upsert_metrics(conn, config)

    # 6.6 The other tag assignments: relationships must exist first so assignment FKs resolve.
    for ta in config.tag_assignments:
        if ta.object_type in ("column", "term", "rls_rule", "agent"):
            # REQ-2145: placed once the glossary has settled; REQ-2208: once rules are; REQ-2465:
            # once agents are.
            continue
        await tag_repo.assign(conn, await _resolve_tag_assignment_table(conn, ta))

    # 7. RLS rules (tables + roles must exist first)
    from provisa.compiler.rls_validate import RowRuleRefused

    for rule in config.rls_rules:
        if rule.tag_id and TAG_PARAM_SEPARATOR in rule.tag_id:
            # REQ-1467: a rule is on a tag's base id, as tags are matched; on a value it would
            # never be applied.
            raise RowRuleRefused(
                f"row rule of role {rule.role_id!r} on tag {rule.tag_id!r}: a row rule is on a "
                "tag, not on one of its values; write tag_id: "
                f"{rule.tag_id.partition(TAG_PARAM_SEPARATOR)[0]!r}"
            )
        await rls_repo.upsert(conn, rule)

    # 7.1 Tags on row rules (REQ-2208), once every rule is in place.
    for ta in config.tag_assignments:
        if ta.object_type == "rls_rule":
            await tag_repo.assign(conn, await _resolve_tag_assignment_rule(conn, ta))

    # 7.2 Column rules (REQ-2278), keyed on a tag (the tags are in place) or a classification.
    await _upsert_column_rules(conn, config)

    # 8. Tracked DB functions
    for func in config.functions:
        await function_repo.upsert_function(conn, func, return_schema=func.return_schema)

    # 8.5 Data-product members (REQ-1634), once their tables and commands exist.
    await set_product_members(conn, config, defer_unregistered=defer_unregistered)

    # 9. Tracked webhooks. Config is the trusted source of truth, so a config-declared webhook is
    # pre-approved (REQ-209): without an 'executed' creation_request the schema gate in
    # app_loaders would silently exclude it from GraphQL forever (DB functions load ungated).
    from provisa.core.repositories import creation_request as cr_repo

    for wh in config.written.webhooks:  # as written: a credential in its URL stays a reference
        await function_repo.upsert_webhook(conn, wh)
        await cr_repo.ensure_executed(conn, "webhook", wh.name, "config")

    # 9a. Row rules and write grants (REQ-1676), judged once all they may name is registered.
    await _check_row_predicates(conn, config)

    # 9b. Scheduled triggers (REQ-1003): the file's are the loading org's -- at boot, the
    # deployment org's -- written to its model store, never scheduled from the file. Its own
    # admin-made triggers are left as they are.
    from provisa.core.repositories import scheduled_trigger as trigger_repo

    await trigger_repo.load_from_config(conn, list(config.scheduled_triggers))

    # 10. Policy sweep: dynamically-registered rows (openapi/hasura/graphql_remote) are not
    # in this config file, so the model validator can't catch them. In single-domain mode any
    # surviving row with a foreign domain_id is a hard error — re-register the offending source.
    if domain_policy.single_domain():
        await _validate_existing_domains(conn, domain_policy.default_domain())

    # 10.5 Glossary term edges (REQ-1641): resolved by name after every term this config
    # declares or derives exists — an abstract term with no edge to a grounded term can never
    # be live, so this is what actually connects it rather than the name-collision trick of
    # declaring a term with the same name as a derived one.
    for gt in config.glossary_terms:
        # REQ-1844: every term name in the catalog is lowercase, and the declared term was
        # stored that way (upsert_declared_term), so it and its edges' targets are looked up
        # that way too — a name the file wrote with a capital letter is the same term.
        # REQ-1591: a name is unique only within a domain, so the declared term is the one of
        # its name in its domains, and an edge's target is found from them.
        from_id = await _declared_term_id(conn, gt)
        for edge in gt.edges:
            target_id = await glossary_repo.resolve_reference(
                conn, edge.to.strip().lower(), near=gt.domains
            )
            if target_id is None:
                raise ValueError(
                    f"glossary term {gt.name!r} has an edge to {edge.to!r}, "
                    "which does not exist in this config or the catalog"
                )
            await glossary_repo.add_edge(conn, from_id, target_id, edge.rel_type)

    # 10.6 Class terms (REQ-2141): resolved by name, like the edges above, once every term the
    # config declares or derives exists and every table has its columns (a class needs a key).
    await _declare_class_terms(conn, config)
    # The relationships this load replaced (step 10) and the class terms it declared re-settle
    # every key ref on its Class (REQ-2141).
    await glossary_repo.rehome_keys(
        conn,
        {r.id for r in (await conn.execute_core(select(registered_tables.c.id))).fetchall()},
    )
    # 10.7 Same-entity relationships (REQ-2141): held to their rule once both their tables have
    # the class terms this config declares (the relationships were saved before them, at 10).
    await _check_identities(conn, config)
    # 10.8 Term statuses (REQ-2144): what the config asserts of each declared term's status,
    # once its edges, refs and class groundings make its admission what it will be.
    await _declare_term_statuses(conn, config)
    # 10.9 Entities (REQ-2281, amended 2026-12-03): each term's entity block, once every table,
    # term and term edge is in place, and before the settle, so a ref a grounding moves leaves its
    # derived term to it.
    await _declare_entities(conn, config)

    # 10.95 Agents (REQ-2465), once the domains, roles and commands they name exist, and the views,
    # metrics and entities their pages draw; then their tags.
    from provisa.core.repositories import agent as agent_repo

    for agent in config.agents:
        await agent_repo.upsert(conn, agent, beside=config.agents)
    for ta in config.tag_assignments:
        if ta.object_type == "agent":
            await tag_repo.assign(conn, ta)

    # 11. Glossary settle (REQ-1387): purged/replaced tables cascaded their term refs away
    # before the upserts above could relink them; runs LAST so a rename that re-registers the
    # same column names revives its terms instead of losing their definitions to an early sweep.
    await glossary_repo.sweep_refless_terms(conn, before=refs_before)

    # 12. Tags on glossary terms (REQ-2145), once every term and its refs have settled.
    for ta in config.tag_assignments:
        if ta.object_type == "term":
            await tag_repo.assign(conn, await _resolve_tag_assignment_term(conn, ta))


async def _declare_entities(conn: "Connection", config: ProvisaConfig) -> None:  # REQ-2281
    """Write the entity block of each term the configuration declares with one through the
    entities store, the path the admin API takes (:func:`provisa.entities.declared.declare`); a
    refusal names the entity. REQ-2281 (amended 2026-12-03): an entity is a property of its term."""
    from provisa.entities.declared import declare

    # Entity names are org-wide, though a term's name is unique only within its domains.
    named = [t.name.strip().lower() for t in config.glossary_terms if t.entity is not None]
    for twice in sorted({n for n in named if named.count(n) > 1}):
        raise ValueError(f"entity {twice!r} is declared more than once")
    for term in config.glossary_terms:
        if term.entity is not None:
            await declare(conn, term.name, term.entity)


async def _resolve_tag_assignment_rule(
    conn: "Connection", ta: TagAssignment
) -> TagAssignment:  # REQ-2208
    """The row rule assignment with ``rls_rule_id`` resolved by the rule's role, target and rights
    (``rls_rule``), which a configuration names it by; a serial alone is kept as given."""
    if ta.rls_rule is None:
        if ta.rls_rule_id is None:
            raise ValueError(f"tag assignment {ta.tag_id!r} on a row rule names no rule")
        return ta
    resolved = await tag_repo.resolve_rls_rule_id(conn, ta.rls_rule)
    if resolved is None:
        raise ValueError(
            f"tag assignment {ta.tag_id!r} names the row rule of {ta.rls_rule.role_id!r} "
            f"{ta.rls_rule.model_dump(exclude_none=True)}, which does not exist"
        )
    return ta.model_copy(update={"rls_rule_id": resolved})


async def _resolve_tag_assignment_term(
    conn: "Connection", ta: TagAssignment
) -> TagAssignment:  # REQ-2145
    """The term assignment with ``term_id`` resolved by its term's name, refused as the term's own
    tagging refuses it (provisa.core.term_tags.refuse_term_tag)."""
    from provisa.core.term_tags import TermTagRefused, refuse_term_tag

    if not ta.term:
        raise ValueError(f"tag assignment {ta.tag_id!r} on a term names no term")
    name = ta.term.strip().lower()  # REQ-1844: every term name in the catalog is lowercase
    # REQ-1591: a tag assignment names its term without a domain; several of that name are
    # refused by name (TermNameAmbiguous), never guessed.
    term_id = await glossary_repo.resolve_term(conn, name, domains=None)
    if term_id is None:
        raise ValueError(
            f"tag assignment {ta.tag_id!r} names term {ta.term!r}, which does not exist in this "
            "config or the catalog"
        )
    try:
        await refuse_term_tag(conn, term_id, ta.tag_id)
    except TermTagRefused as refused:
        raise ValueError(f"tag {ta.tag_id!r} cannot go on term {ta.term!r}: {refused}") from None
    return ta.model_copy(update={"term_id": term_id})


async def _declare_term_statuses(conn: "Connection", config: ProvisaConfig) -> None:
    import datetime

    stated = [
        t
        for t in config.glossary_terms
        if t.approve or t.deprecate is not None or t.retire is not None or t.restore
    ]
    if not stated:
        return
    statuses = await glossary_repo.term_statuses(conn)
    today = datetime.date.today()
    for gt in stated:
        term_id = await _declared_term_id(conn, gt)
        try:
            # Loading the same configuration again changes nothing: an approval already made
            # stands.
            if gt.approve and statuses[term_id] == "draft":
                await glossary_repo.approve_term(conn, term_id, by=None)
                statuses[term_id] = "approved"
            if gt.restore:
                if statuses[term_id] in ("deprecated", "retired"):
                    await glossary_repo.restore_term(conn, term_id, by=None)
            elif gt.retire is not None:
                successor = None
                if gt.retire.successor is not None:
                    successor = await glossary_repo.resolve_reference(  # REQ-1591
                        conn, gt.retire.successor.strip().lower(), near=gt.domains
                    )
                    if successor is None:
                        raise ValueError(
                            f"glossary term {gt.name!r} names {gt.retire.successor!r} as its "
                            "successor, which does not exist in this config or the catalog"
                        )
                if statuses[term_id] != "retired":
                    await glossary_repo.retire_term(
                        conn, term_id, reason=gt.retire.reason, successor=successor, by=None
                    )
            elif gt.deprecate is not None:
                # Loading the same configuration again changes nothing: a deprecation already
                # stated stands, and one its planned date has retired stays retired.
                if statuses[term_id] == "approved":
                    await glossary_repo.deprecate_term(
                        conn,
                        term_id,
                        reason=gt.deprecate.reason,
                        retire_on=gt.deprecate.retire_on,
                        by=None,
                        today=today,
                    )
                elif statuses[term_id] == "draft":
                    raise glossary_repo.StatusRefused(
                        "term_not_approved",
                        "only an approved term is deprecated; this one is draft (state approve)",
                    )
        except glossary_repo.StatusRefused as exc:
            raise ValueError(f"glossary term {gt.name!r}: {exc}") from exc


async def _check_identities(conn: "Connection", config: ProvisaConfig) -> None:
    from provisa.core.repositories.identity import stored_refusal

    for rel in config.relationships:
        if rel.same_entity:
            refused = await stored_refusal(conn, rel.id)
            if refused is not None:
                raise ValueError(refused.message)


async def _declared_term_id(conn: "Connection", term: GlossaryTermConfig) -> int:
    """The id of a term this configuration declares, found by its name in its declared domains as
    upsert_declared_term found or made it (REQ-1591)."""
    term_id = await glossary_repo.find_declared_term(
        conn, term.name.strip().lower(), set(term.domains)
    )
    if term_id is None:
        raise ValueError(f"glossary term {term.name!r} was not declared in {term.domains!r}")
    return term_id


async def _declare_class_terms(conn: "Connection", config: ProvisaConfig) -> None:
    """The class terms the config declares, settled together (REQ-2141 amended 2026-12-07): a
    term is checked against every table the config grounds in it, whatever their order in the
    file (glossary_repo.declare_class_terms)."""
    groundings: dict[int, int] = {}
    declaring: dict[str, list[str]] = {}  # each class term's name -> the tables declaring it
    for table in config.tables:
        if table.class_term is None:
            continue
        address = f"{table.source_id}.{table.schema_name}.{table.table_name}"
        # REQ-1844: every term name in the catalog is lowercase. REQ-1591: the class term is
        # found from the table's domain, since a name is unique only within a domain.
        name = table.class_term.strip().lower()
        class_term_id = await glossary_repo.resolve_reference(conn, name, near={table.domain_id})
        if class_term_id is None:
            raise ValueError(
                f"table {address} names {table.class_term!r} as its class term, "
                "which does not exist in this config or the catalog"
            )
        row = (
            await conn.execute_core(
                select(registered_tables.c.id).where(
                    (registered_tables.c.source_id == table.source_id)
                    & (registered_tables.c.schema_name == table.schema_name)
                    & (registered_tables.c.table_name == table.table_name)
                )
            )
        ).fetchone()
        assert row is not None, f"table {address} was upserted by this load"
        groundings[row.id] = class_term_id
        declaring.setdefault(name, []).append(address)
    if not groundings:
        return
    try:
        await glossary_repo.declare_class_terms(conn, groundings)
    except glossary_repo.TermIsProperty as exc:
        tables = ", ".join(declaring[exc.term])
        raise ValueError(f"table {tables} cannot have a class term: {exc}") from exc
    except (
        glossary_repo.TableHasNoPrimaryKey,
        glossary_repo.TableExcludedFromOntology,  # REQ-2141 (amended 2026-12-08)
        TableInIdentity,
    ) as exc:
        raise ValueError(f"table {exc.table} cannot have a class term: {exc}") from exc


def _refuse_placed_outside_one_domain(config: ProvisaConfig) -> None:  # REQ-1919
    """With domains off, refuse a configuration that places anything in another domain, before it
    writes. A file that turns domains off itself is judged so when it is read (ProvisaConfig);
    one that states no mode is judged here, under the mode of the org it is applied to."""
    if not domain_policy.single_domain():
        return
    one = domain_policy.default_domain()
    if placed := config.placed_outside(one):
        raise domain_policy.PlacedOutsideOneDomain(placed, one)


async def _apply_in_txn(  # REQ-012, REQ-013, REQ-016, REQ-041, REQ-250, REQ-1266, REQ-1919
    config: ProvisaConfig,
    conn: "Connection",
    engine: Any = None,
    *,
    defer_unregistered: bool,
    replace: bool = False,
    recorded: dict[str, dict],
    contract_right: "ContractRight | None" = None,
) -> list[str]:
    """Add and update, through the model store, everything the config declares, within the
    caller's transaction. Nothing the config does not declare is removed; ``replace`` (a demo
    rebuild) takes each declared table's columns as declared (:func:`_upsert_tables`). ``engine`` decides only the names tables are
    registered under (REQ-471); no catalog is issued here (:func:`register_sources`).

    ``recorded``: the built-in sources' mappings with their code recorded
    (:func:`_record_builtin_code`), stored in place of their mappings as declared.

    ``contract_right`` is asked for every freshness contract the store did not hold (REQ-858), and
    for every trigger that runs as a role (REQ-1003).

    Returns the source ids whose change feed could not be reached (REQ-1861).
    """
    _refuse_placed_outside_one_domain(config)
    # REQ-2438: a metric the configuration declares or breaks refuses it. Where its remote
    # sources' tables register after it, the build that follows them compiles the metrics.
    from provisa.api.admin._metric_compile import MetricCheck

    compiled = None if defer_unregistered else await MetricCheck.begin(conn)
    contracts = await function_repo.freshness_contracts(conn)
    from provisa.core.repositories import scheduled_trigger as trigger_repo

    triggers = await trigger_repo.run_as_role(conn)

    # REQ-1591: a term's domains are derived by joining its refs to registered_tables, so the
    # snapshot step 11's sweep needs is taken here — before the column replace in _upsert_tables
    # removes the very rows it reads.
    refs_before = await glossary_repo.before_ref_removal(conn)

    # 0. Regions and their stores (REQ-1921/1922), before the sources and tables that name them.
    from provisa.core.repositories import region as region_repo

    # As written: a store's URL carries its credential, kept the reference the file gave and
    # resolved where it is used (region_stores.bind_region_stores). Stored resolved, it held the
    # password of the host that seeded it, and a host given another was refused at every start.
    for store in config.written.stores:
        await region_repo.upsert_store(conn, store)
    for selected in config.regions:
        await region_repo.upsert_region(conn, selected)

    # 1. Sources, and the Kafka sources with their topics (REQ-147)
    await _upsert_sources(conn, config, recorded)
    from provisa.core.repositories import kafka_source as kafka_repo

    for spec in config.written.kafka_sources:
        await kafka_repo.upsert(conn, spec)
    from provisa.core.repositories import connector as connector_repo

    for connector in config.connectors:  # REQ-2221
        await connector_repo.upsert(conn, connector)

    # 2. Domains
    if domain_policy.single_domain():
        # Seed the implicit single-domain bucket so registered_tables FK resolves.
        await domain_repo.upsert(conn, Domain(id=domain_policy.default_domain()))
    for dom in config.domains:
        await domain_repo.upsert(conn, dom)

    # 3. Naming rules
    await _upsert_naming_rules(conn, config)

    # 4. Roles (before tables/RLS so FK refs exist)
    for role in config.roles:
        # A role the config declares is the deployment's own definition, as a seeded role is:
        # it carries no org, and the admin surfaces do not delete it.
        await role_repo.upsert(conn, role, org_id=None)

    # 4.5 Data products (before tables; their members are set once tables and commands exist)  # REQ-1634
    # REQ-1634 STATUS: a retired product's successor may come later in the file, so every product
    # exists before any names its successor.
    for dp in config.data_products:
        await data_product_repo.upsert(conn, dp.model_copy(update={"successor": None}))
    for dp in config.data_products:
        if dp.successor is not None:
            await data_product_repo.upsert(conn, dp)

    # 4.6 Glossary terms (after domains, so declared scope names something real)  # REQ-1641
    # upsert_declared_term upserts by name (its unique key); an apply removes nothing.
    for gt in config.glossary_terms:
        await glossary_repo.upsert_declared_term(
            conn,
            gt.name,
            definition=gt.definition,
            calculation_method=gt.calculation_method,  # REQ-2243
            domains=set(gt.domains),
        )

    # 4.7 Calendars (REQ-2120): before the tables, whose views name one as their mv_calendar.
    from provisa.core.repositories import calendar as calendar_repo
    from provisa.events.calendars import calendar_of

    for declared in config.calendars:
        fields = declared.model_dump()
        # Validated when the config was parsed (CalendarConfig); the column holds a date.
        await calendar_repo.upsert(
            conn, {**fields, "retail_anchor": calendar_of(fields).retail_anchor}
        )

    # 5. Tables + columns
    openapi_specs = _load_openapi_specs(config)
    _validate_table_live_delivery(config)
    _validate_change_signal(config)
    _validate_dq_contracts(config)
    from provisa.profiler.registration import validate_config as _validate_profilers  # noqa: PLC0415

    _validate_profilers(config)  # REQ-1934
    _validate_probe_type(config)
    _validate_freshness_commands(config)
    _validate_watermark_columns(config)
    _validate_seeded_sources(config)
    _validate_control_plane_sources(config)
    _validate_neo4j_sources(config)
    _validate_table_arguments(config)
    _validate_read_names(config)  # REQ-1986
    _validate_row_materialize(config)
    _validate_file_globs(config, await _stored_glob_sources(conn, config))
    _validate_delta(config)
    _validate_role_ttl(config)
    _validate_triggers(config)
    _validate_paging(config)
    _validate_replicate(config)
    _validate_landing_ttl(config)
    failed_feeds = await _check_change_feeds(config)
    from provisa.mv import source_rules, source_tags

    # REQ-1922: a demo rebuild makes its views anew, so none of their columns was there before.
    rules_before = source_rules.Stored() if replace else await source_rules.stored_rules(conn)
    tags_before = {} if replace else await source_tags.derived_columns(conn)  # REQ-1375
    await _upsert_tables(conn, engine, config, openapi_specs, replace=replace)
    # REQ-1986 (amended 2026-12-08): a parameterized table with no read declared has its read
    # derived, named as the table as registered, and registered with the config's own commands.
    config.functions.extend(derived_reads(config, openapi_specs))
    await _load_after_tables(
        conn, config, refs_before=refs_before, defer_unregistered=defer_unregistered
    )
    # REQ-1922: once the tags and column rules its sources are masked by are in place.
    await source_rules.copy_source_rules(conn, rules_before, declared=config.tables)
    # REQ-1375: after them, which register the views of an entity the file declares.
    await source_tags.copy_source_tags(conn, tags_before, declared=config.tables)
    if compiled is not None:
        await compiled.require(conn, saved={m.name for m in config.metrics})
    await function_repo.ask_for_freshness_contracts(conn, contracts, contract_right)
    await trigger_repo.ask_for_roles(conn, triggers, contract_right)
    return failed_feeds


# REQ-814: which live strategies each source type can use is its descriptor's
# (``live_strategies``). Dispatch is on strategy, not source_type; this capability-gates strategy
# by the source's real push ability. Any pollable federated SQL source may use "poll".
# REQ-824: non-PG RDBMS have no native push mechanism; they reach CDC only through a source-level
# Debezium transport block. The types that can use "debezium" are the exhaustive set on which a
# cdc block is meaningful (PostgreSQL among them, with its native LISTEN/NOTIFY).
# Strategies whose delta-transport is inherited from Source.cdc (REQ-824), and so
# require the source to declare a cdc block — except on a "kafka" source type, whose
# transport is the source's own Kafka connection.
_TRANSPORT_STRATEGIES = {"debezium", "kafka"}


def cdc_block_types() -> frozenset[str]:
    """The source types on which a source-level cdc block is meaningful: those that can use
    "debezium" (REQ-824)."""
    return frozenset(n for n, s in std.declared("live_strategies").items() if "debezium" in s)


def debezium_captured_types() -> frozenset[str]:
    """The source types that reach CDC only through Debezium: they can use "debezium" and have
    no native push mechanism (REQ-824)."""
    strategies = std.declared("live_strategies")
    return frozenset(n for n in cdc_block_types() if "native" not in strategies[n])


def _allowed_strategies(source_type: str | None) -> set[str]:
    # Default: only watermark polling through the engine (any federated SQL source).
    return set(std.declared("live_strategies").get(source_type or "", {"poll"}))


def _validate_table_live_delivery(config) -> None:
    """Validate live change-feed config on all tables (REQ-282–287, REQ-813, REQ-814, REQ-824)."""
    for source in config.sources:
        # REQ-824: a source-level cdc block only makes sense on CDC-capable RDBMS sources.
        if getattr(source, "cdc", None) is not None:
            stype = getattr(source, "type", None)
            if stype not in cdc_block_types():
                raise ValueError(
                    f"Source {source.id!r}: cdc transport config not supported for source type "
                    f"{stype!r} (only PostgreSQL and Debezium-captured RDBMS)"
                )
            # REQ-1951: how its schema registry is reached is refused by name here as it is when
            # the source is saved through the admin API (RegistrySettingRefused is a ValueError).
            from provisa.kafka.avro_registry import validate_settings  # noqa: PLC0415

            validate_settings(source.id, source.cdc.model_dump())

    sources_by_id = {s.id: s for s in config.sources}
    for table in config.tables:
        if table.live is None:
            continue
        strategy = table.live.strategy
        source = sources_by_id.get(table.source_id)
        stype = getattr(source, "type", None) if source else None

        if strategy == "poll" and not table.live.watermark_column:
            raise ValueError(
                f"Table {table.table_name!r}: live.strategy=poll requires watermark_column"
            )
        if strategy == "kafka" and table.live.kafka is None and stype != "kafka":
            raise ValueError(
                f"Table {table.table_name!r}: live.strategy=kafka requires a kafka params block"
            )
        if source is None:
            continue
        # REQ-814: capability-gate strategy by source type.
        if strategy not in _allowed_strategies(stype):
            raise ValueError(
                f"Table {table.table_name!r}: live.strategy={strategy!r} not supported for source "
                f"type {stype!r} (allowed: {sorted(_allowed_strategies(stype))})"
            )
        # REQ-824: debezium/kafka transport on an RDBMS source is inherited from the
        # source's cdc block — require it. (A "kafka" source type carries its own transport.)
        if (
            strategy in _TRANSPORT_STRATEGIES
            and stype in cdc_block_types()
            and getattr(source, "cdc", None) is None
        ):
            raise ValueError(
                f"Table {table.table_name!r}: live.strategy={strategy} on source {source.id!r} "
                f"({stype}) requires source-level cdc transport (bootstrap_servers/topic_prefix)"
            )


# REQ-925: canonical IR types a watermark may take. A watermark drives WHERE wm > cursor
# incremental reads, so it MUST be monotonic non-decreasing: an incrementing integer or a
# temporal column. Text/float/boolean/uuid/bytea/numeric are rejected — they give no reliable
# ordering for delta reads. (numeric is excluded: a scale/rounding column is not an increment.)
_MONOTONIC_WATERMARK_IR = frozenset(
    {"smallint", "integer", "bigint", "timestamp", "timestamptz", "date", "time"}
)


def _validate_watermark_columns(config) -> None:  # REQ-924, REQ-925
    """A table's watermark must be one of its OWN columns (REQ-924) and monotonic (REQ-925).

    The watermark is the top-level ``Table.watermark_column`` or, when set on live config, the table's
    ``live.watermark_column``. It is rejected when it names a column the table does not have, or
    when that column's type is not a monotonic (integer/temporal) IR type. Type is checked only
    when the column's ``data_type`` is known — introspection fills it for sources whose columns are
    reflected at startup, and the selection is re-validated then; existence is always checked when
    the table declares columns."""
    from provisa.core.ir_types import to_ir  # noqa: PLC0415

    for table in config.tables:
        live = getattr(table, "live", None)
        watermark = table.watermark_column or (live.watermark_column if live is not None else None)
        if not watermark:
            continue
        columns = list(table.columns or [])
        if not columns:
            continue  # columns filled by introspection later; re-validated at selection then
        col = next((c for c in columns if c.name == watermark), None)
        if col is None:
            raise ValueError(
                f"Table {table.table_name!r}: watermark_column {watermark!r} is not a column of "
                f"the table (watermark must name an existing column)"
            )
        if col.data_type is None:
            continue  # type not yet resolved (deferred introspection); re-checked at selection
        if to_ir(col.data_type) not in _MONOTONIC_WATERMARK_IR:
            raise ValueError(
                f"Table {table.table_name!r}: watermark_column {watermark!r} has type "
                f"{col.data_type!r} which is not monotonic non-decreasing; a watermark must be a "
                f"timestamp/date/time or an incrementing integer"
            )


def _validate_change_signal(config) -> None:  # REQ-932
    """Capability-gate change_signal. Push transports (debezium/kafka) require the source's cdc
    block (a "kafka" source type carries its own transport). The signal resolves table → source."""
    from provisa.core.change_signal import (  # noqa: PLC0415
        kafka_topic_refusal,
        native_signal_refusal,
        resolve,
    )

    sources_by_id = {s.id: s for s in config.sources}
    for table in config.tables:
        source = sources_by_id.get(table.source_id)
        source_signal = getattr(source, "change_signal", None) if source else None
        sig = resolve(getattr(table, "change_signal", None), source_signal)
        stype = getattr(source, "type", None) if source else None
        stype_val = getattr(stype, "value", stype)
        refused = native_signal_refusal(str(stype_val), sig) if source is not None else None
        if refused is None and source is not None:
            live = getattr(table, "live", None)
            kafka = getattr(live, "kafka", None) if live is not None else None
            refused = kafka_topic_refusal(
                str(stype_val), sig, getattr(kafka, "topic", None) if kafka is not None else None
            )
        if refused is not None:
            raise ValueError(f"Table {table.table_name!r}: {refused}")
        if sig not in ("debezium", "kafka"):
            continue
        if stype_val == "kafka":
            continue
        if source is None or getattr(source, "cdc", None) is None:
            raise ValueError(
                f"Table {table.table_name!r}: change_signal={sig} requires source-level cdc "
                f"transport on {table.source_id!r} (bootstrap_servers/topic_prefix)"
            )


def _validate_dq_contracts(config) -> None:  # REQ-1443
    """Validate data-quality checker tables and REPLACE their columns with the shipped schema.

    The per-table derivation lives in :func:`provisa.dq.registration.derive_checker_table`, shared
    with the admin registerTable mutation so a checker table registered through the UI comes out
    identical to the same table written in YAML. What this adds is the whole-config half: a
    ``dq_contract`` on a non-checker table is a config error, because its rows would come from
    wherever that source's loader fetched them and the results schema does not describe those.

    Whether the dataset names a governed table is checked after the schema build
    (``app_loaders._build_and_register_schemas``): the dataset carries pgwire's semantic names,
    which do not exist until the tables are compiled.
    """
    from provisa.dq.contract import CHECKERS  # noqa: PLC0415
    from provisa.dq.registration import (  # noqa: PLC0415
        derive_checker_table,
        is_checker_source_type,
        require_scan_interval,
    )

    sources_by_id = {s.id: s for s in config.sources}
    for table in config.tables:
        source = sources_by_id.get(table.source_id)
        stype = getattr(source, "type", None) if source else None
        if not is_checker_source_type(stype):
            if table.dq_contract is not None:
                raise ValueError(
                    f"Table {table.table_name!r}: dq_contract is only valid on a data-quality "
                    f"checker source ({sorted(CHECKERS)}), not on source type "
                    f"{str(getattr(stype, 'value', stype))!r}"
                )
            continue
        derive_checker_table(table, stype)
        require_scan_interval(table)


def _validate_probe_type(config) -> None:  # REQ-982
    """Capability-gate probe_type. A table's probe_type must be supported by its source's capability
    class (probe_capabilities); ttl cadence forces none. Delegates to ``resolve_probe_type``, which
    raises on an unsupported type or a ttl+explicit-type mismatch — surfaced as a config error."""
    from provisa.core.change_signal import resolve  # noqa: PLC0415
    from provisa.events.probes import resolve_probe_type  # noqa: PLC0415

    sources_by_id = {s.id: s for s in config.sources}
    for table in config.tables:
        if getattr(table, "probe_type", None) is None:
            continue  # unset → resolved per class at wiring time; nothing to reject
        source = sources_by_id.get(table.source_id)
        source_signal = getattr(source, "change_signal", None) if source else None
        sig = resolve(getattr(table, "change_signal", None), source_signal)
        stype = getattr(source, "type", None) if source else None
        stype_val = getattr(stype, "value", stype)
        try:
            resolve_probe_type(
                table.probe_type,
                source_type=str(stype_val),
                change_signal=sig,
                has_watermark=getattr(table, "watermark_column", None) is not None,
            )
        except ValueError as exc:
            raise ValueError(f"Table {table.table_name!r}: {exc}") from exc


def _validate_freshness_commands(config) -> None:  # REQ-858
    """A table judged by a command names a registered one that declares the freshness contract, and
    a contract names a role that exists: refused at load by name, never asked to fail."""
    from provisa.core.change_signal import resolve  # noqa: PLC0415
    from provisa.core.freshness_contract import refusal  # noqa: PLC0415

    roles = {r.id for r in config.roles} | set(SYSTEM_ROLE_IDS)
    declared = [*config.functions, *config.webhooks]
    for command in declared:
        contract = command.freshness_contract
        if contract is not None and contract.role not in roles:
            raise ValueError(
                f"command {command.name!r}: its freshness contract names unknown role "
                f"{contract.role!r}"
            )
    commands = {c.name: {"freshness_contract": c.freshness_contract} for c in declared}
    signals = {s.id: s.change_signal for s in config.sources}
    for table in config.tables:
        refused = refusal(
            named=f"table {table.table_name!r}",
            probe_type=table.probe_type,
            freshness_command=table.freshness_command,
            is_view=table.view_sql is not None or table.view_metrics is not None,
            change_signal=resolve(table.change_signal, signals.get(table.source_id)),
            commands=commands,
        )
        if refused is not None:
            raise ValueError(refused)


def _validate_role_ttl(config) -> None:  # REQ-1907
    """Every role a table's role_ttl names must be a declared (or system) role — a TTL for a role
    that does not exist is an operator typo, never silently ignored."""
    known = {r.id for r in config.roles} | set(SYSTEM_ROLE_IDS)
    for table in config.tables:
        unknown = sorted(set(table.role_ttl) - known)
        if unknown:
            raise ValueError(
                f"table {table.table_name!r}: role_ttl names unknown role(s) {unknown}"
            )


def _validate_triggers(config) -> None:  # REQ-2054
    """Each trigger is on a registered table, runs a registered command that takes only what it
    gives, as a role that exists: refused at load by name, never fired to fail."""
    from provisa.core.models import trigger_refusal

    commands = {f.name: [a.name for a in f.arguments] for f in config.functions}
    tables = {f"{t.source_id}.{t.schema_name}.{t.table_name}" for t in config.tables}
    roles = {r.id for r in config.roles} | set(SYSTEM_ROLE_IDS)
    agents = {a.name for a in config.agents}  # REQ-2471
    for trigger in config.scheduled_triggers:
        refused = trigger_refusal(
            trigger, commands=commands, tables=tables, roles=roles, agents=agents
        )
        if refused is not None:
            raise ValueError(refused)


def _validate_destinations(config) -> None:  # REQ-2006
    """A configuration a held org's admin applies names public destinations only for its webhooks
    and the URLs its scheduled triggers call, refused by name as a save of either is (REQ-2006,
    amended 2026-11-16); each is checked again at each call. Any other org's reaches what it
    names. A demo's own configuration, which builds its template and the orgs seeded with it, is
    the operator's (``sandbox_egress``) and is not judged here."""
    from provisa.security import sandbox_egress

    for webhook in config.webhooks:
        sandbox_egress.require_endpoint_url_allowed(webhook.url)
    for trigger in config.scheduled_triggers:
        if trigger.url:
            sandbox_egress.require_endpoint_url_allowed(trigger.url)


def _validate_paging(config) -> None:  # REQ-318
    """A table's paging must suit what reads the table, and a connection table's max_rows may only
    lower the operator's graphql_remote.max_rows -- refused at load as it is at save."""
    from provisa.core.org_settings import graphql_remote_max_rows
    from provisa.core.paging import CONNECTION, ENDPOINT, check_paging, paging_kind

    kinds = {s.id: s.type.value for s in config.sources}
    ceiling_rows = graphql_remote_max_rows(config.graphql_remote.max_rows)  # REQ-1327
    for table in config.tables:
        if table.pagination is None:
            continue
        if table.source_id not in kinds:
            # A table of a source registered in the control plane only (createSource): what reads
            # it is known from that row, where the table is registered (_upsert_tables). The
            # operator's ceiling holds for it here all the same.
            check_paging(
                table.pagination,
                table=table.table_name,
                kind=CONNECTION if table.pagination.max_rows is not None else ENDPOINT,
                ceiling_rows=ceiling_rows,
            )
            continue
        check_paging(
            table.pagination,
            table=table.table_name,
            kind=paging_kind(kinds[table.source_id]),
            ceiling_rows=ceiling_rows,
        )


async def _check_change_feeds(config) -> list[str]:  # REQ-1861
    """A MongoDB table that follows its source's change feed needs a server that serves change
    streams: a standalone one is refused by name and the load fails. A server that cannot be
    reached is that source's ordinary unreachable failure, reported with the sources whose engine
    registration failed (the ids returned), never a pass."""
    from provisa.mongodb.change_feed import (
        FEED_REFUSALS,
        follows_change_feed,
        require_change_feed,
    )

    by_id = {s.id: s for s in config.sources}
    following = {
        t.source_id
        for t in config.tables
        if t.source_id in by_id
        and follows_change_feed(
            by_id[t.source_id].type.value, t.change_signal, by_id[t.source_id].change_signal
        )
    }
    unreachable: list[str] = []
    for source_id in sorted(following):
        try:
            await require_change_feed(by_id[source_id])
        except FEED_REFUSALS:
            raise
        except Exception:
            log.exception("source %r: its change-stream support could not be checked", source_id)
            unreachable.append(source_id)
    return unreachable


def _validate_replicate(config) -> None:  # REQ-826
    """A table's RESOLVED settings (its own, else its source's) may not pair load_protected with
    replicate -1 (never): a load-protected table is never read live. The models refuse the pair
    on one object; this judges a table against the source it inherits from."""
    from provisa.core.replicate import contradiction, resolved_load_protected, resolved_replicate

    sources_by_id = {s.id: s for s in config.sources}
    for table in config.tables:
        source = sources_by_id.get(table.source_id)
        if source is None:
            continue  # registered outside this file: judged at save (the admin mutations)
        refused = contradiction(
            resolved_replicate(source, table), resolved_load_protected(source, table)
        )
        if refused is not None:
            raise ValueError(f"table {table.table_name!r} (source {source.id!r}): {refused}")


def _validate_landing_ttl(config) -> None:  # REQ-1907
    """A table config says is replicated (materialize, row_materialize, or a resolved
    replicate 0 / N > 0 / load_protected) with change_signal ttl / ttl_probe (table's own, else its
    source's) needs a cache_ttl on the table or its source: it is that signal's refresh clock
    (REQ-930), and the global response-cache default_ttl is never a landing clock (REQ-1907,
    amended 2026-09-30). A table that lands only because the engine cannot reach its source is
    judged on the read path (role_ttl.require_landing_ttl)."""
    from provisa.core.source_registry import is_live_only
    from provisa.core.replicate import resolved_freshness_gate
    from provisa.federation.role_ttl import lands_from_config, missing_landing_ttl

    sources_by_id = {s.id: s for s in config.sources}
    for source in config.sources:
        stype = str(getattr(source.type, "value", source.type))
        if is_live_only(stype) and source.replicate is not None:  # REQ-2000
            raise ValueError(
                f"Source {source.id!r}: {stype} is live-only: its tables are read live, "
                "never replicated"
            )
    for table in config.tables:
        source = sources_by_id.get(table.source_id)
        if source is None:
            # A table whose source is registered outside this file (_upsert_single_table takes
            # src=None): its source's signal and cache_ttl are not known here; the read path
            # (role_ttl.require_landing_ttl) enforces the same rule against the registered source.
            continue
        stype = str(getattr(source.type, "value", source.type))
        if is_live_only(stype):  # REQ-2000: no replica, so no landing clock
            if table.replicate is not None or table.row_materialize:
                raise ValueError(
                    f"Table {table.table_name!r}: {stype} is live-only: its tables are read "
                    "live, never replicated"
                )
            continue
        if not lands_from_config(
            materialize=table.materialize,
            row_materialize=table.row_materialize,
            table_replicate=table.replicate,
            source_replicate=source.replicate,
            table_load_protected=table.load_protected,
            source_load_protected=source.load_protected,
        ):
            continue
        err = missing_landing_ttl(
            table.change_signal,
            source.change_signal,
            table.cache_ttl,
            source.cache_ttl,
            gated=resolved_freshness_gate(source, table),
        )
        if err is not None:
            raise ValueError(f"table {table.table_name!r} (source {source.id!r}): {err}")


def _validate_delta(config) -> None:  # REQ-874
    """A table with a delta reload must be replicated and must not also carry a probe change
    signal — the delta query IS the probe for a monotonic cursor, so the two are mutually
    exclusive per entry (Table's own validator covers the delta's own shape; this is the
    cross-table half that needs the source)."""
    from provisa.core.change_signal import resolve as _resolve_signal
    from provisa.core.replicate import resolved_replicate

    from provisa.federation.delta import delta_source_supported

    by_id = {s.id: s for s in config.sources}
    for table in config.tables:
        if getattr(table, "delta", None) is None:
            continue
        source = by_id.get(table.source_id)
        if source is None:
            continue
        # REQ-874: the delta apply path is a generated SQL delta on the source's native pool, so it
        # is defined only for SQL source types; a delta on any other type is refused by name (it
        # would otherwise silently whole-rebuild every time).
        if not delta_source_supported(source.type.value):
            raise ValueError(
                f"table {table.table_name!r}: delta replication is only available for SQL sources, "
                f"not {source.type.value!r}"
            )
        if resolved_replicate(source, table) == -1:
            raise ValueError(
                f"table {table.table_name!r}: delta reload needs the table replicated "
                "(replicate is -1/Never)"
            )
        signal = _resolve_signal(table.change_signal, source.change_signal)
        if signal in ("probe", "ttl_probe"):
            raise ValueError(
                f"table {table.table_name!r}: delta and a probe change_signal are mutually "
                f"exclusive — the delta query is the probe (change_signal is {signal!r})"
            )


async def _stored_glob_sources(conn: "Connection", config) -> dict[str, dict]:  # REQ-788
    """The stored sources, by id, of the config's tables whose source it does not declare: a
    config may add a table to a source registered before it."""
    declared = {s.id for s in config.sources}
    wanted = {t.source_id for t in config.tables} - declared
    return await source_repo.get_many(conn, sorted(wanted)) if wanted else {}


def _validate_file_globs(config, stored_sources: dict[str, dict]) -> None:  # REQ-788
    """A files table that declares ``file_glob`` is one logical table over the files the glob
    matches under its source's path: they must share a column set, else ``schema.file_columns_differ``
    by name. A glob that matches nothing is a configuration error. The source must be a files
    source (the only kind the glob read is defined for): one the config declares, else one of
    ``stored_sources`` (:func:`_stored_glob_sources`). One that declares none is a file of its
    source, reached through no link that leads out of it."""
    from provisa.core import org_files
    from provisa.core.secrets import resolve_secrets
    from provisa.file_source.files_glob import (
        columns_of_file,
        matched_files,
        require_table_inside,
        validate_glob_table,
    )

    sources_by_id = {s.id: (s.type.value, s.path, s) for s in config.sources}
    for row in stored_sources.values():
        sources_by_id[row["id"]] = (row["type"], row["path"], row)
    for table in config.tables:
        glob = getattr(table, "file_glob", None)
        if not glob:
            # A table that names no source is caught by the registration check.
            src_type, path, _ = sources_by_id.get(table.source_id, (None, None, None))
            if src_type == "files" and path:
                at = org_files.resolve_path(resolve_secrets(path))
                require_table_inside(at, table.table_name, None)
            continue
        if table.source_id not in sources_by_id:
            raise ValueError(
                f"table {table.table_name!r}: its source {table.source_id!r} is neither declared "
                "in this config nor registered, so its file_glob has no files to match"
            )
        src_type, path, source = sources_by_id[table.source_id]
        if src_type not in ("files", "csv", "parquet"):
            raise ValueError(
                f"table {table.table_name!r}: file_glob is defined only for a files source, "
                f"not {src_type!r}"
            )
        from provisa.file_source.cloud_drive import drive_storage_options

        options = drive_storage_options(source)  # REQ-2280: a onedrive:// or gdrive:// sign-in
        files = matched_files(org_files.resolve_path(resolve_secrets(path or "")), glob, options)
        validate_glob_table(
            glob, files, lambda path: columns_of_file(path, storage_options=options)
        )


#: REQ-1915: source types a table cannot be replicated row by row from, and why. An API source is
#: filtered by its own parameters (its parameter sets are its row-level reads); govdata is read live
#: on every request and never replicated; the remaining types have no connector or driver that
#: reaches them yet (REQ-1874), so nothing can read their rows at all.
def _table_fetches_by_keys(source: Any, table: Any) -> bool:  # REQ-1865, REQ-2100
    """Whether a remote GraphQL or gRPC ``table`` fetches its rows by its primary key: the fetch
    its spec, stored on the source when it was registered, names (graphql_remote.by_keys,
    grpc_remote.by_keys and an OpenAPI table's, openapi_endpoint.table_key_fetches: one layout,
    ``mapping["tables"][<table>]["by_keys"][<column>]``)."""
    from provisa.graphql_remote.by_keys import fetches_by_keys

    pk_columns = [c.name for c in table.columns if c.is_primary_key]
    return fetches_by_keys(source.mapping, table.table_name, pk_columns)


def _validate_row_materialize(config) -> None:  # REQ-1865
    """row_materialize needs a resolved cache_ttl (table's own OR inherited from its source) to
    drive each cached row's independent freshness clock (Table's own model_validator cannot see
    Source, so this half of the check lives here, the same place _upsert_single_table/
    _handle_neo4j_table already combine ``table.cache_ttl or source.cache_ttl``). Also enforces the
    query-API keyed-fetch registration requirement (design doc section 3d, revised): a
    query_template table's keyed fetch wraps the template itself with a filter on one of its OWN
    projected properties (``provisa/cypher/query_template_filter.py``) rather than requiring the
    author to hand-splice a ``$keys`` placeholder — so the check here is that the table's own
    declared PK column is actually among what the template projects, and that this source type has
    a keyed-fetch translation wired at all (today: neo4j only — sparql has no parser/AST to safely
    resolve a projected property against, confirmed absent). Both are registration-time
    ValueErrors, never a silent fallback to an undefined TTL or an unbounded per-lookup scan."""
    from provisa.core.source_registry import fetches_by_keys_per_table, row_materialize_refusal
    from provisa.cypher.query_template_filter import (
        ProjectionFilterError,
        resolve_projected_property,
    )

    sources_by_id = {s.id: s for s in config.sources}
    for table in config.tables:
        if not getattr(table, "row_materialize", False):
            continue
        source = sources_by_id.get(table.source_id)
        if source is not None:
            stype = source.type.value if hasattr(source.type, "value") else str(source.type)
            # REQ-1865, REQ-1915: the type's own declaration (core.source_registry), and for a
            # type whose fetch by keys is each table's own, this table's.
            refused = row_materialize_refusal(
                table.table_name,
                stype,
                table_fetches_by_keys=_table_fetches_by_keys(source, table)
                if fetches_by_keys_per_table(stype)
                else None,
            )
            if refused is not None:
                raise ValueError(refused)
        eff_ttl = (
            table.cache_ttl
            if table.cache_ttl is not None
            else (source.cache_ttl if source is not None else None)
        )
        if eff_ttl is None:
            raise ValueError(
                f"table {table.table_name!r}: row_materialize=True requires a resolved cache_ttl "
                f"(own or inherited from source {table.source_id!r}) to drive each cached row's "
                "freshness clock"
            )
        if table.query_template is not None:
            _raw_type = getattr(source, "type", None) if source is not None else None
            src_type = (
                _raw_type.value
                if _raw_type is not None and hasattr(_raw_type, "value")
                else _raw_type
            )
            if src_type != "neo4j":
                raise ValueError(
                    f"table {table.table_name!r}: row_materialize=True on a query_template table "
                    f"has no keyed-fetch translation for source type {src_type!r} (today: neo4j "
                    "only — sparql has no parser/AST to safely resolve a projected property or "
                    "splice a filter against)"
                )
            pk_columns = [c.name for c in table.columns if c.is_primary_key]
            if len(pk_columns) != 1:
                raise ValueError(
                    f"table {table.table_name!r}: row_materialize=True on a query_template table "
                    f"requires exactly one PK column for keyed fetch, got {pk_columns!r} "
                    "(composite-PK keyed fetch is not implemented)"
                )
            try:
                resolve_projected_property(table.query_template, pk_columns[0])
            except ProjectionFilterError as exc:
                raise ValueError(
                    f"table {table.table_name!r}: row_materialize=True requires its PK column "
                    f"{pk_columns[0]!r} to be among query_template's own projected elements: {exc}"
                ) from exc


async def _validate_existing_domains(conn: "Connection", default_domain: str) -> None:
    result = await conn.execute_core(
        select(
            registered_tables.c.source_id,
            registered_tables.c.schema_name,
            registered_tables.c.table_name,
            registered_tables.c.domain_id,
        ).where(
            registered_tables.c.domain_id != "",
            registered_tables.c.domain_id.not_in([default_domain, "meta", "ops", "ontology"]),
        )
    )
    rows = [dict(r._mapping) for r in result.fetchall()]
    if rows:
        offenders = ", ".join(
            f"{r['source_id']}.{r['schema_name']}.{r['table_name']}={r['domain_id']!r}"
            for r in rows
        )
        raise domain_policy.TablesOutsideDefaultDomain(
            f"naming.use_domains=false permits only domain {default_domain!r}; "
            f"re-register these sources: {offenders}"
        )


async def is_seeded(conn: "Connection") -> bool:  # REQ-1919
    """Whether a configuration has seeded this model store."""
    return (await conn.execute_core(select(model_seed.c.id))).fetchone() is not None


async def _mark_seeded(conn: "Connection") -> None:
    if not await is_seeded(conn):
        await conn.execute_core(insert(model_seed).values(id=1))


async def reset_model(conn: "Connection") -> None:  # REQ-1919
    """Remove the org's model — everything a configuration can declare, and everything an admin
    made — leaving what the deployment seeds into every store (the built-in sources and their
    tables, the system domains, the seeded roles and the people holding them). Within the
    caller's transaction. A sandbox template organisation (REQ-2006) is rebuilt from its demo's
    configuration by this followed by an apply (:func:`rebuild_from_config` with ``reset``), which
    drops the profile result relations of the tables it removes once it has committed
    (profiler.schema.drop_superseded_results): each is named by its table's id, and the apply
    registers the table again under another. A demo organisation's rebuild replaces only what its
    configuration declares. The test harness empties a store with it so a boot is its
    deployment's first start."""
    from sqlalchemy import delete

    from provisa.core.db import SEEDED_DOMAIN_IDS, SEEDED_ROLE_IDS, SEEDED_SOURCE_IDS
    from provisa.core.models import DERIVED_SOURCE_ID, DERIVED_TAG_IDS, SYSTEM_TAG_IDS
    from provisa.core.repositories.integrity import ObjectRef, discard
    from provisa.core.schema_org import (
        agents,
        calendars,
        column_rules,
        connectors,
        data_products,
        domains,
        glossary_term_refs,
        glossary_terms,
        kafka_sources,
        metrics,
        org_regions,
        relationships,
        rls_rules,
        roles,
        scheduled_triggers,
        sources,
        stores,
        synthetic_datasets,
        tag_assignments,
        tags,
        tracked_functions,
        tracked_webhooks,
    )

    async def _ids(statement: Any) -> list[Any]:
        return [r[0] for r in (await conn.execute_core(statement)).fetchall()]

    # REQ-1591: taken before the tables go — a term's domains are derived from its refs.
    refs_before = await glossary_repo.before_ref_removal(conn)
    # REQ-2281 (amended 2026-12-03): entities are declared in a configuration, and a steward's
    # exclusions are an admin's; they go first, ahead of the terms they name.
    from provisa.core.schema_org import (
        entities,
        entity_column_rules,
        entity_exclusions,
        entity_groundings,
        entity_held_decisions,
    )

    for entity_table in (
        entity_exclusions,
        entity_held_decisions,
        entity_column_rules,
        entity_groundings,
        entities,  # its aliases go with it (ON DELETE CASCADE)
    ):
        await conn.execute_core(delete(entity_table))

    seeded_sources = SEEDED_SOURCE_IDS - {DERIVED_SOURCE_ID}
    internal = select(registered_tables.c.id).where(
        registered_tables.c.source_id.in_(sorted(seeded_sources))
        | registered_tables.c.domain_id.in_(["meta", "ops", "ontology"])
    )
    internal_ids = set(await _ids(internal))
    model_tables = [
        t
        for t in await _ids(select(registered_tables.c.id).order_by(registered_tables.c.id.desc()))
        if t not in internal_ids
    ]

    def _off_internal(column: Any) -> Any:
        return column.is_(None) | column.not_in(sorted(internal_ids) or [-1])

    order: list[tuple[str, list[Any]]] = [
        ("synthetic_dataset", await _ids(select(synthetic_datasets.c.id))),
        # REQ-2278: a rule on a code-defined tag or a classification goes with no tag or role.
        ("column_rule", await _ids(select(column_rules.c.id))),
        (
            "tag_assignment",
            await _ids(
                select(tag_assignments.c.id).where(_off_internal(tag_assignments.c.table_id))
            ),
        ),
        (
            "row_filter",
            await _ids(
                select(rls_rules.c.id).where(
                    _off_internal(rls_rules.c.table_id),
                    rls_rules.c.domain_id.is_(None)
                    | rls_rules.c.domain_id.not_in(["meta", "ops", "ontology"]),
                )
            ),
        ),
        (
            "relationship",
            await _ids(
                select(relationships.c.id).where(
                    _off_internal(relationships.c.source_table_id),
                    _off_internal(relationships.c.target_table_id),
                )
            ),
        ),
        ("metric", await _ids(select(metrics.c.name).where(metrics.c.from_fact.is_(None)))),
        ("agent", await _ids(select(agents.c.name))),  # REQ-2465: it names domains and roles
        (
            "command",
            await _ids(
                select(tracked_functions.c.name).where(
                    tracked_functions.c.source_id.not_in(sorted(seeded_sources))
                )
            ),
        ),
        ("webhook", await _ids(select(tracked_webhooks.c.name))),
        ("table", model_tables),
        (
            "data_product",
            await _ids(
                select(data_products.c.id).where(
                    data_products.c.domain_id.not_in(["meta", "ops", "ontology"])
                )
            ),
        ),
        (
            "glossary_term",
            # A term holding no column ref is the config's or a curator's (a Concept or a Class);
            # a Property is derived from its columns and goes with its tables (REQ-2141).
            await _ids(
                select(glossary_terms.c.id).where(
                    glossary_terms.c.id.not_in(select(glossary_term_refs.c.term_id))
                )
            ),
        ),
        (
            "tag",
            await _ids(
                select(tags.c.id).where(tags.c.id.not_in([*SYSTEM_TAG_IDS, *DERIVED_TAG_IDS]))
            ),
        ),
        (
            "source",
            await _ids(select(sources.c.id).where(sources.c.id.not_in(sorted(SEEDED_SOURCE_IDS)))),
        ),
        # A calendar is removed by name, every version at once (integrity.discard).
        ("calendar", await _ids(select(calendars.c.name).distinct())),
    ]
    # REQ-2248 (ruling 2026-11-15): a template organisation's rebuild from its demo's
    # configuration, like emptying a store for a first start, is a built-in seed, so it DELETES
    # the model rather than retiring it; the apply that follows declares the same objects again.
    for kind, idents in order:
        for ident in idents:
            if kind == "table":
                await table_repo.discard(conn, ident)  # its endpoint goes with it
            elif kind == "source":
                await source_repo.discard(conn, ident)
            else:
                await discard(conn, ObjectRef(kind, ident))
    await conn.execute_core(delete(scheduled_triggers))
    await conn.execute_core(delete(kafka_sources))
    await conn.execute_core(delete(connectors))  # REQ-2221
    await conn.execute_core(delete(naming_rules))
    # Roles a child before its parents; the seeded ones and those who hold them stay.
    remaining = {
        r.id: list(r.parents or [])
        for r in (
            await conn.execute_core(
                select(roles.c.id, roles.c.parents).where(
                    roles.c.id.not_in(sorted(SEEDED_ROLE_IDS))
                )
            )
        ).fetchall()
    }
    while remaining:
        named = {p for ps in remaining.values() for p in ps}
        leaves = [r for r in remaining if r not in named]
        for role_id in leaves:
            await role_repo.discard(conn, role_id)
            del remaining[role_id]
    keep_domains = sorted(SEEDED_DOMAIN_IDS | set(domain_policy.kept_domain_ids()))
    for domain_id in await _ids(select(domains.c.id).where(domains.c.id.not_in(keep_domains))):
        await domain_repo.discard(conn, domain_id)
    for region_id in await _ids(select(org_regions.c.id)):
        await discard(conn, ObjectRef("region", region_id))
    for store_id in await _ids(select(stores.c.id)):
        await discard(conn, ObjectRef("store", store_id))
    await glossary_repo.sweep_refless_terms(conn, before=refs_before)


async def _unstamp_revived_terms(conn: "Connection", config: ProvisaConfig) -> None:  # REQ-2222
    """A reset drops every table, so a term derived from columns and named by another term's edge
    is kept meanwhile with its domains stamped on it (REQ-1591). The rebuilt tables give it its refs
    again, and its domains are derived from them: a stamp left behind would declare a term the
    configuration does not."""
    from sqlalchemy import delete

    from provisa.core.schema_org import glossary_term_domains, glossary_term_refs

    # REQ-1591: the declared terms by name within their domains; a same-named term elsewhere
    # is another term, and its stamp goes.
    declared = {await _declared_term_id(conn, term) for term in config.glossary_terms}
    await conn.execute_core(
        delete(glossary_term_domains).where(
            glossary_term_domains.c.term_id.in_(select(glossary_term_refs.c.term_id)),
            glossary_term_domains.c.term_id.not_in(sorted(declared)),
        )
    )


async def rebuild_from_config(  # REQ-1919: DEMO ORGANISATIONS ARE THEIR CONFIG
    config: ProvisaConfig,
    conn: "Connection",
    engine: Any = None,
    *,
    reset: bool = False,
    carried_runs: Path | None = None,
    carried_scans: Path | None = None,
) -> list[str]:
    """Rebuild a demo organisation's model from its configuration, in one transaction: replace
    what the configuration declares with the declaration, and keep what the model store holds
    that the configuration does not declare -- the objects an admin made (maintainer ruling
    2026-11-23). A declared object an admin edited is as the configuration says again, a declared
    table's columns included. Returns the source ids whose change feed could not be reached.

    ``reset``: a sandbox template organisation's rebuild (REQ-2006, api.demo_templates.
    rebuild_template) removes the whole model first (:func:`reset_model`), so every sandbox
    cloned from it starts exactly from its demo's bundle; an admin's objects go with it.

    ``carried_runs``: the profile runs its bundle carries (REQ-2052, provisa.profiler.carry),
    loaded in the same transaction under the ids the org gives their tables.

    ``carried_scans``: the scans for terms its bundle carries (REQ-2201,
    provisa.term_finding.carry), loaded in the same transaction, after the apply, each draft
    naming its glossary term by the id the org gives it."""
    # Its remote sources' tables are registered after the apply, which retries their
    # relationships (graphql_remote_router._upsert_relationships_to_semantic_layer).
    return await _apply(
        config,
        conn,
        engine,
        label="demo rebuilt from its configuration",
        defer_unregistered=True,
        replace=True,
        reset=reset,
        carried_runs=carried_runs,
        carried_scans=carried_scans,
        contract_right=_operators_own,
    )


def _operators_own(_name: str, _role: str, _what: "RunsAsRole" = "command", /) -> None:
    """REQ-858: the right asked of the deployment's own file, read at start-up or by a demo's
    rebuild: whoever writes it runs the deployment, and may have a command called, or a trigger
    run (REQ-1003), as any role."""


async def _apply(
    config: ProvisaConfig,
    conn: "Connection",
    engine: Any,
    *,
    label: str,
    defer_unregistered: bool,
    replace: bool = False,
    reset: bool = False,
    carried_runs: Path | None = None,
    carried_scans: Path | None = None,
    naming_by: str | None = None,
    contract_right: "ContractRight | None",
    connected: bool = False,
) -> list[str]:
    from provisa.core import model_change
    from provisa.core.org_settings import declared_naming_applied

    # Resolve domain policy before any registration so repos/compilers read one source of truth.
    domain_policy.configure(config.naming.use_domains, config.naming.default_domain)
    from provisa.core.model_row_rules import unnarrowed

    # REQ-1524: an apply is one model change, committed once its transaction has committed.
    # REQ-2188: a config load has no acting person, even when an admin's request starts it: what
    # it writes is the configuration's, and no role's U or D row rule holds it.
    # REQ-2267: the built-in sources' code is written before the transaction, which no fetch of
    # a spec or schema holds open.
    recorded = await _record_builtin_code(config)
    await _check_procedures(config, conn, connected=connected)
    async with model_change.scope(label):
        model_change.label(label)
        with unnarrowed():
            async with conn.transaction():
                # Serialize concurrent applies (parallel workers, test app lifespans) so they do
                # not deadlock on the same rows. A no-op on single-writer backends (SQLite).
                await conn.advisory_xact_lock(7261748190)
                if reset:
                    await reset_model(conn)
                naming = (
                    nullcontext()
                    if naming_by is None
                    else declared_naming_applied(conn, config, applied_by=naming_by)
                )
                async with naming:
                    failed = await _apply_in_txn(
                        config,
                        conn,
                        engine,
                        defer_unregistered=defer_unregistered,
                        replace=replace,
                        recorded=recorded,
                        contract_right=contract_right,
                    )
                if carried_runs is not None:
                    from provisa.profiler.carry import load_runs  # noqa: PLC0415

                    await load_runs(conn, carried_runs)
                if carried_scans is not None:
                    from provisa.term_finding.carry import load_scans  # noqa: PLC0415

                    await load_scans(conn, carried_scans)
                if reset:
                    await _unstamp_revived_terms(conn, config)
                await _mark_seeded(conn)
    if reset:
        # After the commit, in transactions of their own: the backlog of a template's rebuilds,
        # held in the rebuild's one transaction, ran out the lock table.
        from provisa.profiler.schema import drop_superseded_results

        await drop_superseded_results(conn)
    return failed


async def apply_config(  # REQ-1919, REQ-164
    config: ProvisaConfig,
    conn: "Connection",
    engine: Any = None,
    *,
    naming_by: str | None = None,
    contract_right: "ContractRight | None" = None,
) -> list[str]:
    """Apply a configuration as an explicit one-time seed: add and update, through the model
    store (its guards and versions), everything the configuration declares, and remove nothing.
    What it does not mention stays as it is. An admin's act; boot never calls it.

    ``engine`` decides only the names tables are registered under. ``naming_by`` is the person
    applying it to their org: the naming keys it declares are written into the org's settings, in
    the same transaction, and it is registered under the domain mode the org then has
    (``org_settings.declared_naming_applied``); None writes the model alone, under the file's mode.
    ``contract_right`` is that person's, asked for every freshness contract, and every trigger that
    runs as a role, the store did not hold.
    Returns the source ids whose change feed could not be reached.
    """
    _validate_destinations(config)
    # Nothing registers a table after an admin's apply: every relationship registers now.
    return await _apply(
        config,
        conn,
        engine,
        label="configuration applied",
        defer_unregistered=False,
        naming_by=naming_by,
        contract_right=contract_right,
        connected=True,
    )


@dataclass(frozen=True)
class DryRun:  # REQ-2222
    """What an apply would have done: :func:`~provisa.core.store_config.model_changes`' report,
    and the sources whose change feed could not be reached."""

    changes: dict[str, Any]
    unreachable_change_feeds: list[str]


class _RollBack(Exception):
    """Leaves the dry run's transaction, which is what rolls it back, carrying its report."""

    def __init__(self, report: DryRun) -> None:
        super().__init__("dry run rolled back")
        self.report = report


async def dry_run_config(  # REQ-2222
    config: ProvisaConfig,
    conn: "Connection",
    engine: Any,
    check_build: Callable[["Connection"], Awaitable[None]],
    *,
    contract_right: "ContractRight | None" = None,
) -> DryRun:
    """:func:`apply_config`, in a transaction that is rolled back. Every statement runs as an
    apply's would, against the store as it is, under the apply's lock; ``check_build`` then judges
    the result on the same connection, the only one that can see it. What it would change is read
    from the store before the rollback, so it is what happened, not a prediction.

    It leaves no trace outside the transaction: the domain policy an apply sets for the org is the
    dry run's alone (:func:`domain_policy.trial`), and the writes open no model commit
    (``committed_by_caller``), so nothing is projected and no save is in flight. A refusal raises
    as it does from an apply, and rolls back the same way."""
    from provisa.core import model_change
    from provisa.core.model_row_rules import unnarrowed
    from provisa.core.org_settings import declared_naming_applied
    from provisa.core.store_config import model_changes, store_model

    _validate_destinations(config)
    await _check_procedures(config, conn, connected=True)
    async with model_change.committed_by_caller():
        with domain_policy.trial(), unnarrowed():
            try:
                async with conn.transaction():
                    await conn.advisory_xact_lock(7261748190)
                    before = await store_model(conn)
                    domain_policy.configure(config.naming.use_domains, config.naming.default_domain)
                    # A dry run writes no code (it leaves no trace outside its transaction):
                    # each built-in source is stored as declared.
                    async with declared_naming_applied(conn, config, applied_by="dry run"):
                        failed = await _apply_in_txn(
                            config,
                            conn,
                            engine,
                            defer_unregistered=False,
                            recorded={},
                            contract_right=contract_right,
                        )
                        await check_build(conn)
                    raise _RollBack(DryRun(model_changes(before, await store_model(conn)), failed))
            except _RollBack as rolled_back:
                return rolled_back.report
    raise AssertionError("the transaction is left only by the rollback or a refusal")


async def seed_config(  # REQ-1919
    config: ProvisaConfig, conn: "Connection", engine: Any = None
) -> bool:
    """Seed the model store from the deployment's configuration file at its first start: when
    no configuration has seeded the store, apply ``config`` (:func:`apply_config`) and return
    True. A store that has been seeded is never written: a restart, redeploy or reload never
    reapplies the file, and nothing an admin changed is overwritten by it. Returns False then."""
    async with conn.transaction():
        await conn.advisory_xact_lock(7261748190)
        if await is_seeded(conn):
            return False
    # The boot registers its remote sources' tables after the seed and retries the relationships
    # naming them (api.app, after _load_grpc_remote_sources_from_db).
    await _apply(
        config,
        conn,
        engine,
        label="configuration seed",
        defer_unregistered=True,
        contract_right=_operators_own,
    )
    return True


async def store_raw(raw: dict, conn: "Connection") -> dict:  # REQ-1919
    """The file's settings (``raw``, as written) with every model section taken from the model
    store: the raw configuration every reader of a model section reads, never the file's.

    REQ-1921: uses :func:`~provisa.core.store_config.runtime_model` so withdrawn sources and
    their tables are never in the config the process runs."""
    from provisa.core.store_config import runtime_model, with_store_model

    return with_store_model(raw, await runtime_model(conn), stored=True)


def parse_store_raw(raw: dict) -> ProvisaConfig:  # REQ-1919
    """The configuration the process runs, parsed from :func:`store_raw`'s dict."""
    config = parse_config_dict(raw, stored=True)
    _expand_view_metrics(config)
    return config


async def store_config(raw: dict, conn: "Connection") -> ProvisaConfig:  # REQ-1919
    """The configuration the process runs: the file's settings (``raw``, as written) with every
    model section taken from the model store. After the seed the store alone owns the model, so
    nothing here is read from the file's model sections."""
    return parse_store_raw(await store_raw(raw, conn))


async def attach_store_sources(  # REQ-1919, REQ-1266, REQ-1448, REQ-1914
    config: ProvisaConfig,
    engine: Any,
    catalog_names: dict[str, str] | None = None,
    *,
    made_at: int,
) -> list[str]:
    """(Re)issue the engine catalog of every source the store holds and prime the engine's
    statistics. ``config`` is :func:`store_config`'s, read after the ``model`` stamp ``made_at``.
    Runs at every launch, wake and org build: an engine's catalogs do not outlive it. Returns the
    ids whose catalog failed."""
    failed = register_sources(engine, list(config.sources), catalog_names, made_at=made_at)
    await _analyze_sources(engine, config, catalog_names)
    return failed
