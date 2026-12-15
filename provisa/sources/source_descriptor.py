# Copyright (c) 2026 Kenneth Stott
# Canary: a0c1c123-9259-4a97-bb35-f1a1a696e19c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The Supabase ``wrappers`` source types (REQ-1871/1874): each registrable, reached by no
connector, dialect or driver yet (REQ-2251), and which columns of their tables are prose
(REQ-2282)."""

# Requirements: REQ-2251, REQ-2282

# Requirements: REQ-2251
from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any

from provisa.core.registration_tags import SuppliedTags, declared_prose
from provisa.core.source_type_descriptor import SourceDescriptor

#: REQ-2282: the columns that are prose, by source type and then by table, as the wrapper's own
#: table list names them (recorded in tests/fixtures/app_schemas/wrappers.json). An application
#: that is not here has none, and says why in ``provisa.sources.applications``.
PROSE: Mapping[str, Mapping[str, tuple[str, ...]]] = MappingProxyType(
    {
        "clerk": {"billing_plans": ("description",)},
        "gravatar": {"profiles": ("description",)},
        "hubspot": {"tickets": ("subject",)},
        "orb": {"metrics": ("description",), "plans": ("description",)},
        "paddle": {
            "adjustments": ("reason",),
            "discounts": ("description",),
            "prices": ("description",),
            "products": ("description",),
        },
        "slack": {"messages": ("text",), "usergroups": ("description",)},
    }
)


def _prose_of(source_type: str) -> Callable[[Any, Any], SuppliedTags]:
    """The ``supplied_tags`` hook of ``source_type``: the prose columns :data:`PROSE` names of the
    table being registered are natural language (REQ-2282)."""
    prose = PROSE[source_type]

    def supplied_tags(table: Any, manifest: Any) -> SuppliedTags:  # no code: manifest is None
        return declared_prose(table, prose, table.table_name)

    return supplied_tags


DESCRIPTORS: tuple[SourceDescriptor, ...] = (
    SourceDescriptor("airtable", None, stub=True),
    SourceDescriptor("auth0", None, stub=True),
    SourceDescriptor("aws_cognito", None, stub=True),
    SourceDescriptor("dynamodb", None, stub=True),
    SourceDescriptor("firebase", None, stub=True),
    SourceDescriptor("logflare", None, stub=True),
    SourceDescriptor("s3_vectors", None, stub=True),
    SourceDescriptor("calcom", None, stub=True),
    SourceDescriptor("calendly", None, stub=True),
    SourceDescriptor("clerk", None, stub=True, supplied_tags=_prose_of("clerk")),
    SourceDescriptor("cloudflare_d1", None, stub=True),
    SourceDescriptor("gravatar", None, stub=True, supplied_tags=_prose_of("gravatar")),
    SourceDescriptor("hubspot", None, stub=True, supplied_tags=_prose_of("hubspot")),
    SourceDescriptor("infura", None, stub=True),
    SourceDescriptor("notion", None, stub=True),
    SourceDescriptor("orb", None, stub=True, supplied_tags=_prose_of("orb")),
    SourceDescriptor("paddle", None, stub=True, supplied_tags=_prose_of("paddle")),
    SourceDescriptor("slack", None, stub=True, supplied_tags=_prose_of("slack")),
)
