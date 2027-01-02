# Copyright (c) 2026 Kenneth Stott
# Canary: dbefb303-1fbb-4d2a-acda-25310bc5d1b7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
#
"""Extracted bodies for the heaviest admin Mutation resolvers.

Strawberry cannot merge resolvers across base classes, so the ``Mutation`` type
stays one class in ``schema_mutation.py`` with thin delegator methods; the large
bodies live here as free functions to keep that module under the length gate.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, cast

import sqlglot
from sqlalchemy import delete, select
from sqlglot import exp

from provisa.compiler.naming import LabelClash, SqlAddressTaken
from provisa.core.models import DERIVED_SOURCE_ID, SourceType
from provisa.entities.model import EntityRefused
from provisa.core.registration_tags import PROSE_TAG, TagNotSupplied
from provisa.mv.source_tags import UNSAVED, TagNotCopied, declined_by_column
from provisa.core.repositories import glossary as glossary_repo
from provisa.core.repositories.integrity import ViewCallsAgent, ViewCallsServer
from provisa.core.schema_org import (
    file_source_mtimes,
    registered_tables,
    sources,
    table_meta_links,
)
from provisa.api.admin.types import CopiedTagType, MutationResult, TableInput
from provisa.api.admin.schema_helpers import (
    _domain_table_conflict,
    table_domain_refusal,
    _get_pool,
    _rebuild_schemas,
)
from provisa.api.admin._table_ops import _build_columns_for_input, column_field_refusal
from provisa.security.masking import MaskConstantNotText, MaskUnreachable
from provisa.api.admin._live_mappers import table_model_from_input as _table_model_from_input
from provisa.api.admin._retired_objects import retired_name_result
from provisa.core.repositories.key_size import KeyColumnUnsized, require_relationship_keys_sized
from provisa.core.repositories.retirement import RetiredNameTaken
from provisa.api.admin._text_proposal import apply_stated_tags, stated_tags_refusal
from provisa.api.admin._table_settings import (
    TableSaveRefused,
    carried,
    keep_uncarried,
    label_clash_result,
    freshness_command_refusal,
    load_protection_refusal,
    save_row_rules,
    save_carried_after_store,
    with_carried_settings,
)
from provisa.api.admin.schema_common import (
    _queue_creation_request,
    _sync_view_mv,
    _view_products,
    check_view_mv,
)

if TYPE_CHECKING:
    from starlette.requests import Request
    from strawberry.types.info import Info as StrawberryInfo

    from provisa.core.database import Connection
    from provisa.core.models import GoldenRecord
    from provisa.core.repositories.relationship import ColumnNotRegistered
    from provisa.core.repositories.table import ColumnDropRefused


def column_not_registered_result(absent: "ColumnNotRegistered") -> MutationResult:  # REQ-2400
    """The refusal of a relationship on a column its table does not have registered, by name."""
    return MutationResult(
        success=False,
        message=str(absent),
        code="schema.relationship_column_not_registered",
        params={
            "relationship": absent.rel_id,
            "table": absent.table_name,
            "columns": ", ".join(absent.columns),
        },
    )


def key_column_unsized_result(unsized: KeyColumnUnsized) -> MutationResult:  # REQ-826
    """The refusal of a key on a numeric column that declares no size, by name."""
    return MutationResult(
        success=False, message=str(unsized), code=unsized.code, params=unsized.params
    )


async def _approved_relationships(conn: "Connection") -> list[dict]:  # REQ-1140, REQ-2281
    """The relationships a materialized view may join over: every stored one, and each one the
    entities generate between the build's tables and its registered entity views (REQ-2281), which
    the schema build serves as approved. A view joining over a generated one (a golden record view
    joins an entity's values view to its hub) needs no stored relationship of its own: one would
    take the generated relationship's field and the build would refuse the model."""
    from provisa.api._entity_tables import entity_relationships
    from provisa.api.app import state
    from provisa.core.repositories import relationship as relationship_repo
    from provisa.core.repositories import table as table_repo
    from provisa.entities.served import served_ids

    stored = await relationship_repo.list_all(conn)
    if not served_ids(state.tables):
        # Every generated relationship joins a registered entity view; with none there is none.
        return stored
    generated, _entities, _declared, _declarations = await entity_relationships(
        conn, stored, await table_repo.naming_rules(conn), state.tables
    )
    return [*stored, *generated]


async def _apply_mv_relationship_gate(
    info: StrawberryInfo,
    input: TableInput,
    *,
    approved: bool = False,
    notes: dict | None = None,
) -> MutationResult | None:  # REQ-1140, REQ-1327
    """Gate MV publication on approved relationships (REQ-1140).

    Returns None to let publication proceed, or a queued ``MutationResult`` to BLOCK it. A materialized
    view (``view_sql`` + ``materialize``) may publish only if every relationship its SQL joins over is
    approved (present in ``relationships``). Missing relationships split on the caller's rights:
    - holds ``create_relationship`` → auto-create + approve each missing relationship now,
      then proceed (returns None);
    - otherwise → queue a ``relationship`` creation request per missing dependency AND the ``view``
      creation request, and block publication (returns the queued result). Re-executing the queued
      view request after the relationships are approved re-runs this gate, which now passes.
    A missing relationship on a column its table does not have registered is refused by name, as
    saving it would be (REQ-2400): nothing is created or queued. So is one keyed on a numeric
    column that declares no size (REQ-826), and a join on an unqualified
    column that more than one of the sources in scope has, or none.
    """
    if not (input.view_sql and input.materialize):
        return None

    from provisa.api.admin.capabilities import has_capability
    from provisa.mv.relationship_gate import UnplacedJoinColumn, evaluate_gate
    from provisa.core.models import Cardinality, Relationship
    from provisa.core.repositories import relationship as relationship_repo
    from provisa.core.repositories import table as table_repo

    pool = await _get_pool()
    async with pool.acquire() as conn:
        relationships = await _approved_relationships(conn)

        async def _resolve(name: str) -> int | None:
            tbl = await table_repo.find_by_table_name(conn, name)
            return tbl["id"] if tbl is not None else None

        async def _columns_of(table_id: int) -> list[tuple[str, str | None]]:
            return [
                (c["column_name"], c["alias"])
                for c in await table_repo.load_columns(conn, table_id)
            ]

        try:
            decision = await evaluate_gate(
                view_sql=input.view_sql,
                dialect=None,
                relationships=relationships,
                resolve_table_id=_resolve,
                columns_of=_columns_of,
            )
        except UnplacedJoinColumn as unplaced:
            return MutationResult(success=False, message=str(unplaced))
        if decision.satisfied:
            return None

        # Cardinality is unknowable from an equi-join alone; default many-to-one (source→target),
        # the FK direction, which the author may later refine.
        made = [
            Relationship(
                id=f"mv_{d.left_table}_{d.left_column}__{d.right_table}_{d.right_column}",
                source_table_id=d.left_table,
                target_table_id=d.right_table,
                source_column=d.left_column,
                target_column=d.right_column,
                cardinality=Cardinality.many_to_one,
            )
            for d in (m.dep for m in decision.missing)
        ]
        try:
            for rel in made:
                await relationship_repo.require_registered_columns(conn, rel)
            for m in decision.missing:
                await require_relationship_keys_sized(
                    conn,
                    (
                        (m.left_table_id, (m.dep.left_column,)),
                        (m.right_table_id, (m.dep.right_column,)),
                    ),
                )
        except relationship_repo.ColumnNotRegistered as absent:
            return column_not_registered_result(absent)
        except KeyColumnUnsized as unsized:
            return key_column_unsized_result(unsized)

        if has_capability(info, "create_relationship"):
            # Trusted author: auto-create + approve each missing relationship (a row IS approval).
            for rel in made:
                await relationship_repo.upsert(conn, rel)
            return None

    if approved:
        # REQ-1327(5): an approved view request is carried out, not queued again. The relationships
        # it joins over were queued with it; until they are approved it is refused, by name, and
        # stays pending for a retry.
        missing = ", ".join(
            sorted(f"{m.dep.left_table}->{m.dep.right_table}" for m in decision.missing)
        )
        return MutationResult(
            success=False,
            message=(
                f"View {input.table_name!r} joins over relationships not yet approved "
                f"({missing}); approve them, then carry out this request again"
            ),
            code="schema.view_relationships_unapproved",
            params={"view": input.table_name, "relationships": missing},
        )

    # Least-privilege author: queue every missing relationship AND the view, block publication.
    from provisa.api.admin.types import RelationshipInput

    for rel in made:
        rel_input = RelationshipInput(
            id=rel.id,
            source_table_id=rel.source_table_id,
            target_table_id=rel.target_table_id,
            source_column=rel.source_column,
            target_column=rel.target_column,
            cardinality=rel.cardinality.value,
        )
        await _queue_creation_request(info, "relationship", rel_input)
    from provisa.api.admin import materialize_right

    # Its author holds the right to author it and to materialize it (REQ-2516), asked before this.
    return await _queue_creation_request(
        info, "view", input, {**(notes or {}), materialize_right.UNAUTHORED: False}
    )


def _identity_user(info: StrawberryInfo):
    from provisa.api.admin.capabilities import _identity_from_info

    return _identity_from_info(info)


async def column_drop_refusal(
    info: StrawberryInfo, conn: Any, drop: "ColumnDropRefused", *, confirmable: bool = True
) -> MutationResult:
    """The consequences gate's answer to a save that drops a column something refers to (REQ-1969):
    each is named, with only the dependents the caller may read (REQ-2152).

    A consequential save is answered with the confirmation that lets it proceed. A caller who may
    not read every affected object cannot confirm the list, so is given none, and is answered as
    where the drop is not feasible. So is one whose drop is not its own save's (``confirmable``
    False): a remote table's registration taking a column of another table."""
    from provisa.api.admin.read_rights import (
        column_drop_text,
        reader_for,
        readable_columns_report,
    )
    from provisa.core.repositories.consequences import Verdict

    report = await readable_columns_report(conn, reader_for(info), drop.columns)
    whole = all(len(report[column]) == len(found) for column, found in drop.columns.items())
    if drop.assessment.verdict is Verdict.CONSEQUENTIAL and whole and confirmable:
        confirmation = drop.assessment.confirmation
        named = "; ".join(
            f"{column}: " + ", ".join(f"{d['kind']} {d['label'] or d['name']}" for d in found)
            for column, found in report.items()
        )
        outcome = "stops being served and is flagged for review"
        for found in report.values():
            for d in found:
                d["outcome"] = outcome
        return MutationResult(
            success=False,
            message=(
                f"Saving table {drop.table_name!r} drops column(s) these are keyed on, and each "
                f"{outcome}: {named}. Clients outside the product "
                "that use the column(s) cannot be listed. To proceed, save again with "
                f"confirmed {confirmation!r}."
            ),
            code="schema.save_needs_confirmation",
            params={"table": drop.table_name, "columns": report, "confirmation": confirmation},
        )
    return MutationResult(
        success=False,
        message=column_drop_text(drop.table_name, report),
        code="schema.column_has_dependents",
        params={"table": drop.table_name, "columns": report},
    )


async def _registered_result(input: TableInput, table_id: int | None) -> MutationResult:
    """What a successful registration answers. A table of a remote GraphQL source may have had
    fields left out because the source's credential may not read them (REQ-1923); they are
    named."""
    from provisa.api.admin._table_ops import take_omitted_fields

    omitted = take_omitted_fields(input.source_id, input.table_name)
    if not omitted:
        return MutationResult(
            success=True,
            message=f"Table {input.table_name!r} registered (id={table_id})",
            code="schema.table_registered",
            params={"table": input.table_name, "id": table_id},
            registered=input,
        )
    fields = ", ".join(sorted({o["field"] for o in omitted}))
    return MutationResult(
        success=True,
        message=(
            f"Table {input.table_name!r} registered (id={table_id}). Left out, because the "
            f"source's credential may not read them: {fields}"
        ),
        code="schema.table_registered_fields_omitted",
        params={"table": input.table_name, "id": table_id, "fields": fields, "omitted": omitted},
        registered=input,
    )


async def reprovision_source_after_registration(pool, state, source_id: str) -> None:
    """Re-run the source's mapping-DSL synthesis and engine provisioning once a table of it is
    registered (REQ-1730) — under the org's vault (REQ-1695), as createSource does: the source's
    password is a ``${secret:...}`` reference into it, which resolves only while it is bound."""
    from provisa.api.admin.schema_common import _synthesize_mapping_dsl_tables
    from provisa.api.org_runtime import count_source_moves
    from provisa.core.secrets import resolve_secrets
    from provisa.core.secrets_store import bound_to_request_org
    import asyncio

    from provisa.federation.pgwire_replica import use_catalog_of
    from provisa.federation.registry_view import registered_sources

    from provisa.core import config_stamp

    async with pool.acquire() as conn:
        # REQ-1914: the stamp before the row the catalog is made from.
        made_at = (await config_stamp.read_on(conn))[config_stamp.MODEL]
        stored = await registered_sources(state, conn)
    model = next((s for s in stored if s.id == source_id), None)
    if model is None:
        return
    # REQ-1914: the stored source, which this worker's model may not have been read with.
    await count_source_moves(state, pool)
    async with bound_to_request_org():
        await _synthesize_mapping_dsl_tables(pool, model)
        # REQ-540: the source's first registered table is its first use by the engine.
        await asyncio.to_thread(use_catalog_of, model)
        state.federation_engine.register_source(
            model,
            resolve_secrets(model.password, credential=True) if model.password else "",
            catalog_name=state.source_catalogs[source_id],
            made_at=made_at,
        )


def default_mail_watermark(model: Any, source_type: str | None) -> None:
    """A mail table's rows land mailbox by mailbox, in no order of the provider's own times:
    what a subscriber is sent next is told by when a row landed, not by the provider's
    ``updated_at``. So a mail table registered with the landing's stamp takes it as its
    watermark, unless the operator named another column."""
    from provisa.core import canonical_mail as mail

    if (
        source_type in ("microsoft_365", "google_workspace")
        and model.watermark_column is None
        and any(column.name == mail.LANDED_AT for column in model.columns)
    ):
        model.watermark_column = mail.LANDED_AT
    # REQ-1996: likewise a Logs table, whose rows land file by file.
    from provisa import logs

    if (
        source_type == logs.SOURCE_TYPE
        and model.watermark_column is None
        and any(column.name == logs.LANDED_AT for column in model.columns)
    ):
        model.watermark_column = logs.LANDED_AT


async def copied_tags(
    info: StrawberryInfo, input: TableInput, *, golden_record: "GoldenRecord | None" = None
) -> list[CopiedTagType]:
    """REQ-1375 (amended 2026-12-30): the tags saving ``input`` would copy to its derived columns,
    for the form that shows them before it is saved, asked in the domain the table is stored in
    as the save asks it. A caller who may only ask for the view is answered by the columns it reads,
    as if the others had no tag, and told of no others. ``golden_record``: the view adopts an
    entity's records (REQ-2281), which its caller reads. Nothing is saved, and no source is
    read."""
    from provisa.api.admin import materialize_right
    from provisa.api.admin._left_out import keep_left_out, register_left_out
    from provisa.api.admin._table_ops import write_out_pivots
    from provisa.api.admin.capabilities import (
        holds_right_in_domains,
        require_capability,
        require_right_in_domains,
    )
    from provisa.api.admin.domain_guard import (
        require_current_domain,
        require_view_within_domains,
    )
    from provisa.api.admin.read_rights import reader_for
    from provisa.core.models import Column, ViewMetricsSpec
    from provisa.core.repositories import table as table_repo
    from provisa.mv.source_tags import offered_by_save

    pool = await _get_pool()
    async with pool.acquire() as opened:
        conn = cast("Connection", opened)
        stored = await table_repo.get_by_name(
            conn, input.source_id, input.schema_name, input.table_name
        )
        metrics = None
        if stored is None:
            register_left_out(input)
        else:
            metrics = keep_left_out(input, stored)
        if materialize_right.is_view(input):
            require_right_in_domains(info, materialize_right.MAY_ASK_FOR_A_VIEW, ())
        else:
            require_capability(info, "table_registration", domain_id=input.domain_id)
        await require_current_domain(info, conn, input)  # REQ-1531
        refused = await write_out_pivots(pool, input)  # REQ-2474
        if refused is not None:
            raise ValueError(refused.message)
        named = [Column(name=c.name, alias=c.alias, visible_to=[]) for c in input.columns]
        model = _table_model_from_input(input, named, input.alias)
        if metrics is not None:
            model.view_metrics = ViewMetricsSpec(**metrics)
        elif model.view_metrics is not None:
            from provisa.api.admin._metric_views import compile_view_metrics_sql

            model.view_sql = await compile_view_metrics_sql(conn, model.view_metrics)
        authors = True
        if model.view_sql is not None:
            authors = holds_right_in_domains(info, "create_view", {input.domain_id})
        if golden_record is not None:
            model = model.model_copy(update={"golden_record": golden_record})
        elif model.view_sql is not None:
            try:
                await require_view_within_domains(info, conn, model.view_sql)
            except PermissionError:
                authors = False
        reader = reader_for(info)
        found = await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.source_id,
                registered_tables.c.schema_name,
                registered_tables.c.table_name,
            )
        )
        ids = {(r.source_id, r.schema_name, r.table_name): r.id for r in found.fetchall()}
        ids.setdefault((model.source_id, model.schema_name, model.table_name), UNSAVED)
        out: list[CopiedTagType] = []
        of_its_own = None if authors else lambda of, name: of == UNSAVED or reader.column(of, name)
        for tag in await offered_by_save(conn, model, reads=of_its_own):
            told = [
                ".".join(address)
                for address in tag.sources
                if (of := ids[(address[0], address[1], address[2])]) == UNSAVED
                or reader.column(of, address[3])
            ]
            # One with no source at all is the entity's own to say, to whoever reads the entity.
            if told or authors or not tag.sources:
                out.append(
                    CopiedTagType(
                        column=tag.column,
                        tag_id=tag.tag_id,
                        sources=told,
                        hidden=len(tag.sources) - len(told) if authors else 0,
                    )
                )
        return out


