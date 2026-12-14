# Copyright (c) 2026 Kenneth Stott
# Canary: 2d64fe15-bf31-46c0-a306-8d06b9e6326a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Waiting out a repository that refuses a download for now: one that rate-limits (HTTP 429 or 503),
and one that answers 404 for a file it has published.

Imports nothing that loads the application, so the CI scripts that fetch a pinned artifact share it
with the runtime fetch. A refused attempt is waited out for the server's Retry-After (delay-seconds
or an HTTP date); a refusal that names no usable wait (Maven Central sends 429 without one) is
retried after a jittered exponential backoff (REQ-1989, amended 2026-11-24: "A download refused with
HTTP 429 is retried with backoff, then fails by name"). Either way at most MAX_RETRIES retries and
MAX_TOTAL_WAIT seconds in all; past either, RateLimited (NotServed for a 404) names the URL and the
status. The URL may be a private mirror's with a password in it, so it is always named without one
(REQ-1575).

A published Maven Central file is never withdrawn, so a 404 for a pinned one is the repository's
fault and passes: run 49200873062 was answered 404 for the GovData jar at 02:58 UTC and run
49202662241 was given it at 03:13. A caller whose file is pinned by version and SHA-256 waits on
PUBLISHED_RETRY_STATUSES; any other caller reads a 404 as the answer it is.
"""

from __future__ import annotations

import math
import random
import sys
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http import HTTPStatus

from provisa.api.admin.secret_redaction import redact_url_password

#: Statuses a repository answers while asking the client to come back later.
RETRY_STATUSES = frozenset({429, 503})
#: Those, and the 404 a repository answers for a moment about a file known to be published in it.
PUBLISHED_RETRY_STATUSES = RETRY_STATUSES | {HTTPStatus.NOT_FOUND}
MAX_RETRIES = 6
MAX_TOTAL_WAIT = 600.0
#: The backoff for a refusal without Retry-After (REQ-1989): BACKOFF_BASE * 2**retry seconds, at
#: most BACKOFF_CAP, of which a random part of the lower half is waited ("equal jitter"), so the
#: parallel builds a repository refused together do not come back together. Nominal
#: 10+20+40+80+120+120 = 390 s over MAX_RETRIES, inside MAX_TOTAL_WAIT. Maven Central's 429 lasted
#: longer than the earlier 5+10+20+40 (release 516 run 48560232545: refused after 4 retries and
#: 46 s), so the waits reach two minutes before the download fails by name.
BACKOFF_BASE = 10.0
BACKOFF_CAP = 120.0


class RepositoryRefused(Exception):
    """The repository still refused the request once the waits were spent."""


class RateLimited(RepositoryRefused):
    """The repository kept rate-limiting the request, or named no wait to honour."""


class NotServed(RepositoryRefused):
    """The repository kept answering 404 for a published file."""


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
    """One download's retry budget: call wait on each refusal, then send the request again."""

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

    def _backoff(self) -> float:
        """The jittered exponential wait for the next retry of a refusal that named none."""
        nominal = min(BACKOFF_CAP, BACKOFF_BASE * 2**self.retries)
        return nominal / 2 + random.uniform(0.0, nominal / 2)

    def wait(self, status: int, header: str | None) -> None:
        named = retry_after(header)
        # REQ-1989: no usable Retry-After is backed off, not refused; the bound below still holds.
        seconds = float(named) if named is not None else self._backoff()
        asked = (
            f"Retry-After {named}s"
            if named is not None
            else f"no Retry-After ({header!r}), backoff {seconds:.1f}s"
        )
        if self.retries >= self.max_retries or self.waited + seconds > self.max_total_wait:
            refused, why = (
                (NotServed, "the repository does not serve this published file")
                if status == HTTPStatus.NOT_FOUND
                else (RateLimited, "the repository is rate-limiting")
            )
            raise refused(
                f"{redact_url_password(self.url)}: HTTP {status}, {why}; "
                f"still refused after {self.retries} retries and {self.waited:.0f}s ({asked}, "
                f"limit {self.max_retries} retries / {self.max_total_wait:.0f}s)"
            )
        # The waits add up to minutes: say so, or an install looks stopped.
        print(
            f"{redact_url_password(self.url)}: HTTP {status}; "
            f"retry {self.retries + 1} of {self.max_retries} in {seconds:.0f}s",
            file=sys.stderr,
            flush=True,
        )
        time.sleep(seconds)
        self.retries += 1
        self.waited += seconds
