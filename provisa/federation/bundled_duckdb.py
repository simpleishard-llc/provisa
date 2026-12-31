# Copyright (c) 2026 Kenneth Stott
# Canary: 656d930d-41ea-4aa4-a7a6-e7ccd03d520d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An engine that reads files with the Calcite file adapter inside it (Trino's ``file`` catalog)
is given no Brotli Parquet file (CVE-2026-111497, ``file_source.parquet_brotli``)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from typing import Any


def reads_in_the_engine(engine: Any, source_type: str) -> bool:
    """Whether ``engine`` reads a source of the type with the adapter it holds itself."""
    from provisa.federation.strategy import engine_attaches
    from provisa.file_source.parquet_brotli import CHECKED_TYPES

    return (
        source_type in CHECKED_TYPES
        and engine_attaches(engine, source_type)
        and engine.connector_for(source_type).reads_with_bundled_duckdb
    )


def refuse_brotli_read_by(engine: Any, source: Any) -> None:
    """Raise ``ParquetRefused`` for a source whose files ``engine``'s own adapter is not given to
    read; nothing for a source it does not read with that adapter."""
    from provisa.file_source.parquet_brotli import refuse_brotli

    if reads_in_the_engine(engine, str(getattr(source.type, "value", source.type))):
        refuse_brotli(source, same_host=False)


async def refuse_brotli_on_engine(state: Any, source_ids: Iterable[str]) -> None:
    """Before a statement of the engine: :func:`refuse_brotli_read_by` for each of ``source_ids``.
    The check opens the files where a source's row says they are, so each is taken for the model
    the statement is governed by (REQ-1914): one moved since is refused, its files not opened."""
    engine = state.federation_engine.engine
    asked = {
        sid for sid in source_ids if reads_in_the_engine(engine, state.source_types.get(sid, ""))
    }
    if not asked:
        return
    from provisa.api.org_runtime import sources_of
    from provisa.federation.registry_view import registered_source
    from provisa.federation.source_vault import org_vault

    taken = [await registered_source(state, sid, sources_of(state)) for sid in sorted(asked)]
    sources = [source for source in taken if source is not None]  # None: withdrawn since
    async with org_vault(state, sources):
        for source in sources:
            await asyncio.to_thread(refuse_brotli_read_by, engine, source)