async def _embeddings_follow_registration(
    pool: Any, model: Any, table_id: int, source_type: str | None, stated: list[str]
) -> None:
    """REQ-1923 (amended 2026-12-12), REQ-2282: each column the registration tagged
    ``natural_language`` declares its embedding companion, as assignTag's does: those its source
    supplied and those the registration ``stated``."""
    from provisa.api.admin.schema_mutation import _embedding_follows_tag
    from provisa.core.models import TagAssignment
    from provisa.core.registration_tags import offered_by
    from provisa.core.schema_org import tag_assignments

    if source_type is None:  # a derived view: no source supplies tags for it
        return
    async with pool.acquire() as conn:
        supplied = (await offered_by(conn, source_type, model)).columns
    prose = [*(c for c, tags in supplied.items() if PROSE_TAG in tags), *stated]
    if not prose:
        return
    async with pool.acquire() as conn:
        tagged = (
            await conn.execute_core(
                select(tag_assignments.c.tag_id, tag_assignments.c.column_name).where(
                    tag_assignments.c.table_id == table_id,
                    tag_assignments.c.object_type == "column",
                    tag_assignments.c.base_tag_id == PROSE_TAG,
                    tag_assignments.c.column_name.in_(prose),
                )
            )
        ).fetchall()
    for row in tagged:
        await _embedding_follows_tag(
            TagAssignment(
                tag_id=row.tag_id,
                object_type="column",
                table_id=table_id,
                column_name=row.column_name,
            ),
            assigned=True,
        )


