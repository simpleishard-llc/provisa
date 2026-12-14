# Copyright (c) 2026 Kenneth Stott
# Canary: dc3e0b65-bca7-42f8-9795-56454b15b1e5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The HTTP clients' request logs carry no login and no query string.

httpx logs every request at INFO as ``HTTP Request: GET <url> ...``. urllib3, which requests uses,
logs the target of each request at DEBUG (``http://host:80 "GET /path?query HTTP/1.1" 200 0``), both
addresses of a redirect, and at WARNING the target it retries after a broken connection. A source
that takes its credential in the query (``?api_key=...``) or in the login
(``https://user:password@host``) would have it written to every log the record reaches.

Both clients pass each address as an argument of its own, so the filter shows the argument
(:func:`provisa.core.url_redaction.shown_address`) and cuts it at its query or fragment. Where an
address ends is known there; in the finished line it is not, as an address may hold a quote. What
another argument quotes, such as an exception, is read from the line. Scheme, host, port and path
stay.

httpcore logs no URL (its trace lines show ``<Request [b'GET']>`` and host/port), so it needs none.
Importing :mod:`provisa` installs the filter, so every Provisa process (server, workers, CLI) has it
before its first request, whatever level is configured."""

from __future__ import annotations

import logging
import re

from provisa.core.url_redaction import shown_address, shown_text

# A URL's query and fragment: from '?' or '#' to the next whitespace or quote.
_URL_QUERY = re.compile(r"""(\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s?#"'<>]*)[?#][^\s"'<>]*""")
# An address's query and fragment, where the address is the whole text.
_QUERY = re.compile(r"[?#].*", re.DOTALL)


def strip_url_queries(text: str) -> str:
    """``text`` with the query string and fragment removed from every URL in it."""
    return _URL_QUERY.sub(r"\1", text)


def _is_address(arg: object) -> bool:
    """Whether a log argument is an address: a string, or httpx's own URL, known by its module so
    that importing :mod:`provisa` does not import httpx. The clients' other strings (a method, a
    host, an HTTP version) hold no login and no query, so they come out as they went in."""
    kind = type(arg)
    return kind is str or (kind.__name__ == "URL" and kind.__module__.partition(".")[0] == "httpx")


def _shown(arg: object) -> object:
    return _QUERY.sub("", shown_address(str(arg))) if _is_address(arg) else arg


class UrlQueryFilter(logging.Filter):
    """Rewrites a record's message so no address in it carries a login or a query string."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(_shown(arg) for arg in record.args)
        message = record.getMessage()
        # The login first: a quote in it would end the URL before its query.
        stripped = strip_url_queries(shown_text(message))
        if stripped != message:
            record.msg, record.args = stripped, None
        return True


URL_QUERY_FILTER = UrlQueryFilter()

# A logger's filter sees only what is logged on that logger, not on those below it: each urllib3
# module that logs an address is named.
_LOGGERS = (
    "httpx",
    "urllib3.connection",
    "urllib3.connectionpool",
    "urllib3.poolmanager",
    "urllib3.util.retry",
)


def install() -> None:
    """Put the filter on the HTTP clients' loggers. Idempotent."""
    for name in _LOGGERS:
        logger = logging.getLogger(name)
        if URL_QUERY_FILTER not in logger.filters:
            logger.addFilter(URL_QUERY_FILTER)
