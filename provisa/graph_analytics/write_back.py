# Copyright (c) 2026 Kenneth Stott
# Canary: 4d1f7b0a-6c2e-4f95-8a37-b9e05c81d264
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An algorithm's result written onto the nodes it ran over (REQ-2448): ``gds.<algorithm>.write``.

Each node's value is set by a Cypher ``SET`` run as the caller through the path every Cypher write
of its graph session takes, so the property is held in the session, read back by its statements,
gone when it ends (REQ-2176), and the statement is in the session's script (REQ-2446). Nothing is
written to a source: a property a projected label's table declares is refused by name.
"""

# Requirements: REQ-2448, REQ-2446, REQ-2176

from __future__ import annotations

from typing import Any

from provisa.api.errors import ApiError
from provisa.graph_analytics import catalog, nodes, projection


def refuse_unless_writing(procedure: str) -> None:
    """Refused by name unless the caller's graph session is bound for a statement that writes: one
    only checked or drawn holds it for reading."""
    if not catalog.bound_session().exclusive:
        raise ApiError(
            400,
            "gds.write_in_a_read",
            f"{procedure} writes to the graph session: run it as a Cypher statement on the Cypher "
            "page, over HTTP or over Bolt",
            procedure=procedure,
        )


def _refuse_governed(state: Any, role: str, procedure: str, prop: str, labels: set[str]) -> None:
    """Refused by name where ``prop`` is a node's built-in key or a column a table of ``labels``
    declares: a SET of one writes the source."""
    from provisa.ephemeral.props import _governed_property  # pyright: ignore[reportPrivateUsage]
    from provisa.gql.select_builder import NODE_KEY_PROPERTY

    declaring = sorted(
        nm.label
        for nm in projection.caller_graph(state, role).nodes.values()
        if nm.label in labels and _governed_property(nm, prop)
    )
    if declaring or prop == NODE_KEY_PROPERTY:
        raise ApiError(
            400,
            "gds.write_property_governed",
            f"{procedure}: writeProperty `{prop}` is a property of the model"
            f"{f' ({", ".join(declaring)})' if declaring else ''}: the result is held in the "
            "graph session, under a name the model does not use",
            procedure=procedure,
            property=prop,
            labels=declaring,
        )


async def write(
    state: Any, role: str, procedure: str, prop: str, values: dict[int, float | int]
) -> int:
    """Each of ``values`` (node id -> value) set as ``prop`` on its node; how many were set. A node
    the caller no longer reads is passed over."""
    from provisa.cypher.counters import counting_apart
    from provisa.cypher.parser import CypherParseError

    asked = nodes.statements_for(state, role, await nodes.identities_of(state, values))
    _refuse_governed(state, role, procedure, prop, {a.label for a in asked if not a.own})
    with counting_apart() as counted:
        for some in asked:
            # Two lists of scalars and an index, not a list of maps: a source's own driver binds
            # no map. The ids are tested apart, so only their nodes are read.
            try:
                await projection.read(
                    state,
                    role,
                    f"UNWIND range(0, size($ids) - 1) AS i MATCH ({some.pattern}) "
                    f"WHERE id(n) IN $ids AND id(n) = $ids[i] "
                    f"SET n.{projection.quoted(prop)} = $values[i]",
                    {"ids": some.ids, "values": [values[i] for i in some.ids]},
                )
            except CypherParseError as exc:  # the session's bounds (REQ-1926)
                raise ApiError(
                    400, "gds.write_refused", f"{procedure}: {exc}", procedure=procedure
                ) from exc
    return counted.properties_set
