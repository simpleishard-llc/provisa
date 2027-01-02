# Copyright (c) 2026 Kenneth Stott
# Canary: 4ff6e483-58a2-42af-8911-d1f25c28973d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A table's settings that have mutations of their own -- its naming convention, role TTLs,
replicate, write grants, Cache TTL, paging, region, load protection and row rules --
checked and set the one way, whether a mutation of their own
saves one of them or registerTable / updateTable carries them with the table (REQ-2109, settled:
one save applies everything in one control-plane transaction, and a refusal of any one leaves
nothing saved)."""

# Requirements: REQ-2109, REQ-1907, REQ-826, REQ-2074, REQ-1676, REQ-1921, REQ-318, REQ-1141
# Requirements: REQ-1934, REQ-2081, REQ-2031, REQ-1443

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

import strawberry
from sqlalchemy import select

from provisa.api.admin.types import MutationResult
from provisa.core.schema_org import registered_tables, roles, sources

if TYPE_CHECKING:
    from provisa.core.table_log import TableLog
    from provisa.api.admin.types import (
        RLSRuleInput,
        RoleTtlInput,
        RootFieldsInput,
        TableInput,
        WriteGrantInput,
    )
    from provisa.compiler.names_table import NamesTable
    from provisa.compiler.naming import LabelClash
    from provisa.compiler.rls_validate import RuleNaming
    from provisa.core.database import Connection
    from provisa.core.models import Table, WriteGrant
    from provisa.core.repositories.rls import RuleRightTaken


class TableSaveRefused(Exception):
    """A check inside a table save's transaction refused it: the transaction rolls back, and the
    save answers with ``result``."""

    def __init__(self, result: MutationResult) -> None:
        super().__init__(result.message)
        self.result = result


def carried(value: Any) -> bool:
    """Whether a TableInput setting is carried: left out (UNSET), it is not."""
    return value is not strawberry.UNSET


def invalid_replicate(replicate: int | None) -> MutationResult | None:  # REQ-826
    """The refusal for a ``replicate`` value that is not one the setting has, else None."""
    from provisa.core.replicate import check_replicate

    try:
        check_replicate(replicate)
    except ValueError as exc:
        return MutationResult(
            success=False,
            message=str(exc),
            code="schema.replicate_invalid",
            params={"value": str(replicate)},
        )
    return None


async def role_ttl_refusal(
    conn: "Connection", role_ttl: "list[RoleTtlInput]"
) -> MutationResult | None:  # REQ-1907
    """Why a role -> TTL list cannot be saved: a role twice, a negative TTL, a role that does not
    exist. None when it can; any violation refuses the whole list."""
    seen: set[str] = set()
    for entry in role_ttl:
        if entry.role in seen:
            return MutationResult(
                success=False,
                message=f"Role {entry.role!r} appears more than once",
                code="schema.role_ttl_duplicate_role",
                params={"role": entry.role},
            )
        seen.add(entry.role)
        if entry.ttl < 0:
            return MutationResult(
                success=False,
                message=f"TTL for role {entry.role!r} must be >= 0, got {entry.ttl}",
                code="schema.role_ttl_negative",
                params={"role": entry.role, "ttl": entry.ttl},
            )
    known = {
        r[0]
        for r in (
            await conn.execute_core(select(roles.c.id).where(roles.c.id.in_(seen)))
        ).fetchall()
    }
    for entry in role_ttl:
        if entry.role not in known:
            return MutationResult(
                success=False,
                message=f"Role {entry.role!r} does not exist",
                code="schema.role_ttl_unknown_role",
                params={"role": entry.role},
            )
    return None


def write_grant_names(grant: Any) -> set[str]:
    """Every column a write grant names: its columns, its presets' and its rows' and check's."""
    import sqlglot
    from sqlglot import exp

    names = set(grant.columns) | {p.column for p in grant.presets}
    for predicate in (grant.rows, grant.check):
        if predicate:
            names |= {c.name for c in sqlglot.parse_one(predicate).find_all(exp.Column)}
    return names


