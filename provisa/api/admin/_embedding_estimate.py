# Copyright (c) 2026 Kenneth Stott
# Canary: 3b8e1f52-9c4d-4a07-8e6b-d2f5a1c7e936
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2282 (amended 2026-12-12, ESTIMATE): what embedding the ticked or tagged columns of a table
would take, as the registration form shows it beside them: how many texts, about how long the
first run takes, what it costs when the model's price is set, and the embedding service the text
goes to.

The texts are counted by one bounded read of the table (``discovery.text_sample.count_texts``); a
table with more rows than the bound is sized by its source's own statistic and says so. The rate is
the one the refreshes by the org's model measured (``vector.text_runtime.embedding_rate``), or the
stated assumption before any has.
"""

# Requirements: REQ-2282

from __future__ import annotations

import math
from collections.abc import Sequence
from urllib.parse import urlsplit

from provisa.api.admin.types import EmbeddingColumnEstimateType, EmbeddingEstimateType

#: About how many characters of prose one input token of an embedding model holds: the rule of
#: thumb the hosted services state for English. The tokens, and so the cost, are said to be about.
CHARACTERS_PER_TOKEN = 4

COUNTED = "counted"
ESTIMATED = "estimated"  # the source's own estimate of its rows: counting them would be slow
MORE_THAN = "more_than"  # more rows than the bound, and the source keeps no estimate
NOT_READ = "not_read"
NO_MODEL = "no_model"


def _tokens(texts: int, characters: int, counted: int) -> int:
    """About how many input tokens ``texts`` texts make, at the characters a text of the
    ``counted`` ones held."""
    if counted == 0:
        return 0
    return math.ceil(texts * (characters / counted) / CHARACTERS_PER_TOKEN)


def columns_of(
    texts: dict[str, int], characters: dict[str, int], rows: int, scale_to: int | None
) -> list[EmbeddingColumnEstimateType]:
    """Each column's texts and tokens as ``rows`` rows counted them; ``scale_to``: the rows the
    table holds by its source's estimate, at the share of those counted that held a text."""
    out = []
    for name, held in texts.items():
        total = held if scale_to is None else round(scale_to * held / rows)
        out.append(
            EmbeddingColumnEstimateType(
                name=name, texts=total, tokens=_tokens(total, characters[name], held)
            )
        )
    return out


async def embedding_estimate(
    source_id: str, schema_name: str, table_name: str, columns: Sequence[str]
) -> EmbeddingEstimateType:
    """What embedding ``columns`` of ``table_name`` would take with the org's embedding model."""
    from provisa.api.app import state
    from provisa.api.mcp.tools import enabled_embedding_model
    from provisa.core.secrets_store import bound_to_request_org
    from provisa.discovery.text_sample import COUNT_BOUND, count_texts, row_statistic
    from provisa.federation.registry_view import registered_sources
    from provisa.sources.applications import prose_is_sampled
    from provisa.vector.text_runtime import embedding_rate

    model = await enabled_embedding_model(state)
    if model is None:
        return EmbeddingEstimateType(status=NO_MODEL)
    rate = await embedding_rate(state, model.id)
    about = {
        "per_second": rate.per_second,
        "rate_measured": rate.measured,
        "price_per_million_tokens": model.price_per_million_tokens,
        "model": model.id,
        "service": model.provider,
        "service_host": None if model.base_url is None else urlsplit(model.base_url).hostname,
    }
    source_type = state.source_types.get(source_id)
    # An application is read through its service a page at a time, so counting its rows would
    # itself be slow, and it keeps no estimate of them registration can read. A view's rows are its
    # definition's.
    if source_type is None or not prose_is_sampled(source_type) or not columns:
        return EmbeddingEstimateType(status=NOT_READ, **about)
    source = next((s for s in await registered_sources(state) if s.id == source_id), None)
    if source is None:  # a source Provisa seeds itself
        return EmbeddingEstimateType(status=NOT_READ, **about)
    async with bound_to_request_org():  # REQ-1695: its password resolves in the org's vault
        counted = await count_texts(state, source, schema_name, table_name, list(columns))
        if counted is None:
            return EmbeddingEstimateType(status=NOT_READ, **about)
        if not counted.bounded:
            listed = columns_of(counted.texts, counted.characters, counted.rows, None)
            return EmbeddingEstimateType(status=COUNTED, columns=listed, **about)
        rows = await row_statistic(state, source, schema_name, table_name)
    # A statistic at or under the bound is stale: more rows than it says were just counted.
    if rows is None or rows <= COUNT_BOUND:
        listed = columns_of(counted.texts, counted.characters, COUNT_BOUND, None)
        return EmbeddingEstimateType(status=MORE_THAN, columns=listed, bound=COUNT_BOUND, **about)
    listed = columns_of(counted.texts, counted.characters, counted.rows, rows)
    return EmbeddingEstimateType(status=ESTIMATED, columns=listed, **about)