async def incremental_refused(input: TableInput) -> MutationResult | None:
    """REQ-2249: a view calling a code command saved with its incremental setting on: refused when
    its resolver's source declares no @change function for it, or it names no rebuild interval."""
    from provisa.api.app import state
    from provisa.mv.change_refresh import incremental_refusal

    refused = await incremental_refusal(
        state, input.table_name, input.view_sql, input.mv_incremental, input.mv_rebuild_every
    )
    if refused is None:
        return None
    return MutationResult(
        success=False, message=str(refused), code=refused.code, params=refused.params
    )


async def _materialize_refusal(
    info: StrawberryInfo, input: TableInput
) -> MutationResult | None:  # REQ-2516
    """Why the caller may not register the view ``input`` materialized, or None: it is a plain one,
    or the caller holds the right in the view's domain and in that of every table it reads."""
    from provisa.api.admin import materialize_right
    from provisa.api.admin.capabilities import _identity_from_info
    from provisa.api.app import state

    if not materialize_right.is_materialized(input):
        return None
    async with (await _get_pool()).acquire() as conn:
        domains = await materialize_right.domains_asked(cast("Connection", conn), input)
    if materialize_right.holds(_identity_from_info(info), state, domains):
        return None
    return materialize_right.refused(input.table_name, domains)