def write_grant_invalid(reason: str) -> MutationResult:  # REQ-2074
    return MutationResult(
        success=False,
        message=reason,
        code="schema.write_grant_invalid",
        params={"reason": reason},
    )


async def write_grant_roles_refusal(
    conn: "Connection", grants: "list[WriteGrantInput]"
) -> MutationResult | None:  # REQ-2074
    """The refusal naming a grant's role that does not exist, else None."""
    from provisa.core.repositories import role as role_repo

    for role_id in sorted({g.role for g in grants}):
        if await role_repo.get(conn, role_id) is None:
            return MutationResult(
                success=False,
                message=f"Role {role_id!r} not found",
                code="schema.role_not_found",
                params={"role": role_id},
            )
    return None


def write_grant_models(grants: "list[WriteGrantInput]") -> "list[WriteGrant]":  # REQ-2074
    """The grants as the model holds them; raises pydantic's ValidationError for one that does
    not fit a grant."""
    from provisa.core.models import WriteGrant

    return [
        WriteGrant.model_validate(
            {
                "role": g.role,
                "operation": g.operation,
                "columns": list(g.columns),
                "rows": g.rows,
                "check": g.check,
                "why": g.why,  # REQ-2094
                "presets": [{k: v for k, v in vars(p).items() if v is not None} for p in g.presets],
            }
        )
        for g in grants
    ]


async def rule_naming(conn: "Connection") -> "RuleNaming":  # REQ-1366
    """How the serving org names its tables' fields at run time: this generation's build inputs
    (``state.role_build_inputs``) over the sources in service, so a row rule saved now names a
    table by exactly the field names its queries do."""
    from provisa.api.app import state  # noqa: PLC0415
    from provisa.api.model_reload import registered_source_rows
    from provisa.compiler.rls_validate import RuleNaming
    from provisa.pgwire.call_rights import model_calls_refused

    return RuleNaming.of(
        state.role_build_inputs,
        await registered_source_rows(conn),
        lambda rule, types: model_calls_refused(rule, types, state),
    )


def write_grant_predicates_refusal(
    table_id: int, grants: "list[WriteGrant]", registry: list[dict], naming: "RuleNaming"
) -> MutationResult | None:  # REQ-1676
    """Why a grant's rows or check does not resolve against the table as a row filter must, else
    None. ``registry`` is every registered table, the table itself among them, named as the
    serving org names them (``naming``, :func:`rule_naming`)."""
    from provisa.compiler.rls_validate import validate_rls_predicate

    from provisa.api.app import state  # noqa: PLC0415

    target = [t for t in registry if t["id"] == table_id]
    for grant in grants:
        for stated in (grant.rows, grant.check):
            if stated is None:
                continue
            # REQ-1366: the org's catalogs, as the query path names its tables by.
            problem = validate_rls_predicate(
                stated, target, registry, state.source_catalogs, naming=naming
            )
            if problem is not None:
                return write_grant_invalid(f"{grant.operation} grant for {grant.role!r}: {problem}")
    return None


async def save_naming(conn: "Connection", table_id: int, convention: str | None) -> int:
    """Set a table's GraphQL naming convention (None: inherit), stored as its preset. Returns
    the rows it changed."""
    from provisa.compiler.naming import stored_convention

    from provisa.core.repositories import table as table_repo

    return await table_repo.update_values(
        conn, table_id, {"gql_naming_convention": stored_convention(convention)}
    )


def naming_refusal(convention: str | None) -> MutationResult | None:
    """The refusal for a naming convention that is not one of the presets (None inherits)."""
    from provisa.compiler.naming import PRESET_CONVENTIONS, VALID_CONVENTIONS, normalize_convention

    if convention is None or normalize_convention(convention) in PRESET_CONVENTIONS:
        return None
    return MutationResult(
        success=False,
        message=(
            f"unknown naming convention {convention!r}; expected one of {sorted(VALID_CONVENTIONS)}"
        ),
        code="schema.naming_convention_invalid",
        params={"convention": convention},
    )


#: A GraphQL name (the spec's Name); one starting with ``__`` is reserved for introspection.
_GRAPHQL_NAME = re.compile(r"[_A-Za-z][_0-9A-Za-z]*")
#: REQ-627: the names-table surface each custom root field is served on.
_ROOT_FIELD_SURFACE = {"select_by_pk": "graphql_by_pk", "select_aggregate": "graphql_aggregate"}


