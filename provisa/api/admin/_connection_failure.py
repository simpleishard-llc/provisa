# Copyright (c) 2026 Kenneth Stott
# Canary: ad32e242-e66f-4ad3-b507-28c7e043935a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What is said of a source that could not be connected to (REQ-2457 rule 6).

A driver's message may hold the credential it was given: whole, encoded, or cut in two by an
address it was read out of (``could not translate host name "ss@db"``). Central redaction matches
whole values, and only ones long enough to match. So where a source carries a credential, none of
the driver's text is told, stored or logged: the failure is read here for its kind, and each kind
has words of its own. The driver's class and error code are kept; neither can hold a value.

A source that carries no credential has nothing to protect, and is told the driver's own words.
"""

# Requirements: REQ-2457

from __future__ import annotations

import logging
import re
import socket
import ssl
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from provisa.api.admin.types import MutationResult
from provisa.api.engine_error_names import client_text
from provisa.api.errors import ApiError
from provisa.core.secrets import holds_secret

log = logging.getLogger(__name__)

SIGN_IN = "sign_in"
UNREACHABLE = "unreachable"
DATABASE = "database"
TLS = "tls"
OTHER = "other"

_CODES = {
    SIGN_IN: "schema.source_sign_in_failed",
    UNREACHABLE: "schema.source_host_unreachable",
    DATABASE: "schema.source_database_missing",
    TLS: "schema.source_tls_failed",
    OTHER: "schema.source_connection_failed",
}
_WORDS = {
    SIGN_IN: "the sign-in failed: the server did not accept the user name or the credential",
    UNREACHABLE: "the server could not be reached at that address",
    DATABASE: "the server has no such database",
    TLS: "no secure (TLS) connection could be made to the server",
}

_REFERENCE = re.compile(r"\$\{(?:secret|user|env):")

# How each driver family says it. Matched against its text, which is then dropped.
_SIGN_IN_WORDS = re.compile(
    r"password authentication failed|no password supplied|access denied|login failed"
    r"|authentication ?fail|authentication error|authentication_failed|auth(?:entication)? failed"
    r"|not authenticated|unauthenticated|unauthori[sz]ed|invalid (?:user ?name|password|credential"
    r"|token|access token|api key|authorization)|incorrect (?:username|password)|bad credentials"
    r"|wrongpass|noauth|invalid username-password|ora-01017|ora-01005|\b(?:401|403)\b"
    r"|user name and password are not defined|your (?:username|user name) and password"
    r"|failed to authenticate|signature ?does ?not ?match|invalidaccesskeyid|permission denied",
    re.IGNORECASE,
)
_UNREACHABLE_WORDS = re.compile(
    r"could not translate host name|name or service not known|nodename nor servname"
    r"|connection refused|no route to host|network is unreachable|timed? ?out|unknown host"
    r"|connection reset|name resolution|can't connect|cannot connect|unable to connect"
    r"|serverselectiontimeout|nohostavailable|failed to connect|connect call failed",
    re.IGNORECASE,
)
_DATABASE_WORDS = re.compile(
    r"database .{0,200} does not exist|unknown database|cannot open database"
    r"|unknown_database|ora-12514|ora-12505",
    re.IGNORECASE | re.DOTALL,
)
_TLS_WORDS = re.compile(r"certificate|\bssl\b|\btls\b|handshake", re.IGNORECASE)

_SIGN_IN_NUMBERS = frozenset({1045, 1698, 18456, 1017, 516, 251001, 250001})
_DATABASE_NUMBERS = frozenset({1049, 4060})


def _chain(exc: BaseException) -> Iterator[BaseException]:
    """``exc`` and what it was raised from, each once."""
    seen: set[int] = set()
    waiting: list[Any] = [exc]
    while waiting:
        one = waiting.pop(0)
        if not isinstance(one, BaseException) or id(one) in seen:
            continue
        seen.add(id(one))
        yield one
        waiting += [getattr(one, "orig", None), one.__cause__, one.__context__]


def _sqlstate(exc: BaseException) -> str | None:
    for name in ("sqlstate", "pgcode"):
        state = getattr(exc, name, None)
        if isinstance(state, str) and re.fullmatch(r"[0-9A-Z]{5}", state):
            return state
    first = exc.args[0] if exc.args else None  # pyodbc
    return first if isinstance(first, str) and re.fullmatch(r"[0-9A-Z]{5}", first) else None


def _number(exc: BaseException) -> int | None:
    for held in (getattr(exc, "errno", None), getattr(exc, "code", None), *exc.args[:1]):
        if isinstance(held, int) and not isinstance(held, bool):
            return held
    return None


def _status(exc: BaseException) -> int | None:
    held = getattr(getattr(exc, "response", None), "status_code", None)
    return held if isinstance(held, int) else None


def _kind_of(exc: BaseException) -> str | None:
    state, number, name = _sqlstate(exc), _number(exc), type(exc).__name__.lower()
    if (state or "").startswith("28") or _status(exc) in (401, 403):
        return SIGN_IN
    if state == "3D000":
        return DATABASE
    if isinstance(exc, ssl.SSLError):
        return TLS
    if isinstance(exc, (socket.gaierror, ConnectionError, TimeoutError)):
        return UNREACHABLE
    if not isinstance(exc, OSError):
        if number in _SIGN_IN_NUMBERS:
            return SIGN_IN
        if number in _DATABASE_NUMBERS:
            return DATABASE
    if any(word in name for word in ("autherror", "authenticat", "unauthorized", "accessdenied")):
        return SIGN_IN
    if any(word in name for word in ("connecterror", "timeout", "nohostavailable")):
        return UNREACHABLE
    return None


def kind(exc: BaseException) -> str:
    """Which of the failures above ``exc`` is."""
    chain = list(_chain(exc))
    for one in chain:
        found = _kind_of(one)
        if found is not None:
            return found
    text = "\n".join(str(one) for one in chain)
    for words, found in (
        (_SIGN_IN_WORDS, SIGN_IN),
        (_DATABASE_WORDS, DATABASE),
        (_UNREACHABLE_WORDS, UNREACHABLE),
        (_TLS_WORDS, TLS),
    ):
        if words.search(text):
            return found
    return OTHER


def error_code(exc: BaseException) -> str:
    """The driver's class and error code: what an administrator looks the failure up by."""
    for one in _chain(exc):
        code = _sqlstate(one) or _number(one) or _status(one)
        if code is not None:
            return f"{type(one).__name__} {code}"
    return type(exc).__name__


