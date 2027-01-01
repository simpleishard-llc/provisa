# Copyright (c) 2026 Kenneth Stott
# Canary: 4a1e70cb-53d8-4f9e-a06b-91d2f4e8c7b3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a table already IS, read off its registration (REQ-1443).

The registry has three kinds of tag. User tags are whatever an org decides to track. System tags
(``provisa.core.models.SYSTEM_TAGS``) are code-defined vocabulary a steward assigns. Derived tags
are neither assigned nor stored — they are computed here, every time, from the table's own
registration, which is what makes them safe to publish to an external catalog: a consumer reading
``data_quality`` off a table in DataHub is reading the same fact the scan runner reads.

The rules are deliberately narrow. Each one restates a decision already recorded somewhere else in
the model, so there is exactly one place to change it:

* ``fact`` / ``dimension`` — the star-schema role declared at registration (REQ-1320). The Cypher
  plane already turns this into a node label; the catalog gets the same fact under the same name.
* ``data_quality`` — a table on a checker source carrying a contract, which is precisely the shape
  :func:`provisa.dq.registration.apply_dq_registration` demands before it will derive the results
  schema. Its rows are check outcomes, so a consumer that treats them as business records is
  reading a scan log as if it were data.
* ``entity_links`` / ``library`` — a view Provisa generated for a domain: its entity links and
  entity edges, or its library documents and library sections. Each generator records what it
  registered (``registered_tables.generated_kind``, written by ``table_repo.record_generated_kind``
  and by nothing else), and the tag is read off that record, never the view's name: a person's
  view of a like name has no record and carries neither tag.
* ``parameterized`` — a table that is not read until a value is given for at least one of its
  parameters: :func:`provisa.core.parameters.required_parameters`, the rule by which every read is
  refused without them (REQ-1986). A table whose parameters are all optional does not carry it.
"""

# Requirements: REQ-1320, REQ-1443

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from provisa.core.parameters import required_parameters
from provisa.dq.contract import CHECKERS

# The modeling roles that name themselves as tags. Kept as a mapping rather than an identity check
# so a role that should NOT surface in the catalog can be dropped without touching the caller.
_ROLE_TAGS: dict[str, str] = {"fact": "fact", "dimension": "dimension"}

#: The kind of the key map of two domains (``entities.served.pair_table``, REQ-2281).
KEY_MAP_KIND = "entity_pairs"

#: REQ-1443 (amended 2026-12-23): the tag of each kind of view Provisa generates for a domain, by
#: the kind its generator records; None for a kind that carries none (an entity's hub, values and golden record).
GENERATED_KINDS: dict[str, str | None] = {
    "entity_hub": None,
    "entity_values": None,
    "entity_golden": None,
    KEY_MAP_KIND: "entity_links",
    "entity_links": "entity_links",
    "entity_edges": "entity_links",
    "library_documents": "library",
    "library_sections": "library",
}

#: The kinds that carry a tag, for the SQL surfaces that state this rule (``api._meta_views``).
TAGGED_KINDS: dict[str, str] = {k: tag for k, tag in GENERATED_KINDS.items() if tag is not None}


#: REQ-1443 (amended 2026-12-24): the tag of a table that requires a parameter.
PARAMETERIZED = "parameterized"


def generated_tag(generated_kind: str | None) -> str | None:
    """The tag of a view generated as ``generated_kind``; None for a table Provisa did not
    generate, or generated as a kind that carries none."""
    return None if generated_kind is None else GENERATED_KINDS[generated_kind]


def parameterized_tag(columns: Iterable[Any]) -> str | None:
    """The tag of a table with these registered ``columns`` where a read must give one of its
    parameters; None for a table read without any."""
    return PARAMETERIZED if required_parameters(columns) else None


def derived_tags_for_table(
    table: Mapping[str, Any], source_type: str | None, columns: Iterable[Any]
) -> tuple[str, ...]:
    """The derived tag ids that hold for one registered table, in registry order.

    ``table`` is a registered-table row or model dump — whatever the caller already has — and
    ``source_type`` is the type of the source it belongs to; ``columns`` are its registered
    columns, parameter columns among them. All are required rather than looked
    up here: the callers (the admin read path and the metadata-export builder) have already loaded
    the estate, and a second fetch would let this answer drift from the rows around it.
    """
    tags: list[str] = []
    role = table.get("modeling_role")
    if role in _ROLE_TAGS:
        tags.append(_ROLE_TAGS[role])
    if source_type in CHECKERS and table.get("dq_contract"):
        tags.append("data_quality")
    generated = generated_tag(table.get("generated_kind"))
    if generated is not None:
        tags.append(generated)
    parameterized = parameterized_tag(columns)
    if parameterized is not None:
        tags.append(parameterized)
    return tuple(tags)
