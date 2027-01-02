# Copyright (c) 2026 Kenneth Stott
# Canary: f03fb80d-49bb-4538-bd0e-c7e463a7c253
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An import's tables, views and row rules, judged as their own edits are (REQ-1327, REQ-1531,
REQ-1944, REQ-2154).

Saving a table in the admin asks the right that edits it in its domain, in the domain it leaves, and
the right of each column setting it changes; authoring a view asks ``create_view`` and the reach of
every table it reads; a row rule asks ``masking_config`` where it decides rows. An import saves the
same objects, so each is put to the same gates here -- called, not restated -- before anything is
stored. Every refused object is collected, so the answer names them all. A view its importer may not
author is not refused: it is queued, as registering it is.
"""

# Requirements: REQ-1327, REQ-1531, REQ-1943, REQ-1944, REQ-1958, REQ-2074, REQ-2152, REQ-2154

from __future__ import annotations

import dataclasses
import types
from collections.abc import Awaitable
from typing import TYPE_CHECKING, Any, cast

from provisa.api.admin.types import MutationResult

if TYPE_CHECKING:
    from fastapi import Request

    from provisa.api.admin.types import TableInput
    from provisa.core.database import Connection
    from provisa.core.models import ProvisaConfig, RLSRule, Table

#: The rights that together write any grant, mask, rule and role assignment.
_ADMINISTERS = ("table_registration", "column_grant", "masking_config", "user_management")


@dataclasses.dataclass
class QueuedView:
    """A view held out of the import, to be raised as the request its own registration raises."""

    name: str
    reason: str
    input: "TableInput"


@dataclasses.dataclass
class Judged:
    """What the gates say of an import: each refused object with why, and the views to queue."""

    refused: list[tuple[str, str]]
    queued: list[QueuedView]


class _Refused(Exception):
    """A gate's refusal, answered as a result rather than raised."""


def _answer(result: MutationResult | str | None) -> None:
    if result is not None:
        raise _Refused(result if isinstance(result, str) else result.message)


async def _why(judge: Awaitable[None]) -> str | None:
    """Why ``judge`` refuses, or None."""
    try:
        await judge
    except (PermissionError, _Refused) as refused:
        return str(refused)
    return None


def _names(table: "Table") -> set[str]:
    """What a reference in the file may call ``table``."""
    return {
        table.alias or table.table_name,
        table.table_name,
        f"{table.source_id}.{table.schema_name}.{table.table_name}",
    }


def _row_names(row: dict) -> set[str]:
    """What a reference may call the stored table ``row`` (``table.find_by_table_name``)."""
    from provisa.core.repositories.table import qualified_name

    return {row["alias"] or row["table_name"], qualified_name(row)}


def _label(table: "Table") -> str:
    kind = "view" if table.view_sql else "table"
    return f"{kind} {table.source_id}.{table.schema_name}.{table.table_name}"


async def _settled(conn: "Connection", config: "ProvisaConfig") -> "ProvisaConfig":
    """A copy of ``config`` whose tables have the addresses and SQL the apply stores them with
    (``config_loader._upsert_tables``): judged as written, a table would be taken for another.
    Domains are left as written: they are judged by the mode the organization is in, and where its
    domains are off they gate nothing."""
    from provisa.api.app import state
    from provisa.core import config_loader
    from provisa.core.environments import active_org_schema
    from provisa.core.request_context import require_current_org
    from provisa.federation.replica_routing import NO_REPLICA_TYPES

    config = config.model_copy(deep=True)
    if not config.tables:
        return config
    config_loader._expand_view_metrics(config)
    await config_loader._resolve_profile_results(conn, config, required=False)
    kinds = {s.id: str(getattr(s.type, "value", s.type)) for s in config.sources}
    for table in config.tables:
        if kinds.get(table.source_id) in NO_REPLICA_TYPES:
            table.schema_name = active_org_schema(require_current_org(), "")
    if kinds:  # only a table of a source the file declares is renamed
        config_loader._settle_table_names(state.federation_engine, config)
    return config