def root_fields_of(inp: "RootFieldsInput") -> dict[str, str]:  # REQ-194, REQ-627
    """The custom root fields ``inp`` sets, by Hasura's custom_root_fields key; null = none."""
    given = {"select_by_pk": inp.select_by_pk, "select_aggregate": inp.select_aggregate}
    return {kind: name for kind, name in given.items() if name is not None}


def root_fields_refusal(  # REQ-194, REQ-627
    root_fields: dict[str, str], table_id: int | None, names: "NamesTable | None"
) -> MutationResult | None:
    """The refusal of custom root fields that are not GraphQL names, that name one field twice,
    or that another table's root field (or another of this table's) is served under, naming it.
    ``table_id``: the table saved, None while it is registered; ``names``: the names table of the
    model version built, None before the first build, when no root field is served yet."""
    for kind, name in root_fields.items():
        if not _GRAPHQL_NAME.fullmatch(name) or name.startswith("__"):
            return MutationResult(
                success=False,
                message=(
                    f"{kind} {name!r} is not a GraphQL name: a letter or _, then letters, digits "
                    f"or _, not starting with __"
                ),
                code="schema.root_field_invalid",
                params={"field": kind, "name": name},
            )
    if len(set(root_fields.values())) < len(root_fields):
        name = next(iter(root_fields.values()))
        return MutationResult(
            success=False,
            message=f"select_by_pk and select_aggregate are both {name!r}; give each its own name",
            code="schema.root_field_taken",
            params={"name": name, "table": "select_by_pk"},
        )
    if names is None:
        return None
    for kind, name in root_fields.items():
        for held in names.root_field_holders(name):
            if held.table_id == table_id and held.surface == _ROOT_FIELD_SURFACE[kind]:
                continue  # its own name, kept
            return MutationResult(
                success=False,
                message=f"{kind} {name!r} is the GraphQL root field of {held.label}; choose another",
                code="schema.root_field_taken",
                params={"name": name, "table": held.label},
            )
    return None


def label_clash_result(clash: "LabelClash") -> MutationResult:  # REQ-572
    """The refusal of a table or domain whose Cypher label the other already has, naming both."""
    return MutationResult(
        success=False,
        message=str(clash),
        code="schema.label_is_a_domain",
        params={"label": clash.label, "domain": clash.domain_id, "table": clash.table},
    )


def null_refused(name: str) -> MutationResult:
    return MutationResult(
        success=False,
        message=f"{name} cannot be null: leave it out to keep what the table has",
        code="schema.table_setting_null",
        params={"setting": name},
    )


async def _table_log(
    conn: "Connection", given: "dict[str, Any] | None", model: "Table"
) -> "TableLog | None":  # REQ-2451
    """The log ``given`` says the table holds, checked against its columns and the registered
    sources; None takes it away. Raises TableSaveRefused for one it cannot hold."""
    from pydantic import ValidationError

    from provisa.core.repositories import source as source_repo
    from provisa.core.table_log import TableLog, problem

    def refused(reason: str) -> TableSaveRefused:
        return TableSaveRefused(
            MutationResult(
                success=False,
                message=f"Table {model.table_name!r}: {reason}",
                code="schema.table_log_invalid",
                params={"table": model.table_name, "reason": reason},
            )
        )

    if given is None:
        return None
    try:
        log = TableLog.model_validate(given)
    except ValidationError as exc:
        raise refused("; ".join(str(e["msg"]) for e in exc.errors())) from exc
    why = problem(log, [c.name for c in model.columns])
    if why is not None:
        raise refused(why)
    if log.describes is not None and await source_repo.get(conn, log.describes) is None:
        raise refused(f"no source {log.describes} is registered for the log to describe")
    return log