def _in_address(text: str) -> bool:
    """Whether an address carries a user name and password, or a parameter that is a secret."""
    if "://" not in text:
        return False
    try:
        if urlsplit(text.removeprefix("jdbc:")).password:
            return True
    except ValueError:
        return True  # an address that cannot be read is not known to hold none
    return any(holds_secret(name) for name in re.findall(r"[?&;]([^=&;?]+)=[^&;]", text))


def carries_credential(value: Any, name: str = "") -> bool:
    """Whether a source's settings hold a credential, or a reference to one, anywhere."""
    if isinstance(value, Mapping):
        return any(carries_credential(held, str(key)) for key, held in value.items())
    if isinstance(value, (list, tuple)):
        return any(carries_credential(held, name) for held in value)
    if not isinstance(value, str) or not value:
        return False
    name = name.removesuffix("_ref")  # a stored source's ``password_ref`` may be the value itself
    return holds_secret(name) or _REFERENCE.search(value) is not None or _in_address(value)


def own_refusal(exc: BaseException) -> bool:
    """Whether ``exc`` is Provisa's own word on a connector's server (still starting, held by
    another source), whose text is fixed and is read by the browser. The classes are named one by
    one: a server that exited, or whose catalog failed, repeats its log or its driver's error."""
    from provisa.federation.pgwire_replica import (
        InstalledBundleInUse,
        ServerLifecycleError,
        ServerRetired,
        SourceBeingDeleted,
        SourceStillStartingError,
    )

    return isinstance(
        exc,
        (
            InstalledBundleInUse,
            ServerLifecycleError,
            ServerRetired,
            SourceBeingDeleted,
            SourceStillStartingError,
        ),
    )


