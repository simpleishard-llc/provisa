# Copyright (c) 2026 Kenneth Stott
# Canary: 883c0718-fafd-4982-946d-e713e8763837
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What the Sources form needs to know of a source kind before anything is saved.

Each fact is a rule the server owns; the form asks rather than keep its own list of kinds:

- ``cache_ttl_required``: a source of the kind must state its Cache TTL itself (REQ-1907,
  ``_landing_ttl.source_states_the_clock``);
- ``sentinel_path``: a source of the kind can have a sentinel marker (REQ-1148,
  ``events.sentinel_probe.applies_to``);
- ``tables_land``: every table of a source of the kind is served from a replica under the
  engine bound here, so a table registered under a ttl signal needs a Cache TTL, its own or
  its source's (REQ-1907, ``_landing_ttl.kind_lands``);
- ``live_only``: the kind is live-only -- its tables are read live, never replicated, so no
  replication setting is offered (REQ-2000, ``core.source_registry.is_live_only``).

And, of every kind at once, the reach the form's type list is gated and annotated by (REQ-947):
the engine serving the bound org and what each engine reads live or from a replica -- none of
the engine settings, which are the platform's (``/admin/federation-engine``).
"""

# Requirements: REQ-1907, REQ-1148, REQ-2000, REQ-2492
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from provisa.api.admin._landing_ttl import kind_lands, source_lands, source_states_the_clock
from provisa.api.admin.capabilities import require_capability_request
from provisa.core.source_registry import is_live_only
from provisa.events import sentinel_probe

router = APIRouter(prefix="/admin/source-kinds", tags=["admin"])


@router.get("")
async def source_reach(request: Request) -> dict:
    """The engine serving the bound org, and each engine's reach faces (REQ-947): every kind it
    reads in place (``live_source_types``), every code kind it reads in place in dev mode alone,
    its built sources landed or refused (``dev_live_source_types``, REQ-2267), those refused for
    want of the identity directory (``identity_gated_source_types``), and every kind it reaches at
    all (``reachable_source_types``). An engine whose driver library is absent answers with
    ``unavailable`` naming it and no reach; the others are unaffected."""
    require_capability_request(request, "source_registration")
    from provisa.api.app import state
    from provisa.federation.engine import engine_registry

    return {
        "engine": state.federation_engine.selected_key,
        "engines": [
            {
                "key": e["key"],
                "label": e["label"],
                "live_source_types": e["live_source_types"],
                "dev_live_source_types": e["dev_live_source_types"],
                "identity_gated_source_types": e["identity_gated_source_types"],
                "reachable_source_types": e["reachable_source_types"],
                "source_type_reach": e["source_type_reach"],
                "unavailable": e["unavailable"],
            }
            for e in engine_registry()
        ],
    }


@router.get("/{kind}")
async def source_kind(request: Request, kind: str) -> dict:
    """What the source form asks of a kind, ``reach`` and ``push_cadence`` included (REQ-2492):
    its reach label on the bound engine (absent when the engine does not reach it) and the
    setting shown as a pushed kind's cadence in place of freshness."""
    require_capability_request(request, "source_registration")
    from provisa.api.app import state
    from provisa.federation.engine import push_cadence, source_type_reach

    return {
        "reach": source_type_reach(state.federation_engine.selected_key).get(kind),
        "push_cadence": push_cadence(kind),
        "cache_ttl_required": source_states_the_clock(kind),
        "sentinel_path": sentinel_probe.applies_to(kind),
        "tables_land": kind_lands(kind),
        "live_only": is_live_only(kind),
    }


@router.get("/{kind}/sources/{source_id}")
async def source_tables_land(request: Request, kind: str, source_id: str) -> dict:
    """Whether the tables of source ``source_id`` (of ``kind``) are served from a replica under the
    engine bound here, by the source's mode and the attach rule (REQ-2267): the Register Table
    form asks for a Cache TTL by this."""
    require_capability_request(request, "source_registration")
    from provisa.api.app import state
    from provisa.codesource.attach import mapping_of

    try:
        mapping = mapping_of(state, source_id)
    except KeyError:
        raise HTTPException(status_code=404, detail=f"source {source_id!r} is not registered")
    return {"tables_land": source_lands(kind, mapping)}