async def with_carried_settings(
    info: Any, conn: "Connection", inp: "TableInput", model: "Table"
) -> "Table":
    """``model`` with the settings ``inp`` carries set on it, each checked as its own mutation
    checks it; raises TableSaveRefused for one that cannot be saved. Write grants are checked
    here against the table's columns; their predicates are judged once the table is stored
    (write_grant_predicates_refusal), since a predicate may read the table itself."""
    from pydantic import ValidationError

    from provisa.api.admin.capabilities import require_capability, require_right_in_domains
    from provisa.core.models import Column, Table

    updates: dict[str, Any] = {}
    if carried(inp.role_ttl):
        if inp.role_ttl is None:
            raise TableSaveRefused(null_refused("roleTtl"))
        refusal = await role_ttl_refusal(conn, inp.role_ttl)
        if refusal is not None:
            raise TableSaveRefused(refusal)
        updates["role_ttl"] = {e.role: e.ttl for e in inp.role_ttl}
    if carried(inp.root_fields):
        if inp.root_fields is None:
            raise TableSaveRefused(null_refused("rootFields"))
        from provisa.api.admin._hiding_guard import stored_table
        from provisa.api.app import state

        root_fields = root_fields_of(inp.root_fields)
        stored = await stored_table(conn, model)
        refusal = root_fields_refusal(
            root_fields, None if stored is None else stored["id"], state.names_table
        )
        if refusal is not None:
            raise TableSaveRefused(refusal)
        updates["root_fields"] = root_fields
    if carried(inp.log):
        updates["log"] = await _table_log(conn, inp.log, model)  # REQ-2451
    if carried(inp.approval_hook):
        if inp.approval_hook is None:
            raise TableSaveRefused(null_refused("approvalHook"))
        updates["approval_hook"] = inp.approval_hook  # REQ-204
    if carried(inp.mdm_mapping):
        if inp.mdm_mapping is None:
            raise TableSaveRefused(null_refused("mdmMapping"))
        updates["mdm_mapping"] = inp.mdm_mapping  # REQ-2281
    if carried(inp.replicate):
        refusal = invalid_replicate(inp.replicate)
        if refusal is not None:
            raise TableSaveRefused(refusal)
        updates["replicate"] = inp.replicate
    if carried(inp.gql_naming_convention):
        refusal = naming_refusal(inp.gql_naming_convention)
        if refusal is not None:
            raise TableSaveRefused(refusal)
        from provisa.compiler.naming import stored_convention

        updates["gql_naming_convention"] = stored_convention(inp.gql_naming_convention)
    if carried(inp.write_grants):
        if inp.write_grants is None:
            raise TableSaveRefused(null_refused("writeGrants"))
        # REQ-2074: who may write which rows is governance, gated as a row filter is.
        require_capability(info, "masking_config")
        require_right_in_domains(info, "masking_config", {model.domain_id})
        refusal = await write_grant_roles_refusal(conn, inp.write_grants)
        if refusal is not None:
            raise TableSaveRefused(refusal)
        try:
            updates["write_grants"] = write_grant_models(inp.write_grants)
        except ValidationError as refused:
            raise TableSaveRefused(
                write_grant_invalid("; ".join(e["msg"] for e in refused.errors()))
            ) from refused
    if carried(inp.cache_ttl):
        updates["cache_ttl"] = cache_ttl_checked(model, inp.cache_ttl)
    if carried(inp.row_materialize):
        if inp.row_materialize is None:
            raise TableSaveRefused(null_refused("rowMaterialize"))
        updates["row_materialize"] = inp.row_materialize
    staged = model.model_copy(update=updates)
    if "row_materialize" in updates and (problem := staged.row_materialize_problem()) is not None:
        raise TableSaveRefused(MutationResult(success=False, message=problem))
    if (refusal := await landing_time_refusal(conn, staged)) is not None:
        raise TableSaveRefused(refusal)
    if "write_grants" in updates:
        try:
            # The table's own rules for its grants: one per role and operation, its columns --
            # judged on the grants and columns alone, as setTableWriteGrants judges them.
            Table(
                source_id=staged.source_id,
                domain_id=staged.domain_id,
                schema_name=staged.schema_name,
                table_name=staged.table_name,
                columns=[Column(name=c.name, visible_to=[]) for c in staged.columns],
                write_grants=list(staged.write_grants),
            )
        except ValidationError as refused:
            raise TableSaveRefused(
                write_grant_invalid("; ".join(e["msg"] for e in refused.errors()))
            ) from refused
    return staged