class _Importer:
    """The caller of one import, and the gates its objects are put to."""

    def __init__(self, request: "Request", pool: Any, config: "ProvisaConfig") -> None:
        from provisa.api.admin.capabilities import (
            _identity_from_info,
            allowed_domains_request,
            right_reach,
        )
        from provisa.api.app import state

        self.info = cast(Any, types.SimpleNamespace(context={"request": request}))
        self.pool = pool
        self.config = config  # settled
        # Which domains a view reads is asked of a caller some domain is closed to.
        self.reaches_all = allowed_domains_request(request) is None
        identity = _identity_from_info(self.info)
        # REQ-2152 narrows a save to the columns the acting role is served. An organization's
        # administrator imports a model whose columns are granted to other roles, and writes every
        # role and grant already; for them an import stores what it declares.
        self.administers = all(right_reach(identity, state, r) is None for r in _ADMINISTERS)

    async def table(self, table: "Table") -> None:
        """A table as registering or updating it asks."""
        from provisa.api.admin.capabilities import require_capability

        require_capability(self.info, "table_registration", domain_id=table.domain_id)
        await self._save(table)

    async def author(self, view: "Table") -> None:
        """Whether the caller authors ``view`` itself, as ``register_table`` asks it: refused here,
        the view is queued."""
        from provisa.api.admin.capabilities import require_capability, require_domain
        from provisa.api.admin.domain_guard import (
            referenced_table_names,
            require_domains,
            require_view_within_domains,
        )

        require_capability(self.info, "create_view")
        require_domain(self.info, view.domain_id)
        if self.reaches_all:
            return
        assert view.view_sql is not None
        # The store does not know the tables this file brings, or moves, yet.
        read = referenced_table_names(view.view_sql)
        require_domains(
            self.info,
            {t.domain_id for t in self.config.tables if {t.table_name, t.alias} & read},
        )
        async with self.pool.acquire() as conn:
            await require_view_within_domains(self.info, conn, view.view_sql)

    async def view(self, view: "Table") -> None:
        """A view the caller may author, or leaves defined as it is, saved where it is."""
        from provisa.api.admin._hiding_guard import stored_table
        from provisa.api.admin.domain_guard import require_editor

        async with self.pool.acquire() as conn:
            if await stored_table(conn, view) is not None:
                await require_editor(self.info, conn, view, view.domain_id)
        await self._save(view)

    async def _keep_governance(self, table: "Table") -> None:
        """REQ-1958: the stored grant lists and masks, for a caller not shown them that left them
        empty."""
        from provisa.api.admin._hiding_guard import keep_governance
        from provisa.api.admin.types import MaskEntryInput, mask_entries_of
        from provisa.core.models import MaskEntry

        await keep_governance(self.info, table)
        for column in table.columns:
            masks = cast(list, column.masks)
            if any(isinstance(e, MaskEntryInput) for e in masks):  # as the save takes them
                column.masks = [MaskEntry.model_validate(e) for e in mask_entries_of(masks)]

    async def _save(self, table: "Table") -> None:
        """What every save of a table or a view asks, whichever it is."""
        from provisa.api.admin import _hiding_guard as hiding
        from provisa.api.admin.domain_guard import require_current_domain, require_move_rules

        async with self.pool.acquire() as conn:
            stored = await hiding.stored_table(conn, table)
            await require_current_domain(self.info, conn, table)
            await require_move_rules(self.info, conn, table)
        sets: list[str] = []
        if stored is not None:
            sets = hiding.governance_sets(self.info, table)
            if not self.administers:
                # A copy: the apply itself keeps the columns the file does not list.
                await hiding.keep_unserved_columns(self.info, table.model_copy())
            await self._keep_governance(table)
        async with self.pool.acquire() as conn:
            _answer(await hiding.table_hiding_refusal(self.info, conn, table, editor=True))
            hiding.refuse_governance_sets(sets)
            await self._write_grants(conn, table, stored)
            if not self.administers:
                await self._profile(conn, table)

    async def _write_grants(self, conn: "Connection", table: "Table", stored: dict | None) -> None:
        """REQ-2074: write grants the save changes, or takes to another domain, as setting them asks."""
        from provisa.api.admin._table_settings import write_grant_names
        from provisa.api.admin.capabilities import require_right_in_domains
        from provisa.api.admin.catalog_scope import catalog_scope
        from provisa.api.admin.read_rights import served_columns_of
        from provisa.core.models import WriteGrant
        from provisa.core.repositories import write_grant as write_grant_repo

        def compared(grants: list[WriteGrant]) -> list[dict]:
            return sorted(
                (g.model_dump(mode="json", exclude={"why"}) for g in grants),
                key=lambda g: (g["role"], g["operation"]),
            )

        domains = {table.domain_id}
        held: list[WriteGrant] = []
        if stored is not None:
            domains.add(stored["domain_id"])
            held = [
                WriteGrant.model_validate(g)
                for g in await write_grant_repo.for_table(conn, stored["id"])
            ]
        changed = compared(table.write_grants) != compared(held)
        if not changed and (len(domains) == 1 or not held):
            return
        require_right_in_domains(self.info, "masking_config", domains)
        if stored is None or not changed or self.administers:
            return
        served = await served_columns_of(conn, catalog_scope(self.info), stored["id"])
        if served is not None and any(
            not write_grant_names(g) <= served for g in table.write_grants
        ):
            _answer("a write grant names a column the acting role cannot read")

    async def _profile(self, conn: "Connection", table: "Table") -> None:
        """REQ-2152 (Q6a): profiling a table takes reading all of it."""
        from provisa.api.admin.catalog_scope import catalog_scope
        from provisa.api.admin.read_rights import serves_every_column
        from provisa.profiler.registration import profile_reach_refusal

        async def serves_all(table_id: int) -> bool:
            return await serves_every_column(conn, catalog_scope(self.info), table_id)

        _answer(await profile_reach_refusal(conn, table, serves_all))

    async def rule(self, rule: "RLSRule", registry: list[dict]) -> None:
        """A row rule as saving it asks (``upsert_rls_rule``), over what it targets in the store and
        in this file."""
        from provisa.api.admin.capabilities import require_capability, require_right_in_domains
        from provisa.api.admin.schema_mutation import _rule_beyond_reads

        require_capability(self.info, "masking_config")
        targets: list[dict] = []
        if rule.action_name:
            domains = await self._action_domains(rule.action_name)
        elif rule.tag_id:
            domains = await self._carrying_domains(rule.tag_id, registry)
        elif rule.domain_id:
            domains = {rule.domain_id}
            targets = [t for t in registry if t["domain_id"] == rule.domain_id]
        else:
            # By the name it has now, or the one this file gives it.
            named = [t for t in self.config.tables if rule.table_id in _names(t)]
            addresses = {rule.table_id}.union(*(_names(t) for t in named))
            targets = [t for t in registry if _row_names(t) & addresses]
            domains = {t["domain_id"] for t in targets} | {t.domain_id for t in named}
            if not domains and not self.administers:  # no domain to ask the right in
                _answer(f"Table not registered: {rule.table_id}")
        require_right_in_domains(self.info, "masking_config", domains)
        if not self.administers:
            asked = types.SimpleNamespace(
                filter_expr=rule.filter, table_id=rule.table_id, domain_id=rule.domain_id
            )
            _answer(await _rule_beyond_reads(self.info, asked, targets))

    async def _action_domains(self, name: str) -> set[str]:
        """The domains of the command or webhook ``name``: as stored, and as the file has it."""
        from provisa.core.repositories import function as function_repo

        async with self.pool.acquire() as conn:
            stored = [
                await function_repo.get_function(conn, name),
                await function_repo.get_webhook(conn, name),
            ]
        declared = [a for a in (*self.config.functions, *self.config.webhooks) if a.name == name]
        if not any(stored) and not declared and not self.administers:
            _answer(f"Action not registered: {name}")
        found = {a["domain_id"] for a in stored if a} | {a.domain_id for a in declared}
        return {d for d in found if d}

    async def _carrying_domains(self, tag_id: str, registry: list[dict]) -> set[str]:
        """The domains of every table carrying ``tag_id``: as stored, and as the file tags them."""
        from provisa.api.admin.schema_mutation import _tables_carrying
        from provisa.core.models import base_tag_id

        async with self.pool.acquire() as conn:
            carrying = await _tables_carrying(conn, tag_id)
        tagged = [
            a
            for a in self.config.tag_assignments
            if a.object_type == "table" and base_tag_id(a.tag_id) == base_tag_id(tag_id)
        ]
        refs = {a.table_ref for a in tagged if a.table_ref}
        ids = {a.table_id for a in tagged if not a.table_ref} | {t["id"] for t in carrying}
        rows = [t for t in registry if t["id"] in ids or _row_names(t) & refs]
        # A table already carrying the tag may be moved by this file.
        addresses = refs.union(*(_row_names(t) for t in rows))
        return {t["domain_id"] for t in rows} | {
            t.domain_id for t in self.config.tables if _names(t) & addresses
        }


