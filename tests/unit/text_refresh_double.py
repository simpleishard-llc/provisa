# Copyright (c) 2026 Kenneth Stott
# Canary: 91e4b7d2-6c05-4f83-b1a9-3d7e02c8f56a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A companion refreshed over rows a test holds in a list (REQ-2282): the rows as the pages
:func:`provisa.vector.text_refresh.refresh` reads, and the model as one that takes any batch."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence

from provisa.vector.providers import BatchLimits
from provisa.vector.text_embedding import Companion, KeyedText, Store
from provisa.vector.text_refresh import Asking, Embed, RefreshOutcome, Texts, refresh


def listed(rows: Sequence[KeyedText], *, page: int = 1000) -> Texts:
    """``rows`` as a column's texts, ``page`` of them at a time."""

    async def count() -> int:
        return len(rows)

    async def pages() -> AsyncIterator[list[KeyedText]]:
        for i in range(0, len(rows), page):
            yield list(rows[i : i + page])

    return Texts(count=count, pages=pages)


async def refresh_rows(
    store: Store,
    companion: Companion,
    rows: Sequence[KeyedText],
    model_id: str,
    dimensions: int,
    embed: Embed,
    *,
    now: str,
    shared: Sequence[Companion] = (),
) -> RefreshOutcome:
    """``companion`` brought up to ``rows``, one batch at a time."""
    asking = Asking(model_id, dimensions, embed, BatchLimits(texts=1000, tokens=None), at_once=1)
    return await refresh(store, companion, listed(rows), asking, now=lambda: now, shared=shared)
