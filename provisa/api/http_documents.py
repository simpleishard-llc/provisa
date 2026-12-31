# Copyright (c) 2026 Kenneth Stott
# Canary: c83e6f1b-4d27-4a95-b0c1-7f52d9e8a346
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2404: which JSON:API (``GET /data/jsonapi/...``) and OData (``GET /data/odata/...``) reads the
compiled HTTP adapter may answer from now on (rust/ops/http_graphql,
docs/arch/compiled-operations.md, section 8).

Each is one statement, kept as REST's is (``provisa.api.http_rest.ObservedTable``), and written by the
document its router wrote it by (``json_encoder::Document``). The document's links repeat the
request's query string, and OData's its scheme and host: so a read is named by all of that as it was sent, and
binds none of its values."""

# Requirements: REQ-2404, REQ-256, REQ-2193

from __future__ import annotations

import functools
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from provisa._encoders import http_graphql
from provisa.api import kept_reads
from provisa.api.http_graphql import (
    JSONAPI_PATH,
    ODATA_PATH,
    TABLE_MEDIA,
    begun,
    statement_of,
    to_one_warnings,
)
from provisa.api.http_rest import ObservedTable
from provisa.api.http_sql import Read, cut_at, template_of

if TYPE_CHECKING:
    from starlette.requests import Request


@dataclass
class ObservedDocument(ObservedTable):
    """A read the Python pipeline answers with a document that names the request itself."""

    async def keep(
        self,
        raw_request: Request,
        state: Any,
        compiled: Any,
        document: Callable[[], Any],
        response: Any,
    ) -> None:
        """Keep the read ``compiled`` was made for, just answered with ``response``.
        ``document``: what wrote that, without its rows (``executor.json_encoders``)."""
        read = functools.partial(self._read, state, compiled, document)
        await self.keep_read(raw_request, state, response, read)

    def _read(
        self, state: Any, compiled: Any, document: Callable[[], Any], role: dict[str, Any]
    ) -> Read:
        from provisa.core.statement_warnings import raised

        plan, result = self.ran[0]
        self.check_statement(compiled)
        if raised() or kept_reads.judged_replicas(plan):
            # The document says so among its first members, before a row is read.
            raise kept_reads.Pythons("an old copy may answer it, which its document says")
        given = statement_of(compiled)[1]
        statement, slots, constants = self.slots(plan, role, given, {})
        kept = http_graphql.Field.of_document(
            template_of(statement, slots),
            kept_reads.rows_run_of(plan, state),
            document(),
            result.libpq_columns,
            to_one=to_one_warnings(compiled.columns),
            cut_at=cut_at(plan),
            list_limit=None if plan.list_limit is None else plan.list_limit.limit,
            record=kept_reads.owed(self.records[0]),
        )
        return Read([], kept, b"", constants, says_warnings=False, close=b"")


@dataclass
class ObservedJsonApi(ObservedDocument):
    transport: ClassVar[str] = "jsonapi"
    media: bytes = TABLE_MEDIA[JSONAPI_PATH]


@dataclass
class ObservedOData(ObservedDocument):
    transport: ClassVar[str] = "odata"
    media: bytes = TABLE_MEDIA[ODATA_PATH]


async def observe_jsonapi(raw_request: Request) -> ObservedJsonApi | None:
    """The current JSON:API read, when the adapter may be given its next like
    (``http_graphql.begun``)."""
    return await begun(raw_request, JSONAPI_PATH, ObservedJsonApi)


async def observe_odata(raw_request: Request) -> ObservedOData | None:
    return await begun(raw_request, ODATA_PATH, ObservedOData)
