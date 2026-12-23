# Copyright (c) 2026 SimpleIsHard LLC
# Canary: ffc5b25a-699f-4344-a7ee-5c35c3a8a2d7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-12, A DATABASE'S PROSE COLUMNS ARE TICKED AT REGISTRATION): what
registering a table proposes for its text, as the form and the API are answered it, and the text
tags a registration states (``ColumnInput.tags``).

A proposal tags nothing. The form sends what its person left ticked; a registration through the
API is answered the same proposal and is tagged only as it states.
"""

# Requirements: REQ-2282

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from types import SimpleNamespace
from typing import TYPE_CHECKING

from provisa.api.admin._declared_keys import registration_keys
from provisa.api.admin.schema_helpers import _get_pool
from provisa.api.admin.types import (
    AvailableColumnType,
    MutationResult,
    TableInput,
    TextColumnProposalType,
    TextProposalType,
)
from provisa.core.nl_timestamp import NL_TIMESTAMP_TAG
from provisa.core.registration_tags import PROSE_TAG
from provisa.entities.prose import Proposal, SampledColumn, propose, sampled_columns

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: The tags a registration may state on a column; any other is put on with assignTag.
TEXT_TAGS = (PROSE_TAG, NL_TIMESTAMP_TAG)

#: Why a table's text was not sampled.
SOURCE_DECLARES = "source_declares"  # an application: its connector says which columns are prose
NOT_READ = "not_read"  # no reader takes a sample of the source
SAMPLED = "sampled"
FAILED = "failed"  # the registration stands; reading the sample raised

log = logging.getLogger(__name__)


class NoColumnsListed(Exception):
    """The source's catalog shows its login no column of the table: a catalog lists a table's
    columns only to a login that holds a privilege on the table."""

    def __init__(self, login: str | None, source_id: str, schema_name: str, table_name: str):
        who = f"login {login!r}" if login else "login"
        super().__init__(
            f"the catalog of source {source_id!r} lists no column of {schema_name}.{table_name} "
            f"to its {who}: the login holds no privilege on the table there"
        )


def _sampled(
    columns: Sequence[AvailableColumnType],
    key: Sequence[str] | None,
    lengths: Mapping[str, int],
) -> list[SampledColumn]:
    """``columns`` as the proposal reads them: the table's own, its parameters left out. ``key``:
    the key the registration, or the source's own catalog, declares; None takes what the listing
    says of each column. ``lengths``: those the source's catalog states beside its types."""
    return [
        SampledColumn(
            name=c.name,
            data_type=c.data_type,
            native_type=c.native_type,
            subtype=c.subtype,
            primary_key=c.is_primary_key if key is None else c.name in key,
            path=c.path,
            length=lengths.get(c.name),
        )
        for c in columns
        if c.native_filter_type is None and c.data_type
    ]


def _answer(proposal: Proposal) -> TextProposalType:
    ticked = set(proposal.ticked)
    return TextProposalType(
        status=SAMPLED,
        columns=[
            TextColumnProposalType(
                name=j.column,
                prose=j.prose,
                ticked=j.column in ticked,
                reason=j.reason,
                values=j.values,
                words=j.words,
                different=j.different,
                found=j.found,
            )
            for j in proposal.columns
        ],
        key=list(proposal.key),
        suggested_key=proposal.suggested_key,
        updates_followed=proposal.updates_followed,
        suggested_timestamp=proposal.suggested_timestamp,
    )