async def register_table(
    info: StrawberryInfo,
    input: TableInput,
    *,
    approved: bool = False,
    golden_record: "GoldenRecord | None" = None,
    notes: dict | None = None,
) -> (
    MutationResult
):  # REQ-013, REQ-016, REQ-252, REQ-366, REQ-413, REQ-432, REQ-433, REQ-434, REQ-1140, REQ-1327
    """Register a table or a view. ``approved`` is a view request carried out on its approvals'
    authority (REQ-1327(5)): the caller's own right to author the view and its domain gates are
    not asked, since the approval is the authority; the view's content is checked as always.
    ``golden_record``: the view adopts an entity's records (REQ-2281), stored with it.
    ``notes``: what a request to materialize it keeps beside it (REQ-2516, the form it is saved
    through)."""
    import logging

    logging.getLogger(__name__).warning(
        "[DEBUG] register_table called: table_name=%s, source_id=%s, domain_id=%s",
        input.table_name,
        input.source_id,
        input.domain_id,
    )
    from provisa.api.admin._left_out import null_setting, register_left_out
    from provisa.api.admin._table_ops import (
        land_transform_view,
        write_out_graph_tables,
        write_out_pivots,
    )
    from provisa.api.admin._table_settings import null_refused

    _null = null_setting(input)
    if _null is not None:
        return null_refused(_null)
    register_left_out(input)
    land_transform_view(input)  # REQ-2131
    _stated_refusal = stated_tags_refusal(input)  # REQ-2282
    if _stated_refusal is not None:
        return _stated_refusal
    # REQ-1531/REQ-433: a registration names its domain, on every path; refused before anything else.
    _no_domain = table_domain_refusal(input.domain_id, input.table_name, input.alias, input.columns)
    if _no_domain is not None:
        return _no_domain
    # REQ-2515: before a gate reads its tables
    _graph_refused = await asyncio.to_thread(write_out_graph_tables, info, input, approved=approved)
    if _graph_refused is not None:
        return _graph_refused
    from provisa.api.admin._dbt_table_registration import read_through_warehouse

    _dbt_refused = await read_through_warehouse(input)  # REQ-2228
    if _dbt_refused is not None:
        return _dbt_refused
    from provisa.api.admin.capabilities import require_capability

    from provisa.api.admin import materialize_right
    from provisa.api.admin._hiding_guard import stored_table, table_hiding_refusal

    if approved and (input.view_sql or input.view_metrics is not None):
        # REQ-2516: an approval carries a view out materialized only where its approver holds the
        # right to materialize it, whatever type of request it was raised as.
        _not_held = await _materialize_refusal(info, input)
        if _not_held is not None:
            return _not_held
        # REQ-1327(5): an approved view request. Its materialized view still publishes only over
        # approved relationships (REQ-1140); one still missing refuses, rather than queueing again.
        _pivot_refused = await write_out_pivots(await _get_pool(), input)  # REQ-2474
        if _pivot_refused is not None:
            return _pivot_refused
        gate_result = await _apply_mv_relationship_gate(info, input, approved=True)
        if gate_result is not None:
            return gate_result
    elif input.view_sql or input.view_metrics is not None:
        # view registration (free-hand SQL or REQ-1318 metric-composed spec): authored under
        # create_view alone; a role holding only query_development requests one (REQ-1327, amended
        # 2026-11-14 item 1).
        _unauthored = {**(notes or {}), materialize_right.UNAUTHORED: True}
        from provisa.api.admin.capabilities import (
            _identity_from_info,
            _resolved_capabilities,
            no_rights_asked,
        )
        from provisa.api.app import state as _cap_state

        identity = _identity_from_info(info)
        if not no_rights_asked(info):
            caps = _resolved_capabilities(identity, _cap_state)
            # REQ-1337: rights only — the right that authors a view, and nothing in its place.
            if "create_view" not in caps:
                # REQ-434/366: lacking view-create authority queues a request.
                return await _queue_creation_request(info, "view", input, _unauthored)
        # REQ-1531: the view gate has TWO halves. The domain it is registered INTO, and every table
        # its SQL READS — free-hand SQL names those tables directly, so without this a member of one
        # domain publishes another domain's rows into a view its owner does not govern. Out of
        # domain queues rather than errors, the same answer a missing right already gets.
        from provisa.api.admin.capabilities import require_domain
        from provisa.api.admin.domain_guard import require_view_within_domains

        try:
            require_domain(info, input.domain_id)
            if input.view_sql:
                _pool = await _get_pool()
                async with _pool.acquire() as _conn:
                    await require_view_within_domains(
                        info, cast("Connection", _conn), input.view_sql
                    )
        except PermissionError:
            return await _queue_creation_request(info, "view", input, _unauthored)
        # REQ-2474: once the caller may author the view, and before a step reads what it computes.
        _pivot_refused = await write_out_pivots(await _get_pool(), input)
        if _pivot_refused is not None:
            return _pivot_refused
        # REQ-2516: materializing it is a right of its own; without it nothing is registered, its
        # relationships included, and the save waits for a holder of the right.
        if await _materialize_refusal(info, input) is not None:
            return await _queue_creation_request(
                info,
                materialize_right.REQUEST_TYPE,
                input,
                {**(notes or {}), materialize_right.UNAUTHORED: False},
            )
        # REQ-1140: a materialized view publishes only over approved relationships; the gate either
        # auto-creates them (rights) or queues them + the view and blocks (returns a queued result).
        # A metric-composed view (view_metrics) joins ONLY through registered relationships by
        # construction (generate_view_metrics_sql), so the gate applies to free-hand SQL alone.
        gate_result = await _apply_mv_relationship_gate(info, input, notes=notes)
        if gate_result is not None:
            return gate_result
    else:
        require_capability(info, "table_registration", domain_id=input.domain_id)
    from provisa.core.repositories import table as table_repo

    pool = await _get_pool()
    from provisa.api.admin.domain_guard import require_current_domain, require_editor

    if not approved:  # REQ-1327(5): an approved view is saved on the approval's authority
        async with pool.acquire() as _conn:
            await require_current_domain(info, cast("Connection", _conn), input)
            if materialize_right.is_view(input) and await stored_table(
                cast("Connection", _conn), input
            ):
                # REQ-1327: authoring a view asks no table right, but a view saved where an object
                # is registered replaces it, which is an edit of that object.
                await require_editor(info, cast("Connection", _conn), input, input.domain_id)
    # Before the columns are settled: settling them may reach the source.
    _field_refusal = await column_field_refusal(pool, input, input.columns)
    if _field_refusal is not None:
        return _field_refusal
    columns, _col_err = await _build_columns_for_input(pool, input)
    if _col_err is not None:
        return _col_err
    alias = input.alias or None
    if not alias:
        # REQ-471: the registered virtual name is a SQL-plane identifier, so the SQL naming
        # convention is its authority. The GraphQL surface applies gql conventions at schema
        # generation — it never mints the SQL name (deriving the alias from a source's
        # gql_naming_convention put camelCase into the SQL plane, e.g. dim_pet -> dimPet).
        from provisa.compiler.naming import active_sql_convention, apply_convention

        _sql_name = apply_convention(input.table_name, active_sql_convention())
        alias = None if _sql_name == input.table_name else _sql_name

    # REQ-957/964: reject a non-deterministic / unsafe preprocess hook at registration.
    from provisa.mv.preprocess import validate_preprocess

    try:
        validate_preprocess(input.mv_preprocess)
    except ValueError as _pp_err:
        return MutationResult(success=False, message=str(_pp_err))
    _incremental = await incremental_refused(input)  # REQ-2249
    if _incremental is not None:
        return _incremental
    # REQ-2066: the window a read of the table (a materialized view's) is judged by is parsed when
    # it is saved, as the load management save does; one that does not parse is refused here. ""
    # is no window (as scheduled_refresh reads it); a table naming no zone takes its source's, and
    # only the spec is checked here, so any valid zone checks it.
    from provisa.api.admin.schema_mutation import _parsed_off_peak

    window_err = _parsed_off_peak(input.off_peak_window or None, input.off_peak_tz or "UTC")
    if window_err is not None:
        return window_err
    try:
        model = _table_model_from_input(input, columns, alias)
    except ValueError as _map_err:  # REQ-1318: view_sql+view_metrics conflict / invalid spec
        return MutationResult(success=False, message=str(_map_err))
    # REQ-1907: a table that lands needs its clock to be registered at all, so the registration
    # may state the table's own cache_ttl (#208). Afterwards updateTableCache changes it.
    if carried(input.cache_ttl) and input.cache_ttl is not None:
        from provisa.core.cache_ttl import cache_ttl_refusal  # REQ-2031

        _ttl_err = cache_ttl_refusal(input.cache_ttl)
        if _ttl_err is not None:
            return MutationResult(
                success=False,
                message=_ttl_err,
                code="schema.invalid_cache_ttl",
                params={"table": input.table_name},
            )
        model.cache_ttl = input.cache_ttl
    from provisa.api.app import state as _reg_state

    default_mail_watermark(model, _reg_state.source_types.get(input.source_id))

    from provisa.api.admin.introspect import record_source_definition, record_table_format

    # REQ-1981: its format, from the source, decides the writes it takes.
    await record_table_format(model, _reg_state.source_types.get(input.source_id))
    # REQ-2230: its definition, from the source, contributes its lineage.
    await record_source_definition(model, _reg_state.source_types.get(input.source_id))
    from provisa.api.admin._import_set import jira_form_refusal

    # REQ-2069: a Jira form's project, issue type and fields, before its tags are supplied by them.
    _form_refusal = await jira_form_refusal(_reg_state.source_types.get(input.source_id), model)
    if _form_refusal is not None:
        return _form_refusal

    from provisa.federation.replica_routing import NO_REPLICA_TYPES

    if _reg_state.source_types.get(input.source_id) in NO_REPLICA_TYPES:  # REQ-1771/1934/1443
        # ingest's Register-Table picker offers only a synthetic "default" schema (REQ-1745, a
        # UI-symmetry placeholder mirroring redis/elasticsearch/prometheus) -- it is never a real
        # physical location. ingest rows land straight into the tenant control-plane DB
        # (provisa/ingest/engine.py), which the compiler reaches only through the provisa_admin
        # catalog (catalog_name_for_source, app_loaders.py) under the org's real control-plane
        # schema. Storing "default" here would resolve to a schema provisa_admin never exposes.
        from provisa.core.environments import active_org_schema

        model.schema_name = active_org_schema(_reg_state.org_id, "")
    if _reg_state.source_types.get(input.source_id) == "govdata":
        # REQ-540: the adapter serves every schema it has; a table is registered only from a
        # schema the source was given, refused by name otherwise.
        from provisa.federation.askamerica import SchemaNotServed, require_schema_served

        async with pool.acquire() as _schemas_conn:
            _given = (
                await _schemas_conn.execute_core(
                    select(sources.c.id, sources.c.database).where(sources.c.id == input.source_id)
                )
            ).fetchone()
        if _given is not None:
            try:
                require_schema_served(_given, input.schema_name)
            except SchemaNotServed as _not_served:
                return MutationResult(success=False, message=str(_not_served))
    _effective_view_sql = input.view_sql
    try:
        async with pool.acquire() as conn:
            _conn = cast("Connection", conn)
            async with _conn.transaction():
                from provisa.api.admin._metric_compile import (
                    MetricCheck,
                    metric_refusal,
                    table_save_reads,
                )
                from provisa.compiler.metric_expand import MetricNotCompiled

                # REQ-2438: the metrics that read the table; every one where a remote GraphQL
                # table's registration takes nested columns of the source's other tables.
                _compiled = await MetricCheck.begin(
                    _conn,
                    None
                    if input.source_id in _reg_state.graphql_remote_sources
                    else await table_save_reads(
                        _conn, input.source_id, input.schema_name, input.table_name, input.alias
                    ),
                )
                # REQ-1443: a checker table's columns, watermark and promotions come from its contract, not
                # from the input — the same derivation the YAML loader runs, so both surfaces register the
                # same table.
                from provisa.api.admin._dq_registration import apply_dq_registration

                try:
                    await apply_dq_registration(_conn, model)
                    from provisa.dq.registration import (
                        is_checker_source_type,
                        require_scan_interval,
                    )

                    if is_checker_source_type(_reg_state.source_types.get(input.source_id)):
                        require_scan_interval(model)  # REQ-1443: the interval it scans on
                    # REQ-1934: a profile result table's derivation, and a table's profiler membership.
                    from provisa.profiler.registration import (
                        apply_registration,
                        profile_reach_refusal,
                    )
                    from provisa.api.admin.catalog_scope import catalog_scope
                    from provisa.api.admin.read_rights import serves_every_column

                    _scope = catalog_scope(info)

                    async def _serves_all(table_id: int) -> bool:
                        return await serves_every_column(_conn, _scope, table_id)

                    # REQ-2152 (Q6a): profiling a table takes reading all of it.
                    _reach = await profile_reach_refusal(_conn, model, _serves_all)
                    if _reach is not None:
                        raise ValueError(_reach)
                    await apply_registration(_conn, model)
                except ValueError as _dq_err:
                    raise TableSaveRefused(MutationResult(success=False, message=str(_dq_err)))
                from provisa.api.admin.region_defaults import registration_region

                model.region = await registration_region(  # REQ-1921
                    _conn, input, is_view=bool(input.view_sql) or input.view_metrics is not None
                )
                # REQ-2109: the settings the registration carries, checked as their own mutations
                # check them; one refused refuses the registration.
                model = await with_carried_settings(info, _conn, input, model)
                _lp_refusal = await load_protection_refusal(_conn, model)  # REQ-1141
                if _lp_refusal is not None:
                    raise TableSaveRefused(_lp_refusal)
                _fc_refusal = await freshness_command_refusal(  # REQ-858
                    _conn,
                    model,
                    is_view=model.view_sql is not None or model.view_metrics is not None,
                )
                if _fc_refusal is not None:
                    raise TableSaveRefused(_fc_refusal)
                from provisa.api.admin.capabilities import require_residency_change
                from provisa.security.residency import CREATED, ResidencyRefused

                try:
                    require_residency_change(
                        info, f"table {model.table_name}", CREATED, model.region
                    )
                except ResidencyRefused as _refused:
                    raise TableSaveRefused(
                        MutationResult(
                            success=False,
                            message=str(_refused),
                            code=_refused.code,
                            params=_refused.params,
                        )
                    )
                if model.view_metrics is not None:
                    # REQ-1318: compile the spec into the view SELECT against the live registries —
                    # the generated SQL persists in view_sql and flows everywhere free-hand SQL does.
                    from provisa.api.admin._metric_views import compile_view_metrics_sql

                    try:
                        model.view_sql = await compile_view_metrics_sql(_conn, model.view_metrics)
                    except ValueError as _vm_err:
                        raise TableSaveRefused(MutationResult(success=False, message=str(_vm_err)))
                    _effective_view_sql = model.view_sql
                if _effective_view_sql and input.materialize:
                    # A materialized view's queryable schema must be where it actually lands, not a fixed
                    # placeholder — same seam _sync_view_mv/schema_common.py uses for the MV's own refresh
                    # target. Hardcoding "views" here broke query-time resolution independently of engine
                    # (a DuckDB deployment's MV lands under its attached mat_store schema, not "views").
                    from provisa.api.app import state as _mv_state

                    _, model.schema_name = _mv_state.federation_engine.materialize_store_target(
                        _mv_state.active_org_id
                    )
                if _effective_view_sql and input.materialize:
                    # REQ-964, REQ-2109: the view's definition is judged before the save commits, so a
                    # refused one leaves nothing saved.
                    try:
                        check_view_mv(
                            input.table_name,
                            _effective_view_sql,
                            consistency=input.mv_consistency,
                            preprocess=input.mv_preprocess,
                            business_key=list(input.business_key),
                            persist=input.mv_persist,
                        )
                    except ValueError as _mv_err:
                        raise TableSaveRefused(MutationResult(success=False, message=str(_mv_err)))
                from provisa.api.admin._landing_ttl import TableTtl, landing_ttl_refusal

                _ttl_refusal = await landing_ttl_refusal(  # REQ-1907
                    _conn,
                    model.source_id,
                    table=TableTtl(
                        model.schema_name,
                        model.table_name,
                        model.change_signal,
                        model.cache_ttl,
                        model.materialize,
                        model.row_materialize,
                        model.replicate,
                        model.load_protected,
                        model.freshness_gate,
                    ),
                )
                if _ttl_refusal is not None:
                    raise TableSaveRefused(_ttl_refusal)
                from provisa.api.admin._landing_ttl import row_materialize_save_refusal

                _row_refusal = await row_materialize_save_refusal(  # REQ-1865
                    _conn,
                    model.source_id,
                    model.table_name,
                    model.row_materialize,
                    [c.name for c in model.columns if c.is_primary_key],
                    model,
                )
                if _row_refusal is not None:
                    raise TableSaveRefused(_row_refusal)
                from provisa.api.admin._change_feed import table_change_feed_refusal

                _feed_refusal = await table_change_feed_refusal(  # REQ-1861
                    _conn,
                    model.source_id,
                    model.change_signal,
                    kafka_topic=model.live.kafka.topic if model.live and model.live.kafka else None,
                    table_name=model.table_name,
                )
                if _feed_refusal is not None:
                    raise TableSaveRefused(_feed_refusal)
                from provisa.api.admin._file_glob import (
                    table_file_glob_refusal,
                    table_outside_source_glob_refusal,
                )

                _glob_refusal = await table_file_glob_refusal(
                    _conn, model
                ) or await table_outside_source_glob_refusal(_conn, model)  # REQ-788
                if _glob_refusal is not None:
                    raise TableSaveRefused(_glob_refusal)
                from provisa.api.admin._fake_guard import table_fake_refusal

                _fake_refusal = await table_fake_refusal(_conn, model)  # REQ-1494
                if _fake_refusal is not None:
                    raise TableSaveRefused(_fake_refusal)
                from provisa.api.admin._delta_guard import table_delta_refusal

                _delta_refusal = await table_delta_refusal(_conn, model)  # REQ-874
                if _delta_refusal is not None:
                    raise TableSaveRefused(_delta_refusal)
                _conflict = await _domain_table_conflict(
                    _conn,
                    model.domain_id,
                    model.table_name,
                    model.source_id,
                    model.schema_name,
                    alias,
                )
                if _conflict:
                    raise TableSaveRefused(MutationResult(success=False, message=_conflict))
                if input.source_id == DERIVED_SOURCE_ID:
                    from provisa.core.repositories import source as source_repo

                    await source_repo.save_row(
                        _conn,
                        {
                            "id": DERIVED_SOURCE_ID,
                            "type": SourceType.derived.value,  # REQ-2251
                            "description": "Provisa-managed virtual views — cross-source SQL views defined and published by the data team as governed data products",
                        },
                        update_columns=[],
                    )
                # REQ-1670/REQ-1683: a query-API table's query is checked before the row lands and
                # persisted after.
                from provisa.api.admin._query_api_registration import persist_query_api_registration

                if not model.query_template:
                    _qa_precheck = await persist_query_api_registration(_conn, model)
                    if _qa_precheck is not None:
                        raise TableSaveRefused(_qa_precheck)
                from provisa.api.admin._query_api_registration import pipeline_table_refusal

                _pipeline_refusal = await pipeline_table_refusal(_conn, model)  # REQ-1980
                if _pipeline_refusal is not None:
                    raise TableSaveRefused(_pipeline_refusal)
                if carried(input.pagination) and input.pagination is not None:
                    # REQ-318: the paging the steward registers the table with (accepted or edited from
                    # what the source suggested), refused by name when the table cannot take it.
                    from provisa.api.admin._table_paging import declared_paging
                    from provisa.api.app import state as _paging_state

                    _source_type = (
                        await _conn.execute_core(
                            select(sources.c.type).where(sources.c.id == input.source_id)
                        )
                    ).scalar_one()
                    _paging = declared_paging(
                        _paging_state,
                        _source_type,
                        input.source_id,
                        input.table_name,
                        input.pagination,
                    )
                    if isinstance(_paging, MutationResult):
                        raise TableSaveRefused(_paging)
                    model.pagination = _paging
                from provisa.api.admin._generated_view import generated_sql_refusal

                _generated_refusal = await generated_sql_refusal(_conn, model)  # REQ-2281
                if _generated_refusal is not None:
                    raise TableSaveRefused(_generated_refusal)
                from provisa.api.admin.capabilities import acting_role_of
                from provisa.security.default_grant import with_read_grant

                _hiding_refusal = await table_hiding_refusal(  # REQ-1943, REQ-1944
                    info, _conn, model, editor=True
                )
                if _hiding_refusal is not None:
                    raise TableSaveRefused(_hiding_refusal)
                # REQ-2154: a new table's column registered with no grant named is read by the
                # registrant's role and the org's default read roles (REQ-2365), written into its
                # grant list where it can be seen and changed; a column with a grant list named
                # keeps exactly that list. It is the
                # registration's own grant, not the registrant's edit, so no hiding right is asked
                # for it; a table already stored keeps the grants it has.
                if await stored_table(_conn, model) is None:
                    model = with_read_grant(model, acting_role_of(info))
                try:
                    model = await keep_uncarried(_conn, input, model)  # REQ-1919, REQ-2109
                    if golden_record is not None:
                        model = model.model_copy(update={"golden_record": golden_record})
                    from provisa.api.admin._declared_keys import registration_keys

                    from provisa.mv import source_rules, source_tags

                    # REQ-1922: read before a removed view is restored, whose columns start anew.
                    _rules_before = await source_rules.stored_rules(_conn)
                    _tags_before = await source_tags.derived_columns(_conn)  # REQ-1375
                    # REQ-433: a removed source table registered again is that table restored.
                    await table_repo.restore_registered(_conn, model)
                    from provisa.api.admin._query_api_registration import registration_manifest

                    # REQ-2170: the keys its source declares are recorded with the input's; REQ-1375
                    # (amended 2026-12-09): a code table's tags with the code it was checked against.
                    table_id = await table_repo.upsert(
                        _conn,
                        model,
                        declared=await registration_keys(model),
                        manifest=await registration_manifest(_conn, model),
                        confirmed=input.confirmed,  # REQ-1969
                        kept_tags={  # REQ-1923 (amended 2026-12-12)
                            c.name: c.supplied_tags
                            for c in input.columns
                            if c.supplied_tags is not None
                        },
                    )
                    # REQ-1922: a materialized view starts with its sources' masks and hidden columns.
                    if table_id is not None:
                        await source_rules.copy_source_rules(_conn, _rules_before, only=table_id)
                        await source_tags.copy_source_tags(
                            _conn,
                            _tags_before,
                            only=table_id,
                            declined=declined_by_column(input.declined_tags),
                        )
                except (TagNotSupplied, TagNotCopied) as _tag:
                    raise TableSaveRefused(
                        MutationResult(
                            success=False, message=str(_tag), code=_tag.code, params=_tag.params
                        )
                    )
                except glossary_repo.TermIsClass as _class:
                    # REQ-2141: a column named for a class term is not claimed by it; REQ-2152: only
                    # the tables the caller reads are named.
                    from provisa.api.admin.read_rights import reader_for, told_glossary_refusal

                    _said, _tables = await told_glossary_refusal(_conn, reader_for(info), _class)
                    raise TableSaveRefused(
                        MutationResult(
                            success=False,
                            message=_said,
                            code="glossary.term_is_class",
                            params={"term": _class.term, "tables": _tables},
                        )
                    )
                except EntityRefused as _shape:
                    # REQ-2281: a table marked as an MDM mapping without the canonical MDM crosswalk
                    # table's columns is not saved; the missing column is named.
                    raise TableSaveRefused(
                        MutationResult(
                            success=False,
                            message=str(_shape),
                            code=_shape.code,
                            params=dict(_shape.params),
                        )
                    )
                except (ViewCallsAgent, ViewCallsServer) as _calls:
                    # REQ-2478: a view calls no agent; refused at save, naming both.
                    raise TableSaveRefused(
                        MutationResult(
                            success=False,
                            message=str(_calls),
                            code=_calls.code,
                            params=dict(_calls.params),
                        )
                    )
                except table_repo.ViewLoopRefused as _loop:
                    # REQ-1918: a view that would read itself through other views is refused at save.
                    raise TableSaveRefused(
                        MutationResult(
                            success=False,
                            message=str(_loop),
                            code="schema.view_reads_itself",
                            params={"view": _loop.loop[0], "loop": _loop.loop},
                        )
                    )
                except MaskUnreachable as _mask:
                    # REQ-2059: a mask list holding an entry no reader can reach is not saved.
                    raise TableSaveRefused(
                        MutationResult(
                            success=False,
                            message=str(_mask),
                            code="schema.mask_unreachable",
                            params={
                                "table": model.table_name,
                                "column": _mask.column,
                                "entries": _mask.entries,
                            },
                        )
                    )
                except MaskConstantNotText as _const:
                    # REQ-2131: a constant other than NULL on a non-text column reads as NULL; not saved.
                    raise TableSaveRefused(
                        MutationResult(
                            success=False,
                            message=str(_const),
                            code="schema.mask_constant_not_text",
                            params={
                                "table": model.table_name,
                                "column": _const.column,
                                "type": _const.data_type,
                            },
                        )
                    )
                except table_repo.SubtypeRefused as _sub:
                    # REQ-2171: a subtype is saved only with the base it is a subtype of.
                    raise TableSaveRefused(
                        MutationResult(
                            success=False,
                            message=str(_sub),
                            code="schema.subtype_invalid",
                            params={
                                "table": _sub.table_name,
                                "column": _sub.column,
                                "declared": _sub.declared,
                                "type": _sub.data_type,
                            },
                        )
                    )
                except table_repo.NumericSizeRefused as _size:
                    # REQ-1961: a size no numeric can have is not saved; the column is named.
                    raise TableSaveRefused(
                        MutationResult(
                            success=False,
                            message=str(_size),
                            code="schema.numeric_size_invalid",
                            params={
                                "table": _size.table_name,
                                "column": _size.column,
                                "declared": _size.declared,
                            },
                        )
                    )
                except KeyColumnUnsized as _key:  # REQ-826: a key column declares its size
                    raise TableSaveRefused(key_column_unsized_result(_key))
                except table_repo.ColumnDropRefused as _drop:
                    # REQ-1918: a column something still refers to is not dropped.
                    raise TableSaveRefused(await column_drop_refusal(info, _conn, _drop))
                except LabelClash as _clash:
                    # REQ-572: a label never names both a domain and a table; both are named.
                    raise TableSaveRefused(label_clash_result(_clash))
                except RetiredNameTaken as _retired:
                    # REQ-2248: a retired name stays taken; the retired object is named.
                    raise TableSaveRefused(retired_name_result(_retired))
                except SqlAddressTaken as _taken:
                    # REQ-1933: one SQL address per table in a domain; the table that holds it is named.
                    raise TableSaveRefused(
                        MutationResult(
                            success=False,
                            message=str(_taken),
                            code="schema.sql_address_taken",
                            params={
                                "domain": _taken.domain_id,
                                "address": _taken.address,
                                "holder": _taken.holder,
                            },
                        )
                    )
                assert table_id is not None  # the upsert returns the id it wrote
                await save_carried_after_store(_conn, input, model, table_id)  # REQ-2109
                _tag_refusal = await apply_stated_tags(_conn, table_id, input)  # REQ-2282
                if _tag_refusal is not None:
                    raise TableSaveRefused(_tag_refusal)
                if model.query_template:
                    _qa_err = await persist_query_api_registration(_conn, model)
                    if _qa_err is not None:
                        raise TableSaveRefused(_qa_err)
                # REQ-316/REQ-318: an OpenAPI table's endpoint row, derived from its registration.
                from provisa.api.admin._openapi_table_registration import persist_openapi_endpoint
                from provisa.api.app import state as _app_state

                _oa_err = await persist_openapi_endpoint(_app_state, _conn, model)
                if _oa_err is not None:
                    raise TableSaveRefused(_oa_err)
                _sres = await _conn.execute_core(
                    select(sources.c.type, sources.c.path).where(sources.c.id == input.source_id)
                )
                _srow = _sres.fetchone()
                src_row = dict(_srow._mapping) if _srow is not None else None
                if input.domain_id != "meta":
                    _mres = await _conn.execute_core(
                        select(registered_tables.c.id).where(
                            registered_tables.c.source_id == "provisa-admin",
                            registered_tables.c.domain_id == "meta",
                            registered_tables.c.table_name == "registered_tables",
                        )
                    )
                    meta_rt_id = _mres.scalar()
                    if meta_rt_id:
                        await _conn.upsert(
                            table_meta_links,
                            {"source_table_id": table_id, "target_table_id": meta_rt_id},
                            index_elements=["source_table_id"],
                            update_columns=[],
                        )

                from provisa.core import deployment_settings as _deployment_settings

                if _deployment_settings.auto_track_fk():
                    from provisa.discovery.fk_introspect import auto_register_fk_relationships
                    from provisa.api.app import state as _state

                    source_type = (src_row["type"] if src_row else None) or ""
                    _naming_cfg = getattr(getattr(_state, "config", None), "naming", None)
                    _v2_style = bool(getattr(_naming_cfg, "hasura_v2_relationship_style", False))
                    fk_count = await auto_register_fk_relationships(
                        _state.source_pools.now("registration reads declared keys"),
                        source_type,
                        input.source_id,
                        input.schema_name,
                        input.table_name,
                        _conn,
                        hasura_v2_relationship_style=_v2_style,
                    )
                    if fk_count:
                        import logging as _logging

                        _logging.getLogger(__name__).info(
                            "Auto-tracked %d FK relationship(s) for %s.%s",
                            fk_count,
                            input.schema_name,
                            input.table_name,
                        )
                # REQ-1934, REQ-2109: the row rules the registration carries (a profiler result
                # table's), saved with the table.
                await save_row_rules(info, _conn, input, model)
                # REQ-313, REQ-1929: a remote GraphQL table is kept with its source, and the
                # relationships it completes are stored, each taking its nested column, in this
                # transaction; a column so taken that is in use refuses the whole registration.
                from provisa.api.admin._graphql_table_registration import stage_registration

                try:
                    _staged = await stage_registration(
                        _conn, _app_state, input.source_id, input.table_name
                    )
                except table_repo.ColumnDropRefused as _drop:
                    raise TableSaveRefused(
                        await column_drop_refusal(info, _conn, _drop, confirmable=False)
                    )
                except table_repo.ColumnReadByComputed as _read:  # REQ-2378
                    raise TableSaveRefused(MutationResult(success=False, message=str(_read)))
                try:  # REQ-2438: registering it again under another name breaks no metric
                    await _compiled.require(_conn)
                except MetricNotCompiled as _broken:
                    raise TableSaveRefused(await metric_refusal(info, _conn, _broken))
    except TableSaveRefused as _refused:
        # The transaction rolled back: nothing of the save is stored.
        return _refused.result
    if _staged is not None:
        _staged.apply()  # this process takes what the transaction stored, once it committed
    # REQ-2267: the relationships a code source's @discover declares that this table completes,
    # written once both of their tables are registered.
    from provisa.codesource.languages import CODE_SOURCE_TYPES as _CODE_TYPES

    if src_row is not None and src_row["type"] in _CODE_TYPES:
        from provisa.api.admin._code_source_relationships import store_declared_relationships
        from provisa.api.app import state as _rel_state

        await store_declared_relationships(pool, _rel_state, input.source_id, input.table_name)

    if _effective_view_sql and input.materialize:
        await _sync_view_mv(
            input.table_name,
            _effective_view_sql,
            input.mv_refresh_interval,
            input.change_signal,
            schema_name=model.schema_name,
            consistency=input.mv_consistency,  # REQ-879
            preprocess=input.mv_preprocess,  # REQ-957
            hold_on_failing_checks=input.mv_hold_on_failing_checks,  # REQ-2133
            table_id=table_id,  # REQ-2133
            product_ids=await _view_products(table_id),  # REQ-2133, REQ-1634
            business_key=list(input.business_key),  # REQ-2109
            valid_time=input.valid_time,  # REQ-2109
            recorded_time=input.recorded_time,  # REQ-2109
            bitemporal_columns=[c.name for c in model.columns],
            persist=input.mv_persist,  # REQ-965
            primary_key=list(input.mv_primary_key),  # REQ-970
            incremental=input.mv_incremental,  # REQ-969
            rebuild_every=input.mv_rebuild_every,  # REQ-2249
            calendar=input.mv_calendar,  # REQ-962
            grain=input.mv_grain,  # REQ-962/1168
            allowed_lateness=input.mv_allowed_lateness,  # REQ-961
            expected_events=input.mv_expected_events,  # REQ-961
            business_day_grain=input.mv_business_day_grain,  # REQ-962
            withdrawn=False,  # REQ-1921: a registration is live
            region=model.region,  # REQ-1921
        )

    await _rebuild_schemas()
    await _embeddings_follow_registration(
        pool,
        model,
        table_id,
        _reg_state.source_types.get(input.source_id),
        [c.name for c in input.columns if PROSE_TAG in (c.tags or ())],
    )
    # REQ-1730: a mapping-DSL source (redis) registered under an engine that is ALREADY primary
    # from a cold start (no prior DuckDB registration to replay from) has its Trino catalog
    # provisioned at create_source time, BEFORE this table existed — create_source's own
    # `_synthesize_mapping_dsl_tables` synthesizes an entry from `registered_tables`, which had no
    # rows yet, so the catalog's `redis.table-names` was written empty and stayed that way forever
    # (nothing else ever re-provisions it). The existing DuckDB-first→Trino-replay flow
    # (`reprovisionSourceOnEngine`) never hits this because register_table always runs before that
    # replay's own create_source call. Verified live (REQ-1730 engine-swap harness, 2026-09-20):
    # registering redis directly against a Trino-primary process raised `SCHEMA_NOT_FOUND: Schema
    # 'default' does not exist` on every subsequent query. Re-run the same synthesis +
    # engine-provisioning call create_source itself makes, now that this table exists to
    # synthesize from — a no-op for every non-redis type (the synthesis function's own gate) and
    # for a native engine (register_source has nothing catalog-like to provision). Best-effort,
    # same posture as the reconcile above.
    try:
        from provisa.api.app import state as _mapping_state
        from provisa.api.org_runtime import saved_to_its_end

        await saved_to_its_end(
            reprovision_source_after_registration(pool, _mapping_state, input.source_id)
        )
    except Exception:
        logging.getLogger(__name__).exception(
            "mapping-DSL catalog refresh after registration failed for source %r",
            input.source_id,
        )

    # A newly-created materialized view is materialized immediately and its refresh job registered, so
    # it lands FRESH instead of STALE-until-restart (the event loop otherwise wires only at boot).
    if _effective_view_sql and input.materialize:
        from provisa.api.admin.schema_common import activate_view_mv

        await activate_view_mv(model.schema_name, input.table_name)
    # REQ-2282: text a source's registration tagged is embedded from now on, in the background.
    from provisa.api.app import state as _text_state
    from provisa.vector.text_runtime import table_registered

    await table_registered(_text_state, pool, table_id)
    from provisa.dq.scan import reschedule_org_checkers

    await reschedule_org_checkers()  # REQ-1443: a checker table scans from now on
    return await _registered_result(input, table_id)


