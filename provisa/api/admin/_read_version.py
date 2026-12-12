# Copyright (c) 2026 Kenneth Stott
# Canary: b47c9e15-0d3a-4f82-8c66-19fa52d07e3b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""How the admin API refuses an update made without the version its editor read, or against a
version that is no longer the stored one (REQ-2307): by name, with what changed since, as far as
the caller may read it (REQ-2152, REQ-1134)."""

# Requirements: REQ-2307, REQ-2152, REQ-1134

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from provisa.api.admin.types import MutationResult, TableInput

if TYPE_CHECKING:
    from provisa.core.object_version import Change, StaleVersion


def version_missing(input: TableInput) -> MutationResult:
    """The refusal of an update that names no version."""
    return MutationResult(
        success=False,
        message=(
            f"Table {input.table_name!r} was not saved: the update does not say which version of "
            "the table it changes. Read the table and send its version back."
        ),
        code="schema.version_missing",
        params={"table": input.table_name},
    )


def removed_table(input: TableInput) -> MutationResult:
    """The refusal of an update of a table removed since its editor read it."""
    return MutationResult(
        success=False,
        message=f"Table {input.table_name!r} was not saved: it was removed after you opened it.",
        code="schema.version_removed",
        params={"table": input.table_name},
    )


def stale_table(info: Any, input: TableInput, stale: "StaleVersion") -> MutationResult:
    """The refusal of an update of a table changed since its editor read it. What changed is named
    but for what the caller is not shown: a column it is not served, and, without
    ``view_governance``, who reads or writes and what is masked. Those are said only to exist when
    nothing else changed."""
    from provisa.api.admin._hiding_guard import GOVERNANCE_FIELDS
    from provisa.api.admin.capabilities import has_capability
    from provisa.api.admin.catalog_scope import catalog_scope

    served = catalog_scope(info).columns(int(stale.key))
    # A column the caller read and another editor removed is served to nobody now.
    read = {c.name for c in input.columns}
    governance = has_capability(info, "view_governance")

    def shown(change: "Change") -> bool:
        if change.part == "column" and served is not None and change.name not in served | read:
            return False
        governs = change.part == "write_grant" or change.field in GOVERNANCE_FIELDS
        return governance or not governs

    changed = [str(c) for c in stale.changes if shown(c)]
    if not changed:
        return MutationResult(
            success=False,
            message=(
                f"Table {input.table_name!r} was not saved: someone changed it after you opened "
                "it, in settings you cannot read. Make your change again on the table as it is now."
            ),
            code="schema.version_stale_unread",
            params={"table": input.table_name},
        )
    return MutationResult(
        success=False,
        message=(
            f"Table {input.table_name!r} was not saved: someone changed it after you opened it "
            f"({', '.join(changed)}). Make your change again on the table as it is now."
        ),
        code="schema.version_stale",
        params={"table": input.table_name, "changed": ", ".join(changed)},
    )
