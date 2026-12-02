# Copyright (c) 2026 Kenneth Stott
# Canary: 2d64fe15-bf31-46c0-a306-8d06b9e6326a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Waiting out a repository that rate-limits a download (HTTP 429 or 503 with Retry-After).

Standard library only, so the CI scripts that fetch a pinned artifact share it with the runtime
fetch. A refused attempt is waited out for the server's Retry-After (delay-seconds or an HTTP date),
for at most MAX_RETRIES retries and MAX_TOTAL_WAIT seconds in all; past either, or with no
usable Retry-After, RateLimited names the URL and the status.
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

#: Statuses a repository answers while asking the client to come back later.
RETRY_STATUSES = frozenset({429, 503})
MAX_RETRIES = 4
MAX_TOTAL_WAIT = 240.0


class RateLimited(Exception):
    """The repository kept rate-limiting the request, or named no wait to honour."""


def retry_after(value: str | None) -> int | None:
    """The seconds a Retry-After header asks to wait (delay-seconds or an HTTP date), rounded up;
    None when it names none."""
    if value is None:
        return None
    value = value.strip()
    if value.isdigit():
        return int(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        # RFC 9110 10.2.3: neither delay-seconds nor an HTTP date, so it names no wait; the
        # refusal says so rather than guessing one.
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0, math.ceil((when - datetime.now(timezone.utc)).total_seconds()))


class RateLimitWaiter:
    """One download's retry budget: call wait on each 429/503, then send the request again."""

    def __init__(
        self,
        url: str,
        *,
        max_retries: int = MAX_RETRIES,
        max_total_wait: float = MAX_TOTAL_WAIT,
    ) -> None:
        self.url = url
        self.max_retries = max_retries
        self.max_total_wait = max_total_wait
        self.retries = 0
        self.waited = 0.0

    def wait(self, status: int, header: str | None) -> None:
        seconds = retry_after(header)
        if seconds is None:
            raise RateLimited(
                f"{self.url}: HTTP {status}, the repository is rate-limiting and sent no usable "
                f"Retry-After ({header!r})"
            )
        if self.retries >= self.max_retries or self.waited + seconds > self.max_total_wait:
            raise RateLimited(
                f"{self.url}: HTTP {status}, the repository is rate-limiting; still refused after "
                f"{self.retries} retries and {self.waited:.0f}s (Retry-After {seconds}s, "
                f"limit {self.max_retries} retries / {self.max_total_wait:.0f}s)"
            )
        time.sleep(seconds)
        self.retries += 1
        self.waited += seconds