# Source types a view can be deployed to: the DDL below is ``CREATE OR REPLACE VIEW "schema"."view"
# AS <select>`` with ANSI double-quoted identifiers, so only an RDB that takes exactly that form
# qualifies (Postgres and its wire-compatible relatives, Redshift, DuckDB). Every other type is
# refused by name before any DDL runs -- MySQL-family needs backticks, SQL Server/Oracle/SQLite
# have no (or a different) CREATE OR REPLACE VIEW, and warehouses and non-SQL stores differ again.
VIEW_DEPLOY_SOURCE_TYPES: frozenset[str] = frozenset(
    {"postgresql", "cockroachdb", "yugabytedb", "greenplum", "redshift", "duckdb"}
)


def view_ddl(schema: str, view_name: str, physical_sql: str) -> exp.Create:  # REQ-913, REQ-2184
    """``CREATE OR REPLACE VIEW "schema"."view_name" AS <query>``, the query the steward's SQL
    (PostgreSQL, its tables named physically), built as a tree to be lowered for the source."""
    # REQ-913: admin-rule -- the steward's view SQL, read once where it enters the deploy.
    query = sqlglot.parse_one(physical_sql, read="postgres")
    return exp.Create(
        this=exp.Table(
            this=exp.to_identifier(view_name, quoted=True),
            db=exp.to_identifier(schema, quoted=True),
        ),
        kind="VIEW",
        replace=True,
        expression=query,
    )


