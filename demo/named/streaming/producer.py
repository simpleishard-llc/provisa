# Copyright (c) 2026 Kenneth Stott
# Canary: 9a906516-5ff0-4977-9c96-59332d5f873c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
#
"""The streaming demo's live order feed: the `producer` service publishes a few orders a second
to the Kafka topic `orders`, one JSON object a message, for as long as it runs. Each order names
a product of the catalog (db/init.sql) and the region it was placed in; some regions buy more
than others, so the busiest regions change slowly and the answer has a shape.

A broker that loses its partition leadership (cloud-dev, 2026-11-29: the sandbox VM resumed from a
suspend) leaves a client retrying inside its sends for as long as it lives: each send is bounded
(SEND_TIMEOUT_S), and once none has been acknowledged for REBUILD_AFTER_S the client is stopped and a
new one built, which reads the broker's metadata afresh."""

from __future__ import annotations

import asyncio
import json
import os
import random
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from aiokafka import AIOKafkaProducer
from aiokafka.errors import KafkaError

BOOTSTRAP = os.environ["ORDERS_BOOTSTRAP"]
# Its name ends with the demo's suffix where the broker is shared (the sandbox tier's node).
TOPIC = "orders" + os.environ["TOPIC_SUFFIX"]
PER_SECOND = float(os.environ.get("ORDERS_PER_SECOND", "4"))
#: How long one send may wait for the broker's acknowledgement before it is counted failed.
SEND_TIMEOUT_S = 15.0
#: How long the feed goes with no send acknowledged before it gives up on its client and builds a
#: new one: well past a leader election, well short of the hours a stuck client retried.
REBUILD_AFTER_S = 60.0
#: The wait after a failed send or a client that would not start, before the next try.
RETRY_EVERY_S = 1.0

# How often each region orders, relative to the others; drifted a little every minute.
_WEIGHTS = {
    "na-east": 5.0,
    "na-west": 4.0,
    "eu-west": 3.5,
    "eu-central": 2.5,
    "apac": 3.0,
    "latam": 1.5,
}
_PRODUCTS = [1, 2, 3, 4, 5, 6, 7, 8]
_PRODUCT_WEIGHTS = [6, 2, 2, 1, 5, 3, 2, 3]


def _order() -> dict:
    regions = list(_WEIGHTS)
    return {
        "order_id": uuid.uuid4().hex,
        "product_id": random.choices(_PRODUCTS, _PRODUCT_WEIGHTS)[0],
        "region_id": random.choices(regions, [_WEIGHTS[r] for r in regions])[0],
        "quantity": random.choice([1, 1, 1, 2, 2, 3]),
        "ordered_at": datetime.now(timezone.utc).isoformat(),
    }


def _drift() -> None:
    for region in _WEIGHTS:
        _WEIGHTS[region] = max(0.5, _WEIGHTS[region] * random.uniform(0.85, 1.15))


async def _started(make: Callable[[], AIOKafkaProducer]) -> AIOKafkaProducer:
    producer = make()
    try:
        await asyncio.wait_for(producer.start(), SEND_TIMEOUT_S)
    except (KafkaError, asyncio.TimeoutError):
        # Not left behind half started: the next try builds its own.
        await _stopped(producer)
        raise
    return producer


async def _stopped(producer: AIOKafkaProducer) -> None:
    try:
        await asyncio.wait_for(producer.stop(), SEND_TIMEOUT_S)
    except (KafkaError, asyncio.TimeoutError) as failed:
        # The client is given up on either way; why its stop failed is said, not hidden.
        print(f"stopping the Kafka client failed: {failed!r}", flush=True)


async def feed(
    make: Callable[[], AIOKafkaProducer],
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Publish orders for as long as it runs, rebuilding the client (``make``) once no send has
    been acknowledged for REBUILD_AFTER_S."""
    producer: AIOKafkaProducer | None = None
    last_ok = clock()
    tick = 0
    while True:
        try:
            if producer is None:
                producer = await _started(make)
                print(
                    f"producing about {PER_SECOND:g} orders a second to {TOPIC} on {BOOTSTRAP}",
                    flush=True,
                )
            await asyncio.wait_for(
                producer.send_and_wait(TOPIC, json.dumps(_order()).encode()), SEND_TIMEOUT_S
            )
        except (KafkaError, asyncio.TimeoutError) as failed:
            quiet = clock() - last_ok
            print(f"send failed after {quiet:.0f}s with none acknowledged: {failed!r}", flush=True)
            if producer is not None and quiet > REBUILD_AFTER_S:
                print(
                    f"no send acknowledged for {quiet:.0f}s; building a new Kafka client",
                    flush=True,
                )
                await _stopped(producer)
                producer = None
                last_ok = clock()
            await sleep(RETRY_EVERY_S)
            continue
        last_ok = clock()
        tick += 1
        if tick % int(60 * PER_SECOND) == 0:
            _drift()
        await sleep(random.expovariate(PER_SECOND))


async def main() -> None:
    await feed(lambda: AIOKafkaProducer(bootstrap_servers=BOOTSTRAP))


if __name__ == "__main__":
    asyncio.run(main())
