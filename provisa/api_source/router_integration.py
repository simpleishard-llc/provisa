# Copyright (c) 2026 Kenneth Stott
# Canary: a193053c-3aee-46af-8c37-69f4366b965b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the COPYRIGHT holder.

"""Routing integration for API sources (Phase U).

Flow: check the engine cache → hit? return cache reference → miss? call API
→ flatten → materialize → schedule TTL DROP → return rows.

Phase 2 SQL (WHERE/ORDER BY/LIMIT) is applied by the caller via rewrite_from_cache().
"""

# Requirements: REQ-119, REQ-295, REQ-297, REQ-298, REQ-299, REQ-318

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import logging
import secrets

from provisa.core.environments import active_org_schema
from provisa.api_source.caller import AnswerCut, answer_cut_warning, answer_rows
from provisa.core.statement_warnings import warn
from provisa.api_source.models import ApiEndpoint, ApiSource, ApiSourceType
from provisa.api_source import engine_cache as _engine_cache
from provisa.api_source.engine_cache import (
    CacheLocation,
    cache_table_name,
    table_exists,
)
from provisa.otel_compat import get_tracer as _get_tracer
from provisa.otel_compat import stage as _stage

log = logging.getLogger(__name__)
_tracer = _get_tracer(__name__)

#: In-flight cache-miss fetches: keyed by (catalog, schema, cache_table_name).
#: A concurrent cold read of the same whole-table endpoint awaits the in-flight
#: Future instead of calling the API a second time (single-flight coalescing).
_inflight: dict[tuple[str, str, str], asyncio.Future] = {}


@dataclass
class QueryResult:  # REQ-318
    rows: list[dict]
    from_cache: bool
    cache_table: str  # the table this statement reads its answer from
    # The call stopped at the endpoint's max_pages with more to read: the rows are not the
    # whole answer, and its cache table is this statement's own, never found by another.
    cut: AnswerCut | None = field(default=None)


async def _apply_cache_promotions(
    loc: CacheLocation, tbl: str, endpoint: ApiEndpoint
) -> None:  # REQ-119
    """Run JSONB→generated-column promotion DDL on the PG-backed api-cache table (REQ-119)."""
    from provisa.api.app import state
    from provisa.api_source.promotions import apply_promotions

    # The DDL runs on a connection to the Postgres store itself: schema-qualified, no catalog.
    target = _engine_cache._table_ref(loc, tbl, "postgres", with_catalog=False)
    assert state.tenant_db is not None
    async with state.tenant_db.acquire() as pgc:
        await apply_promotions(pgc, target, endpoint.promotions, cast_source=True)


def is_api_source(source_id: str, source_types: dict[str, str]) -> bool:  # REQ-295, REQ-297
    """Check if a source_id corresponds to an API source type."""
    stype = source_types.get(source_id, "")
    return stype in {e.value for e in ApiSourceType}


async def handle_api_query(  # REQ-119, REQ-295, REQ-297, REQ-298, REQ-299, REQ-318, REQ-698
    endpoint: ApiEndpoint,
    params: dict,
    engine,
    source: ApiSource | None = None,
    *,
    ttl: int,
    loc: CacheLocation | None = None,
    org_id: str = "default",
) -> QueryResult:
    """Execute an API query with the engine cache, under the table's resolved ``ttl``
    (``api.data.materialization.landing_ttl``, REQ-1986).

    1. Derive stable table name from source + path + native params
    2. If table exists in the engine: return cache reference (phase 2 SQL applied by caller).
       A TTL of 0 keeps nothing, so no cache is looked for.
    3. On miss: call API → flatten → return the rows; the caller stores them
    """
    # REQ-318: the endpoint's default parameters (the values that make its whole collection,
    # from the spec at registration) under what the statement binds — as every other
    # whole-collection read (replica_read, events.source_loader) calls it.
    params = {**endpoint.default_params, **params}
    with _stage(_tracer, "api_source.handle_api_query") as span:
        span.set_attribute("api_source.source_id", endpoint.source_id)
        span.set_attribute("api_source.table", endpoint.table_name)

        tbl = cache_table_name(endpoint.source_id, endpoint.table_name, params)

        if loc is None:
            # REQ-1730: an engine with no cache catalog of its own (Trino) caches in the catalog
            # it reads the source through (state.source_catalogs; openapi is REQ-826
            # materialize_only) — engine_cache.cache_location's rule.
            from provisa.api.app import state as _state

            _cc = getattr(source, "cache_catalog", None) if source else None
            _default_cs = active_org_schema(org_id, "_api_cache")  # REQ-1623
            _cs = getattr(source, "cache_schema", _default_cs) if source else _default_cs
            # Resolved through the module, not a from-import binding: a from-import taken while a
            # test patches engine_cache.cache_location captures the patch permanently, since this
            # module is first imported lazily from inside the patched block.
            loc = _engine_cache.cache_location(
                endpoint.source_id,
                _cc,
                _cs,
                engine=engine,
                source_catalog=_engine_cache.source_read_catalog(_state, endpoint.source_id),
            )

        _hit = ttl != 0 and await table_exists(engine, loc, tbl, ttl=ttl)
        if _hit:
            log.info("[API CACHE] hit — %s.%s.%s", loc.catalog, loc.schema, tbl)
            span.set_attribute("api_source.cache_hit", True)
            return QueryResult(rows=[], from_cache=True, cache_table=tbl)

        span.set_attribute("api_source.cache_hit", False)

        # Single-flight coalescing: a concurrent cold read of the same cache-table key awaits
        # the first in-flight fetch's result instead of calling the API a second time.
        _inflight_key = (loc.catalog, loc.schema, tbl)
        existing = _inflight.get(_inflight_key)
        if existing is not None:
            try:
                result = await asyncio.shield(existing)
            except Exception:
                pass  # first fetch failed; fall through to try our own
            else:
                return result

        # Cache miss: the endpoint's call, through its source's contract (REQ-1756)
        from provisa.api_source.contract import call_endpoint

        if source is None:
            raise ValueError(f"API table {endpoint.table_name!r}: its source is not registered")

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        _inflight[_inflight_key] = fut
        try:
            answer = await call_endpoint(endpoint, source, params)
            all_rows, cut = answer_rows(endpoint, answer)
            if cut is not None:
                # A cut answer is never cached as the call's answer: it lands under a name of
                # its own, which no later request looks up, and the statement carries the warning.
                warn(answer_cut_warning(endpoint.table_name, cut))
                tbl = cache_table_name(
                    endpoint.source_id,
                    endpoint.table_name,
                    {**params, "__cut__": secrets.token_hex(8)},
                )

            # The rows are returned and not written here: the statement that asked stores them
            # once, under the columns it reads (api.data.materialization). Writing them here as
            # well put the same rows in the same table twice, and under this endpoint's parameter
            # columns too, which the statement's own write does not carry.
            result = QueryResult(rows=all_rows, from_cache=False, cache_table=tbl, cut=cut)
            if not fut.done():
                fut.set_result(result)
            return result
        except BaseException as exc:
            if not fut.done():
                fut.set_exception(exc)
            raise
        finally:
            _inflight.pop(_inflight_key, None)
