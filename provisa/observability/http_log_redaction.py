# Copyright (c) 2026 Kenneth Stott
# Canary: dc3e0b65-bca7-42f8-9795-56454b15b1e5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The HTTP clients' request logs carry no login and no query string, and the AWS client's carry
nothing it sent or was answered.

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

botocore logs at DEBUG what it exchanges with AWS: each request's headers and body, each answer's
headers and body, and the text it signs. An answer holds what was asked for -- a role's temporary
keys (STS), a secret's value (Secrets Manager), a decrypted data key (KMS) -- and is logged before
the caller is given it, so no value can be matched yet. Those arguments are withheld whole; the
line itself, and the operation it names, stay. The Azure and Google clients withhold their own:
azure-core shows only the headers on its allowed list, msal drops the tokens from its cache events,
google-auth writes a digest of each token.

httpcore logs no URL (its trace lines show ``<Request [b'GET']>`` and host/port), so it needs none.
Importing :mod:`provisa` installs the filter, so every Provisa process (server, workers, CLI) has it
before its first request, whatever level is configured."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping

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
    # The Snowflake client's own copy of urllib3, which fetches results from signed addresses.
    "snowflake.connector.vendored.urllib3.connectionpool",
    "snowflake.connector.vendored.urllib3.util.retry",
)


#: What stands in a log line for what an AWS request or answer held.
WITHHELD = "[withheld]"


def _withheld(arg: object) -> object:
    """``arg``, when it is a number or the operation's own model (it shows the operation's name);
    anything else may be what a request or an answer held."""
    if isinstance(arg, (int, float)) or type(arg).__name__ == "OperationModel":
        return arg
    return WITHHELD


class ExchangedContentFilter(logging.Filter):
    """Withholds the arguments of a record that logs what the AWS client sent or was answered."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, Mapping):  # one dict argument: logging keeps it bare
            record.args = (WITHHELD,)
        elif record.args:
            record.args = tuple(_withheld(arg) for arg in record.args)
        return True


EXCHANGED_CONTENT_FILTER = ExchangedContentFilter()

#: botocore's modules that log a request, an answer, what is signed, or the metadata service's
#: answer (the instance role's keys).
_EXCHANGE_LOGGERS = ("botocore.endpoint", "botocore.parsers", "botocore.auth", "botocore.utils")


def install() -> None:
    """Put the filters on the HTTP clients' loggers and the AWS client's. Idempotent."""
    for name in _EXCHANGE_LOGGERS:
        logger = logging.getLogger(name)
        if EXCHANGED_CONTENT_FILTER not in logger.filters:
            logger.addFilter(EXCHANGED_CONTENT_FILTER)
    for name in _LOGGERS:
        logger = logging.getLogger(name)
        if URL_QUERY_FILTER not in logger.filters:
            logger.addFilter(URL_QUERY_FILTER)