def view_deploy_type_refusal(source_id: str, source_type: str) -> MutationResult | None:
    """The refusal naming a source whose type cannot host a deployed view, or None if it can."""
    if source_type in VIEW_DEPLOY_SOURCE_TYPES:
        return None
    supported = ", ".join(sorted(VIEW_DEPLOY_SOURCE_TYPES))
    return MutationResult(
        success=False,
        message=(
            f"source {source_id!r} is of type {source_type!r}, which cannot host a deployed view; "
            f"supported types: {supported}"
        ),
        code="schema.view_deploy_unsupported_type",
        params={"source": source_id, "type": source_type, "supported": supported},
    )


async def deploy_view_to_db(info: StrawberryInfo, table_id: int) -> MutationResult:
    """Promote a virtual Provisa view to a real database view on its underlying native source."""
    from provisa.api.admin.capabilities import require_capability

    require_capability(info, "table_registration")

    from provisa.api.app import state
    from provisa.compiler.naming import domain_to_sql_name

    pool = await _get_pool()
    async with pool.acquire() as conn:
        _res = await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.source_id,
                registered_tables.c.domain_id,
                registered_tables.c.schema_name,
                registered_tables.c.table_name,
                registered_tables.c.alias,
                registered_tables.c.view_sql,
                registered_tables.c.view_metrics,
                registered_tables.c.golden_record,
                registered_tables.c.generated_kind,
            ).where(registered_tables.c.id == table_id)
        )
        row = _res.fetchone()
    if not row:
        return MutationResult(
            success=False,
            message=f"Table {table_id} not found",
            code="schema.table_not_found",
            params={"table": table_id},
        )
    if row.source_id != DERIVED_SOURCE_ID:
        return MutationResult(
            success=False,
            message="Table is not a virtual Provisa view (source_id != '__derived__')",
            code="schema.not_virtual_view",
        )
    if not row.view_sql:
        return MutationResult(
            success=False, message="Table has no view_sql", code="schema.no_view_sql"
        )
    from provisa.api.admin._generated_view import deploy_refusal

    generated = deploy_refusal(row._mapping)  # REQ-2281
    if generated is not None:
        return generated

    view_sql = row.view_sql
    view_name = row.alias or row.table_name

    # Fetch all non-provisa registered tables with domain_id, source info
    async with pool.acquire() as conn:
        _ares = await conn.execute_core(
            select(
                registered_tables.c.id,
                registered_tables.c.source_id,
                registered_tables.c.domain_id,
                registered_tables.c.schema_name,
                registered_tables.c.table_name,
                registered_tables.c.alias,
                sources.c.type.label("source_type"),
            )
            .select_from(
                registered_tables.join(sources, sources.c.id == registered_tables.c.source_id)
            )
            .where(registered_tables.c.source_id != DERIVED_SOURCE_ID)
        )
        all_tables = [dict(r._mapping) for r in _ares.fetchall()]

    # Build replacement dict: virtual ref → physical ref, tracking source_ids hit
    # Sort by length descending so longest match wins
    replacements: list[
        tuple[str, str, str, str]
    ] = []  # (virtual_ref, physical_ref, source_id, schema_name)
    for t in all_tables:
        domain_sql = domain_to_sql_name(t["domain_id"])
        alias_or_name = t["alias"] or t["table_name"]
        virtual_ref = f'"{domain_sql}"."{alias_or_name}"'
        physical_ref = f'"{t["schema_name"]}"."{t["table_name"]}"'
        replacements.append((virtual_ref, physical_ref, t["source_id"], t["schema_name"]))

    # Apply replacements (longest virtual_ref first), track which sources are hit
    physical_sql = view_sql
    hit_sources: dict[str, str] = {}  # source_id → schema_name
    source_types = {t["source_id"]: t["source_type"] for t in all_tables}
    for virtual_ref, physical_ref, source_id, schema_name in sorted(
        replacements, key=lambda x: len(x[0]), reverse=True
    ):
        if virtual_ref in physical_sql:
            physical_sql = physical_sql.replace(virtual_ref, physical_ref)
            hit_sources[source_id] = schema_name

    if not hit_sources:
        return MutationResult(
            success=False, message="no recognized table references", code="schema.no_table_refs"
        )
    if len(hit_sources) > 1:
        return MutationResult(
            success=False,
            message=f"view spans multiple sources: {', '.join(sorted(hit_sources))}",
            code="schema.view_spans_sources",
            params={"sources": ", ".join(sorted(hit_sources))},
        )

    target_source_id = next(iter(hit_sources))
    target_schema = hit_sources[target_source_id]

    refused = view_deploy_type_refusal(target_source_id, source_types[target_source_id])
    if refused is not None:
        return refused

    if not state.source_pools.has(target_source_id):
        return MutationResult(
            success=False,
            message=f"source {target_source_id!r} has no active connection",
            code="schema.source_no_connection",
            params={"source": target_source_id},
        )

    ddl = state.source_pools.bound(
        target_source_id, view_ddl(target_schema, view_name, physical_sql), ()
    )
    from provisa.api.org_runtime import sources_of

    # REQ-1914: the view's statement was compiled under this work's model.
    await state.source_pools.of(sources_of(state)).execute_ddl(target_source_id, ddl)

    async with pool.acquire() as conn:
        from provisa.core.repositories import table as table_repo

        await table_repo.update_values(
            conn,
            table_id,
            {"source_id": target_source_id, "schema_name": target_schema, "view_sql": None},
        )

    await _rebuild_schemas()
    return MutationResult(
        success=True,
        message=f"View '{view_name}' deployed to {target_source_id!r} schema '{target_schema}'",
        code="schema.view_deployed",
        params={"view": view_name, "source": target_source_id, "schema": target_schema},
    )


