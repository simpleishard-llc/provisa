# Copyright (c) 2026 Kenneth Stott
# Canary: 220c22e8-8359-412c-ba50-5f8807504f1b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Pure formatting / parsing / stats helpers for the /data endpoint.

Leaf module: response formatting, Accept parsing, mermaid diagram building,
per-source stats, redirect params, directive merging, and probe-limit
injection. No dependency on the endpoint route handlers or source executors.
"""

from __future__ import annotations

import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import nullcontext

from fastapi import HTTPException
from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from provisa.compiler.directives import (
    extract_directives,
    extract_directives_from_sql_comments,
    merge_directives,
)
from provisa.compiler.sql_types import answer_columns
from provisa.observability.request_facts import DocumentResponse
from provisa.otel_compat import add_stage_time
from provisa.executor import stats as _qs_mod
from provisa.executor.stats import PhaseClock
from provisa.executor.mermaid_label import label as _label
from provisa.executor.mermaid_label import node_id as _node_id
from provisa.security.rights import Capability, InsufficientRightsError, check_capability
from provisa.transpiler.router import Route


_ACCEPT_MAP = {
    "application/json": "json",
    "application/x-ndjson": "ndjson",
    "text/csv": "csv",
    "application/vnd.apache.parquet": "parquet",
    "application/vnd.apache.arrow.stream": "arrow",
}

#: The formats answering the statement's rows, not objects built of them.
_ROW_FORMATS = frozenset({"ndjson", "csv", "parquet", "arrow"})


def _parse_accept(accept: str | None) -> str:
    """Parse Accept header to output format name. Defaults to json."""
    if not accept:
        return "json"
    for mime, fmt in _ACCEPT_MAP.items():
        if mime in accept:
            return fmt
    return "json"


def _format_response(
    result,
    columns,
    root_field,
    output_format,
    result_limit: int | None = None,
    written_by: str | None = None,
):
    """A root field's result in the requested output format: JSON (any format not named below) is
    the Rust encoder's, written from the result's Arrow batches (REQ-2194) as a
    :class:`~provisa.executor.json_encoders.FieldAnswer` (``written_by``: the dialect of the statement
    the result is of, ``json_encoders.plan_tuples``); any other format is a Response."""
    if output_format in _ROW_FORMATS:
        return _rows_response(result.rows, columns, output_format)

    from provisa.executor.json_encoders import graphql_field, result_batches

    return graphql_field(result_batches(result), columns, result_limit, written_by)


def _rows_response(rows, columns, output_format: str) -> Response:
    """The statement's rows in a format of rows, without the row identities it carries after them
    (REQ-2405)."""
    answered = answer_columns(columns)
    if len(answered) != len(columns):
        rows = [row[: len(answered)] for row in rows]
    if output_format == "ndjson":
        from provisa.executor.formats.ndjson import rows_to_ndjson

        content = rows_to_ndjson(rows, answered)
        return Response(content=content, media_type="application/x-ndjson")

    if output_format == "csv":
        from provisa.executor.formats.tabular import rows_to_csv

        content = rows_to_csv(rows, answered)
        return Response(content=content, media_type="text/csv")

    if output_format == "parquet":
        from provisa.executor.formats.tabular import rows_to_parquet

        content = rows_to_parquet(rows, answered)
        return Response(content=content, media_type="application/vnd.apache.parquet")

    from provisa.executor.formats.arrow import rows_to_arrow_ipc

    content = rows_to_arrow_ipc(rows, answered)
    return Response(content=content, media_type="application/vnd.apache.arrow.stream")


class StreamedDocument(StreamingResponse):  # REQ-2399
    """A GraphQL answer streamed as its body is read (``cache.parts``: a landed answer, or one the
    response cache keeps): ``chunks`` write the whole document. What is added to the document
    after it is built (``extensions``: the warnings, the stats) is written at its end, before its
    closing brace, as a buffered document carries it; ``after`` runs once the body has ended,
    sent or not (a landed answer is kept, or its parts deleted, there) -- a client gone before
    its first byte, whose body never started, included (REQ-1986). A hook added by
    :meth:`when_ended` runs after ``after``, with whether the whole document was sent.

    ``clock`` (REQ-2441): the request's phase clock. The body's reads of its rows are its query
    phase; once every row is read, ``finishing`` runs (the request's audit record), and the
    clock's timings are written in ``extensions.timings``."""

    def __init__(
        self,
        chunks: AsyncIterator[bytes],
        *,
        after: Callable[[bool], Awaitable[None]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.extensions: dict = {}
        self.clock: PhaseClock | None = None
        self.finishing: Callable[[], None] | None = None
        self._chunks = chunks
        self._after = after
        self._ended_hooks: list[Callable[[bool], Awaitable[None]]] = []
        self._ended = False  # ``after`` has run, or is running
        self._stream = self._body()
        super().__init__(self._stream, media_type="application/json", headers=headers)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        from provisa.api.request_timeout import stream_document

        # REQ-1905: a deadline that passes mid-body ends the document, not the connection.
        await stream_document(lambda: self._send(scope, receive, send))

    async def _send(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            # A client gone mid-body leaves the body waiting at a chunk: closed here, it ends now.
            # One gone before the first byte left it unstarted: it never ends, so ``after`` runs.
            await self._stream.aclose()
            if not self._ended:
                self._ended = True
                await self._end(False)

    def when_ended(self, hook: Callable[[bool], Awaitable[None]]) -> None:
        """Run ``hook`` once the body has ended, after ``after``: given True when the whole
        document was sent, False when it was not (the client gone, or a read that failed)."""
        self._ended_hooks.append(hook)

    async def _end(self, sent: bool) -> None:
        try:
            if self._after is not None:
                await self._after(sent)
        finally:
            for hook in self._ended_hooks:
                await hook(sent)

    async def _body(self) -> AsyncGenerator[bytes, None]:
        from provisa.api.json_response import dumps

        sent = False
        # REQ-1910: what writing the document takes is the request's ``encode`` stage, without the
        # time the client takes to be sent each chunk.
        spent, spent_cpu = 0.0, 0.0
        chunks = aiter(self._chunks)
        try:
            held: bytes | None = None
            while True:
                began, began_cpu = time.perf_counter(), time.thread_time()
                # REQ-2441: a streamed document's rows are read as it is written.
                with nullcontext() if self.clock is None else self.clock.phase("query"):
                    chunk = await anext(chunks, None)
                spent += time.perf_counter() - began
                spent_cpu += time.thread_time() - began_cpu
                if chunk is None:
                    break
                if not chunk:
                    continue
                if held is not None:
                    yield held
                held = chunk
            if held is None or not held.endswith(b"}"):
                raise RuntimeError("a streamed GraphQL document ended without its closing brace")
            if self.finishing is not None:
                self.finishing()
            if self.clock is not None:
                self.extensions["timings"] = self.clock.to_dict()
            if self.extensions:
                held = held[:-1] + b',"extensions":' + dumps(self.extensions) + b"}"
            yield held
            sent = True
        finally:
            self._ended = True
            add_stage_time("encode", spent, spent_cpu)
            await self._end(sent)


def _check_role_capability(role: dict | None, capability: Capability) -> None:
    """Raise HTTPException(403) if role lacks the given capability. A role with no record holds
    none (REQ-042), so it is refused too."""
    if role is None:
        raise HTTPException(
            status_code=403,
            detail=f"A role with no record lacks required capability: {capability.value}",
        )
    try:
        check_capability(role, capability)
    except InsufficientRightsError as e:
        raise HTTPException(status_code=403, detail=str(e))


def _detect_introspection(document) -> bool:
    """Return True if all root selections are introspection fields."""
    from graphql.language.ast import OperationDefinitionNode

    introspection_fields = {"__schema", "__type", "__typename"}
    for defn in document.definitions:
        if isinstance(defn, OperationDefinitionNode) and defn.selection_set:
            from graphql.language.ast import FieldNode as _FieldNode

            field_names = {
                sel.name.value
                for sel in defn.selection_set.selections
                if isinstance(sel, _FieldNode)
            }
            if field_names and field_names <= introspection_fields:
                return True
    return False


def _build_directives_with_legacy(request_query: str, document, legacy_hints: dict):
    """Build merged directives, falling back to legacy @provisa route hints."""
    _comment_directives = extract_directives_from_sql_comments(request_query)
    _ast_directives = extract_directives(document)
    directives = merge_directives(_comment_directives, _ast_directives)
    if directives.steward_hint is None and legacy_hints.get("route"):
        raw = legacy_hints["route"]
        directives.route = (
            "FEDERATED" if raw == "federated" else "DIRECT" if raw == "direct" else None
        )
    return directives


def _build_redirect_params(
    x_provisa_redirect: str | None,
    x_provisa_redirect_threshold: int | None,
    x_provisa_redirect_format: str | None,
    directives,
) -> tuple[str | None, int | None, bool]:
    """Return (redirect_format, effective_threshold, force_redirect) from headers + directives.

    REQ-137: a format with no threshold forces the redirect; with one, the threshold decides. The
    header's threshold takes the place of the directive's, 0 included."""
    from provisa.api.errors import ApiError
    from provisa.executor.redirect import (
        RedirectFormatUnknown,
        parse_redirect_format,
        redirect_forced,
    )

    try:
        directive_redirect_format = (
            parse_redirect_format(directives.redirect_format)
            if directives.redirect_format
            else None
        )
        redirect_format = (
            parse_redirect_format(x_provisa_redirect_format)
            if x_provisa_redirect_format
            else directive_redirect_format
        )
    except RedirectFormatUnknown as exc:
        raise ApiError(400, "data.invalid_redirect_format", str(exc), format=exc.value) from exc
    effective_threshold = (
        x_provisa_redirect_threshold
        if x_provisa_redirect_threshold is not None
        else directives.redirect_threshold
    )
    asked = (x_provisa_redirect or "").lower() == "true"
    force_redirect = redirect_forced(asked, redirect_format, effective_threshold)
    return redirect_format, effective_threshold, force_redirect


def _inject_stats_into_response(response, stats_dict: dict):
    """Inject provisa_stats extension into a JSON response/dict."""
    if isinstance(response, StreamedDocument):
        response.extensions["provisa_stats"] = stats_dict
        return response
    if isinstance(response, DocumentResponse):
        # The encoders' answers are embedded in the document as their bytes: nothing is decoded.
        response.document.setdefault("extensions", {})["provisa_stats"] = stats_dict
        return response.rebuilt()
    if isinstance(response, JSONResponse):
        from provisa.api.json_response import loads

        body = loads(bytes(response.body))
        body.setdefault("extensions", {})["provisa_stats"] = stats_dict
        skip = {"content-length", "content-type"}
        extra = {k: v for k, v in response.headers.items() if k.lower() not in skip}
        return JSONResponse(content=body, headers=extra)
    if isinstance(response, dict):
        response.setdefault("extensions", {})["provisa_stats"] = stats_dict
    return response


def _inject_timings_into_response(response, timings: dict):
    """Add the request's phase timings (REQ-2441) to a JSON body's ``extensions.timings``."""
    if isinstance(response, DocumentResponse):
        # The encoders' answers are embedded in the document as their bytes: nothing is decoded.
        response.document.setdefault("extensions", {})["timings"] = timings
        return response.rebuilt()
    if isinstance(response, JSONResponse):
        from provisa.api.json_response import loads

        body = loads(bytes(response.body))
        body.setdefault("extensions", {})["timings"] = timings
        skip = {"content-length", "content-type"}
        extra = {k: v for k, v in response.headers.items() if k.lower() not in skip}
        return type(response)(
            content=body,
            headers=extra,
            status_code=response.status_code,
            media_type=response.media_type,
        )
    if isinstance(response, dict):
        response.setdefault("extensions", {})["timings"] = timings
        return response
    raise TypeError(f"no GraphQL document to time: {type(response).__name__}")


def _inject_warnings_into_response(response, warnings: list):
    """Add what the request's answers say about themselves (REQ-1350) to a JSON body's
    ``extensions.warnings``, beside any warning the serializer already put there, each as
    {code, params, message}. Every HTTP response, a file format or a stream included, also
    carries them in the ``X-Provisa-Warnings`` header (``middleware.response_headers``); a
    response with no JSON body is left to that."""
    entries = [w.as_dict() for w in warnings]
    if isinstance(response, StreamedDocument):
        response.extensions.setdefault("warnings", []).extend(entries)
        return response
    if isinstance(response, DocumentResponse):
        # The encoders' answers are embedded in the document as their bytes: nothing is decoded.
        response.document.setdefault("extensions", {}).setdefault("warnings", []).extend(entries)
        return response.rebuilt()
    if isinstance(response, JSONResponse):
        from provisa.api.json_response import loads

        body = loads(bytes(response.body))
        body.setdefault("extensions", {}).setdefault("warnings", []).extend(entries)
        skip = {"content-length", "content-type"}
        extra = {k: v for k, v in response.headers.items() if k.lower() not in skip}
        return JSONResponse(content=body, headers=extra, status_code=response.status_code)
    if isinstance(response, dict):
        response.setdefault("extensions", {}).setdefault("warnings", []).extend(entries)
    return response


def _count_rows_per_source(joined: dict[str, int] | None, ctx, root_type: str) -> dict[str, int]:
    """Count matched rows per source_id using join cardinality in the result.

    ``joined`` is what the encoder counted of the field's rows (``FieldAnswer.joined``): for each
    relationship the rows hold, by its root key, a to-many's elements summed over the rows and a
    to-one's non-null objects. The root source row count is NOT included here — callers use the
    field's row count for that.

    Only the joins the query SELECTED are counted. A source no selected join targets has no
    entry, and its caller reports the field's own row count for it. Only the joins of the field's
    own type (``root_type``) are its: another type's join of the same name is no field of these
    rows, which may hold a column of that name.
    """
    if not joined or not ctx or not hasattr(ctx, "joins"):
        return {}
    counts: dict[str, int] = {}
    for (type_name, join_field), join_meta in ctx.joins.items():
        if type_name == root_type and join_field in joined:
            src_id = join_meta.target.source_id
            counts[src_id] = counts.get(src_id, 0) + joined[join_field]
    return counts


# Hydration under this many milliseconds is treated as an in-process cache hit
# (rendered "cache hit" rather than a timing) in the execution mermaid diagram.
_HYDRATION_CACHE_HIT_MS = 5


def _build_mermaid(
    sources: set,
    source_types: dict,
    hydration_ms: dict[str, float],
    engine_ms: float | None,
    result_rows: int,
    root_field: str,
    join_fields: list | None = None,
    root_source_id: str | None = None,
    cache_catalog: str | None = None,
) -> str:
    """Build a Mermaid flowchart LR diagram for the federated query execution DAG.

    join_fields: list of (rel_field_name, source_id, is_cache_hit) for JOIN targets.
    root_source_id: when set, only this source_id is rendered in the main loop; other
                    sources in `sources` that appear as join targets are rendered via join_fields.
    cache_catalog: the engine catalog used for API cache — shown on cache node label.
    """
    _cache_label = _label(f"{cache_catalog or root_source_id or 'pg'} cache")
    root_label = _label(root_field)

    lines = ["flowchart LR"]

    has_joins = bool(join_fields)
    single = len(sources) == 1 and not has_joins

    # When root_source_id is set, only render that source in the main loop.
    # Other sources (join targets from a different source) are handled via join_fields.
    render_sources = (
        {s for s in sources if s == root_source_id or root_source_id is None}
        if root_source_id is not None
        else sources
    )

    for src_id in sorted(render_sources):
        src_type = source_types.get(src_id, "")
        nid = _node_id(src_id)
        if src_type == "openapi":
            h_ms = hydration_ms.get(src_id, 0.0)
            cache_label = "cache hit" if h_ms < _HYDRATION_CACHE_HIT_MS else f"{round(h_ms)}ms"
            lines.append(f'    {nid}["{root_label}\\n({_label(src_id)})"]')
            lines.append(f'    pg_{nid}["{_cache_label}\\n{root_label}"]')
            lines.append(f'    {nid} -->|"{cache_label}"| pg_{nid}')
            if single:
                elapsed_label = f"{round(h_ms)}ms" if h_ms >= _HYDRATION_CACHE_HIT_MS else ""
                lines.append(f'    result(["{root_label}\\n{result_rows} rows"])')
                lines.append(
                    f'    pg_{nid} -->|"{elapsed_label}"| result'
                    if elapsed_label
                    else f"    pg_{nid} --> result"
                )
            else:
                engine_label = f"{round(engine_ms)}ms" if engine_ms is not None else ""
                lines.append(f'    pg_{nid} -->|"federated {engine_label}"| engine')
        else:
            if single:
                elapsed_label = f"{round(engine_ms)}ms" if engine_ms is not None else ""
                lines.append(f'    {nid}["{root_label}\\n({_label(src_id)})"]')
                lines.append(f'    result(["{root_label}\\n{result_rows} rows"])')
                lines.append(
                    f'    {nid} -->|"federated {elapsed_label}"| result'
                    if elapsed_label
                    else f"    {nid} --> result"
                )
            else:
                engine_label = f"{round(engine_ms)}ms" if engine_ms is not None else ""
                lines.append(f'    {nid}["{root_label}\\n({_label(src_id)})"]')
                lines.append(f'    {nid} -->|"federated {engine_label}"| engine')

    # Render JOIN target nodes — separate node per join target, even if same source as root.
    if join_fields:
        engine_label = f"{round(engine_ms)}ms" if engine_ms is not None else ""
        for rel_field, jt_src_id, is_hit in join_fields:
            jt_type = source_types.get(jt_src_id, "")
            # Prefixed: a join field named like a source must not merge into that source's node.
            jnid = _node_id(f"join_{rel_field}")
            if jt_type == "openapi":
                hit_label = "cache hit" if is_hit else "fetched"
                lines.append(f'    {jnid}["{_label(rel_field)}\\n({_label(jt_src_id)})"]')
                lines.append(f'    pg_{jnid}["{_cache_label}\\n{_label(rel_field)}"]')
                lines.append(f'    {jnid} -->|"{hit_label}"| pg_{jnid}')
                lines.append(f'    pg_{jnid} -->|"federated {engine_label}"| engine')
            else:
                lines.append(f'    {jnid}["{_label(rel_field)}\\n({_label(jt_src_id)})"]')
                lines.append(f'    {jnid} -->|"federated {engine_label}"| engine')

    if not single:
        lines.append('    engine{"Virtual\\nJoin"}')
        lines.append(f'    result(["{root_label}\\n{result_rows} rows"])')
        lines.append("    engine --> result")

    return "\n".join(lines)


def _grpc_cache_type(sql_type: str) -> str:
    """Map a gRPC ColumnDef SQL type to the cache-table type vocabulary (REQ-327)."""
    t = (sql_type or "").upper()
    if "INT" in t:
        return "integer"
    if t in ("DOUBLE", "REAL", "FLOAT") or "DECIMAL" in t or "NUMERIC" in t:
        return "number"
    if "BOOL" in t:
        return "boolean"
    return "string"


def _record_per_source_stats(
    root_field: str,
    sources: set,
    elapsed_ms: float,
    rows: int,
    ctx,
    state,
    canonical_field: str,
    decision=None,
    dataloader_sources: set | None = None,
    per_source_ms: dict[str, float] | None = None,
    engine_ms: float | None = None,
    hydration_rows: dict[str, int] | None = None,
    joined: dict[str, int] | None = None,
    physical_sql: str | None = None,
    hydration_cache_hits: set | None = None,
) -> None:
    """Emit FieldStat entries per source.

    For openapi sources in a federated join: emits two entries —
    one for hydration (HTTP fetch → PG write) and one for the engine join.
    For all other sources: one entry with the engine execution time.
    Per-source row counts use join cardinality from the result for one-to-many joins.
    """
    joined_rows = (
        _count_rows_per_source(joined, ctx, ctx.tables[canonical_field].type_name) if joined else {}
    )
    for src_id in sources or set():
        source_type = getattr(state, "source_types", {}).get(src_id, "")
        if decision is None or decision.route != Route.DIRECT:
            prefix = "federated"
        else:
            prefix = "direct"
        strategy = f"{prefix}:{source_type}" if source_type else prefix
        if dataloader_sources and src_id in dataloader_sources:
            strategy += ":dataloader"

        src_rows = joined_rows.get(src_id, rows)

        if source_type == "openapi" and per_source_ms is not None and engine_ms is not None:
            hydration = per_source_ms.get(src_id, 0.0)
            h_rows = (hydration_rows or {}).get(src_id, 0)
            h_hit = hydration_cache_hits is not None and src_id in hydration_cache_hits
            _qs_mod.record(
                field=root_field,
                source=src_id,
                strategy="hydration",
                elapsed_ms=hydration,
                rows=h_rows,
                cache_hit=h_hit,
            )
            _qs_mod.record(
                field=root_field,
                source=src_id,
                strategy=strategy,
                elapsed_ms=engine_ms,
                rows=src_rows,
                physical_sql=physical_sql,
            )
        else:
            src_ms = per_source_ms.get(src_id, elapsed_ms) if per_source_ms else elapsed_ms
            _qs_mod.record(
                field=root_field,
                source=src_id,
                strategy=strategy,
                elapsed_ms=src_ms,
                rows=src_rows,
                physical_sql=physical_sql,
            )


def _append_mermaid(
    qs, compiled, ctx, root_field, per_source_ms, engine_ms, n_rows, hydration_cache_hits
):
    """Build and append a Mermaid diagram for the standard query path to qs."""
    _st = getattr(ctx, "source_types", None) or {}
    _root_meta2 = ctx.tables.get(compiled.canonical_field or root_field)
    _root_src_id = _root_meta2.source_id if _root_meta2 else None
    _jf2: list[tuple[str, str, bool]] = []
    _hch = hydration_cache_hits or set()
    # Only cross-source joins the query touched (compiled.sources, target != root).
    if _root_meta2:
        for (_tn2, _rf2), _jm2 in (ctx.joins or {}).items():
            _tgt = _jm2.target.source_id
            if _tn2 == _root_meta2.type_name and _tgt in compiled.sources and _tgt != _root_src_id:
                _jf2.append((_rf2, _tgt, _tgt in _hch))
    new_mermaid = _build_mermaid(
        compiled.sources,
        _st,
        per_source_ms or {},
        engine_ms,
        n_rows,
        root_field,
        join_fields=_jf2 or None,
        root_source_id=_root_src_id,
    )
    qs.mermaid = f"{qs.mermaid}\n\n{new_mermaid}" if qs.mermaid else new_mermaid
