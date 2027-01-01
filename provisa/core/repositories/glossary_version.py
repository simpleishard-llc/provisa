# Copyright (c) 2026 Kenneth Stott
# Canary: 8d0b6f3e-27c9-4a51-b8e4-95f1c3a7d260
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The version of the glossary as a read of its terms' groundings finds it (REQ-2403): what a
structure built from the terms (SPARQL's vocabulary) is kept under, so it answers until the
glossary changes and no request after that.

The database says it, never this process: one statement reads the ``model`` stamp, which every
write to a model table advances (``provisa.core.config_stamp``), and the stored row versions of
each glossary table, which no stamp covers. A row's place and the transaction that wrote it
(``ctid``, ``xmin``) are new with each insert and update, so a table's versions differ after any
committed write to it, and are never those of an earlier state again."""

# Requirements: REQ-2403, REQ-2135

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import text

from provisa.core.config_stamp import MODEL
from provisa.core.meta_rls import current_meta_tenant
from provisa.core.schema_org import (
    glossary_term_commands,
    glossary_term_domains,
    glossary_term_edges,
    glossary_term_experts,
    glossary_term_refs,
    glossary_term_value_refs,
    glossary_terms,
)

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: The tables a term's grounding is read from (``glossary.vocabulary_refs``,
#: ``glossary.object_key_targets``) that no write advances the ``model`` stamp for.
GLOSSARY_TABLES: tuple[str, ...] = tuple(
    table.name
    for table in (
        glossary_terms,
        glossary_term_refs,
        glossary_term_value_refs,
        glossary_term_edges,
        glossary_term_domains,
        glossary_term_experts,
        glossary_term_commands,  # REQ-2178
    )
)

_ROWS = ", ".join(
    "(SELECT concat(count(*), ':', sum(hashtextextended(concat(ctid, ' ', xmin), 0))) "
    f"FROM {table}) AS {table}"
    for table in GLOSSARY_TABLES
)
_VERSION = text(f"SELECT stamp, {_ROWS} FROM config_stamp WHERE kind = :kind")


async def glossary_version(conn: "Connection") -> tuple[int | str | None, ...]:
    """The glossary's version on ``conn``'s plane, and the tenant whose rows are read of it
    (REQ-828, ``meta_rls``). Read before what is built under it: a write
    committed in between is then in what was built, and the next read finds another version."""
    found = await conn.execute_core(_VERSION.bindparams(kind=MODEL))
    return (current_meta_tenant(), *found.one())