async def keep_uncarried(conn: "Connection", inp: "TableInput", model: "Table") -> "Table":
    """``model`` about to be stored: the settings no form has a control for, and those ``inp``
    leaves out, as the stored table has them (REQ-1919); those ``inp`` carries as ``model`` has
    them (:func:`with_carried_settings`)."""
    from provisa.core.repositories import table as table_repo

    kept = await table_repo.keep_unedited(conn, model)
    return kept.model_copy(
        update={
            name: getattr(model, name)
            # REQ-2074, REQ-627, REQ-204, REQ-2281, REQ-2451
            for name in ("write_grants", "root_fields", "approval_hook", "mdm_mapping", "log")
            if carried(getattr(inp, name))
        }
    )


async def landing_time_refusal(conn: "Connection", model: "Table") -> MutationResult | None:
    """REQ-813: a landing-time column is declared only where Provisa's listener lands the topic,
    the one place it is filled; a table its store lands through its own pipeline is refused."""
    from provisa.events.push_wiring import landing_time_column_of
    from provisa.events.push_wiring import landing_time_refusal as refusal_of

    column = landing_time_column_of(model)
    if column is None:
        return None
    from provisa.api.app import state
    from provisa.federation.registry_view import registered_sources

    [source] = [s for s in await registered_sources(state, conn) if s.id == model.source_id]
    message = refusal_of(getattr(state, "federation_engine", None), source, model)
    if message is None:
        return None
    return MutationResult(
        success=False,
        message=message,
        code="schema.landing_time_pipeline",
        params={"table": model.table_name, "column": column},
    )


async def save_carried_after_store(
    conn: "Connection", inp: "TableInput", model: "Table", table_id: int
) -> None:
    """What of the carried settings is written beside the stored row, in the same transaction:
    the naming convention (the row's upsert leaves it as stored), and the check of the write
    grants' predicates against the table as stored. Raises TableSaveRefused."""
    from provisa.core.repositories import table as table_repo

    if carried(inp.gql_naming_convention):
        await save_naming(conn, table_id, inp.gql_naming_convention)
    if carried(inp.write_grants) and any(
        g.rows is not None or g.check is not None for g in model.write_grants
    ):
        refusal = write_grant_predicates_refusal(
            table_id,
            list(model.write_grants),
            await table_repo.list_all(conn),
            await rule_naming(conn),
        )
        if refusal is not None:
            raise TableSaveRefused(refusal)


def cache_ttl_checked(model: "Table", cache_ttl: int | None) -> int | None:
    """``cache_ttl`` once it is one a table may have (REQ-2031), and, on a checker's table, the
    interval it scans on (REQ-1443). Raises TableSaveRefused."""
    from types import SimpleNamespace

    from provisa.api.app import state
    from provisa.core.cache_ttl import cache_ttl_refusal
    from provisa.dq.registration import is_checker_source_type, require_scan_interval

    problem = cache_ttl_refusal(cache_ttl)
    if problem is not None:
        raise TableSaveRefused(
            MutationResult(
                success=False,
                message=problem,
                code="schema.invalid_cache_ttl",
                params={"table": model.table_name},
            )
        )
    if is_checker_source_type((getattr(state, "source_types", None) or {}).get(model.source_id)):
        try:
            require_scan_interval(SimpleNamespace(table_name=model.table_name, cache_ttl=cache_ttl))
        except ValueError as exc:
            raise TableSaveRefused(
                MutationResult(
                    success=False,
                    message=str(exc),
                    code="dq.scan_interval_required",
                    params={"table": model.table_name},
                )
            ) from exc
    return cache_ttl