@dataclass(frozen=True)
class Said:
    """A failure as it may be told: its code, its words, and whether they are the driver's own."""

    code: str
    text: str
    own_words: bool


def said(exc: BaseException, *, credential: bool) -> Said:
    """``exc`` as it is told, stored and logged for a source that does or does not carry a
    ``credential``."""
    if not credential:
        return Said(_CODES[OTHER], str(exc) or type(exc).__name__, True)
    if own_refusal(exc):
        return Said(_CODES[OTHER], str(exc), False)
    found = kind(exc)
    words = _WORDS.get(found) or f"the driver reported {error_code(exc)}"
    answered = next((s for s in map(_status, _chain(exc)) if s is not None), None)
    if found in _WORDS and answered is not None:
        words += f" (HTTP {answered})"
    return Said(_CODES[found], words, False)


def logged(exc: BaseException) -> str:
    """``exc`` as a log line names it where whether the source carries a credential is not known:
    never the driver's words."""
    return f"{said(exc, credential=True).text} ({error_code(exc)})"


def told(exc: BaseException, *, credential: bool) -> str:
    """The words of :func:`said`, logged: with the traceback, whose last lines are the driver's
    message, only where the source carries no credential."""
    failure = said(exc, credential=credential)
    if failure.own_words:
        log.error("a source's connection failed", exc_info=exc)
    else:
        log.error("a source's connection failed: %s (%s)", failure.text, error_code(exc))
    return failure.text


def _of_the_query(exc: BaseException) -> bool:
    """Whether ``exc`` is about the query and not the connection: Provisa's own check of it, or
    the store's answer to one it read. The classes are named one by one, and exactly: a subclass,
    or any other error, may repeat what the store or its driver was given."""
    from azure.cosmos.exceptions import CosmosHttpResponseError
    from qdrant_client.http.exceptions import UnexpectedResponse

    from provisa.core.parameter_values import ParameterValueRefused
    from provisa.cosmosdb.table import CosmosTableRefused
    from provisa.elasticsearch.native_query import NativeSearchRefused
    from provisa.mongodb.fetch import query_refused
    from provisa.mongodb.native_query import NativeQueryRefused
    from provisa.mongodb.pipeline_rows import PipelineOutputMismatch
    from provisa.qdrant.table import QdrantTableRefused
    from provisa.sparql.reasoning import ReasonerFailed, SelfReadRefused

    if isinstance(exc, (CosmosHttpResponseError, UnexpectedResponse)):
        return exc.status_code == 400
    return query_refused(exc) or type(exc) in (
        CosmosTableRefused,
        NativeQueryRefused,
        NativeSearchRefused,
        ParameterValueRefused,
        PipelineOutputMismatch,
        QdrantTableRefused,
        ReasonerFailed,
        SelfReadRefused,
    )


def query_failure(exc: BaseException, *, credential: bool) -> str:
    """What a preview of a query says of ``exc``: for a source that carries a ``credential``, the
    words on the query, which are what its writer corrects it by, and of anything else its kind."""
    if not credential or (kind(exc) == OTHER and _of_the_query(exc)):
        return f"{type(exc).__name__}: {exc}"
    return told(exc, credential=True)


class SourceNotRead(ApiError):
    """A source that carries a credential could not be read; the driver's text is not told."""

    def __init__(self, source_id: str, failure: Said) -> None:
        super().__init__(
            502,
            failure.code,
            f"Source {source_id!r}: {failure.text}",
            source=source_id,
            error=failure.text,
        )

    def __str__(self) -> str:
        return str(self.detail)


def connection_refusal(source_id: str, exc: BaseException, *, credential: bool) -> MutationResult:
    """The refusal of a source whose connection was tried and failed."""
    failure = said(exc, credential=credential)
    told(exc, credential=credential)
    params: dict[str, Any] = {"source": source_id}
    if failure.code == _CODES[OTHER]:
        params["error"] = client_text(failure.text)
    return MutationResult(
        success=False,
        message=f"Source {source_id!r}: connection validation failed: {failure.text}",
        code=failure.code,
        params=params,
    )