async def invalidate_file_source(table_id: int) -> MutationResult:
    """Force a sqlite file-connector table's next access to re-sync from disk.

    Deletes the table's ``file_source_mtimes`` row (source_mtime/synced_at, REQ-252)
    so the mtime comparison that would otherwise skip a re-sync sees no prior record.
    Only meaningful for sqlite sources — csv/parquet are ATTACHed live by Trino/DuckDB
    (no cached snapshot to invalidate) and every other source type is not a file
    connector at all.
    """
    pool = await _get_pool()
    async with pool.acquire() as conn:
        _res = await conn.execute_core(
            select(registered_tables.c.id, registered_tables.c.source_id).where(
                registered_tables.c.id == table_id
            )
        )
        row = _res.fetchone()
    if not row:
        return MutationResult(
            success=False,
            message=f"Table {table_id} not found",
            code="schema.table_not_found",
            params={"table": table_id},
        )

    async with pool.acquire() as conn:
        _sres = await conn.execute_core(select(sources.c.type).where(sources.c.id == row.source_id))
        source_row = _sres.fetchone()
    source_type = source_row.type if source_row else ""
    if source_type != "sqlite":
        return MutationResult(
            success=False,
            message=f"Source type {source_type!r} is not sqlite",
            code="schema.not_sqlite_source",
            params={"source_type": source_type},
        )

    async with pool.acquire() as conn:
        await conn.execute_core(
            delete(file_source_mtimes).where(file_source_mtimes.c.table_id == table_id)
        )
    return MutationResult(
        success=True,
        message=f"Invalidated file-source cache for table {table_id}",
        code="schema.file_source_invalidated",
        params={"table": table_id},
    )


async def reschedule_org_triggers() -> None:  # REQ-1003
    """Reschedule the bound org's triggers from its model, if this process runs a scheduler.

    No-op when none runs (unit tests, a process that does no background work); the scheduler's
    holder picks the change up when the org's runtime is next built."""
    from provisa.api.app import state
    from provisa.core.request_context import current_env, require_current_org
    from provisa.scheduler.jobs import register_org_triggers

    scheduler = state._scheduler
    if scheduler is None:
        return
    # An edit in an environment other than prod schedules nothing (register_org_triggers).
    await register_org_triggers(scheduler, require_current_org(), current_env.get())


