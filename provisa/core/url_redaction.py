# Copyright (c) 2026 Kenneth Stott
# Canary: 82beab33-2536-4e43-8933-aa4c7b7b435a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What of an address may be shown: all of it but its password and the credentials of its query.

It stands in ``provisa.core`` because both the settings surfaces and the modules under the
compiler show addresses, and the compiler may not import ``provisa.api``.

A message that names an address -- a log line, a refusal, a failure -- shows it through
:func:`shown_address`, or through :func:`redact_url_password` where its user is worth naming; text
that holds addresses goes through :func:`shown_text`.
"""

# Requirements: REQ-1575

from __future__ import annotations

import re


#: How the name of a query parameter carrying a credential ends, lower-cased with its separators
#: removed: a DSN can carry one there as it carries a password in its netloc, as MotherDuck's
#: ``?motherduck_token=`` does (REQ-1999). Matching the ending keeps ``keyspace``, ``token_type``
#: and ``access_key_id`` out. ``sslkey`` is out too: libpq defines it as a path to the key file.
#: ``odbc_connect`` holds a whole ODBC connection string, UID and PWD included, so all of it goes.
#: ``signature`` is a signed address's (``X-Amz-Signature``, ``X-Goog-Signature``,
#: ``x-oss-signature``, ``q-signature``, CloudFront's and S3's older ``Signature``): whoever holds
#: it is let in. The names beside it (``X-Amz-Credential``, an access key's id) let no one in alone.
_CREDENTIAL_NAME_ENDINGS = (
    "odbcconnect",
    "password",
    "passwd",
    "pwd",
    "token",
    "secret",
    "apikey",
    "accesskey",
    "secretkey",
    "privatekey",
    "accountkey",
    "signature",
)
#: The names that are a credential only whole: an API's ``key`` and Azure's ``sig`` (a shared access
#: signature).
_CREDENTIAL_NAMES = frozenset({"key", "sig"})


def param_name(segment: str) -> str:
    """The decoded name of one ``name=value`` query segment."""
    from urllib.parse import unquote_plus

    return unquote_plus(segment.partition("=")[0])


def _is_credential(segment: str) -> bool:
    name = "".join(c for c in param_name(segment).lower() if c.isalnum())
    return name in _CREDENTIAL_NAMES or name.endswith(_CREDENTIAL_NAME_ENDINGS)


#: One ``name=value`` of a query, with the separator written before it (empty for the first).
_Segment = tuple[str, str]


def _query_segments(query: str) -> list[_Segment]:
    """A DSN's query segments as written. ``;`` separates them as ``&`` does, except that a piece
    with no ``=`` after a credential is the rest of that credential's value."""
    pieces = re.split(r"([&;]+)", query)
    segments: list[_Segment] = []
    for separator, piece in zip(["", *pieces[1::2]], pieces[0::2]):
        continues = "&" not in separator and separator and "=" not in piece
        if continues and segments and _is_credential(segments[-1][1]):
            before, credential = segments[-1]
            segments[-1] = (before, f"{credential}{separator}{piece}")
        elif piece:
            segments.append((separator, piece))
    return segments


def secret_query(query: str) -> tuple[list[_Segment], list[_Segment]]:
    """A DSN's query segments split into (the rest, the credentials)."""
    segments = _query_segments(query)
    return (
        [s for s in segments if not _is_credential(s[1])],
        [s for s in segments if _is_credential(s[1])],
    )


def with_query(url: str, segments: list[_Segment]) -> str:
    """``url`` with its query replaced by ``segments``, the rest of it as written: urlunsplit would
    drop the empty authority of ``motherduck:///db``."""
    head, _, rest = url.partition("?")
    if not rest:
        head, hash_, fragment = head.partition("#")
    else:
        _, hash_, fragment = rest.partition("#")
    joined = "".join(f"{(sep or '&') if i else ''}{s}" for i, (sep, s) in enumerate(segments))
    query = f"?{joined}" if joined else ""
    return f"{head}{query}{hash_}{fragment}"


#: The password of an address that does not parse, up to the last ``@``: where the password ends
#: cannot be told there, so more than it may go, never less.
_UNPARSED_PASSWORD = re.compile(r"(?<=://)([^\s:/?#@]*):.*@", re.DOTALL)


def _parses(url: str) -> bool:
    """Whether the authority of ``url`` reads: several hosts, or a raw ``/`` in a password, leave
    a port that is no number."""
    from urllib.parse import urlsplit

    try:
        urlsplit(url).port  # noqa: B018 - reading it is the check
    except ValueError:
        return False
    return True


def redact_url_password(url: str | None) -> str | None:
    """Strip the password out of a DSN, keeping everything an operator reads it for.

    A URL field looks like an address and carries a credential: ``trino://user:pw@host:443/cat``,
    ``postgresql://host/db?a=1;password=...``, ``mssql+pyodbc:///?odbc_connect=...`` or
    ``motherduck:///db?motherduck_token=...``. The host,
    port, path and user are what tell an operator what they are pointed at, so those stay and only
    the password -- or the credential query parameter -- goes. Anything that does not parse as a
    URL is returned untouched -- there is no password to find in it, and rewriting it would corrupt
    a value the form must save back. An address whose port or host does not read loses its password
    all the same.
    """
    if not url:
        return url
    from urllib.parse import urlsplit, urlunsplit

    if not _parses(url):
        url = _UNPARSED_PASSWORD.sub(r"\1@", url)
        kept, secret = secret_query(url.partition("#")[0].partition("?")[2])
        return with_query(url, kept) if secret else url
    parts = urlsplit(url)
    kept, secret = secret_query(parts.query)
    if secret:
        url = with_query(url, kept)
        parts = urlsplit(url)
    if not parts.hostname or parts.password is None:
        return url
    netloc = parts.hostname if parts.username is None else f"{parts.username}@{parts.hostname}"
    if parts.port is not None:
        netloc = f"{netloc}:{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


#: The login of an address: what stands before the last ``@`` of its authority.
_LOGIN = re.compile(r"(?<=://)[^\s/?#]*@")
#: The login of an address written without its scheme. A Windows path (``C:\\...``) has none.
_BARE_LOGIN = re.compile(r"^[^\s:/?#@]*:(?![/\\])[^\s]*@")
#: An address inside running text. Its login may hold a quote, which ends the rest of it.
_ADDRESS = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://(?:[^\s/?#]*@)?[^\s'\"<>]*")
#: A JDBC URL's subprotocol. What follows it is the driver's own syntax.
_JDBC = re.compile(r"\s*(jdbc:[A-Za-z0-9+.\-]*)", re.IGNORECASE)


def shown_address(url: str) -> str:
    """``url`` as a message names it: without its login and without each query parameter whose
    name says it holds a credential. The login goes whole: a token can stand in it as the user,
    with no password. Of a JDBC URL only the kind is shown: each driver has its own place for a
    password (``jdbc:oracle:thin:user/password@host``). Never fails: a refusal names addresses
    that do not parse."""
    jdbc = _JDBC.match(url)
    if jdbc:
        return f"{jdbc.group(1)}:…"
    if "://" not in url:
        url = _BARE_LOGIN.sub("", url)
    elif not _parses(url):
        url = _UNPARSED_PASSWORD.sub(r"\1@", url)
    head, mark, query = _LOGIN.sub("", url).partition("?")
    return f"{head}{redact_url_password(mark + query)}" if mark else head


def shown_text(text: str) -> str:
    """``text`` with every address in it as :func:`shown_address` gives it."""
    return _ADDRESS.sub(lambda match: shown_address(match.group(0)), text)