def _request_input(view: "Table") -> "TableInput":
    """``view`` as the file declares it, as the input its registration takes. A setting a
    registration does not take is refused by name (``_Refused``): the request would lose it."""
    from provisa.api.admin.schema_common import _rebuild_table_input

    payload = view.model_dump(mode="json", exclude_defaults=True)
    if "region" in view.model_fields_set:
        payload["region"] = view.region  # null is a choice of its own (REQ-1921)
    if "role_ttl" in payload:
        payload["role_ttl"] = [{"role": r, "ttl": ttl} for r, ttl in view.role_ttl.items()]
    try:
        return _rebuild_table_input(payload)
    except TypeError as untaken:
        raise _Refused(
            f"it needs approval, and a request cannot hold it as written: {untaken}"
        ) from untaken


def _references(config: "ProvisaConfig", view: "Table") -> list[str]:
    """What else in ``config`` names ``view``, and so cannot be stored while it is queued."""
    from provisa.api.admin.domain_guard import referenced_table_names
    from provisa.compiler.metric_expand import metric_read_tables

    names = _names(view)
    metrics = {m.name: m for m in config.metrics}
    found = [
        f"relationship {r.id}"
        for r in config.relationships
        if names & {r.source_table_id, r.target_table_id, r.via_table}
    ]
    found += [_rule_label(r) for r in config.rls_rules if r.table_id in names]
    found += [f"data product {p.id}" for p in config.data_products if names & set(p.tables)]
    found += [f"tag {a.tag_id}" for a in config.tag_assignments if a.table_ref in names]
    found += [
        f"metric {m.name}"
        for m in config.metrics
        if names & set(metric_read_tables(m.name, m.expression, m.from_fact, metrics))
    ]
    found += [
        _label(t)
        for t in config.tables
        if t is not view and t.view_sql and names & referenced_table_names(t.view_sql)
    ]
    return found