async def text_proposal(
    source_id: str, schema_name: str, table_name: str, key: Sequence[str] | None = None
) -> TextProposalType:
    """What registering ``table_name`` proposes for its text: one read of the table, judged by the
    org's classification kinds. ``key``: the key the registration declares; None takes the one the
    source declares. A source that cannot be read raises, as does a table its catalog lists no
    column of (:class:`NoColumnsListed`)."""
    from provisa.api.admin.schema_query import resolve_available_columns_metadata
    from provisa.api.app import state
    from provisa.core.secrets_store import bound_to_request_org
    from provisa.core.source_type_descriptor import descriptor
    from provisa.discovery.text_sample import catalog_lengths, read_sample
    from provisa.federation.registry_view import registered_sources
    from provisa.profiler.classifications import org_kinds
    from provisa.sources.applications import prose_is_sampled

    source_type = state.source_types.get(source_id)
    if source_type is None:  # a view: its rows are its definition's, whose tables are tagged
        return TextProposalType(status=NOT_READ)
    if not prose_is_sampled(source_type):
        return TextProposalType(status=SOURCE_DECLARES)
    source = next((s for s in await registered_sources(state) if s.id == source_id), None)
    if source is None:  # a source Provisa seeds itself
        return TextProposalType(status=NOT_READ)
    if key is None:
        declared = await registration_keys(
            SimpleNamespace(source_id=source_id, schema_name=schema_name, table_name=table_name)
        )
        key = declared.primary_key if declared is not None and declared.primary_key else None
    listed = await resolve_available_columns_metadata(source_id, schema_name, table_name)
    if not listed:
        raise NoColumnsListed(source.username, source_id, schema_name, table_name)
    columns = _sampled(
        listed,
        key,
        await catalog_lengths(
            state.source_pools.now("registration reads declared lengths"),
            source_type,
            source_id,
            schema_name,
            table_name,
        ),
    )
    async with bound_to_request_org():  # REQ-1695: its password resolves in the org's vault
        sample = await read_sample(
            state, source, schema_name, table_name, sampled_columns(columns, table_name)
        )
    if sample is None:
        return TextProposalType(status=NOT_READ)
    kinds = await org_kinds(await _get_pool())
    return _answer(
        propose(
            columns,
            sample,
            table_name,
            kinds,
            updates_followed=descriptor(source_type).change_feed,
        )
    )


async def registered_proposal(input: TableInput) -> TextProposalType:
    """The proposal a registration is answered, on the key it declared or its source declares. The
    table is registered by now: a sample that cannot be read is answered as failed, with why,
    beside the registration's success."""
    declared = [c.name for c in input.columns if c.is_primary_key]
    try:
        return await text_proposal(
            input.source_id, input.schema_name, input.table_name, declared or None
        )
    except Exception as exc:
        log.exception("text sample of %s.%s failed", input.schema_name, input.table_name)
        return TextProposalType(status=FAILED, error=str(exc))


# -- the tags a registration states ----------------------------------------------------------------


def stated_tags_refusal(input: TableInput) -> MutationResult | None:
    """Why the tags ``input`` states may not be registered with it, or None: they are the text
    tags, and every other is assignTag's."""
    for column in input.columns:
        for tag_id in column.tags or ():
            if tag_id not in TEXT_TAGS:
                return MutationResult(
                    success=False,
                    message=(
                        f"Column {column.name!r}: a registration states {' and '.join(TEXT_TAGS)} "
                        f"only; assignTag puts {tag_id!r} on it"
                    ),
                    code="schema.registration_tag",
                    params={"table": input.table_name, "column": column.name, "tag": tag_id},
                )
    return None


async def apply_stated_tags(
    conn: "Connection", table_id: int, input: TableInput
) -> MutationResult | None:
    """Put the tags ``input`` states on the registered table's columns, each as assignTag puts it
    (a person's, REQ-2141), or answer the first refusal."""
    from provisa.api.admin.schema_mutation import store_tag_assignment
    from provisa.core.models import TagAssignment
    from provisa.core.repositories import tag as tag_repo

    for column in input.columns:
        for tag_id in column.tags or ():
            row = await tag_repo.get(conn, tag_id)
            assert row is not None, tag_id  # a system tag, seeded with the org
            refused = await store_tag_assignment(
                conn,
                TagAssignment(
                    tag_id=tag_id,
                    object_type="column",
                    table_id=table_id,
                    column_name=column.name,
                ),
                row,
            )
            if refused is not None:
                return refused
    return None
