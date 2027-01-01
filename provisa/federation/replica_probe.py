# Copyright (c) 2026 Kenneth Stott
# Canary: 6f5643f8-36fa-4cd6-8b66-c59ab6c6cc8d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A freshness-gated source's probe, asked for its replica (REQ-855, REQ-860).

A source whose reads are gated on ``probe`` or ``ttl_probe`` is judged by its probe at the read. The
build of a replica of it asks the probe just before it reads the source and keeps the token with the
copy (``replica_state.source_token``); a read past its tolerance asks again, and the same token says
the copy still holds what the source holds (``query_residency.ensure_resident``).

The token kept is the copy's own, never the event loop's baseline
(``node_freshness_state.probe_token``, ``events.probe_baseline``): that one is kept only where an
event loop polls the table, and a gated read asks the probe of a table no loop polls too (one under
``probe`` with no cache_ttl).
"""

# Requirements: REQ-855, REQ-860, REQ-982

from __future__ import annotations

import logging
from typing import Any

from provisa.core.read_refusal import FreshnessUnknown

log = logging.getLogger(__name__)

#: The change signals whose freshness predicate asks a probe (``source_gate.source_strategy``).
PROBE_SIGNALS = frozenset({"probe", "ttl_probe"})


def gated_by_probe(source: Any, table: Any) -> bool:
    """Whether reads of ``table`` are gated on its probe (REQ-860)."""
    from provisa.freshness.source_gate import reads_gated

    signal = table.change_signal if table.change_signal is not None else source.change_signal
    return signal in PROBE_SIGNALS and reads_gated(source, table)


async def source_token(state: Any, source: Any, table: Any, sources: list[Any]) -> str | None:
    """What ``table``'s probe answers now: the probe its event-loop node is polled with. None
    when the table is not probed, or its probe gave no token; a probe that fails gives none
    (REQ-857, REQ-982: the source cannot produce a token this call, and its reads degrade to the
    TTL), which is logged with its cause. ``sources`` are the org's registered sources, whose
    vault a source's own adapter is asked under. Raises FreshnessUnknown where the command that
    answers for the table could not (REQ-858): that is no reason to ask for a build."""
    from provisa.events.app_wiring import (
        build_adapter_loaders,
        make_probe_scalar,
        make_source_probe,
    )
    from provisa.events.boot import table_probe_factory
    from provisa.federation.residency import resolve_landing_args

    engine = state.federation_engine
    args = resolve_landing_args(source, table, platform=engine.engine.backend.dialect)
    if args.change_signal not in PROBE_SIGNALS:
        return None  # the table's own signal, in place of its source's, asks no probe
    probe = table_probe_factory(
        source,
        table,
        args,
        probe_scalar=make_probe_scalar(state, engine),
        loader_probe=make_source_probe(state, build_adapter_loaders(state, engine), sources)(
            source, table
        ),
    )()
    try:
        return await probe()
    except FreshnessUnknown:
        raise
    except Exception as failed:  # allow-ble: REQ-857: a probe that fails is one with no token, whatever its transport raised; logged with its cause, and the read asks for a build
        log.warning(
            "freshness probe of %s.%s.%s failed, so it gives no token: %s",
            source.id,
            table.schema_name,
            table.table_name,
            failed,
        )
        return None