def agent_trigger_table_refusal(request: Request, trigger: dict) -> MutationResult | None:
    """REQ-2471 (review 5, B1): an agent trigger on a table acts as its person, so it is saved,
    and enabled, only on a table their role reads; the refusal, or None."""
    from provisa.api.admin.capabilities import acting_role_of_request
    from provisa.api.app import state as _state
    from provisa.api.mcp.standing_approval import reads_table

    table = trigger.get("on_table")
    role = acting_role_of_request(request)
    if table is None or reads_table(_state, role, table):
        return None
    return MutationResult(
        success=False,
        message=f"Trigger {trigger['id']!r}: it is on {table!r}, which your role {role!r} does "
        "not read. An agent trigger acts as you, so it is on a table you read",
        code="schema.trigger_table_unread",
        params={"trigger": trigger["id"], "table": table, "role": role},
    )


async def create_scheduled_task_op(  # REQ-1003, REQ-1004
    request: Request,
    id: str,
    name: str,
    cron: str | None,
    kind: str,
    webhook_name: str | None,
    args_json: str | None,
    sql: str | None,
    role: str | None = None,
    *,
    on_table: str | None = None,
    on_event: str | None = None,
    command: str | None = None,
    agent: str | None = None,
    replace: bool = False,
) -> MutationResult:
    """Create a scheduled trigger (webhook or SQL) in the CALLER's org and schedule it (REQ-1003).
    With ``replace``, the org's trigger of that id is given this definition instead (REQ-2054: the
    Triggers page edits what is declared), checked as a new one is; whether it is enabled stays.

    The trigger is stored in the org's model store (REQ-1919) -- never the shared config file --
    and runs bound to that org. url/sql are mutually exclusive — supplying both fails loudly.
    ``request`` is the caller's: a SQL trigger runs as its role, so saving one needs that role
    held or ``cross_org``. An agent trigger acts for the caller and nobody else, under the approval
    they gave the agent (REQ-2471)."""
    import json as _json

    from sqlalchemy import select

    from provisa.api.admin._table_ops import _get_pool
    from provisa.core.models import ScheduledTrigger
    from provisa.core.repositories import scheduled_trigger as trigger_repo
    from provisa.core.schema_org import tracked_webhooks

    kind = kind.strip().lower()
    if kind not in ("webhook", "sql", "command", "agent"):
        return MutationResult(
            success=False,
            message=f"Unknown trigger kind {kind!r}",
            code="schema.unknown_trigger_kind",
            params={"kind": kind},
        )
    cron = cron.strip() if cron else None
    if not id.strip() or not name.strip() or not (cron or on_table):
        return MutationResult(
            success=False,
            message="id, name, and a cron schedule or a table to fire on are required",
            code="schema.trigger_fields_required",
        )

    trigger: dict = {"id": id.strip(), "name": name.strip(), "cron": cron, "enabled": True}
    if on_table:  # REQ-2054: fired by the table's change or event-loop event, not a schedule
        trigger["on_table"] = on_table.strip()
        trigger["on_event"] = (on_event or "change").strip()
    pool = await _get_pool()

    if kind == "webhook":
        if not webhook_name:
            return MutationResult(
                success=False,
                message="webhook_name is required for a webhook trigger",
                code="schema.webhook_name_required",
            )
        if sql:  # fail loud on url/sql collision (REQ-1003)
            return MutationResult(
                success=False,
                message="url and sql are mutually exclusive",
                code="schema.url_sql_exclusive",
            )
        async with pool.acquire() as conn:
            res = await conn.execute_core(
                select(tracked_webhooks.c.url).where(tracked_webhooks.c.name == webhook_name)
            )
            row = res.fetchone()
        if row is None:
            return MutationResult(
                success=False,
                message=f"Webhook {webhook_name!r} not found",
                code="schema.webhook_not_found",
                params={"webhook": webhook_name},
            )
        # The webhook's URL is resolved in the org when the trigger fires, not copied here.
        trigger["webhook_name"] = webhook_name
        if args_json:
            trigger["args"] = _json.loads(args_json)
    elif kind == "command":  # REQ-2054
        from provisa.api.app import state as _state

        if not command or not role or role not in (_state.roles or {}):
            return MutationResult(
                success=False,
                message=f"Trigger {id.strip()!r}: a command trigger names a command and a role "
                "of this org it runs as",
                code="schema.trigger_role_required",
                params={"trigger": id.strip()},
            )
        from provisa.api.admin.capabilities import require_trigger_role

        require_trigger_role(request, role)
        trigger["command"] = command
        trigger["role"] = role
        if args_json:
            trigger["args"] = _json.loads(args_json)
    elif kind == "agent":  # REQ-2471
        from provisa.api.admin.agents_admin import agent_to_use
        from provisa.api.admin.capabilities import acting_role_of_request, require_person

        if not agent:
            return MutationResult(
                success=False,
                message=f"Trigger {id.strip()!r}: an agent trigger names the agent it starts",
                code="schema.trigger_agent_required",
                params={"trigger": id.strip()},
            )
        await agent_to_use(acting_role_of_request(request), agent)  # refused as using it is
        refused_table = agent_trigger_table_refusal(request, trigger)
        if refused_table is not None:
            return refused_table
        trigger["agent"] = agent
        trigger["person"] = require_person(
            request, "auth.required", "Authentication required", unsecured="anonymous"
        )
        if args_json:
            trigger["args"] = _json.loads(args_json)
    else:  # sql
        if not sql or not sql.strip():
            return MutationResult(
                success=False,
                message="sql is required for a SQL trigger",
                code="schema.sql_required",
            )
        from datetime import datetime, timezone

        from provisa.api.app import state as _state
        from provisa.scheduler.trigger_sql import TriggerSqlRefused, checked_trigger_sql

        if not role or role not in (_state.roles or {}):
            return MutationResult(
                success=False,
                message=f"Trigger {id.strip()!r}: a SQL trigger runs as a role of this org",
                code="schema.trigger_role_required",
                params={"trigger": id.strip()},
            )
        from provisa.api.admin.capabilities import require_trigger_role

        require_trigger_role(request, role)
        try:
            checked_trigger_sql(sql.strip(), id.strip(), datetime.now(timezone.utc))
        except TriggerSqlRefused as exc:
            return MutationResult(
                success=False,
                message=str(exc),
                code="schema.trigger_sql_refused",
                params={"trigger": id.strip(), "reason": str(exc)},
            )
        trigger["sql"] = sql.strip()
        trigger["role"] = role

    try:
        model = ScheduledTrigger(**trigger)
    except ValueError as invalid:
        return MutationResult(
            success=False,
            message=str(invalid),
            code="schema.trigger_refused",
            params={"trigger": trigger["id"], "reason": str(invalid)},
        )
    from provisa.api.app import state as _held
    from provisa.core.models import trigger_refusal
    from provisa.security.rights import SYSTEM_ROLE_IDS

    refused = trigger_refusal(  # REQ-2054
        model,
        commands={
            fn["name"]: [a["name"] for a in fn["arguments"]]
            for fn in _held.tracked_functions.values()
        },
        tables={f"{t['source_id']}.{t['schema_name']}.{t['table_name']}" for t in _held.tables},
        roles=set(_held.roles) | set(SYSTEM_ROLE_IDS),
        # Found above to be one the caller may use.
        agents={agent} if agent else set(),
    )
    if refused is not None:
        return MutationResult(
            success=False,
            message=refused,
            code="schema.trigger_refused",
            params={"trigger": model.id, "reason": refused},
        )
    webhook = trigger.get("webhook_name")
    async with pool.acquire() as conn:
        if replace:
            if not await trigger_repo.replace(conn, model, webhook_name=webhook):
                return MutationResult(
                    success=False,
                    message=f"Task {model.id!r} not found",
                    code="schema.task_not_found",
                    params={"task": model.id},
                )
        else:
            if await trigger_repo.get(conn, model.id) is not None:
                return MutationResult(
                    success=False,
                    message=f"Trigger {model.id!r} already exists",
                    code="schema.trigger_exists",
                    params={"trigger": model.id},
                )
            await trigger_repo.create(conn, model)

    await reschedule_org_triggers()
    if replace:
        return MutationResult(
            success=True,
            message=f"Scheduled task {trigger['id']!r} updated",
            code="schema.scheduled_task_updated",
            params={"task": trigger["id"]},
        )
    return MutationResult(
        success=True,
        message=f"Scheduled task {trigger['id']!r} created",
        code="schema.scheduled_task_created",
        params={"task": trigger["id"]},
    )


async def delete_scheduled_task_op(task_id: str) -> MutationResult:  # REQ-1003
    """Remove one of the CALLER's org's triggers from its model and unschedule it. Another org's
    trigger of the same id is a different trigger and is not touched."""
    from provisa.api.admin._table_ops import _get_pool
    from provisa.core.repositories import scheduled_trigger as trigger_repo

    pool = await _get_pool()
    async with pool.acquire() as conn:
        removed = await trigger_repo.delete_one(conn, task_id)
    if not removed:
        return MutationResult(
            success=False,
            message=f"Task {task_id!r} not found",
            code="schema.task_not_found",
            params={"task": task_id},
        )
    await reschedule_org_triggers()
    return MutationResult(
        success=True,
        message=f"Task {task_id!r} deleted",
        code="schema.task_deleted",
        params={"task": task_id},
    )