async def load_protection_refusal(
    conn: "Connection", model: "Table"
) -> MutationResult | None:  # REQ-1141
    """Why a table declaring load protection cannot be saved: protected, as declared or as its
    source has it, with no refresh gate armed (off-peak window, Cache TTL, probing signal) on the
    table or its source. None when it can, or when the table declares none of it."""
    from provisa.api.admin.schema_mutation import _validate_load_protection

    if model.load_protected is None and not model.off_peak_window:
        return None
    src = (
        await conn.execute_core(
            select(
                sources.c.load_protected,
                sources.c.cache_ttl,
                sources.c.change_signal,
                sources.c.off_peak_window,
            ).where(sources.c.id == model.source_id)
        )
    ).fetchone()
    effective = (
        (src.load_protected if src else None)
        if model.load_protected is None
        else (model.load_protected)
    )
    return _validate_load_protection(
        effective,
        model.off_peak_window or (src.off_peak_window if src else None),
        model.cache_ttl if model.cache_ttl is not None else (src.cache_ttl if src else None),
        model.change_signal or (src.change_signal if src else None),
        f"table {model.table_name}",
    )


async def freshness_command_refusal(
    conn: "Connection", model: "Table", *, is_view: bool
) -> MutationResult | None:  # REQ-858
    """Why a table cannot be judged by the freshness command it names, or None: the command is not
    registered or does not declare the contract, or the table is one no command is asked about."""
    from provisa.core.change_signal import resolve
    from provisa.core.freshness_contract import refusal
    from provisa.core.schema_org import tracked_functions, tracked_webhooks

    if model.probe_type != "command" and model.freshness_command is None:
        return None
    commands: dict[str, dict] = {}
    for registry in (tracked_functions, tracked_webhooks):
        found = await conn.execute_core(
            select(registry.c.name, registry.c.freshness_contract).where(
                registry.c.name == model.freshness_command
            )
        )
        commands |= {r.name: {"freshness_contract": r.freshness_contract} for r in found.fetchall()}
    source = (
        await conn.execute_core(
            select(sources.c.change_signal).where(sources.c.id == model.source_id)
        )
    ).fetchone()
    refused = refusal(
        named=f"table {model.table_name!r}",
        probe_type=model.probe_type,
        freshness_command=model.freshness_command,
        is_view=is_view,
        change_signal=resolve(model.change_signal, source.change_signal if source else None),
        commands=commands,
    )
    if refused is None:
        return None
    return MutationResult(
        success=False,
        message=refused,
        code="schema.freshness_command_refused",
        params={"table": model.table_name, "reason": refused},
    )


async def save_carried_region(
    info: Any,
    conn: "Connection",
    inp: "TableInput",
    table_id: int,
    *,
    stored_region: str | None,
) -> None:
    """Move a stored table to the region an update carries, judged as setTableRegion judges it:
    the caller's residency grant and the platform's regions. Raises TableSaveRefused."""
    from provisa.api.admin.schema_mutation import _residency_refusal
    from provisa.core.repositories import region as region_repo

    if not carried(inp.region) or inp.region == stored_region:
        return
    from provisa.api.admin._function_table import derived_region_refusal

    stored = (
        await conn.execute_core(select(registered_tables).where(registered_tables.c.id == table_id))
    ).fetchone()
    if stored is not None:
        derived = await derived_region_refusal(conn, dict(stored._mapping))
        if derived is not None:  # REQ-1986: the derived table has its function's region
            function, why = derived
            raise TableSaveRefused(
                MutationResult(
                    success=False,
                    message=why,
                    code="schema.table_region_from_function",
                    params={"table": inp.table_name, "name": function},
                )
            )
    refusal = _residency_refusal(info, f"table {inp.table_name}", stored_region, inp.region)
    if refusal is not None:
        raise TableSaveRefused(refusal)
    try:
        await region_repo.set_table_region(conn, table_id, inp.region)
    except ValueError as refused:
        raise TableSaveRefused(
            MutationResult(
                success=False,
                message=str(refused),
                code="schema.region_refused",
                params={"table": table_id, "region": inp.region, "reason": str(refused)},
            )
        ) from refused