def _rule_label(rule: "RLSRule") -> str:
    target = rule.table_id or rule.domain_id or rule.action_name or rule.tag_id
    return f"row rule of role {rule.role_id} on {target}"


def _keep_shown(declared: "Table", judged: "Table") -> None:
    """Give ``declared``, which is applied, the grant lists and masks kept on ``judged``: a caller
    not shown them leaves them empty, and the apply would clear them (REQ-1958)."""
    for column, kept in zip(declared.columns, judged.columns, strict=True):
        column.visible_to, column.masks = kept.visible_to, kept.masks


async def judge_import(request: "Request", pool: Any, config: "ProvisaConfig") -> Judged:
    """Put each table, view and row rule of ``config`` to the gates its own edit asks.

    Takes the views to queue out of ``config``, and keeps in it the stored grant lists and masks a
    caller not shown them left empty. Nothing is stored or queued here. Raises ``ValueError`` for a
    configuration whose tables cannot be settled, as its apply does."""
    from provisa.api.admin.capabilities import no_rights_asked
    from provisa.core.repositories import table as table_repo

    judged = Judged([], [])
    info = cast(Any, types.SimpleNamespace(context={"request": request}))
    if no_rights_asked(info) or not (config.tables or config.rls_rules):
        return judged  # a deployment with no sign-in asks no right (REQ-1265)
    async with pool.acquire() as conn:
        settled = await _settled(conn, config)
        registry: list[dict] = []
        if config.rls_rules:  # the retired tables too: a rule's name is read among them as well
            registry = [
                *await table_repo.list_all(conn),
                *await table_repo.list_all(conn, retired=True),
            ]
    importer = _Importer(request, pool, settled)
    held_out: list[int] = []
    for at, (declared, table) in enumerate(zip(config.tables, settled.tables, strict=True)):
        label = _label(table)
        why: str | None
        if not table.view_sql:
            why = await _why(importer.table(table))
        else:
            async with pool.acquire() as conn:
                stored = await table_repo.get_by_name(
                    conn, table.source_id, table.schema_name, table.table_name
                )
            defined_as_stored = stored is not None and stored["view_sql"] == table.view_sql
            try:
                unauthored = None if defined_as_stored else await _why(importer.author(table))
            except ValueError as unread:  # the tables it reads are unknown, or one is ambiguous
                judged.refused.append((label, str(unread)))
                continue
            if unauthored is not None:
                try:
                    request_input = _request_input(declared)
                except _Refused as untaken:
                    judged.refused.append((label, str(untaken)))
                    continue
                judged.queued.append(QueuedView(label, unauthored, request_input))
                held_out.append(at)
                if stored is None:
                    judged.refused.extend(
                        (named, f"it names {label}, which is not registered until it is approved")
                        for named in _references(settled, table)
                    )
                continue
            why = await _why(importer.view(table))
        if why is not None:
            judged.refused.append((label, why))
            continue
        _keep_shown(declared, table)
    for rule in settled.rls_rules:
        why = await _why(importer.rule(rule, registry))
        if why is not None:
            judged.refused.append((_rule_label(rule), why))
    config.tables = [t for at, t in enumerate(config.tables) if at not in held_out]
    return judged


async def queue_views(request: "Request", views: list[QueuedView]) -> list[str]:
    """Raise each view's request, as registering it would; what each answered."""
    from provisa.api.admin import materialize_right
    from provisa.api.admin.schema_common import _queue_creation_request

    info = types.SimpleNamespace(context={"request": request})
    return [
        (
            await _queue_creation_request(
                info, "view", v.input, {materialize_right.UNAUTHORED: True}
            )
        ).message
        for v in views
    ]
