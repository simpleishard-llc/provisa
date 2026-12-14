# Copyright (c) 2026 Kenneth Stott
# Canary: 9b4e2d71-6c38-4f05-a1e9-2d7f5c8b0e64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The keys a table's source declares, read for the table's registration (REQ-2170)."""

from __future__ import annotations

from typing import Any

from provisa.core.canonical_mail import key_columns
from provisa.core.models import SourceType
from provisa.discovery.declared_keys import DeclaredKeys, declared_keys
from provisa.federation import jira
from provisa.federation.servicenow import RECORD_KEY

#: The source types whose mail tables are the canonical ones.
MAIL_SOURCES = frozenset({SourceType.google_workspace.value, SourceType.microsoft_365.value})


async def registration_keys(model: Any) -> DeclaredKeys | None:
    """What ``model``'s source declares of its keys, over the source's pooled driver; None when
    the source is not read here (no driver for it in this process, a kind with no reader, or a
    built-in source such as the derived views')."""
    from provisa.api.app import state

    source_type = state.source_types.get(model.source_id)
    if source_type is None:
        return None
    if source_type in MAIL_SOURCES:
        # REQ-1923: a canonical mail table's key is canonical, as its columns are. However the
        # table is registered its rows are told apart by it, which search by meaning needs.
        return DeclaredKeys(primary_key=key_columns(model.table_name))
    if source_type == SourceType.jira.value:
        # REQ-2069: every form's primary key is its key column, however the form is registered.
        return DeclaredKeys(primary_key=jira.PRIMARY_KEY)
    if source_type == SourceType.servicenow.value:
        # REQ-1954, REQ-2282: every record of the instance has its own, and a table whose rows
        # are not told apart is not searched by meaning.
        return DeclaredKeys(primary_key=(RECORD_KEY,))
    return await declared_keys(
        state.source_pools, source_type, model.source_id, model.schema_name, model.table_name
    )
