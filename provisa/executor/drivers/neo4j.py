# Copyright (c) 2026 Kenneth Stott
# Canary: bb2d339d-3016-4e08-bf18-26c31caae766
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Neo4j direct source driver (GitHub issue #119 / REQ-1668's DIRECT-route counterpart).

Same ``execute(query_text, params) -> QueryResult`` shape as the SQL drivers (see
``provisa/executor/drivers/clickhouse.py``), but ``query_text`` here is Cypher, not SQL — this
driver is only ever reached for a single-source Cypher-translatable pattern (see
``provisa/pgwire/_pipeline.py``'s ``_govern_and_route_compiled_planned``, which reverse-compiles
the already-GOVERNED semantic SQL back into Cypher via ``provisa.nl.runner.best_effort_cypher_for_sql``
before it ever reaches this driver — masking/RLS are therefore already baked into the Cypher text).

POSTs to the same ``/db/<database>/tx/commit`` transaction endpoint the materialize path
(``provisa/neo4j/persist.py`` / ``provisa/neo4j/source.py``) and ``provisa/api_source/caller.py``'s
``neo4j_tx`` body encoding already use — one wire convention for both the materialize path and this
direct path.
"""

from __future__ import annotations

from typing import Any

from provisa.core.sync_pool import SOURCE_POOL_MAX
from provisa.transpiler.bind_style import CYPHER, BoundStatement
from provisa.executor.drivers.base import DirectDriver
from provisa.executor.result import QueryResult
from provisa.neo4j.refusal import query_failed
from provisa.neo4j.stop import cancellable


class Neo4jDriver(DirectDriver):
    #: REQ-913: Cypher's own ``$N``, each value named by its number.
    bind_style = CYPHER

    def __init__(self) -> None:
        self._base_url: str | None = None
        self._database: str = "neo4j"
        self._auth: tuple[str, str] | None = None
        self._scheme: str = "http"
        self._source_id: str = ""

    def bind_source(self, source_id: str) -> None:
        self._source_id = source_id

    def configure(self, extra: dict[str, str]) -> None:  # REQ-295
        """``use_https`` from federation_hints, as every other read of the source takes it."""
        from provisa.neo4j.source import uses_https

        self._scheme = "https" if uses_https(self._source_id, extra) else "http"

    async def connect(  # pyright: ignore[reportIncompatibleMethodOverride]
        self,
        host: str,
        port: int,
        database: str,
        user: str,
        password: str,
        min_pool: int = 1,  # pyright: ignore[reportUnusedParameter]
        max_pool: int = SOURCE_POOL_MAX,  # pyright: ignore[reportUnusedParameter]
    ) -> None:
        # No persistent connection: each execute() opens its own short-lived HTTP request, same as
        # the materialize path's api_source caller — there is no native connection/pool to hold.
        self._base_url = f"{self._scheme}://{host}:{port}"
        self._database = database or "neo4j"
        self._auth = (user, password) if user else None

    async def execute(self, statement: BoundStatement) -> QueryResult:
        """The statement is Cypher (see module docstring), its values addressed as ``$1``,
        ``$2``, ... (Cypher's own parameter syntax)."""
        import httpx

        assert self._base_url is not None
        url = f"{self._base_url}/db/{self._database}/tx/commit"
        text, *values = statement.args(self.bind_style)
        cypher_params = values[0] if values else {}
        assert isinstance(cypher_params, dict)  # CYPHER binds by name (BoundStatement.parameters)
        request_kwargs: dict[str, Any] = {"timeout": 60.0}
        if self._auth is not None:
            request_kwargs["auth"] = self._auth
        with cancellable(url, auth=self._auth) as mark:  # REQ-1905
            body = {"statements": [{"statement": text, "parameters": {**cypher_params, **mark}}]}
            async with httpx.AsyncClient() as client:
                resp = await client.post(url, json=body, **request_kwargs)
            resp.raise_for_status()
            response = resp.json()

        errors = response.get("errors") or []
        if errors:
            raise RuntimeError(query_failed(errors))

        column_names: list[str] = []
        rows: list[tuple] = []
        for result in response.get("results") or []:
            column_names = list(result.get("columns") or [])
            for entry in result.get("data") or []:
                rows.append(tuple(entry.get("row") or []))
        return QueryResult(rows=rows, column_names=column_names)

    async def close(self) -> None:
        self._base_url = None

    @property
    def is_connected(self) -> bool:
        return self._base_url is not None
