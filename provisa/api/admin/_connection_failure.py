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
from dataclasses import dataclass
from typing import Any

from provisa.api.admin.types import MutationResult
from provisa.api.engine_error_names import client_text
from provisa.api.errors import ApiError
from provisa.core.secret_hosts import HeldElsewhere, UnreadableAddress
from provisa.core.connection_failure import (
    DATABASE,
    OTHER,
    SIGN_IN,
    TLS,
    UNREACHABLE,
    cause,
    error_code,
    kind,
)

log = logging.getLogger(__name__)

_CODES = {
    SIGN_IN: "schema.source_sign_in_failed",
    UNREACHABLE: "schema.source_host_unreachable",
    DATABASE: "schema.source_database_missing",
    TLS: "schema.source_tls_failed",
    OTHER: "schema.source_connection_failed",
}


def own_refusal(exc: BaseException) -> bool:
    """Whether ``exc`` is Provisa's own word on a connector's server (still starting, held by
    another source) or on where a secret may go, whose text is fixed and is read by the browser. The classes are named one by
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
            # REQ-2457: a secret's name and the hosts, never its value.
            HeldElsewhere,
            UnreadableAddress,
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
        return Said(_CODES[OTHER], cause(exc, credential=False), True)
    if own_refusal(exc):
        return Said(_CODES[OTHER], str(exc), False)
    return Said(_CODES[kind(exc)], cause(exc, credential=True), False)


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