async def row_rule_refusal(
    conn: "Connection", role_id: str, description: str, rights: list[str] | None = None
) -> MutationResult | None:  # REQ-041, REQ-2081, REQ-2188
    """Why a row rule cannot bind: it names no role, gives no description, its rights are not
    some of R, U and D, or its role does not exist. None when it can."""
    from provisa.core.repositories import role as role_repo

    if not role_id:
        return MutationResult(
            success=False, message="RLS rule names no role", code="schema.rls_rule_no_role"
        )
    if not description.strip():
        return MutationResult(
            success=False,
            message="A row rule needs a description of what it is for",
            code="schema.rls_rule_description_missing",
        )
    held = ["R"] if rights is None else rights
    if not held or any(r not in ("R", "U", "D") for r in held):
        return MutationResult(
            success=False,
            message=f"A row rule's rights are some of R, U and D, not {held!r}",
            code="schema.rls_rule_invalid",
            params={"reason": f"rights {held!r}"},
        )
    if await role_repo.get(conn, role_id) is None:
        return MutationResult(
            success=False,
            message=f"Role {role_id!r} not found",
            code="schema.role_not_found",
            params={"role": role_id},
        )
    return None


def right_taken(refused: "RuleRightTaken") -> MutationResult:  # REQ-2188
    """A save refused for a right already in another of the role's rules on the target."""
    return MutationResult(
        success=False,
        message=str(refused),
        code="schema.rls_rule_right_taken",
        params={"role": refused.role_id, "right": refused.right, "rule": refused.rule_id},
    )


async def save_row_rules(info: Any, conn: "Connection", inp: "TableInput", model: "Table") -> None:
    """The row rules a save carries, upserted on the stored table as upsertRlsRule saves one:
    gated by masking_config in its domain, each predicate resolved against the table. Raises
    TableSaveRefused."""
    from provisa.api.admin.capabilities import require_capability, require_right_in_domains
    from provisa.compiler.rls_validate import validate_rls_predicate
    from provisa.core.models import RLSRule
    from provisa.core.repositories import rls as rls_repo
    from provisa.core.repositories import table as table_repo

    if not carried(inp.row_rules):
        return
    if inp.row_rules is None:
        raise TableSaveRefused(null_refused("rowRules"))
    if not inp.row_rules:
        return
    require_capability(info, "masking_config")
    require_right_in_domains(info, "masking_config", {model.domain_id})
    name = model.alias or model.table_name
    registry = await table_repo.list_all(conn)
    naming = await rule_naming(conn)
    targets = [t for t in registry if (t.get("alias") or t["table_name"]) == name]
    from provisa.api.app import state  # noqa: PLC0415

    rule: RLSRuleInput
    for rule in inp.row_rules:
        refusal = await row_rule_refusal(conn, rule.role_id, rule.description, rule.rights)
        if refusal is not None:
            raise TableSaveRefused(refusal)
        # REQ-1366: the org's catalogs, as the query path names its tables by.
        problem = validate_rls_predicate(
            rule.filter_expr, targets, registry, state.source_catalogs, naming=naming
        )
        if problem is not None:
            raise TableSaveRefused(
                MutationResult(
                    success=False,
                    message=problem,
                    code="schema.rls_rule_invalid",
                    params={"reason": problem},
                )
            )
        try:
            await rls_repo.upsert(
                conn,
                RLSRule(
                    table_id=name,
                    role_id=rule.role_id,
                    filter=rule.filter_expr,
                    description=rule.description,
                    why=rule.why,  # REQ-2094
                    rights=rule.rights,  # REQ-2188
                    id=rule.id,
                ),
                creating=rule.creating,
            )
        except rls_repo.RuleRightTaken as refused:
            raise TableSaveRefused(right_taken(refused)) from refused
        except ValueError as refused:
            raise TableSaveRefused(MutationResult(success=False, message=str(refused))) from refused


async def save_carried_paging(conn: "Connection", inp: "TableInput", table_id: int) -> None:
    """The paging an update carries, saved as updateTablePaging saves it (null clears it). Run
    last in the save: the endpoint this process serves the table from takes it too. Raises
    TableSaveRefused."""
    from provisa.api.admin._table_paging import save_table_paging
    from provisa.api.app import state

    if not carried(inp.pagination):
        return
    result = await save_table_paging(state, conn, table_id, inp.pagination)
    if not result.success:
        raise TableSaveRefused(result)
