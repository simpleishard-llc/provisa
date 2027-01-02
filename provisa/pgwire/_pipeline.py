# Copyright (c) 2026 Kenneth Stott
# Canary: c3d4e5f6-a7b8-9012-cdef-234567890123
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Execute SQL through the full Provisa governance pipeline.

Mirrors the steps in endpoint_dev.sql_endpoint but without HTTP/FastAPI.
pgwire, Bolt and Arrow Flight run it on the connection thread's own event loop, on that thread
(REQ-1882, provisa.core.connection_loop); HTTP/GraphQL/gRPC run it on the process loop.
"""

# Requirements: REQ-262, REQ-263, REQ-264, REQ-265, REQ-266, REQ-267, REQ-272, REQ-2404

from __future__ import annotations

import asyncio
import collections
import contextlib
import contextvars
from datetime import datetime
import dataclasses
import functools
import inspect
import logging
import secrets as _secrets
import threading
import time as _time
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NamedTuple, cast

import sqlglot

from provisa.federation.execution_auth import plan_authorization
from provisa.federation.model_answers import answers_in_force, holds_no_rows_aside, wakes_engine

from provisa.api.governed_model import governed_on
from provisa.api.org_runtime import sources_read as _sources_read
from provisa.api.role_surface import built_surface
from provisa.audit.pipeline import PendingAudit
from provisa.audit.context import note_plan_read
from provisa.audit.start import commit_start
from provisa.core import handed_failure, read_live, source_indexes
from provisa.core.domain_policy import trusted_mark
from provisa.core.session_time_zone import zone_cache_key
from provisa.executor.result import ArrowResult, QueryResult
from provisa.otel_compat import get_tracer as _get_tracer
from provisa.otel_compat import stage as _stage
from provisa._encoders import plans
from provisa.pgwire.catalog_route import CLIENT_TABLE_FUNCTIONS
from provisa.pgwire.catalog_route import current_request as current_catalog_request
from provisa.pgwire.governed_plan import (
    DecisionSlot,
    ModelView,
    PlanSlot,
    acting_runtime,
    for_session,
    governance_settings,
    planned,
    planned_now,
    refused_role,
    undecided,
)

if TYPE_CHECKING:
    from provisa.api.org_runtime import SourcesRead
    from provisa.cache.hot_tables import Answering, Generation
    from provisa.executor.pool import SourceHandles
    from provisa.federation.query_residency import JudgedReplica
    from provisa.compiler.directives import CacheHint
    from provisa.compiler.params import EntryStatement
    from provisa.pgwire.client_statement import ClientStatement
    from provisa.compiler.pk_bounds import FilterBound, PkBound
    from provisa.pgwire.statement_shape import Lifted
    from provisa.executor.redirect import Delivery
    from provisa.transpiler.bind_style import BoundStatement
    from provisa.transpiler.router import Route
    from provisa.transpiler.sqlite_direct import FileDeclared

log = logging.getLogger(__name__)
_tracer = _get_tracer(__name__)

# The decisions kept with a governed statement (governed_plan.DecisionSlot, REQ-2404).
_LOWERING = plans.Key("decision", "", "lowering")
_ENGINE_FORM = plans.Key("decision", "", "engine form")
_CACHED_SOURCES = "cached_sources"
_ROUTE = plans.Key("decision", "", "route")
_UNANSWERED = plans.Key("decision", "", "unanswered")
_MODEL_ROUTE = plans.Key("decision", "", "route by model")
_HOT_ROUTE = plans.Key("decision", "", "route with hot rows")
_TO_ITS_SOURCE = plans.Key("decision", "", "goes to its source")
#: How the optimization stage names a table whose rows held hot it put in (REQ-1517).
_HOT_INLINE = "hot-table inline: "


#: What the ``meta`` of a literal :func:`resolve_settings` wrote says: the variable it is of. A copy
#: of the node has it too, so a kept read finds where each caller's own value stands (REQ-2404).
SESSION_VALUE = trusted_mark("provisa_session_value")  # REQ-039: keyed


def resolve_settings(tree: sqlglot.exp.Expr, session_vars: Mapping[str, str]) -> sqlglot.exp.Expr:
    """``tree`` with each ``current_setting('provisa.<var>')`` the request's value as a literal,
    NULL where it carries none (REQ-1682). The literal is a node, written in whatever dialect the
    tree is (REQ-913)."""
    from provisa.compiler.sql_literals import literal_expr
    from provisa.core.session_terms import setting_name

    def _resolved(node: sqlglot.exp.Expr) -> sqlglot.exp.Expr:
        # Skip Cast nodes: the inner current_setting will be visited and resolved.
        if isinstance(node, sqlglot.exp.Cast):
            return node
        named = setting_name(node)
        if named is None:
            return node
        value = literal_expr(session_vars.get(named))
        value.meta[SESSION_VALUE] = named
        return value

    return tree.transform(_resolved)


def _settings_read(tree: sqlglot.exp.Expr, text: str) -> frozenset[str]:
    """The session variables a governed statement (``text`` its rendering) reads."""
    from provisa.core.session_terms import settings_named

    # REQ-913: walk-test, spares the walk. REQ-2167: read on the tree, where a current_setting a
    # string literal holds is its text.
    return settings_named(tree) if "current_setting" in text.lower() else frozenset()


def _with_session_values(
    tree: sqlglot.exp.Expr, session_vars: Mapping[str, str]
) -> sqlglot.exp.Expr:  # REQ-1120, REQ-1682, REQ-2188
    """A copy of the governed statement ``tree`` with each session variable it reads a literal, on
    EVERY route: nothing SETs the variable on a direct Postgres connection, so a native
    current_setting there raises "unrecognized configuration parameter". A variable of several
    values reads as a list in an IN; a missing one is NULL, the documented deny-by-default."""
    from provisa.core.session_terms import expand_list_settings

    own = tree.copy()
    expand_list_settings(own, session_vars)
    return resolve_settings(own, session_vars)


@dataclass(frozen=True)
class ExplainStages:  # REQ-2222
    """What each stage of the one pipeline made of a statement, for an EXPLAIN of it: the
    semantic statement with its views expanded, that statement governed, the optimized statement
    the route was decided on, and the statement in the destination's own dialect."""

    semantic: str
    governed: str
    optimized: str
    native: str


class _Shown(NamedTuple):
    """A statement's governed and routed trees as an EXPLAIN shows them (:func:`_as_shown`)."""

    governed: sqlglot.exp.Expr
    routed: sqlglot.exp.Expr


def _as_shown(
    explain: bool | None, governed: sqlglot.exp.Expr, routed: sqlglot.exp.Expr
) -> _Shown | None:
    """Copies of an EXPLAINed statement's trees with each role constant's reference as the role
    holds it (REQ-2086), for its stages to be written from: what the reference resolved to is in
    the statement that runs and in no text shown. None for a statement that holds none."""
    from provisa.core.session_terms import as_written, holds_reference

    if explain is None or not holds_reference(governed):
        return None
    return _Shown(as_written(governed), as_written(routed))


@dataclass
class _Plan:
    route: object  # transpiler.router.Route
    sql: str
    source_id: str | None  # the DIRECT route's source; None on the engine's
    dialect: str
    exec_params: list | None = field(default=None)
    # REQ-2404: the product the statement is written for, where several share ``dialect``
    # (``direct_engine_kind``, :func:`_engine_product`): its JSON forms can be its own
    # (``json_member.PRODUCT_FORMS``). None where the dialect is one product's.
    product: str | None = None
    # REQ-913: the governed statement a routed read's plan was made from: on a DIRECT plan, what
    # the terminal's own checks read (refuse_client_settings, refuse_server_reads), never ``sql``;
    # on either route, where a kept read finds the values of the caller's session (REQ-2404).
    governed_tree: Any = field(default=None, repr=False)
    # the engine-specific: catalog-qualified postgres SQL (pre-transpile, for NF args extraction)
    exec_sql: str | None = field(default=None)
    # the engine-specific: fully qualified SQL ready to run
    physical_sql: str | None = field(default=None)
    # REQ-913: the physical statement as its tree (``EngineRuntime.physical_tree``), on an ENGINE
    # plan: ``physical_sql`` is its render (or the EXPLAIN of it). A statement built over it (a
    # view build's CREATE AS, INSERT, snapshot or delta, ``mv.governed_build``) embeds a copy and
    # is written once by ``EngineRuntime.render``; the tree is kept with the governed statement,
    # so it is never changed in place.
    physical_tree: Any = field(default=None, repr=False)
    # REQ-1519, REQ-913: an ENGINE plan built to EXPLAIN its statement: whether to EXPLAIN ANALYZE
    # it. ``physical_sql`` carries the EXPLAIN; a statement written with values at execute time
    # (:func:`engine_statement`) is written inside it (``bind_style.explained``).
    engine_explain: bool | None = field(default=None)
    # REQ-1322: the metric expansion in SEMANTIC terms — the grouped aggregate over the registered
    # schema.table names, as the expansion stage produced it and before any physical lowering. This
    # is the only expansion form a user can paste back into an editor: physical_sql names source
    # catalogs, which _reject_physical_source_refs refuses on the way in. None when the statement
    # referenced no metric.
    semantic_sql: str | None = field(default=None)
    # REQ-2222: what each stage made of the statement. Set only on a plan built to EXPLAIN it.
    stages: ExplainStages | None = field(default=None)
    # Per-query the engine session overrides (e.g. retry_policy=NONE to bypass FTE).
    session_hints: dict[str, str] | None = field(default=None)
    # REQ-1194/REQ-1195: an IR-level directive to materialize this result to a sink (CTAS-to-object-
    # store, presigned URL) instead of returning rows. Set by the planner from the caller's delivery
    # preference; _execute_plan runs the ONE materialize terminal when present. Every transport
    # inherits it — the redirect decision is no longer transport-local.
    materialize: Delivery | None = field(default=None)
    # REQ-1224 (streaming-uniformity Defect 4): the AUTOMATIC materialize policy for a buffered
    # transport (JSON:API, GraphQL, Bolt). Unlike `materialize` (caller-driven, unconditional CTAS),
    # this rides the plan for every buffered result and the terminal DECIDES per-result — inline the
    # body below the config row threshold, land an engine-native CTAS above it — with no caller
    # side-channel. A request that names its own threshold rides here too, on any transport
    # (REQ-137, redirect.split_delivery). Otherwise None for streaming transports and when
    # redirect is disabled in system config.
    auto_deliver: Delivery | None = field(default=None)
    # REQ-2399: a GraphQL read over HTTP (:func:`govern_graphql_stream`). Its rows are read from
    # the cursor unbuffered (:func:`open_plan_rows`) and never landed on the REQ-1224 threshold,
    # and its answer is kept by the response cache as parts (``cache.parts``), never as a raw-SQL
    # entry bounded in rows (:func:`_cache_tee`).
    answer_parts: bool = False
    # REQ-1224 (amended 2026-10-01): set with ``auto_deliver`` when the router sent the buffered
    # read DIRECT. ``sql`` is then bounded at threshold+1 rows — the probe — and this derives the
    # statement's engine-physical form, which only a result that does not fit needs (the engine
    # lands it), so it is not derived for one that does. None on the ENGINE route, where the
    # terminal drains the engine's stream instead.
    engine_landing: Callable[[], Awaitable[Any]] | None = field(default=None, repr=False)
    # REQ-1961: the statement's result columns as (name, registered type), from registered
    # metadata and nothing else (compiler/result_shape.py) — the one statement of what a read's
    # columns are, for every surface that types its answer. Derived when first asked for and kept
    # with the governed statement, so a repeat does not derive it again (REQ-1877); answers None
    # for a statement whose columns cannot be typed that way. None on a plan the planner did
    # not build from a governed statement.
    result_shape: "_KeptResultShape | None" = field(default=None, repr=False)
    # REQ-1897 (amended 2026-10-01): the response-cache identity of this statement — its governed
    # text and bound values as they stood BEFORE routing. The entry's key is built from these and
    # never from ``sql``/``exec_params``, which are what the chosen route executes (physical text
    # on DIRECT, a probe bound on a buffered read); a key built from them could not be computed
    # before the route is known. None on a plan the planner did not build.
    cache_sql: str | None = field(default=None)
    cache_params: list | None = field(default=None)
    # REQ-1163: the request-level as-of this plan was built for — part of the entry's identity
    # (a statement over a bitemporal view reads different rows at each as-of).
    cache_as_of: str | None = field(default=None)
    # REQ-1163: when the plan's statement reads each relation (provisa.mv.time_travel.Travel): the
    # request's time and each reference's own, the entry's identity beside its text (the governed
    # text keeps a traveling reference). None on a plan the planner did not build.
    cache_travel: Any = field(default=None)
    # REQ-2171: the TimeZone the plan answers in, None on UTC: part of its cache entry's identity.
    cache_zone: str | None = field(default=None)
    # The entry the planner read before routing, on a Route.CACHE plan: the client's pgwire
    # result format codes for a ``pg_datarows`` entry (None for a decoded one) and the store's
    # record. The terminal serves it; nothing was lowered, optimized or routed.
    cache_hit: tuple[list[int] | None, Any] | None = field(default=None, repr=False)
    # REQ-1897, REQ-2399: on a Route.CACHE plan with no entry yet: a GraphQL root field governed
    # and not routed, since the entry that may answer it is the whole request's. Routes it
    # (:func:`route_held`) when that entry is not there.
    route_when_missed: Callable[[], Awaitable[_Plan]] | None = field(default=None, repr=False)
    # The entry kinds the planner already looked for before routing and did not find (None for a
    # decoded entry, the format-code tuple for ``pg_datarows``): the terminal does not read the
    # store for them a second time.
    cache_missed: tuple[tuple[int, ...] | None, ...] = field(default=())
    # REQ-074/REQ-1386: the audit record opened for this statement (acting principal, surface,
    # resolved registered_tables ids, start time). Minted alongside the stamp at the top of the
    # pipeline and finalized with the real status/duration at the terminal — so every surface is
    # audited by the one pipeline instead of each transport calling log_query itself. None when
    # nothing user-initiated is running (seeding, rebuilds); see provisa.audit.context.
    audit: PendingAudit | None = field(default=None)
    # REQ-1915: every replica this statement read, with the completion time (UTC) of the build
    # its read was answered from (``query_residency.Residency.replicas_read``) — the audit
    # record's data age. Empty: no replica was read (a live read, or residency never ran).
    replicas_read: dict[tuple[str, str, str], datetime] = field(default_factory=dict)
    # REQ-2404: how the replica facts judge each of those replicas, when they alone decide a read
    # like this one (``query_residency.Residency.by_facts``); None when more does.
    replicas_by_facts: tuple[JudgedReplica, ...] | None = ()
    # REQ-860 (amended 2026-12-14): those of them read from their last completed copy because
    # the build that was to refresh it failed, each with the time that copy is current as of
    # (``Residency.past_freshness``): the audit record says the copy was past its freshness.
    replicas_past_freshness: dict[tuple[str, str, str], datetime] = field(default_factory=dict)
    # REQ-1920: the stored views this region builds whose rows the physical statement reads, found
    # as it was planned (``view_read.stored_views_read``), by build id.
    stored_views: tuple[str, ...] = ()
    # REQ-1920: every stored view the rows were read from, this region's or another's, by its name,
    # with the completion time (UTC) of the build read. Set with ``replicas_read``.
    views_read: dict[str, datetime] = field(default_factory=dict)
    # REQ-1920 (amended 2026-12-14): every table and view the statement was answered from the rows
    # this process holds of it in memory (the hot tier, put in as constants), by its registered
    # (source, schema, table), with when those rows were read (UTC). Set as it is optimized.
    held_read: dict[tuple[str, str, str], datetime] = field(default_factory=dict)
    # REQ-1922: the region whose data answered, when the statement read only what one other
    # region keeps, in place there (``query_residency.Residency.answered_in``); the audit record
    # names it. None: this node's region answered.
    answered_in: str | None = None
    # REQ-2224: the statement read a table with nothing landed as empty (``put_on_plan``). Its
    # answer is never stored in the response cache: the landing it asked for changes it.
    no_rows_yet: bool = False
    # REQ-1350: what this statement's answer must say about itself (an API answer cut at its
    # max_pages), collected while it was governed (``core.statement_warnings``); every surface
    # reports them in its own warning channel. A warned result is never stored in the response
    # cache.
    warnings: list[Any] = field(default_factory=list)
    # The role's compilation context the statement was governed on: what names its tables at the
    # terminal (the response cache's policy, the steps after a write), whatever has become of the
    # role since. Set on every plan whose result may be cached and every plan that writes.
    ctx: Any = field(default=None, repr=False)
    # REQ-1949: the row limit that bounds this read, when a limit and not the statement's own
    # LIMIT is what bounds it (compiler/row_limit.RowLimit). None for every other statement.
    row_limit: Any = None
    # REQ-005: the limit that bounds each list the read nests (compiler/list_cap), when it
    # nests any; None otherwise.
    list_limit: Any = None
    # REQ-1949: what the check of that limit found, for the statement's audit row: "cut" (more
    # rows matched than were returned) or "unchecked" (the check could not be made). None when
    # the answer was whole, or was not checked because it did not fill the limit.
    limit_outcome: str | None = None
    # Whether a stream's end already asked for the row after the limit (once per read).
    limit_checked: bool = False
    # REQ-1949: how the surface streaming this plan from a source runs a coroutine from its
    # stream's thread (the ``run`` it gave the source stream itself) -- what the check at the
    # end of that stream is run with. None for a plan not streamed from a source.
    loop_run: Callable[[Coroutine[Any, Any, Any]], Any] | None = field(default=None, repr=False)
    # Guards against a second finalize for one statement: the streaming surfaces finalize at their
    # own terminal, and a plan that also passes through _execute_plan must still write one row.
    audit_written: bool = field(default=False)
    # Rows the terminal delivered for this statement, set by the terminal before it finalizes
    # (query_audit_log.row_count). None: not reported — a refused or failed statement.
    row_count: int | None = field(default=None)
    # A streamed result's audit record, built when the stream was opened and written when its
    # drain ends (see finalize_audit's ``defer_to_drain`` and audit_on_drain).
    audit_deferred: Any = field(default=None, repr=False)
    # REQ-2194: the transport hands its client the rows as they are pulled, and records how many
    # were (Bolt): whichever terminal answers the statement holds its record back
    # (``audit_pulled``), and the transport completes it when the result ends.
    rows_pulled: bool = False
    audit_pulled: "PulledAudit | None" = field(default=None, repr=False)
    # REQ-1661: what it reads was made resident (:func:`have_resident`) before its rows are opened.
    resident: bool = False
    # REQ-203: the approval hook answered this statement from what it remembered, not by asking
    # its service: the audit row says so. Carried here, not in the context, since a surface may
    # write the row on another run of its connection loop than the one that planned it.
    approval_remembered: bool = False
    # REQ-203, REQ-204, REQ-2404: the approval hook was asked for this statement (it covers a table
    # it reads, through a view, a Class or a copy too, or that table's source, or its scope is
    # all). A kept read of it would answer without asking (``api.kept_reads.check_answer``); one
    # it was not asked for is kept, and a change of a flag, the scope or the hook moves the model's
    # epoch, which ends it. Required, with no default: a producer that does not say is a type
    # error, never a plan the hook seems not to cover.
    approval_asked: bool = field(kw_only=True)
    # REQ-074/REQ-1386 (ops `queries` report): the OTel span attributes for this statement —
    # provisa.table / provisa.domain / provisa.role / provisa.query_text, the attributes
    # TRACE_ATTR_COLS lifts into the trace table the report reads. Minted at the top of the
    # pipeline alongside the audit record and handed to the engine at the ENGINE terminal, so
    # every governed surface emits an attributed query span instead of an anonymous one. None
    # when nothing user-initiated is running (seeding, rebuilds) — same condition as `audit`.
    span_attrs: dict[str, str] | None = field(default=None)
    # Governed-provenance stamp (see below). Minted ONLY at the top of the pipeline
    # (_govern_and_route / _govern_and_route_compiled); _execute_plan refuses any plan lacking a
    # valid one, so an un-governed / side-door plan can never be executed.
    stamp: str | None = field(default=None)
    # REQ-1044: the org's tier ceilings and the plan name they came from, resolved once when this
    # plan was minted. Attached at the top of the pipeline — the one place every surface passes
    # through — so the scan-side hints are already in `session_hints` no matter which terminal
    # runs the statement, and the terminal has what it needs to bound egress and to restate an
    # engine-side kill as a tier error. None when the deployment has no billing subject.
    tier_caps: Any | None = field(default=None)
    tier_plan: str | None = field(default=None)
    # REQ-1517: the plan's own account of how it was built — the semantic sources the statement
    # resolved to, the router's reason for the route it picked, and the labels of the
    # post-governance optimizations that fired (hot-table inlining, API-cache rewrite, branch
    # drop). Populated at the top of the pipeline where those decisions are made; the stats
    # terminal renders them, so the execution DAG reports the real plan instead of the surface's
    # guess at it. Empty when nothing optimized the statement.
    sources: frozenset[str] = field(default_factory=frozenset)
    route_reason: str | None = field(default=None)
    optimizations: tuple[str, ...] = field(default=())
    # REQ-2001 (GitHub issue 253): a write that reads another source, in two steps (_TwoStepWrite):
    # its governed read (an INSERT's SELECT, a MERGE's USING) read as any read, then its rows
    # written on the target's source.
    two_step: Any = field(default=None)
    # REQ-2100: a write to a code table (codesource.writes.CodeWrite), with the plan of the read it
    # needs (an UPDATE's or a DELETE's keys, an INSERT ... SELECT's rows), carried out by the
    # table's bound command at the terminal.
    code_write: Any = field(default=None)
    # REQ-039: a write led by WITH on a source that cannot run one (keyed_writes.TwoStepWrite),
    # with the plan of its key read: the keys read first, then written by key at the terminal.
    keyed_write: Any = field(default=None)
    # REQ-1986: the scratch tables landed for this statement alone -- a TTL-0 table's rows too
    # many to inline -- each (CacheLocation, table name), dropped when it ends.
    scratch: tuple = field(default=())
    # REQ-2002: the statement's embed() calls as governance resolved them (embed_fn.Folded): the
    # select-list columns whose texts are embedded once the rows are read, and the models used,
    # which its audit record names. None: the statement calls no embed().
    embedded: Any = field(default=None)
    # REQ-2131: the statement's column transform calls as the fold resolved them
    # (codesource.columns_fold.Folded): each call's input columns, replaced by its output columns
    # once the rows are read. None: the statement applies no column transform.
    columns: Any = field(default=None)
    # REQ-2131: a statement whose CTEs hold a column transform, run staged (_StagedRead): each such
    # CTE read on its own, enriched and landed in a session table, then the statement reading them.
    staged: Any = field(default=None)
    # REQ-1865: row-materialize predicate resolution — the concrete PK bound(s) this statement's
    # compiled plan resolved against every row_materialize table it references (empty when the
    # statement touches no such table, or none of its predicates resolve to a bounded PK set).
    # Populated at the same construction points `sources` itself is populated.
    # REQ-1865/REQ-1915: the row-level reads the statement makes, by key or by filter.
    pk_bounds: tuple["PkBound | FilterBound", ...] = field(default_factory=tuple)
    # REQ-1897: whether this plan's result may be served from / written to the raw-SQL response
    # cache — a read with no sink delivery and no EXPLAIN. False (the dataclass default) is the
    # fail-closed answer for any plan a constructor does not positively mark as a cacheable read.
    response_cacheable: bool = field(default=False)
    # REQ-1897: a write statement — on success the steps after a write run (:func:`_after_write`).
    writes_tables: bool = field(default=False)
    # The registered table a write targets (None for a read): what :func:`_after_write` acts on.
    written_table_id: int | None = field(default=None)
    # REQ-2167: how a pgwire INSERT reports the identity or serial value it makes its source
    # generate (pgwire.generated_keys.GeneratedKey), for the session's lastval(). None otherwise.
    generated_key: Any = field(default=None)
    # REQ-1897: the governed role and the registered tables the statement reads/writes — the
    # response-cache key and policy inputs. Carried on the plan itself, not read off ``audit``: a
    # statement with no acting principal (an unsecured Flight ticket) has no audit record.
    role_id: str | None = field(default=None)
    table_ids: tuple[int, ...] = field(default=())
    # REQ-544, REQ-1366: an opted-in read's answer is kept by every registered table the governed
    # statement reads, a row rule's included (:func:`_kept_by`): a write to a table a rule reads
    # drops it, and that table's source is asked whether it may be kept. ``table_ids`` stay the
    # statement's own (the audit's). None on a plan that did not opt in.
    cache_table_ids: tuple[int, ...] | None = field(default=None)
    # REQ-1366, REQ-1661, REQ-1909: every registered table the governed statement reads, a row
    # rule's included (:func:`_read_by`, as routing counts them): residency builds, waits for and
    # judges each of them for the reader, and a capped source read live through any of them holds
    # its permit. ``table_ids`` stay the statement's own (the audit's). Set by every constructor
    # of a plan; None only on a plan built outside the pipeline, which nothing runs.
    read_table_ids: tuple[int, ...] | None = field(default=None)
    # REQ-2190: what the admin terminal tells a statement's catalog views, set in the statement's
    # own transaction (provisa.transpiler.metadata_settings). None for every other statement.
    catalog_settings: dict[str, str] | None = field(default=None)
    # REQ-1942: a mutation in a Reversible environment, kept in its change log rather than run on
    # the source (provisa.pgwire.kept_mutations). None for every other plan.
    kept: Any = field(default=None)
    # REQ-615: what the statement does to a temporary table of its session with the rows this
    # plan's governed SELECT gives (provisa.compiler.temp_tables.Action). None for every other.
    temp: Any = field(default=None)
    # REQ-1926: the table a CREATE TABLE ... AS SELECT makes of the rows this plan's governed
    # SELECT gives (provisa.pgwire.table_from_query.Placed). None for every other.
    makes: Any = field(default=None)
    # REQ-544 (amended 2026-09-30): the request's response-cache OPT-IN (`-- @provisa cache=true`
    # / `cache_ttl=N`; GraphQL @cached on its own endpoint). False — the default — means the plan
    # neither reads nor writes the response cache. cache_ttl is the request's chosen entry
    # lifetime (None = the operator-resolved TTL).
    cache_opt_in: bool = field(default=False)
    cache_ttl: int | None = field(default=None)
    # REQ-1909: ((source_id, max_live_concurrency), ...) for every capped source this plan reads
    # LIVE, and the org whose permit sets they draw from — bound when the plan is minted
    # (_attach_live_caps), so every terminal acquires them without another loop dispatch.
    live_caps: tuple[tuple[str, int], ...] = field(default=())
    live_caps_org: str | None = field(default=None)
    # REQ-913: the DIRECT statement lowered for its source and kept as its tree
    # (``transpile.Lowered``): ``sql`` is its render, and the terminal writes it for the source's
    # driver with ``exec_params`` at execute time (:meth:`bound_statement`), so no value reaches
    # what is kept. None on a plan that runs no statement on a source's driver.
    direct: Any = field(default=None, repr=False)
    # REQ-1519: a DIRECT plan built to EXPLAIN its statement: whether to EXPLAIN ANALYZE it; the
    # source's EXPLAIN is written as a tree around the bound statement (REQ-913,
    # ``bind_style.explained``; ``sql`` already carries its render).
    direct_explain: bool | None = field(default=None)
    # REQ-2404: whether governance wrote the caller's own session values into the statement, so
    # it is this caller's alone and no read kept for the role.
    reads_session: bool = field(default=False)
    # REQ-2404: the session variables the governed statement names, whose values -- this caller's --
    # are written in it (_bound_to_session).
    session_read: frozenset[str] = field(default=frozenset())
    # REQ-2404: whether the governed statement is one its role's callers share. One that ran a
    # registered command as it was prepared holds that caller's rows of it, and no text of it says
    # so. False until the planner says it is.
    shared: bool = field(default=False)
    # REQ-2066, REQ-2404: the registered views the statement reads through their expansion
    # (_Governed.views_read): ``table_ids`` are the expanded statement's and name none of them.
    # None: the planner did not say.
    views_expanded: tuple[int, ...] | None = field(default=None)
    # REQ-2469: the ontology Classes a GRAPH_TABLE of the statement reads a table's rows as
    # (_Governed.classes_read). Their rules are the reader's; they are no table it is routed by.
    # None: the planner did not say.
    classes_read: tuple[int, ...] | None = field(default=None)
    # REQ-1914: the sources as the model this plan is governed by was read with them
    # (``org_runtime.SourcesRead``). None for a plan minted under no model.
    sources_read: "SourcesRead | None" = field(default_factory=_sources_read, repr=False)
    # REQ-2404: a routed read's own audit record and span attributes, opened again for another
    # request its plan answers (``pgwire.served_plan``): the governed statement, its role and its
    # memo are the plan's, the acting principal and the text the caller's. None: not answered
    # again.
    audit_again: "Callable[[], tuple[PendingAudit | None, dict[str, str] | None]] | None" = field(
        default=None, repr=False
    )

    def read_live(self) -> None:
        """The source itself answers: its rows are no replica's and no stored view's."""
        self.replicas_read, self.views_read = {}, {}
        self.replicas_by_facts = ()
        self.replicas_past_freshness = {}

    @property
    def reads_its_source(self) -> bool:
        """Whether the source's own driver answers the plan's one statement, so it reads no copy.
        A plan carried out in steps is not one: each step is routed by itself."""
        from provisa.transpiler.router import Route

        steps = (self.kept, self.two_step, self.staged, self.code_write, self.keyed_write)
        return self.route == Route.DIRECT and all(step is None for step in steps)

    def refuse_moved(self) -> None:
        """Refuse the plan when a source it reads has changed its connection since its model was
        read (REQ-1914): when planned, and again as each of its statements is sent. An answer from
        the response cache reads no source."""
        if self.sources_read is not None and self.cache_hit is None:
            self.sources_read.refuse_moved(self.sources)

    def handles(self, state: Any) -> "SourceHandles":
        """The sources at the version this plan was compiled under (REQ-1914): what each of its
        statements is sent to a source through."""
        return state.source_pools.of(self.sources_read)

    def bound_statement(
        self, pools: Any, values: list | None = None
    ) -> "BoundStatement":  # REQ-913
        """The DIRECT statement written for its source's driver with the plan's values (or
        ``values``): the one render of :attr:`direct` in the driver's bind style
        (``SourcePool.bind_style``)."""
        assert self.direct is not None, "a DIRECT plan without its lowered statement"
        assert self.source_id is not None  # a DIRECT plan names its source
        self.refuse_moved()
        commit_start(self.audit)  # REQ-2410: no statement is written for a source before it
        given = self.exec_params if values is None else values
        style = pools.bind_style(self.source_id)
        analyze = self.direct_explain
        if analyze is None:
            return dataclasses.replace(self.direct.bound(style, given or ()), served=self.ctx)
        from provisa.executor.explain import explain_prefix
        from provisa.transpiler.bind_style import explained

        prefix = explain_prefix(self.dialect, analyze=analyze)
        bound = self.direct.bound(
            style, given or (), wrap=lambda t: explained(t, prefix, analyze=analyze)
        )
        return dataclasses.replace(bound, served=self.ctx)

    def with_physical(self, engine: Any, tree: Any) -> "_Plan":
        """This ENGINE plan with ``tree`` as its physical statement: :attr:`physical_sql` its
        render (inside the plan's EXPLAIN, when it explains), so the text and the tree a statement
        is written from at execute time are one statement."""
        text = engine.render(tree.copy())
        if self.engine_explain is not None:
            from provisa.executor.explain import wrap_explain

            text = wrap_explain(text, engine.dialect, analyze=self.engine_explain)
        return dataclasses.replace(self, physical_tree=tree, physical_sql=text)


def engine_statement(
    plan: Any, engine: Any, values: list | None = None
) -> "BoundStatement":  # REQ-913
    """``plan``'s ENGINE statement as the bound engine runs it with the plan's values (or
    ``values``, none when neither gives any): written from ``physical_tree`` for the engine's
    driver at execute time (``EngineRuntime.bound``), inside its EXPLAIN when the plan
    explains."""
    plan.refuse_moved()
    commit_start(plan.audit)  # REQ-2410: no statement is written for the engine before it
    given = plan.exec_params if values is None else values
    if given is None:
        given = []
    assert plan.physical_tree is not None  # an ENGINE plan always carries its tree
    if plan.engine_explain is None:
        return dataclasses.replace(engine.bound(plan.physical_tree, given), served=plan.ctx)
    from provisa.executor.explain import explain_prefix
    from provisa.transpiler.bind_style import explained

    prefix = explain_prefix(engine.dialect, analyze=plan.engine_explain)
    analyze = plan.engine_explain
    bound = engine.bound(
        plan.physical_tree, given, wrap=lambda t: explained(t, prefix, analyze=analyze)
    )
    return dataclasses.replace(bound, served=plan.ctx)


# --------------------------------------------------------------------------- #
# Governed-provenance stamp (the single-chokepoint contract).
#
# The one pipeline is the only code that may execute governed SQL. To make that a
# MECHANICAL invariant rather than a convention, the TOP of the pipeline mints an
# unforgeable capability token for every plan it produces, and the bottom
# (_execute_plan) refuses to run any plan whose token it did not itself issue.
#
#   * The key/nonce space is process-private (256-bit random) — no surface, test, or
#     side-door can read it or guess an issued token.
#   * Only the pipeline can VERIFY a stamp (membership in _ISSUED). "You can only ask
#     the pipeline whether an output came from it" is literally the API: stamp_is_valid.
#   * A resurrected second pipeline (a new _compile_govern_execute) cannot mint a valid
#     stamp, so _execute_plan rejects its plans — the drift class of bug becomes a
#     hard runtime failure, complementary to the static import-boundary guard test.
# --------------------------------------------------------------------------- #

# Bounded ring of issued stamps — recent-enough to verify in-flight/just-returned plans
# without unbounded growth. A stamp is a 256-bit random hex token, so collisions/guesses
# are infeasible.
#
# _STAMP_LOCK: mint/evict is a read-modify-write across two containers (deque + set) that was
# race-free only because governance ran serialized on one shared event loop. Any execution path
# that runs governance on genuine parallel OS threads (per-connection-thread dispatch, see
# pgwire/bolt/flight servers) can call _mint_stamp concurrently, which without this lock can drop
# a just-minted stamp from _ISSUED_SET while another thread's eviction races it, or corrupt the
# deque under concurrent append/popleft-by-index. threading.Lock, not asyncio.Lock: callers include
# plain OS threads, not just event-loop coroutines.
_STAMP_LOCK = threading.Lock()
_ISSUED_STAMPS: collections.deque[str] = collections.deque(maxlen=8192)
_ISSUED_SET: set[str] = set()


def _mint_stamp() -> str:
    """Issue a fresh governed-provenance stamp. Called ONLY from the top of the pipeline."""
    token = _secrets.token_hex(32)
    with _STAMP_LOCK:
        if len(_ISSUED_STAMPS) == _ISSUED_STAMPS.maxlen:
            _ISSUED_SET.discard(_ISSUED_STAMPS[0])  # evict the oldest as the ring wraps
        _ISSUED_STAMPS.append(token)
        _ISSUED_SET.add(token)
    return token


def stamp_is_valid(stamp: str | None) -> bool:
    """True iff ``stamp`` was minted by the top of THIS process's pipeline. The only way to
    ask the pipeline whether an output/plan actually came from it — no other module can."""
    return bool(stamp) and stamp in _ISSUED_SET


def require_governed_plan(plan: "_Plan") -> None:
    """Refuse to execute any plan the top of the pipeline did not mint (REQ-1176).

    _execute_plan is NOT the only execution terminal — the Arrow/streaming sinks (Flight, airport,
    COPY) and the Cypher/CTAS paths run ``plan.physical_sql`` / ``plan.sql`` on the engine directly.
    EVERY such sink MUST call this first, so the single-chokepoint guarantee (no ungoverned egress)
    holds universally, not only for the materialized _execute_plan path. A side-door or hand-built
    plan has no valid stamp and is rejected here before a single row leaves the engine.

    REQ-2410: and here, at Guaranteed, the record that the statement started is committed. The
    call waits for that commit, and refuses the plan when it cannot be made."""
    if not stamp_is_valid(plan.stamp):
        raise PermissionError(
            "ungoverned plan rejected: missing/invalid pipeline stamp — every executed plan MUST be "
            "produced by the one governed pipeline (_govern_and_route / _govern_and_route_compiled)"
        )
    note_plan_read(plan)  # REQ-2469
    commit_start(plan.audit)


def _no_retry(state: Any, sources: Any, *, writes: bool) -> bool:
    """Whether an ENGINE plan runs with fault-tolerant retries off: it touches a non-replayable
    connector (kafka, whose splits stall that exchange), or it is a write -- a write the engine
    makes through a source's connector (REQ-910) is not replayed, and a connector that does not
    support query retries refuses it under fault-tolerant execution."""
    from provisa.core.source_type_descriptor import types_with

    # A connector that doesn't support the engine's fault-tolerant execution (FTE): its splits
    # aren't replayable, so a query routed under retry-policy=TASK blocks forever on the
    # exchange (its type's ``no_fault_tolerant_retry``, REQ-2251).
    unreplayable = types_with("no_fault_tolerant_retry")
    return writes or any(state.source_types.get(s) in unreplayable for s in (sources or ()))


async def _optimize_and_route(
    exec_tree: Any,
    governed_sql: str,
    gov_ctx,
    ctx,
    state,
    *,
    governed_tree: Any,
    table_ids: tuple[int, ...],
    views_read: tuple[int, ...],
    nf_args=None,
    has_json_extract=False,
    is_mutation=False,
    steward_hint: str | None = None,
    extra_selections: dict | None = None,
    read_args: dict | None = None,
    building: str | None = None,
):
    """REQ-863 post-governance optimization stage (may REMOVE sources) + routing on the reduced
    set — shared by both governed-SQL entrypoints so routing observes the optimized source set,
    not the pre-optimization one. ``exec_tree`` is the caller's already-lowered statement
    (catalog-qualified semantic, or compiled catalog-physical), a tree the stage changes in place;
    ``governed_sql`` is the pre-optimization governed semantic used for source extraction, and
    ``governed_tree`` that statement itself, read and never changed (REQ-913). Returns the
    optimized statement's tree, the route decision, and whether optimization changed it. A
    statement that reads no source is the engine's: no source is not one source (the one_source
    gate).

    ``table_ids`` are the registered tables the statement reads, as the pipeline resolved them
    (``audit.pipeline.resolve_table_ids``): the operator's floor is judged by those tables
    (REQ-826), so a statement that reads no replica-served table keeps its direct route.
    ``views_read`` are the registered views it reads through their expansion
    (``view_read.expanded_views``): a relationship whose source is one feeds the code table the
    statement joins (REQ-2099)."""
    from provisa.api.data.materialization import (
        _materialize_api_to_engine_cache,
        statement_reads,
    )
    from provisa.api_source.engine_cache import rewrite_all_from_cache
    from provisa.cache.values_cte import with_values_ctes
    from provisa.compiler.stage2 import extract_sources, reduce_sources_for_routing
    from provisa.transpiler.router import Route

    # REQ-1914: before the stages below read any source for the statement.
    _read = _sources_read()
    if _read is not None and _read.moved:
        _read.refuse_moved(extract_sources(governed_tree, gov_ctx, ctx))
    # REQ-1942: a table a Test (synthetic) environment holds no generated copy of is refused as
    # that, first -- before the API stage, which would ask its source (a synthetic environment
    # calls no source API) or refuse it for a parameter no value could make readable (REQ-1986).
    from provisa.synthetic.datasets import refuse_unavailable

    refuse_unavailable(state.replica_routes, list(table_ids))
    # REQ-2066: a materialized view a user's read names, outside its load management window.
    from provisa.mv.load_window import refuse_outside_window

    refuse_outside_window(state, table_ids)
    # REQ-849, REQ-882: a fresh materialized view that answers the governed statement is read in
    # its place -- the one place a view is put back into a statement, for every surface. After
    # governance: the role's row filters and masks are part of what it answers.
    _view = _view_answering(exec_tree, ctx, state, is_mutation=is_mutation, building=building)
    if _view is not None:
        from provisa.mv.exactness import holds_special

        if await holds_special(_view, state):
            _view = None  # REQ-826: its copy does not hold a float the statement reads exactly
    if _view is not None:
        from provisa.compiler.sql_rewrite import answered_reads_stand

        exec_tree = _view.tree
        answered_reads_stand(exec_tree, ctx)
    # REQ-1920: the rows held in memory before this statement asks for any: one of these put in
    # answers it from memory; rows the stage fetches now and holds are a live read.
    # REQ-2471: a read live answers from no rows held hot.
    _hot_manager = None if read_live.live() else getattr(state, "hot_manager", None)
    _held_before = (
        {} if _hot_manager is None else _hot_manager.entries_for((*table_ids, *views_read))
    )
    # ``extra_selections``: the fields a GraphQL query reads of a graphql_remote table beyond its
    # columns (``CompiledQuery.gql_remote_extra_selections``), fetched with it.
    _rewrites, _values_ctes, _dropped = await _materialize_api_to_engine_cache(
        exec_tree,
        state,
        extra_selections,
        nf_args=nf_args,
        # REQ-2099: a feed's source is read inside an expanded view body too.
        table_ids=(*table_ids, *views_read),
        ctx=ctx,
        read_args=read_args,
        role_id=gov_ctx.role_id,
    )
    # The registered tables the names in those are keys of, read before the names are replaced.
    _rows_of = (
        {
            r.key: r.row
            for r in statement_reads(state, exec_tree, (*table_ids, *views_read))
            if r.row is not None
        }
        if _values_ctes or _dropped
        else {}
    )
    _ids_of = {key: row["id"] for key, row in _rows_of.items()}
    held = _held_read(_values_ctes, _rows_of, _held_before)
    _actually_dropped: set[str] = set()
    if _dropped:
        from provisa.compiler.nf_extractor import drop_union_branches_for_table, reads_table

        for _dtn in _dropped:
            exec_tree = drop_union_branches_for_table(exec_tree, _dtn)
            if reads_table(exec_tree, _dtn):
                # drop_union_branches_for_table only removes UNION branches — a no-op here
                # means _dtn is referenced outside a union (e.g. a plain FROM, such as a
                # required-path-param endpoint that can't be pre-materialized). It stays in
                # the statement untouched and routes as an ordinary live API source below.
                continue
            _actually_dropped.add(_dtn)
    exec_tree = with_values_ctes(exec_tree, _values_ctes)
    rewrite_all_from_cache(exec_tree, _rewrites)

    _inlined = set(_values_ctes) | _actually_dropped
    optimized = bool(_inlined or _rewrites or _view)
    # REQ-1517: name each optimization that fired, per relation, so the execution DAG can say WHY a
    # scan is cheap (or absent) instead of rendering an unexplained node. Built here because this is
    # the only place that knows which rewrite applied to which table.
    opt_labels: list[str] = []
    for _tn in sorted(_values_ctes):
        opt_labels.append(f"{_HOT_INLINE}{_tn}")
    for _tn in sorted(_actually_dropped):
        opt_labels.append(f"branch dropped: {_tn}")
    for _tn in sorted(_rewrites):
        opt_labels.append(f"api cache: {_tn}")
    if _view is not None:
        opt_labels.append(f"materialized view: {_view.mv.id} ({_view.match})")
    if optimized:
        # A read named for itself (``read_args``) is one call of its table, not all of it.
        _gone = {_ids_of[_tn] for _tn in _inlined if _tn in _ids_of}
        sources = reduce_sources_for_routing(governed_tree, gov_ctx, ctx, _gone)
    else:
        sources = extract_sources(governed_tree, gov_ctx, ctx)
    # REQ-1491, REQ-1942: a source this environment holds unbound is reached through no
    # connection, on any route. Refused here, before routing: the reroute below hands a source
    # with no pool to the engine, and the org's environments share that engine, which still holds
    # the attach prod made of the same source.
    _refuse_unbound(state, sources)
    routed = set(sources)
    decision = await _decided_route(
        routed,
        governed_sql,
        governed_tree,
        ctx,
        state,
        table_ids,
        tree=exec_tree if optimized else governed_tree,
        optimized=optimized,
        view=_view,
        rewrites=_rewrites,
        has_json_extract=has_json_extract,
        is_mutation=is_mutation,
        steward_hint=steward_hint,
    )
    if "provisa-admin" in routed and (
        decision.route != Route.DIRECT or decision.source_id != "provisa-admin"
    ):
        _refuse_catalog_views_off_the_admin_terminal(ctx, table_ids)
    from provisa.api.region_ops_views import reads_region_views

    if (
        decision.route == Route.ENGINE
        and "provisa-admin" in routed
        and reads_region_views(ctx, table_ids)
    ):
        # REQ-1922: the engine's definitions of a region's own ops views, made before it reads
        # one (an engine that defines them in its attach walk does nothing here).
        import asyncio

        await asyncio.to_thread(state.federation_engine.engine.backend.prepare_region_ops, state)
    if decision.route == Route.ENGINE and not is_mutation:
        # REQ-2000: a live-only table the engine reads is read live for this statement -- its
        # part of it -- and handed to the engine; it has no replica.
        _live, _live_inline = await _read_live_parts(
            exec_tree, governed_tree, ctx, state, table_ids
        )
        exec_tree = with_values_ctes(exec_tree, _live_inline)
        if _live:
            rewrite_all_from_cache(exec_tree, _live)
            _rewrites.update(_live)
        if _live or _live_inline:
            optimized = True
            opt_labels.extend(f"read live: {_tn}" for _tn in sorted({*_live, *_live_inline}))
    if not sources and not is_mutation and isinstance(exec_tree, sqlglot.exp.Query):
        from provisa.compiler.result_shape import name_as_postgres

        # REQ-2167: a statement reading no table is the engine's, which names SELECT 1 "1";
        # PostgreSQL names it ?column?.
        name_as_postgres(exec_tree)
    return exec_tree, decision, optimized, sources, tuple(opt_labels), held


async def _decided_route(
    routed: set[str],
    governed_sql: str,
    governed_tree: Any,
    ctx: Any,
    state: Any,
    table_ids: tuple[int, ...],
    *,
    tree: Any,
    optimized: bool,
    view: Any,
    rewrites: dict,
    has_json_extract: bool,
    is_mutation: bool,
    steward_hint: str | None,
) -> Any:
    """The route of a statement that reads the sources ``routed`` after the optimization stage
    (REQ-863). ``tree``: the statement a direct read would send, which that stage changed when
    ``optimized``, by the materialized view ``view`` or the landed rows ``rewrites`` among others.
    Nothing is fetched and no tree is changed."""
    from provisa.fakes.read_sql import reads_fakes
    from provisa.transpiler.router import Route, RouteDecision, decide_route

    # REQ-1660: read once, here: the route carries it to the statement written for the file.
    _declared = (
        source_indexes.declared_of(state, min(routed)) if answered_by_file(routed, state) else None
    )
    decision = decide_route(
        sources=routed,
        source_types=state.source_types,
        source_dialects=state.source_dialects,
        statement=governed_sql,
        tree=governed_tree,
        has_json_extract=has_json_extract,
        source_dsns=getattr(state, "source_dsns", None),
        is_mutation=is_mutation,
        operator_floor=_floor_of(state, table_ids, is_mutation),
        steward_hint=steward_hint,  # the request's route hint (REQ-1203, REQ-030): tried, not forced
        reads_fakes=reads_fakes(governed_sql),  # REQ-1494
        # The engine decides a write's route (its connector may be the only way to the source,
        # REQ-910); a read's route does not depend on it here.
        engine=state.federation_engine.engine if is_mutation else None,
        forced=()
        if is_mutation
        else (
            *_forced_engine(routed, view, rewrites, ctx, state, table_ids),
            *_file_keeps(
                routed,
                tree,
                optimized,
                ctx,
                state,
                _declared,
            ),
        ),
        **(
            {}
            if is_mutation or read_live.live()
            else await _proxy_plan(routed, governed_tree, ctx, state, table_ids)
        ),
    )
    if decision.route == Route.DIRECT and _declared is not None:
        decision = dataclasses.replace(decision, declared=_declared)
    if routed == {"provisa-admin"} and current_catalog_request.get() is not None:
        # REQ-2190: a catalog statement reads the meta domain, and the store that holds meta answers
        # it, under the role such statements run as. One that reads no table is the engine's.
        decision = RouteDecision(
            route=Route.DIRECT,
            source_id="provisa-admin",
            dialect=state.source_dialects["provisa-admin"],
            reason="a catalog statement reads the control plane",
        )
    return decision


def _held_read(
    values_ctes: dict[str, Any], rows_of: dict[str, dict], held_before: dict[int, Any]
) -> dict[tuple[str, str, str], datetime]:
    """Each registered table or view ``values_ctes`` put in from the rows held in memory before
    the statement was optimized (``held_before``, by id), by its (source, schema, table), with when
    those rows were read (REQ-1920)."""
    held: dict[tuple[str, str, str], datetime] = {}
    for name, rows in values_ctes.items():
        row = rows_of.get(name)
        if row is None or held_before.get(row["id"]) is not rows:
            continue
        held[(row["source_id"], row["schema_name"], row["table_name"])] = rows.read_at
    return held


def _refuse_unbound(state: Any, sources: Any) -> None:
    """Refuse a statement that reads a source with no connection in this environment (REQ-1491,
    REQ-1942). Asked of every statement, its route decided now or kept: a source can lose its
    connection with no version of the model a route is kept under moving."""
    rt = state._active_runtime()
    unbound = rt.unbound_sources
    if not unbound or unbound.isdisjoint(sources):
        return
    read = _sources_read()
    if read is not None:
        read.refuse_moved(sources)  # REQ-1914: as a statement routed now is refused first
    from provisa.api.errors import ApiError

    source = min(unbound.intersection(sources))
    raise ApiError(
        409,
        "data.source_unbound",
        f"source {source!r} has no connection in environment {rt.env!r}: bind it, or re-copy it "
        "from the parent",
        source=source,
        env=rt.env,
    )


def _floor_of(state: Any, table_ids: tuple[int, ...], is_mutation: bool) -> dict[str, str]:
    """The operator's floor of a statement's sources (``registry_view.operator_floor``); a read
    live (``core.read_live``, REQ-2471) of a floored table is refused, never sent to the
    replica."""
    from provisa.federation.registry_view import operator_floor

    floor = operator_floor(state, table_ids)
    if not is_mutation:
        read_live.refuse_floored(floor)
    return floor


def _view_answering(
    exec_tree: Any, ctx, state, *, is_mutation: bool, building: str | None = None
) -> Any:
    """The fresh materialized view that answers the governed read ``exec_tree`` (read, never
    changed), rewritten to read it (``mv.view_reinject``), or None. A write is never answered from
    a view, nor a view's build (``building``, its id) from that view, nor a read live
    (``core.read_live``, REQ-2471)."""
    if is_mutation or read_live.live():
        return None
    from provisa.mv.exactness import held_on
    from provisa.mv.load_window import readable_now
    from provisa.mv.view_reinject import reinject

    # REQ-2066: a view outside its load management window answers none of a user's reads.
    return reinject(
        exec_tree,
        readable_now(state.mv_registry.get_fresh(), state),
        ctx,
        held=held_on(state, ctx),
        exclude=building,
    )


async def _read_live_parts(
    exec_tree: Any, governed_tree: Any, ctx, state, table_ids: tuple[int, ...]
) -> tuple[dict, dict]:
    """The live-only tables an engine-answered statement reads, each read live for it
    (``federation.live_only``), by the name the statement gives it: the cache rewrites of those
    landed, and the rows of those inlined (a TTL of 0, REQ-1986). Each part is cut from the
    governed statement's tree lowered to its physical names (REQ-913), never from its text. A part
    the engine reads through the table's attached code source (REQ-2491, ``attach_reads``) is left
    in the statement for the engine to read there."""
    from provisa.api.data.materialization import mat_live_part, statement_reads
    from provisa.federation.live_only import attach_reads, cut, live_only_tables

    tables = live_only_tables(state, table_ids)
    if not tables:
        return {}, {}
    from provisa.compiler.sql_rewrite import lowered_to_physical

    # The governed tree is read and never changed (_optimize_and_route): it is lowered as a copy.
    physical = lowered_to_physical(governed_tree.copy(), ctx)
    reads = {r.row["id"]: r for r in statement_reads(state, exec_tree, table_ids) if r.row}
    rewrites: dict = {}
    inline: dict = {}
    for table in tables:
        part = cut(physical, table)
        if attach_reads(state, part):
            continue
        await mat_live_part(reads[table["id"]], part, state, rewrites, inline)
    return rewrites, inline


def _forced_engine(
    routed: set[str],
    view: Any,
    rewrites: dict,
    ctx: Any,
    state: Any,
    table_ids: tuple[int, ...],
) -> tuple[str, ...]:
    """Why the engine must run a read, whatever else holds of it (REQ-863's not_forced gate):
    each condition named for the route's reason."""
    from provisa.api.region_ops_views import reads_region_views

    # A live-only part is read live for the engine when the engine runs the statement; on its
    # own it sends nothing there -- its source may answer the statement itself (REQ-2000).
    forced: list[str] = []
    if view is not None:
        # The view is stored where the engine reads it: no source's driver knows it.
        forced.append(f"read from materialized view {view.mv.id!r}")
    from provisa.federation.connector_contract import contract_for

    proxied = (
        len(routed) == 1
        and contract_for(state.source_types.get(next(iter(routed)), "")) is not None
    )
    if rewrites and not proxied:
        # A source with a proxy has its own rows landed: trusted_to_answer says why.
        forced.append("reads landed rows (a materialized cache table)")
    from provisa.transpiler.router import API_SOURCES, CODE_SOURCES

    for sid in sorted(routed):
        # An API or a code source holds no connection by design: its rows are landed.
        if state.source_types.get(sid) in API_SOURCES | CODE_SOURCES:
            continue
        if sid != "provisa-admin" and not state.source_pools.has(sid):
            forced.append(f"source {sid!r} has no direct connection on this node")
    if "provisa-admin" in routed and reads_region_views(ctx, table_ids):
        forced.append("an ops view over this region's own record or state")
    if any(tid in ctx.kept for tid in table_ids):
        # REQ-1942: a table's kept mutations are applied from its change log, in the environment's
        # schema on the control plane, which the engine reads as its provisa_admin catalog; no
        # source's login reads the control plane (REQ-2387).
        forced.append("reads kept mutations (the environment's change log)")
    return tuple(forced)


def _file_keeps(
    routed: set[str],
    tree: Any,
    optimized: bool,
    ctx: Any,
    state: Any,
    declared: FileDeclared | None,
) -> tuple[str, ...]:
    """Why the engine must run a read of a SQLite source, where the file itself would not answer as
    it does by what it ``declared`` (REQ-1660, ``transpiler.sqlite_direct``). ``tree``, the
    statement a direct read would send, is read and never changed."""
    if not answered_by_file(routed, state):
        return ()
    from provisa.compiler.sql_rewrite import lowered_to_physical, strip_catalog_tree

    # As the DIRECT route lowers it (_govern_and_route, _govern_and_route_compiled).
    physical = (
        strip_catalog_tree(tree.copy()) if optimized else lowered_to_physical(tree.copy(), ctx)
    )
    why = file_keeps(physical, state, min(routed), declared)
    return () if why is None else (why,)


def answered_by_file(sources: Any, state: Any) -> bool:
    """Whether every one of ``sources`` is a file whose declared types decide what of it is read
    directly (REQ-1660)."""
    from provisa.core.source_type_descriptor import types_with

    by_file = types_with("direct_by_declared_types")
    return bool(sources) and all(state.source_types.get(sid) in by_file for sid in sources)


def file_keeps(
    physical: Any, state: Any, source_id: str, declared: FileDeclared | None
) -> str | None:
    """Why the read ``physical`` of the SQLite source ``source_id``, in the file's own names, is
    the engine's by what the file ``declared``; None where the file answers it as the engine does
    (REQ-1660)."""
    from provisa.federation.typed_transpile import source_column_types
    from provisa.transpiler.sqlite_direct import as_registered, engine_keeps

    if declared is None:
        # A remote file (REQ-1997), one not read yet since the server started, or one gone.
        return f"what the file of {source_id!r} declares is not read on this node"
    # Only what the statement reads: the source's every column was typed for each new statement.
    named = {table.name.lower() for table in physical.find_all(sqlglot.exp.Table)}
    registered = {
        table: columns
        for schemas in source_column_types(state, source_id, named).values()
        for tables in schemas.values()
        for table, columns in tables.items()
    }
    why = engine_keeps(physical, as_registered(declared.tables, registered))
    return None if why is None else f"the file of {source_id!r} is not asked for {why}"


def mark_file_columns(
    physical: Any, state: Any, source_id: str, declared: FileDeclared | None
) -> None:
    """The columns ``physical`` answers from a SQLite file marked with the types it ``declared``
    when :func:`file_keeps` kept nothing of it, in place (REQ-1660). What it declares now is not
    asked: that may have changed since the statement was routed. A write answers no read."""
    from provisa.transpiler.sqlite_direct import mark_declared

    if not answered_by_file((source_id,), state) or not isinstance(physical, sqlglot.exp.Query):
        return
    if declared is None:
        raise RuntimeError(f"a read of the file of {source_id!r} was routed with no types of it")
    mark_declared(physical, declared.tables)


async def _proxy_plan(
    routed: set[str],
    governed_tree: Any,
    ctx: Any,
    state: Any,
    table_ids: tuple[int, ...],
) -> dict[str, Any]:
    """The trusted_to_answer gate's input (REQ-863, REQ-1756): whether the one source's proxy
    plans the statement's read as its complete dataset, and if not, why. The proxy reads the
    governed statement's tree (REQ-913, connector_contract.Read) and never changes it."""
    if len(routed) != 1:
        return {}
    (sid,) = routed
    from provisa.federation.connector_contract import Read, contract_for

    proxy = contract_for(state.source_types.get(sid, ""))
    if proxy is None:
        return {}
    tables = [t for t in getattr(state, "tables", None) or [] if t.get("id") in set(table_ids)]
    from provisa.transpiler.router import CODE_SOURCES

    # REQ-2100: a code source answers a statement over any of its tables, joined in DuckDB.
    if len(tables) != 1 and state.source_types.get(sid, "") not in CODE_SOURCES:
        return {"incomplete": "the statement reads more than one of its tables"}
    if state.source_types.get(sid, "") in CODE_SOURCES:
        from provisa.codesource.direct import direct_tables

        # Complete exactly when the statement is read DIRECT from its code: the one test the
        # materialization step leaves its tables unlanded by. Any other is landed there, and the
        # engine reads where it landed.
        if not direct_tables(state, table_ids, governed_tree):
            return {
                "complete_dataset": False,
                "incomplete": "its tables are read where they landed",
            }
    plan = await proxy.plan(
        state,
        Read(
            table=tables[0],
            name=tables[0]["table_name"],
            statement=governed_tree,
            source_id=sid,
        ),
        ctx,
    )
    return {"complete_dataset": plan.complete_dataset, "incomplete": plan.incomplete_because}


async def _kept_lowering(memo: dict[str, Any], lower: Callable[[], Any]) -> Any:
    """A governed statement lowered to catalog-physical, as a tree. The lowering is a function of
    the governed statement and the role's compilation context — both fixed for a governed
    statement (a kept one answers only while that context is the same object) — so it is derived
    once and kept in the statement's ``memo``; every later execution, whatever its bound values,
    reuses it. The tree returned is the kept one and is never changed: a stage that changes the
    tree it is handed is handed a copy (REQ-913), and a repeat no stage changes copies nothing
    (REQ-1877).

    REQ-1882: the lowering is sqlglot rewrite work; off-loaded (see ``_off_loop``). Requests that
    need it at the same time lower it once (REQ-2404)."""
    lowered = memo.get("catalog_physical")
    if lowered is not None:
        return lowered

    async def build() -> tuple[Any, bool]:
        memo["catalog_physical"] = await _off_loop(lower)
        return memo["catalog_physical"], True

    return await planned(DecisionSlot(memo, _LOWERING), build)


def _kept_lowering_text(memo: dict[str, Any]) -> str:
    """The kept lowering's (:func:`_kept_lowering`) PostgreSQL text, written once: the kept tree
    is never changed, so its text is kept with it (REQ-913, REQ-1877)."""
    text = memo.get("catalog_physical_sql")
    if text is None:
        text = memo["catalog_physical"].sql(dialect="postgres")
        memo["catalog_physical_sql"] = text
    return text


def _kept_binds(memo: dict[str, Any]) -> bool:
    """Whether the kept lowering (:func:`_kept_lowering`) names a parameter column, the one thing
    ``bind_statement`` changes a statement for (``nf_extractor.bind_parameters``: a statement
    naming no ``_nf_`` column is returned as it is). Decided once on the kept tree (REQ-913)."""
    binds = memo.get("catalog_physical_binds")
    if binds is None:
        import sqlglot.expressions as exp

        from provisa.compiler.nf_extractor import _NF_PREFIX

        binds = any(
            c.name.startswith(_NF_PREFIX) for c in memo["catalog_physical"].find_all(exp.Column)
        )
        memo["catalog_physical_binds"] = binds
    return binds


async def _bound_statement(
    tree: Any,
    params: list | None,
    state: Any,
    ctx: Any,
    table_ids: tuple[int, ...],
    read_keys: Callable[[Any], Awaitable[list]],
    *,
    code_table_ids: tuple[int, ...],
    kept_unbound: bool,
) -> Any:
    """REQ-1986: ``materialization.bind_statement`` of ``tree``, the one binding step. A kept
    lowering that names no parameter column (``kept_unbound``: :func:`_kept_binds` decided it once,
    on the kept tree) has nothing to bind -- ``nf_extractor.bind_parameters`` returns such a
    statement as it is -- so it is returned as it is without deriving the binding's inputs (the
    context's and code tables' parameters, the frozen and real parameter columns) per call.
    ``read_keys``: a read cut out of the governed statement, routed as a step of it
    (:func:`_key_reader`)."""
    from provisa.compiler.nf_extractor import Bound

    if kept_unbound:
        return Bound(tree, params or [], {}, {})
    from provisa.api.data.materialization import bind_statement

    return await bind_statement(
        tree,
        params,
        state,
        ctx,
        table_ids,
        read_keys,
        context_parameters(ctx) - _code_parameters(state, code_table_ids, tree),
    )


def _key_reader(
    table_ids: tuple[int, ...],
    gov_ctx: Any,
    state: Any,
    route: Callable[[Any, tuple[int, ...]], Awaitable["_Plan"]],
) -> Callable[[Any], Awaitable[list]]:  # REQ-1986, REQ-039, REQ-1044, REQ-1909
    """The read of a parameter's values (``materialization._join_keys``): ``route`` routes a read
    cut out of the governed statement as a step of it, given the statement's own tables it reads
    (of ``table_ids``) -- the parameter's own table is not among them -- and the first value of
    each row it answers is returned. It runs before the statement does, so under its own audit
    record, the request's deadline and the role's time limit (:func:`_execute_plan`), and with
    the org's tier ceilings and the capped sources it reads live bound (:func:`_capped`): the
    statement's plan does not exist yet to carry them.

    REQ-1986: the read asks for at most the calls cap
    (``parameter_binding.CALLS_SETTING``) plus two rows. Its rows are distinct, so at most one
    is NULL, which asks nothing (``nf_extractor._distinct_values``); a read that has more values
    than the cap still answers more than the cap and is refused by it, and one within the cap
    answers every value."""

    async def read(key: Any) -> list:
        from provisa.compiler.stage2 import read_table_ids
        from provisa.core import settings_registry
        from provisa.core.parameter_binding import CALLS_SETTING

        reads = set(read_table_ids(key, gov_ctx))
        # The binder's tree is never changed (REQ-913): the limit is put on a copy.
        bounded = key.copy().limit(settings_registry.value(CALLS_SETTING) + 2)
        plan = await route(bounded, tuple(t for t in table_ids if t in reads))
        return [row[0] for row in (await _execute_plan(await _capped(plan, state))).rows]

    return read


async def _kept_engine_form(
    memo: dict[str, Any],
    exec_sql: str,
    state: Any,
    derive: Callable[[], Awaitable[Any]],
    *,
    indexes: int = 0,
) -> Any:
    """What the ENGINE branch derives from the routed statement text — the unknown-catalog check,
    the literal-predicate carry (REQ-1880), the catalog fold (REQ-1730) and the engine transpile —
    is a function of that text, the registry, the replica routes and the bound engine. The registry
    is fixed for a kept statement (it answers only within one schema generation), so the product is
    kept in the statement's ``memo`` and answers only for the exact text it was derived from, the
    engine it was derived for, the session zone written into it (REQ-2171) and the replica routes
    its tables were addressed by, which change within one schema generation (REQ-826, REQ-1942): an
    optimization that rewrites the text (a hot-table inline follows the data), a swapped engine, a
    SET or a table read elsewhere derives it again. A refusal raises and is never kept. ``indexes``: the turn of the copies' indexes a compiled
    statement's nested reads are stated by (REQ-2404)."""

    async def build() -> tuple[Any, bool]:
        return await derive(), True

    # Taken before the form is derived: routes that change meanwhile leave it behind.
    under = (exec_sql, zone_cache_key(), indexes, state.replica_routes.generation)
    return await planned(DecisionSlot(memo, _ENGINE_FORM, (state.federation_engine,), under), build)


def _name_kept_copies_by_schema(tree: Any, source_catalogs: set[str], engine: Any) -> None:
    """On an engine whose SQL names no catalog, each API source's kept copy ``tree`` reads
    (``engine_cache.cache_location``: under the engine's own store) is named by its schema alone,
    in place: it is landed in that schema, and the catalog fold (REQ-1730) is for a source's
    tables. ``source_catalogs`` are the catalogs a statement names anything else by."""
    if engine.engine.catalog_qualified:
        return
    for table in tree.find_all(sqlglot.exp.Table):
        catalog = table.catalog
        if catalog and catalog not in source_catalogs and engine.names_its_store(catalog):
            table.set("catalog", None)


async def _kept_physical(
    memo: dict[str, Any], exec_sql: str, state: Any, derive: Callable[[], Awaitable[Any]]
) -> tuple[Any, str]:
    """:func:`_kept_engine_form` of the routed statement's physical tree (``derive``) with its
    render: the tree and its text, kept together (REQ-913). The text is written from a copy, so
    the kept tree is the one the federation runtime produced."""
    engine = state.federation_engine

    async def _forms() -> tuple[Any, str]:
        tree = await derive()
        return tree, engine.render(tree.copy())

    return await _kept_engine_form(memo, exec_sql, state, _forms)


def _kept_span_attrs(
    memo: dict[str, Any],
    semantic_sql: Any,
    role_id: str,
    query_text: str,
    audit: PendingAudit | None,
) -> dict[str, str] | None:
    """``_plan_span_attrs`` for a governed statement: its inputs are the statement's own governed
    tree (or its text, REQ-913), role and request text, so the table/domain attributes are parsed out once and kept in
    its ``memo``. Each plan gets its own dict."""
    if audit is None:
        return None
    attrs = memo.get("span_attrs")
    if attrs is None:
        attrs = _plan_span_attrs(semantic_sql, role_id, query_text, audit)
        memo["span_attrs"] = attrs
    if attrs is None:
        return None
    # REQ-1877: the plan is its shape's; the text is this request's, never the first one's.
    return {**attrs, "provisa.query_text": query_text}


def _stored_views_read(
    memo: dict[str, Any], tree: Any, state: Any, *, kept: bool
) -> tuple[str, ...]:
    """``view_read.stored_views_read`` of the routed statement ``tree`` (read, never changed).
    ``kept``: it is the kept lowering the statement's ``memo`` is of, so the answer is kept there
    too, under the views' generation."""
    from provisa.mv.view_read import stored_views_read

    if state.mv_registry.empty:
        return ()
    if not kept:
        return stored_views_read(tree, state)
    generation = state.mv_registry.generation
    held = memo.get("stored_views")
    if held is None or held[0] != generation:
        held = memo["stored_views"] = (generation, stored_views_read(tree, state))
    return held[1]


def _kept_refs_view(memo: dict[str, Any], governed: Any, view_map: dict, gov: Any) -> bool:
    """Whether the governed statement (its tree, read and never changed: REQ-913) names a
    ``__derived__`` view of this view map, under any name the reader's governance ``gov`` reads
    the view by."""
    kept = memo.get("refs_view")
    if kept is not None and kept[0] is view_map:
        return kept[1]
    import sqlglot.expressions as exp

    from provisa.compiler.view_expand import view_of
    from provisa.mv.view_read import view_names

    names = view_names(view_map, gov.table_map)
    refs = any(view_of(t, view_map, names) is not None for t in governed.find_all(exp.Table))
    memo["refs_view"] = (view_map, refs)
    return refs


def _kept_is_write(memo: dict[str, Any], compiled: Any) -> bool:
    """Whether the compiled statement (its tree: REQ-913) writes (``write_admission.is_write``),
    decided once and kept in the governed statement's ``memo``, whose statement it is (REQ-2403):
    a repeat does not walk the tree again."""
    writes = memo.get("is_write")
    if writes is None:
        from provisa.compiler.write_admission import is_write

        writes = is_write(compiled)
        memo["is_write"] = writes
    return writes


def _kept_probe_bounds(memo: dict[str, Any], governed: Any) -> bool:
    """Whether a buffered DIRECT read of this statement (its tree: REQ-913) can be bounded at
    threshold+1 rows (REQ-1224): a query. Anything else keeps the engine route the threshold has
    always used."""
    bounds = memo.get("probe_bounds")
    if bounds is None:
        import sqlglot.expressions as exp

        bounds = isinstance(governed, (exp.Select, exp.Union))
        memo["probe_bounds"] = bounds
    return bounds


def _catalog_views_read(ctx: Any, table_ids: Any) -> list[str]:
    """REQ-2190: the catalog views of the meta domain among ``table_ids``, as a client names them."""
    from provisa.security.rights import SQL_CATALOG_TABLES

    read = set(table_ids)
    return sorted(
        {
            f"{tm.domain_id}.{tm.table_name}"
            for tm in ctx.tables.values()
            if tm.table_id in read
            and (tm.domain_id, tm.original_table_name or tm.table_name) in SQL_CATALOG_TABLES
        }
    )


def _refuse_catalog_views_off_the_admin_terminal(ctx: Any, table_ids: Any) -> None:
    """REQ-2190: what a catalog view and its row scope read of a statement, the admin terminal alone
    tells it. On any other route they would read a setting nothing gave them, so the statement is
    refused by name, whatever an engine would make of CURRENT_SETTING."""
    from provisa.transpiler.metadata_settings import CatalogViewRefused

    read = _catalog_views_read(ctx, table_ids)
    if read:
        raise CatalogViewRefused(read[0])


def _catalog_settings(
    gov_ctx: Any, ctx: Any, state: Any, source_id: str, table_ids: Any
) -> dict[str, str] | None:
    """REQ-2190: what a statement reading a catalog view of the meta domain is told of the
    request; None for any other, which pays no round trip for settings."""
    from provisa.pgwire.catalog_data import served_database_name
    from provisa.security.masking import columns_masked_for
    from provisa.transpiler.metadata_settings import statement_settings

    if source_id != "provisa-admin":
        return None
    # REQ-2131: the columns the role reads under a mask, which its catalog lists nullable.
    masked = columns_masked_for(state.masking_rules, gov_ctx.role_id)
    request = current_catalog_request.get()
    if request is not None:
        return statement_settings(
            gov_ctx.role_id,
            gov_ctx.can_write,
            request.database,
            bool(state.schema_build_cache.get("domain_prefix", False)),
            masked=masked,
            session=request.session,
            scope=gov_ctx.meta_scope,
        )
    if not _catalog_views_read(ctx, table_ids):
        return None
    return statement_settings(
        gov_ctx.role_id,
        gov_ctx.can_write,
        served_database_name(state),
        bool(state.schema_build_cache.get("domain_prefix", False)),
        masked=masked,
        scope=gov_ctx.meta_scope,
    )


def _direct_terminal_serves(decision: Any, state: Any) -> bool:
    """Whether the router's decision lands on the DIRECT terminal proper — one source on its own
    pooled driver (``_run_plan_terminal``'s last branch), which is the read the threshold probe
    bounds. The admin store is not that terminal."""
    from provisa.transpiler.router import Route

    if decision.route != Route.DIRECT:
        return False
    source_id = decision.source_id
    return source_id != "provisa-admin" and state.source_pools.has(source_id)


async def _await_source_servers(decision: Any, sources: Any, state: Any) -> None:
    """A statement the engine computes over a source read through its own server (a files, a
    SaaS or an AskAmerica adapter) runs once that server serves. The engine attaches its sources
    first -- which starts a server not yet started -- then the statement waits for any still
    starting, at most ``STATEMENT_START_WAIT_SECONDS`` in all; past that it is refused naming the
    source and that it is starting (503), never handed to the engine naming a relation it could
    not attach (a binder error), and never left to run out its request. The files the statement
    reads are asked for where the engine runs it (``EngineRuntime``)."""
    import asyncio

    from provisa.transpiler.router import Route

    if decision.route != Route.ENGINE:
        return
    from provisa.federation.pgwire_replica import STATEMENT_START_WAIT_SECONDS, await_serving
    from provisa.federation.strategy import read_through_its_server

    # REQ-2031: a source every table of which never expires and has landed is read from its
    # replicas alone; nothing contacts it, so there is no server of it to wait for. A source the
    # engine reads with a connector of its own (Splunk on Trino) is not read through its server
    # either, though a discovery call may have started one.
    engine = state.federation_engine.engine
    kept = state.replica_routes.kept_sources
    served = [
        (sid, state.source_types.get(sid, ""))
        for sid in sorted(sources)
        if read_through_its_server(engine, state.source_types.get(sid, "")) and sid not in kept
    ]
    if not served:
        return
    backend = engine.backend
    # The attach is the engine's own (idempotent; a complete one is not walked again). An engine
    # that attaches nothing reads such a source from its replica, and has no server to wait for.
    attach = getattr(backend, "_attached_runtime", None)
    if attach is not None:
        await attach(state)
    deadline = asyncio.get_running_loop().time() + STATEMENT_START_WAIT_SECONDS
    for source_id, source_type in served:
        remaining = max(0.0, deadline - asyncio.get_running_loop().time())
        await asyncio.to_thread(await_serving, source_id, source_type, remaining)
    # What the attach above left unattached because a server was still starting is attached now
    # that each serves, before the statement names it.
    attach_started = getattr(backend, "attach_started", None)
    if attach_started is not None:
        await attach_started(state, {source_id for source_id, _ in served})


async def _route_by_model(
    exec_tree: Any,
    governed_sql: str,
    gov_ctx,
    ctx,
    state,
    role_id,
    *,
    keeps_compiled: bool = False,
    **kw,
):
    """The statement routed (:func:`_routed_by_model`), kept or not, and the small tables it reads
    made hot for the next one where its route says so (REQ-236): the engine's reads, and any read
    of a table declared ``hot: true``. One the compiled adapter keeps on the engine
    (``keeps_compiled``, :func:`_kept_compiled`) promotes as one sent to its source does. Asked of
    a kept route too: the hot tier is emptied by a new model stamp with the route still standing."""
    from provisa.api.data.materialization import promote_on_read
    from provisa.transpiler.router import Route

    # REQ-1366: a row rule may read a table the statement does not name, held hot, kept in a
    # replica, an API source or a windowed view: the checks below and in the routing stage
    # (replica, window, live, hot and API inlining) count every table the governed statement
    # reads, as its routing does (stage2.extract_sources).
    memo = kw.get("memo")
    kw["table_ids"] = (
        _read_by(kw["table_ids"], kw["governed_tree"], gov_ctx)
        if memo is None
        else _kept_read_by(memo, kw["table_ids"], kw["governed_tree"], gov_ctx)
    )
    routed = await _routed_by_model(exec_tree, governed_sql, gov_ctx, ctx, state, role_id, **kw)
    promote_on_read(
        state,
        routed[0],
        (*kw["table_ids"], *kw["views_read"]),
        by_engine=routed[1].route == Route.ENGINE and not _kept_compiled(state, keeps_compiled),
    )
    return routed


async def _routed_by_model(exec_tree: Any, governed_sql: str, gov_ctx, ctx, state, role_id, **kw):
    """REQ-2403: :func:`_optimize_and_route_cached`, asked once per version of the model for a
    kept statement (``memo``, ``kept_shape``) of a model nothing is held beside. The routes, the
    engine and the registry a decision reads are the model's (``federation.model_answers``), and a
    decision is kept only when nothing filled, inlined or answered the statement; with no view
    registered and no row held hot, nothing can have since."""
    # Every surface's statement passes here, kept or not, once per request.
    from provisa.mv.view_rebuild import refuse_redefined

    await refuse_redefined(state, kw["governed_tree"], gov_ctx, building=kw.get("building"))
    memo = kw.get("memo")
    answers = (
        answers_in_force(state)
        if memo is not None
        and kw.get("kept_shape") is not None
        and not kw.get("is_mutation")
        and kw.get("steward_hint") is None
        and current_catalog_request.get() is None
        # REQ-2471: a read live is routed as its own (_optimize_and_route_cached).
        and not read_live.live()
        else None
    )
    if answers is None or not holds_no_rows_aside(state, (*kw["table_ids"], *kw["views_read"])):
        return await _optimize_and_route_cached(
            exec_tree, governed_sql, gov_ctx, ctx, state, role_id, **kw
        )
    assert memo is not None
    routed: list[Any] = []

    async def build() -> tuple[Any, bool]:
        result = await _optimize_and_route_cached(
            exec_tree, governed_sql, gov_ctx, ctx, state, role_id, **kw
        )
        routed.append(result)
        kept = _route_slot(memo, state).cached()
        if kept is None or kept[0] is not result[1]:
            return (result[1], frozenset()), False
        return kept, True

    slot = DecisionSlot(memo, _MODEL_ROUTE, (answers,))
    if answers.fills:
        # Routing it may fetch rows, which each request waits for itself and no other waits on.
        kept = slot.cached()
        if kept is None:
            kept, keeps = await build()
            if keeps:
                slot.keep(kept)
    else:
        kept = await planned(slot, build)
    if routed:
        return routed[-1]
    _refuse_unbound(state, kept[1])
    return exec_tree, kept[0], False, set(kept[1]), (), {}


async def _optimize_and_route_cached(
    exec_tree: Any,
    governed_sql: str,
    gov_ctx,
    ctx,
    state,
    role_id: str,
    *,
    governed_tree: Any,
    table_ids: tuple[int, ...],
    views_read: tuple[int, ...],
    nf_args=None,
    has_json_extract=False,
    is_mutation=False,
    steward_hint: str | None = None,
    extra_selections: dict | None = None,
    read_args: dict | None = None,
    building: str | None = None,
    kept_shape: str | None = None,
    memo: dict[str, Any] | None = None,
):
    """REQ-1877 routing addendum: cache `_optimize_and_route`'s output for the ONE case proven
    safe — see `provisa/compiler/compiled_query_cache.py`'s "ROUTING-DECISION CACHING" section
    before touching this.

    `would_materialize_optimize(exec_tree, state)` (`provisa/api/data/materialization.py`) is
    re-run on EVERY call, hit or miss alike (cheap, no I/O — it mirrors
    `_materialize_api_to_engine_cache`'s own control flow table-by-table using the same in-memory
    lookups). When it returns True, caching is skipped entirely and the full, unmodified
    `_optimize_and_route` runs — identical to pre-addendum behavior, including the live hot-table
    check. Only when it returns False (a structural guarantee that no live/time-varying branch
    inside `_materialize_api_to_engine_cache` can fire for this call) is the routing cache
    consulted; on that path `_optimize_and_route` is itself a pure function of (exec-SQL shape,
    role, schema generation), proven by the module docstring's earlier `validate_sql` write-up
    applying identically to `extract_sources`/`decide_route` (structural, no literal or live
    dependency) once the live branch is ruled out.

    ``kept_shape``: set when ``exec_tree`` is a kept statement (``_kept_lowering``), never
    changed: its PostgreSQL text, kept with it. A cache hit then reads the tree and copies
    nothing; ``_optimize_and_route``, which changes the tree it is handed, is handed a copy
    (REQ-913, REQ-1877). None: ``exec_tree`` is the caller's to change, and its text is written
    here.

    ``memo``: the kept governed statement's own (``_kept_lowering``), given with ``kept_shape``.
    The decision this function reaches through the routing cache is kept in it too
    (:func:`_kept_route`), so a repeat of a kept plan neither walks the statement again nor asks
    the routing cache (REQ-2403). A kept statement given no arguments of its own whose only
    optimization is rows held hot keeps its routed result there under the hot tier's generation
    (:func:`_hot_route_slot`, REQ-232).
    """
    from provisa.api.data.materialization import would_materialize_optimize

    def _routed_tree() -> Any:
        return exec_tree if kept_shape is None else exec_tree.copy()

    if read_live.live():
        # REQ-2471: routed as its own, past every route kept for its shape, which may have been
        # decided with rows held hot, a view or a replica answering it.
        return await _optimize_and_route(
            _routed_tree(),
            governed_sql,
            gov_ctx,
            ctx,
            state,
            governed_tree=governed_tree,
            table_ids=table_ids,
            views_read=views_read,
            nf_args=nf_args,
            has_json_extract=has_json_extract,
            is_mutation=is_mutation,
            steward_hint=steward_hint,
            extra_selections=extra_selections,
            read_args=read_args,
            building=building,
        )

    _slot = None
    if (
        memo is not None
        and kept_shape is not None
        and not is_mutation
        and steward_hint is None
        and current_catalog_request.get() is None
    ):
        _slot = _route_slot(memo, state)
    if _slot is not None:
        assert memo is not None
        _kept_decision = _kept_route(
            memo, _slot, state, exec_tree, ctx, (*table_ids, *views_read), building
        )
        if _kept_decision is not None:
            _refuse_unbound(state, _kept_decision[1])
            return exec_tree, _kept_decision[0], False, set(_kept_decision[1]), (), {}

    # A request's route hint is the request's own: its decision is not the shape's to keep. A
    # statement a view answers depends on the view being fresh now: never the shape's to keep.
    # REQ-2190: nor is a catalog statement's: a form can read as a client's own statement does
    # (CAST(NULL AS TIMESTAMPTZ)), which must not inherit the control plane as its route.
    _live = (
        steward_hint is not None
        or current_catalog_request.get() is not None
        or would_materialize_optimize(
            exec_tree, state, table_ids=(*table_ids, *views_read), kept=kept_shape is not None
        )
        or _view_answering(exec_tree, ctx, state, is_mutation=is_mutation, building=building)
        is not None
    )
    if _live and _slot is not None and steward_hint is None:
        _hot_slot = _hot_route_slot(
            memo, state, exec_tree, ctx, (*table_ids, *views_read), building
        )
        if _hot_slot is not None and not (nf_args or read_args or extra_selections):
            return await _hot_routed(
                _hot_slot,
                state,
                lambda: _optimize_and_route(
                    exec_tree.copy(),
                    governed_sql,
                    gov_ctx,
                    ctx,
                    state,
                    governed_tree=governed_tree,
                    table_ids=table_ids,
                    views_read=views_read,
                    has_json_extract=has_json_extract,
                    building=building,
                ),
            )
    if _live:
        return await _optimize_and_route(
            _routed_tree(),
            governed_sql,
            gov_ctx,
            ctx,
            state,
            governed_tree=governed_tree,
            table_ids=table_ids,
            views_read=views_read,
            nf_args=nf_args,
            has_json_extract=has_json_extract,
            is_mutation=is_mutation,
            steward_hint=steward_hint,
            extra_selections=extra_selections,
            read_args=read_args,
            building=building,
        )

    from provisa.compiler.compiled_query_cache import RoutingOutcome, routing_cache_key

    # The key is the statement's shape: written here, as the cache's key, not read again (its
    # digest is the tree's, REQ-913, and held by the text); a kept statement's is kept with it.
    _shape = exec_tree.sql(dialect="postgres") if kept_shape is None else kept_shape
    _rt_key = routing_cache_key(
        _shape,
        role_id,
        state.schema_boot_id,
        state.schema_version,
        state.replica_routes.generation,
        exec_tree,
    )
    _cached = state.routing_cache.get(_rt_key)
    if _cached is not None:
        _refuse_unbound(state, _cached.sources)
        from provisa.transpiler.router import Route, RouteDecision

        decision = RouteDecision(
            route=Route(_cached.route),
            source_id=_cached.source_id,
            dialect=_cached.dialect,
            reason=_cached.reason,
            declared=_cached.declared,
        )
        if _slot is not None:
            _slot.keep((decision, frozenset(_cached.sources)))
        return exec_tree, decision, False, set(_cached.sources), (), {}

    result = await _optimize_and_route(
        _routed_tree(),
        governed_sql,
        gov_ctx,
        ctx,
        state,
        governed_tree=governed_tree,
        table_ids=table_ids,
        views_read=views_read,
        nf_args=nf_args,
        has_json_extract=has_json_extract,
        is_mutation=is_mutation,
        extra_selections=extra_selections,
        read_args=read_args,
        building=building,
    )
    _exec_tree_out, decision, optimized, sources, opt_labels, _ = result
    # Guaranteed by would_materialize_optimize(exec_tree, state) being False (see module
    # docstring): no rewrite/inline/drop branch had anything to act on, so the statement passed
    # through unchanged
    # and no optimization fired. Only cache when that guarantee actually held for THIS call — a
    # defensive check, never expected to be False, but a correctness invariant is never trusted
    # unverified.
    if not optimized and not opt_labels and _exec_tree_out.sql(dialect="postgres") == _shape:
        state.routing_cache.put(
            _rt_key,
            RoutingOutcome(
                route=str(
                    decision.route.value if hasattr(decision.route, "value") else decision.route
                ),
                source_id=decision.source_id,
                dialect=decision.dialect,
                reason=decision.reason,
                sources=frozenset(sources),
                declared=decision.declared,
            ),
        )
        if _slot is not None:
            _slot.keep((decision, frozenset(sources)))
    return result


def _hot_route_slot(
    memo: Any,
    state: Any,
    exec_tree: Any,
    ctx: Any,
    read_ids: tuple[int, ...],
    building: str | None,
) -> DecisionSlot | None:
    """Where the route of a kept statement (``_kept_lowering``, given no arguments of its own) the
    API stage only puts rows held hot into is kept (REQ-232, REQ-1877): beside the decision's own
    registry and settings (:func:`_route_slot`), under the hot tier's generation, which moves
    whenever a table's held rows change, and the views' (a fresh view answering it is asked first,
    and moves that). None when the stage does more than that, or a view answers the statement.

    The generation is taken before the statement is routed: a change meanwhile leaves the route
    behind, and the next request routes it again."""
    from provisa.api.data.materialization import inlines_hot_rows_only

    hot = getattr(state, "hot_manager", None)
    if hot is None:
        return None
    generation = hot.generation
    if not inlines_hot_rows_only(exec_tree, state, table_ids=read_ids, kept=True):
        return None
    if _view_answering(exec_tree, ctx, state, is_mutation=False, building=building) is not None:
        return None
    return DecisionSlot(
        memo,
        _HOT_ROUTE,
        (state.federation_engine,),
        (
            state.schema_boot_id,
            state.schema_version,
            state.replica_routes.generation,
            *governance_settings(state),
            generation,
            state.mv_registry.generation,
            building,
        ),
    )


async def _hot_routed(slot: DecisionSlot, state: Any, route: Callable[[], Awaitable[tuple]]):
    """The routed statement :func:`_hot_route_slot` keeps, or the one ``route`` gives, kept when
    rows held hot were all the optimization stage put in. The kept tree is never handed out: each
    request is given its own copy, which the stages after routing may change."""
    kept = slot.cached()
    if kept is None:
        tree, decision, optimized, sources, labels, held = await route()
        if labels and all(label.startswith(_HOT_INLINE) for label in labels):
            # The rows held hot and when they were read are kept with it: the slot is left behind
            # when they are held again (_hot_route_slot).
            slot.keep((tree.copy(), decision, optimized, frozenset(sources), labels, held))
        return tree, decision, optimized, sources, labels, held
    tree, decision, optimized, sources, labels, held = kept
    _refuse_unbound(state, sources)
    return tree.copy(), decision, optimized, set(sources), labels, dict(held)


def _kept_compiled(state: Any, keeps_compiled: bool) -> bool:
    """Whether a read the engine runs is one the compiled adapter keeps (REQ-2404):
    ``keeps_compiled``, it is of a front whose engine reads it keeps, and the engine bound is one
    it keeps reads on. Such a read holds no table for the engine's reads and is given no rows held
    for them (REQ-236): rows put into a statement are judged on each request, by Python alone."""
    return keeps_compiled and state.federation_engine.keeps_reads


async def _hot_rows(
    state: Any,
    memo: dict[str, Any] | None,
    table_ids: tuple[int, ...],
    views_read: tuple[int, ...],
    governed_sql: str,
    governed_tree: Any,
    gov_ctx: Any,
    ctx: Any,
    *,
    is_mutation: bool,
    has_json_extract: bool = False,
    steward_hint: str | None = None,
    keeps_compiled: bool = False,
) -> "Answering | None":
    """The rows held hot a statement may be answered from (``HotTableManager.confirm``, REQ-231):
    of the tables and views it reads and of each table a row rule reads (REQ-1366), as
    :func:`_route_by_model` counts them. None with no hot tier. A write is given none: rows put in
    for the table it writes are not that table, and what it reads is to be its source's own; nor is
    a read live (``core.read_live``, REQ-2471). A read that goes straight to its own source is given those of the tables held for every read
    alone (REQ-236): it reads the others' current rows there, and asks nothing about them. So is
    one the compiled adapter keeps on the engine (``keeps_compiled``, :func:`_kept_compiled`)."""
    hot = getattr(state, "hot_manager", None)
    if hot is None:
        return None
    if is_mutation or read_live.live():
        return await hot.confirm(state.federation_engine, ())
    named = (
        _read_by(table_ids, governed_tree, gov_ctx)
        if memo is None
        else _kept_read_by(memo, table_ids, governed_tree, gov_ctx)
    )
    read = (*named, *views_read)
    if _kept_compiled(state, keeps_compiled):
        given = await hot.confirm(state.federation_engine, hot.of_every_read(read))
        return given.of_every_read()
    if hot.held_for_the_engine(read) and await _goes_to_its_source(
        state,
        memo,
        named,
        frozenset(hot.entries_for(hot.of_every_read(read))),
        governed_sql,
        governed_tree,
        gov_ctx,
        ctx,
        has_json_extract=has_json_extract,
        steward_hint=steward_hint,
    ):
        read = tuple(hot.of_every_read(read))
    return await hot.confirm(state.federation_engine, read)


async def _goes_to_its_source(
    state: Any,
    memo: dict[str, Any] | None,
    table_ids: tuple[int, ...],
    inlined: frozenset[int],
    governed_sql: str,
    governed_tree: Any,
    gov_ctx: Any,
    ctx: Any,
    *,
    has_json_extract: bool,
    steward_hint: str | None,
) -> bool:
    """Whether a read is sent straight to its own source when no rows but those of ``inlined``,
    the tables held hot for every read, are put into it (REQ-236). Kept with the statement, as
    its route is (:func:`_route_slot`)."""
    from provisa.compiler.stage2 import reduce_sources_for_routing
    from provisa.transpiler.router import Route

    slot = None
    if memo is not None and steward_hint is None and current_catalog_request.get() is None:
        slot = _route_slot(memo, state, _TO_ITS_SOURCE, inlined)
        kept = slot.cached()
        if kept is not None:
            return kept
    decision = await _decided_route(
        reduce_sources_for_routing(governed_tree, gov_ctx, ctx, set(inlined)),
        governed_sql,
        governed_tree,
        ctx,
        state,
        table_ids,
        tree=governed_tree,
        optimized=False,
        view=None,
        rewrites={},
        has_json_extract=has_json_extract,
        is_mutation=False,
        steward_hint=steward_hint,
    )
    direct = decision.route == Route.DIRECT
    if slot is not None:
        slot.keep(direct)
    return direct


def _answered_from(given: "Answering | None") -> contextlib.AbstractContextManager[None]:
    """The block a statement is routed in, given the rows held hot of :func:`_hot_rows`."""
    if given is None:
        return contextlib.nullcontext()
    from provisa.cache.hot_tables import answering

    return answering(given)


def _hot_lowered(
    memo: dict[str, Any], key: str, generation: "Generation | None", labels: tuple[str, ...]
) -> DecisionSlot | None:
    """Where the direct lowering ``key`` names of a kept statement is kept when the optimization
    stage only put rows held hot into it (REQ-232, REQ-913): under the hot tier's ``generation``,
    taken before the statement was routed (:func:`_hot_routed`), so a change to the rows leaves
    it behind. None when the statement was routed as its own (``generation`` None) or anything
    else changed it."""
    if generation is None or not labels:
        return None
    if not all(label.startswith(_HOT_INLINE) for label in labels):
        return None
    return DecisionSlot(memo, plans.Key("decision", "", f"hot {key}"), (), (generation,))


def _route_slot(
    memo: dict[str, Any], state: Any, key: plans.Key = _ROUTE, *more: Any
) -> DecisionSlot:
    """Where a governed statement's route decision and sources are kept (REQ-2403), under what they
    were reached under: the registry -- the bound engine, the schema generation and the replica
    generation (REQ-826: which tables a replica serves, the operator's floor) -- and the settings
    governance reads (``governed_plan.governance_settings``). The rest of what routing reads is the
    governed statement's own, fixed with the memo it is kept in. ``key`` and ``more``: another
    decision reached under the same, and what else it was reached under."""
    return DecisionSlot(
        memo,
        key,
        # The engine by identity, as every kept form compares it (_kept_engine_form).
        (state.federation_engine,),
        (
            state.schema_boot_id,
            state.schema_version,
            state.replica_routes.generation,
            *governance_settings(state),
            *more,
        ),
    )


def _kept_route(
    memo: dict[str, Any],
    slot: DecisionSlot,
    state: Any,
    exec_tree: Any,
    ctx: Any,
    read_ids: tuple[int, ...],
    building: str | None,
) -> tuple[Any, frozenset[str]] | None:
    """The route decision and sources kept with a governed statement (REQ-2403), when it still
    holds: kept under the same registry and settings (:func:`_route_slot`), no rows held hot
    for a table the statement reads (the API stage would inline them, REQ-230), and no fresh
    materialized view answering it (REQ-849, REQ-2066). A decision is kept only when
    ``would_materialize_optimize`` found nothing the API stage fills and no view answered.

    The hot tier and the views change without the registry's generations moving, so that neither
    applies is kept beside the decision under the generations of the two (:func:`_kept_unanswered`)
    and asked again only when one has moved."""
    kept = slot.cached()
    if kept is None:
        return None
    # Taken before the two are asked: a change meanwhile leaves it behind, and they are asked again.
    unanswered = DecisionSlot(memo, _UNANSWERED, (kept,), _kept_unanswered(state, building))
    if unanswered.cached() is None:
        hot = getattr(state, "hot_manager", None)
        if hot is not None and hot.entries_for(read_ids):
            return None
        if _view_answering(exec_tree, ctx, state, is_mutation=False, building=building) is not None:
            return None
        unanswered.keep(True)
    return kept


def _kept_unanswered(state: Any, building: str | None) -> tuple[Any, ...]:
    """What "no hot rows and no fresh view answer this statement" holds under (REQ-2403): the hot
    tier's generation, the views', the views this reader's load windows close now (REQ-2066: they
    open with time, and only for a person's or a client's read), and the view being built, which
    answers none of its own build.

    A view whose TTL runs out (REQ-199) moves none of these: it leaves the views that could answer,
    so the decision not to read one stands. Its refresh, which brings it back, moves the
    generation."""
    from provisa.mv.load_window import closed_to_reader

    hot = getattr(state, "hot_manager", None)
    return (
        None if hot is None else hot.generation,
        state.mv_registry.generation,
        closed_to_reader(state),
        building,
    )


def _reject_physical_source_refs(parsed: Any, state: Any) -> None:
    """Reject any physical source-catalog table reference — enforce the one accepted model.

    The catalog advertises exactly one reference form: the semantic ``domain.table``. A physical
    source catalog (e.g. ``"inquiries_sqlite"."default"."inquiries"``) is an internal lowering
    artifact exposed to no client; accepting it would run ungoverned against the raw source
    because RLS/masking bind to the semantic table, not the physical ref. A 3-part ref whose
    leading part is NOT a known source catalog (a client fully-qualifying with a virtual database
    name) is left alone.
    """
    import sqlglot.expressions as _exp

    source_catalogs = set(getattr(state, "source_catalogs", {}).values()) | {
        "iceberg",
        "otel",
        "results",
    }
    for tbl in parsed.find_all(_exp.Table):
        if tbl.catalog and tbl.catalog in source_catalogs:
            raise PermissionError(
                f"Invalid table reference {tbl.sql(dialect='postgres')!r}: physical source names "
                "are internal. Reference the semantic schema.table shown in the catalog."
            )


def _drop_served_database(parsed: Any, state: Any) -> bool:  # REQ-1235, REQ-1366
    """Drop the catalog from each table reference that names the served database
    (``"provisa"."sales"."orders"``), in place; whether any was dropped.

    PostgreSQL takes ``current_database().schema.table`` as ``schema.table``: the database
    qualifier names the one database the client is connected to, never a source catalog (those are
    refused, :func:`_reject_physical_source_refs`). Read by its catalog-physical key a qualified
    name never falls back (REQ-1366), so the reference is given its ``schema.table`` form here,
    before governance reads it. A catalog naming any other database is left as written."""
    import sqlglot.expressions as _exp

    from provisa.pgwire.catalog_data import served_database_name

    database = served_database_name(state)
    dropped = False
    for tbl in parsed.find_all(_exp.Table):
        if tbl.db and tbl.catalog == database:
            tbl.set("catalog", None)
            dropped = True
    return dropped


def _reject_view_writes(parsed: Any, state: Any, gov: Any) -> None:
    """REQ-1157: a ``view_sql`` / MV-backed relation is DERIVED, not a base table, and is query-only.

    Reject any INSERT / UPSERT (INSERT ... ON CONFLICT) / UPDATE / DELETE / MERGE whose TARGET is such
    a relation, on every raw-SQL surface funnelled through this pipeline (pgwire, REST /data/sql, Flight
    SQL, MCP, Bolt/Cypher, gRPC). A write to a view either fails at the source (non-updatable view) or
    lands in the mv_cache snapshot the next REQ-879 refresh silently overwrites — data loss with no
    error, violating the no-silent-failure rule. Only the write TARGET is checked; a view read in the
    FROM/USING of a write is fine, and a base table (not in view_sql_map) is never affected.
    """

    view_map = getattr(state, "view_sql_map", None)
    if not view_map:
        return
    from provisa.compiler.view_expand import view_of
    from provisa.compiler.write_admission import ViewTakesNoWrite, target_table, the_write
    from provisa.mv.view_read import view_names

    # REQ-039: a write wherever it stands in the statement, a data-modifying CTE included.
    write = the_write(parsed)
    if write is None:
        return
    tbl = target_table(write)
    if tbl is not None and view_of(tbl, view_map, view_names(view_map, gov.table_map)) is not None:
        op = type(write).__name__.upper()
        raise ViewTakesNoWrite(
            f"{op} into {tbl.name!r} is not allowed: it is a view/MV-backed relation and is query-only"
            ". A write would fail at the source or be lost on the next materialized-view refresh."
        )


async def _reject_unbound_writes(parsed: Any, state: Any) -> None:
    """REQ-1491/REQ-1539: a write needs a binding — the environment does not decide who may write.

    WHAT THIS IS NOT. It was once also a permission check: the environment a binding was inherited
    from carried a ``branch_writable`` flag, and a write through an inherited binding was refused
    unless that flag was set. REQ-1539 removed it. A member's data rights are the rights their ROLES
    give them, in every environment alike — an environment is a namespace for the model, not a
    second permission system layered over the one that already answers "may this person write".
    Conferring model-editing authority on the creator of an environment (REQ-1528) is what needed
    bounding, and it is bounded where it arose: that authority no longer carries ``write`` at all.

    WHAT REMAINS is the question a write cannot proceed without an answer to: which binding it would
    travel. A table nobody registered has no binding, and a source unbound here and in everything it
    inherited from has none either. Both are refused — not as a permission, but because there is no
    established target to write to, which is REQ-1491's guarantee that a new environment reaches
    nothing until somebody says what it reaches.

    REQ-1942 puts the environment's mutation handling first: Refused refuses every mutation, naming
    the environment; Direct changes only data the environment owns, so the target's source must be
    bound to a connection of its own -- never inherited from its parent.

    Checked on the ONE pipeline every raw-SQL surface funnels through, for the same reason
    REQ-1157's view guard is: a check on one surface is a check the next surface does not have.
    prod returns immediately — it inherits from nothing, so every binding it has is its own.
    """

    from provisa.core.request_context import active_env
    from provisa.core.environments import PROD

    env = active_env()
    if env == PROD:
        return
    from provisa.compiler.write_admission import the_write

    # REQ-039: a write wherever it stands in the statement, a data-modifying CTE included.
    write = the_write(parsed)
    if write is None:
        return
    parsed = write
    # REQ-1942: what a mutation in this environment does, chosen with its data mode.
    from provisa.core.env_classes import DIRECT, REFUSED

    handling = state._active_runtime().mutation_handling
    kind = type(parsed).__name__.upper()
    if handling == REFUSED:
        raise PermissionError(
            f"{kind} is refused in environment {env!r}: its mutation handling is Refused"
            ". An environment_data holder can make it Reversible or Direct."
        )
    from provisa.compiler.write_admission import target_table

    tbl = target_table(parsed)
    if tbl is None:
        return
    source_id = next(
        (t["source_id"] for t in getattr(state, "tables", []) if t["table_name"] == tbl.name), None
    )
    if source_id is None:
        raise PermissionError(
            f"{type(parsed).__name__.upper()} into {tbl.name!r} is not allowed in environment "
            f"{env!r}: it is not a registered table, so which binding the write would travel "
            f"cannot be established, and a write with no established target is refused."
        )
    if handling != DIRECT:
        # REQ-1942, Reversible: kept in the environment's change log, never run on the source --
        # except an API's mutation, which cannot be kept: its effect is opaque.
        from provisa.compiler.complexity import api_source_types

        if state.source_types.get(source_id) in api_source_types():
            raise PermissionError(
                f"{kind} into {tbl.name!r} is refused in environment {env!r}: its mutation "
                f"handling is Reversible, and an API's mutation cannot be reversed."
            )
        return
    if getattr(state, "source_binding_env", {}).get(source_id) is None:
        # REQ-1942: a Direct mutation changes only data the environment owns -- never through a
        # connection copied from its parent, whose data is the parent's, nor one it left unbound.
        raise PermissionError(
            f"{kind} into {tbl.name!r} is not allowed in environment {env!r}: its mutation "
            f"handling is Direct, which changes only data the environment owns, and source "
            f"{source_id!r} is not bound to a connection of {env!r}'s own. "
            f"Bind it to a database of the environment's own to write to it."
        )


def _refuse_composed_mutators(tree, commands: dict) -> None:
    """REQ-1924: a source's write operation is an action, called on its own. Composed in a larger
    statement -- a join, a subquery, a view or a materialized view whose definition holds it --
    it would perform the write each time the statement is read or refreshed, so it is refused."""
    from provisa.executor.source_operation import writes_called_in

    called = writes_called_in(tree, commands)
    if called:
        raise PermissionError(
            f"command {called[0]!r} writes to its source and is called on its own: it cannot be "
            "composed in a query, a view or a materialized view"
        )


def governed_table_functions(state: Any, role_id: str) -> frozenset[str]:  # REQ-870, REQ-2226
    """The table functions a statement of ``role_id`` may read as governed relations: the
    catalog's own on a catalog statement (REQ-2190), and the commands the role may call, by their
    SQL binding (REQ-2226). A command the role may not call is left out, so it reads exactly as a
    name never registered does (V006), on every surface."""
    from provisa.api.data.action_exec import usable_commands

    catalog = CLIENT_TABLE_FUNCTIONS if current_catalog_request.get() is not None else frozenset()
    return catalog | frozenset(usable_commands(state, role_id, webhooks=False))


def view_commands(state: Any) -> dict[str, dict]:  # REQ-2249
    """The registered code commands a view's definition may call, by the lower-cased name a
    statement calls them by: such a view is read from its stored table, so the reader calls none
    of them (``sql_validator.view_command``)."""
    from provisa.codesource.commands import CODE_COMMAND
    from provisa.core.command_bindings import bound

    commands = (getattr(state, "tracked_functions", None) or {}).values()
    code = {id(c): c for c in commands if c.get("impl_kind") == CODE_COMMAND}
    return {name.lower(): c for name, c in bound(code.values(), "sql").items()}


async def _localize_inline_commands(tree, role_id: str, state) -> bool:
    """REQ-1159: rewrite every inline command call in ``tree`` to a typed local relation, in place.

    Each command executes via the ONE shared governed executor (invoke_tracked_function) — its input
    governance (DEFINER/INVOKER) and I/O dataset contract are enforced there, identically to a direct
    call — so the outer statement only ever sees ordinary local relations. Returns True on any hit
    (the caller then forces engine execution). No-op when no command is composed in the statement."""
    from provisa.api.data.action_exec import invoke_tracked_function, usable_commands
    from provisa.executor.command_localize import localize_commands, refuse_agents_per_row

    # Only the commands this role may call: one it may not reads as an unregistered relation.
    commands = usable_commands(state, role_id, webhooks=False)
    if not commands:
        return False

    _refuse_composed_mutators(tree, commands)
    refuse_agents_per_row(tree, commands)
    from provisa.api.data.action_governance import capped_by_its_statement

    # REQ-005: the role's row cap bounds the statement's answer, after it orders and limits the
    # command's rows, where the statement is one that cap bounds as it does a table read. A
    # catalog statement is answered uncapped (REQ-2190), so the command's rows stay capped there.
    capped = current_catalog_request.get() is not None or not capped_by_its_statement(tree)

    from provisa.api.data.argument_literals import UnknownLiteral
    from provisa.pgwire.function_call import typed_arguments

    async def _run(name: str, args: dict) -> list[dict]:
        # Each argument is read as a call on its own reads it: a quoted one as its declared type.
        values = [UnknownLiteral(v) if isinstance(v, str) else v for v in args.values()]
        given = typed_arguments(name, values, state, role_id)
        return await invoke_tracked_function(name, given, state, role_id, capped=capped)

    from provisa.api.mcp.polly_helpers import one_budget

    # normalized_sql is postgres downstream (then transpiled per route), so build the inline
    # relations in the postgres dialect for a faithful round-trip. REQ-2478: the agents the
    # statement calls share one budget.
    with one_budget(state, role_id):
        return await localize_commands(tree, commands, _run, dialect="postgres")


def _plan_span_attrs(
    semantic_sql: Any, role_id: str, query_text: str, audit: PendingAudit | None
) -> dict[str, str] | None:
    """The OTel attributes for a governed ENGINE plan, or None when no principal is acting.

    Gated on the audit record for the same reason it exists: `audit is None` means nothing
    user-initiated is running (seeding, rebuilds), and those executions are not queries the ops
    report describes.
    """
    if audit is None:
        return None
    from provisa.observability.span_attrs import span_attrs_from_semantic_sql

    return span_attrs_from_semantic_sql(semantic_sql, role_id, query_text, no_table_label="sql")


def drop_scratch_later(scratch: Any, state: Any) -> None:  # REQ-1986
    """Drop the scratch tables ``scratch`` a statement landed and no terminal will drop: its
    routing failed once they were landed, or its plan was never run. On a background worker: no
    answer waits for it, and it runs under no request deadline, since a statement under one that
    has passed is refused."""
    if not scratch:
        return
    from provisa.api.data.materialization import drop_scratch
    from provisa.core.connection_loop import spawn_background

    spawn_background(drop_scratch(tuple(scratch), state), name="scratch-drop")


@contextlib.contextmanager
def _dropped_if_failed(landed: Callable[[], Any], state: Any) -> Iterator[None]:  # REQ-1986
    """The scratch tables ``landed()`` names dropped (:func:`drop_scratch_later`) when the block
    fails or is cancelled: no plan carries them to a terminal then."""
    try:
        yield
    except BaseException:
        drop_scratch_later(landed(), state)
        raise


async def _capped(plan: _Plan, state: Any) -> _Plan:
    """``plan`` with the org's tier ceilings (:func:`_attach_tier_caps`) and the capped sources it
    reads live (:func:`_attach_live_caps`) bound; its scratch tables dropped where that fails."""
    with _dropped_if_failed(lambda: plan.scratch, state):
        return await _attach_live_caps(await _attach_tier_caps(plan, state), state)


async def _attach_tier_caps(plan: _Plan, state: Any) -> _Plan:
    """Bind the org's REQ-1044 ceilings to ``plan`` and hand the scan-side ones to the engine.

    Applied to every plan the pipeline mints, so the caps travel WITH the plan rather than with
    the terminal that happens to run it: the govern-then-stream surfaces (pgwire's socketserver,
    Flight SQL, airport, gRPC) never reach ``_execute_plan``, and a cap enforced only there would
    be a cap every streaming protocol skips.

    A deployment with no billing subject — self-hosted, or any build without the commercial plugin
    — resolves no caps and the plan runs as authored; the tier gate is a SaaS monetization boundary,
    not a safety limit.
    """
    from provisa.core.request_context import require_current_org
    from provisa.core.commerce import caps_for_org, tier_session_hints

    resolved = await caps_for_org(state, require_current_org())
    if resolved is None:
        return plan
    caps, tier = resolved
    plan.tier_caps, plan.tier_plan = caps, tier
    hints = tier_session_hints(caps)
    if hints:
        # The plan's own hints win: they are correctness settings the planner chose for this
        # statement (e.g. retry_policy=NONE), not cost policy, and a tier must not silently
        # rewrite them.
        plan.session_hints = {**hints, **(plan.session_hints or {})}
    return plan


async def resolve_trace_scope(state: Any, role_id: str, *, hint: bool) -> None:  # REQ-1910
    """Request entry: decide this request's trace detail from the operator's debug-trace settings
    (a window on its org or role) and its own hint.

    Every request resolves here and either binds debug or unbinds, so a connection that served a
    debug statement does not carry the level into its next one. A hint from a role the operator
    has not permitted raises ``DebugTraceHintNotPermitted`` (REQ-030)."""
    from provisa.core.trace_scope import request_is_debug
    from provisa.otel_compat import clear_trace_detail, set_trace_detail

    if await request_is_debug(state, role_id, hint=hint):
        set_trace_detail("debug")
    else:
        # Not "normal": a request no window covers gets the deployment's own default detail.
        clear_trace_detail()


async def extend_trace_scope_to_sources(  # REQ-1910
    state: Any, role_id: str, source_ids: frozenset[str]
) -> None:
    """Once the request's sources are known: a window opened on one of them makes this a debug
    request from here on. Only ever raises the level — the entry resolution already set it."""
    from provisa.core.trace_scope import request_is_debug
    from provisa.otel_compat import set_trace_detail

    if await request_is_debug(state, role_id, hint=False, source_ids=source_ids):
        set_trace_detail("debug")


async def _attach_live_caps(plan: _Plan, state: Any) -> _Plan:
    """Bind the capped sources this plan reads live (REQ-1909) — at the top of the pipeline, the
    one place every surface passes through, so no terminal can skip the cap."""
    if plan.cache_hit is not None or plan.route_when_missed is not None:
        # REQ-1897: answered from the response cache before routing — no source is read, live or
        # otherwise, so there is no cap to bind and nothing is looked up.
        return plan
    from provisa.federation.live_concurrency import live_caps_for_plan

    org_id, capped = await live_caps_for_plan(state, plan)
    plan.live_caps, plan.live_caps_org = tuple(capped), org_id
    return plan


async def _wake_before_governing(state: Any) -> None:
    """REQ-1448: the shard the active org queries is serving before this statement is planned.

    ``_execute_plan`` wakes too, but it is not reached by every surface: the govern-then-stream
    terminals (pgwire's socketserver worker, Flight SQL, airport, Bolt, gRPC, CTAS) drain the
    engine's SYNC terminal themselves, so on a shard that had idled to zero they dialed a released
    pod address and answered a connection error — with no wake and nothing naming the cold start.
    Both halves of the ONE pipeline mint plans through ``_govern_and_route`` /
    ``_govern_and_route_compiled``, so waking HERE covers the streaming surfaces without giving any
    of them a wake of its own. Warm shards short-circuit inside ``ensure_shard_awake``.
    """
    if not wakes_engine(state):  # REQ-2403: this model's engine is this process
        return
    from provisa.federation.engine_wake import ensure_engine_awake

    await ensure_engine_awake(state)


_BINDS_PARAMS_BY_NUMBER = frozenset({"duckdb", "postgres"})


async def propagate_literal_predicates(tree: Any, state: Any) -> bool:  # REQ-1880, REQ-913
    """Carry each literal WHERE predicate onto a table the query reaches through an INNER equi-join
    or a correlated select-list subquery (a GraphQL nested relationship), when that table's
    connector pushes a literal predicate down but has no join/parameterized-path pushdown
    (``predicate_pushdown and not join_pushdown`` -- e.g. DuckDB's Mongo scan, REQ-1871's
    finding). Without it such a connector sees no filter at all and scans its whole collection.

    The ONE place every engine-bound surface applies this: the raw-SQL path, the compiled path
    (GraphQL-via-plan/Cypher/Flight/gRPC/JSON:API) and the GraphQL engine terminal each call it on
    the already-governed catalog-physical SQL, before the catalog fold/transpile. A pure rewrite:
    each added predicate is implied by the query's own predicates, so results are unchanged.
    Changes the statement ``tree`` in place; whether it changed."""
    import sqlglot.expressions as exp

    if tree.find(exp.Join) is None and tree.find(exp.Subquery) is None:
        return False
    referenced = {(t.db.lower(), t.name.lower()) for t in tree.find_all(exp.Table) if t.db}
    if not referenced:
        return False
    from provisa.federation.registry_view import registered_sources, registered_tables

    sources_by_id = {s.id: s for s in await registered_sources(state)}
    eligible: set[tuple[str, str]] = set()
    column_types: dict[tuple[str, str, str], str] = {}
    for t in await registered_tables(state):
        phys = (t.schema_name.lower(), t.table_name.lower())
        if phys not in referenced:
            continue
        for col in t.columns:
            if col.data_type:
                column_types[(*phys, col.name.lower())] = col.data_type
        src = sources_by_id.get(t.source_id)
        if src is None:
            continue
        cap = state.federation_engine.connector_pushdown(src)
        if cap.predicate_pushdown and not cap.join_pushdown:
            eligible.add(phys)
    if not eligible:
        return False
    from provisa.compiler.sql_rewrite import propagate_literal_join_predicates

    # A bind parameter ($N) may be copied only where the engine's runtime binds BY NUMBER —
    # DuckDBFederationRuntime natively, PgFederationRuntime via psycopg2 named %(pN)s slots
    # (pg_runtime._psycopg2_exec_args). Keyed on the engine NAME, not its dialect: the SQLAlchemy
    # engine can report a postgres-family dialect yet binds positionally (exec_driver_sql tuple),
    # as do the warehouse drivers, where a reused $1 would shift every later parameter.
    by_number = state.federation_engine.engine.name in _BINDS_PARAMS_BY_NUMBER
    return propagate_literal_join_predicates(tree, eligible, column_types, allow_params=by_number)


async def _read_document_paths(tree: Any, state: Any) -> bool:  # REQ-039, REQ-913
    """The statement ``tree`` (on a Trino route), in place, with each read of a path column of a MongoDB table Trino reads
    live -- through the source's own catalog, not a replica -- read as its path in the document
    (``sql_rewrite.read_document_paths``). Whether it changed."""
    import sqlglot.expressions as exp

    from provisa.compiler.sql_rewrite import read_document_paths
    from provisa.federation.registry_view import registered_sources, registered_tables

    referenced = {
        (t.catalog.lower(), t.db.lower(), t.name.lower())
        for t in tree.find_all(exp.Table)
        if t.catalog and t.db
    }
    if not referenced:
        return False
    catalogs = getattr(state, "source_catalogs", {})
    from provisa.core.source_type_descriptor import types_with

    # REQ-2251: the types whose table on the engine's live catalog holds the document.
    documents = types_with("document_paths_on_engine")
    mongo = {s.id for s in await registered_sources(state) if s.type.value in documents}
    paths: dict[tuple[str, str, str], dict[str, str]] = {}
    for t in await registered_tables(state):
        if t.source_id not in mongo or t.source_id not in catalogs:
            continue
        phys = (catalogs[t.source_id].lower(), t.schema_name.lower(), t.table_name.lower())
        if phys not in referenced:
            continue
        columns = {c.name.lower(): c.path for c in t.columns if c.path}
        if columns:
            paths[phys] = columns
    return read_document_paths(tree, paths)


async def _off_loop(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """REQ-1882: run a synchronous, CPU-bound call (sqlglot parsing, the regex-based SQL-rewrite
    passes) on the default thread pool executor instead of in-line on the caller's event loop.

    Every call site this wraps was named by a live py-spy dump of the running server under
    concurrent load (docs/arch/requirements.yaml, REQ-1882): one expensive governed query's
    tokenize/rewrite work, run in-line on the ONE shared event loop every governed query's
    ``_run_on_loop`` dispatch (``provisa/api/flight/server.py``) passes through, blocked every
    other concurrent request's governance step for its duration. It moves the blocking call off
    whichever loop is running, via that loop's own default executor.

    (Amended 2026-09-29) pgwire/Bolt/Flight now run each request on its connection thread's own
    loop, whose default executor runs work INLINE on that thread (provisa.core.connection_loop):
    that loop serves one connection, so the call blocks no one else and the request never leaves
    its thread. On the shared process loop (HTTP/GraphQL/gRPC) this still offloads to the pool.
    """
    # In the request's own context, as asyncio.to_thread runs a call: a stage reads what its
    # session holds there (compiler/temp_tables.py, REQ-615), and a pool thread has none.
    own = contextvars.copy_context()
    call: Callable[[], Any] = functools.partial(own.run, fn, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(None, call)


def embedding_provider(model: Any) -> Any:  # REQ-2002
    """The embedding provider of a registered model."""
    from provisa.vector.providers import get_provider

    return get_provider(model.provider)


async def vector_registry(state: Any) -> Any:  # REQ-419, REQ-423
    """The org's embedding-model registry (``vector_models``), as the AI Models settings hold it."""
    from provisa.api.mcp.tools import effective_config
    from provisa.vector.registry import VectorModelRegistry

    entries = (await effective_config(state)).get("vector_models") or []
    return VectorModelRegistry.from_config(
        [e if isinstance(e, dict) else e.model_dump() for e in entries]
    )


async def _models_changed(folded: Any, state: Any) -> tuple[Any, ...] | None:  # REQ-2002
    """The models a statement's ``embed()`` calls were resolved with (``embed_fn.Folded``; None: it
    calls none), as they are registered now, where one is not as it was then; else None."""
    if folded is None or not folded.models:
        return None
    now = folded.registered_now(await vector_registry(state))
    return None if now == folded.models else now


def _code_parameters(state: Any, table_ids: Any, tree: Any) -> set[str]:  # REQ-2100
    """The parameters of the code tables whose conditions stay in the statement: those the engine
    attaches (codesource.attach), which the engine hands to the host, and those of a statement
    read DIRECT from its code (codesource.direct), whose arguments they are."""
    from provisa.codesource import attach, direct

    return attach.parameters(state, table_ids) | direct.parameters(state, table_ids, tree)


def context_parameters(ctx: Any) -> set[str]:  # REQ-1986
    """The parameter columns of ``ctx``, every table's (``native_filter_columns``)."""
    return {name for columns in ctx.native_filter_columns.values() for name in columns}


async def _govern_and_route(
    sql: str,
    role_id: str,
    *,
    session_vars: dict[str, str] | None = None,
    as_of: str | None = None,
    deliver: Delivery | None = None,
    buffered: bool = False,
    explain: bool | None = None,
    params: list | None = None,
    serve_cached: bool = False,
    wire_formats: list[int] | None = None,
    route_hint: str | None = None,
    product_statement: bool = False,
    model_statement: bool = False,
    names_written: frozenset[str] = frozenset(),
    building: str | None = None,
    relation_argument: bool = False,
    parsed: Callable[[], Any] | None = None,
    approved: bool = False,
    approval_rules: Mapping[int, Any] | None = None,
    may_create: bool = False,
) -> _Plan:
    """The top of the ONE pipeline: govern, route, then bind the org's tier ceilings (REQ-1044).

    ``serve_cached`` / ``wire_formats`` / ``route_hint`` / ``building``: see
    :func:`route_governed`. ``approved`` / ``approval_rules``: see :func:`_route_bounded`.
    ``product_statement`` / ``model_statement`` / ``names_written`` / ``relation_argument`` /
    ``parsed``: see :func:`govern_statement`. ``may_create`` (REQ-1926): the statement is a
    client's own, sent over a surface whose CREATE TABLE ... AS SELECT makes a table
    (``compiler.table_from_query``); everywhere else one is refused as every definition is."""
    from provisa.api.app import state

    from provisa.core.statement_warnings import collecting

    # REQ-1897 (amended 2026-11-23, REQUEST PRE-KEY): an exact repeat -- same text, same values,
    # same role, session context and tenant -- is answered from the response cache by its
    # pre-key, never governed or routed again. Only a read the caller serves from the cache, as
    # written by its caller, is pre-keyed.
    pending = None
    if (
        serve_cached
        and explain is None
        and deliver is None
        and route_hint is None
        and building is None
        and not product_statement
        and not relation_argument
        and not _asks_approval(state)
        and _sql_opts_in(sql)
    ):
        pending = _sql_pre_key(state, sql, role_id, session_vars, params, as_of, wire_formats)
        if pending is not None:
            # REQ-2066: judged per call on the statement as written.
            from provisa.mv.load_window import refuse_named_outside_window

            refuse_named_outside_window(state, sql)
            plan = await _pre_keyed_plan(pending, state, role_id)
            if plan is not None:
                return await _capped(plan, state)

    from provisa.pgwire import request_prekey

    await _wake_before_governing(state)
    with collecting() as found, request_prekey.recording(pending):
        plan = await _govern_and_route_planned(
            sql,
            role_id,
            session_vars=session_vars,
            as_of=as_of,
            deliver=deliver,
            buffered=buffered,
            explain=explain,
            params=params,
            serve_cached=serve_cached,
            wire_formats=wire_formats,
            route_hint=route_hint,
            product_statement=product_statement,
            model_statement=model_statement,
            names_written=names_written,
            building=building,
            relation_argument=relation_argument,
            parsed=parsed,
            approved=approved,
            approval_rules=approval_rules,
            may_create=may_create,
        )
    plan.warnings = list(found)
    return await _capped(plan, state)


def _sql_opts_in(sql: str) -> bool:
    """Whether the statement's own text opts it into the response cache (REQ-544)."""
    from provisa.compiler.directives import cache_hint_for

    return cache_hint_for("sql", sql).opt_in


def _sql_pre_key(
    state: Any,
    sql: str,
    role_id: str,
    session_vars: dict[str, str] | None,
    params: list | None,
    as_of: str | None,
    wire_formats: list[int] | None,
) -> Any:
    """The pre-key of a SQL request (``request_prekey``), or None for a statement on a session's
    temporary table, one that creates a table (REQ-1926), or one with a GRAPH_TABLE (REQ-2515): the
    tables it reads are not in its text, so whether their window is open (REQ-2066) and which
    domains it reaches are told as it is governed, each time. Its rows are still answered from the response cache, by its joins."""
    from provisa.compiler import temp_tables
    from provisa.compiler.table_from_query import opens_as_table
    from provisa.core.request_context import session_vars_for
    from provisa.gql import pgq
    from provisa.pgwire import request_prekey

    if temp_tables.action_of(sql) is not None or opens_as_table(sql) or pgq.mentions(sql):
        return None
    view = ModelView(state, role_id, sql)
    _session_vars = session_vars if session_vars is not None else session_vars_for(view.role)
    return request_prekey.slot(
        view,
        "sql",
        sql,
        request_prekey.typed_values(params),
        sorted(_session_vars.items()),
        as_of or "",
        list(wire_formats) if wire_formats is not None else None,
        current_catalog_request.get() is not None,
    )


async def _govern_and_route_planned(
    sql: str,
    role_id: str,
    *,
    session_vars: dict[str, str] | None = None,
    as_of: str | None = None,
    deliver: Delivery | None = None,
    buffered: bool = False,
    # REQ-1519: describe this statement instead of running it. False wraps the FINAL routed SQL in
    # the dialect's EXPLAIN, True in its EXPLAIN ANALYZE (which does run it). Wrapping here — at
    # the bottom of the ONE pipeline, after governance, optimization and routing — is what makes
    # the explained statement the statement that would have executed.
    explain: bool | None = None,
    # REQ-589: a client's bound parameter values for the statement's $N placeholders (pgwire's
    # extended protocol). They stay BOUND through governance and execution, exactly like the
    # provisa-params comment's values (they become the same embedded_params) — never spliced into
    # the SQL, so a value can neither change the governed shape nor defeat SQL-text-keyed caches.
    params: list | None = None,
    serve_cached: bool = False,
    wire_formats: list[int] | None = None,
    route_hint: str | None = None,
    product_statement: bool = False,
    model_statement: bool = False,
    names_written: frozenset[str] = frozenset(),
    building: str | None = None,
    relation_argument: bool = False,
    parsed: Callable[[], Any] | None = None,
    approved: bool = False,
    approval_rules: Mapping[int, Any] | None = None,
    may_create: bool = False,
    creates: Any = None,
) -> _Plan:  # REQ-262, REQ-263, REQ-264, REQ-266, REQ-267, REQ-272, REQ-1120, REQ-1159, REQ-1163
    """Govern, then route: the two stages of the one pipeline, run back to back. ``parsed``: see
    :func:`govern_statement`. ``creates``: see :func:`route_governed`."""
    if explain is not None:
        parsed = _refuse_explained_write(sql, parsed)
    from provisa.compiler import temp_tables

    # REQ-615, REQ-1926: a session's own temporary tables are the one exception to "nothing is
    # defined through a query protocol". What the statement does to one is planned as the governed
    # SELECT giving the rows it takes -- governed, routed and run as any read of the role's --
    # and done with them at the terminal (provisa.pgwire.temp_exec). It is no mutation: it
    # reaches no source and none of the environment's data.
    _temp = temp_tables.action_of(sql)
    if _temp is not None:
        if explain is not None or (deliver is not None and not deliver.over_threshold):
            raise ValueError(
                "a statement that writes a temporary table is neither explained nor delivered"
            )
        plan = await _govern_and_route_planned(
            _temp.select, role_id, session_vars=session_vars, as_of=as_of, params=params
        )
        plan.temp = _temp
        return plan
    if may_create and explain is None:
        from provisa.compiler.table_from_query import table_from_query

        # REQ-1926: a client's CREATE TABLE ... AS SELECT is planned the same way, its table
        # created, filled and registered at the terminal (provisa.pgwire.table_from_query). Who
        # may, and where, is asked first: a refused one reads nothing.
        _asked = table_from_query(sql)
        if _asked is not None:
            from provisa.api.app import state
            from provisa.pgwire.table_from_query import admitted, recorded_whole

            if deliver is not None and not deliver.over_threshold:
                raise ValueError("a statement that creates a table is not delivered")
            _placed = await admitted(_asked, sql, state, role_id)
            with recorded_whole(sql):
                plan = await _govern_and_route_planned(
                    _asked.select,
                    role_id,
                    session_vars=session_vars,
                    as_of=as_of,
                    params=params,
                    creates=_placed,
                )
            plan.makes = _placed
            return plan
    # REQ-1163: a relation's time given as a bound value is part of the statement it governs.
    if params and "=>" in sql:  # REQ-913: walk-test, only a named argument takes a bound time
        sql, params, parsed = _bind_travel_params(sql, params, parsed)
    # REQ-1159: a command called in the statement runs before it is governed, with its values.
    if params:
        sql, params, parsed = _bind_command_params(sql, params, parsed, role_id)
    # REQ-2396: governed and routed in work bound once to the model of the role's surface; each
    # stage still refuses a role the model in force no longer has.
    with _role_model_held(role_id, sql):
        # REQ-2092: what governing costs a request (a kept plan's lookup included), beside the
        # others
        with _stage(_tracer, "pipeline.governance", name="governance", request_only=True):
            governed = await govern_statement(
                sql,
                role_id,
                session_vars=session_vars,
                product_statement=product_statement,
                # A view's build runs the view's definition.
                model_statement=model_statement or building is not None,
                names_written=names_written,
                as_of=as_of,
                relation_argument=relation_argument,
                parsed=parsed,
                by_shape=explain is None and building is None,
            )
        return await _route_bounded(
            governed,
            approved=approved,
            approval_rules=approval_rules,
            params=params,
            as_of=as_of,
            deliver=deliver,
            buffered=buffered,
            explain=explain,
            serve_cached=serve_cached,
            wire_formats=wire_formats,
            route_hint=route_hint,
            building=building,
            creates=creates,
        )


def _role_model_held(role_id: str, sql: str) -> contextlib.AbstractContextManager[None]:
    """The work of one request on the model of ``role_id``'s surface as it is now, bound once
    (``governed_model.governed_on``), so each stage that takes the same surface after it is not
    bound again (REQ-2396). A role with no surface is refused by the stage that takes it."""
    from provisa.api.app import state

    runtime = acting_runtime(state)
    held = runtime.surfaces.get(role_id)
    if held is None:
        return contextlib.nullcontext()
    return governed_on(state, built_surface(held), role_id, sql, runtime)


def _bind_travel_params(
    sql: str, params: list, parsed: Callable[[], Any] | None
) -> tuple[str, list | None, Callable[[], Any] | None]:  # REQ-1163, REQ-913
    """``sql`` with the times its bound values give its relations written in
    (:func:`provisa.mv.time_travel.bind_travel_params`), the values left and the reading of the
    statement's tree governance takes: the client's tree (``parsed``; None: ``sql`` is read here),
    bound in place, so the statement is read once. ``sql`` and ``params`` are unchanged when no
    relation's time is bound."""
    import sqlglot

    from provisa.compiler.sql_validator import READ
    from provisa.mv.time_travel import bind_travel_params

    tree = None if parsed is None else parsed()
    if tree is None:
        # REQ-913: client-statement -- the client's statement, read once where it enters the pipeline.
        tree = sqlglot.parse_one(sql, read=READ)
    rest = bind_travel_params(tree, params)
    if rest is params:
        return sql, params, tree.copy
    # The relation is still in its call form, a function to the parser: its name is kept as
    # written, or a quoted lower-case name would be written upper-case. The text is the governed
    # statement's identity (its kept plan's key); the tree is what governance reads.
    return tree.sql(dialect="postgres", normalize_functions=False), rest, tree.copy


def _bind_command_params(
    sql: str, params: list, parsed: Callable[[], Any] | None, role_id: str
) -> tuple[str, list | None, Callable[[], Any] | None]:  # REQ-1159, REQ-913
    """``sql`` with the bound values its command calls take given to them
    (:func:`provisa.executor.command_localize.bind_call_arguments`), the values left and the
    reading of the tree governance takes, as :func:`_bind_travel_params` answers them. All are
    unchanged when no command the role may call takes a bound value. A source operation's function
    runs nothing here: it is its table, its values bound as any read's (REQ-1986)."""
    import sqlglot
    from sqlglot.errors import SqlglotError

    from provisa.api.app import state
    from provisa.api.data.action_exec import usable_commands
    from provisa.compiler.operation_function import is_operation_function
    from provisa.compiler.params import line_comments
    from provisa.compiler.sql_validator import READ
    from provisa.executor.command_localize import bind_call_arguments

    usable = usable_commands(state, role_id, webhooks=False)
    commands = frozenset(name for name, c in usable.items() if not is_operation_function(c))
    text = sql.lower()
    # REQ-913: walk-test, decides only whether the statement's tree is read
    if not any(name.lower() in text for name in commands):
        return sql, params, parsed
    tree = None if parsed is None else parsed()
    if tree is None:
        try:
            # REQ-913: client-statement -- the client's statement, read where it enters the pipeline.
            tree = sqlglot.parse_one(sql, read=READ)
        except SqlglotError:
            return sql, params, parsed  # refused in PostgreSQL's words where it is governed
    rest = bind_call_arguments(tree, commands, params)
    if rest is params:
        return sql, params, tree.copy
    # The statement's directives are its line comments, which a rendered tree holds as block ones.
    written = [*line_comments(sql), tree.sql(dialect="postgres", normalize_functions=False)]
    return "\n".join(written), rest, tree.copy


class _KeptResultShape:
    """What a plan carries as ``result_shape``: the governed statement's result columns as a READ
    types them — each column on its own, so one whose type cannot be derived
    (``result_shape.Underived``) does not lose the typing of the registered columns beside it.
    Derived on the first ask and kept in the statement's ``memo``; where pgwire's Describe has
    already described the statement whole, that description is the shape. A statement that
    cannot be described at all answers None. Why a column or the statement could not be typed is
    kept beside it (``read_shape_underivable``).

    Awaited (``await plan.result_shape()``) by a caller on the event loop: the derivation, which
    parses the statement, runs off the loop. Read with :meth:`now` by a caller that is already
    on a thread of its own — a Flight handler — which crosses to the loop for nothing
    (REQ-1887 counts those crossings)."""

    __slots__ = ("_memo", "_args")

    def __init__(
        self,
        memo: dict[str, Any],
        governed_tree: Any,
        table_map: dict[str, int],
        ctx: Any,
        state: Any,
    ) -> None:
        self._memo = memo
        # REQ-913: the governed statement itself, read and never changed.
        self._args = (governed_tree, table_map, ctx, state)

    def _derive(self) -> list[tuple[str, str]] | None:
        from provisa.compiler.result_shape import (
            Underived,
            UnderivableColumn,
            derive_result_shape,
        )

        described = self._memo.get("result_shape")  # pgwire's Describe: whole, or not there
        if described is not None:
            return described
        governed_tree, table_map, ctx, state = self._args
        try:
            shape = derive_result_shape(
                governed_tree, table_map, ctx, state.schema_build_cache["column_types"], each=True
            )
        except UnderivableColumn as underivable:
            self._memo["read_shape_underivable"] = [str(underivable)]
            return None
        transformed = self._memo.get("columns")
        if transformed is not None:
            from provisa.codesource.columns_fold import reshape

            # REQ-2131: a column transform's inputs are read; its outputs are what is answered.
            shape = reshape(shape, transformed.calls)
        untyped = [str(declared) for _name, declared in shape if isinstance(declared, Underived)]
        if untyped:
            self._memo["read_shape_underivable"] = untyped
        return shape

    def now(self) -> list[tuple[str, str]] | None:
        if "read_shape" not in self._memo:
            self._memo["read_shape"] = self._derive()
        return self._memo["read_shape"]

    async def __call__(self) -> list[tuple[str, str]] | None:
        if "read_shape" not in self._memo:
            self._memo["read_shape"] = await _off_loop(self._derive)
        return self._memo["read_shape"]

    def wire_typed(self) -> list[tuple[str, str]] | None:
        """The shape of a statement that reads a table with a column the wire types by the model
        -- a subtyped column (REQ-2171), a sized numeric or a column recording a native type
        (REQ-1961), a JSON column (REQ-1965) -- for one whose columns are otherwise typed by what
        the engine returned (not described first); None for any other statement, which is not derived. Read on the
        caller's own thread.

        The tables are the ones the statement reads, not every table of the role (``table_map``
        maps them all): a statement reading none of the subtyped ones -- a table-less SELECT, as
        a temporary table's CREATE is planned (compiler.temp_tables) -- is not derived."""
        import sqlglot.expressions as exp

        from provisa.compiler.result_shape import _resolve_table

        governed_tree, table_map, _ctx, state = self._args
        column_types = state.schema_build_cache["column_types"]
        # REQ-2403: decided once for this statement and these column types, kept in its memo.
        held = self._memo.get("wire_typed")
        if (
            held is not None
            and held[0] is governed_tree
            and held[1] is table_map
            and held[2] is column_types
        ):
            typed = held[3]
        else:
            read = {
                table_id
                for table in governed_tree.find_all(exp.Table)
                if (table_id := _resolve_table(table, table_map)) is not None
            }
            typed = any(_typed_by_model(c) for tid in read for c in column_types.get(tid, []))
            self._memo["wire_typed"] = (governed_tree, table_map, column_types, typed)
        if not typed:
            return None
        return self.now()


def _typed_by_model(column: Any) -> bool:
    """Whether the wire types a registered column by the model rather than by what the engine
    returned: a subtype (REQ-2171), a sized numeric's typmod or a native type (REQ-1961), or JSON,
    which an engine may return as text or as jsonb (REQ-1965)."""
    from provisa.core.catalog_types import is_json_type
    from provisa.core.numeric_type import numeric_size_of

    return bool(
        column.subtype
        or column.native_type
        or numeric_size_of(column.data_type) is not None
        or is_json_type(column.data_type)
    )


def _kept_result_shape(
    memo: dict[str, Any], governed_tree: Any, table_map: dict[str, int], ctx: Any, state: Any
) -> _KeptResultShape:
    return _KeptResultShape(memo, governed_tree, table_map, ctx, state)


@dataclass
class _Governed:
    """A statement the pipeline has GOVERNED but not yet routed (REQ-589, amended 2026-10-01).

    Everything here is independent of the statement's bound parameter values and of live routing
    state: the validated parse, the role's governance context, and the governed semantic SQL (RLS,
    masking, visibility, row cap applied). ``route_governed`` turns it into an executable plan once
    the values are known. pgwire holds one between a prepared statement's Describe and its Execute,
    so the statement is governed once and its Describe is answered from this alone."""

    sql: str
    role_id: str
    role: dict | None
    ctx: Any
    gov_ctx: Any
    comment_params: list | None
    parsed: Any
    metric_semantic_sql: str | None
    table_ids: tuple[int, ...]
    # REQ-2099: the registered views it reads through their expansion (view_read.expanded_views).
    views_read: tuple[int, ...]
    # REQ-2469: the ontology Classes, ruled or not, a GRAPH_TABLE of it reads a table's rows as
    # (view_read.classes_read): no set above names one.
    classes_read: tuple[int, ...]
    governed_semantic: str
    # REQ-913: the governed statement itself, of which ``governed_semantic`` is the text: read by
    # the stages after governance, each on a copy of its own (a kept statement serves many).
    tree: Any
    # The session variables ``tree`` reads, whose values ``_bound_to_session`` writes into it.
    settings_read: frozenset[str]
    # REQ-2131: a CTE holds a column transform, so it is staged once those values are in it.
    stages_columns: bool
    # The schema generation it was governed under; a rebuild since then makes it stale.
    schema_generation: tuple[Any, Any]
    # The surface it was governed on, whose model it is routed on (RoleSurface.model).
    surface: Any
    # Governed-provenance: minted by govern_statement, verified by route_governed.
    stamp: str
    # When it reads each relation that keeps versions: the times its references' arguments said,
    # by alias, else the request's (provisa.mv.time_travel.Travel).
    travel: Any
    # Facts derived from this governed statement, kept with it (pgwire's result shape).
    memo: dict[str, Any] = field(default_factory=dict)
    # The time travel it was governed under (``AsOf.key``; REQ-1163): a held statement governed
    # under another is governed again (REQ-2110, a pgwire session's SET provisa.as_of).
    as_of: str | None = None
    # REQ-1877: the values of ``sql``'s own text that ``tree`` binds, being governed by its shape
    # (statement_shape.Lifted); None: ``tree`` holds every value ``sql`` wrote.
    lifted: "Lifted | None" = None

    def bound_values(self, params: list | None) -> list | None:
        """The values ``tree``'s placeholders number: the client's own, then the lifted ones."""
        if self.lifted is None:
            return params
        given = list(params or [])
        if len(given) != self.lifted.after:
            from provisa.compiler.params import ParametersDoNotFit

            raise ParametersDoNotFit(
                f"the statement numbers {self.lifted.after} parameter(s); "
                f"{len(given)} value(s) were sent"
            )
        return [*given, *self.lifted.values]

    # REQ-203: how it was asked to be governed, so a filter the approval hook adds to one use of it
    # is a row rule of the same statement governed again (_narrowed_by_approval).
    product_statement: bool = False
    model_statement: bool = False
    names_written: frozenset[str] = frozenset()
    relation_argument: bool = False
    # The session variables its caller gave out of band, of this use alone: never kept.
    session_vars: dict[str, str] | None = None
    # The session values it holds, by name: those ``settings_read`` names, as _bound_to_session
    # wrote them into ``tree``; and, of a write, every one, for it was admitted on them (None: a
    # read). One held from its Describe is governed again under others.
    values_written: Mapping[str, str | None] = field(default_factory=dict)
    admitted_on: Mapping[str, str] | None = None
    # The statement with the commands it names localized: they ran once, as it was prepared, and
    # are not run again when it is governed again. None: it names none.
    front: Any = None
    # What reads the statement as its caller holds it (govern_statement's ``parsed``), of this use
    # alone: never kept. A statement Provisa wrote says there which names are Provisa's (REQ-266);
    # its text does not, and would be refused for them.
    reading: Callable[[], Any] | None = None
    # The row rules the approval hook's filter gave this use, by table, which it was governed again
    # with (_narrowed_by_approval): never kept. None: it added none. A step cut from the statement
    # as admitted is governed with them too (KeptMutation).
    approval_rules: Mapping[int, Any] | None = None
    # Whether another caller of the role may be given it (_govern_anew): said by it alone.
    shared: bool = False


def _calls_a_registered_command(tree: Any, state: Any) -> bool:
    """Whether the statement invokes a tracked function or webhook: inline-command localization
    RUNS such a command while preparing the statement, so its governed form is per call."""
    import sqlglot.expressions as exp

    commands = {
        **(getattr(state, "tracked_functions", None) or {}),
        **(getattr(state, "tracked_webhooks", None) or {}),
    }
    if not commands:
        return False
    from provisa.executor.command_localize import called_name

    return any(called_name(n, commands) is not None for n in tree.find_all(exp.Anonymous))


def governed_statement_is_current(
    governed: _Governed, state: Any, *, as_of: str | None = None
) -> bool:
    """Whether ``governed`` may still be routed: minted by this process's ``govern_statement``,
    governed under the schema generation that is still live, under the time travel ``as_of`` the
    caller now reads at (REQ-2110), to the reach the person bound to the call has now (REQ-2219)
    and on the session values bound to it (REQ-1382). A caller holding a stale one governs the
    statement again."""
    from provisa.entitlements.runtime import current_mask_hash

    mask = governed.gov_ctx.entitlement_mask  # None: nothing narrowed the role
    return (
        stamp_is_valid(governed.stamp)
        and governed.schema_generation == (state.schema_boot_id, state.schema_version)
        and governed.as_of == as_of
        and ("" if mask is None else mask.hash) == current_mask_hash(state, governed.role_id)
        and _holds_the_session_values(governed)
    )


def _holds_the_session_values(governed: _Governed) -> bool:
    """Whether the session values ``governed`` holds are the ones bound to the call now."""
    from provisa.core.request_context import session_vars_for

    if not governed.values_written and governed.admitted_on is None:
        return True  # a read of no session value: the same for every caller
    given = governed.session_vars
    now = given if given is not None else session_vars_for(governed.role)
    if governed.admitted_on is not None and governed.admitted_on != now:
        return False
    return all(now.get(name) == value for name, value in governed.values_written.items())


def _entitlement_statement(tree: Any, gov_ctx: Any, state: Any) -> Any:
    """``tree`` with its views replaced by their definitions, for the entitlement rule (REQ-2219):
    a new tree, ``tree`` itself read and never changed (REQ-913); ``tree`` itself when no mask
    narrows this reader or there are no views."""
    view_map = getattr(state, "view_sql_map", None)
    if gov_ctx.entitlement_mask is None or not view_map:
        return tree
    from provisa.mv.view_read import statement_as_read

    return statement_as_read(tree, view_map, state, gov_ctx)


async def _guard_complexity(
    sql: str, role_id: str, tree: Any, gov_ctx: Any, ctx: Any, state: Any
) -> None:  # REQ-1174
    """The complexity guard, at the semantic layer of the pipeline: the statement is parsed and
    its governance context built, and nothing has been governed or routed. Both governing stages
    call it, so every surface that lowers to a statement is held to the same limit by the same
    measure (provisa.compiler.complexity). A statement over the limit is a refusal like any
    other: it is recorded as a denial and raised."""
    from provisa.audit.pipeline import write_denial
    from provisa.compiler.complexity import ComplexityLimitExceeded, guard_complexity

    try:
        guard_complexity(tree, gov_ctx, ctx, getattr(state, "roles", {}).get(role_id))
    except ComplexityLimitExceeded:
        await write_denial(sql, role_id, tree, gov_ctx, state)  # REQ-1386
        raise


async def govern_statement(
    sql: str,
    role_id: str,
    *,
    session_vars: dict[str, str] | None = None,
    product_statement: bool = False,
    model_statement: bool = False,
    names_written: frozenset[str] = frozenset(),
    as_of: str | None = None,
    relation_argument: bool = False,
    parsed: Callable[[], Any] | None = None,
    by_shape: bool = True,
) -> _Governed:
    """Stage one of the one pipeline: parse, validate and apply governance. Value-independent.

    ``parsed`` (REQ-913): the reading of ``sql``'s tree as written (``sql_validator.READ``),
    where the surface already holds the statement where it arrived (pgwire's and Flight SQL's
    ``ClientStatement.reading``). It is asked only when the statement is not kept governed (a
    kept one is never read again, REQ-1877) and answers the caller's own copy of the tree, taken
    in place of a parse of ``sql``. It is used only while the text governed is ``sql`` as given;
    None: ``sql`` is parsed here.

    ``relation_argument`` (REQ-1159, amended 2026-11-28): the statement reads a command's relation
    argument, bounded by the role's hard row cap (stage2.hard_row_cap) and refused past it.

    ``product_statement`` (REQ-603): the statement is one the product wrote for its own work --
    the profiler's read of a table, which pairs the table with itself, or discovery's key value
    overlap join count of a candidate pair, which has no relationship yet -- not a role's query. The
    relationship guard is about what a role's query may relate, so it is not held on it; every
    other check is. Stated by the product's own call site, as a GraphQL-built statement states
    ``sdl_joins``; no surface that carries a caller's SQL passes it.

    ``model_statement`` (REQ-870): the statement is the model's -- a view's definition being built,
    a registered command's own SQL -- so what it calls is not judged as its caller's calls are
    (:func:`provisa.pgwire.call_rights.refuse_calls`); every other check is held on it.

    ``names_written`` (REQ-870): the functions a step before this one wrote calls of into the
    caller's statement (``ClientStatement.names_written``), which are not judged as its caller's.

    ``by_shape`` (REQ-1877): a value the text writes may be bound in the plan kept for the text's
    shape (``statement_shape``). False where what is read of the plan is the statement's own text
    (an EXPLAIN) or its values must stand in it (a view's build)."""
    from provisa.api.app import state

    # ONE snapshot of the role's surface for this statement (#213): context and row filters
    # are read off this object, never one map after another across a rebuild. REQ-1877: every plan
    # this statement keeps is kept under the generation that snapshot was taken in. A role with no
    # surface is refused there (REQ-1386).
    view = ModelView(state, role_id, sql)
    # The rest of what governs it -- masks, tables, views, metrics, roles -- is that surface's
    # model's, and what is kept of it is kept as that model's (REQ-1877): a rebuild may end at
    # any await below.
    with view.reading():
        return await _govern_on_view(
            sql,
            view,
            session_vars=session_vars,
            product_statement=product_statement,
            model_statement=model_statement,
            names_written=names_written,
            as_of=as_of,
            relation_argument=relation_argument,
            parsed=parsed,
            by_shape=by_shape,
        )


async def _govern_on_view(
    sql: str,
    view: ModelView,
    *,
    session_vars: dict[str, str] | None,
    product_statement: bool,
    model_statement: bool,
    names_written: frozenset[str],
    as_of: str | None,
    relation_argument: bool,
    parsed: Callable[[], Any] | None,
    by_shape: bool,
) -> _Governed:
    """:func:`govern_statement` on ``view``, the one it took, in the work bound to its model."""
    state, role_id = view.state, view.role_id
    # REQ-1910: request entry on the raw-SQL path — the governance stage is traced at the level
    # the operator's windows and the statement's own `-- @provisa trace=debug` hint resolve to.
    from provisa.compiler.directives import cache_hint_for

    await resolve_trace_scope(state, role_id, hint=cache_hint_for("sql", sql).debug_trace)

    # REQ-1620: domain_access follows the UNION of every role the caller is acting as ("Role:
    # All"); role_id/RLS/masking/capabilities stay single-role. A request acting as several roles
    # acts as their meta-role, whose own record holds that union
    # (security.rights.effective_domain_access_role).
    role = view.role

    # REQ-1877, REQ-2403: governing is a pure function of the statement text, the role and the
    # role's governance objects — none of them the statement's bound values, nor the caller's
    # session variables, whose values are written into the governed statement afterwards
    # (governed_plan.for_session) — so a governed statement is kept in the org's compiled-query
    # cache (generation-keyed, bounded) and a repeat, by any caller of the role, is not parsed,
    # validated or governed again. Every raw-SQL surface reaches the pipeline here.
    from provisa.core.request_context import session_vars_for
    from provisa.security.selected_domains import refuse_outside

    # A caller that supplies session vars out-of-band (the airport Flight service) wins; otherwise
    # the request's bindings over the role's constants.
    def _session_vars() -> dict[str, str]:
        return session_vars if session_vars is not None else session_vars_for(role)

    async def _bind(of: _Governed, values: Mapping[str, str]) -> _Governed:
        return await _bound_to_session(of, values, state)

    from provisa.compiler import temp_tables

    # REQ-615: a statement governed in a session that holds temporary tables is kept for that
    # session alone, as its tables are shaped (temp_tables.plan_key): the same words name another
    # session's table, at another address, or the same session's after it made one of that name
    # with other columns. A write that leaves the tables' columns as they were keeps the plan.
    _temp_key = temp_tables.plan_key()
    from provisa.security.selected_domains import wildcard_selection

    _reached = wildcard_selection() if "graph_table" in sql.lower() else None
    _key = [
        *_temp_key,
        # A statement governed as the product's is never the one kept for a role's same words.
        *([("provisa.product_statement", "1")] if product_statement else []),
        # Nor is the model's, whose calls are not judged as its caller's (REQ-870).
        *([("provisa.model_statement", "1")] if model_statement else []),
        # Nor is one Provisa wrote calls into that of a caller who wrote the same words (REQ-870).
        *([("provisa.names_written", " ".join(sorted(names_written)))] if names_written else []),
        # Nor is a catalog statement, whose guard is its own (REQ-2190).
        *([("provisa.catalog", "1")] if current_catalog_request.get() is not None else []),
        # Nor is a command's relation argument, held to the hard row cap and refused past it (REQ-1159).
        *([("provisa.relation_argument", "1")] if relation_argument else []),
        # A request-level as-of decides which bitemporal views keep their reference.
        *([("provisa.as_of", as_of)] if as_of else []),
        # REQ-2376: the domains a GRAPH_TABLE's node or edge of no label reaches (REQ-2515).
        *([("provisa.wildcards", ",".join(sorted(_reached)))] if _reached is not None else []),
    ]
    # REQ-2066: a stored view a user's read names, outside its read window -- judged per call on the
    # statement as written: a kept plan outlives the window, and governance expands the view.
    from provisa.mv.load_window import refuse_named_outside_window

    refuse_named_outside_window(state, sql)

    async def _governed(
        text: str, reading: Callable[[], Any] | None
    ) -> tuple[PlanSlot, _Governed, bool]:
        # ``text`` governed, under its own key, and whether it is one to keep.
        slot = view.slot("sql", text, _key)
        own: list[_Governed] = []

        async def _build() -> tuple[_Governed, bool]:
            governed, shared = await _govern_anew(
                text,
                view,
                role,
                session_vars=_session_vars,
                product_statement=product_statement,
                model_statement=model_statement,
                names_written=names_written,
                as_of=as_of,
                relation_argument=relation_argument,
                parsed=reading,
            )
            if not shared:
                own.append(governed)
            return governed, shared

        # REQ-2404: one statement's simultaneous first requests govern it once.
        governed = await planned(slot, _build)
        return (slot, own[0], False) if own else (slot, governed, True)

    _shaped = (
        by_shape
        and not _temp_key
        and not product_statement
        and not relation_argument
        and current_catalog_request.get() is None
    )
    (_slot, governed, _shared), _lifted = await _by_statement_shape(
        sql, parsed, view, _key, _governed, shaped=_shaped
    )
    _models = await _models_changed(governed.memo.get("embed"), state)
    if _models is not None:
        # REQ-2002: a kept statement holds what its models gave when it was governed. It is governed
        # with them as they are registered now, which refuses a disabled one, and kept as theirs.
        _key.append(("provisa.vector_models", repr(_models)))
        (_slot, governed, _shared), _lifted = await _by_statement_shape(
            sql, parsed, view, _key, _governed, shaped=_shaped
        )
    # REQ-2066: likewise a stored view a GRAPH_TABLE reaches by a label or by none (REQ-2515).
    if "graphs_written_out" in governed.memo:
        refuse_named_outside_window(state, governed.memo["graphs_written_out"])
    if not _shared:
        return dataclasses.replace(
            governed, sql=sql, lifted=_lifted, session_vars=session_vars, reading=parsed
        )
    # REQ-2253: asked per call -- the domain filter's selection is not part of the key.
    from provisa.audit.pipeline import write_refusals_recorded

    with write_refusals_recorded(sql, governed.role_id, governed.parsed, governed.gov_ctx, state):
        refuse_outside(state, governed.table_ids)  # REQ-1386
    # REQ-1176: a fresh provenance stamp per use: a kept statement is every caller's, and the stamp
    # ring is bounded and a kept statement outlives it.
    return dataclasses.replace(
        await for_session(_slot, governed, _session_vars, _bind),
        stamp=_mint_stamp(),
        # The statement as this caller sent it: what is audited and read for its directives.
        sql=sql,
        lifted=_lifted,
        session_vars=session_vars,
        reading=parsed,
    )


async def _by_statement_shape(  # REQ-1877
    sql: str,
    parsed: Callable[[], Any] | None,
    view: ModelView,
    key: list[tuple[str, str]],
    governed: Callable[..., Awaitable[tuple[PlanSlot, _Governed, bool]]],
    *,
    shaped: bool,
) -> "tuple[tuple[PlanSlot, _Governed, bool], Lifted | None]":
    """``sql`` governed by its shape (``statement_shape``) and the values it then binds, or on its
    own text (None). ``governed`` governs, or finds kept, a text under its own key."""
    from provisa.pgwire import statement_shape

    slot = view.slot("sql", sql, key)
    kept = slot.cached()
    if kept is not None:
        return (slot, kept, True), None
    text = statement_shape.split(sql, "sql") if shaped else None
    if text is None:
        return await governed(sql, parsed), None
    every = text.text(range(len(text.tokens)))
    read: list[Any] = []

    async def _own() -> tuple[Any, bool]:
        made = await governed(sql, parsed)
        return made, made[2] and not made[1].comment_params

    async def _analyse() -> dict[int, Any]:
        import sqlglot

        from provisa.compiler.sql_validator import READ

        # REQ-913: client-statement -- the client's statement, its values bound, read where it enters.
        read.append(sqlglot.parse_one(every, read=READ))
        found = statement_shape.operands(read[0], statement_shape.Registered.of(view))
        return {
            number - text.placeholders - 1: o
            for number, o in found.items()
            if number > text.placeholders
        }

    async def _by_shape(positions: tuple[int, ...]) -> Any:
        reading = read[0].copy if read and len(positions) == len(text.tokens) else None
        return await governed(text.text(positions), reading)

    request = statement_shape.ShapeRequest(text, functools.partial(view.slot, "sql", key))
    return await request.answer(
        own=_own, analyse=_analyse, by_shape=_by_shape, same=_same_statement, compared=_governed_of
    )


async def _by_tree_shape(  # REQ-1877
    statement: EntryStatement,
    view: ModelView,
    key: tuple[Any, ...],
    governed: Callable[..., Awaitable[tuple[PlanSlot, _GovernedCompiled, bool]]],
) -> tuple[tuple[PlanSlot, _GovernedCompiled, bool], EntryStatement]:
    """A statement built with its caller's values in it, governed by its shape, and the entry that
    binds them; or governed as it is, under its own text. ``governed`` governs, or finds kept, an
    entry."""
    from provisa.compiler.params import EntryStatement
    from provisa.pgwire import statement_shape

    def _read() -> tuple[tuple[statement_shape.LiftedTree | None], bool]:
        registered = statement_shape.Registered.of(view)
        return (statement_shape.lifted_tree(statement.tree, registered),), view.may_keep()

    # REQ-2403: read once for a statement its surface keeps, under the model it is read from.
    (by_shape,) = planned_now(
        DecisionSlot(
            statement.memo,
            plans.Key("decision", view.role_id, "shape"),
            view.anchors,
            (*view.generation, *view.settings),
        ),
        _read,
    )
    if by_shape is None:
        return await governed(statement), statement
    text = by_shape.text

    def _entry(values: tuple[Any, ...], written: Mapping[int, str]) -> EntryStatement:
        return EntryStatement(
            by_shape.tree,
            text.text(range(len(text.tokens))),
            values,
            written=written,
            implied=statement.implied,
        )

    async def _own() -> tuple[Any, bool]:
        made = await governed(statement)
        return made, made[2]

    async def _analyse() -> dict[int, Any]:
        return by_shape.operands

    async def _bound(_positions: tuple[int, ...]) -> Any:
        return await governed(_entry((), {}))

    made, lifted = await statement_shape.ShapeRequest(
        text, functools.partial(view.slot, "compiled", key)
    ).answer(
        own=_own, analyse=_analyse, by_shape=_bound, same=_same_compiled, compared=_governed_of
    )
    if lifted is None:
        return made, statement
    return made, _entry(lifted.values, lifted.numbered())


def _governed_of(made: Any) -> Any:  # REQ-1877, REQ-2149
    """What a shape's proof compares of its first statement: the governed statement, never its
    plan slot (``statement_shape._Seen``)."""
    return made[1]


def _same_compiled(made: Any, first: Any, theirs: "Lifted") -> bool:  # REQ-1877
    """:func:`_same_statement` of two statements governed on the compiled stage."""
    from provisa.compiler.params import spelled

    (_, one, kept), other = made, first
    return (
        kept
        and spelled(one.governed_sql, theirs.numbered()) == other.governed_sql
        and _governed_under(one, one.gov_ctx) == _governed_under(other, other.gov_ctx)
    )


def _same_statement(made: Any, first: Any, theirs: "Lifted") -> bool:  # REQ-1877
    """Whether a statement governed with its values bound is ``first``, governed with them written
    in it, given ``first``'s values back."""
    from provisa.compiler.params import spelled

    (_, one, kept), other = made, first
    return (
        kept
        and spelled(one.governed_semantic, theirs.numbered()) == other.governed_semantic
        and (one.metric_semantic_sql is None) == (other.metric_semantic_sql is None)
        # A statement staged or folded (REQ-2131, REQ-2002) holds more than its text.
        and not {"columns", "embed", "staged"} & (one.memo.keys() | other.memo.keys())
        and _governed_under(one, one.gov_ctx) == _governed_under(other, other.gov_ctx)
    )


def _governed_under(governed: Any, gov_ctx: Any) -> tuple[Any, ...]:  # REQ-1877
    """What a governed statement holds beside its text."""
    return (
        governed.table_ids,
        governed.views_read,
        governed.settings_read,
        governed.travel,
        gov_ctx.row_limit,
        gov_ctx.list_limit,
        gov_ctx.limit_ceiling,
    )


async def _govern_anew(
    sql: str,
    view: ModelView,
    role: dict,
    *,
    session_vars: Callable[[], dict[str, str]],
    product_statement: bool,
    model_statement: bool,
    names_written: frozenset[str],
    as_of: str | None,
    relation_argument: bool,
    parsed: Callable[[], Any] | None,
    front: Any = None,
    narrow: Callable[[Any], Any] | None = None,
) -> tuple[_Governed, bool]:
    """:func:`govern_statement` for a statement not kept governed, and whether it is one to keep.
    It is governed on ``view``'s surface and is of ``view``'s generation, whatever a rebuild has
    moved to since: a later request, and a prepared statement's Execute, governs it again.
    Kept, it names the session variables it reads; else it holds this caller's values.

    ``narrow`` (REQ-203): what gives the role's governance context the row rules the approval hook
    adds to this one use. ``front``: the statement as ``prepare_front_end`` prepared it before
    (``_Governed.front``)."""
    import sqlglot.expressions as exp

    from provisa.audit.pipeline import write_denial, write_refusals_recorded
    from provisa.compiler.cte_utils import names_a_cte_in_scope
    from provisa.compiler.params import extract_params_comment, extract_relationship_guard_comment
    from provisa.compiler.sql_validator import (
        GovernanceRefused,
        as_postgres,
        client_table_function,
        validate_sql,
        view_command,
        view_command_inputs,
    )
    from provisa.compiler.stage2 import govern, governed_tree, refuse_row_bounds
    from provisa.pgwire.call_rights import refuse_calls
    from provisa.pgwire.governed_plan import OWN_STATEMENT, role_governance
    from provisa.security.selected_domains import refuse_outside

    state, role_id, surface = view.state, view.role_id, view.surface
    ctx = surface.context
    raw_sql, embedded_params = extract_params_comment(sql)
    raw_sql, sql_opts_out = extract_relationship_guard_comment(raw_sql)
    if raw_sql != sql:
        # REQ-913: the tree was read with the comments this text no longer holds.
        parsed = None

    built: list[Any] = []

    def _governance() -> Any:
        if not built:
            governance = role_governance(state, surface, role_id, view.statement)
            # REQ-039: this is the path of SQL a role wrote; a surface's is _govern_compiled.
            governance = dataclasses.replace(governance, role_wrote=True)
            built.append(governance if narrow is None else narrow(governance))
        return built[0]

    # REQ-1866: parse + REQ-1159's inline-command-localization check + REQ-1317's metric
    # expansion — the pure pre-governance stage, cached by (role, exact SQL text, schema
    # generation) when the earlier call found no inline command to localize (a hit that DID
    # localize a command is never cached — see prepare_front_end's own docstring for why).
    # Governance/routing below this point are untouched and always run per call, on every hit
    # or miss alike.
    from provisa.compiler.prepared import prepare_front_end

    from provisa.compiler.definitions import DefinitionNotAvailable
    from provisa.compiler.served_statements import ExpressionNotStatement, StatementNotServed
    from provisa.compiler.write_admission import WritePartNotCarried
    from provisa.core.json_refusal import JsonColumnDrift
    from provisa.core.pg_error import PostgresError
    from provisa.federation.duckdb_backend import syntax_error
    from provisa.transpiler.graph_table import GraphTableRefused

    # REQ-870: a statement the model holds (a view's definition, a command's own) or the product
    # writes calls what its author may; a command's relation argument is always its caller's.
    _callers = relation_argument or not (
        model_statement or product_statement or OWN_STATEMENT.get()
    )

    async def _judge_calls(tree: Any) -> None:
        await refuse_calls(tree, sql, role_id, state, _governance, ctx, names_written)

    try:
        _front = front or await prepare_front_end(
            raw_sql,
            role_id,
            state,
            _localize_inline_commands,
            parsed=parsed,
            judge_calls=_judge_calls if _callers else None,
        )
    except GovernanceRefused:
        # Nor is a call of a function the role may not make (REQ-870), recorded where it is found.
        raise
    except DefinitionNotAvailable:
        # Not a parse error: a definition statement, refused as itself on every surface.
        raise
    except ExpressionNotStatement:
        # An expression where a statement stands: a syntax error when PostgreSQL's grammar does
        # not read the text, answered in its words and SQLSTATE (42601); else not served.
        said = syntax_error(raw_sql)
        if said is None:
            raise
        raise ValueError(f"SQL parse error: {said}") from PostgresError("42601", said)
    except (StatementNotServed, WritePartNotCarried, GraphTableRefused):
        # Nor is a statement that is neither a query nor a data write, a write holding a part
        # that is not carried to its source, or a GRAPH_TABLE holding a part not served.
        raise
    except JsonColumnDrift:
        # Nor is a metric over a column whose type at its source has changed (REQ-2320).
        raise
    except Exception as exc:
        raise ValueError(f"SQL parse error: {exc}") from exc
    normalized_sql = _front.normalized_sql
    # Governed in place: a statement whose commands ran keeps the form they left, for the use that
    # governs it again (_Governed.front).
    _parsed_input = _front.parsed.copy() if _front.localized else _front.parsed
    _metric_semantic_sql = _front.metric_semantic_sql
    # REQ-2515: a GRAPH_TABLE is, from here on, the joins it stands for, over the tables and
    # relationships of this role's graph: every later step reads it as those joins by hand.
    from provisa.gql import pgq

    _graphs_written_out: str | None = None
    if pgq.mentions(normalized_sql):  # REQ-913: walk-test, spares the walk
        from provisa.api.rest.cypher_exec import _build_label_map
        from provisa.api.rest.cypher_plan import GraphModel

        _model = GraphModel(state, role_id, ctx, view.statement, surface)
        _graph = _build_label_map(ctx, role_id, state, model=_model)
        try:
            # Off the loop (REQ-1882): a pattern's every way is told and lowered here.
            _written_out = await _off_loop(
                pgq.rewrite,
                _parsed_input,
                _graph,
                ctx,
                state.class_tables.values(),
                pgq.for_reader(state, _model.role["domain_access"]),
            )
        except pgq.NotInGraph as refused:
            # REQ-1386: recorded as the same read by hand is, with the tables the name is of.
            _of = refused.tables_named(_governance().table_map, state.relationships)
            await write_denial(sql, role_id, None, None, state, named=_of)
            raise
        if _written_out:
            _graphs_written_out = normalized_sql = _parsed_input.sql(dialect="postgres")
            if _metric_semantic_sql is not None:
                _metric_semantic_sql = normalized_sql
    # REQ-1163: a relation's time-travel arguments are lifted off the statement as read (REQ-913),
    # before governance or any view stage reads it; each reference is read at its own time, the
    # rest at the request's.
    from provisa.mv.time_travel import lift_statement, plain

    _travel = plain(as_of)
    if "=>" in normalized_sql:  # REQ-913: walk-test, spares the walk
        _travel = lift_statement(_parsed_input, state, _governance, ctx, as_of)
        if _travel.by_alias:
            normalized_sql = _parsed_input.sql(dialect="postgres")
            if _metric_semantic_sql is not None:
                _metric_semantic_sql = normalized_sql
    # REQ-1986: a parameter is bound under its own name and its alias alike; from here on the
    # statement names each by its column, which governance and the binder read it by.
    from provisa.compiler.nf_extractor import name_parameters_by_column

    if name_parameters_by_column(_parsed_input, ctx):
        normalized_sql = _parsed_input.sql(dialect="postgres")
        if _metric_semantic_sql is not None:
            _metric_semantic_sql = normalized_sql

    # Refused before the role's governance is built: its record names no table (REQ-1386).
    with write_refusals_recorded(sql, role_id, _parsed_input, None, state):
        _reject_physical_source_refs(_parsed_input, state)
    if _drop_served_database(_parsed_input, state):
        normalized_sql = _parsed_input.sql(dialect="postgres")
        if _metric_semantic_sql is not None:
            _metric_semantic_sql = normalized_sql
    from provisa.compiler import pivot

    with write_refusals_recorded(sql, role_id, _parsed_input, _governance(), state):  # REQ-1386
        # REQ-2474: a PIVOT or UNPIVOT is, from here on, the plain SQL it stands for, over the
        # columns this role is served.
        if pivot.mentions(normalized_sql):  # REQ-913: walk-test, spares the walk
            if pivot.rewrite(_parsed_input, pivot.served_columns(_governance())):
                normalized_sql = _parsed_input.sql(dialect="postgres")
                if _metric_semantic_sql is not None:
                    _metric_semantic_sql = normalized_sql
        # REQ-1157: view/MV-backed relations are query-only
        _reject_view_writes(_parsed_input, state, _governance())
        # REQ-1529: and a branch writes only through a binding whose supplier admits it.
        await _reject_unbound_writes(_parsed_input, state)

    gov_ctx = _governance()
    if current_catalog_request.get() is not None:
        # REQ-2190, REQ-005: a catalog statement is answered whole. The role's row cap bounds the
        # data it reads, not the catalog a client discovers it by: capped, a discovery statement
        # (DuckDB's ATTACH reads pg_class x pg_attribute, pg_catalog's own rows first) is answered
        # system relations and none of the role's tables. Row scope and column rules still hold,
        # as does a ceiling set on a table; the role's context, shared by its statements, is kept.
        gov_ctx = dataclasses.replace(gov_ctx, limit_ceiling=None)
    elif relation_argument:
        # REQ-1159 (amended 2026-11-28): a command's relation argument is held to the role's hard
        # row cap -- its own max_rows, else the default row limit unless it holds FULL_RESULTS --
        # and a ceiling set on a table it reads. A read that cap cuts is refused by its caller
        # (the plan's limit_outcome), never handed on truncated.
        from provisa.compiler.stage2 import hard_row_cap

        cap = hard_row_cap(role)
        gov_ctx = dataclasses.replace(gov_ctx, limit_ceiling=None if cap is None else cap.limit)
    # REQ-2219: the first governance rule. Every object the statement touches is in the person's
    # mask, before any other rule reads the statement or any view is read for this reader.
    from provisa.compiler.entitlement_rule import entitlement_violations

    _outside = entitlement_violations(
        _parsed_input,
        _entitlement_statement(_parsed_input, gov_ctx, state),
        gov_ctx,
    )
    if _outside:
        await write_denial(sql, role_id, _parsed_input, gov_ctx, state)
        raise GovernanceRefused(_outside)
    # ONE semantic statement: every view the statement reads is replaced by its SQL before
    # governance, so governance judges it whole for this reader (provisa.mv.view_read).
    # REQ-2099: the views read through their expansion, whose references the statement no longer
    # holds (a relationship whose source is one feeds the code table it joins). None without views.
    _views_read: tuple[int, ...] = ()
    # REQ-913: the client's statement, parsed once as written (prepare_front_end), is the tree
    # validated and governed; a view it reads is expanded into that tree (view_read.semantic_trees):
    # ``_marked`` governed, ``_validated`` judged by the V-rules. None: it reads no view.
    _marked: Any = None
    _validated: Any = None
    _view_map = getattr(state, "view_sql_map", None)
    if _view_map:
        from provisa.mv.view_read import semantic_trees

        if _name_views_as_registered(_parsed_input, _view_map, gov_ctx):
            normalized_sql = _parsed_input.sql(dialect="postgres")
        # REQ-039: governance reads each view body as marked; every other use reads it unmarked.
        _trees = semantic_trees(_parsed_input, _view_map, state, gov_ctx)
        if _trees is not None:
            _marked, _validated = _trees
    _classes_read: tuple[int, ...] = ()
    if _graphs_written_out is not None:
        from provisa.mv.view_read import classes_read

        _classes_read = tuple(classes_read(_parsed_input, gov_ctx).values())
    _expanded = _marked is not None
    if _expanded:
        from provisa.compiler.stage2 import unmarked_tree
        from provisa.mv.view_read import expanded_views

        _views_read = expanded_views(_marked, gov_ctx.table_map)
        _parsed_input = unmarked_tree(_marked)
        normalized_sql = _parsed_input.sql(dialect="postgres")
    await _guard_complexity(sql, role_id, _parsed_input, gov_ctx, ctx, state)

    # REQ-2190: a client's join on oids is no registered relationship; row scope and column rules
    # hold on a catalog statement as on any.
    _bypass_guard = (
        product_statement
        or current_catalog_request.get() is not None
        or relationship_guard_bypassed(role, state, statement_opts_out=sql_opts_out)
    )

    # REQ-1877: in-memory, TTL-evicted cache of the validate_sql + domain-access outcome — see
    # provisa/compiler/compiled_query_cache.py for the read-verified scope decision (routing/
    # physical-SQL caching is NOT done here: it is entangled with live hot-table state that must
    # be rechecked every call, per this task's own constraints). Both checks are pure functions
    # of (SQL shape and the literals a rule reads, role, schema generation, relationship-guard
    # bypass) — no live-state dependency — so a HIT means only "an identical shape already
    # validated clean for this role under this schema generation," never a stale allow.
    from provisa.audit.context import current_audit_identity
    from provisa.compiler.compiled_query_cache import (
        CompiledOutcome,
        compiled_query_cache_key,
        source_constants,
    )

    _cq_identity = current_audit_identity()
    _cq_person_id = _cq_identity.user_id if _cq_identity is not None else None
    # What the rules judge, the views it reads marked: a view's body is read as its administrator's.
    _judged = _validated if _expanded else _parsed_input
    _cq_key = compiled_query_cache_key(
        _judged,
        source_constants(ctx),
        role_id,
        _cq_person_id,
        *view.generation,
        _bypass_guard,
    )
    _table_functions = governed_table_functions(state, role_id)
    _view_commands = view_commands(state)
    if state.compiled_query_cache.get(_cq_key) is None:
        violations = await _off_loop(
            validate_sql,
            _judged,
            ctx,
            gov_ctx,
            role,
            getattr(state, "tables", []),
            bypass_relationship_guard=_bypass_guard,
            bypass_uncovered_relationships=True,
            table_functions=_table_functions,
            view_commands=_view_commands,
        )

        _role_domain_access = role["domain_access"]
        if "*" not in _role_domain_access:
            from provisa.compiler.naming import physical_relation_name, table_id_of

            try:
                # Read as validate_sql reads it: ``explode`` is no unnest (client_table_function).
                # Each tree is read, never changed.
                parsed_tree = _judged
                # REQ-2249: a code command a view's definition calls reads its table arguments.
                _read = [*parsed_tree.find_all(exp.Table)]
                _read += view_command_inputs(parsed_tree, _view_commands)
                for tbl in _read:
                    if isinstance(tbl.this, exp.XMLTable):
                        continue  # REQ-2167: no relation; what it reads is the statement's own
                    if view_command(tbl, _view_commands) is not None:
                        continue  # REQ-2249: its table arguments are read in its place
                    if client_table_function(tbl, _table_functions) or names_a_cte_in_scope(tbl):
                        continue
                    tbl_name = tbl.name
                    tbl_db = tbl.db
                    if tbl.catalog and tbl_db:
                        # REQ-1366, REQ-1921: a catalog-qualified name -- a view's body is lowered
                        # to them -- is read by its catalog alone, as governance reads it
                        # (naming.table_id_of): two sources' tables of one schema.table (an EU and
                        # a US public.customers) share a name that is neither's
                        # (stage2._domain_names_first), and only the catalog tells them apart.
                        full_key = physical_relation_name(tbl.catalog, tbl_db, tbl_name)
                        reached = table_id_of(tbl, gov_ctx.table_map) is not None
                    else:
                        full_key = f"{tbl_db}.{tbl_name}" if tbl_db else tbl_name
                        reached = full_key in gov_ctx.table_map or tbl_name in gov_ctx.table_map
                    if not reached:
                        from provisa.compiler.sql_validator import ValidationViolation

                        violations.append(
                            ValidationViolation(
                                "V000", f"Table {full_key!r} not accessible for role {role_id!r}"
                            )
                        )
            except Exception as exc:
                # SECURITY: never skip the domain-access check on a parse/lookup error — fail closed.
                await write_denial(sql, role_id, _parsed_input, gov_ctx, state)
                from provisa.compiler.view_expand import without_marks

                # REQ-039: the statement checked is marked; the mark never leaves the server.
                raise PermissionError(
                    f"Domain-access check could not be evaluated for role {role_id!r}: "
                    f"{without_marks(str(exc))}"
                ) from None

        if violations:
            from provisa.compiler.sql_validator import GovernanceRefused

            await write_denial(sql, role_id, _parsed_input, gov_ctx, state)
            raise GovernanceRefused(violations)

        state.compiled_query_cache.put(_cq_key, CompiledOutcome())

    # REQ-913: read as written for validation; from here on as PostgreSQL reads it.
    _parsed_input = as_postgres(_parsed_input)
    if _expanded:
        _marked = as_postgres(_marked)

    from provisa.audit.pipeline import resolve_table_ids

    _table_ids = tuple(resolve_table_ids(_parsed_input, gov_ctx))  # REQ-1897
    # REQ-2253: an AI-assisted call reads only the domains selected in the domain filter. Asked
    # per call, of a kept statement above as of this one: the selection is not part of its key.
    with write_refusals_recorded(sql, role_id, _parsed_input, gov_ctx, state):  # REQ-1386
        refuse_outside(state, _table_ids)

    # REQ-272: apply_governance enforces full Stage-2 governance on this SQL path — RLS,
    # masking, visibility, and the role row-cap ceiling (gov_ctx carries the role, so
    # resolve_row_cap applies). Statistical sampling is the GraphQL `sample` arg → TABLESAMPLE,
    # a query-construction feature with no equivalent for already-formed raw SQL, so it is N/A
    # here; there is no ungoverned access path.
    # REQ-863 pipeline order: governance → post-governance optimization → routing.
    # REQ-1882: apply_governance re-parses+transforms the statement's AST (sqlglot) synchronously;
    # off-load it (see _off_loop's own docstring).
    from provisa.vector import similarity as _similarity

    # REQ-423/429: the registered models' dimensions, which governance completes each
    # similarity search with.
    _registry = await vector_registry(state) if _similarity.mentions(normalized_sql) else None
    if _registry is not None:
        gov_ctx.embedding_dims = {m.id: m.dimensions for m in _registry.list_enabled()}
    # REQ-913: the governed statement is a tree from here to emission; its text, written once
    # below, is what keys, records and reports it.
    from provisa.observability.stage_trace import trace_stage

    trace_stage("govern.in", normalized_sql)
    from provisa.compiler.write_admission import is_write

    # A write is admitted on its caller's values; a read's are written into it once governed.
    _writes = is_write(_parsed_input)
    _admission_vars = session_vars() if _writes else None
    with write_refusals_recorded(sql, role_id, _parsed_input, gov_ctx, state):  # REQ-1386
        refuse_row_bounds(_parsed_input, gov_ctx)
        if _expanded:
            # The marked statement is governed in place: nothing reads it after.
            governed_statement = await _off_loop(
                governed_tree, _marked, gov_ctx, _admission_vars, embedded_params or None
            )
        else:
            governed_statement = await _off_loop(
                govern, _parsed_input.copy(), gov_ctx, _admission_vars, embedded_params or None
            )
    governed_semantic = governed_statement.sql(dialect="postgres")
    trace_stage("govern.out", governed_semantic)
    # REQ-039, REQ-1942: a write as admitted, before what it reads was moved over the governed
    # relation -- what a Reversible environment keeps it by (route_governed).
    _admitted_write = gov_ctx.admitted_write
    # REQ-2109: a table whose rows are its versions is read at each reference's time travel. The
    # versions read is Provisa's own, like a row rule or a view's internals: it is applied to the
    # governed statement, so its reads of the recorded time are not judged against the caller's
    # grants -- the caller is governed on the statement it wrote.
    from provisa.mv.bitemporal_tables import read_versions

    # REQ-2131 (amended 2026-11-16), REQ-2249: a view applying a column transform or calling a code
    # command is read from its stored rows under the reader's row rules and masks, applied to the
    # governed statement as a row rule is (mv/view_read.py).
    from provisa.mv.view_read import read_stored_view_tree

    _read_on_tree = await read_stored_view_tree(governed_statement, state, gov_ctx, _travel)
    # REQ-1893: after the stored views, whose rules read tables of versions too.
    if read_versions(governed_statement, state, gov_ctx, _travel) or _read_on_tree:
        governed_semantic = governed_statement.sql(dialect="postgres")
    # REQ-913: the stages below change the governed tree in place; ``_rewritten`` says one ran, and
    # its text is written again from the tree. Their walk-tests read the text written above: no
    # stage adds a call another tests for.
    _rewritten = False
    if _registry is not None:
        # REQ-430: a text the statement searches for is embedded once, with the statement.
        await _similarity.embed_text_queries(governed_statement, _registry)
        _rewritten = True
    from provisa.vector import embed_fn as _embed_fn

    _memo: dict[str, Any] = {}
    _transforms = getattr(state, "column_transforms", None) or {}
    _staging = False  # REQ-2131: a CTE of the statement holds a column transform
    if _transforms:
        # REQ-2131: a column transform is Provisa's: its select-list call reads its input columns,
        # and the function's output columns replace them once the rows are read (the plan's
        # ``columns``). Folded before embed(), whose select-list positions are then the folded ones.
        from provisa.codesource import columns_fold as _columns_fold

        # REQ-913: walk-test, spares the walk
        if _columns_fold.mentions(governed_semantic, _transforms):
            from provisa.api.data.action_exec import admit_command
            from provisa.codesource import columns_stage

            def _admit(command: dict, name: str) -> None:
                admit_command(command, state, role_id, name)

            # A CTE holding one is a staged step (REQ-2131, amended 2026-10-27): the statement is
            # staged once its session settings are resolved (_bound_to_session), and run in stages when it
            # routes (_staged_plan); its calls are folded stage by stage.
            _staging = columns_stage.holds(governed_statement, _transforms)
            if not _staging:
                _columns = await _off_loop(
                    _columns_fold.fold_tree, governed_statement, _transforms, _admit
                )
                _rewritten = True
                if _columns.calls:
                    _memo["columns"] = _columns
    # REQ-913: walk-test, spares the walk
    if _embed_fn.mentions(governed_semantic) and not _staging:
        # (A staged statement's embed() calls are folded read by read, with its transforms.)
        # REQ-2002: embed() is Provisa's: a literal text is embedded now, a text of rows once the
        # rows are read (the plan's ``embedded``); no source or engine sees the call.
        _folded = await _embed_fn.fold_tree(
            governed_statement, _registry or await vector_registry(state), embedding_provider
        )
        _rewritten = True
        _memo["embed"] = _folded

    if _rewritten:
        governed_semantic = governed_statement.sql(dialect="postgres")
    if _admitted_write is not None:
        _memo["admitted_write"] = _admitted_write
    if _graphs_written_out is not None:
        _memo["graphs_written_out"] = _graphs_written_out  # REQ-2066: judged per call
    _memo["semantic_statement"] = normalized_sql  # REQ-2222: as an EXPLAIN reports it
    governed = _Governed(
        sql=sql,
        role_id=role_id,
        role=role,
        ctx=ctx,
        gov_ctx=gov_ctx,
        comment_params=embedded_params,
        parsed=_parsed_input,
        metric_semantic_sql=_metric_semantic_sql,
        table_ids=_table_ids,
        views_read=_views_read,
        classes_read=_classes_read,
        governed_semantic=governed_semantic,
        tree=governed_statement,
        settings_read=_settings_read(governed_statement, governed_semantic),
        admitted_on=_admission_vars,
        stages_columns=_staging,
        schema_generation=view.generation,
        surface=surface,
        stamp=_mint_stamp(),
        memo=_memo,
        as_of=as_of,
        travel=_travel,
        product_statement=product_statement,
        model_statement=model_statement,
        names_written=names_written,
        relation_argument=relation_argument,
        front=_front if _front.localized else None,
        # Not kept: a write (its admission checks run per call) and a statement that runs a
        # registered command while it is prepared, whose rows -- this caller's, now -- are in the
        # statement. The slot itself refuses one governed while a schema rebuild was moving the
        # state it read.
        shared=not (
            _writes or _front.localized or _calls_a_registered_command(_parsed_input, state)
        ),
    )
    if not governed.shared:
        return await _bound_to_session(governed, session_vars(), state), False
    if not governed.settings_read:
        governed = await _bound_to_session(governed, {}, state)
    return governed, True


async def _bound_to_session(
    governed: _Governed, session_vars: Mapping[str, str], state: Any
) -> _Governed:
    """``governed`` with the caller's session variables written into it, and staged where it holds
    a staged column transform. What it derives is its own: its ``memo`` starts as ``governed``'s
    facts and no fact derived from these values reaches another caller's."""
    tree, text, memo = governed.tree, governed.governed_semantic, undecided(governed.memo)
    if governed.settings_read:
        tree = _with_session_values(tree, session_vars)
        text = tree.sql(dialect="postgres")
    if governed.stages_columns:
        from provisa.api.data.action_exec import admit_command
        from provisa.codesource import columns_stage

        memo["staged"] = await _off_loop(
            columns_stage.stage,
            tree,
            state.column_transforms,
            lambda command, name: admit_command(command, state, governed.role_id, name),
        )
    written = {name: session_vars.get(name) for name in governed.settings_read}
    return dataclasses.replace(
        governed, tree=tree, governed_semantic=text, memo=memo, values_written=written
    )


async def _route_bounded(
    governed: "_Governed",
    *,
    approved: bool = False,
    approval_rules: Mapping[int, Any] | None = None,
    **how: Any,
) -> _Plan:
    """:func:`route_governed`, the plan carrying the row limit the statement was bounded at
    (REQ-1949). An EXPLAIN of the statement is no read of its rows and carries none.

    ``approved`` (REQ-203): the statement is a step of one the approval hook was already asked
    for: it is not asked for again. Said by ``kept_mutations`` alone, whose reads are such steps.
    ``approval_rules``: the row rules the hook's filter gave that statement, None where it added
    none; the step is governed with them, so the filter holds on every table it reads."""
    from provisa.api.app import state
    from provisa.audit.pipeline import write_refusals_recorded
    from provisa.api.data.materialization import statement_scratch

    with (
        statement_scratch() as scratch,
        governed_on(state, governed.surface, governed.role_id, governed.sql),
        _dropped_if_failed(lambda: scratch, state),  # REQ-1986: landed, then routing failed
    ):
        # REQ-203: the approval hook is asked here, once per execution of the statement: before
        # its cached answer is looked up, its route is chosen or any of its steps is planned.
        # A step of one already asked for was asked for with it.
        remembered, asked = False, approved
        if not approved:
            governed, remembered, asked = await _approved(
                governed, state, how.get("building"), how.get("creates")
            )
        elif approval_rules:
            governed = await _narrowed_by_approval(governed, approval_rules, state, step=True)
        # REQ-1386: a write its route refuses (one reading another source with no key to carry it).
        with write_refusals_recorded(
            governed.sql, governed.role_id, governed.parsed, governed.gov_ctx, state
        ):
            plan = await route_governed(governed, approval_asked=asked, **how)
        plan.refuse_moved()  # a kept route is decided without reading the sources again
    plan.approval_remembered = remembered  # REQ-203
    plan.scratch = tuple(scratch)
    if how.get("explain") is None:
        plan.row_limit = governed.gov_ctx.row_limit
        plan.list_limit = governed.gov_ctx.list_limit
    plan.session_read = governed.settings_read  # REQ-2404
    plan.shared = governed.shared  # REQ-2404
    plan.views_expanded = governed.views_read  # REQ-2066, REQ-2404
    plan.classes_read = governed.classes_read  # REQ-2469
    plan.embedded = governed.memo.get("embed")  # REQ-2002
    plan.columns = governed.memo.get("columns")  # REQ-2131
    return plan


async def _approved(
    governed: "_Governed", state: Any, building: str | None, creates: Any = None
) -> tuple["_Governed", bool, bool]:
    """``governed`` as the approval hook lets it run, its filter applied (REQ-203), whether the
    hook answered from what it remembered, and whether it was asked at all (REQ-204); raises
    :class:`ApprovalDenied` where it does not let it run."""
    rules, remembered, asked = await _approval_stage(
        state,
        governed.role_id,
        governed.gov_ctx,
        sql=governed.sql,
        tree=governed.parsed,
        governed_tree=governed.tree,
        table_ids=governed.table_ids,
        views_read=governed.views_read,
        memo=governed.memo,
        session_vars=governed.session_vars,
        building=building,
        creates=creates,
    )
    if rules:
        governed = await _narrowed_by_approval(governed, rules, state)
    return governed, remembered, asked


async def admit_read(sql: str, role_id: str, state: Any) -> None:  # REQ-2282, REQ-203
    """Raise the refusal ``role_id`` would get for the read ``sql`` under its rights or by the
    approval hook, and run nothing: the statement is neither routed nor sent to a source. What is
    kept of governing it serves the read itself (REQ-1877); the hook is asked again for that one."""

    governed = await govern_statement(sql, role_id)
    with governed_on(state, governed.surface, role_id):
        await _approved(governed, state, None)


async def _narrowed_by_approval(
    governed: "_Governed", rules: Mapping[int, Any], state: Any, *, step: bool = False
) -> "_Governed":  # REQ-203
    """``governed`` governed again with ``rules``, the approval hook's filter, among the role's row
    rules: this use's own, kept nowhere. Its text is governed as its caller wrote it: what its
    values decide was proven for the role's own rules, not for these (REQ-1877). ``step``: see
    :func:`_refuse_unheld`."""
    from provisa.compiler.approval_filter import narrowed
    from provisa.core.request_context import session_vars_for

    assert governed.role is not None  # it was governed as this role
    role = governed.role
    given = governed.session_vars
    again, shared = await _held_by_stored_rows(
        _govern_anew(
            governed.sql,
            ModelView(state, governed.role_id, governed.sql, governed.surface),
            role,
            session_vars=lambda: given if given is not None else session_vars_for(role),
            product_statement=governed.product_statement,
            model_statement=governed.model_statement,
            names_written=governed.names_written,
            as_of=governed.as_of,
            relation_argument=governed.relation_argument,
            parsed=governed.reading,
            front=governed.front,
            narrow=lambda governance: narrowed(governance, rules),
        ),
        governed.sql,
        governed.role_id,
        governed.parsed,
        governed.gov_ctx,
        state,
    )
    if shared and again.settings_read:
        values = given if given is not None else session_vars_for(role)
        again = await _bound_to_session(again, values, state)
    await _refuse_unheld(rules, again, governed.sql, governed.role_id, state, step=step)
    return dataclasses.replace(
        again, session_vars=given, reading=governed.reading, approval_rules=rules, shared=False
    )


async def _held_by_stored_rows[T](
    governing: Awaitable[T], sql: str, role_id: str, tree: Any, gov_ctx: Any, state: Any
) -> T:  # REQ-203, REQ-2131
    """``governing``, a governing of the statement again under the approval hook's filter. A
    bitemporal view's kept history that cannot hold a row rule refuses it (``RowRuleUnheld``): the
    role's own rules were held when the statement was governed first, so the rule unheld is the
    hook's filter, and the statement is denied as one whose filter cannot be applied there."""
    from provisa.audit.pipeline import write_denial
    from provisa.mv.transform_view_rules import RowRuleUnheld

    try:
        return await governing
    except RowRuleUnheld:
        await write_denial(sql, role_id, tree, gov_ctx, state)  # REQ-1386
        raise ApprovalDenied(_NOT_ON_STORED_ROWS) from None


async def _refuse_unheld(
    rules: Mapping[int, Any],
    again: Any,
    sql: str,
    role_id: str,
    state: Any,
    *,
    step: bool = False,
) -> None:  # REQ-203
    """Refuse a statement that reads rows of a table the hook's filter is on from anywhere but the
    table: a view governance left standing is answered from rows of its own (its log, its stored
    table, another region's copy), on which a row rule of a table behind it does not act. That the
    statement reads the table as well, where the rule does act, changes nothing of the view. An
    entity's tables hold copies of other tables' values in the same way (REQ-2281).

    ``step``: ``again`` is a step of a statement already held to this. It need not read every table
    the statement did (a kept INSERT of VALUES reads none); what it does read is held to it."""
    from provisa.audit.pipeline import write_denial
    from provisa.compiler.stage2 import view_table_ids
    from provisa.mv.view_read import tables_behind, tables_copied_behind, view_statement

    gov_ctx, view_map = again.gov_ctx, getattr(state, "view_sql_map", None) or {}
    elsewhere: set[int] = set()
    for view, own in view_table_ids(gov_ctx.table_map, view_map).items():
        if own in again.table_ids:
            read = view_statement(view, own, gov_ctx.table_map)
            elsewhere |= tables_behind(read, view_map, state, gov_ctx) - {own}
    read_ids = {*again.table_ids, *again.views_read, *elsewhere}
    if tables_copied_behind(read_ids, view_map, state, gov_ctx) & rules.keys():
        await write_denial(sql, role_id, again.parsed, gov_ctx, state)  # REQ-1386
        raise ApprovalDenied(_NOT_ON_ENTITY_ROWS)
    unread = rules.keys() - {*again.table_ids, *again.views_read}
    if elsewhere & rules.keys() or (unread and not step):
        await write_denial(sql, role_id, again.parsed, gov_ctx, state)  # REQ-1386
        raise ApprovalDenied(_NOT_ON_STORED_ROWS)


@dataclass
class _TwoStepWrite:  # REQ-2001
    """A write that reads another source, in two steps: ``read`` is the plan of its governed read
    -- an INSERT ... SELECT's SELECT, a MERGE's USING query -- and the rows it answers are then
    written on the target's source under ``template``, the governed write:

    - an INSERT as INSERT ... VALUES, its ON CONFLICT clause kept, ``batch`` rows a statement;
    - a MERGE as one MERGE, its USING the rows read (a VALUES list under the USING's alias and
      the read's column names), so its WHENs, a WHEN NOT MATCHED BY SOURCE included, act on the
      target in one statement there."""

    governed: Any  # the governed write
    template: Any  # its parsed governed form, its read to be replaced by the rows read
    target_source: str
    read: Any = None  # the plan of its read
    batch: int = 500
    params: list | None = None  # the values the statement's own ``$n`` bind

    @property
    def merge(self) -> bool:
        import sqlglot.expressions as exp

        return isinstance(self.template, exp.Merge)

    def read_query(self, tree: Any) -> Any:
        """The read of ``tree`` -- the governed write, or the statement as written: an INSERT's
        SELECT, a MERGE's USING query (its subquery, or every column of the table it names), as a
        statement of its own (REQ-039: ``sql_rewrite.split_read``)."""
        import sqlglot.expressions as exp

        from provisa.compiler.sql_rewrite import split_read

        if not isinstance(tree, exp.Merge):
            return split_read(tree, tree.expression)
        using = tree.args["using"]
        if isinstance(using, exp.Subquery):
            return split_read(tree, using.this)
        return split_read(tree, exp.select("*").from_(using.copy()))

    def write(self) -> tuple[Any, list]:
        """A copy of the governed write its rows are written by, and the statement's values its
        ``$1``..``$k`` bind (an ON, a WHEN, an ON CONFLICT names them): the rows read are bound
        after those. It has no WITH and no read of its own -- a MERGE's USING is its alias alone,
        an INSERT has no source -- until the rows read stand there."""
        import sqlglot.expressions as exp

        from provisa.codesource.columns_stage import own_params

        statement = self.template.copy()
        statement.set("with_", None)
        if self.merge:
            statement.set("using", exp.Table(this=_ident(statement.args["using"].alias_or_name)))
        else:
            statement.set("expression", None)
        return own_params(statement, self.params or [])


#: The most values a MERGE written in two steps binds: its rows are one statement on the target,
#: and a PostgreSQL driver binds at most this many values a statement.
_MERGE_VALUES_CAP = 32767


def _two_step_write(governed: "_Governed", written_table_id: int | None, state: Any):
    """The two-step form of a write that needs one, else None (REQ-2001, issue 253): an INSERT
    ... SELECT whose SELECT, or a MERGE whose USING query, reads a source other than its
    target's, or embeds the text of its rows (REQ-2002). Such a statement sent whole to one
    source would be sent to a source that cannot answer it."""
    import sqlglot.expressions as exp

    template = governed.tree.copy()  # REQ-913: the governed statement, a copy of its own
    if isinstance(template, exp.Insert):
        if not isinstance(template.expression, exp.Query):
            return None
    elif isinstance(template, exp.Merge):
        target = template.this
        if not any(
            (t.db, t.name) != (target.db, target.name)
            for t in template.args["using"].find_all(exp.Table)
        ):
            return None  # its USING is rows already (the second step's own statement)
    else:
        return None
    from provisa.compiler.stage2 import table_sources

    # REQ-1366: every table the statement reads, a row rule's included, by its source.
    sources = table_sources(governed.ctx)
    assert written_table_id is not None, "a write names the table it writes (written_table_id)"
    target_source = sources[written_table_id]
    read_ids = _read_by(governed.table_ids, governed.tree, governed.gov_ctx)
    reads = {sources[t] for t in read_ids if t != written_table_id}
    folded = governed.memo.get("embed")
    transformed = governed.memo.get("columns")  # REQ-2131: its rows' outputs, computed once read
    if reads <= {target_source} and (folded is None or not folded.rows) and transformed is None:
        return None
    if isinstance(template, exp.Merge):
        _by_source(template)  # refused by name before anything is read
    return _TwoStepWrite(governed=governed, template=template, target_source=target_source)


def _step(governed: "_Governed", tree: Any, **fields: Any) -> "_Governed":  # REQ-039, REQ-913
    """``tree``, made of the governed statement ``governed``, as the governed statement routed on
    its own: checked as that one is (``sql_rewrite.governed_step``). ``fields`` are the facts of it
    that are not ``governed``'s. Every statement cut out of a governed one is routed as this."""
    from provisa.compiler.sql_rewrite import governed_step

    return dataclasses.replace(
        governed, governed_semantic=tree.sql(dialect="postgres"), tree=governed_step(tree), **fields
    )


async def _two_step_plan(
    governed: "_Governed",
    two: _TwoStepWrite,
    *,
    params: list | None,
    as_of: str | None,
    audit: Any,
    state: Any,
    approval_asked: bool,
) -> "_Plan":
    """The plan of a write in two steps: its governed read routed as any read, and the
    statement's own record (one audit row, one after-write for its target)."""
    from provisa.codesource.columns_stage import own_params
    from provisa.transpiler.router import Route

    # The statement's values, sent with it or given by its comment: its read and its write are
    # each given those they name. ``parsed`` is numbered as the read it is the statement of.
    two.params = params if params is not None else governed.comment_params
    asked, parsed = two.read_query(two.template), two.read_query(governed.parsed)
    given = None
    if two.params is not None:
        asked, given = own_params(asked, two.params)
        parsed, _ = own_params(parsed, two.params)
    read_governed = _step(governed, asked, parsed=parsed, comment_params=None, memo={})
    read = await route_governed(
        read_governed, params=given, as_of=as_of, approval_asked=approval_asked
    )
    read.audit = None  # the statement's one record is the write's
    read.embedded = governed.memo.get("embed")  # REQ-2002: its rows' texts, embedded once read
    read.columns = governed.memo.get("columns")  # REQ-2131: its rows' outputs, computed once read
    two.read = read
    from provisa.compiler.write_admission import written_table_id

    return _Plan(
        route=Route.DIRECT,
        approval_asked=approval_asked,
        sql=governed.governed_semantic,
        governed_tree=governed.tree,
        source_id=two.target_source,
        dialect=state.source_dialects.get(two.target_source) or "postgres",
        exec_params=params,
        audit=audit,
        stamp=_mint_stamp(),  # governed-provenance: minted at the top of the pipeline
        route_reason=(
            "MERGE whose USING rows are read first, then merged on its target's source"
            if two.merge
            else "INSERT ... SELECT whose rows are read first, then written to its target's source"
        ),
        role_id=governed.role_id,
        table_ids=governed.table_ids,
        read_table_ids=_read_by(governed.table_ids, governed.tree, governed.gov_ctx),
        sources=frozenset({*read.sources, two.target_source}),
        writes_tables=True,
        ctx=governed.ctx,
        written_table_id=written_table_id(governed.parsed, governed.gov_ctx),
        embedded=governed.memo.get("embed"),
        two_step=two,
    )


@dataclass
class _StagedRead:  # REQ-2131
    """A statement whose CTEs holding a column transform run staged (codesource.columns_stage),
    with what each of its reads is routed under."""

    governed: Any  # _Governed
    staged: Any  # columns_stage.Staged
    params: list | None
    as_of: str | None


def _engine_product(state: Any) -> str | None:
    """``_Plan.product`` of a statement the engine runs: PostgreSQL's dialect is several products'."""
    engine = state.federation_engine
    return engine.engine.backend.engine_kind if engine.dialect == "postgres" else None


def _staged_plan(
    governed: "_Governed",
    staged: Any,
    *,
    params: list | None,
    as_of: str | None,
    audit: Any,
    approval_asked: bool,
) -> "_Plan":
    """The plan of a statement run staged: its reads are routed when it runs, the keys a join
    restricts a stage to being known only then; the statement's own record is the plan's."""
    from provisa.transpiler.router import Route

    return _Plan(
        route=Route.ENGINE,
        approval_asked=approval_asked,
        sql=governed.governed_semantic,
        source_id="",
        dialect="postgres",
        exec_params=params,
        audit=audit,
        stamp=_mint_stamp(),  # governed-provenance: minted at the top of the pipeline
        route_reason=(
            "its CTEs holding a column transform are read first, enriched and landed in session "
            "tables; then it reads them in the engine"
        ),
        role_id=governed.role_id,
        table_ids=governed.table_ids,
        read_table_ids=_read_by(governed.table_ids, governed.tree, governed.gov_ctx),
        staged=_StagedRead(governed, staged, params, as_of),
    )


async def _step_rows(plan: "_Plan", read: "_Plan", state: Any) -> QueryResult:
    """The rows of ``read``, one step of the statement ``plan`` carries out in steps. The replicas
    and stored views it was answered from are ``plan``'s, which the one audit row is of."""
    result = (await _execute_plan_bound(read, state)).materialize()
    plan.replicas_read = {**plan.replicas_read, **read.replicas_read}
    plan.views_read = {**plan.views_read, **read.views_read}
    plan.held_read = {**plan.held_read, **read.held_read}
    return result


async def _run_staged(plan: "_Plan", state: Any) -> QueryResult:  # REQ-2131
    """Each stage's CTE read on its own -- its join's other side first, when one restricts it --
    its rows enriched and landed in its session table; then the statement, reading those tables.
    Every read is the governed statement's own, routed as any read is; the tables end with it."""
    from provisa.api.data.action_exec import admit_command
    from provisa.codesource import columns_fold
    from provisa.codesource.columns_stage import own_params, stage_columns
    from provisa.compiler import temp_tables
    from provisa.federation.store_scope import drop_temp_table
    from provisa.federation.temp_address import schema_of
    from provisa.pgwire.temp_exec import landed_type, reland
    from provisa.vector import embed_fn

    run = plan.staged
    session = temp_tables.current()
    assert session is not None, "a statement is run inside its session"
    transforms = state.column_transforms

    def admit(command: dict, name: str) -> None:
        admit_command(command, state, plan.role_id, name)

    # The statement's parameters, bound or given in its provisa-params comment: each read is given
    # those it names, renumbered.
    params = run.params if run.params is not None else run.governed.comment_params
    gov = run.governed.gov_ctx
    landed_types: dict[str, dict[str, str]] = {}

    def table_types(ref: str) -> Mapping[str, str] | None:
        """A stage's table's columns' types: a landed stage's as landed, a registered table's as
        the model declares them."""
        if ref in landed_types:
            return landed_types[ref]
        table_id = gov.table_map.get(ref)
        return None if table_id is None else dict(gov.all_columns.get(table_id, []))

    async def read(tree: Any) -> QueryResult:
        # REQ-913: each read is a tree of the staged statement, folded on a copy (the staged
        # statement is kept for its next execution): its column transforms, then its embed()
        # calls, whose select-list positions are then the folded ones (REQ-2131, REQ-2002).
        folded = columns_fold.fold_tree(tree.copy(), transforms, admit)
        memo: dict[str, Any] = {"columns": folded} if folded.calls else {}
        read_tree = folded.tree
        if embed_fn.called(read_tree):
            embedded = await embed_fn.fold_tree(
                read_tree, await vector_registry(state), embedding_provider
            )
            memo["embed"] = embedded
        given = None
        if params:
            read_tree, given = own_params(read_tree, params)
        governed = _step(
            run.governed, read_tree, parsed=read_tree.copy(), comment_params=None, memo=memo
        )
        part = await route_governed(
            governed, params=given or None, as_of=run.as_of, approval_asked=plan.approval_asked
        )
        part.audit = None  # the statement's one record is its own
        part.sources_read = plan.sources_read
        return await _step_rows(plan, part, state)

    landed: list[str] = []
    try:
        for stage in run.staged.stages:
            body = stage.body_tree
            if stage.key_read_tree is not None:
                keys = (await read(stage.key_read_tree)).rows
                body = stage.restricted([row[0] for row in keys])
            # Typed as the model declares its columns, so an empty stage lands an empty table.
            declared = stage_columns(body, table_types, transforms)
            enriched = await read(body)
            assert [n for n, _ in declared] == list(enriched.column_names), (
                f"stage {stage.cte!r} gave {enriched.column_names}, where it declares {declared}"
            )
            columns = [(name, landed_type(name, kind)) for name, kind in declared]
            landed.append(stage.table)
            await reland(state, session, stage.table, columns, list(enriched.rows))
            landed_types[stage.table] = dict(declared)
        return await read(run.staged.outer_tree)
    finally:
        store = state.federation_engine.engine.materialize_store()
        for table in landed:
            await drop_temp_table(store, schema_of(session), table)
            del session.tables[table]
            session.generation += 1


@dataclass(frozen=True)
class _CompiledWrite:  # REQ-2100, REQ-039, REQ-913
    """What a write's plan reads of the governed statement on the compiled path (a GraphQL
    mutation, a Cypher write), as :class:`_Governed` holds it on the raw-SQL path: its text, its
    tree (the governed statement itself, of which ``governed_semantic`` is the text), the
    statement before governance (``parsed``), the role, the tables it reads and the role's
    governance and compilation contexts."""

    governed_semantic: str
    tree: Any
    parsed: Any
    role_id: str
    table_ids: tuple[int, ...]
    gov_ctx: Any
    ctx: Any


async def _code_write_plan(
    governed: "_Governed | _CompiledWrite",
    table_id: int,
    *,
    tree: Any,
    params: list | None,
    audit: Any,
    state: Any,
    read: Callable[[Any], Coroutine[Any, Any, "_Plan"]],
    approval_asked: bool,
) -> "_Plan":
    """REQ-2100: the plan of a governed write ``tree`` to the code table ``table_id``: its command
    bound, the read it needs planned by ``read`` -- an ordinary read routed by the usual gates,
    through the same pipeline as the write."""
    from provisa.codesource import writes
    from provisa.transpiler.router import Route

    write = await writes.plan(state, table_id, tree, params)
    read_plan = None
    if write.read is not None:
        read_plan = await read(write.read)
        read_plan.audit = None  # the statement's one record is the write's
    return _Plan(
        route=Route.DIRECT,
        approval_asked=approval_asked,
        sql=governed.governed_semantic,
        governed_tree=governed.tree,
        source_id=write.table["source_id"],
        dialect="postgres",
        exec_params=params,
        audit=audit,
        stamp=_mint_stamp(),  # governed-provenance: minted at the top of the pipeline
        route_reason="a write to a code table, carried out by its source's bound command",
        role_id=governed.role_id,
        table_ids=governed.table_ids,
        read_table_ids=_read_by(governed.table_ids, governed.tree, governed.gov_ctx),
        sources=frozenset({write.table["source_id"], *(read_plan.sources if read_plan else ())}),
        writes_tables=True,
        ctx=governed.ctx,
        written_table_id=table_id,
        code_write=(write, read_plan),
    )


async def _run_code_write(plan: "_Plan", state: Any) -> QueryResult:  # REQ-2100
    """Read what the write needs, then call the table's command with it: the affected count."""
    from provisa.codesource import writes

    write, read = plan.code_write
    rows = (await _step_rows(plan, read, state)).rows if read else None
    count = await writes.run(state, write, rows, plan.sources_read)
    return QueryResult(rows=[], column_names=[], rowcount=count)


def _returning_reads(tree: Any, gov_ctx: Any) -> set[int]:  # REQ-1366
    """The registered tables the RETURNING read of the wrapped write ``tree`` reads
    (``WITH .., <w> AS (<write> RETURNING ..) SELECT <list> FROM <w>``): those its own parts read
    and those of every CTE of the statement they read, in turn. The write's own CTE gives the
    target's rows and nothing else: what the write reads is not the list's. Nor is what stage 2's
    key-set CTE reads: the key read reads it, and gives the list its rows (keyed_writes.answer)."""
    import sqlglot.expressions as exp

    from provisa.compiler.cte_utils import ctes_read
    from provisa.compiler.stage2 import read_table_ids
    from provisa.compiler.write_admission import the_write
    from provisa.core.domain_policy import KEY_MARK

    returned = tree.copy()
    write = the_write(returned)
    assert write is not None and write is not returned, "a wrapped write stands in a CTE"
    write.replace(exp.select(exp.Literal.number(1)))
    with_ = returned.args.get("with_")
    for cte in with_.expressions if with_ is not None else []:
        if cte.alias == f"{KEY_MARK}k":
            cte.this.replace(exp.select(exp.Literal.number(1)))
    parts = [part for part in returned.iter_expressions() if part is not with_]
    reached = [ctes_read(part, with_) for part in parts] if with_ is not None else []
    # Each WITH of CTEs read leads a statement of its own, so a CTE reading one before it reads
    # that CTE, never a table of its name.
    led = [exp.Select(expressions=[exp.Literal.number(1)], with_=w) for w in reached if w]
    return {table for part in [*parts, *led] for table in read_table_ids(part, gov_ctx)}


def _other_sources(sources: list[str], named: set[str]) -> str:  # REQ-039
    """What a refusal says a write reads of ``sources`` besides its target's: those the tables its
    statement names are of (``named``), and that a row rule reads another, never which -- what a
    rule reads is the administrator's, not the caller's to be told."""
    said = [source for source in sources if source in named]
    told = ["source(s) " + ", ".join(said)] if said else []
    if len(said) < len(sources):
        told.append("another source through a row rule")
    return " and ".join(told)


async def _keyed_write_plan(
    governed: "_Governed | _CompiledWrite",
    table_id: int,
    *,
    params: list | None,
    audit: Any,
    state: Any,
    read: Callable[[Any, list | None], Coroutine[Any, Any, "_Plan"]],
    route_write: Callable[[Any, list | None], Coroutine[Any, Any, "_Plan"]],
    ctx: Any,
    approval_asked: bool,
) -> "_Plan | None":
    """REQ-039, REQ-1366: the plan of a governed write in two steps (pgwire/keyed_writes.py): its
    key read planned by ``read`` -- the key-read path a code table's write takes -- then each write
    by key routed by ``route_write`` (the statement, its bound values) at the terminal. Taken by a
    write led by WITH to a table whose source cannot run one (``with_write``,
    executor/writable.py), and by an UPDATE or DELETE whose statement or row rules read a table of
    another source than its target's: its keys are read as a governed, federated read, and the
    write by key, on the target, keeps only the terms of its WHERE the target's source can read.
    Any other write that reads another source is refused by name: it is never sent whole to one
    source. None when the write needs neither."""
    import sqlglot.expressions as exp

    from provisa.codesource.columns_stage import own_params
    from provisa.compiler.stage2 import read_table_ids, table_sources
    from provisa.compiler.write_admission import the_write
    from provisa.pgwire.keyed_writes import (
        kept_where,
        leads_with_a_write,
        refuse_session_user,
        split,
    )
    from provisa.transpiler.router import Route

    held = table_sources(ctx)
    target_source = held[table_id]
    gov_ctx = governed.gov_ctx
    # The tables the governed statement itself reads, its rules' included: a write cut out of a
    # two-step one keeps the statement's table ids, not the tables the step reads.
    elsewhere = sorted({held[t] for t in read_table_ids(governed.tree, gov_ctx)} - {target_source})
    tree = governed.tree.copy()  # REQ-913: the governed statement, a copy of its own
    refused = "with_write" in gov_ctx.write_refused_forms.get(table_id, frozenset())
    if not elsewhere and not (refused and leads_with_a_write(tree)):
        return None
    key = None
    if elsewhere:
        write = the_write(tree)  # pyright: ignore[reportArgumentType]  # sqlglot stub types Expr apart from Expression
        name = write.this.name if write is not None else "?"
        named = {held[t] for t in governed.table_ids}
        if not isinstance(write, (exp.Update, exp.Delete)):
            raise PermissionError(
                f"[V006] a write to {name!r} reads {_other_sources(elsewhere, named)} besides "
                f"its own ({target_source}); only an UPDATE or a DELETE is carried across "
                "sources, by its keys"
            )
        if write is not tree:
            # The write's RETURNING list, read over the rows it returns (stage2._read_returned):
            # the write by key returns its target's columns, and no step reads a list that reads
            # another source, so it is refused rather than answered with those. The list reads
            # the tables of each CTE it reads, in turn, as well as its own: the write's CTE
            # aside, whose rows are the target's.
            beyond = sorted({held[t] for t in _returning_reads(tree, gov_ctx)} - {target_source})
            if beyond:
                raise PermissionError(
                    f"[V006] the RETURNING of a write to {name!r} reads "
                    f"{_other_sources(beyond, named)} besides its own ({target_source}); a write "
                    "carried across sources by its keys returns only its target's columns"
                )
        key = list(
            gov_ctx.pk_columns.get(table_id)
            or (gov_ctx.kept[table_id][1] if table_id in gov_ctx.kept else [])
        )
        if not key:
            raise PermissionError(
                f"[V006] {name!r} has no registered primary key: a write that reads "
                f"{_other_sources(elsewhere, named)} besides its own ({target_source}) is carried "
                "by its keys"
            )
    two = split(tree, key, dict(gov_ctx.all_columns[table_id]))
    refuse_session_user(
        two,
        governed.parsed,
        across=bool(elsewhere),
        own_user=state.source_dialects.get(target_source) == "duckdb",
    )
    if elsewhere:
        # The terms reading another source were applied by the key read; the target cannot read
        # those tables, so the write by key does not carry them, and holds instead each target
        # column they read to the value the key read judged (compare-and-set).
        kept_where(
            two,
            lambda term: {held[t] for t in read_table_ids(term, gov_ctx)} <= {target_source},
            {name for name, _type in gov_ctx.all_columns[table_id]},
        )
    read_plan = None
    if two.read is not None:
        # The statement's parameters the read names: another may stand in the RETURNING alone.
        key_read, given = (two.read, None) if params is None else own_params(two.read, params)
        read_plan = await read(key_read, given)
        read_plan.audit = None  # the statement's one record is the write's
    return _Plan(
        route=Route.DIRECT,
        approval_asked=approval_asked,
        sql=governed.governed_semantic,
        governed_tree=governed.tree,
        source_id=target_source,
        dialect=state.source_dialects.get(target_source) or "postgres",
        exec_params=params,
        audit=audit,
        stamp=_mint_stamp(),  # governed-provenance: minted at the top of the pipeline
        route_reason=(
            f"a write reading source(s) {', '.join(elsewhere)} besides its own: its keys read "
            "first, as a federated read, then written by key"
            if elsewhere
            else "a write led by WITH, which its source cannot run: its keys read first, then "
            "written by key"
        ),
        role_id=governed.role_id,
        table_ids=governed.table_ids,
        read_table_ids=_read_by(governed.table_ids, governed.tree, gov_ctx),
        sources=frozenset({target_source, *(read_plan.sources if read_plan else ())}),
        writes_tables=True,
        ctx=ctx,
        written_table_id=table_id,
        keyed_write=(two, read_plan, route_write),
    )


async def _run_keyed_write(plan: "_Plan", state: Any) -> QueryResult:  # REQ-039
    """Read the keys and new values, then write by key through the target's write route: the
    affected count, and the served, masked columns of the rows written when the write returns
    them. The writes and the statement's query over the rows they return are one transaction on
    the target's source (:func:`_write_together`): a query that fails leaves nothing written."""
    from provisa.codesource.columns_stage import own_params
    from provisa.pgwire.keyed_writes import answer, check_values, writes

    two, read, route_write = plan.keyed_write
    check_values(two, plan.exec_params)  # refused before anything is written
    rows = (await _step_rows(plan, read, state)).rows if read else None
    routed: list[_Plan] = []
    for statement, values in writes(two, rows, plan.exec_params):
        # A write by key binds the values it was given, the statement's own it names among them;
        # a write needing no key read is the statement's own, binding those of the statement's it
        # names (the query over the rows it returns binds its own).
        given: list | None = values
        if two.read is None:
            given = plan.exec_params
            if given is not None:
                statement, given = own_params(statement, given)
        routed.append(await route_write(statement, given))

    def answered(results: list[QueryResult]) -> QueryResult:
        returned = [row for result in results for row in result.rows]
        # The writes' count, as pgwire's command tag reads it (server._write_tag).
        written = sum(len(r.rows) if r.rowcount is None else r.rowcount for r in results)
        # The statement's answer over the rows written: its own query over them, where it reads
        # them in one (keyed_writes.answer, REQ-039).
        names, over = answer(two, returned, plan.exec_params, rows)
        return QueryResult(rows=over, column_names=names, rowcount=written)

    # One write whose rows are the answer is whole as its source runs it.
    alone = len(routed) <= 1 and two.over is None
    if not alone and routed and await _on_one_driver(routed, state):
        return await _write_together(routed, answered, state)
    return answered([await _run_plan_terminal(write, state) for write in routed])


async def _on_one_driver(writes: "list[_Plan]", state: Any) -> bool:  # REQ-039
    """Whether each of ``writes``, the writes by key of one statement, is one statement run on its
    source's own driver, whose pool is opened here where the first write opens it. One the engine
    or the org's model store writes, or that is itself carried out in steps, is not."""
    from provisa.api.data.pgwire_write import ensure_write_pool
    from provisa.transpiler.router import Route

    for write in writes:
        steps = (write.kept, write.two_step, write.staged, write.code_write, write.keyed_write)
        if (
            write.route != Route.DIRECT
            or write.source_id in (None, "provisa-admin")
            or write.generated_key is not None
            or any(step is not None for step in steps)
        ):
            return False
    source_id = writes[0].source_id
    assert source_id is not None  # a DIRECT plan names its source
    assert all(write.source_id == source_id for write in writes), "the writes of one target"
    await ensure_write_pool(state, source_id, writes[0].sources_read)
    return state.source_pools.has(source_id)


async def _write_together(  # REQ-039
    writes: "list[_Plan]", then: Callable[[list[QueryResult]], QueryResult], state: Any
) -> QueryResult:
    """``writes`` run on their source's driver as :func:`_run_plan_terminal` runs each, and
    ``then`` on their results, in one transaction where the driver opens one: whatever fails of
    them leaves nothing written."""
    statements = []
    for write in writes:
        write.refuse_moved()
        write.read_live()
        statements.append(write.bound_statement(state.source_pools))
    handed_failure.raise_for_read()  # REQ-2404
    first = writes[0]
    return await state.federation_engine.write_native(
        first.handles(state), first.source_id, statements, then, first.span_attrs
    )


async def _merge_types(read: "_Plan", names: list[str]) -> list[Any]:  # REQ-2001
    """The type of each column a MERGE's USING read answers, as the model types it (the read's
    result shape): the type the rows read are bound as on the target. A column whose type cannot
    be derived is refused by name."""
    from provisa.compiler.result_shape import Underived, _registered_type

    shape = None if read.result_shape is None else await read.result_shape()
    if shape is None or len(shape) != len(names):
        raise ValueError(
            "a MERGE whose USING query reads another source binds the rows it reads as typed "
            "values, and the types of the USING query's columns cannot be derived; CAST each of "
            "its columns to a type"
        )
    types = []
    for name, declared in zip(names, shape, strict=True):
        typed = None if isinstance(declared[1], Underived) else _registered_type(declared[1])
        if typed is None:
            raise ValueError(
                f"a MERGE whose USING query reads another source binds the rows it reads as "
                f"typed values, and the type of its column {name!r} cannot be derived; CAST it "
                "to a type in the USING query"
            )
        types.append(typed)
    return types


#: The names the MERGE written in two steps gives what it adds: the target read again beside the
#: rows read, each target row's own row id there, and the marker of a row that was read.
_MERGE_TARGET = "provisa_target"
_MERGE_ROW = "provisa_row"
_MERGE_READ = "provisa_read"


def _by_source(merge: Any) -> Any:
    """The MERGE's WHEN NOT MATCHED BY SOURCE clause, or None. Only one, and only a DELETE: it is
    carried as a WHEN MATCHED over the target rows no row of the USING matches
    (:func:`_carry_by_source`), which an UPDATE of such a row, or several such clauses in order,
    cannot be; those are refused by name."""
    import sqlglot.expressions as exp

    whens = merge.args.get("whens")
    clauses = [w for w in (whens.expressions if whens is not None else []) if w.args.get("source")]
    if not clauses:
        return None
    if len(clauses) > 1:
        raise ValueError(
            "a MERGE may hold one WHEN NOT MATCHED BY SOURCE clause, a DELETE; it holds "
            f"{len(clauses)}"
        )
    (clause,) = clauses
    then = clause.args["then"]
    if not (isinstance(then, exp.Var) and then.name.upper() == "DELETE"):
        raise ValueError("a MERGE may hold WHEN NOT MATCHED BY SOURCE THEN DELETE, not THEN UPDATE")
    return clause


def _ident(name: str) -> Any:
    """``name`` as a quoted identifier."""
    import sqlglot.expressions as exp

    return exp.to_identifier(name, quoted=True)


def _aliased(relation: Any, alias: str, columns: list[str] | None = None) -> Any:
    """``relation`` under the quoted ``alias``, naming ``columns`` (quoted) when given."""
    import sqlglot.expressions as exp

    relation.set(
        "alias",
        exp.TableAlias(
            this=_ident(alias), columns=[_ident(c) for c in columns] if columns else None
        ),
    )
    return relation


def _marker(alias: str) -> Any:
    """The marker column of a row that was read, under the USING's ``alias``."""
    import sqlglot.expressions as exp

    return exp.Column(this=_ident(_MERGE_READ), table=_ident(alias))


def _carry_by_source(statement: Any, marked: Any = None) -> Any:
    """``statement``, a MERGE holding WHEN NOT MATCHED BY SOURCE [AND c] THEN DELETE, as one
    MERGE PostgreSQL runs whatever its version (before 17 it has no such clause), in place.

    Its USING is read FULL JOINed to the target on the MERGE's ON, each joined row carrying its
    target row's id (``ctid``) and whether a USING row is in it; the MERGE matches by that id, so
    a target row no USING row matches is matched with no USING row, and the clause becomes WHEN
    MATCHED AND no USING row [AND c] THEN DELETE. Its count is the MERGE's, the rows deleted
    included. ``marked`` is the USING relation (a tree) already carrying the marker column under
    the USING's alias (the rows a MERGE written in two steps read); else the USING is wrapped to
    carry it."""
    import sqlglot.expressions as exp

    from provisa.compiler.cte_utils import folded
    from provisa.compiler.sql_rewrite import RULE_FREE

    using = statement.args["using"]
    alias = using.alias_or_name
    if marked is None:
        wrapped = exp.select(
            exp.Star(), exp.alias_(exp.true(), _ident(_MERGE_READ)), copy=False
        ).from_(using.copy(), copy=False)
        marked = _aliased(exp.Subquery(this=wrapped), alias)

    target = statement.this
    # Its table's name, where it has an alias, is the USING's when the USING goes by it
    # (stage2._WriteReads.names_target reads it so).
    own = {folded(target.alias_or_name)}
    if folded(target.name) != folded(alias):
        own.add(folded(target.name))
    bare = target.copy()
    # REQ-039: the write's own target, read again for its row ids alone: admission governs it.
    bare.meta[RULE_FREE] = True
    bare.set("alias", None)
    # REQ-039: the target itself, beside its rows read, for its row ids and the ON's columns
    # alone: what the MERGE reads of its target, which its admission and stage2._govern_merge
    # ruled on. The lowering's check is told so; every other table it finds bare is refused.
    bare.meta[RULE_FREE] = True
    on = statement.args["on"].copy()
    for column in on.find_all(exp.Column):
        named = folded(column.table)
        schema = column.args.get("db")
        if schema is not None:
            # Named with its schema, it is the target's where the schema is too.
            targets = (folded(schema.name), named) == (folded(target.db), folded(target.name))
        else:
            targets = named in own
        if targets:
            column.set("table", _ident(_MERGE_TARGET))
            column.set("db", None)  # an unaliased target is named schema-qualified
            column.set("catalog", None)
    joined = exp.Select(
        expressions=[
            exp.Column(this=exp.Star(), table=_ident(alias)),
            exp.alias_(
                exp.Column(this=exp.to_identifier("ctid"), table=_ident(_MERGE_TARGET)),
                _ident(_MERGE_ROW),
            ),
        ],
        from_=exp.From(this=marked),
        joins=[exp.Join(this=_aliased(bare, _MERGE_TARGET), side="FULL", on=on)],
    )
    statement.set(
        "on",
        exp.EQ(
            this=exp.Column(this=exp.to_identifier("ctid"), table=_ident(target.alias_or_name)),
            expression=exp.Column(this=_ident(_MERGE_ROW), table=_ident(alias)),
        ),
    )
    for when in statement.args["whens"].expressions:
        condition = when.args.get("condition")
        if when.args.get("source"):
            when.set("source", False)
            when.set("matched", True)
            gone = exp.Is(this=_marker(alias), expression=exp.Null())
            when.set("condition", exp.and_(gone, condition) if condition else gone)
        elif when.args.get("matched"):
            read = exp.Is(this=_marker(alias), expression=exp.Null(), negate=True)
            when.set("condition", exp.and_(read, condition) if condition else read)
    statement.set("using", _aliased(exp.Subquery(this=joined), alias))
    return statement


def _carried_merge(governed: "_Governed", written_table_id: int | None, state: Any) -> "_Governed":
    """``governed`` with its MERGE's WHEN NOT MATCHED BY SOURCE THEN DELETE carried inside the
    one statement (:func:`_carry_by_source`) when its target is a PostgreSQL table; any other
    statement as it is. The clause is refused by name where it cannot be carried."""
    import dataclasses

    import sqlglot.expressions as exp

    statement = governed.tree
    if not isinstance(statement, exp.Merge) or _by_source(statement) is None:
        return governed
    sources = {m.table_id: m.source_id for m in governed.ctx.tables.values()}
    if state.source_dialects.get(sources.get(written_table_id)) != "postgres":
        return governed
    carried = _carry_by_source(statement.copy())  # REQ-913: the governed tree, a copy of its own
    return dataclasses.replace(
        governed, governed_semantic=carried.sql(dialect="postgres"), tree=carried
    )


def _bound(number: int) -> Any:
    """The bind parameter ``$number``."""
    import sqlglot.expressions as exp

    return exp.Parameter(this=exp.Literal.number(number))


def _merged_rows(
    two: _TwoStepWrite, names: list[str], types: list[Any], rows: list[tuple]
) -> tuple[Any, list]:
    """The MERGE of ``two`` over ``rows``, the rows its USING read answered, and the values it
    binds: its USING those rows, bound, under the USING's alias and the read's column names. A
    WHEN NOT MATCHED BY SOURCE THEN DELETE is carried in the same statement
    (:func:`_carry_by_source`), the rows read marked as read."""
    import sqlglot.expressions as exp

    width = len(names)
    statement, own = two.write()
    if len(own) + len(rows) * width > _MERGE_VALUES_CAP:
        raise ValueError(
            f"a MERGE whose USING query reads another source writes the rows it reads in one "
            f"statement, which binds at most {_MERGE_VALUES_CAP} values; its USING query read "
            f"{len(rows)} rows of {width} columns"
        )
    by_source = _by_source(statement)
    alias = statement.args["using"].alias_or_name
    marked = [*names, _MERGE_READ] if by_source is not None else names
    if rows:
        tuples = []
        for i in range(len(rows)):
            cells: list[Any] = [
                exp.cast(_bound(len(own) + i * width + j + 1), types[j]) for j in range(width)
            ]
            if by_source is not None:
                cells.append(exp.true())
            tuples.append(exp.Tuple(expressions=cells))
        source = _aliased(exp.Values(expressions=tuples), alias, marked)
    else:
        nulls = [exp.alias_(exp.cast(exp.null(), types[j]), _ident(n)) for j, n in enumerate(names)]
        if by_source is not None:
            nulls.append(exp.alias_(exp.true(), _ident(_MERGE_READ)))
        empty = exp.Select(expressions=nulls).where(exp.false(), copy=False)
        source = _aliased(exp.Subquery(this=empty), alias)
    if by_source is not None:
        return _carry_by_source(statement, source), [*own, *(v for r in rows for v in r)]
    statement.set("using", source)
    return statement, [*own, *(v for r in rows for v in r)]


async def _run_two_step(plan: "_Plan", state: Any) -> QueryResult:  # REQ-2001
    """Read the statement's rows, then write them on the target's source: a MERGE as one MERGE
    over the rows read, an INSERT a batch of rows an INSERT ... VALUES under the statement's own
    target, columns and ON CONFLICT."""
    import sqlglot.expressions as exp

    two = plan.two_step
    answered = await _step_rows(plan, two.read, state)
    rows = answered.rows
    if two.merge:
        names = list(answered.column_names)
        statement, values = _merged_rows(two, names, await _merge_types(two.read, names), rows)
        write_governed = _step(two.governed, statement, comment_params=None, memo={})
        write = await route_governed(
            write_governed, params=values, approval_asked=plan.approval_asked
        )
        return await _run_plan_terminal(write, state)
    written = 0
    for start in range(0, len(rows), two.batch):
        chunk = rows[start : start + two.batch]
        width = len(chunk[0])
        statement, own = two.write()
        values = exp.Values(
            expressions=[
                exp.Tuple(expressions=[_bound(len(own) + i * width + j + 1) for j in range(width)])
                for i in range(len(chunk))
            ]
        )
        statement.set("expression", values)
        write_governed = _step(two.governed, statement, comment_params=None, memo={})
        write = await route_governed(
            write_governed,
            params=[*own, *(v for r in chunk for v in r)],
            approval_asked=plan.approval_asked,
        )
        result = await _run_plan_terminal(write, state)
        # The write's count, as pgwire's command tag reads it (server._write_tag).
        written += result.rowcount if result.rowcount is not None else len(result.rows)
    return QueryResult(rows=[], column_names=[], rowcount=written)


async def route_governed(
    governed: _Governed,
    *,
    params: list | None = None,
    as_of: str | None = None,
    deliver: Delivery | None = None,
    buffered: bool = False,
    explain: bool | None = None,
    serve_cached: bool = False,
    wire_formats: list[int] | None = None,
    route_hint: str | None = None,
    building: str | None = None,
    creates: Any = None,
    approval_asked: bool,
) -> _Plan:
    """Stage two of the one pipeline: bind the statement's parameter values, optimize, route and
    build the executable plan. Runs against live state, so it runs once per execution; it accepts
    only a statement ``govern_statement`` produced.

    ``route_hint`` (REQ-1203): the caller's route override, ``"engine"`` or ``"direct"`` — the
    operator's floor still binds. A view's build passes ``"engine"``: what it reads lands through
    the engine into the view's storage (REQ-1921/1922, ``mv.governed_build``).

    ``building``: the id of the view the statement is the build of, which answers none of it
    (``mv.view_reinject``).

    ``creates`` (REQ-1926): the table a CREATE TABLE ... AS SELECT makes of the statement's rows
    (``pgwire.table_from_query.Placed``), which its audit record names as written.

    ``serve_cached`` (REQ-1897, amended 2026-10-01): the caller's terminal serves a Route.CACHE
    plan (``cached_result`` / ``_execute_plan``). The response cache is then read HERE, before any
    lowering or routing, and an opted-in read that hits comes back as that plan. A caller that
    does not say so always gets a routed plan and its terminal reads the cache as before.
    ``wire_formats`` — pgwire's result format codes for this execution — also looks for the
    passthrough entry written for those codes. EXPLAIN, a sink delivery and a write are never
    answered from the cache."""
    import sqlglot.expressions as exp

    from provisa.api.app import state
    from provisa.audit.pipeline import begin_audit
    from provisa.transpiler.router import Route
    from provisa.federation.typed_transpile import direct_column_types, direct_engine_kind

    if not stamp_is_valid(governed.stamp):
        raise PermissionError(
            "ungoverned statement rejected: route_governed accepts only what govern_statement "
            "produced"
        )
    sql = governed.sql
    role_id = governed.role_id
    ctx = governed.ctx
    gov_ctx = governed.gov_ctx
    _parsed_input = governed.parsed
    _metric_semantic_sql = governed.metric_semantic_sql
    _table_ids = governed.table_ids
    _views_read = governed.views_read
    if explain is not None:
        # REQ-2426: a view's plan is its definition, expanded (a view nested in another's body
        # among those read): described only to a reader shown each definition.
        from provisa.api.view_definitions import refuse_withheld_explain

        refuse_withheld_explain(state, role_id, (*_table_ids, *_views_read))
    governed_semantic = governed.governed_semantic
    # REQ-1163: when each relation that keeps versions is read -- its reference's own time, else
    # the request's.
    _travel = governed.travel

    embedded_params = governed.comment_params
    if params is not None:
        if embedded_params:
            raise ValueError(
                "statement carries both a provisa-params comment and bound parameters — "
                "supply the parameter values one way"
            )
        embedded_params = list(params)
    embedded_params = governed.bound_values(embedded_params)
    # REQ-429/430: a similarity search's query value, the request's own, is made a vector of the
    # searched column's model here -- once per execution, before anything reads the values.
    from provisa.vector import similarity as _similarity

    if embedded_params and _similarity.mentions(governed_semantic):  # REQ-913: walk-test
        embedded_params = await _similarity.bind_tree_query_vectors(
            governed.tree, embedded_params, await vector_registry(state)
        )

    # REQ-074/REQ-1386: open the audit record for this execution of the governed statement. The
    # terminal finalizes it with the real status and duration.
    # REQ-2403: the tables it reads and what was enforced on it are the governed statement's, kept
    # in its memo as the compiled path keeps them (_govern_and_route_compiled).
    _audit = begin_audit(
        sql, role_id, _parsed_input, gov_ctx, state.model_stamp, kept=governed.memo
    )
    if creates is not None and _audit is not None:
        _enforced = _audit.enforced() if callable(_audit.enforced) else _audit.enforced
        _audit.enforced = {**_enforced, "write": creates.written(governed.tree.named_selects)}

    # REQ-863 pipeline order: governance → post-governance optimization → routing.
    # Lower the ONE accepted reference model — the semantic domain.table the catalog
    # advertises — to catalog-physical for the engine: lowered_to_catalog_physical, the same
    # lowering the GQL/Cypher path uses (_govern_and_route_compiled). It normalizes the refs
    # first: an UNQUOTED semantic ref like `pet_store.inquiries` is invisible to the literal-match
    # rename, so it is parsed, qualified and quoted before it is lowered.
    from provisa.compiler.sql_rewrite import lowered_to_catalog_physical

    # REQ-031: an UPDATE/DELETE/INSERT/MERGE always routes DIRECT — the engine terminal takes no
    # writes. decide_route only applies that rule when told; the raw-SQL surfaces (pgwire, /data/sql)
    # parse the statement themselves, so the type must be passed through explicitly.
    # REQ-039: a write wherever it stands in the statement, a data-modifying CTE included.
    from provisa.compiler.write_admission import written_table_id

    _is_mutation = _kept_is_write(governed.memo, _parsed_input)

    _written_table_id = written_table_id(_parsed_input, governed.gov_ctx) if _is_mutation else None
    from provisa.core.env_classes import REVERSIBLE

    if _is_mutation and state._active_runtime().mutation_handling == REVERSIBLE:
        # REQ-1942: kept in the environment's change log; the source is never written.
        from provisa.pgwire.kept_mutations import KeptMutation

        assert _written_table_id is not None
        return _Plan(
            route=Route.DIRECT,
            approval_asked=approval_asked,
            sql=governed_semantic,
            source_id="",
            dialect="postgres",
            exec_params=embedded_params,
            audit=_audit,
            stamp=_mint_stamp(),  # governed-provenance: minted at the top of the pipeline
            route_reason="kept in the environment's change log (Reversible)",
            role_id=role_id,
            table_ids=_table_ids,
            read_table_ids=_read_by(_table_ids, governed.tree, gov_ctx),
            kept=KeptMutation(
                # REQ-039: the write as admitted; the kept path reads its rows as a governed read.
                # REQ-913: as its tree, the governed statement's where none was admitted apart.
                statement=_kept_write(governed),
                table_id=_written_table_id,
                role_id=role_id,
                params=embedded_params,
                approval_rules=governed.approval_rules,
                session_vars=governed.session_vars,
            ),
        )
    _staged_read = governed.memo.get("staged")
    if explain is not None and (_is_mutation or _staged_read is not None):
        # REQ-1519: neither has one statement to describe, and EXPLAIN ANALYZE would perform a
        # write: refused before any of the plans that carry them out is built.
        raise ValueError("EXPLAIN is only supported for read statements")
    if _staged_read is not None:
        return _staged_plan(
            governed,
            _staged_read,
            params=params,
            as_of=as_of,
            audit=_audit,
            approval_asked=approval_asked,
        )
    if _is_mutation and isinstance(_parsed_input, (exp.Insert, exp.Merge)):
        _two = _two_step_write(governed, _written_table_id, state)
        if _two is not None:
            return await _two_step_plan(
                governed,
                _two,
                params=params,
                as_of=as_of,
                audit=_audit,
                state=state,
                approval_asked=approval_asked,
            )
    if _is_mutation and isinstance(_parsed_input, exp.Merge):
        # REQ-2001: a MERGE sent whole carries its WHEN NOT MATCHED BY SOURCE THEN DELETE inside
        # its one statement, as the second step of one written in two steps does.
        governed = _carried_merge(governed, _written_table_id, state)
        governed_semantic = governed.governed_semantic
    from provisa.codesource.writes import is_code_table

    # The values the statement's own ``$n`` bind, sent with it or given by its comment.
    _given = params if params is not None else (governed.comment_params or None)

    async def _read_keys(read_tree: Any, given: list | None = _given) -> _Plan:
        # The key read: the governed write's own WITH, FROM and WHERE, read as any read is -- as
        # its own text, so no cache comment on the write makes the keys it reads a cached answer.
        read_governed = _step(
            governed,
            read_tree.copy(),
            sql=read_tree.sql(dialect="postgres"),
            parsed=read_tree,
            comment_params=None,
            memo={},
        )
        return await route_governed(
            read_governed, params=given, as_of=as_of, approval_asked=approval_asked
        )

    if _is_mutation and is_code_table(state, _written_table_id):
        assert _written_table_id is not None

        return await _code_write_plan(
            governed,
            _written_table_id,
            tree=governed.tree.copy(),
            params=params,
            audit=_audit,
            state=state,
            read=_read_keys,
            approval_asked=approval_asked,
        )
    if _is_mutation:
        assert _written_table_id is not None

        async def _write_by_key(statement: Any, values: list | None) -> _Plan:
            # A write by key: the governed write's own target, grant and rules, routed as it is.
            write_governed = _step(governed, statement, comment_params=None, memo={})
            return await route_governed(
                write_governed, params=values, approval_asked=approval_asked
            )

        _keyed = await _keyed_write_plan(
            governed,
            _written_table_id,
            params=_given,
            audit=_audit,
            state=state,
            read=_read_keys,
            route_write=_write_by_key,
            ctx=governed.ctx,
            approval_asked=approval_asked,
        )
        if _keyed is not None:
            return _keyed
    # REQ-1897: a read whose result is rows — not a write, an EXPLAIN, or a sink delivery.
    _raw_cacheable = not _is_mutation and explain is None and deliver is None
    # REQ-544 (amended 2026-09-30): the response cache is per-request opt-in — a `-- @provisa
    # cache=true` / `cache_ttl=N` comment on the statement; without one no read and no write.
    from provisa.compiler.directives import cache_hint_for, sql_statement_directives

    _cache_hint = cache_hint_for("sql", sql)
    # REQ-030: the statement's own `-- @provisa route=...` comment, read from the text its cache
    # comment is read from; a caller's route_hint (a view's build asks for the engine) applies
    # in its place.
    if route_hint is None:
        route_hint = sql_statement_directives(sql).steward_hint
    # REQ-1910: resolved per EXECUTION, not only when the statement was governed — a prepared
    # statement is governed once and executed many times, across windows opening and closing.
    await resolve_trace_scope(state, role_id, hint=_cache_hint.debug_trace)

    # REQ-1897 (amended 2026-10-01): the cache before the route. Its key is the governed
    # statement, its bound values and the role, all known now.
    _cache_params = list(embedded_params or [])
    # REQ-1915: the row-level bounds, taken before the cache; the route decides whether they
    # apply (``_row_level_bounds``). A statement that binds a row-level table neither way is not
    # answered from the cache: a read of it that federates is refused, one that goes DIRECT is
    # read live. ``embedded_params`` are the values the governed statement's own placeholders
    # number.
    _row_level = _RowLevelBounds.of(
        functools.partial(
            _kept_pk_bounds, governed.memo, governed.tree, state, embedded_params or None
        )
    )
    _cache_missed: tuple[tuple[int, ...] | None, ...] = ()
    _embedded, _columns = governed.memo.get("embed"), governed.memo.get("columns")
    if serve_cached and _raw_cacheable and _row_level.unbound is None:
        from provisa.pgwire import request_prekey

        _result_shape = _kept_result_shape(
            governed.memo, governed.tree, gov_ctx.table_map, ctx, state
        )
        _kept_tables = _kept_by(_cache_hint, _table_ids, governed.tree, gov_ctx)
        _hit, _cache_missed = await _cached_before_routing(
            state,
            sql=governed_semantic,
            computed=_computed_of(_embedded, _columns),
            params=_cache_params,
            role_id=role_id,
            cache_hint=_cache_hint,
            wire_formats=wire_formats,
            travel=_travel,
            pre_keyed=_pre_key_recorder(
                request_prekey.take(),
                audit_text=sql,
                parsed=_parsed_input,
                gov_ctx=gov_ctx,
                memo=governed.memo,
                span_sql=governed_semantic,
                governed_sql=governed_semantic,
                params=embedded_params or None,
                table_ids=_table_ids,
                cache_table_ids=_kept_tables,
                cache_hint=_cache_hint,
                sources=_cached_sources(governed.memo, governed.tree, gov_ctx, ctx),
                semantic_sql=_metric_semantic_sql,
                travel=_travel,
                result_shape=_result_shape,
                ctx=ctx,
                session_read=governed.settings_read,
                shared=governed.shared,
                bounds=(gov_ctx.row_limit, gov_ctx.list_limit),
                embedded=_embedded,
                columns=_columns,
            ),
        )
        if _hit is not None:
            return _cached_plan(
                governed_sql=governed_semantic,
                params=embedded_params or None,
                role_id=role_id,
                table_ids=_table_ids,
                cache_table_ids=_kept_tables,
                cache_hint=_cache_hint,
                hit=_hit,
                audit=_audit,
                span_attrs=_kept_span_attrs(governed.memo, governed.tree, role_id, sql, _audit),
                sources=_cached_sources(governed.memo, governed.tree, gov_ctx, ctx),
                semantic_sql=_metric_semantic_sql,
                travel=_travel,
                result_shape=_result_shape,
                ctx=ctx,
                session_read=governed.settings_read,
                shared=governed.shared,
                bounds=(gov_ctx.row_limit, gov_ctx.list_limit),
                embedded=_embedded,
                columns=_columns,
                approval_asked=approval_asked,
            )

    if explain is not None:
        # REQ-1519: describing a statement and delivering its rows to a sink are different
        # terminals; an EXPLAIN has no result set to land, so the combination is refused rather
        # than silently resolved. A write is refused outright — EXPLAIN ANALYZE executes it.
        if deliver is not None or buffered:
            raise ValueError("EXPLAIN cannot be combined with result delivery")
        if _is_mutation:
            raise ValueError("EXPLAIN is only supported for read statements")
    if deliver is not None and not deliver.over_threshold and _is_mutation:
        # REQ-1194: a delivery lands a result set; a write answers a count and has none to land.
        # Refused by name rather than handed to the engine's CTAS terminal.
        raise ValueError("a write has no result set to deliver to the results store")

    # REQ-301: strip _nf_* WHERE conditions (native API params, e.g. _nf_petId) before routing,
    # same as the compiled path (_govern_and_route_compiled) — without this, an API table with a
    # required path param never resolves it, materialization skips, and the unmaterialized table
    # reaches the engine unchanged ("no such table").

    # REQ-1882: both stages are sqlglot-parse-based regex/AST rewrite work; off-load the combined
    # call (see _off_loop's own docstring).
    _physical = await _kept_lowering(
        governed.memo,
        # REQ-913: lowered on a copy of the governed tree.
        lambda: lowered_to_catalog_physical(governed.tree.copy(), ctx),
    )
    # REQ-913, REQ-1877: the kept lowering is never changed. Each stage below that changes the
    # tree it is handed is handed a copy the first time one would change it (``_physical is
    # _kept`` until then); a repeat no stage changes reads the kept tree, its kept text, and
    # copies nothing -- as the compiled path (_route_compiled) does.
    _kept = _physical
    # REQ-1986: the one step that binds the statement's parameters -- each read's calls, by
    # equality, IN, OR or a join on the parameter; every other condition on one refused.
    # REQ-2031: a table kept for good is read from its landed rows, a parameter filtering them.
    # It changes a statement that names a parameter column, in place.
    if _kept_binds(governed.memo):
        _physical = _physical.copy()
    _bound = await _bound_statement(
        _physical,
        embedded_params,
        state,
        ctx,
        # REQ-2099: a feed's source is read inside an expanded view body too.
        (*_table_ids, *_views_read),
        _key_reader(
            governed.table_ids,
            governed.gov_ctx,
            state,
            lambda key, ids: route_governed(
                _step(
                    governed,
                    key,
                    sql=key.sql(dialect="postgres"),
                    parsed=key.copy(),
                    comment_params=None,
                    memo={},
                    table_ids=ids,
                ),
                as_of=as_of,
                approval_asked=approval_asked,
            ),
        ),
        code_table_ids=_table_ids,
        kept_unbound=_physical is _kept and not _kept_binds(governed.memo),
    )
    _physical, _read_args = _bound.tree, _bound.reads
    exec_params = _bound.params if _bound.params != (embedded_params or []) else embedded_params
    _nf_args = _bound.nf_args or None

    # Taken before routing: what a lowering of a statement rows held hot were put into is kept
    # under (_hot_lowered).
    _hot = await _hot_rows(
        state,
        governed.memo,
        _table_ids,
        _views_read,
        governed_semantic,
        governed.tree,
        gov_ctx,
        ctx,
        is_mutation=_is_mutation,
        has_json_extract="->>" in governed_semantic,
        steward_hint=route_hint,
    )
    _hot_gen = (
        _hot.generation
        if _hot is not None and _physical is _kept and not (_read_args or _nf_args)
        else None
    )
    with _answered_from(_hot):
        (
            _qualified,
            decision,
            _optimized,
            _sources,
            _opts,
            _held_rows,
        ) = await _route_by_model(
            _physical,
            governed_semantic,
            gov_ctx,
            ctx,
            state,
            role_id,
            governed_tree=governed.tree,
            table_ids=_table_ids,
            views_read=_views_read,
            has_json_extract="->>" in governed_semantic,
            is_mutation=_is_mutation,
            nf_args=_nf_args,
            steward_hint=route_hint,
            read_args=_read_args,
            building=building,
            kept_shape=_kept_lowering_text(governed.memo) if _physical is _kept else None,
            memo=governed.memo,
        )
    _routed_out = _qualified
    # REQ-1910: the sources are known now — a window opened on one of them covers this request.
    await extend_trace_scope_to_sources(state, role_id, frozenset(_sources))

    exec_params = exec_params or None

    # REQ-135/REQ-1163: a query referencing a __derived__ view MUST route through the engine, where the
    # view is inline-expanded. A view's virtual source has no native driver/catalog, so extract_sources
    # cannot bind it and routing would otherwise pick DIRECT against a real source, handing the
    # un-expanded view ref to a native pool. Force ENGINE so the ENGINE branch expands it.
    from provisa.compiler import temp_tables

    if decision.route != Route.ENGINE and temp_tables.reads(_parsed_input):
        # REQ-615: a session's temporary table is held in the engine's store, so a statement
        # reading one is computed by the engine, whatever else it reads.
        from provisa.transpiler.router import RouteDecision

        decision = RouteDecision(
            route=Route.ENGINE,
            source_id=None,
            dialect=None,
            reason="query reads a temporary table of its session",
        )
    # A view kept through governance still names its view, which no source's driver knows: it
    # goes to the engine, where its rows are put in (see _govern_and_route_compiled).
    _view_map = getattr(state, "view_sql_map", None)
    if _view_map and decision.route != Route.ENGINE:
        if _kept_refs_view(governed.memo, governed.tree, _view_map, gov_ctx):
            from provisa.transpiler.router import RouteDecision

            decision = RouteDecision(
                route=Route.ENGINE, source_id=None, dialect=None, reason="query references a view"
            )

    # REQ-2109: a table updated in place, read under as_of or as_recorded, is read from its
    # version log, kept in the engine's store: the engine computes the statement.
    if decision.route != Route.ENGINE:
        from provisa.mv.bitemporal_capture import reads_a_log

        if reads_a_log(_table_ids, state, _travel):
            from provisa.transpiler.router import RouteDecision

            decision = RouteDecision(
                route=Route.ENGINE,
                source_id=None,
                dialect=None,
                reason="query reads a table's version log",
            )

    from provisa.executor.redirect import split_delivery

    _materialize, auto_deliver = split_delivery(
        deliver, role=role_id, buffered=buffered, is_write=_is_mutation
    )
    # REQ-1194/REQ-1195: a delivery request materializes the result via the federation engine's
    # CTAS-to-object-store terminal, so the plan MUST carry engine-physical SQL regardless of the
    # route the rows would otherwise take. Force ENGINE so the physical_sql branch below runs.
    if _materialize is not None and decision.route != Route.ENGINE:
        from provisa.transpiler.router import RouteDecision

        decision = RouteDecision(
            route=Route.ENGINE, source_id=None, dialect=None, reason="result delivery requested"
        )

    # REQ-1224 (Defect 4): a buffered transport (JSON:API, GraphQL, Bolt) rides the AUTOMATIC
    # threshold — the terminal inlines below the config row limit, lands an engine-native CTAS above
    # it. That CTAS needs engine-physical SQL, so force ENGINE (same as an explicit deliver). None
    # when redirect is disabled in system config, leaving inline behaviour unchanged (opt-in). A
    # threshold the request names rides the same terminal (REQ-137).
    # REQ-1224 (amended 2026-10-01): the threshold does not choose the route. A read the router
    # sends to one source's own driver stays there and is bounded by a threshold+1 probe at the
    # terminal; the engine-physical form is derived only if the result does not fit.
    _probe_direct = (
        auto_deliver is not None
        and not _is_mutation
        and _direct_terminal_serves(decision, state)
        and _kept_probe_bounds(governed.memo, governed.tree)
    )
    if auto_deliver is not None and decision.route != Route.ENGINE and not _probe_direct:
        from provisa.transpiler.router import RouteDecision

        decision = RouteDecision(
            route=Route.ENGINE,
            source_id=None,
            dialect=None,
            reason="buffered-transport auto-delivery",
        )

    # REQ-1159: a localized statement carries an inline local relation as a VALUES list, which rides
    # along on whichever route the router picks — DIRECT inlines the VALUES into the single source's
    # SQL (the source executes it), and a genuinely cross-source statement is detected and routed to
    # the engine by decide_route as usual. So the localizer does NOT force a route; it lets routing
    # decide, which keeps a single-source composed query on the source instead of the org store.
    #
    # (Removed 2026-09-26, REQ-1864 reversal:) a single-source neo4j pattern (e.g.
    # Customer-[:PLACED]->Order-[:CONTAINS]->Product, all-neo4j) previously reverse-compiled the
    # governed SQL back to Cypher (best_effort_cypher_for_sql) and forced Route.DIRECT so Neo4j
    # itself could resolve the join. Reverted: direct Cypher execution requires a general method to
    # resolve arbitrary SQL join patterns (cardinality, relationship direction, multi-hop shape)
    # back into a correct Cypher MATCH — the reverse compiler got this wrong for a reshaped junction
    # table (bench_contains_edge's nested items array), producing a Cypher query with a
    # non-existent property reference. Row-level materialization (REQ-1865) is the sanctioned,
    # narrower mechanism for neo4j read performance: it caches individual rows by a trusted,
    # declared PK, never reconstructs a join. A single-source neo4j query now always falls through
    # to Route.ENGINE (materialize-then-join), unconditionally.
    async def _engine_physical(_tree: Any) -> Any:
        """The routed catalog-physical statement ``_tree``, changed in place, as the engine's
        physical tree (see :func:`_kept_physical`, which keeps it and its render with the governed
        statement)."""
        from provisa.api.region_ops_views import table_catalogs as region_table_catalogs
        from provisa.federation.query_residency import other_region_read_catalogs

        _known_cats_pgwire = (
            set(getattr(state, "source_catalogs", {}).values())
            | {
                "iceberg",
                "otel",
                "results",
                "mat_store",  # REQ-1163: the materialization store an expanded bitemporal view reconstructs over
            }
            # REQ-1921/1922: another region's stores, where a view naming it is read in place
            | other_region_read_catalogs(state)
            # REQ-1922: this region's ops views over its own record and state
            | set(region_table_catalogs().values())
        )
        from provisa.api.data.materialization import _lookup_gql_remote_table as _lookup_gql
        from provisa.api.data.materialization import read_apis_by_stored_names
        import sqlglot.expressions as _exp

        _name_kept_copies_by_schema(_tree, _known_cats_pgwire, state.federation_engine)
        try:
            for _tbl in _tree.find_all(_exp.Table):
                if _tbl.catalog and _tbl.catalog not in _known_cats_pgwire:
                    _, _gql_tbl = _lookup_gql(state, _tbl.name)
                    if _gql_tbl is not None and _gql_tbl.get("required_args"):
                        _req = [a["name"] for a in _gql_tbl["required_args"]]
                        raise ValueError(
                            f"Table {_tbl.name!r} requires filter(s) {_req} — "
                            "add a WHERE clause with the required parameter(s)"
                        )
                    raise ValueError(
                        f"Table {_tbl.name!r} references unknown catalog {_tbl.catalog!r} — "
                        "GQL remote fetch failed or source not loaded"
                    )
        except ValueError:
            raise
        # REQ-1880: carry a literal WHERE predicate onto a table whose connector pushes literal
        # predicates but not join/parameterized paths -- see propagate_literal_predicates.
        # REQ-913: every step below changes the one routed tree, written once by transpile.
        await propagate_literal_predicates(_tree, state)
        # REQ-1881: wrap ClickHouse LowCardinality(String)-family column references in
        # from_utf8(...) when this route lands on Trino AND the referenced table's own registered
        # source is clickhouse-typed. Trino's ClickHouse JDBC connector/driver reports these
        # columns as raw dictionary-encoded VARBINARY bytes with no type-mapping for the wrapper
        # at all (verified live: connector bytecode has zero "LowCardinality" references);
        # CAST(col AS varchar) does not work either ("Cannot cast varbinary to varchar" --
        # varbinary/varchar aren't cast-compatible in Trino), from_utf8() is the only verified
        # decode. Gated strictly on engine dialect + source type + column data_type (see
        # is_clickhouse_lowcardinality_string) -- never applied to any other engine or source
        # type, this is a Trino/ClickHouse-JDBC-driver-specific bug, not general behavior. Runs
        # unconditionally (no join required, unlike REQ-1880 above -- a bare SELECT on an affected
        # column needs the same wrap), on the same already-governed physical-ish SQL text, BEFORE
        # the catalog-fold/transpile below.
        if state.federation_engine.dialect == "trino":
            _referenced_phys_ch = {
                (_tbl.db.lower(), _tbl.name.lower())
                for _tbl in _tree.find_all(_exp.Table)
                if _tbl.db
            }
            if _referenced_phys_ch:
                from provisa.compiler.sql_rewrite import is_clickhouse_lowcardinality_string
                from provisa.federation.registry_view import (
                    registered_sources,
                    registered_tables,
                )

                _sources_by_id_ch = {s.id: s for s in await registered_sources(state)}
                _affected_lowcard_cols: dict[tuple[str, str], set[str]] = {}
                for _t in await registered_tables(state):
                    _phys = (_t.schema_name.lower(), _t.table_name.lower())
                    if _phys not in _referenced_phys_ch:
                        continue
                    _src = _sources_by_id_ch.get(_t.source_id)
                    if _src is None or _src.dialect != "clickhouse":
                        continue
                    for _col in _t.columns:
                        if is_clickhouse_lowcardinality_string(_col.data_type):
                            _affected_lowcard_cols.setdefault(_phys, set()).add(_col.name.lower())
                if _affected_lowcard_cols:
                    from provisa.compiler.sql_rewrite import wrap_lowcardinality_columns

                    wrap_lowcardinality_columns(_tree, _affected_lowcard_cols)
            await _read_document_paths(_tree, state)
        if state.federation_engine.dialect == "clickhouse":
            # REQ-2267: ClickHouse materialises governed inner subqueries without the outer WHERE's
            # _nf_* conditions.  Push them in so the sidecar receives them on its PostgreSQL COPY
            # and calls the function with the right arguments.
            from provisa.compiler.sql_rewrite import push_nf_into_subqueries

            push_nf_into_subqueries(_tree)
        # REQ-301: after the push above, whose conditions read a column as governance does.
        read_apis_by_stored_names(state, _tree)
        # REQ-1730: this ENGINE route's own catalog-qualification (unlike Route.DIRECT's own
        # `strip_catalog`, applied unconditionally a few lines below in the other branch) was never
        # engine-aware — every engine got a catalog.schema.table physical reference regardless of
        # whether its own SQL dialect can express one at all. Verified live: PostgreSQL genuinely
        # cannot (no cross-database queries, full stop), so `pg`'s own declared
        # `catalog_qualified=False` (FederationEngine's own doc has the reproduction) folds the
        # catalog into the schema name here instead of a bare `strip_catalog` — the catalog still
        # carries REAL per-source disambiguating information on this route (two sources sharing a
        # native schema_name would otherwise collide), unlike Route.DIRECT's single live-attached
        # source, where the catalog is genuinely redundant and a plain drop is safe.
        if not state.federation_engine.engine.catalog_qualified:
            from provisa.compiler.sql_rewrite import catalog_folded_into_schema

            catalog_folded_into_schema(_tree)
        # REQ-910: a write on this route (a source the engine writes through its connector) loses
        # the target alias the engine's write grammar does not take.
        from provisa.compiler.sql_rewrite import write_target_unaliased

        write_target_unaliased(_tree)
        # REQ-2236: SQL a client wrote. REQ-913: the physical statement as its tree.
        return state.federation_engine.physical_tree(_tree, generated=False)

    await _await_source_servers(decision, _sources, state)
    if decision.route == Route.ENGINE:
        from provisa.api.data.materialization import land_direct_reads, tables_landed_direct

        # REQ-2100: a code source's own statement the engine runs after all is landed for it,
        # in place.
        if _qualified is _kept and tables_landed_direct(state, _table_ids, _qualified):
            _qualified = _qualified.copy()
        _qualified, exec_params = await land_direct_reads(
            _qualified, exec_params, state, _table_ids
        )
        # REQ-135/REQ-1163: optimization — a view governance kept as its reference (its region's
        # copy, an as-of read of a bitemporal view, a materialized view the reader sees whole) is
        # answered here, BEFORE the unknown-catalog check and transpile (mv/view_read.py). Same
        # stage the compiled path runs (_route_compiled). _qualified is catalog-physical; a view
        # ref is source-less so it survives the rewrites unchanged and still matches its key.
        # A view the statement does not reference is answered by none of the view stages: they
        # change only a reference to a view (read_views_at, answered_views).
        if _view_map and _kept_refs_view(governed.memo, governed.tree, _view_map, gov_ctx):
            from provisa.compiler.sql_rewrite import refuse_brought_in
            from provisa.mv.view_read import answered_views, read_views_at

            if _qualified is _kept:
                _qualified = _qualified.copy()
            # REQ-1163: a bitemporal view reference that says its own time is read at it; the
            # rest at the request's.
            _qualified = read_views_at(_qualified, state, _travel)
            # REQ-913: expanded and lowered on the one tree. Lowered: its views are named under
            # the org's derived catalog (REQ-1266).
            _view_tree = answered_views(_qualified, _view_map, state, as_of=_travel.default)
            # View bodies are stored in semantic form; after expansion, lower any
            # newly-introduced semantic refs to catalog-physical (same pass the outer SQL
            # went through before routing).
            _qualified = lowered_to_catalog_physical(_view_tree, ctx)
            refuse_brought_in(_qualified, ctx)  # REQ-039: the tables the views' SQL reads
        # REQ-2109: a table updated in place is read from its version log under as_of.
        from provisa.mv.bitemporal_capture import read_logs
        from provisa.mv.time_travel import as_travel, read_snapshots

        # Both change a statement only for a request that reads other than current state.
        if as_travel(_travel).travels():
            if _qualified is _kept:
                _qualified = _qualified.copy()
            _qualified = read_logs(_qualified, state, ctx, _travel)
            # REQ-372: an Iceberg or Delta table read at a recorded time reads that snapshot.
            _qualified = read_snapshots(_qualified, ctx, _travel)

        # The routed statement written once: the key its physical tree is kept under, and the
        # stage EXPLAIN reports -- the kept lowering's kept text when no stage changed it. The
        # physical tree is derived from the tree itself; _engine_physical changes the tree it is
        # handed, so the kept lowering is handed as a copy (REQ-913).
        _unchanged = _qualified is _kept
        _stored = _stored_views_read(governed.memo, _qualified, state, kept=_unchanged)
        _routed_sql = (
            _kept_lowering_text(governed.memo) if _unchanged else _qualified.sql(dialect="postgres")
        )
        _routed = _qualified
        # Taken before the engine's form is made of it, in place.
        _shown = _as_shown(explain, governed.tree, _routed)
        physical_tree, physical_sql = await _kept_physical(
            governed.memo,
            _routed_sql,
            state,
            lambda: _engine_physical(_routed.copy() if _unchanged else _routed),
        )
        _stages = None
        if explain is not None:
            # REQ-1519: the ONE pipeline's own EXPLAIN — the engine describes the federated
            # statement it would have run, wrapped after transpile so nothing else changes.
            from provisa.executor.explain import wrap_explain

            _stages = ExplainStages(  # REQ-2222
                governed.memo["semantic_statement"], governed_semantic, _routed_sql, physical_sql
            )
            if _shown is not None:
                _stages = ExplainStages(
                    _stages.semantic,
                    _shown.governed.sql(dialect="postgres"),
                    _shown.routed.sql(dialect="postgres"),
                    state.federation_engine.render(await _engine_physical(_shown.routed)),
                )
            physical_sql = wrap_explain(
                physical_sql, state.federation_engine.dialect, analyze=explain
            )
        return _Plan(
            route=Route.ENGINE,
            approval_asked=approval_asked,
            stages=_stages,
            sql=governed_semantic,
            governed_tree=governed.tree,
            result_shape=_kept_result_shape(
                governed.memo, governed.tree, gov_ctx.table_map, ctx, state
            ),
            source_id=None,
            dialect=state.federation_engine.dialect,
            product=_engine_product(state),
            exec_params=exec_params,
            physical_sql=physical_sql,
            physical_tree=physical_tree,
            stored_views=_stored,
            engine_explain=explain,
            semantic_sql=_metric_semantic_sql,  # REQ-1322
            materialize=_materialize,  # REQ-1194/REQ-1195: sink delivery inherited by every transport
            auto_deliver=auto_deliver,  # REQ-1224: buffered-transport auto threshold (terminal decides)
            span_attrs=_kept_span_attrs(governed.memo, governed.tree, role_id, sql, _audit),
            audit=_audit,  # REQ-074/REQ-1386: finalized at the terminal
            stamp=_mint_stamp(),  # governed-provenance: minted at the top of the pipeline
            # REQ-1517: the plan reports how it was built (sources, route reason, optimizations).
            sources=frozenset(_sources),
            route_reason=decision.reason,
            optimizations=_opts,
            held_read=_held_rows,
            pk_bounds=_row_level_bounds(Route.ENGINE, _row_level),  # REQ-1865, REQ-1915
            response_cacheable=_raw_cacheable,  # REQ-1897
            cache_sql=governed_semantic,
            cache_params=_cache_params,
            cache_as_of=_travel.single(),
            cache_travel=_travel,
            cache_zone=zone_cache_key(),  # REQ-2171: held, as the entry is written after the drain
            cache_missed=_cache_missed,
            writes_tables=_is_mutation,  # REQ-1897
            written_table_id=_written_table_id,
            ctx=ctx,
            role_id=role_id,  # REQ-1897
            table_ids=_table_ids,  # REQ-1897
            read_table_ids=_kept_read_by(governed.memo, _table_ids, governed.tree, gov_ctx),
            cache_table_ids=_kept_by(_cache_hint, _table_ids, governed.tree, gov_ctx),
            cache_opt_in=_cache_hint.opt_in,  # REQ-544 (amended)
            cache_ttl=_cache_hint.ttl,
            session_hints=(  # REQ-910
                {"retry_policy": "NONE"}
                if _no_retry(state, _sources, writes=_is_mutation)
                else None
            ),
            audit_again=functools.partial(
                _audit_again, sql, role_id, _parsed_input, gov_ctx, governed.memo, governed.tree
            ),
        )
    else:
        dialect = decision.dialect or "postgres"
        # Direct route lowers the OPTIMIZED SQL when the optimization stage changed it (REQ-863),
        # carrying any inlined VALUES CTE onto the direct path; else the unchanged fast path.
        from provisa.compiler.sql_rewrite import (
            FLAT_NAMESPACE_SOURCES,
            UPPER_FOLDING_SOURCES,
            strip_schema_tree,
        )

        _direct_sid = decision.source_id
        assert _direct_sid is not None  # a DIRECT decision names its source (decide_route)
        _flat = state.source_types.get(_direct_sid) in FLAT_NAMESPACE_SOURCES
        _quoted = state.source_types.get(_direct_sid) in UPPER_FOLDING_SOURCES  # REQ-1671
        # REQ-1224: a buffered read is bounded at threshold+1 rows for the probe — the same
        # bound governance applies for a role's row ceiling (stage2.apply_row_cap).
        _cap = auto_deliver.config.threshold + 1 if _probe_direct and auto_deliver else None
        # Lower the semantic model to physical schema.table for the native driver — same as
        # _govern_and_route_compiled's DIRECT branch. Passing governed_semantic verbatim sent an
        # unresolved semantic ref (e.g. "pet_store"."inquiries") to the source.
        # The unoptimized lowering is a function of the governed text, the role's compilation
        # context and the destination — not of the bound values — so it is kept with the governed
        # statement like its catalog-physical form (see _kept_lowering). REQ-913: kept as its
        # lowered tree and that tree's render; the values are bound at the terminal.
        _direct_key = (
            f"direct_sql\x00{_direct_sid}\x00{dialect}\x00{_flat}\x00{_cap}\x00{zone_cache_key()}"
            f"\x00{source_indexes.turn(state, _direct_sid)}"
            # REQ-1660: what the route's file declared may be of an earlier turn than the rest.
            f"\x00{decision.declared.turn if decision.declared else None}"
        )
        _hot_direct = (
            _hot_lowered(governed.memo, _direct_key, _hot_gen, _opts)
            if _optimized and _qualified is _routed_out
            else None
        )

        from provisa.transpiler.transpile import lowered_statement

        def _to_lower(governed_tree: Any, routed_tree: Any) -> tuple[Any, dict[str, Any]]:
            """What ``lowered_statement`` lowers for the source, and how: the physical statement
            of the governed tree or, where the optimization stage changed it, of the routed one;
            neither is changed."""
            if _optimized:
                from provisa.compiler.sql_rewrite import strip_catalog_tree

                # A copy: the routed tree is the engine landing's, below, as it is.
                _physical = strip_catalog_tree(routed_tree.copy())
            else:
                from provisa.compiler.sql_rewrite import lowered_to_physical

                _physical = lowered_to_physical(governed_tree.copy(), ctx)
            if _flat:
                _physical = strip_schema_tree(_physical)
            if _cap is not None:
                from provisa.compiler.stage2 import apply_row_cap

                _physical = apply_row_cap(_physical, _cap)
            # REQ-913: the statement lowered once for the source's dialect, kept as its tree.
            from provisa.transpiler.null_order import mark_required

            # REQ-2404: a key its source never holds a null in is ordered by alone.
            mark_required(_physical, source_indexes.required_of(state, _direct_sid))
            mark_file_columns(_physical, state, _direct_sid, decision.declared)  # REQ-1660
            return _physical, dict(
                pgvector=_similarity.mentions(governed_semantic)
                and state.source_pools.vector_capability(_direct_sid) == "pgvector",
                quote_identifiers=_quoted,
                # REQ-2236: Db2 and SAP HANA write by their operands' registered types.
                column_types=direct_column_types(state, _direct_sid, dialect),
                # REQ-2236: the product a dialect two products share is written for.
                engine_kind=direct_engine_kind(dialect, state.source_types.get(_direct_sid)),
                generated=False,  # REQ-2236: SQL a client wrote
                # As a source of PostgreSQL's dialect is sent it (direct_physical).
                json_build_object=dialect == "postgres",
            )

        if _hot_direct is not None:
            _kept_direct = _hot_direct.cached()
        else:
            _kept_direct = None if _optimized else governed.memo.get(_direct_key)
        if _kept_direct is None:
            _physical, _how = _to_lower(governed.tree, _qualified)
            _lowered_direct = lowered_statement(_physical, dialect, **_how)
            _kept_direct = (_lowered_direct, _lowered_direct.text())
            if not _optimized:
                governed.memo[_direct_key] = _kept_direct
            elif _hot_direct is not None:
                _hot_direct.keep(_kept_direct)
        _direct, sql_to_run = _kept_direct

        async def _engine_landing() -> Any:
            # Derived only when the probe lands it: the key its physical tree is kept under. The
            # kept lowering (unchanged by routing) is keyed by its kept text and handed as a copy.
            _unchanged = _qualified is _kept
            landing, _ = await _kept_physical(
                governed.memo,
                _kept_lowering_text(governed.memo)
                if _unchanged
                else _qualified.sql(dialect="postgres"),
                state,
                lambda: _engine_physical(_qualified.copy() if _unchanged else _qualified),
            )
            return landing

        _stages = None
        if explain is not None:
            # REQ-1519: the source describes the pushed-down statement in its own dialect.
            from provisa.executor.explain import wrap_explain

            _stages = ExplainStages(  # REQ-2222
                governed.memo["semantic_statement"],
                governed_semantic,
                _qualified.sql(dialect="postgres"),
                sql_to_run,
            )
            _shown = _as_shown(explain, governed.tree, _qualified)
            if _shown is not None:
                _physical, _how = _to_lower(*_shown)
                _stages = ExplainStages(
                    _stages.semantic,
                    _shown.governed.sql(dialect="postgres"),
                    _shown.routed.sql(dialect="postgres"),
                    lowered_statement(_physical, dialect, **_how).text(),
                )
            sql_to_run = wrap_explain(sql_to_run, dialect, analyze=explain)
        return _Plan(
            route=decision.route,
            approval_asked=approval_asked,
            stages=_stages,
            sql=sql_to_run,
            direct=_direct,
            direct_explain=explain,
            governed_tree=governed.tree,
            result_shape=_kept_result_shape(
                governed.memo, governed.tree, gov_ctx.table_map, ctx, state
            ),
            source_id=_direct_sid,
            dialect=dialect,
            product=direct_engine_kind(dialect, state.source_types.get(_direct_sid)),
            exec_params=exec_params,
            catalog_settings=_catalog_settings(gov_ctx, ctx, state, _direct_sid, _table_ids),
            semantic_sql=_metric_semantic_sql,  # REQ-1322
            auto_deliver=auto_deliver,  # REQ-1224: probed at the terminal
            engine_landing=_engine_landing if _probe_direct else None,
            # REQ-1425: every route carries the plan's span attributes, so the ops queries report
            # covers pushed-down single-source statements identically to federated ones.
            span_attrs=_kept_span_attrs(governed.memo, governed.tree, role_id, sql, _audit),
            audit=_audit,  # REQ-074/REQ-1386: finalized at the terminal
            stamp=_mint_stamp(),  # governed-provenance: minted at the top of the pipeline
            # REQ-1517: the plan reports how it was built (sources, route reason, optimizations).
            sources=frozenset(_sources),
            route_reason=decision.reason,
            optimizations=_opts,
            held_read=_held_rows,
            pk_bounds=_row_level_bounds(decision.route, _row_level),  # REQ-1865, REQ-1915
            response_cacheable=_raw_cacheable,  # REQ-1897
            cache_sql=governed_semantic,
            cache_params=_cache_params,
            cache_as_of=_travel.single(),
            cache_travel=_travel,
            cache_zone=zone_cache_key(),  # REQ-2171: held, as the entry is written after the drain
            cache_missed=_cache_missed,
            writes_tables=_is_mutation,  # REQ-1897
            written_table_id=_written_table_id,
            ctx=ctx,
            role_id=role_id,  # REQ-1897
            table_ids=_table_ids,  # REQ-1897
            read_table_ids=_kept_read_by(governed.memo, _table_ids, governed.tree, gov_ctx),
            cache_table_ids=_kept_by(_cache_hint, _table_ids, governed.tree, gov_ctx),
            cache_opt_in=_cache_hint.opt_in,  # REQ-544 (amended)
            cache_ttl=_cache_hint.ttl,
            audit_again=functools.partial(
                _audit_again, sql, role_id, _parsed_input, gov_ctx, governed.memo, governed.tree
            ),
        )


def _audit_again(
    sql: str, role_id: str, parsed: Any, gov_ctx: Any, memo: dict[str, Any], governed_tree: Any
) -> tuple[PendingAudit | None, dict[str, str] | None]:  # REQ-2404, REQ-074
    """A new request's audit record of a governed statement, and its plan's span attributes, as
    :func:`route_governed` opens them: under the principal bound now, from what the statement's
    memo keeps."""
    from provisa.api.app import state
    from provisa.audit.pipeline import begin_audit

    audit = begin_audit(sql, role_id, parsed, gov_ctx, state.model_stamp, kept=memo)
    return audit, _kept_span_attrs(memo, governed_tree, role_id, sql, audit)


async def _resolve_pk_bounds(
    semantic: Any, state: Any, params: list[Any] | None = None
) -> tuple[Any, ...]:
    """REQ-1865 / REQ-1915: the key or filter bound(s) this statement resolves against the
    row-level tables it reads — and the refusal of a statement that reads one with no filter
    (``_pk_bounds``). Empty when the statement reads no row-level table, or reaches each one
    through a join that pushes its key down.

    ``params`` is the statement's own bind-parameter values, in bind order: a Bolt/Cypher
    statement's predicate values are never inlined as literals, so without them ``WHERE pk = $1``
    resolves no bound."""
    return _pk_bounds(_pk_bounds_inputs(semantic, state), params)


def _pk_bounds_inputs(semantic: Any, state: Any) -> tuple[tuple[Any, ...], ...]:
    """What ``_pk_bounds`` derives from the statement (``semantic``, its governed tree: read,
    never changed, REQ-913) and the registry, before any bound value is
    looked at: one entry per reference the statement makes to a row-level table
    (``_row_materialize_tables_in_memory``) that a key must bind — ``(table, the name its
    conditions read it by, those conditions, whether an unqualified column in them is its own)``.
    Omitted, because no key need bind them: the target of an INSERT/UPDATE/DELETE/MERGE (written at
    the source, not read from the replica) and a reference bound by key pushdown.

    Key pushdown (REQ-1865, ``query_residency.pushdown_row_materialize``) binds a reference when
    all of these hold, which are exactly the conditions under which that mechanism fetches its
    rows: the statement is a SELECT; the reference is the target of one of its own JOINs, which
    reads only the rows its ON names (``pk_bounds.pushes_key_down``: a RIGHT or a FULL JOIN reads
    them all); that JOIN is the only one naming the table; its ON is a single column-to-column
    equality between one column of the table and a column of another relation, named by it
    (``_join_key_column``); and the table's primary key is a single column."""
    row_tables = _row_materialize_tables_in_memory(state)
    if not row_tables:
        return ()
    import sqlglot.expressions as exp

    from provisa.compiler.governed_relation import base_table, relation_of
    from provisa.compiler.pk_bounds import pushes_key_down, reads_alone, scope_predicates
    from provisa.federation.query_residency import join_key_column

    ast: exp.Expr = semantic
    written = None
    from provisa.compiler.write_admission import is_write, target_table

    if is_write(ast):  # pyright: ignore[reportArgumentType]  # sqlglot stub types parse_one as Expr
        written = target_table(ast)  # pyright: ignore[reportArgumentType]
    joined: dict[str, int] = {}
    for join in ast.find_all(exp.Join):
        read = base_table(join.this)  # REQ-039: a governed relation is read as its table
        if read is not None and read.name in row_tables:
            name = row_tables[read.name].table_name
            joined[name] = joined.get(name, 0) + 1
    reads: list[tuple[Any, ...]] = []
    for ref in ast.find_all(exp.Table):
        if ref.name not in row_tables or ref is written:
            continue
        table = row_tables[ref.name]
        # REQ-039: a reference stands in the statement as its governed relation, which applies
        # the row rule; the predicates that bound it are the relation's own and those of the
        # SELECT that reads the relation, read over the table's columns.
        relation = relation_of(ref)
        node: exp.Expr = ref if relation is None else relation.relation
        join = (
            node.parent if isinstance(node.parent, exp.Join) and node.parent.this is node else None
        )
        if (
            join is not None
            and pushes_key_down(join, ast)
            and joined[table.table_name] == 1
            and sum(1 for c in table.columns if c.is_primary_key) == 1
            and (key := join_key_column(join)) is not None
            and key[1].table  # one that names no relation may be the table's own
        ):
            continue  # bound by key pushdown
        predicates = scope_predicates(node)
        if relation is None:
            reads.append((table, ref.alias_or_name, predicates, reads_alone(node)))
            continue
        # Each condition of the relation's own is the table's, and names it.
        over = [*relation.predicates, *_over_table(relation, predicates)]
        reads.append((table, relation.under, over, False))
    return tuple(reads)


def _over_table(relation: Any, terms: list[Any]) -> list[Any]:
    """``terms``, conditions read where a governed relation stands, over the table it reads
    (REQ-039). An unqualified column is the relation's when it exposes one of that name, and
    another's when it does not, whatever the table holds. A term that reads a column the relation
    serves masked or computed is left out whole: its value is not the table's, so what the term
    names is not known."""
    import sqlglot.expressions as exp

    exposed = {name.lower() for name in relation.columns}
    over: list[Any] = []
    for term in terms:
        term = term.copy()
        columns = [c for c in term.find_all(exp.Column) if not isinstance(c.this, exp.Star)]
        for column in columns:
            if not column.table and column.name.lower() in exposed:
                column.set("table", exp.to_identifier(relation.alias, quoted=True))
        own = [c for c in columns if c.table == relation.alias]
        if all(relation.column(c.name) is not None for c in own):
            over.append(relation.over_table(term, sole=False))
    return over


def _pk_bounds(inputs: tuple[tuple[Any, ...], ...], params: list[Any] | None) -> tuple[Any, ...]:
    """The statement's row-level bounds -- and THE decision point of REQ-1915. Every surface
    resolves its bounds through here (the raw stage, the compiled stage, and the GraphQL executors
    via ``_resolve_pk_bounds``), so every surface refuses the same statements.

    Each reference to a row-level table resolves, in this order, to:

    - a KEY bound (``PkBound``), when the SELECT that names it carries, as a top-level AND term of
      its own WHERE or of one of its JOIN ... ON conditions, and one its rows must meet to be in the
      answer (``pk_bounds.scope_predicates``), a predicate giving concrete values for the table's
      primary key: ``key = value``, ``key IN (values)``, or an OR made only of such equalities on
      the one key column, every value a literal or a bound parameter (a composite key
      needs one value per column) -- the cheapest read, with per-row freshness. A reference whose
      key a join pushes down (``_pk_bounds_inputs``) needs no bound at all;
    - else a FILTER bound (``FilterBound``), when such a term is any predicate reading only the
      table's own columns with literals or bound parameters (= <> < <= > >= IN BETWEEN LIKE,
      IS [NOT] NULL, and AND/OR/NOT of those): the rows the filter selects are fetched from the
      source and served from the replica while the filter's fetch is within its TTL;
    - else it is NOT filtered, and the statement is refused: ``RowLevelFilterRequired`` names the
      table. A predicate in an enclosing or nested query does not filter the reference.

    Asked only for a read the ENGINE federates (``_row_level_bounds``)."""
    if not inputs:
        return ()
    from dataclasses import replace

    from provisa.compiler.pk_bounds import extract_filter_bound, extract_key_bound

    bounds: dict[str, Any] = {}
    filters: dict[tuple[str, str], Any] = {}
    for table, name, predicates, sole_table in inputs:
        found = extract_key_bound(table, name, predicates, params, sole_table=sole_table)
        if found is not None:
            seen = bounds.get(table.table_name)
            bounds[table.table_name] = (
                found
                if seen is None
                else replace(seen, values=tuple(dict.fromkeys(seen.values + found.values)))
            )
            continue
        filtered = extract_filter_bound(table, name, predicates, params, sole_table=sole_table)
        if filtered is None:
            from provisa.api.errors import RowLevelFilterRequired

            raise RowLevelFilterRequired(table.table_name)
        filters.setdefault((table.table_name, filtered.predicate), filtered)
    return (*bounds.values(), *filters.values())


@dataclass(frozen=True)
class _RowLevelBounds:
    """A statement's row-level bounds (REQ-1915), taken once when it is planned, before the cache
    and the route: its key and filter bounds, or -- ``unbound`` -- the row-level table it binds
    neither way."""

    bounds: tuple[Any, ...] = ()
    unbound: str | None = None

    @classmethod
    def of(cls, derive: Callable[[], tuple[Any, ...]]) -> "_RowLevelBounds":
        from provisa.api.errors import RowLevelFilterRequired

        try:
            return cls(bounds=derive())
        except RowLevelFilterRequired as refused:
            return cls(unbound=refused.params["table"])


def _row_level_bounds(route: Any, taken: _RowLevelBounds) -> tuple[Any, ...]:
    """The ONE decision whether a plan reads its row-level tables through their row-level copy
    (REQ-1915, maintainer ruling 2026-10-05): only a read the ENGINE federates does -- its key
    and filter bounds, and a read that binds a row-level table neither way is refused. Any other
    route (a single source read through its own driver, DIRECT) reads the source live: no bound,
    so nothing is fetched into the copy and an unfiltered read is not refused."""
    from provisa.api.errors import RowLevelFilterRequired
    from provisa.transpiler.router import Route

    if route != Route.ENGINE:
        return ()
    if taken.unbound is not None:
        raise RowLevelFilterRequired(taken.unbound)
    return taken.bounds


def _kept_pk_bounds(
    memo: dict[str, Any], semantic: Any, state: Any, params: list[Any] | None
) -> tuple[Any, ...]:
    """``_resolve_pk_bounds`` for a governed statement (``semantic``, its tree). The
    row_materialize tables are a function of the registry and the bound engine and the statement,
    so what is derived from them is kept in the statement's ``memo``; only the bound values differ
    between executions. Taking the bounds reads the tree and never rewrites it."""
    kept = memo.get("pk_bounds_inputs")
    if kept is None or kept[0] is not state.tables or kept[1] is not state.federation_engine:
        kept = (state.tables, state.federation_engine, _pk_bounds_inputs(semantic, state))
        memo["pk_bounds_inputs"] = kept
    return _pk_bounds(kept[2], params)


def _row_materialize_tables_in_memory(state: Any) -> dict[str, Any]:
    """table reference name -> registered table, for the tables row_materialize APPLIES to
    (REQ-1865), read from the in-memory registry ``_rebuild_schemas`` publishes (``state.tables``).

    This runs for every governed statement, so it reads no control plane: the registry rows are
    already in memory, and a rebuild republishes them. Same selection and keying as
    ``query_residency.row_materialized_tables_by_name`` — the flag is set AND the bound engine
    cannot direct-attach the table's source type; keyed by both the bare table name and the alias."""
    if not any(t.get("row_materialize") for t in state.tables):
        return {}
    from types import SimpleNamespace

    from provisa.compiler.naming import apply_sql_name
    from provisa.federation.strategy import row_level_tables

    out: dict[str, Any] = {}
    # tables.source_id is a NOT NULL foreign key to sources.id, so the type is always known.
    for t in row_level_tables(state, state.tables):
        table = SimpleNamespace(
            id=t["id"],
            source_id=t["source_id"],
            schema_name=t["schema_name"],
            table_name=t["table_name"],
            alias=t.get("alias"),
            row_materialize=True,
            columns=[
                SimpleNamespace(
                    name=c["column_name"],
                    data_type=c["data_type"],
                    is_primary_key=c["is_primary_key"],
                    native_filter_type=c["native_filter_type"],
                    embedding=c["embedding"],  # REQ-424: lands as an indexed vector
                )
                for c in t["columns"]
            ],
        )
        out[apply_sql_name(table.table_name)] = table
        if table.alias:
            out[apply_sql_name(table.alias)] = table
    return out


class _AuditedDrain:
    """A result's batches, with the statement's deferred audit record written when the drain
    ends — however it ends: exhausted (200), failed part-way (500), closed by a client that
    stopped reading, or dropped without ever being read (200, with the rows delivered so far)."""

    def __init__(self, plan: _Plan, batches: Any, rows_in: Callable[[Any], int]) -> None:
        self._batches = iter(batches)
        self._rows_in = rows_in
        self._record, plan.audit_deferred = plan.audit_deferred, None
        self._plan = plan
        self._started = plan.audit.started if plan.audit is not None else 0.0
        self._rows = 0

    def __iter__(self) -> "_AuditedDrain":
        return self

    def __next__(self) -> Any:
        try:
            batch = next(self._batches)
        except StopIteration:
            self._complete(200)
            raise
        except BaseException as exc:
            # REQ-1044: a stream ended at its tier ceiling is the tier's refusal, recorded as such;
            # REQ-1386: a refusal as a refusal.
            from provisa.audit.pipeline import failed_status

            self._complete(failed_status(exc))
            raise
        self._rows += self._rows_in(batch)
        return batch

    def _complete(self, status_code: int) -> None:
        record, self._record = self._record, None
        if record is not None:
            from provisa.audit.pipeline import complete_audit_record

            if self._plan.limit_outcome is not None or self._plan.embedded is not None:
                # REQ-1949: settled by the drain inside this one (_CutCheckedDrain) just now.
                # REQ-2002: the models the statement embedded with.
                record = dataclasses.replace(
                    record,
                    enforced=_enforced_with_limit_outcome(
                        record.enforced, self._plan, self._plan.limit_outcome
                    ),
                )
            complete_audit_record(record, self._started, status_code, self._rows)

    def finish(self) -> None:
        """The result is being released without being drained further: record what it delivered."""
        self._complete(200)

    def close(self) -> None:
        close = getattr(self._batches, "close", None)
        if close is not None:
            close()
        self._complete(200)

    def __del__(self) -> None:
        if self._record is not None:
            self._complete(200)


def audit_on_drain(plan: _Plan, batches: Any, rows_in: Callable[[Any], int] = len) -> Any:
    """Wrap a streamed result's batches so the audit record ``finalize_audit(...,
    defer_to_drain=True)`` held back is written when the drain ends, with the rows delivered.
    ``rows_in`` counts one batch (``len`` for row lists; ``lambda b: b.num_rows`` for Arrow).
    A plan with no deferred record (already recorded, or no acting principal) is passed through.

    REQ-1949: the same drain is where a streamed read that a row limit bounds is known to have
    filled it; whether it was cut is settled there, before the drain reports its end."""
    if plan.row_limit is not None:
        batches = _CutCheckedDrain(plan, batches, rows_in)
    if plan.audit_deferred is None:
        return batches
    return _AuditedDrain(plan, batches, rows_in)


class _CutCheckedDrain:
    """A streamed read's batches; when they end having filled the row limit that bounds the
    read exactly, the read is asked for its next row and the plan's warnings say what was found
    (REQ-1949) -- before the end of the stream is reported, so the surface can still say it."""

    def __init__(self, plan: _Plan, batches: Any, rows_in: Callable[[Any], int]) -> None:
        self._plan = plan
        self._batches = iter(batches)
        self._rows_in = rows_in
        self._rows = 0
        # The request's context (its org, deadline and identity): a surface may drain the stream
        # after the request returned, on a thread where none of it is bound (Flight's do_get).
        self._context = contextvars.copy_context()

    def __iter__(self) -> "_CutCheckedDrain":
        return self

    def __next__(self) -> Any:
        try:
            batch = next(self._batches)
        except StopIteration:
            self._context.run(_stream_answer_whole, self._plan, self._rows)
            raise
        self._rows += self._rows_in(batch)
        return batch

    def close(self) -> None:
        close = getattr(self._batches, "close", None)
        if close is not None:
            close()


def _stream_was_cut(plan: _Plan, state: Any) -> bool:
    """:func:`rows_were_cut` for a stream: the drain runs on a worker thread, off the event
    loop, so the next row is asked through the engine's synchronous terminal -- the one the
    stream itself was read through, in the same thread, org and deadline."""
    from provisa.compiler.row_limit import next_row_tree
    from provisa.transpiler.router import Route

    if plan.route != Route.ENGINE or plan.physical_sql is None:
        # A stream read from a source: the row after the limit is asked for through the plan's
        # own terminal, as a buffered answer's is, run the way the stream's own fetches are --
        # on the surface's loop, from this thread.
        if plan.loop_run is None:
            raise NextRowNotAskable("the surface gave its source stream no way to read again")
        return bool(plan.loop_run(rows_were_cut(plan, state)))
    limit = plan.row_limit.limit
    engine = state.federation_engine
    # REQ-913: asked of the ENGINE statement's own tree (kept with the governed statement, so a
    # copy), written again at the terminal.
    after = next_row_tree(plan.physical_tree.copy(), limit)
    if after is None:
        raise NextRowNotAskable(
            f"the statement as run is no longer bounded by an outermost LIMIT {limit}"
        )
    from provisa.federation.execution_auth import plan_authorization

    # Authorized as the read itself was: by the governed plan's own stamp (REQ-1760).
    stream = engine.execute_engine_sync(
        engine_statement(plan.with_physical(engine, after), engine),
        session_hints=plan.session_hints,
        authorization=plan_authorization(plan),
    )
    return bool(stream.rows)


def _stream_answer_whole(plan: _Plan, rows: int) -> bool:
    """Whether a stream of ``rows`` rows is the whole answer of a read its row limit bounds
    (REQ-1949), asking for the row after the limit when the stream filled it exactly -- once,
    by whichever sees the stream end first: the response cache's capture, which keeps only a
    whole answer, or the drain."""
    if rows == plan.row_limit.limit and not plan.limit_checked:
        plan.limit_checked = True
        _settle_stream_cut(plan)
    return plan.limit_outcome is None


async def settle_cut_at_stream_end(plan: _Plan, rows: int, state: Any) -> None:
    """:func:`_stream_answer_whole` for a surface that streams on its event loop (gRPC's
    source streams): the row after the limit is asked for through the plan's own terminal, as a
    buffered answer's is. Once per read."""
    if plan.row_limit is None or rows != plan.row_limit.limit or plan.limit_checked:
        return
    plan.limit_checked = True
    await _settle_cut(plan, state)


def _settle_stream_cut(plan: _Plan) -> None:
    from provisa.api.app import state
    from provisa.compiler.row_limit import cut_warning, unchecked_warning
    from provisa.core.statement_warnings import tell

    try:
        more = _stream_was_cut(plan, state)
    except TimeoutError:
        raise  # the request's deadline: the request's own failure, as for the read itself
    except Exception as exc:
        # REQ-1949: never an error, and its failure is said, not passed over (see _warn_if_cut).
        log.warning("row-limit check failed for role %s: %s", plan.role_id, exc, exc_info=True)
        tell(unchecked_warning(plan.row_limit, str(exc)), plan.warnings)
        plan.limit_outcome = "unchecked"
        return
    if more:
        tell(cut_warning(plan.row_limit), plan.warnings)
        plan.limit_outcome = "cut"


def _statement_read(
    plan: _Plan,
    status_code: int,
    cache_entry: Any = None,
    cache_statement: int = 0,
    *,
    cache_hit: bool = False,
) -> Any:
    """Provenance (provisa/audit/provenance.py): why the plan took its route, what it read, and how
    old the rows it was answered with are — decided by now, recorded here."""
    from provisa.audit.context import StatementRead
    from provisa.audit.provenance import data_age

    return StatementRead(
        route_reason=plan.route_reason,
        sources=frozenset(plan.sources or ()),
        data_age=(
            data_age(plan, cache_entry, cache_statement)
            if status_code == 200  # noqa: PLR2004 - HTTP OK
            else None
        ),
        # REQ-1922: a hit is answered by this node, from its region's cache; the region the answer
        # was read from is its entry's, in the data age. What residency found is of a read not made.
        answered_in=None if cache_hit else plan.answered_in,
    )


def _recorded(plan: _Plan, read: Any) -> dict[str, Any]:
    """``read`` as the outcome fields of its audit row."""
    return {
        "route_reason": read.route_reason,
        "sources": read.sources,
        "answered_in": read.answered_in,
        "time_travel": plan.cache_as_of,
        "data_age": read.data_age,
    }


def _audit_outcome(
    plan: _Plan,
    status_code: int,
    *,
    cache_hit: bool = False,
    cache_entry: Any = None,
    cache_statement: int = 0,
) -> tuple[Any, str, dict[str, Any]]:
    """What :func:`finalize_audit` records of ``plan``: its pending audit record, the route it
    is reported under and the outcome fields. Records the request facts and metrics on the way."""
    from provisa.observability.request_facts import observe_plan

    # REQ-1910: request facts + metrics, every surface. ``cache_hit``: served from the response
    # cache, so the route it is reported under is the cache, not the route the plan would have run.
    observe_plan(plan, status_code, cache_hit=cache_hit)

    _route = "cache" if cache_hit else cast("Route", plan.route).name.lower()
    if cache_hit and cache_entry is None:
        raise RuntimeError(
            "a statement answered from the response cache was finalized without the entry it was "
            "served from: its audit row could not say how old the rows were"
        )
    from provisa.audit.context import note_statement_read

    _read = _statement_read(
        plan, status_code, cache_entry if cache_hit else None, cache_statement, cache_hit=cache_hit
    )
    _outcome = _recorded(plan, _read)
    _audit = plan.audit
    if _audit is not None:
        note_statement_read(_read)  # the row of the GraphQL request the statement is a field of
    if _audit is not None and (plan.limit_outcome is not None or plan.embedded is not None):
        # REQ-1949: the row says what the row limit did to the answer the caller was given.
        # REQ-2002: and which models the statement embedded with.
        _audit = dataclasses.replace(
            _audit, enforced=_enforced_with_limit_outcome(_audit.enforced, plan, plan.limit_outcome)
        )
    if _audit is not None and plan.approval_remembered:
        _audit = dataclasses.replace(_audit, approval_remembered=True)  # REQ-203
    return _audit, _route, _outcome


def finalize_deferred_read(plan: _Plan) -> None:
    """:func:`finalize_audit` of a read answered as a stream its client has not drained yet
    (``defer_to_drain``, status 200), which awaits nothing: a streaming terminal on its own thread
    builds the record there, with no run of its loop (REQ-2403). The row is written when the drain
    ends (:func:`audit_on_drain`). A write is finalized by :func:`finalize_audit`, which runs the
    steps after it."""
    if plan.writes_tables:
        raise ValueError("a write is finalized by finalize_audit, which runs its after-write step")
    if plan.audit_written:
        return
    plan.audit_written = True
    from provisa.audit.pipeline import build_audit_record

    _audit, _route, _outcome = _audit_outcome(plan, 200)
    plan.audit_deferred = build_audit_record(_audit, 200, None, route=_route, **_outcome)


@dataclasses.dataclass(frozen=True)
class PulledAudit:  # REQ-2194, REQ-074
    """The record of a read whose client pulls its rows, but for its outcome."""

    #: Of an answer its row limit cut, or whose cut was not to be checked (REQ-1949): said only to
    #: a client that read to where it was cut. None of any other.
    limited: Any
    whole: Any
    started: float
    #: Every row of the answer.
    rows: int | None

    def done(self, status_code: int, given: int, *, to_the_end: bool) -> None:
        """The result has ended, its client ``given`` so many rows. Any thread."""
        from provisa.audit.pipeline import complete_audit_record

        record = self.limited if to_the_end and self.limited is not None else self.whole
        complete_audit_record(record, self.started, status_code, given)


def _pulled_audit(
    plan: _Plan, state: Any, audit: Any, route: str, outcome: dict[str, Any]
) -> PulledAudit | None:
    from provisa.audit.pipeline import build_audit_record

    def built(of: Any) -> Any:
        return build_audit_record(of, 200, state, route=route, **outcome)

    if audit is None or plan.audit is None:
        return None
    if plan.limit_outcome is None:
        return PulledAudit(None, built(audit), audit.started, plan.row_count)
    unlimited = dataclasses.replace(
        audit, enforced=_enforced_with_limit_outcome(plan.audit.enforced, plan, None)
    )
    return PulledAudit(built(audit), built(unlimited), audit.started, plan.row_count)


def recorded_as_cut(plan: _Plan, state: Any) -> Any:
    """The record of ``plan``'s read, answered whole, as it would be had its row limit cut the
    answer (REQ-1949): for an adapter that answers the next one like it (REQ-2404)."""
    from provisa.audit.pipeline import build_audit_record

    assert plan.audit is not None  # a read of no principal is recorded nowhere, and is not kept
    audit = dataclasses.replace(
        plan.audit, enforced=_enforced_with_limit_outcome(plan.audit.enforced, plan, "cut")
    )
    outcome = _recorded(plan, _statement_read(plan, 200))
    return build_audit_record(
        audit, 200, state, route=cast("Route", plan.route).name.lower(), **outcome
    )


async def finalize_audit(
    plan: _Plan,
    status_code: int,
    state: Any | None = None,
    *,
    cache_hit: bool = False,
    cache_entry: Any = None,
    cache_statement: int = 0,
    defer_to_drain: bool = False,
    created: bool = False,
) -> None:
    """Write ``plan``'s audit row (REQ-074/REQ-1386). Idempotent per plan.

    ``cache_entry``: the response-cache entry a hit was served from — its age is the age of the
    rows the statement was answered with, and it names what they were read from.
    ``cache_statement``: which of the statements that entry answers this one is (a GraphQL
    answer's root fields, in order).

    The row records the route the statement was answered by (``cache`` for a response-cache hit,
    else the plan's) and ``plan.row_count``, which a terminal sets before it finalizes.
    ``defer_to_drain``: the terminal is handing back a STREAM it has not drained — the record is
    built now (in the request's context) and written by :func:`audit_on_drain` when the drain
    ends, where the row count and a mid-stream failure are known.

    ``_execute_plan`` calls this at its terminals. The govern-then-stream surfaces (pgwire's
    socketserver worker, Flight SQL, airport) never reach ``_execute_plan`` — they drain the
    engine's SYNC terminal themselves — so they call this at their own terminal instead. The
    idempotence guard means a plan that takes either path is audited exactly once.

    ``created`` (REQ-1926): the table a CREATE TABLE ... AS SELECT makes is made. Until then the
    terminal that read its rows has not served the statement, and a 200 records nothing.
    """
    if plan.audit_written:
        return
    if cache_hit:
        commit_start(plan.audit)  # REQ-2410: a kept answer ran nothing, and is given once recorded
    if plan.makes is not None and status_code == 200 and not created:  # noqa: PLR2004 - HTTP OK
        return
    plan.audit_written = True
    from provisa.audit.pipeline import outcome_recorded_above, write_audit

    if plan.audit is not None and outcome_recorded_above(plan.audit, status_code):
        return  # REQ-1386: one refusal is one row, the running statement's or the request's

    _audit, _route, _outcome = _audit_outcome(
        plan,
        status_code,
        cache_hit=cache_hit,
        cache_entry=cache_entry,
        cache_statement=cache_statement,
    )
    if plan.rows_pulled and status_code == 200:  # noqa: PLR2004 - HTTP OK
        plan.audit_pulled = _pulled_audit(plan, state, _audit, _route, _outcome)
    elif defer_to_drain and status_code == 200:  # noqa: PLR2004 - HTTP OK
        from provisa.audit.pipeline import build_audit_record

        plan.audit_deferred = build_audit_record(
            _audit, status_code, state, route=_route, **_outcome
        )
    else:
        await write_audit(
            _audit, status_code, state, route=_route, row_count=plan.row_count, **_outcome
        )
    # REQ-1897: every terminal finalizes here, so the steps after a successful write run once,
    # whichever surface ran it.
    if plan.writes_tables and status_code == 200:
        if state is None:
            from provisa.api.app import state  # type: ignore[assignment]
        await _after_write(plan, state)


#: REQ-1695: the reference that can only be answered by an ORG's vault. ``${env:...}`` is the
#: deployment's process environment and needs nothing bound; this one names a secret that belongs
#: to an organization, so a resolution outside that org's binding raises rather than guessing.
_ORG_SECRET_REF = "${secret:"


def _reads_an_org_secret(plan: _Plan, state: Any) -> bool:
    """Whether any source this plan reads addresses its endpoint through an org secret (REQ-1695).

    Decided from state already in memory -- the control-plane source map ``_rebuild_schemas``
    publishes, and the config's own Sources -- so a plan that reads nothing of the kind pays a
    dict lookup and no query. That matters because the binding it gates is a read of the org's
    vault, and putting one on EVERY statement would buy a round trip for the overwhelming majority
    of queries that have no secret to resolve.
    """
    wanted = set(getattr(plan, "sources", None) or ())
    if not wanted:
        return False
    runtime = getattr(state, "runtime_sources", None) or {}
    for source_id in wanted:
        row = runtime.get(source_id)
        if row is not None and any(
            isinstance(v, str) and _ORG_SECRET_REF in v for v in row.values()
        ):
            return True
    for src in getattr(getattr(state, "config", None), "sources", None) or []:
        if src.id in wanted and _ORG_SECRET_REF in src.model_dump_json():
            return True
    return False


async def _execute_plan(plan: _Plan, state: Any | None = None) -> QueryResult:  # REQ-027, REQ-028
    """The terminal every raw-SQL surface reaches, with the acting org's secrets resolvable.

    REQ-1695: a source's password reaches the engine as ``${secret:NAME}`` and is resolved at the
    moment the source is dialled -- inside the attach the engine performs on the way to answering
    this statement. That resolution needs the org's vault bound, and HERE is the one place every
    surface passes through, so no transport has to establish it for itself.
    """
    require_governed_plan(plan)  # SECURITY: refuse any plan the top of the pipeline did not mint
    if state is None:
        from provisa.api.app import state  # type: ignore[assignment]
    if plan.cache_hit is not None:
        # REQ-1897: answered before routing — nothing to wake, land or execute.
        return await cached_result(plan, state)
    from provisa.core import request_deadline

    # REQ-1905: every user-initiated statement runs inside a request deadline. A transport binds
    # its request's deadline at its own boundary (provisa.core.request_deadline.request /
    # open_request), around the whole request; a statement that arrives here with none (a route
    # that is not a transport of its own) is given its transport's budget here, the one place
    # every surface passes through. A plan with no audit record is background work (seeding,
    # scheduled jobs, rebuilds) and runs unbounded by a request budget, as it always has.
    if plan.audit is None:
        return await _execute_plan_bound(plan, state)
    from provisa.compiler.limits import role_max_query_time_ms

    # REQ-1174: the role's own limit, on every transport, when it is the tighter one.
    _role_ms = role_max_query_time_ms(getattr(state, "roles", {}).get(plan.role_id))
    outer = request_deadline.current()
    if outer is not None:
        if _role_ms is None or _role_ms / 1000.0 >= outer.remaining():
            return await _execute_plan_bound(plan, state)
        transport = outer.transport or plan.audit.surface
        budget, setting = _role_ms / 1000.0, f"role {plan.role_id!r} max_query_time_ms"
    else:
        # The timeout of the transport the statement arrived on — its HTTP route's, or its
        # protocol's — and the setting that value comes from, for the error below.
        from provisa.core.limits import statement_timeout

        budget = statement_budget(plan.audit.surface)
        _, transport, setting = statement_timeout(plan.audit.surface)
        if _role_ms is not None and _role_ms / 1000.0 < budget:
            budget, setting = _role_ms / 1000.0, f"role {plan.role_id!r} max_query_time_ms"
    with request_deadline.within(budget) as deadline:
        try:
            # Bound here too, so that a wait the deadline ended is a TimeoutError here.
            with request_deadline.bound(deadline):
                return await _execute_plan_bound(plan, state)
        except TimeoutError as exc:
            if not deadline.fired or deadline.ended_early:
                raise  # another timeout, or the process is stopping (its own message)
            raise request_deadline.RequestTimedOut(transport, budget, setting) from exc


def statement_budget(surface: str) -> float:
    """Seconds a user-initiated statement arriving under ``surface`` without a deadline may run:
    the request timeout of the transport it is on (REQ-1905, ``limits.request_timeouts``) — its
    HTTP route's when one is bound, else its protocol's, else the default."""
    from provisa.core.limits import statement_timeout

    return statement_timeout(surface)[0]


async def _execute_plan_bound(plan: _Plan, state: Any) -> QueryResult:
    """``_execute_plan`` once the request deadline is settled: the org's secrets, the terminal,
    then what the statement does to a temporary table of its session with the rows (REQ-615), or
    the table it makes of them (REQ-1926)."""
    try:
        result = await _rows_put_to_use(plan, state)
    except BaseException as exc:
        # REQ-2410: the log holds that this statement started, so it gets its outcome wherever it
        # failed: waking its engine and landing what it reads come before the terminal's own
        # record. One the terminal has recorded is not written again. REQ-1386: and a statement
        # that makes a table ends when its table is made, or with what stopped that.
        if plan.audit is not None and (plan.audit.start is not None or plan.makes is not None):
            from provisa.audit.pipeline import failed_status

            if plan.makes is not None:
                plan.row_count = None  # its rows were read, and no table holds them
            await finalize_audit(plan, failed_status(exc), state)
        raise
    if plan.makes is not None:
        await finalize_audit(plan, 200, state, created=True)
    return result


async def _rows_put_to_use(plan: _Plan, state: Any) -> QueryResult:
    """The rows the terminal gives, done with what the statement does with them: a temporary
    table of its session written (REQ-615), a table made (REQ-1926), or answered as they are."""
    try:
        result = await _execute_plan_with_secrets(plan, state)
    finally:
        if plan.scratch:
            from provisa.api.data.materialization import drop_scratch

            # REQ-1986: a TTL-0 table's scratch rows are this statement's alone.
            await drop_scratch(plan.scratch, state)
    if plan.temp is not None:
        from provisa.pgwire.temp_exec import apply

        return await apply(plan.temp, result, state, plan.role_id)
    if plan.makes is not None:
        from provisa.pgwire.table_from_query import make

        assert plan.role_id is not None  # a client's statement is planned for its role
        return await make(plan.makes, plan, result, state, plan.role_id)
    return result


async def _rows_computed(plan: _Plan, result: QueryResult, state: Any) -> QueryResult:
    """``result``, the rows its terminal read, as the statement answers them: with each
    ``embed()`` of rows (REQ-2002) and column transform (REQ-2131) it selects computed. A two-step
    write computed them of its own read."""
    if plan.two_step is not None:
        return result
    if plan.embedded is not None and plan.embedded.rows:
        from provisa.vector.embed_fn import embed_rows

        result = await embed_rows(
            result, plan.embedded.rows, await vector_registry(state), embedding_provider
        )
    if plan.columns is not None:
        from provisa.codesource.columns_fold import apply as _apply_columns

        # REQ-2131: each call's input columns become the outputs its function returned per row,
        # the read streamed through the source's workers. This terminal answers whole (such a plan
        # is not streamable), so the answered batches are gathered here: the read itself is never
        # held whole beside them.
        result = (await _apply_columns(result, plan.columns.calls, state)).materialize()
    return result


class NextRowNotAskable(Exception):
    """The statement a terminal ran is not in a form its next row can be asked of."""


async def rows_were_cut(plan: _Plan, state: Any) -> bool:
    """Whether the read ``plan`` bounds at its row limit holds more rows than the limit
    (REQ-1949): the statement the terminal ran -- the role's governed statement, its row filters
    and masks in it -- asked for the one row after the limit, through the same terminal, inside
    the request's deadline and with the org's secrets bound as for the read itself. Called only
    for an answer that filled the limit exactly; any other is known whole without it."""
    from provisa.compiler.row_limit import next_row_tree
    from provisa.transpiler.router import Route

    limit = plan.row_limit.limit
    if plan.route == Route.ENGINE:
        assert plan.physical_tree is not None  # an ENGINE plan always carries its tree
        # REQ-913: asked of the ENGINE statement's own tree (kept, so a copy), written again.
        tree = next_row_tree(plan.physical_tree.copy(), limit)
        asked = tree is not None
        asking = plan if tree is None else plan.with_physical(state.federation_engine, tree)
    else:
        # REQ-913: asked of the DIRECT statement's own tree, written again at the terminal.
        direct = plan.direct.edited(lambda tree: next_row_tree(tree, limit))
        after = None if direct is None else direct.text()
        asked = after is not None
        asking = dataclasses.replace(plan, sql=after, direct=direct)
    if not asked:
        raise NextRowNotAskable(
            f"the statement as run is no longer bounded by an outermost LIMIT {limit}"
        )
    asking.materialize = asking.auto_deliver = asking.audit = None
    asking.row_limit = None
    return bool((await _run_plan_terminal(asking, state)).rows)


async def _warn_if_cut(plan: _Plan, result: QueryResult, state: Any) -> None:
    """REQ-1949: an answer that fills the row limit bounding it, where more rows match, says so
    in the statement's warnings. An answer within the limit is whole and says nothing. A landed
    result (redirect, materialize, export) is counted by the rows its handle says were landed:
    the engine landed them, bounded at the same limit, and is asked for the row after it the
    same way.

    REQ-005: a list the answer nests holding exactly its limit's entries may have more, and the
    answer says so (compiler/list_cap). A landed result's lists are not read here."""
    if plan.list_limit is not None and result.redirect is None:
        from provisa.compiler.list_cap import at_ceiling, list_at_ceiling_warning
        from provisa.core.statement_warnings import tell

        if at_ceiling(result.rows, plan.list_limit.limit):
            tell(
                list_at_ceiling_warning(plan.list_limit.limit, plan.list_limit.kind),
                plan.warnings,
            )
    if plan.row_limit is None:
        return
    if result.cache_entry is not None:
        return  # served from the response cache: only a whole answer is ever kept there
    rows = result.redirect["row_count"] if result.redirect is not None else len(result.rows)
    if rows != plan.row_limit.limit:
        return
    await _settle_cut(plan, state)


async def _settle_cut(plan: _Plan, state: Any) -> None:
    """Ask for the row after the limit and say what was found: in the statement's warnings and,
    for its audit row, on the plan."""
    from provisa.compiler.row_limit import cut_warning, unchecked_warning
    from provisa.core.statement_warnings import tell

    try:
        more = await rows_were_cut(plan, state)
    except TimeoutError:
        raise  # the request's deadline: the request's own failure, as for the read itself
    except Exception as exc:
        # REQ-1949: "The warning never changes what is returned and is never an error." The
        # answer is already read and stands; that the check failed is said in the answer's
        # warnings, with why, and to the operator -- reported, not passed over.
        log.warning("row-limit check failed for role %s: %s", plan.role_id, exc, exc_info=True)
        tell(unchecked_warning(plan.row_limit, str(exc)), plan.warnings)
        plan.limit_outcome = "unchecked"
        return
    if more:
        tell(cut_warning(plan.row_limit), plan.warnings)
        plan.limit_outcome = "cut"


def streams_from_terminal(plan: _Plan, *, applies_columns: bool = False) -> bool:  # REQ-2002
    """Whether a surface may stream ``plan``'s rows straight from its terminal. Not when Provisa
    still has work to do on them: a select-list ``embed()`` of rows is embedded once the rows are
    read, in :func:`_execute_plan`, which such a plan is run through. A plan's column transforms
    are applied as its rows stream where the terminal serves them through
    :func:`serve_stream_through_cache` (``applies_columns``); anywhere else, by the pipeline
    terminal."""
    if plan.makes is not None:
        return False  # REQ-1926: its rows fill the table it creates, in the pipeline terminal
    if plan.two_step is not None:
        return False  # REQ-2001: its rows are read, then written, by the pipeline terminal
    if plan.code_write is not None:
        return False  # REQ-2100: its command is called by the pipeline terminal
    if plan.keyed_write is not None:
        return False  # REQ-039: its keys are read, then written, by the pipeline terminal
    if plan.scratch:
        return False  # REQ-1986: its scratch tables are dropped when the terminal is done
    if plan.columns is not None and not applies_columns:
        return False  # REQ-2131: its column transforms are applied by the pipeline terminal
    if plan.staged is not None:
        return False  # REQ-2131: its CTEs holding a transform are run first, then it
    return plan.embedded is None or not plan.embedded.rows


def _enforced_with_limit_outcome(enforced: Any, plan: _Plan, outcome: str | None) -> Any:
    """What was enforced on the statement, with what its row limit did to the answer
    (REQ-1949; ``outcome``, None: nothing to say): the audit row says the caller was given a cut
    answer, or one whose cut could not be checked, beside the limit itself (``enforced.row_cap`` /
    ``table_caps``). A statement that embedded texts names each model it used, with its version
    (REQ-2002)."""
    embedded = plan.embedded.audit if plan.embedded is not None else None
    if (outcome is None and embedded is None) or enforced is None:
        return enforced
    said = (
        None
        if outcome is None
        else {
            "limit": plan.row_limit.limit,
            "kind": plan.row_limit.kind,
            "outcome": outcome,
        }
    )

    def resolved() -> dict[str, Any]:
        was = cast("dict[str, Any]", enforced() if callable(enforced) else enforced)
        return {
            **was,
            **({"row_limit": said} if said is not None else {}),
            **({"embed": embedded} if embedded is not None else {}),
        }

    return resolved


async def _execute_plan_with_secrets(plan: _Plan, state: Any) -> QueryResult:
    if _reads_an_org_secret(plan, state):
        from provisa.core.secrets_store import bound_to_request_org

        async with bound_to_request_org():
            return await _execute_plan_in_org(plan, state)
    return await _execute_plan_in_org(plan, state)


async def have_resident(plan: _Plan, state: Any) -> None:
    """Every row ``plan`` reads from a replica or a row cache, landed before it runs."""
    # REQ-1661: a MATERIALIZED source this plan reads that has never landed, or has gone stale, is
    # landed before the read -- here, the one seam every surface reaches, so no transport can
    # serve an empty replica the event loop has not filled yet.
    from provisa.federation.query_residency import (
        ensure_rows_resident,
        make_resident,
        pushdown_row_materialize,
    )
    from provisa.transpiler.router import Route

    # REQ-1865: any row-materialize table this plan's predicate resolved a concrete PK bound
    # against is served from the row cache, fetching from source only the missing/stale keys.
    # Runs BEFORE the key-pushdown probe below: a query can have MULTIPLE row_materialize tables
    # in one join, some directly bound (e.g. bench_customer_node's own customer_id predicate) and
    # some reached only via FK (bench_contains_edge) -- the pushdown probe's LEFT-preserved
    # "known" side must already be real data, or a query where EVERY table in the chain is
    # row_materialize would probe an empty replica end to end and always resolve zero keys.
    await ensure_rows_resident(state, plan.pk_bounds, reader_role=plan.role_id)
    # REQ-1865 key pushdown: a row-materialize table reached only through a JOIN (no literal
    # predicate naming it directly, e.g. cypher_cross_engine's bench_contains_edge) has no PK bound
    # for ensure_rows_resident to key off -- narrow its fetch to the keys this query's OTHER,
    # already-resolvable tables actually need. A statement that binds a row-level table neither
    # way was refused when its ENGINE plan was built (REQ-1915, _row_level_bounds), so nothing
    # here copies a whole table.
    # ENGINE-route only: this is a multi-table join concern, and only the ENGINE route has a
    # physical_sql to probe.
    if plan.route == Route.ENGINE and plan.physical_sql is not None:
        await pushdown_row_materialize(
            state,
            plan.physical_tree,
            plan.exec_params,
            reader_role=plan.role_id,
        )
    await make_resident(state, plan)


async def _hold_to_home_region(plan: _Plan, state: Any, *, answered: bool) -> None:
    """REQ-1661: a read its source answers reads no copy, so it neither builds, waits for nor is
    refused for one. What another region decides of a table it is the home of (REQ-1921, REQ-1922)
    is asked where the org has one; and a model not answered yet (``answered``, REQ-2403) is by
    this read, for those after it."""
    # A state made for one org without regions carries none (model_answers reads it so).
    if answered and not getattr(state, "foreign_regions", None):
        return
    from provisa.federation.query_residency import make_resident

    await make_resident(state, plan, from_source=True)


def _past_threshold(plan: _Plan, result: QueryResult) -> bool:
    """Whether ``result`` is a DIRECT probe's (REQ-1224) that holds more rows than are inlined:
    the engine lands the statement's answer instead (:func:`_land_probed`)."""
    if plan.auto_deliver is None or plan.engine_landing is None:
        return False
    return len(result.rows) > plan.auto_deliver.config.threshold


async def _land_probed(plan: _Plan, state: Any) -> QueryResult:
    """Land the answer of a DIRECT read whose probe did not fit (REQ-1224): by the engine, off
    Provisa's heap, from the engine-physical form derived now. The engine reads a source it cannot
    attach from its copy, so what the statement reads is made resident first (REQ-1661), while no
    live permit is held: the build may need the source's only one (REQ-1909)."""
    from typing import cast

    from provisa.executor.redirect import Delivery, deliver
    from provisa.federation.live_concurrency import acquire_plan_permits
    from provisa.federation.query_residency import make_resident

    assert plan.engine_landing is not None
    plan.physical_tree = await plan.engine_landing()
    answers = answers_in_force(state)
    if answers is None or answers.asks_residency(plan):
        await make_resident(state, plan)
    deliv = cast(Delivery, plan.auto_deliver)
    with acquire_plan_permits(state, plan):
        handle = await deliver(
            state,
            plan.physical_tree,
            deliv,
            plan.exec_params or [],
            forced=deliv.over_threshold,  # the request's own threshold, or the operator's
            authorization=plan_authorization(plan),
        )
    return QueryResult(rows=[], column_names=[], redirect=handle)


async def _execute_plan_in_org(plan: _Plan, state: Any) -> QueryResult:  # REQ-027, REQ-028
    # REQ-1448: the shard this org queries may have had its node released while idle. Waking it HERE
    # — before the terminal, not inside the executor's retry loop — is what makes a cold start
    # survivable: a node is ~2-4min to provision and the retry budget is 30s, so a query that
    # discovers the absence at dispatch time could never wait it out. This is also the one seam every
    # surface reaches, so no protocol server needs a wake of its own.
    from provisa.federation.engine_wake import (
        dispatch_recovering_lost_coordinator,
        ensure_engine_awake,
    )

    # REQ-2403: an engine that is this process is neither woken nor recovered, and a plan whose
    # tables are all read live here waits on no replica: the model answers both. A plan its source
    # answers reads no replica, whatever its tables have: its route says so, before any is asked.
    _answers = answers_in_force(state)
    _wakes = _answers is None or _answers.wakes
    if _wakes:
        await ensure_engine_awake(state)
    if plan.reads_its_source:
        await _hold_to_home_region(plan, state, answered=_answers is not None)
    elif _answers is None or _answers.asks_residency(plan):
        await have_resident(plan, state)
    # REQ-1897: the one response cache, at the chokepoint every surface that reaches it shares: a
    # hit is served without touching the engine -- with the same audit row and tier/egress
    # accounting a live execution would have written, not a silent skip.
    cached_result = await check_response_cache(plan, state)
    if cached_result is not None:
        return cached_result
    _t0 = _time.perf_counter()
    # REQ-074/REQ-1386: one audit row per executed statement, with the terminal's real outcome —
    # written here rather than in each transport, so no surface can omit it.
    from provisa.audit.context import statement_running
    from provisa.audit.pipeline import failed_status
    from provisa.federation.live_concurrency import acquire_plan_permits

    try:
        # REQ-1909: a capped source this plan reads live is held to its concurrency cap for the
        # whole execution; acquiring fails the statement (audited below) once the deadline passes.
        # REQ-1386: a step it governs and runs there (a kept write's reads) is refused as it is.
        with acquire_plan_permits(state, plan), statement_running():
            # REQ-1448: a dial that reached nothing can mean the coordinator moved while this
            # process held its address. Only re-resolving says which, and only a shard that
            # actually moved earns the second dispatch — the executor's own retries cannot help
            # here, because they rebuild the connection at the same dead address.
            # REQ-1459: or that an isolated org's own coordinator died; it is recovered, the
            # terminal rebound to it and the org's catalogs reissued there before the redispatch.
            result = (
                await dispatch_recovering_lost_coordinator(
                    state, lambda: _run_plan_terminal(plan, state)
                )
                if _wakes
                else await _run_plan_terminal(plan, state)
            )
        if _past_threshold(plan, result):
            result = (
                await dispatch_recovering_lost_coordinator(state, lambda: _land_probed(plan, state))
                if _wakes
                else await _land_probed(plan, state)
            )
    except Exception as exc:
        # REQ-1044: the engine kills a query that breached a scan-side ceiling with its own
        # EXCEEDED_* error, which says nothing about the customer's plan. Restate it as the tier
        # boundary it is — 402, not 500 — and audit it as such.
        from provisa.executor.redirect import DeliveryFailed

        # A ceiling kill during a delivery's CTAS is that kill: judged on the engine's own error.
        engine_exc = exc.cause if isinstance(exc, DeliveryFailed) else exc
        tier_error = _translate_tier_error(plan, engine_exc)
        if tier_error is not None:
            await finalize_audit(plan, 402, state)
            raise tier_error from exc
        # REQ-1965: a float element that is not a finite number is refused by the backend that
        # was asked to write it as JSON, under the rule's name; restated as that refusal.
        from provisa.core.json_refusal import non_finite_refusal

        not_json = non_finite_refusal(engine_exc)
        if not_json is not None:
            await finalize_audit(plan, 422, state)
            raise not_json from exc
        await finalize_audit(plan, failed_status(engine_exc), state)  # REQ-1386: refused, 403
        raise
    try:
        result = _apply_output_cap(plan, result)
    except Exception:
        # REQ-1044/REQ-1454: an egress rejection is an OUTCOME of this statement, not an absence of
        # one. It is audited at 402 and metered like any other submitted statement — the shard ran
        # the query to produce the rows it then refused to ship, and a rejection that recorded
        # nothing would leave the customer's own audit log unable to explain the error they saw.
        await finalize_audit(plan, 402, state)
        raise
    plan.row_count = len(result.rows)
    # REQ-1949: whether the row limit cut this answer is settled before the statement is
    # recorded and before the answer is kept -- the audit row says what the caller was given
    # (finalize_audit), and a warned answer is never stored as the statement's answer
    # (_cache_tee), so every repeat of a cut read is read, checked and says so again; an answer
    # that is stored was whole.
    await _warn_if_cut(plan, result, state)
    await finalize_audit(plan, 200, state)
    # REQ-1897: what is kept is the answer, so a hit -- answered above -- computes nothing again.
    result = await _rows_computed(plan, result, state)
    # REQ-1897: the buffered chokepoint writes its row result to the raw-SQL namespace.
    await store_executed_result(plan, state, result)
    # REQ-1517: record this statement against the request's stats accumulator (opt-in via
    # X-Provisa-Stats) from the PLAN, at the one terminal every raw-SQL surface reaches — so the
    # route, the source and the execution DAG a surface reports are the ones that actually ran.
    # A no-op when the caller did not ask for stats.
    from provisa.executor.plan_stats import record_plan_execution
    from provisa.otel_compat import annotate_request

    annotate_request(db__row_count=len(result.rows))  # REQ-1910
    record_plan_execution(
        plan, state, rows=len(result.rows), elapsed_ms=(_time.perf_counter() - _t0) * 1000
    )
    return result


def _translate_tier_error(plan: _Plan, exc: BaseException) -> Exception | None:
    """The tier restatement of an engine-side ceiling kill, or None when ``exc`` is unrelated."""
    if plan.tier_caps is None or plan.tier_plan is None:
        return None
    from provisa.core.commerce import translate_engine_error

    return translate_engine_error(exc, plan.tier_caps, plan.tier_plan)


def _apply_output_cap(plan: _Plan, result: QueryResult) -> QueryResult:
    """Bound the result at the tier's egress ceiling (REQ-1044) — a rejection, never a truncation."""
    if plan.tier_caps is None or plan.tier_plan is None:
        return result
    from provisa.core.commerce import enforce_output_cap

    return enforce_output_cap(result, plan.tier_caps, plan.tier_plan)


def _response_cache_org_id(state: Any) -> str | None:
    """The acting org for cache key/entry prefixing (REQ-595) -- same resolution `_attach_tier_caps`
    uses, so a cache entry a plan can write is one that same org's later plans can read back."""
    from provisa.cache.tenancy import cache_tenant

    return cache_tenant(state)


def _response_cache_key(plan: _Plan, *, wire_formats: list[int] | None) -> str | None:
    """This plan's raw-SQL cache key (REQ-1897), or ``None`` when it is not cacheable at all.
    ``wire_formats`` selects a passthrough ``pg_datarows`` entry (None: a decoded entry).

    The resolved identity is already baked into the governed ``plan.sql``/``plan.exec_params``, so
    the one residual fail-closed gate is a governed SQL string that itself depends on unresolved
    session state (REQ-866's ``current_setting(`` check). A plan with no governed role is not
    cacheable.
    """
    if not _cacheable(plan) or plan.role_id is None:  # (role_id: narrowed for the type checker)
        return None
    # The planner's plans carry their route-independent identity (see ``_Plan.cache_sql``); a plan
    # built elsewhere is identified by the statement it executes.
    if plan.cache_sql is not None:
        sql, params = plan.cache_sql, plan.cache_params or []
    else:
        sql, params = plan.sql, plan.exec_params or []
    travel = plan.cache_travel
    return _raw_cache_key(
        sql,
        params,
        plan.role_id,
        wire_formats,
        plan.cache_as_of if travel is None else travel.default,
        plan.cache_zone,
        None if travel is None else travel.by_alias,
        _computed_of(plan.embedded, plan.columns),
    )


def _cacheable(plan: _Plan) -> bool:
    """Whether ``plan``'s answer may be kept at all (:func:`_response_cache_key`'s first gate)."""
    return bool(
        plan.cache_opt_in and plan.response_cacheable and plan.role_id is not None and plan.sql
    )


def _may_read_response_cache(plan: _Plan, state: Any, wire_formats: list[int] | None) -> bool:
    """Whether :func:`_read_response_cache` may find an entry for ``plan``: decided on this thread,
    so a statement that never reads the cache -- one that does not opt in (REQ-544) -- dispatches
    no read to the terminal's loop (REQ-2403)."""
    if plan.cache_hit is not None:
        return True
    if _entry_kind(wire_formats) in plan.cache_missed:
        return False
    return state.response_cache_store.stores_results and _cacheable(plan)


def _raw_cache_key(
    sql: str,
    params: list,
    role_id: str,
    wire_formats: list[int] | None,
    as_of: str | None = None,
    zone: str | None = None,
    travel: Mapping[str, str] | None = None,
    computed: list[Any] | None = None,
) -> str | None:
    """The raw-SQL namespace key for governed ``sql``, what is computed of its rows
    (:func:`_computed_of`), its bound values, the request's as-of, the
    times its references say their own at (``travel``, REQ-1163), the reader's entitlement mask
    (REQ-2219) and the zone it is answered in (REQ-2171), or None when the text depends on
    unresolved session state (REQ-866)."""
    from provisa.api.app import state
    from provisa.cache.key import is_cacheable, raw_sql_cache_key
    from provisa.entitlements.runtime import current_mask_hash

    cacheable, _ = is_cacheable(sql)
    if not cacheable:
        return None
    from provisa.compiler import temp_tables

    # REQ-615, REQ-2176: a statement read in a session holding temporary tables -- a principal's
    # graph session included -- is the session's own as its tables stand: keyed by the session and
    # its generation, so a change to them never serves an earlier answer.
    return raw_sql_cache_key(
        sql,
        params,
        role_id,
        wire_formats=wire_formats,
        as_of=as_of,
        travel=travel,
        session=temp_tables.slot_key(),
        mask_hash=current_mask_hash(state, role_id),  # REQ-2219
        zone=zone,
        computed=computed,
    )


def _entry_kind(wire_formats: list[int] | None) -> tuple[int, ...] | None:
    return None if wire_formats is None else tuple(wire_formats)


def _computed_of(embedded: Any, columns: Any) -> list[Any]:  # REQ-1897
    """What is computed of a statement's rows once they are read, for its entry's key: its governed
    text no longer says it -- an ``embed()`` of rows (REQ-2002) is folded to the texts it embeds, a
    column transform (REQ-2131) to its input columns -- so an answer of one would be another's."""
    computed: list[Any] = []
    if embedded is not None and embedded.rows:
        # Its models as they are registered and as its audit record names them, with the version a
        # provider reports: an answer one gave is not the answer of the model as changed since.
        models = [dataclasses.asdict(m) for m in embedded.models]
        rows = [[r.position, r.model] for r in embedded.rows]
        computed.append(["embed", rows, models, embedded.audit])
    if columns is not None:
        computed.append(["columns", [[c.command, c.inputs, c.outputs] for c in columns.calls]])
    return computed


async def _cached_before_routing(
    state: Any,
    *,
    sql: str,
    computed: list[Any],
    params: list | None,
    role_id: str,
    cache_hint: CacheHint,
    wire_formats: list[int] | None,
    travel: Any,
    pre_keyed: Callable[[tuple], None] | None = None,
) -> tuple[tuple[list[int] | None, Any] | None, tuple[tuple[int, ...] | None, ...]]:
    """The response-cache read made BEFORE routing (REQ-1897, amended 2026-10-01): the entry for
    governed ``sql`` + ``params`` + role, read at ``travel``'s times (REQ-1163), and the kinds
    looked for and not found.

    The key needs nothing routing produces, so an opted-in request is answered here and never
    lowered, optimized, routed or prepared for residency. ``wire_formats`` — pgwire's result
    format codes — adds the passthrough ``pg_datarows`` entry for those codes, tried first as
    the terminal tries it first; the decoded entry any surface can serve is tried next. A request
    that did not opt in, or a store that keeps nothing, reads nothing."""
    store = state.response_cache_store  # always set (NoopCacheStore when caching is off)
    if not cache_hint.opt_in or not store.stores_results:
        return None, ()
    from provisa.cache.middleware import check_cache

    org_id = _response_cache_org_id(state)
    keys: list[tuple[list[int] | None, str]] = []
    for formats in [wire_formats, None] if wire_formats is not None else [None]:
        key = _raw_cache_key(
            sql,
            params or [],
            role_id,
            formats,
            travel.default,
            zone_cache_key(),
            travel.by_alias,
            computed,
        )
        if key is None:
            return None, ()
        keys.append((formats, key))
    if pre_keyed is not None:
        # REQ-1897 (REQUEST PRE-KEY): the request's pre-key now names these keys.
        pre_keyed(tuple(keys))
    missed: list[tuple[int, ...] | None] = []
    for formats, key in keys:
        cached = await check_cache(store, key, org_id)
        if cached is not None:
            return (formats, cached), tuple(missed)
        missed.append(_entry_kind(formats))
    return None, tuple(missed)


@dataclass(frozen=True)
class _PreKeyed:  # REQ-1897 (amended 2026-11-23, REQUEST PRE-KEY)
    """What a request's pre-key holds (``request_prekey``): the response-cache keys its first
    compile produced, in the order that compile looked them up, and what a Route.CACHE plan of it
    carries -- so a repeat reads the entry and is served without being governed or routed. The
    audit record is opened per request from the statement's parse and governance context, as the
    full path opens it."""

    keys: tuple[tuple[list[int] | None, str], ...]
    audit_text: str
    parsed: Any
    gov_ctx: Any
    memo: dict[str, Any]
    span_sql: str
    governed_sql: str
    params: list | None
    table_ids: tuple[int, ...]
    # The tables its answer is kept by (_Plan.cache_table_ids).
    cache_table_ids: tuple[int, ...] | None
    cache_hint: CacheHint
    sources: frozenset[str]
    semantic_sql: str | None
    travel: Any
    result_shape: _KeptResultShape
    ctx: Any
    # The session variables the governed statement reads (_Plan.session_read).
    session_read: frozenset[str]
    # What else its plan says, as the full path's does: whether its role's callers share it
    # (_Plan.shared), the row and list limits it was bounded at, and what is computed of its rows
    # once read.
    shared: bool
    bounds: tuple[Any, Any]
    embedded: Any
    columns: Any


def _pre_key_recorder(pending: Any, **entry: Any) -> Callable[[tuple], None] | None:
    """What records ``entry`` under the request's pre-key once its cache keys are known, or None
    when no pre-key is bound for this request."""
    if pending is None:
        return None

    def record(keys: tuple) -> None:
        pending.keep(_PreKeyed(keys=keys, **entry))

    return record


async def _pre_keyed_plan(pending: Any, state: Any, role_id: str) -> _Plan | None:
    """The Route.CACHE plan of a request whose pre-key names a live response-cache entry, or None
    (no pre-key, its anchors replaced, or the entry gone): the caller then plans it in full."""
    kept = pending.cached()
    if not isinstance(kept, _PreKeyed):
        return None
    if await _models_changed(kept.embedded, state) is not None:
        return None  # REQ-2002: it is governed with them as they are now
    # REQ-2253: asked per call, of an answer already kept too: the selection is not in the key.
    from provisa.audit.pipeline import write_refusals_recorded
    from provisa.security.selected_domains import refuse_outside

    with write_refusals_recorded(kept.audit_text, role_id, kept.parsed, kept.gov_ctx, state):
        refuse_outside(state, kept.table_ids)  # REQ-1386
    from provisa.audit.pipeline import begin_audit
    from provisa.cache.middleware import check_cache

    store = state.response_cache_store
    if not store.stores_results:
        return None
    org_id = _response_cache_org_id(state)
    for formats, key in kept.keys:
        cached = await check_cache(store, key, org_id)
        if cached is None:
            continue
        # REQ-1910: resolved per execution, as on the full path.
        await resolve_trace_scope(state, role_id, hint=kept.cache_hint.debug_trace)
        audit = begin_audit(kept.audit_text, role_id, kept.parsed, kept.gov_ctx, state.model_stamp)
        return _cached_plan(
            governed_sql=kept.governed_sql,
            params=kept.params,
            role_id=role_id,
            table_ids=kept.table_ids,
            cache_table_ids=kept.cache_table_ids,
            cache_hint=kept.cache_hint,
            hit=(formats, cached),
            audit=audit,
            span_attrs=_kept_span_attrs(kept.memo, kept.span_sql, role_id, kept.audit_text, audit),
            sources=kept.sources,
            semantic_sql=kept.semantic_sql,
            travel=kept.travel,
            result_shape=kept.result_shape,
            ctx=kept.ctx,
            session_read=kept.session_read,
            shared=kept.shared,
            bounds=kept.bounds,
            embedded=kept.embedded,
            columns=kept.columns,
            # REQ-203: a request is pre-keyed only while no approval hook is set
            # (``_asks_approval``), so none was asked for it.
            approval_asked=False,
        )
    return None


def _cached_sources(
    memo: dict[str, Any], governed_tree: Any, gov_ctx: Any, ctx: Any
) -> frozenset[str]:
    """The sources a cached answer of the governed statement was read from, for its audit record
    (REQ-074): those of the tables it reads, kept with it in ``memo``. Never what a route of it
    found: a route drops the source of a table it reads inline, and none may have been taken
    here, the entry being another worker's."""
    from provisa.compiler.stage2 import extract_sources

    sources = memo.get(_CACHED_SOURCES)
    if sources is None:
        sources = memo[_CACHED_SOURCES] = frozenset(extract_sources(governed_tree, gov_ctx, ctx))
    return sources


def _cached_plan(
    *,
    governed_sql: str,
    params: list | None,
    role_id: str,
    table_ids: tuple[int, ...],
    cache_table_ids: tuple[int, ...] | None,
    cache_hint: CacheHint,
    hit: tuple[list[int] | None, Any] | None,
    audit: PendingAudit | None,
    span_attrs: dict[str, str] | None,
    sources: frozenset[str],
    semantic_sql: str | None,
    travel: Any,
    result_shape: _KeptResultShape,
    ctx: Any,
    session_read: frozenset[str],
    shared: bool,
    bounds: tuple[Any, Any],
    embedded: Any,
    columns: Any,
    approval_asked: bool,
) -> _Plan:
    """The plan of a request answered from the response cache before routing: it names no source
    and carries no executable statement — only what its terminal needs to serve, account and
    audit the entry (REQ-865: the cache is a route). It carries the statement's result shape,
    which types the entry as the miss's read typed it (REQ-1961). ``hit`` None: its entry is not
    looked for yet (``_Plan.route_when_missed``)."""
    from provisa.transpiler.router import Route

    # REQ-544, REQ-1366: only an opted-in read is answered from the cache, and its answer is kept
    # by every table the governed statement reads (_kept_by) -- the tables it reads (_read_by).
    assert cache_table_ids is not None, "a cached answer of a read that did not opt in"
    return _Plan(
        route=Route.CACHE,
        approval_asked=approval_asked,
        session_read=session_read,
        shared=shared,
        row_limit=bounds[0],
        list_limit=bounds[1],
        embedded=embedded,
        columns=columns,
        sql=governed_sql,
        result_shape=result_shape,
        ctx=ctx,
        source_id="",
        dialect="",
        exec_params=params,
        semantic_sql=semantic_sql,
        span_attrs=span_attrs,
        audit=audit,
        stamp=_mint_stamp(),  # governed-provenance: minted at the top of the pipeline
        sources=sources,
        route_reason="served from the response cache",
        response_cacheable=True,
        role_id=role_id,
        table_ids=table_ids,
        cache_table_ids=cache_table_ids,
        read_table_ids=cache_table_ids,
        cache_opt_in=True,
        cache_ttl=cache_hint.ttl,
        cache_sql=governed_sql,
        cache_params=list(params or []),
        cache_as_of=travel.single(),
        cache_travel=travel,
        cache_zone=zone_cache_key(),  # REQ-2171: held, as the entry is written after the drain
        cache_hit=hit,
    )


def _kept_by(
    cache_hint: CacheHint, table_ids: tuple[int, ...], governed_tree: Any, gov_ctx: Any
) -> tuple[int, ...] | None:  # REQ-544, REQ-1366
    """The registered tables an opted-in read's answer is kept by: the statement's own and every
    table the governed statement reads, a row rule's included (``stage2.read_table_ids``, as
    routing counts them). None when the request did not opt in: no answer of it is kept."""
    if not cache_hint.opt_in:
        return None
    return _read_by(table_ids, governed_tree, gov_ctx)


def _read_by(
    table_ids: tuple[int, ...], governed_tree: Any, gov_ctx: Any
) -> tuple[int, ...]:  # REQ-1366
    """Every registered table the governed statement reads: the statement's own (``table_ids``)
    and each a row rule reads (``stage2.read_table_ids``), in that order -- the set routing,
    residency, live caps and an opted-in answer's keeping all count."""
    from provisa.compiler.stage2 import read_table_ids

    return tuple(dict.fromkeys((*table_ids, *read_table_ids(governed_tree, gov_ctx))))


def _kept_read_by(
    memo: dict[str, Any], table_ids: tuple[int, ...], governed_tree: Any, gov_ctx: Any
) -> tuple[int, ...]:
    """:func:`_read_by`, kept in the governed statement's ``memo`` for that tree and governance
    (REQ-2403): a repeat does not walk the tree again."""
    held = memo.get("read_by")
    if (
        held is not None
        and held[0] is governed_tree
        and held[1] is gov_ctx
        and held[2] == table_ids
    ):
        return held[3]
    ids = _read_by(table_ids, governed_tree, gov_ctx)
    memo["read_by"] = (governed_tree, gov_ctx, table_ids, ids)
    return ids


def _response_cache_policy(plan: _Plan, state: Any) -> tuple[int, set[int]] | None:
    """(ttl, table_ids) for storing this OPTED-IN plan's result, or None when the operator's
    settings do not permit caching it.

    The operator's resolution (``resolve_policy`` with no query TTL, REQ-544) for EVERY table the
    statement reads is the permission: any table whose source disables caching, or whose TTL
    resolves to 0, keeps the result out (``opt_in_ttl``). Permitted, the entry lives the
    request's own ``cache_ttl`` if it chose one, else the shortest operator TTL, and is indexed
    under every table so any table's invalidation drops it. Absent per-source/per-table settings
    mean "inherit" (source enabled, TTL from the next level) — REQ-544's resolution order."""
    from provisa.cache.policy import opt_in_ttl, resolve_policy

    from provisa.compiler.stage2 import table_sources

    # REQ-1366: every table the governed statement reads, a row rule's included -- set by the
    # planner on every opted-in plan (_kept_by), which _response_cache_key gates on.
    assert plan.cache_table_ids is not None, "an opted-in plan without the tables it is kept by"
    table_ids = set(plan.cache_table_ids)
    # The role's compilation context is what governance resolved these table ids against, so it
    # names each one's source: a table of the role's surface and a table only a rule reads alike.
    # Set with ``response_cacheable``, which _response_cache_key gates on.
    assert plan.ctx is not None
    source_of = table_sources(plan.ctx)
    ttls: list[int] = []
    for table_id in table_ids:
        source_settings = state.source_cache.get(source_of[table_id], {})
        _, ttl = resolve_policy(
            stable_id=None,
            cache_ttl=None,
            default_ttl=state.response_cache_default_ttl,
            source_cache_enabled=source_settings.get("cache_enabled", True),
            source_cache_ttl=source_settings.get("cache_ttl"),
            table_cache_ttl=state.table_cache.get(table_id),
        )
        ttls.append(ttl)
    if not ttls:
        _, ttl = resolve_policy(None, None, default_ttl=state.response_cache_default_ttl)
        ttls.append(ttl)
    ttl = opt_in_ttl(plan.cache_ttl, ttls)
    from provisa.core.cache_ttl import NEVER_EXPIRES

    return None if ttl <= 0 and ttl != NEVER_EXPIRES else (ttl, table_ids)


def _response_cache_bound() -> int:
    """The most rows a raw-SQL entry may hold: the org's large-result threshold (REQ-1224's
    inline-vs-redirect line, ``RedirectConfig.threshold``) — a result a buffered transport would
    not inline is not one the cache holds in memory either. A GraphQL answer is not bounded by it
    (REQ-2399): it is kept as parts in the store, bounded only by the store's maxmemory."""
    from provisa.executor.redirect import RedirectConfig

    return RedirectConfig.from_env().threshold


async def _read_response_cache(
    plan: _Plan, state: Any, *, wire_formats: list[int] | None
) -> tuple[Any, Any] | None:
    """The raw-SQL entry for this plan — ``(entry, stored)``, the entry a ``raw_sql.CacheEntry``
    — or None on a MISS.
    ``stored`` is the store's own record of the entry (``cache.store.CachedResult``): its age is
    what a surface reports beside a HIT (REQ-536)."""
    from provisa.cache.middleware import check_cache, decode_cached_result

    if plan.cache_hit is not None:
        # Read before routing (see _cached_before_routing): served as the kind it was read as.
        held_formats, cached = plan.cache_hit
        if held_formats != wire_formats:
            return None
        return decode_cached_result(cached), cached
    if _entry_kind(wire_formats) in plan.cache_missed:
        return None  # the planner looked for this kind before routing: a MISS, not read again
    ck = _response_cache_key(plan, wire_formats=wire_formats)
    if ck is None or not state.response_cache_store.stores_results:
        return None

    # AppState always holds a store (NoopCacheStore when caching is off, app.py).
    cached = await check_cache(state.response_cache_store, ck, _response_cache_org_id(state))
    if cached is None:
        return None
    return decode_cached_result(cached), cached


async def _account_cache_hit(
    plan: _Plan, state: Any, result: QueryResult, stored: Any
) -> QueryResult:
    """A HIT is served without touching the engine, but is NOT a skipped statement: the same
    egress-cap (REQ-1044) and audit (REQ-074/REQ-1386) accounting a live execution has, in the same
    order. The result names the entry it was served from (REQ-536)."""
    try:
        result = _apply_output_cap(plan, result)
    except Exception:
        await finalize_audit(plan, 402, state, cache_hit=True, cache_entry=stored)
        raise
    result.cache_entry = stored
    # An Arrow hit is counted from its table: its rows are built only for a consumer of rows.
    held = result.table if isinstance(result, ArrowResult) else None
    plan.row_count = held.num_rows if held is not None else len(result.rows)
    await finalize_audit(plan, 200, state, cache_hit=True, cache_entry=stored)
    from provisa.otel_compat import annotate_request

    annotate_request(db__row_count=plan.row_count)  # REQ-1910: as the live chokepoint does
    return result


async def check_response_cache(plan: _Plan, state: Any) -> QueryResult | None:  # REQ-1897
    """Cache-HIT short circuit for every row terminal a plan reaches (REQ-1897): the chokepoint,
    and the streaming terminals in ``provisa/api/flight/server.py`` (Cypher), ``provisa/grpc/
    server.py`` and ``provisa/pgwire/server.py`` that bypass it. Returns ``None`` on a MISS or when
    the plan is not cacheable (REQ-866 fail-closed) -- the caller then runs the plan as usual.
    An ``arrow`` entry is served as the Arrow result it holds (``raw_sql.entry_as_result``);
    another kind raises."""
    hit = await _read_response_cache(plan, state, wire_formats=None)
    if hit is None:
        return None
    from provisa.cache.raw_sql import entry_as_result

    entry, stored = hit
    return await _account_cache_hit(plan, state, entry_as_result(entry), stored)


async def cached_result(plan: _Plan, state: Any) -> QueryResult:  # REQ-1897
    """The result of a Route.CACHE plan — the entry its planner read before routing, accounted
    and audited like any hit: decoded rows, or the raw DataRow replay when the entry is the
    passthrough one read for the client's format codes."""
    if plan.cache_hit is None:
        raise RuntimeError("cached_result: the plan was not answered from the response cache")
    formats = plan.cache_hit[0]
    result = await (
        check_response_cache(plan, state)
        if formats is None
        else check_response_cache_datarows(plan, state, formats)
    )
    assert result is not None  # the held entry is served as the kind it was read as
    return result


async def check_response_cache_arrow(plan: _Plan, state: Any) -> Any | None:  # REQ-1897
    """Flight SQL's Arrow-native HIT: the entry as the ``pyarrow.Table`` Flight serves, its
    stored batches typed as Flight's miss types them (``raw_sql.entry_as_arrow``), accounted
    exactly like :func:`check_response_cache`. None on a MISS."""
    hit = await _read_response_cache(plan, state, wire_formats=None)
    if hit is None:
        return None
    from provisa.cache.raw_sql import entry_as_arrow, entry_as_result

    entry, stored = hit
    await _account_cache_hit(plan, state, entry_as_result(entry), stored)
    # REQ-1961: typed by the statement's result shape, as the miss's stream is.
    shape = None if plan.result_shape is None else await plan.result_shape()
    return entry_as_arrow(entry, shape)


async def check_response_cache_datarows(  # REQ-1897
    plan: _Plan, state: Any, wire_formats: list[int]
) -> QueryResult | None:
    """pgwire passthrough's HIT: the ``pg_datarows`` entry written for these client format codes,
    replayed as the raw DataRow messages the miss forwarded — pgwire skips decode for them exactly
    as it did on the miss. Accounted like :func:`check_response_cache`. None on a MISS."""
    hit = await _read_response_cache(plan, state, wire_formats=wire_formats)
    if hit is None:
        return None
    from provisa.cache.raw_sql import entry_as_datarows

    entry, stored = hit
    return await _account_cache_hit(plan, state, entry_as_datarows(entry, wire_formats), stored)


def _cache_tee(plan: _Plan, state: Any, run: Any | None, wire_formats: list[int] | None) -> Any:
    if plan.answer_parts:
        return None  # REQ-2399: kept as the answer's parts, with no row bound (cache.parts)
    if plan.warnings or plan.no_rows_yet:
        return None  # a warned answer (one cut short) is never stored as the statement's answer
    ck = _response_cache_key(plan, wire_formats=wire_formats)
    store = state.response_cache_store  # always set (NoopCacheStore when caching is off)
    if ck is None or not store.stores_results:
        return None  # decided before any stream is wrapped: nothing is buffered
    policy = _response_cache_policy(plan, state)
    if policy is None:
        return None
    from provisa.audit.provenance import read_from
    from provisa.cache.raw_sql import new_tee

    ttl, table_ids = policy
    tee = new_tee(
        store,
        ck,
        _response_cache_org_id(state),
        ttl,
        table_ids,
        _response_cache_bound(),
        run,
        functools.partial(read_from, plan),  # REQ-1920: kept in the entry, for a hit's record
    )
    if plan.row_limit is not None:
        # REQ-1949: a stream cut at its row limit is not kept as the statement's answer -- the
        # same rule a buffered answer is held to above (a warned answer is never stored).
        tee.whole = functools.partial(_stream_answer_whole, plan)
    return tee


def response_cache_tee(plan: _Plan, state: Any, run: Any | None) -> Any | None:  # REQ-1897
    """The write-through tee a streaming terminal wraps its DECODED result in
    (``raw_sql.ResponseCacheTee``), or None when this plan's result is not cacheable (no key, no
    store, or policy TTL 0) — the terminal then streams unwrapped. ``run`` runs the store coroutine
    on the terminal's own loop (None for a terminal already on it, which awaits ``tee.commit()``
    after the drain)."""
    return _cache_tee(plan, state, run, None)


def serve_stream_through_cache(  # REQ-1897
    plan: _Plan,
    state: Any,
    *,
    run: Any,
    open_rows: Any,
    check_rows: bool,
    passthrough: tuple[list[int], Any] | None,
) -> Any:
    """The one read/write-through for a synchronous streaming terminal (pgwire's ENGINE sink and
    DIRECT streams, Flight's DIRECT stream), keeping each hit on the path shape its miss took.

    ``passthrough`` — ``(client format codes, open)`` when the terminal may forward a Postgres
    source's raw DataRow bytes (REQ-1863): a ``pg_datarows`` HIT is replayed undecoded; on a MISS
    the passthrough stream is teed into a ``pg_datarows`` entry. A ``PassthroughError`` (the fast
    path declined) falls through to the decoded path, exactly as before caching. The decoded path
    serves a ``rows``/``arrow_ipc`` HIT when ``check_rows`` (False where the terminal already
    checked, e.g. pgwire's ENGINE route inside its residency dispatch), else runs ``open_rows()``
    teed into a ``rows`` entry. ``run`` runs a coroutine on the terminal's loop. With caching
    disabled (a store that keeps nothing) no read is dispatched and nothing is wrapped."""
    from provisa.federation.live_concurrency import acquire_plan_permits

    plan.loop_run = run  # REQ-1949: what the check at the end of a source stream is run with
    caching = state.response_cache_store.stores_results
    permits = None  # REQ-1909: taken on the first live open, held until the stream ends
    if passthrough is not None and plan.columns is None:
        # (A plan's column transforms change its rows' values: its source's DataRows are not the
        # answer, so it is served decoded.)
        wire_formats, open_passthrough = passthrough
        if caching and _may_read_response_cache(plan, state, wire_formats):
            replay = run(check_response_cache_datarows(plan, state, wire_formats))
            if replay is not None:
                return replay
        from provisa.pgwire.pg_passthrough import PassthroughError

        permits = acquire_plan_permits(state, plan)
        stream = None
        # REQ-1910: the forward is the read's execute stage. A declined one is no error of the
        # request and carries no statement: the decoded read below is the stage that does.
        with _stage(_tracer, "postgres.passthrough", name="execute") as span:
            try:
                stream = open_passthrough()
            except PassthroughError:
                log.debug("[PGWIRE] passthrough declined; decoded path", exc_info=True)
            except BaseException:
                permits.release()
                raise
            else:
                span.set_attribute("db.system", "postgres")
                span.set_attribute("db.statement", _forwarded_text(plan)[:1000])
        if stream is not None:
            tee = _cache_tee(plan, state, run, wire_formats)
            stream = stream if tee is None else tee.datarows(stream, wire_formats)
            return permits.wrap_stream(stream)
    if check_rows and caching and _may_read_response_cache(plan, state, None):
        hit = run(check_response_cache(plan, state))
        if hit is not None:
            if permits is not None:
                permits.release()
            return hit
    if permits is None:
        permits = acquire_plan_permits(state, plan)
    try:
        stream = open_rows()
    except BaseException:
        permits.release()
        raise
    if plan.columns is not None:
        from provisa.codesource.columns_fold import apply as _apply_columns

        # REQ-2131: each call's input columns become its outputs as the rows stream through the
        # source's workers, each answered batch passed on at once -- the answer is never waited
        # for whole, and what is kept and counted at the stream's end is the transformed rows.
        try:
            stream = run(_apply_columns(stream, plan.columns.calls, state))
        except BaseException:
            stream.close()
            permits.release()
            raise
    tee = response_cache_tee(plan, state, run=run)
    return permits.wrap_stream(stream if tee is None else tee.rows(stream))


def _forwarded_text(plan: _Plan) -> str:
    """The statement a raw forward runs (REQ-1863): the engine's physical statement on the ENGINE
    route, the source's on the DIRECT route, as pgwire hands each to its passthrough."""
    from provisa.transpiler.router import Route

    if plan.route == Route.ENGINE:
        assert plan.physical_sql is not None, "an ENGINE plan without its physical statement"
        return plan.physical_sql
    return plan.sql


async def serve_buffered_through_cache(  # REQ-1897
    plan: _Plan, state: Any, execute: Any
) -> QueryResult:
    """A buffered terminal's read/write-through in ONE coroutine (one loop dispatch, REQ-1887):
    the decoded HIT, else ``await execute()`` stored exactly as the chokepoint stores its result."""
    hit = await check_response_cache(plan, state)
    if hit is not None:
        return hit
    from provisa.federation.live_concurrency import acquire_plan_permits

    with acquire_plan_permits(state, plan):  # REQ-1909: held for the whole buffered execution
        result = await execute()
    await _warn_if_cut(plan, result, state)  # REQ-1949: before it is kept, as at the chokepoint
    await store_executed_result(plan, state, result)
    return result


async def store_executed_result(plan: _Plan, state: Any, result: QueryResult) -> None:
    """The chokepoint's write: a buffered row result goes through the same tee (bound, policy,
    namespace) as every streaming terminal's."""
    if result.redirect is not None:
        return  # a sink handle, not rows
    tee = response_cache_tee(plan, state, run=None)
    if tee is None:
        return
    tee.result(result)
    await tee.commit()


@dataclass
class PlanRows:  # REQ-2399
    """A read's rows as its cursor gives them: its columns, then its batches, each pulled only
    when the one before it has been taken: Python rows, or a PostgreSQL read's as libpq holds them
    (``PgRows``). Its audit row is written when the batches end."""

    column_names: list[str]
    column_types: list[str] | None
    batches: AsyncIterator[Sequence[tuple]]
    # DirectResultStream.libpq_columns, on the DIRECT route.
    libpq_columns: list[tuple[int, Any]] | None = None


async def govern_graphql_stream(  # REQ-2399, REQ-1224
    statement: EntryStatement, role_id: str, **common: Any
) -> _Plan:
    """Governance and routing of one GraphQL root field over HTTP, through the one compiled
    pipeline (:func:`_govern_and_route_compiled`, ``common`` its arguments). Its list streams
    from the cursor at any size: it is not a buffered read, so the REQ-1224 threshold never lands
    it -- only a redirect the request asks for (``deliver``) does. Its answer is kept by the
    response cache as parts (``cache.parts``), of every root field of the request, so no raw-SQL
    entry is read for it before routing and none is written after it: a field that opted in comes
    back governed and not routed (``_Plan.route_when_missed``), and the caller looks for the
    request's answer (REQ-1897) before it has :func:`route_held` route it."""
    plan = await _govern_and_route_compiled(
        statement,
        role_id,
        buffered=False,
        serve_cached=False,
        hold_for_cache=True,
        sdl_joins=True,
        keeps_compiled=True,
        **common,
    )
    plan.answer_parts = True
    return plan


async def route_held(plan: _Plan, state: Any) -> _Plan:  # REQ-1897, REQ-2399
    """The executable plan of a root field :func:`govern_graphql_stream` held for the response
    cache, which does not answer the request; a plan that was not held is it already."""
    if plan.route_when_missed is None:
        return plan
    routed = await plan.route_when_missed()
    routed.answer_parts = True
    return await _capped(routed, state)


def graphql_part_keep(plan: _Plan, state: Any) -> Any:  # REQ-2399
    """How the response cache keeps this GraphQL root's part of an answer (``cache.parts.Keep``:
    the statement's raw-SQL key, the operator's TTL, the tables it reads), or None when the
    request did not opt in or the operator's settings do not permit keeping it. A warned answer
    (one cut short) is never kept as the statement's answer."""
    if plan.warnings or plan.no_rows_yet:
        return None
    key = _response_cache_key(plan, wire_formats=None)
    if key is None or not state.response_cache_store.stores_results:
        return None
    policy = _response_cache_policy(plan, state)
    if policy is None:
        return None
    from provisa.cache.parts import Keep

    ttl, table_ids = policy
    return Keep(key=key, ttl=ttl, table_ids=frozenset(table_ids))


async def open_plan_rows(plan: _Plan, state: Any) -> PlanRows:  # REQ-2399
    """``plan``'s rows read from its cursor, unbuffered: the engine's stream on the ENGINE route,
    the source driver's server-side cursor on the DIRECT route, batch by batch, so no more than
    one batch is held. A route bounded by its own contract (a response-cache hit, an API table, a
    driver with no cursor) is answered by the pipeline terminal. Nothing is landed on a
    threshold: a redirect the request asked for is the materialize stage's (:func:`_execute_plan`)
    and is refused here."""
    from provisa.transpiler.router import Route

    require_governed_plan(plan)  # SECURITY: refuse any plan the top of the pipeline did not mint
    if plan.materialize is not None:
        raise ValueError(
            "open_plan_rows: a redirect the request asked for is landed by _execute_plan, "
            "not streamed"
        )
    if plan.auto_deliver is not None:
        raise ValueError("open_plan_rows: a buffered read's plan is answered by _execute_plan")
    streamable = streams_from_terminal(plan) and plan.temp is None and plan.kept is None
    if plan.cache_hit is None and streamable and plan.route == Route.ENGINE:
        return await _engine_plan_rows(plan, state)
    if (
        plan.cache_hit is None
        and streamable
        and plan.route == Route.DIRECT
        and not plan.writes_tables
        and state.source_pools.has(plan.source_id)
        and state.source_pools.supports_stream(plan.source_id)
    ):
        return await _direct_plan_rows(plan, state)
    result = await _execute_plan(plan, state)
    return PlanRows(list(result.column_names), result.column_types, _held_batches(result))


async def _held_batches(result: QueryResult) -> AsyncIterator[list[tuple]]:
    for batch in result.batches():
        yield batch


@contextlib.asynccontextmanager
async def _org_secrets_bound(plan: _Plan, state: Any) -> AsyncIterator[None]:
    """The org's vault bound while a source is dialled (REQ-1695), as :func:`_execute_plan`
    binds it."""
    if _reads_an_org_secret(plan, state):
        from provisa.core.secrets_store import bound_to_request_org

        async with bound_to_request_org():
            yield
        return
    yield


def _deadline_told_above(plan: _Plan, exc: Exception) -> bool:
    """Whether ``exc`` is the request's deadline ending a read of the engine's stream, which the
    request's own record tells (REQ-2404). The deadline ends the read by cancelling its wait, which
    records no failed read, or, whichever comes first, by an exception: the statement's own, once
    its driver's cancel has ended it, or the one the watchdog raises in the thread, wherever the
    read then is. Each is the one timeout, so none of them records the read. One that says more than
    the time (a replica still building, a source with no place free) is the read's own failure, and
    a statement whose start is in the log gets its outcome all the same (REQ-2410)."""
    from provisa.core import request_deadline as rd

    deadline = rd.current()
    return (
        type(exc) in (TimeoutError, rd.RequestTimedOut, rd.DeadlinePassed)
        and deadline is not None
        and deadline.fired
        and not deadline.ended_early
        and (plan.audit is None or plan.audit.start is None)
    )


async def _engine_plan_rows(plan: _Plan, state: Any) -> PlanRows:
    from provisa.federation.engine_wake import ensure_engine_awake
    from provisa.federation.live_concurrency import acquire_plan_permits
    from provisa.federation.query_residency import prepare_engine_residency

    engine = state.federation_engine
    try:
        if wakes_engine(state):
            await ensure_engine_awake(state)  # REQ-1448
        if not plan.resident:
            await prepare_engine_residency(state, plan)  # REQ-1661/REQ-1865
        statement = engine_statement(plan, engine)
        # An engine that lends takes no session properties (native_backend.execute_sync).
        if (
            plan.tier_caps is None
            and engine.lends(statement, streamed=plan.rows_pulled)
            and not await asyncio.to_thread(engine.names_its_databases, statement)
        ):
            return await _lent_plan_rows(plan, state, statement)
        permits = acquire_plan_permits(state, plan)  # REQ-1909: held until the stream ends
        try:
            handed_failure.raise_for_read()  # REQ-2404
            async with _org_secrets_bound(plan, state):
                stream = await asyncio.to_thread(
                    engine.execute_engine_sync,
                    statement,
                    session_hints=plan.session_hints,
                    authorization=plan_authorization(plan),
                )
        except BaseException:
            permits.release()
            raise
    except Exception as exc:
        if not _deadline_told_above(plan, exc):
            from provisa.audit.pipeline import failed_status

            await finalize_audit(plan, failed_status(exc), state)
        raise
    stream = permits.wrap_stream(stream)
    return PlanRows(
        list(stream.column_names),
        stream.column_types,
        _drained(
            plan,
            state,
            _thread_batches(stream.batches()),
            stream.close,
            told_above=_deadline_told_above,
        ),
    )


async def _lent_plan_rows(plan: _Plan, state: Any, statement: "BoundStatement") -> PlanRows:
    """REQ-2404: an ENGINE read the engine reads on a connection its read pool lends, as a direct
    PostgreSQL read is (``EngineRuntime.lends``): read as :func:`_direct_plan_rows` reads a
    source, so the compiled adapter can keep it. A plan with a tier ceiling, whose stream the
    commercial plugin ends past it (``LivePermits.wrap_stream``), is read by the engine's stream
    instead."""
    from provisa.federation.live_concurrency import acquire_plan_permits

    permits = acquire_plan_permits(state, plan)  # REQ-1909: held until the stream ends
    try:
        handed_failure.raise_for_read()  # REQ-2404
        engine = state.federation_engine
        # REQ-1910: the lent read is the request's execute stage, as the engine's stream is.
        with _stage(_tracer, f"{engine.dialect}.execute", name="execute") as span:
            span.set_attribute("db.system", engine.dialect)
            span.set_attribute("db.statement", statement.text[:1000])
            async with _org_secrets_bound(plan, state):
                cursor = await asyncio.to_thread(
                    engine.execute_engine_lent,
                    statement,
                    authorization=plan_authorization(plan),
                )
    except BaseException as exc:
        permits.release()
        if isinstance(exc, Exception):
            from provisa.audit.pipeline import failed_status

            await finalize_audit(plan, failed_status(exc), state)
        raise

    async def _close() -> None:
        try:
            await cursor.close()
        finally:
            permits.release()

    return PlanRows(
        list(cursor.column_names),
        cursor.column_types,
        _drained(plan, state, _cursor_batches(cursor), _close),
        cursor.libpq_columns,
    )


async def _cursor_batches(cursor: Any) -> AsyncIterator[Sequence[tuple]]:  # REQ-2194
    """The batches of ``cursor``, a ``DirectResultStream``: as libpq holds them (``PgRows``) when
    the encoders read every one of its columns there, so no Python row is built of them; else
    Python rows."""
    from provisa.federation.runtime_support import _STREAM_BATCH_ROWS

    fetch = cursor.fetch if cursor.libpq_columns is None else cursor.fetch_raw
    while batch := await fetch(_STREAM_BATCH_ROWS):
        yield batch


async def _thread_batches(batches: Iterator[list[tuple]]) -> AsyncIterator[list[tuple]]:
    """The engine's synchronous stream, each batch pulled on a worker thread off the loop."""
    while True:
        batch = await asyncio.to_thread(next, batches, None)
        if batch is None:
            return
        yield batch


async def _direct_plan_rows(plan: _Plan, state: Any) -> PlanRows:
    from provisa.federation.live_concurrency import acquire_plan_permits

    permits = acquire_plan_permits(state, plan)  # REQ-1909: held until the stream ends
    try:
        handed_failure.raise_for_read()  # REQ-2404
        assert plan.source_id is not None  # a DIRECT plan names its source
        statement = plan.bound_statement(state.source_pools)
        # REQ-1910: the source's cursor opening is the request's execute stage, as pgwire's
        # (executor.direct.open_direct_stream), with the source's dialect as its db.system.
        with _stage(_tracer, "direct.stream", name="execute") as span:
            span.set_attribute("db.system", plan.dialect)
            span.set_attribute("db.source_id", plan.source_id)
            span.set_attribute("db.statement", statement.text[:1000])
            cursor = await plan.handles(state).open_stream(plan.source_id, statement)
    except BaseException as exc:
        permits.release()
        if isinstance(exc, Exception):
            from provisa.audit.pipeline import failed_status

            await finalize_audit(plan, failed_status(exc), state)
        raise

    async def _close() -> None:
        try:
            await cursor.close()
        finally:
            permits.release()

    return PlanRows(
        list(cursor.column_names),
        cursor.column_types,
        _drained(
            plan, state, _output_capped(plan, permits, cursor, _cursor_batches(cursor)), _close
        ),
        cursor.libpq_columns,
    )


async def _output_capped(
    plan: _Plan, permits: Any, cursor: Any, batches: AsyncIterator[Any]
) -> AsyncIterator[Any]:
    """``batches`` past the plan's output-row tier ceiling (REQ-1044), as every terminal that
    streams a plan is: through its permits' ``wrap_stream``, whose commercial plugin ends the
    stream with the tier refusal at the row past the ceiling. The cursor's batches are async, the
    wrapped stream's synchronous: each batch is handed to the wrapper as it is fetched and taken
    back from it before the next is fetched."""
    if plan.tier_caps is None or plan.tier_plan is None:
        async for batch in batches:
            yield batch
        return
    from provisa.executor.result import StreamingQueryResult

    handed: list[Any] = []

    def _handed() -> Iterator[Any]:
        while True:
            if not handed:
                raise RuntimeError("the output ceiling pulled a batch before it was fetched")
            batch = handed.pop()
            if batch is None:
                return
            yield batch

    capped = permits.wrap_stream(
        StreamingQueryResult(
            _handed(), column_names=list(cursor.column_names), column_types=cursor.column_types
        )
    ).batches()
    try:
        async for batch in batches:
            handed.append(batch)
            yield next(capped)
        handed.append(None)
        for extra in capped:
            raise RuntimeError(f"the output ceiling answered {len(extra)} rows never fetched")
    finally:
        capped.close()


async def _drained(
    plan: _Plan,
    state: Any,
    batches: AsyncIterator[Sequence[tuple]],
    close: Callable[[], Any],
    *,
    told_above: Callable[[_Plan, Exception], bool] = lambda _plan, _exc: False,
) -> AsyncIterator[Sequence[tuple]]:
    """``batches`` passed on as they come; at their end the row limit's cut is settled
    (REQ-1949) and the statement's audit row written (REQ-074/REQ-1386), as at the pipeline
    terminal. ``told_above``: whether a failure is the request's record's to tell, and not the
    statement's. The cursor is closed however the stream ends."""
    delivered = 0
    try:
        try:
            async for batch in batches:
                delivered += len(batch)
                yield batch
        except Exception as exc:
            if not told_above(plan, exc):
                # REQ-1044: a stream ended at its tier ceiling is the tier's refusal (402).
                from provisa.audit.pipeline import failed_status

                await finalize_audit(plan, failed_status(exc), state)
            raise
    finally:
        closed = close()
        if inspect.isawaitable(closed):
            await closed
    plan.row_count = delivered
    await settle_cut_at_stream_end(plan, delivered, state)
    await finalize_audit(plan, 200, state)


async def _after_write(plan: _Plan, state: Any) -> None:
    """What follows a successful write, on every surface, once (REQ-1897): every cached entry
    indexed under the OTHER tables the statement named is dropped (a write that reads them may
    have changed what a cached join shows), and the written table gets the one after-write step
    (:func:`provisa.api.data.table_written.after_table_written` — its cached responses, the
    views over it, its change event and sinks, its replica build, its hot copy)."""
    from provisa.api.data.table_written import after_table_written
    from provisa.cache.tenancy import invalidate_tables

    if plan.written_table_id is None or plan.ctx is None:
        raise RuntimeError(
            "a write plan reached its terminal without the table it wrote or the context it was "
            "governed on"
        )
    written = next(
        (meta for meta in plan.ctx.tables.values() if meta.table_id == plan.written_table_id),
        None,
    )
    if written is None:
        raise RuntimeError(
            f"the written table {plan.written_table_id} is not in role {plan.role_id!r}'s schema"
        )
    others = [tid for tid in plan.table_ids if tid != written.table_id]
    if others:
        await invalidate_tables(state, others)
    await after_table_written(
        state,
        table_id=written.table_id,
        table_name=written.table_name,
        source_id=written.source_id,
    )


async def prepare_residency_and_check_cache(plan: _Plan, state: Any) -> QueryResult | None:
    # REQ-1887, REQ-1897: folds check_response_cache into the SAME dispatch as
    # prepare_engine_residency for the terminals that call both back-to-back (Flight SQL's
    # Cypher terminal, pgwire's ENGINE route) -- one connection-loop run, not two, preserving
    # REQ-1887's fold. A HIT means the plan never touches the
    # engine, so residency prep (potentially a real materialization) is skipped entirely, not
    # merely deferred, on a cache HIT; a MISS prepares residency exactly as before REQ-1897 existed
    # and returns None so the caller executes the plan against a now-resident source set.
    cached = await check_response_cache(plan, state)
    if cached is not None:
        return cached
    from provisa.federation.query_residency import prepare_engine_residency

    await prepare_engine_residency(state, plan)
    return None


def _kept_write(governed: Any) -> Any:
    """The write a Reversible environment keeps (REQ-1942), as its tree (REQ-913): the write as
    admitted where governance admitted it apart (a write in a RETURNING CTE), else the governed
    statement itself. Shared and read-only: the kept path reads it, never changes it."""
    admitted = governed.memo.get("admitted_write")
    return governed.tree if admitted is None else admitted


async def _run_plan_terminal(plan: _Plan, state: Any) -> QueryResult:  # REQ-027, REQ-028
    from provisa.transpiler.router import Route

    plan.refuse_moved()
    steps = (plan.kept, plan.two_step, plan.staged, plan.code_write, plan.keyed_write)
    if any(step is not None for step in steps):
        # Carried out in steps: what each one's read was answered from is the statement's
        # (_step_rows), not what residency found for all its tables together.
        plan.read_live()
    if plan.kept is not None:
        # REQ-1942: a Reversible environment's mutation, kept in its change log.
        from provisa.pgwire.kept_mutations import keep

        return await keep(plan.kept, state)
    if plan.two_step is not None:
        return await _run_two_step(plan, state)  # REQ-2001
    if plan.staged is not None:
        return await _run_staged(plan, state)  # REQ-2131
    if plan.code_write is not None:
        return await _run_code_write(plan, state)  # REQ-2100
    if plan.keyed_write is not None:
        return await _run_keyed_write(plan, state)  # REQ-039
    engine = state.federation_engine

    if plan.materialize is not None:
        # ONE materialize terminal (REQ-1194/REQ-1195): the governed plan asked for sink delivery.
        # The planner forced the ENGINE lowering so physical_sql is the federated CTAS source. Return
        # the delivery handle on the result; the row list is empty (zero rows transit memory).
        from typing import cast

        from provisa.executor.redirect import Delivery, deliver

        assert plan.physical_tree is not None  # an ENGINE plan always carries its tree
        handle = await deliver(
            state,
            plan.physical_tree,
            cast(Delivery, plan.materialize),
            plan.exec_params or [],
            forced=True,
            authorization=plan_authorization(plan),
        )
        return QueryResult(rows=[], column_names=[], redirect=handle)

    if plan.auto_deliver is not None and plan.engine_landing is not None:
        # AUTOMATIC threshold terminal, DIRECT route (REQ-1224 amended 2026-10-01): the router sent
        # this buffered read to one source's own driver, and the plan's statement is bounded at
        # threshold+1 rows. Probe the source with it: a result that fits is inlined, and one that
        # does not (_past_threshold) is landed by the engine (_land_probed), once the probe's
        # permits are given back.
        handed_failure.raise_for_read()  # REQ-2404
        result = await engine.execute_native(
            plan.handles(state),
            plan.source_id,
            plan.bound_statement(state.source_pools),
            plan.span_attrs,
        )
        plan.read_live()  # the source itself answered: a live read
        return result

    if plan.auto_deliver is not None:
        # AUTOMATIC threshold terminal (REQ-1224, Defect 4): a buffered transport (JSON:API, GraphQL,
        # Bolt) whose plan carries no explicit sink. The terminal DECIDES per-result — drain the ENGINE
        # stream up to the config row threshold; if the whole result fits, inline it (bounded by the
        # threshold budget); if it exceeds, abandon the partial buffer and land an engine-native CTAS
        # off Provisa's heap, surfacing the handle instead of rows. The planner forced ENGINE lowering
        # so physical_sql is the federated CTAS source — no transport-local branch, no caller side-channel.
        import asyncio
        from typing import cast

        from provisa.executor.redirect import Delivery, deliver

        assert plan.physical_tree is not None  # an ENGINE plan always carries its tree
        deliv = cast(Delivery, plan.auto_deliver)
        threshold = deliv.config.threshold
        statement = engine_statement(plan, engine)
        handed_failure.raise_for_read()  # REQ-2404

        def _drain() -> tuple[list[str], list[str] | None, list[tuple], bool]:
            stream = engine.execute_engine_sync(
                statement,
                session_hints=plan.session_hints,
                authorization=plan_authorization(plan),
            )
            it = stream.iter_rows()
            buffered_rows: list[tuple] = []
            over = False
            try:
                for row in it:
                    buffered_rows.append(row)
                    if len(buffered_rows) > threshold:
                        over = True
                        break
            finally:
                if over:
                    it.close()  # GeneratorExit → the engine cursor closes without a full drain
            return stream.column_names, stream.column_types, buffered_rows, over

        col_names, col_types, buffered_rows, over = await asyncio.to_thread(_drain)
        if not over:
            return QueryResult(rows=buffered_rows, column_names=col_names, column_types=col_types)
        handle = await deliver(
            state,
            plan.physical_tree,
            deliv,
            plan.exec_params or [],
            forced=deliv.over_threshold,  # the request's own threshold, or the operator's
            authorization=plan_authorization(plan),
        )
        return QueryResult(rows=[], column_names=[], redirect=handle)

    if plan.writes_tables and plan.route == Route.DIRECT:
        # REQ-1946: a source written through its own pgwire server gets its DIRECT pool from the
        # first write that finds that server listening.
        from provisa.api.data.pgwire_write import ensure_write_pool

        assert plan.source_id is not None  # a DIRECT plan names its source
        await ensure_write_pool(state, plan.source_id, plan.sources_read)

    if plan.route != Route.ENGINE:
        plan.read_live()  # the source itself answers: a live read, whatever is replicated
    if plan.route == Route.ENGINE:
        assert plan.physical_sql is not None
        handed_failure.raise_for_read()  # REQ-2404
        # ENGINE terminal (REQ-825): hand the federated SQL to the bound engine.
        result = await engine.execute_engine(
            engine_statement(plan, engine),
            session_hints=plan.session_hints,
            span_attrs=plan.span_attrs,
            authorization=plan_authorization(plan),
        )
    elif plan.source_id == "provisa-admin":
        # Admin-owned tables (meta.*) are views over the org's model (REQ-1919): its model store.
        # That store serves this source and no other: a statement for any other source reaching
        # it would be read from, or written into, the control plane.
        from provisa.transpiler.metadata_settings import (
            WITHOUT_JIT,
            enter_client_role,
            refuse_client_settings,
            set_statement,
        )

        from provisa.transpiler.metadata_functions import refuse_server_reads

        # A plan the planner built for a source carries the statement it governed.
        assert plan.governed_tree is not None, "a DIRECT plan without its governed statement"
        # REQ-2190: what a catalog view trusts is this terminal's
        refuse_client_settings(plan.governed_tree)
        # REQ-2190: a clear refusal by name. What holds is the client role, below: the database
        # refuses a function no list names.
        refuse_server_reads(plan.governed_tree)
        tenant_db = state.model_db
        if tenant_db is None:
            raise RuntimeError("Admin model_db not available")
        # REQ-1425: the admin terminal is a query terminal like any other — it emits the same
        # provisa.query.* span so meta/ops statements reach the ops queries report.
        _span_name = "provisa.query.postgres" if plan.span_attrs else "admin.execute"
        with _stage(_tracer, _span_name, name="execute") as _span:
            if plan.span_attrs:
                for _k, _v in plan.span_attrs.items():
                    _span.set_attribute(_k, _v)
            _span.set_attribute("db.system", "postgres")
            _span.set_attribute("db.statement", plan.sql[:1000])
            from provisa.security.source_errors import source_errors
            from provisa.transpiler.bind_style import BoundStatement

            client_statement = BoundStatement(
                plan.sql, (), None, lowered=plan.governed_tree, served=plan.ctx
            )
            with source_errors(client_statement):
                async with tenant_db.acquire() as _conn:
                    # Column names come from the result itself, so an empty result still has them.
                    # The statement's bound values, as the client gave them: its ANY($2) list is an
                    # array, not the control plane's jsonb. exec_params is None when it has none.
                    col_oids: list[int] | None = None
                    # REQ-2190: every client statement here runs as the role that reaches no more than
                    # a client may, whatever it reads, and any settings last as long as its transaction.
                    # The client's statement is its own text, run once: neither prepared nor JIT
                    # compiled on the control plane (database._unprepared, WITHOUT_JIT).
                    async with _conn.transaction():
                        if plan.catalog_settings is not None:
                            _setting, _values = set_statement(plan.catalog_settings)
                            await _conn.fetch(_setting, *_values)
                        await _conn.execute(WITHOUT_JIT)
                        await _conn.execute(enter_client_role())
                        if plan.catalog_settings is None:
                            col_names, _rows = await _conn.fetch_with_columns(
                                plan.sql,
                                *(plan.exec_params or ()),
                                bind_as_given=True,
                                prepared=False,
                            )
                        else:
                            col_names, col_oids, _rows = await _conn.fetch_described(
                                plan.sql,
                                *(plan.exec_params or ()),
                                bind_as_given=True,
                                prepared=False,
                            )
            rows = [tuple(r) for r in _rows]
            _span.set_attribute("db.row_count", len(rows))
        result = QueryResult(rows=rows, column_names=col_names, column_type_oids=col_oids)
    elif not state.source_pools.has(plan.source_id):
        # A DIRECT plan names a source this process holds no driver for. Nothing here can run it,
        # and it is refused by name rather than handed to some other connection.
        from provisa.api.errors import ApiError

        raise ApiError(
            500,
            "data.no_direct_route",
            f"source {plan.source_id!r} has no direct connection on this node, so a statement "
            "routed to it directly cannot run",
            source=plan.source_id,
        )
    else:
        # DIRECT terminal (REQ-825): single reachable source on its native driver.
        from provisa.pgwire.generated_keys import LAST_INSERT_ID

        key = plan.generated_key
        # REQ-2167: a write whose connection reports what it generated is run to report it.
        reported = (
            {"reports_generated": True} if key is not None and key.by == LAST_INSERT_ID else {}
        )
        handed_failure.raise_for_read()  # REQ-2404
        result = await engine.execute_native(
            plan.handles(state),
            plan.source_id,
            plan.bound_statement(state.source_pools),
            plan.span_attrs,
            **reported,
        )
        if key is not None:
            result = key.taken(result)  # REQ-2167: the client's rows, the generated value kept
    return result


@dataclass(frozen=True)
class StatementOutcome:
    """One statement of a batch answered on its own: its result, or the error that stopped it,
    with the warnings its answer carries."""

    statement: str
    result: QueryResult | None
    error: Exception | None
    warnings: list[Any]


async def execute_sql_batch(
    sql: str,
    role_id: str,
    state: Any | None = None,
    *,
    session_vars: dict[str, str] | None = None,
    as_of: str | None = None,
    deliver: Delivery | None = None,
    buffered: bool = False,
    params: list | None = None,
    answered: Callable[[_Plan, QueryResult], None] | None = None,
    may_create: bool = False,
) -> QueryResult:
    """Govern + execute a (possibly multi-statement) SQL batch through the ONE pipeline, returning the
    LAST statement's result (psql/JDBC batch semantics).

    ``params``: the values of the statement's ``$N`` placeholders, when the caller sent them
    apart from the text. They are bound, by the path pgwire's extended protocol binds its own by
    (``_govern_and_route(params=...)``), and never written into the statement. A list of values
    belongs to ONE statement, whose placeholders it must number exactly; a batch, or a count
    that does not fit, is refused before anything is governed.

    Every entry point can send multiple statements. Splitting is statement-aware (no parser
    differential) and EACH statement is governed+routed+stamped and executed IN ORDER — so a batch is
    never silently reduced to its first statement (the ``parse_one`` trap that dropped the tail on
    every non-pgwire surface). A single statement behaves exactly like _govern_and_route + _execute_plan.
    Per statement, a standalone registered-command call is invoked through the shared function hook,
    matching the single-statement surface behaviour.

    ``answered`` (REQ-2404): told each statement's plan and result once it has run; a registered
    command's, which no plan answers, never. ``may_create``: see :func:`_govern_and_route`."""
    outcomes = await _run_batch(
        sql,
        role_id,
        state,
        session_vars=session_vars,
        as_of=as_of,
        deliver=deliver,
        buffered=buffered,
        params=params,
        each=False,
        answered=answered,
        may_create=may_create,
    )
    if not outcomes:
        return QueryResult(rows=[], column_names=[])
    result = outcomes[-1].result
    assert result is not None
    return result


async def execute_sql_batch_each(
    sql: str,
    role_id: str,
    state: Any | None = None,
    *,
    as_of: str | None = None,
    deliver: Delivery | None = None,
    buffered: bool = False,
    params: list | None = None,
    may_create: bool = False,
) -> list[StatementOutcome]:
    """:func:`execute_sql_batch`, answered one outcome per statement: each statement governed,
    routed and executed in order, in the one temp session, by the same loop. A statement that
    fails is its outcome's error, and the statements after it still run. Every statement's result
    is answered, so ``deliver`` and ``buffered`` apply to each."""
    return await _run_batch(
        sql,
        role_id,
        state,
        session_vars=None,
        as_of=as_of,
        deliver=deliver,
        buffered=buffered,
        params=params,
        each=True,
        may_create=may_create,
    )


async def _run_batch(
    sql: str,
    role_id: str,
    state: Any | None,
    *,
    session_vars: dict[str, str] | None,
    as_of: str | None,
    deliver: Delivery | None,
    buffered: bool,
    params: list | None,
    each: bool,
    answered: Callable[[_Plan, QueryResult], None] | None = None,
    may_create: bool,
) -> list[StatementOutcome]:
    from provisa.compiler.sql_rewrite import split_sql_statements

    if state is None:
        from provisa.api.app import state  # type: ignore[assignment]
    statements = split_sql_statements(sql)
    if not statements:
        return []
    if params is not None:
        from provisa.compiler.params import ParametersDoNotFit, require_parameters_fit

        if len(statements) != 1:
            raise ParametersDoNotFit(
                f"parameter values are bound to one statement; this request holds "
                f"{len(statements)} statements"
            )
        require_parameters_fit(statements[0], params)
    from provisa.compiler import temp_tables

    run = functools.partial(
        _run_statements,
        statements,
        role_id,
        state,
        session_vars=session_vars,
        as_of=as_of,
        deliver=deliver,
        buffered=buffered,
        params=params,
        each=each,
        told=answered,
        may_create=may_create,
    )
    if temp_tables.current() is not None:
        return await run()
    # REQ-615: a request that arrives in no session of its surface's own is one: its temporary
    # tables live for its statements and end with it.
    from provisa.pgwire.temp_exec import end

    session = temp_tables.TempSession()
    token = temp_tables.bind(session)
    try:
        return await run()
    finally:
        temp_tables.unbind(token)
        await end(session, state)


async def _run_statements(
    statements: list[str],
    role_id: str,
    state: Any,
    *,
    session_vars: dict[str, str] | None,
    as_of: str | None,
    deliver: Delivery | None,
    buffered: bool,
    params: list | None,
    each: bool,
    told: Callable[[_Plan, QueryResult], None] | None,
    may_create: bool,
) -> list[StatementOutcome]:
    from provisa.core.statement_warnings import collecting_apart
    from provisa.pgwire.function_call import maybe_invoke_registered_function

    from provisa.pgwire.client_statement import ClientStatement

    async def one(stmt: str, answered: bool) -> QueryResult:
        # REQ-913: each statement of the batch, read where the batch is split into them
        cmd = await maybe_invoke_registered_function(ClientStatement(stmt), role_id, state, params)
        if cmd is not None:
            return cmd
        # Bound values are handed on only when the caller sent some: a statement sent without
        # any is governed by the call it always was.
        govern = (
            _govern_and_route
            if params is None
            else functools.partial(_govern_and_route, params=params)
        )
        plan = await govern(
            stmt,
            role_id,
            session_vars=session_vars,
            as_of=as_of,
            deliver=deliver if answered else None,
            buffered=buffered and answered,
            serve_cached=True,  # REQ-1897: this function executes at the chokepoint, which serves it
            may_create=may_create,
        )
        result = await _execute_plan(plan, state)
        # REQ-1961: the caller writes the rows without the plan; it types each registered
        # column by the statement's result shape, derived only when it is asked for.
        result.result_shape = plan.result_shape
        if told is not None:
            told(plan, result)
        return result

    outcomes: list[StatementOutcome] = []
    last = len(statements) - 1
    for i, stmt in enumerate(statements):
        if not each:
            # Delivery applies only to the final (result) statement of the batch; leading
            # statements run inline so their side effects land without spilling intermediate
            # results to a sink.
            outcomes.append(StatementOutcome(stmt, await one(stmt, i == last), None, []))
            continue
        with collecting_apart() as found:
            try:
                result = await one(stmt, True)
            except Exception as exc:  # allow-ble: answered as this statement's error; the caller turns it into the response the request boundary gives it
                outcomes.append(StatementOutcome(stmt, None, exc, list(found)))
                continue
        outcomes.append(StatementOutcome(stmt, result, None, list(found)))
    return outcomes


async def govern_batch_final_plan(
    sql: str,
    role_id: str,
    state: Any | None = None,
    *,
    session_vars: dict[str, str] | None = None,
    serve_cached: bool = False,
    deliver: Delivery | None,
    as_of: str | None = None,
    parsed: Callable[[], Any] | None = None,
    may_create: bool = False,
) -> _Plan:
    """Govern+execute all but the LAST statement of a batch, and return the governed+stamped plan for
    the last statement — for Arrow/streaming surfaces (Flight SQL, airport) that render the final
    statement's rows themselves. Guarantees a multi-statement batch's leading statements still run
    (governed), rather than being silently dropped by ``parse_one``. A single statement runs nothing
    extra and just returns its plan. ``serve_cached``: the caller serves a Route.CACHE final plan
    (see :func:`route_governed`). ``deliver``: the forced redirect the request asked for
    (REQ-1194), applied to the last statement -- the one whose result is answered. ``as_of``: the
    request's as-of time, a validated SQL timestamp literal (``mv.bitemporal.parse_as_of``): every
    statement of the batch reads bitemporal views as of it (REQ-1163). ``parsed``: the reading of
    ``sql``'s tree as written where it arrived (REQ-913): see :func:`govern_statement`; handed on
    only when the batch is that one statement, its text unchanged. ``may_create``: see
    :func:`_govern_and_route`."""
    from provisa.compiler.sql_rewrite import split_sql_statements

    if state is None:
        from provisa.api.app import state  # type: ignore[assignment]
    statements = split_sql_statements(sql)
    if not statements:
        raise ValueError("empty SQL batch")
    if statements != [sql]:
        # REQ-913: the tree was read from the whole text, not from the statement governed.
        parsed = None
    for stmt in statements[:-1]:
        plan = await _govern_and_route(
            stmt,
            role_id,
            session_vars=session_vars,
            serve_cached=True,
            as_of=as_of,
            may_create=may_create,
        )
        await _execute_plan(plan, state)
    return await _govern_and_route(
        statements[-1],
        role_id,
        session_vars=session_vars,
        serve_cached=serve_cached,
        deliver=deliver,
        as_of=as_of,
        parsed=parsed,
        may_create=may_create,
    )


async def govern_batch_final_plan_with_fn(
    statement: ClientStatement,
    role_id: str,
    state: Any | None = None,
    *,
    session_vars: dict[str, str] | None = None,
    serve_cached: bool = False,
    deliver: Delivery | None,
    as_of: str | None = None,
    may_create: bool = False,
) -> _Plan | QueryResult:
    """``govern_batch_final_plan`` with the registered-function check folded into the SAME
    coroutine (REQ-1887). ``statement``: the batch, read where it arrived (REQ-913): the check
    reads its tree, and :func:`govern_batch_final_plan` is handed the reading of it as written.

    Matches pgwire's ``govern_pgwire_plan`` pattern (function-invocation check, then
    governance, in one dispatch) for the Flight SQL DIRECT route: a `SELECT fn(...)` ticket
    still short-circuits on the full ticket SQL before any statement splitting/governance,
    exactly as the two separate cross-thread calls this replaces did — only the hop count
    changes, not the check order or its inputs."""
    from provisa.pgwire.function_call import maybe_invoke_registered_function

    if state is None:
        from provisa.api.app import state  # type: ignore[assignment]
    fn_result = await maybe_invoke_registered_function(statement, role_id, state)
    if fn_result is not None:
        if deliver is not None:
            # REQ-1194: a command's output is not a governed read the results store lands.
            from provisa.executor.redirect import COMMAND_NOT_REDIRECTED

            raise ValueError(COMMAND_NOT_REDIRECTED)
        return fn_result
    return await govern_batch_final_plan(
        statement.text,
        role_id,
        state,
        session_vars=session_vars,
        serve_cached=serve_cached,
        deliver=deliver,
        as_of=as_of,
        parsed=statement.reading(statement.text),
        may_create=may_create,
    )


async def _govern_and_route_compiled(  # REQ-262, REQ-263, REQ-265, REQ-266, REQ-1044, REQ-913
    statement: EntryStatement,
    role_id: str,
    *,
    state: Any | None = None,
    api_args: dict | None = None,
    deliver: Delivery | None = None,
    buffered: bool = False,
    cache_hint: CacheHint,
    serve_cached: bool = False,
    hold_for_cache: bool = False,
    compiled: Any | None = None,
    as_of: str | None = None,
    steward_hint: str | None = None,
    session_props: dict[str, str] | None = None,
    extra_selections: dict | None = None,
    sdl_joins: bool,
    explain: bool | None = None,
    keeps_compiled: bool = False,
) -> _Plan:
    """Governance + routing for already-physical SQL, with the org's tier ceilings bound.

    ``statement`` (REQ-913): the compiled statement as the surface built it
    (``compiler.params.EntryStatement``): its SQLGlot tree, never text the pipeline parses back;
    its rendering, written where the tree was built, its key; and the request's bound values. The
    tree is not changed: governance works on its own copy, made only when no governed plan is
    kept for the statement, so a kept-plan hit neither copies nor renders it (REQ-1877).

    ``explain`` (REQ-1519, REQ-2222): describe this statement instead of running it, as on
    :func:`_govern_and_route`: False wraps the final routed SQL in the dialect's EXPLAIN, True in
    its EXPLAIN ANALYZE.

    ``sdl_joins``: the statement was compiled from a GraphQL document (HTTP GraphQL, REST, JSON:API,
    gRPC, NL's GraphQL-shaped targets, GraphQL over Flight), whose joins the SDL defines — the one
    case the relationship guard is skipped. Every other compiled statement (Cypher over Bolt, HTTP
    and Flight) has its joins checked against the approved relationships like a raw statement.

    ``compiled``: the compiler's ``CompiledQuery`` the statement came from, when the caller has
    one (``statement`` is then its ``entry_statement``) — the prepare stage reads it
    (materialized-view rewrite, Kafka windows) and the statement is then its prepared tree; its API arguments and graphql_remote extra selections are the API stage's, and
    its API tables are filled before routing. ``extra_selections`` names those selections for a
    statement of the same query given without it (a nodes statement). ``as_of``, ``steward_hint`` and ``session_props``: the request's as-of time
    (REQ-1163), route hint and engine session properties.

    ``cache_hint`` is the request's response-cache opt-in (REQ-544), required so every caller
    states it: ``compiler.directives.cache_hint_for(language, request_text)``, gRPC's
    ``cache_hint_from_grpc_metadata``, or ``NO_CACHE_HINT`` for a surface with no hint syntax.
    ``serve_cached``: the caller's terminal serves a Route.CACHE plan — see
    :func:`route_governed`. ``hold_for_cache``: the caller looks for the answer itself, and has
    a plan that may have one routed when it does not (``_Plan.route_when_missed``).
    ``keeps_compiled``: the statement is of a front whose reads on the engine the compiled
    adapter keeps (:func:`_kept_compiled`)."""
    if state is None:
        from provisa.api.app import state  # type: ignore[assignment]
    from provisa.core.parameter_binding import refused_by_plain_name
    from provisa.core.statement_warnings import collecting
    from provisa.pgwire import request_prekey

    exec_params = statement.exec_params
    # REQ-913: the statement's text is its key (kept plans, the pre-key, the audit record), written
    # from the tree where the surface built it; nothing parses it back, and nothing renders it here.
    sql = statement.text

    # REQ-1897 (amended 2026-11-23, REQUEST PRE-KEY): an exact repeat is answered from the
    # response cache by its pre-key, never governed or routed again. A request whose API tables
    # are filled per call (API arguments, graphql_remote selections) is not pre-keyed.
    pending = None
    if (
        serve_cached
        and cache_hint.opt_in
        and deliver is None
        and explain is None
        and api_args is None
        and extra_selections is None
        and not _asks_approval(state)
        and (compiled is None or not (compiled.api_args or compiled.gql_remote_extra_selections))
    ):
        pending = _compiled_pre_key(
            _compiled_view(state, role_id, sql),
            exec_params,
            cache_hint,
            as_of,
            steward_hint,
            session_props,
            sdl_joins,
            statement.implied,
        )
        # REQ-2066: judged per call on the statement as written.
        from provisa.mv.load_window import refuse_named_outside_window

        refuse_named_outside_window(state, sql)
        plan = await _pre_keyed_plan(pending, state, role_id)
        if plan is not None:
            return await _capped(plan, state)

    await _wake_before_governing(state)
    named = refused_by_plain_name(statement.cypher)  # REQ-2518
    with collecting() as found, request_prekey.recording(pending), named:
        if compiled is not None:
            prepared = _prepare_compiled_stage(compiled, role_id, state, sql)
            if prepared is not compiled:
                # The prepare step wrote a new statement (sql_types.CompiledQuery.built): its tree
                # and rendering, with the request's values.
                statement = prepared.entry_statement(list(statement.params))
                sql = statement.text
            compiled = prepared
            api_args = prepared.api_args or None
            extra_selections = prepared.gql_remote_extra_selections or None
        # ONE snapshot of the role's surface for this statement, as on the raw-SQL stage: what it
        # is governed, approved and routed on is that surface's model, whatever is in force by then.
        view = _compiled_view(state, role_id, sql)
        with view.reading():
            plan = await _govern_and_route_compiled_planned(
                statement,
                view,
                api_args=api_args,
                deliver=deliver,
                buffered=buffered,
                cache_hint=cache_hint,
                serve_cached=serve_cached,
                hold_for_cache=hold_for_cache,
                as_of=as_of,
                steward_hint=steward_hint,
                session_props=session_props,
                api_compiled=compiled,
                extra_selections=extra_selections,
                sdl_joins=sdl_joins,
                explain=explain,
                keeps_compiled=keeps_compiled,
            )
            if plan.route_when_missed is None:
                with _dropped_if_failed(lambda: plan.scratch, state):  # REQ-1986
                    plan.refuse_moved()  # a kept route is decided without reading the sources again
    plan.warnings = list(found)
    if plan.route_when_missed is not None:
        plan.route_when_missed = functools.partial(
            _routed_when_missed, plan.route_when_missed, view, plan.warnings, statement.cypher
        )
    return await _capped(plan, state)


async def _routed_when_missed(
    route: Callable[[], Awaitable[_Plan]], view: ModelView, governed: list[Any], cypher: bool
) -> _Plan:
    """A held statement routed by ``route``, in the work bound to the model ``view`` it was
    governed on (a role removed since is refused, REQ-1386); ``governed``: the warnings its
    governance found; ``cypher``: it was written in Cypher (``EntryStatement.cypher``)."""
    from provisa.core.parameter_binding import refused_by_plain_name
    from provisa.core.statement_warnings import collecting

    with collecting() as found, view.reading(), refused_by_plain_name(cypher):
        plan = await route()
        with _dropped_if_failed(lambda: plan.scratch, view.state):  # REQ-1986
            plan.refuse_moved()
    plan.warnings = [*governed, *(w for w in found if w not in governed)]
    return plan


def _compiled_view(state: Any, role_id: str, sql: str) -> ModelView:
    """The model a compiled statement of ``role_id`` is governed on, taken now. A role with no
    surface, or one that is served no data, is refused (REQ-1386)."""
    view = ModelView(state, role_id, sql)
    if view.surface.context is None:
        raise refused_role(state, role_id, sql)
    return view


def _compiled_pre_key(
    view: ModelView,
    exec_params: list | None,
    cache_hint: CacheHint,
    as_of: str | None,
    steward_hint: str | None,
    session_props: dict[str, str] | None,
    sdl_joins: bool,
    implied: bool,
) -> Any:
    """The pre-key of a compiled request (``request_prekey``): the compiled statement the surface
    produced from its request text through its own text-only kept plan (Cypher's kept
    translation, GraphQL's kept plan), with its bound values and the request's cache opt-in."""
    from provisa.core.request_context import session_vars_for
    from provisa.pgwire import request_prekey

    return request_prekey.slot(
        view,
        "compiled",
        view.statement,
        request_prekey.typed_values(exec_params),
        sorted(session_vars_for(view.role).items()),
        [cache_hint.opt_in, cache_hint.ttl, cache_hint.debug_trace],
        as_of or "",
        steward_hint or "",
        sorted((session_props or {}).items()),
        sdl_joins,
        implied,
    )


async def _govern_and_route_compiled_planned(  # REQ-262, REQ-263, REQ-265, REQ-266, REQ-913
    statement: EntryStatement,
    view: ModelView,
    *,
    api_args: dict | None = None,
    deliver: Delivery | None = None,
    buffered: bool = False,
    cache_hint: CacheHint,
    serve_cached: bool = False,
    hold_for_cache: bool = False,
    as_of: str | None = None,
    steward_hint: str | None = None,
    session_props: dict[str, str] | None = None,
    api_compiled: Any | None = None,
    extra_selections: dict | None = None,
    sdl_joins: bool,
    explain: bool | None = None,
    keeps_compiled: bool = False,
) -> _Plan:
    """Governance + routing for already-physical SQL. ``statement`` and ``sdl_joins``: see
    :func:`_govern_and_route_compiled`; ``statement.text`` is its key. ``view``: the role's
    model, as that function took it, in the work bound to it.

    Used by the compiled transport paths after language-specific compilation."""
    from provisa.audit.pipeline import begin_audit, write_refusals_recorded

    sql = statement.text
    exec_params = statement.exec_params
    state, role_id, _ctx = view.state, view.role_id, view.surface.context

    from provisa.compiler import temp_tables
    from provisa.compiler.write_admission import is_write
    from provisa.core.request_context import session_vars_for

    # REQ-1877, REQ-2403: the governed form of a compiled statement is a pure function of its text,
    # the role and the role's governance objects — its bound values travel separately in
    # ``exec_params``, the caller's session variables are written into it afterwards — so it is
    # kept like the raw-SQL stage's and the GraphQL endpoint's (pgwire.governed_plan) and a repeat,
    # by any caller of the role, is not parsed or governed again.
    def _session_vars() -> dict[str, str]:
        return session_vars_for(view.role)

    # The validation a plan was kept with depends on whether its joins were the SDL's.
    # A request-level as-of decides which bitemporal views keep their reference.
    # REQ-615, REQ-2176: as on the raw-SQL stage, a statement compiled in a session holding
    # temporary tables (a principal's graph session) is kept for that session alone, as its
    # tables are shaped (temp_tables.plan_key): its kept engine form names the session's store
    # schema and reads its tables' columns, never their rows, so a write that leaves the columns
    # as they were (the graph session's generation advanced) is served the same plan.
    _key = (
        sdl_joins,
        statement.implied,  # as validated: the text does not say it (EntryStatement)
        statement.opts_out,  # likewise
        as_of or "",
        temp_tables.plan_key(),
    )
    # REQ-2066: a stored view a user's read names, outside its read window -- judged per call on the
    # statement as written: a kept plan outlives the window, and governance expands the view.
    from provisa.mv.load_window import refuse_named_outside_window

    refuse_named_outside_window(state, sql)
    # REQ-2092: what governing costs a request (a kept plan's lookup included), beside the others
    with _stage(_tracer, "pipeline.governance", name="governance", request_only=True):

        async def _governed_as(
            entry: EntryStatement,
        ) -> tuple[PlanSlot, _GovernedCompiled, bool]:
            # ``entry`` governed, under its own key, and whether it is one to keep.
            slot = view.slot("compiled", entry.text, *_key)
            own: list[_GovernedCompiled] = []

            async def _build() -> tuple[_GovernedCompiled, bool]:
                governed = await _govern_compiled(
                    entry,
                    view,
                    _session_vars(),
                    sdl_joins=sdl_joins,
                    as_of=as_of,
                )
                # A write is not kept: its admission checks (view writes, unbound branch writes)
                # run per call.
                if is_write(governed.parsed):
                    governed = await _compiled_for_session(governed, _session_vars())
                    own.append(governed)
                    return governed, False
                return governed, True

            # REQ-2404: one statement's simultaneous first requests govern it once.
            governed = await planned(slot, _build)
            return (slot, own[0], False) if own else (slot, governed, True)

        if statement.by_shape and explain is None and not temp_tables.plan_key():
            (_slot, _governed, _shared), _entry = await _by_tree_shape(
                statement, view, _key, _governed_as
            )
            exec_params = _entry.exec_params
        else:
            _entry = statement
            _slot, _governed, _shared = await _governed_as(statement)
        _reads_session = bool(_governed.settings_read)
        if _shared:
            _governed = await for_session(_slot, _governed, _session_vars, _compiled_for_session)
    sql, _compiled_tree, gov_ctx = _governed.sql, _governed.parsed, _governed.gov_ctx
    _table_ids, governed_sql = _governed.table_ids, _governed.governed_sql
    _views_read = _governed.views_read
    _travel = _governed.travel
    # REQ-2253: as on the raw-SQL stage -- per call, before the response cache answers, since the
    # governed half is kept and the selection is not part of its key.
    from provisa.security.selected_domains import refuse_outside

    with write_refusals_recorded(sql, role_id, _compiled_tree, gov_ctx, state):  # REQ-1386
        refuse_outside(state, _table_ids)
    # REQ-1877: the statement as its caller sent it, where a value it wrote is bound.
    sql = _entry.as_sent(sql)
    # REQ-203: the approval hook is asked here, once per call: after governance, on every compiled
    # surface, before its cached answer is looked up or it is routed.
    _rules, _remembered, _asked = await _approval_stage(
        state,
        role_id,
        gov_ctx,
        sql=sql,
        tree=_compiled_tree,
        governed_tree=_governed.governed_tree,
        table_ids=_table_ids,
        views_read=_views_read,
        memo=_governed.memo,
    )
    if _rules:
        # Its filter is among the role's row rules for this call alone: the statement is governed
        # again with it, and nothing of that is kept. As its caller wrote it: what its values
        # decide was proven for the role's own rules, not for this one's.
        from provisa.compiler.approval_filter import narrowed

        _governed = await _compiled_for_session(
            await _held_by_stored_rows(
                _govern_compiled(
                    statement,
                    view,
                    _session_vars(),
                    sdl_joins=sdl_joins,
                    as_of=as_of,
                    narrow=lambda governance: narrowed(governance, _rules),
                ),
                sql,
                role_id,
                _compiled_tree,
                gov_ctx,
                state,
            ),
            _session_vars(),
        )
        exec_params = statement.exec_params
        _shared = False
        await _refuse_unheld(_rules, _governed, sql, role_id, state)
        sql, _compiled_tree, gov_ctx = _governed.sql, _governed.parsed, _governed.gov_ctx
        _table_ids, governed_sql = _governed.table_ids, _governed.governed_sql
        _views_read, _travel = _governed.views_read, _governed.travel
    _governed_tree, _memo = _governed.governed_tree, _governed.memo
    # REQ-1910: request entry on the compiled path (GraphQL over Flight, Cypher, gRPC, MCP, REST).
    await resolve_trace_scope(state, role_id, hint=cache_hint.debug_trace)
    _audit = begin_audit(
        sql, role_id, _compiled_tree, gov_ctx, state.model_stamp, kept=_governed.memo
    )
    # REQ-1921: a steward's preview of a withdrawn table is recorded as a withdrawn preview,
    # naming the tables it read. Only the view such a preview reads through names any
    # (admin/table_read.py).
    _previewed = getattr(state, "previewed_withdrawn_ids", None)
    if _audit is not None and _previewed is not None:
        _enforced = _audit.enforced() if callable(_audit.enforced) else _audit.enforced
        _audit.enforced = {**_enforced, "withdrawn_preview": sorted(_previewed)}

    # REQ-1897 (amended 2026-10-01): the cache before the route (see route_governed). A sink
    # delivery returns a handle, not rows, and is never answered from it.
    _cache_params = list(exec_params or [])
    # REQ-1915: the row-level bounds, taken before the cache; the route decides whether they
    # apply (see route_governed).
    _row_level = _RowLevelBounds.of(
        functools.partial(_kept_pk_bounds, _memo, _governed_tree, state, exec_params)
    )
    _cache_missed: tuple[tuple[int, ...] | None, ...] = ()

    async def _routed() -> _Plan:
        from provisa.api.data.materialization import statement_scratch

        with (
            statement_scratch() as _scratch,
            _dropped_if_failed(lambda: _scratch, state),  # REQ-1986: landed, then routing failed
            write_refusals_recorded(sql, role_id, _compiled_tree, gov_ctx, state),  # REQ-1386
        ):
            plan = await _route_compiled(
                sql,
                role_id,
                state,
                role=view.role,
                ctx=_ctx,
                gov_ctx=gov_ctx,
                governed_sql=governed_sql,
                governed_tree=_governed_tree,
                compiled_tree=_compiled_tree,
                table_ids=_table_ids,
                views_read=_views_read,
                audit=_audit,
                cache_hint=cache_hint,
                exec_params=exec_params,
                api_args=api_args,
                deliver=deliver,
                buffered=buffered,
                memo=_memo,
                cache_params=_cache_params,
                cache_missed=_cache_missed,
                row_level=_row_level,
                travel=_travel,
                as_of=as_of,
                steward_hint=steward_hint,
                session_props=session_props,
                api_compiled=api_compiled,
                extra_selections=extra_selections,
                explain=explain,
                approval_asked=_asked,
                keeps_compiled=keeps_compiled,
            )
        plan.scratch = tuple(_scratch)
        plan.reads_session = _reads_session
        plan.session_read = _governed.settings_read  # REQ-2404
        plan.shared = _shared  # REQ-2404
        plan.approval_remembered = _remembered  # REQ-203
        if explain is None:  # an EXPLAIN of the statement is no read of its rows and carries none
            plan.row_limit = gov_ctx.row_limit  # REQ-1949
            plan.list_limit = gov_ctx.list_limit  # REQ-005
        return plan

    # The caller looks for the answer itself, and has a miss routed (_Plan.route_when_missed).
    _held = (
        hold_for_cache
        and deliver is None
        and cache_hint.opt_in
        and state.response_cache_store.stores_results
        and _row_level.unbound is None
    )
    if _held or (serve_cached and deliver is None and _row_level.unbound is None):
        from provisa.pgwire import request_prekey

        _result_shape = _kept_result_shape(_memo, _governed_tree, gov_ctx.table_map, _ctx, state)
        _sources = _cached_sources(_memo, _governed_tree, gov_ctx, _ctx)
        _kept_tables = _kept_by(cache_hint, _table_ids, _governed_tree, gov_ctx)
        _hit = None
        if not _held:
            _hit, _cache_missed = await _cached_before_routing(
                state,
                sql=governed_sql,
                computed=[],
                params=_cache_params,
                role_id=role_id,
                cache_hint=cache_hint,
                wire_formats=None,
                travel=_travel,
                pre_keyed=_pre_key_recorder(
                    request_prekey.take(),
                    audit_text=sql,
                    parsed=_compiled_tree,
                    gov_ctx=gov_ctx,
                    memo=_memo,
                    span_sql=governed_sql,
                    governed_sql=governed_sql,
                    params=exec_params,
                    table_ids=_table_ids,
                    cache_table_ids=_kept_tables,
                    cache_hint=cache_hint,
                    sources=_sources,
                    semantic_sql=None,
                    travel=_travel,
                    result_shape=_result_shape,
                    ctx=_ctx,
                    session_read=_governed.settings_read,
                    shared=_shared,
                    bounds=(None, None),
                    embedded=None,
                    columns=None,
                ),
            )
        if _held or _hit is not None:
            _cached = _cached_plan(
                governed_sql=governed_sql,
                params=exec_params,
                role_id=role_id,
                table_ids=_table_ids,
                cache_table_ids=_kept_tables,
                cache_hint=cache_hint,
                hit=_hit,
                audit=_audit,
                span_attrs=_kept_span_attrs(_memo, governed_sql, role_id, sql, _audit),
                sources=_sources,
                semantic_sql=None,
                travel=_travel,
                result_shape=_result_shape,
                ctx=_ctx,
                session_read=_governed.settings_read,
                shared=_shared,
                bounds=(None, None),
                embedded=None,
                columns=None,
                approval_asked=_asked,
            )
            _cached.approval_remembered = _remembered  # REQ-203
            if _held:
                # REQ-1910: as on the route, a window opened on one of them covers the request.
                await extend_trace_scope_to_sources(state, role_id, _sources)
                _cached.reads_session = _reads_session
                _cached.route_when_missed = _routed
            return _cached

    return await _routed()


def _prepare_compiled_stage(compiled: Any, role_id: str, state: Any, sql: str) -> Any:  # REQ-148
    """The compiled stage's per-call prepare step, before governance, for a statement the compiler
    built: a read of a Kafka-backed table gets its time window and discriminator (REQ-148). It
    depends on the moment of the call, so it runs on every call, on every compiled surface. (A
    fresh materialized view is read in a statement's place after governance, in the optimize
    stage every surface shares: :func:`_view_answering`.)

    The rest of the compiled stage's preparation sits where its result can be kept: the V-rules
    (``validate_sql``, with the relationship guard skipped only for ``sdl_joins``) and the role's
    row cap (the sampling ceiling, in ``apply_governance``) are functions of the statement and the
    role and are kept with the governed plan (:func:`_govern_compiled`); a request-level as-of
    expands bitemporal views at routing (:func:`_route_compiled`), on the kept lowering."""
    if getattr(state, "kafka_table_configs", None):
        from provisa.kafka.window import inject_kafka_filters

        compiled = inject_kafka_filters(
            compiled,
            ModelView(state, role_id, sql).surface.context,
            state.source_types,
            state.kafka_table_configs,
        )
    return compiled


def _asks_approval(state: Any) -> bool:  # REQ-203
    """Whether this deployment sets an approval hook. Where it does, no request is answered by its
    pre-key: each statement is asked for, whatever is kept of it."""
    return getattr(state, "approval_hook", None) is not None


async def _approval_stage(
    state: Any,
    role_id: str,
    gov_ctx: Any,
    *,
    sql: str,
    tree: Any,
    governed_tree: Any,
    table_ids: tuple[int, ...],
    views_read: tuple[int, ...],
    memo: dict[str, Any],
    columns: list[str] | None = None,
    session_vars: dict[str, str] | None = None,
    building: str | None = None,
    kept: bool = False,
    creates: Any = None,
) -> tuple[dict[int, Any] | None, bool, bool]:  # REQ-203, REQ-204, REQ-913
    """The ABAC approval hook, the one stage every statement goes through, read or write: after
    governance, before its cached answer is looked up and before it is routed. It is asked only
    where it covers a table the statement reads or writes, or one a view it reads comes from, or
    such a table's source (REQ-204), once per execution, and what it decides is kept nowhere.

    It may deny the statement, which is refused and recorded, or add a filter, returned as the row
    rules the statement must be governed again with (``compiler.approval_filter``); None when it
    adds none. Returned with it: whether the hook answered from what it remembered (REQ-203),
    which the caller puts on the statement's plan for its audit row, and whether it was asked at
    all, which the caller puts there too (``_Plan.approval_asked``). An entity table's values are
    copies of other tables', which it is asked for with it (``mv.view_read.tables_copied_behind``).
    It is told who asks (``audit.context.asking_user``): the person, or the named system reader of
    Provisa's own work. A read that names neither is refused, loudly: it is a path that
    forgot to say whom it reads for. ``tree`` is the statement judged, ``governed_tree`` its governed form (both read and
    never changed), ``gov_ctx`` what it was governed with: each None for rows given as values, whose
    ``columns`` are given too. ``memo``: the governed statement's own, where which tables it reads is
    kept.
    ``building``: the view whose stored rows the statement makes. ``kept``: rows given as values
    are read from what Provisa keeps of the tables, not written to them. ``creates`` (REQ-1926): the
    table a CREATE TABLE ... AS SELECT makes of the rows ``tree`` reads. The statement is asked for
    as the mutation it is, with that table among its tables by the name it will have at its source,
    for it has no id yet; its source covers it as it covers the source's other tables."""
    if not _asks_approval(state):
        return None, False, False
    from provisa.audit.context import asking_user
    from provisa.audit.pipeline import write_denial
    from provisa.auth.approval_hook import ApprovalRequest, should_check
    from provisa.compiler.approval_filter import (
        FilterNotApplicable,
        columns_read,
        columns_written,
        filter_rules,
    )
    from provisa.compiler.write_admission import is_write
    from provisa.core.request_context import session_vars_for

    tables = memo.get("approval_tables")
    if tables is None:
        tables = {*table_ids, *views_read}
        view_map = getattr(state, "view_sql_map", None)
        if view_map and tree is not None:
            from provisa.mv.view_read import tables_behind

            tables |= tables_behind(tree, view_map, state, gov_ctx)
        elif view_map:
            # No statement: the views among the tables named are read as a statement reads them.
            from provisa.mv.view_read import views_behind

            tables |= views_behind(tables, view_map, state, gov_ctx)
        from provisa.mv.view_read import tables_copied_behind

        tables |= tables_copied_behind(tables, view_map or {}, state, gov_ctx)
        memo["approval_tables"] = tables
    source_of = {t["id"]: t.get("source_id") for t in state.tables}
    if creates is not None:
        tables = {*tables, creates.at}  # never the memo's own set, which a plain read shares
        source_of[creates.at] = creates.source_id
    if not tables:
        return None, False, False
    hooked_tables = {str(t): on for t, on in (state.table_approval_hooks or {}).items()}
    hooked_sources = state.source_approval_hooks or {}

    def _covered(ids: set[Any]) -> bool:
        return should_check(
            [str(t) for t in ids],
            sorted({source_of[t] for t in ids if source_of.get(t)}),
            state.approval_hook_config,
            table_hooks=hooked_tables,
            source_hooks=hooked_sources,
        )

    if not _covered(tables):
        return None, False, False
    # No tree: a bulk load's rows, or kept ones read.
    writes = not kept if tree is None else creates is not None or is_write(tree)
    if columns is None:
        assert tree is not None  # only rows given as values have none, and their columns are given
        if creates is not None:
            written = governed_tree.named_selects
        else:
            written = columns_written(tree, gov_ctx) if writes else []
        columns = list(dict.fromkeys([*written, *columns_read(governed_tree)]))
    operation = "mutation" if writes else "query"
    resp = await state.approval_hook.evaluate(
        ApprovalRequest(
            user=asking_user(),
            roles=[role_id],
            tables=sorted(str(t) for t in tables),
            columns=columns,
            operation=operation if building is None else "build",
            session_vars=session_vars
            if session_vars is not None
            else session_vars_for(state.roles.get(role_id)),  # REQ-1682
        )
    )
    from provisa.audit.context import note_approval

    note_approval(resp.remembered)  # REQ-203: a GraphQL request's row says so
    refused = None if resp.approved else str(resp.reason)
    rules: dict[int, Any] | None = None
    if resp.approved and resp.additional_filter is not None:
        if building is not None:
            # Its rows are every reader's: each reader's own read of the view is asked for.
            refused = f"its filter would be stored in the view {building!r} for every reader"
        elif gov_ctx is None:
            refused = "its filter cannot be applied for a role that is served no data"
        else:
            try:
                rules = filter_rules(
                    resp.additional_filter,
                    gov_ctx,
                    covered={t for t in tables if _covered({t})},
                    read=tables,
                )
            except FilterNotApplicable as unheld:
                refused = str(unheld)
            if creates is not None and rules and creates.at in rules:
                refused = "its filter cannot be applied to a table the statement creates"
    if refused is not None:
        await write_denial(  # REQ-1386
            sql,
            role_id,
            tree,
            gov_ctx,
            state,
            # Rows given as values have no statement to read their table from: it is named.
            named=table_ids if tree is None else (),
            approval_remembered=resp.remembered,
        )
        raise ApprovalDenied(refused)
    return rules, resp.remembered, True


async def approved_load(
    sql: str, role_id: str, state: Any, gov_ctx: Any, table_id: int, columns: list[str]
) -> Any:  # REQ-203
    """The approval hook asked for a load of rows given as values into ``table_id`` (pgwire's COPY
    ... FROM STDIN, the ingest endpoint), before any of them is written: the row rule its filter is,
    which each row must hold, or None when it adds none. ``sql``: the load as it is recorded if it
    is denied."""
    rules, _remembered, _asked = await _approval_stage(
        state,
        role_id,
        gov_ctx,
        sql=sql,
        tree=None,
        governed_tree=None,
        table_ids=(table_id,),
        views_read=(),
        memo={},
        columns=columns,
    )
    return rules.get(table_id) if rules else None


async def approved_kept_read(
    what: str, role_id: str, state: Any, gov_ctx: Any, columns: Mapping[int, Collection[str]]
) -> None:  # REQ-203, REQ-2281
    """The approval hook asked for values Provisa keeps of ``columns`` (by table) in a table of its
    own that no statement names, before any is given to the person asking. A filter cannot act on
    them, so one refuses. ``what``: the read as it is recorded if it is denied."""
    rules, _remembered, _asked = await _approval_stage(
        state,
        role_id,
        gov_ctx,
        sql=what,
        tree=None,
        governed_tree=None,
        table_ids=tuple(sorted(columns)),
        views_read=(),
        memo={},
        columns=sorted({name for names in columns.values() for name in names}),
        kept=True,
    )
    if rules:
        from provisa.audit.pipeline import write_denial

        await write_denial(what, role_id, None, gov_ctx, state, named=sorted(columns))  # REQ-1386
        raise ApprovalDenied(_NOT_ON_ENTITY_ROWS)


#: Why a filter on a table refuses a read of an entity table its values were copied to.
_NOT_ON_ENTITY_ROWS = "its filter cannot be applied to the entity values copied from a table"
_NOT_ON_STORED_ROWS = "its filter cannot be applied to the stored rows a view is read from"


class ApprovalDenied(PermissionError):  # REQ-203
    """The approval hook denied a statement."""

    code = "data.approval_denied"

    def __init__(self, reason: str) -> None:
        super().__init__(f"Approval denied: {reason}")
        self.reason = reason
        self.params: dict[str, object] = {"reason": reason}  # a stream's last frame names it too


def relationship_guard_bypassed(role: dict, state: Any, *, statement_opts_out: bool) -> bool:
    """Whether ``role`` may relate tables outside the registered relationships (REQ-264): it
    holds ``ignore_relationships``, or its relationship guard is cleared and the statement opts
    out. Decided here for every statement, raw or compiled, so no surface decides it for itself.

    REQ-693: high-security mode is belts and suspenders — the relationship guard is not
    bypassable there at all. A deployment that improperly granted ignore_relationships (or
    cleared relationship_guard) to a production role does not get a break-out; the grant is
    ignored and every join must exist in the approved relationship catalog."""
    from provisa.security.rights import Capability, has_capability

    if getattr(state, "security_high", False):
        return False
    return has_capability(role, Capability.IGNORE_RELATIONSHIPS) or (
        (not role.get("relationship_guard", True)) and statement_opts_out
    )


def _name_views_as_registered(tree: Any, view_map: Mapping[str, str], gov_ctx: Any) -> bool:
    """Give each view ``tree`` reads under a name in other letter case the name its registered
    table has, in place; whether any was. An unquoted name is read as a view's in any letter case,
    and governance reads a table by its registered name alone: where the view is answered from
    rows of its own, ``SALES.V`` was no table of the reader's, so the approval hook was told no
    column of it and its read was refused."""  # REQ-203, REQ-1157
    import sqlglot.expressions as exp

    from provisa.compiler import temp_tables
    from provisa.compiler.naming import table_id_of
    from provisa.compiler.view_expand import view_of
    from provisa.mv.view_read import view_names

    # REQ-1366: a name governance reads in other letters is still given the registered one here.
    unread = [
        t
        for t in tree.find_all(exp.Table)
        if table_id_of(t, gov_ctx.table_map, folded=False) is None
    ]
    if held := temp_tables.names():  # REQ-615: the session's own, ahead of a view of its name
        unread = [t for t in unread if t.db or held.isdisjoint((t.name, t.name.lower()))]
    if not unread:
        return False
    names = view_names(view_map, gov_ctx.table_map)
    # Each is read, in its scope, before any name changes.
    views = [(t, view_of(t, view_map, names)) for t in unread]
    named = [(t, view) for t, view in views if view is not None and view in gov_ctx.table_map]
    for table, view in named:
        schema, _, name = view.rpartition(".")
        if not table.alias:
            # What the statement's columns are qualified by.
            table.set("alias", exp.TableAlias(this=table.this.copy()))
        table.set("this", exp.to_identifier(name, quoted=True))
        table.set("db", exp.to_identifier(schema, quoted=True))
        table.set("catalog", None)
    return bool(named)


@dataclass
class _GovernedCompiled:
    """A compiled statement the pipeline has governed but not yet routed — the compiled stage's
    counterpart of :class:`_Governed`, kept the same way (REQ-1877). Value-independent: the
    statement's bound values travel separately."""

    sql: str  # after metric expansion
    parsed: Any
    gov_ctx: Any
    table_ids: tuple[int, ...]
    # REQ-2099: the registered views it reads through their expansion (as _Governed.views_read).
    views_read: tuple[int, ...]
    governed_sql: str
    # REQ-913: the governed statement itself, of which ``governed_sql`` is the text (as
    # _Governed.tree).
    governed_tree: Any
    # The session variables ``governed_tree`` reads (as _Governed.settings_read).
    settings_read: frozenset[str]
    # When it reads each relation that keeps versions (as _Governed.travel).
    travel: Any
    # Facts derived from this governed statement, kept with it (as _Governed.memo).
    memo: dict[str, Any] = field(default_factory=dict)


async def _compiled_for_session(
    governed: _GovernedCompiled, session_vars: Mapping[str, str]
) -> _GovernedCompiled:
    """``governed`` with the caller's session variables written into it (as
    :func:`_bound_to_session`)."""
    tree = _with_session_values(governed.governed_tree, session_vars)
    return dataclasses.replace(
        governed,
        governed_tree=tree,
        governed_sql=tree.sql(dialect="postgres"),
        memo=undecided(governed.memo),
    )


async def _govern_compiled(
    statement: EntryStatement,
    view: ModelView,
    session_vars: dict[str, str],
    *,
    sdl_joins: bool,
    as_of: str | None = None,
    narrow: Callable[[Any], Any] | None = None,
) -> _GovernedCompiled:
    """The value-independent half of the compiled stage: metric expansion, write admission,
    validation, governance, on ``view``'s surface. ``statement`` and ``sdl_joins``: see
    :func:`_govern_and_route_compiled` -- the statement as its surface built it, with its bound
    values beside it (REQ-913), governed in place of any parse of text.

    ``session_vars``: the caller's session variables, which a write is admitted on. The governed
    statement still names those it reads (``settings_read``), as one kept for every caller of the
    role must: :func:`_compiled_for_session` writes their values in.

    ``narrow`` (REQ-203): as :func:`_govern_anew`'s."""

    from provisa.audit.pipeline import resolve_table_ids, write_refusals_recorded
    from provisa.compiler.sql_validator import (
        as_postgres,
        built_as_read,
    )
    from provisa.compiler.stage2 import govern, governed_tree, refuse_row_bounds

    state, role_id = view.state, view.role_id
    exec_params = statement.exec_params
    sql = statement.text
    # REQ-913: the surface's own tree, never parsed back from its text. Governed on a copy: the
    # surface keeps its statement (a kept translation, a kept compiled query) and serves it again,
    # and governance rewrites the statement in place (as_postgres, metric expansion). The one copy
    # a compiled statement is given, made only here, where no governed plan was kept (REQ-1877).
    _compiled_tree = statement.tree.copy()
    # The built tree held as a parse of its text holds it, by the same reading the entry's access
    # check (validate_sql) applies: its relation aliases as TableAliases (the Cypher translator's
    # alias_ is a bare Identifier), its calls as the typed nodes a parse builds (transform, trunc,
    # json_extract_scalar), and its lambdas' member reads (x -> x."a") as Dots over the variable.
    _compiled_tree = built_as_read(_compiled_tree)
    # Nothing is defined through a query protocol: the compiled path's statements (Flight, gRPC,
    # Cypher, GraphQL, REST) meet the same refusal the raw-SQL path's do, at the same point —
    # parsed, not yet governed (provisa/compiler/definitions.py).
    from provisa.compiler.definitions import refuse_definition
    from provisa.compiler.served_statements import refuse_unserved

    refuse_definition(_compiled_tree)
    refuse_unserved(_compiled_tree)
    # REQ-870: a function the translation of a graph statement handed on by its caller's name.
    from provisa.pgwire.call_rights import refuse_named_calls

    await refuse_named_calls(_compiled_tree, sql, role_id, state)

    # REQ-1319: the compiled path serves Flight and the gRPC proxy — a metric ask arriving
    # as semantic SQL (metrics.<name>) must expand through the SAME single expansion the
    # raw-SQL path uses. Guarded on a metrics-schema reference, so ordinary compiler
    # output (which never addresses the reserved schema) is untouched.
    _metric_registry = getattr(state, "metrics", {})
    if _metric_registry:
        from provisa.compiler.metric_expand import expand_metric_query

        from provisa.compiler.prepared import metric_tables_from_state

        _expanded = expand_metric_query(
            _compiled_tree,
            _metric_registry,
            metric_tables_from_state(state),
            getattr(state, "relationships", []),
        )
        if _expanded is not None:
            _compiled_tree = _expanded
            sql = _compiled_tree.sql(dialect="postgres")
            # REQ-1319: metric evaluations are traced on the compiled path too.
            from provisa.observability.stage_trace import trace_stage

            trace_stage("metric.expand", sql)

    from provisa.pgwire.governed_plan import role_governance

    ctx = view.surface.context

    gov_ctx = role_governance(state, view.surface, role_id, view.statement)
    if narrow is not None:
        gov_ctx = narrow(gov_ctx)
    with write_refusals_recorded(sql, role_id, _compiled_tree, gov_ctx, state):  # REQ-1386
        # REQ-1157: views are query-only, under any name the reader's governance reads one by.
        _reject_view_writes(_compiled_tree, state, gov_ctx)
        await _reject_unbound_writes(_compiled_tree, state)  # REQ-1491
    # REQ-1163: a GraphQL field's as_of/as_recorded are compiled onto its relation's reference
    # (the SQL call form); lifted here, as on the raw-SQL stage, each reference is read at its
    # own time.
    # REQ-913: lifted off the statement's tree, in place.
    from provisa.mv.time_travel import lift_statement, plain

    _travel = plain(as_of)
    if "=>" in sql:  # REQ-913: walk-test, spares the walk
        # REQ-2401: GraphQL reads an ontology table's history (read_history, below).
        _travel = lift_statement(
            _compiled_tree, state, lambda: gov_ctx, ctx, as_of, reads_history=True
        )
        if _travel.by_alias:
            sql = _compiled_tree.sql(dialect="postgres")
    # REQ-2219: the first governance rule (see govern_statement).
    from provisa.compiler.entitlement_rule import entitlement_violations

    _outside = entitlement_violations(
        _compiled_tree,
        _entitlement_statement(_compiled_tree, gov_ctx, state),
        gov_ctx,
    )
    if _outside:
        from provisa.audit.pipeline import write_denial

        from provisa.compiler.sql_validator import GovernanceRefused

        await write_denial(sql, role_id, _compiled_tree, gov_ctx, state)
        raise GovernanceRefused(_outside)
    # ONE semantic statement, as on the raw-SQL stage: every view is replaced by its SQL before
    # governance (provisa.mv.view_read), in the statement's tree (REQ-913).
    _views: dict[str, str] = {}
    # REQ-2099: as on the raw path -- the views read through their expansion; none without views.
    _views_read: tuple[int, ...] = ()
    # As on the raw path: ``_marked`` governed, ``_validated`` judged; None: it reads no view.
    _marked: Any = None
    _validated: Any = None
    _view_map = getattr(state, "view_sql_map", None)
    if _view_map:
        from provisa.mv.view_read import semantic_trees, view_names, views_read

        if _name_views_as_registered(_compiled_tree, _view_map, gov_ctx):
            sql = _compiled_tree.sql(dialect="postgres")
        _views = views_read(_compiled_tree, _view_map, view_names(_view_map, gov_ctx.table_map))
        # REQ-039: governance reads each view body as marked; every other use reads it unmarked.
        _trees = semantic_trees(_compiled_tree, _view_map, state, gov_ctx)
        if _trees is not None:
            from provisa.compiler.stage2 import unmarked_tree
            from provisa.mv.view_read import expanded_views

            _marked, _validated = _trees
            _views_read = expanded_views(_marked, gov_ctx.table_map)
            _compiled_tree = unmarked_tree(_marked)
            sql = _compiled_tree.sql(dialect="postgres")
    _views_expanded = _marked is not None
    await _guard_complexity(sql, role_id, _compiled_tree, gov_ctx, ctx, state)
    # The V-rules every statement meets (a masked column in a filter, a hidden column, tables
    # related outside the approved relationships, …), on the compiled path too. The relationship
    # guard (REQ-603) is skipped only where the GraphQL SDL defined the joins, or by the one
    # bypass rule the raw-SQL stage uses (never in high-security mode, REQ-693). Decided once
    # here: the governed statement is kept, so a repeat of it is not checked again.
    from provisa.compiler.sql_validator import validate_sql

    _role = view.role
    _reader_bypass = relationship_guard_bypassed(
        _role, state, statement_opts_out=statement.opts_out
    )
    violations = await _off_loop(
        validate_sql,
        _validated if _views_expanded else _compiled_tree,
        ctx,
        gov_ctx,
        _role,
        getattr(state, "tables", []),
        bypass_relationship_guard=sdl_joins or _reader_bypass,
        bypass_uncovered_relationships=True,
        view_commands=view_commands(state),
    )
    if sdl_joins and not _reader_bypass:
        # The SDL defined the statement's own joins; a view's joins are its author's, and the
        # guard holds them for this reader. REQ-913: each definition judged as its tree, read
        # once and cached by its text (view_expand.parsed_view), as the expansion reads it.
        from provisa.compiler.view_expand import parsed_view

        for _view_sql in _views.values():
            violations += [
                v
                for v in await _off_loop(
                    validate_sql,
                    parsed_view(_view_sql),
                    ctx,
                    gov_ctx,
                    _role,
                    getattr(state, "tables", []),
                    bypass_uncovered_relationships=True,
                )
                if v.code == "V002"
            ]
    if violations:
        from provisa.audit.pipeline import write_denial

        from provisa.compiler.sql_validator import GovernanceRefused

        await write_denial(sql, role_id, _compiled_tree, gov_ctx, state)  # REQ-1386
        raise GovernanceRefused(violations)

    # REQ-913: read as written for validation; from here on as PostgreSQL reads it.
    _compiled_tree = as_postgres(_compiled_tree)
    if _views_expanded:
        _marked = as_postgres(_marked)
    _table_ids = tuple(resolve_table_ids(_compiled_tree, gov_ctx))  # REQ-1897

    # REQ-430: a similar search's registered models' dimensions, as on the raw path above.
    from provisa.vector import similarity as _similarity

    if _similarity.mentions(sql):
        _registry = await vector_registry(state)
        gov_ctx.embedding_dims = {m.id: m.dimensions for m in _registry.list_enabled()}
    # REQ-863 pipeline order: governance → post-governance optimization → routing.
    # REQ-1882: off-loaded, same rationale as the raw-SQL path's own apply_governance call above.
    # REQ-913: the governed statement is a tree from here to emission, as on the raw path.
    from provisa.compiler.row_pairs import compared_directly
    from provisa.compiler.write_admission import is_write

    _admission_vars = session_vars if is_write(_compiled_tree) else None
    with write_refusals_recorded(sql, role_id, _compiled_tree, gov_ctx, state):  # REQ-1386
        refuse_row_bounds(_compiled_tree, gov_ctx)
        # REQ-603: judged above as the graph translator wrote it; two hops of a MATCH are held
        # apart by comparing their rows from here on, before the rules and masks are applied.
        if _marked is not None:  # the views are expanded
            # The marked statement is governed in place: nothing reads it after.
            governed_statement = await _off_loop(
                governed_tree, compared_directly(_marked), gov_ctx, _admission_vars, exec_params
            )
        else:
            governed_statement = await _off_loop(
                govern,
                compared_directly(_compiled_tree.copy()),
                gov_ctx,
                _admission_vars,
                exec_params,
            )
    # REQ-2109: the versions read is applied to the governed statement, as on the raw-SQL stage:
    # its reads of the recorded time are Provisa's own, not judged against the caller's grants.
    from provisa.mv.bitemporal_tables import read_versions

    # REQ-2131, REQ-2249: a stored view under the reader's row rules and masks, as on the raw-SQL
    # stage.
    from provisa.mv.view_read import read_stored_view_tree

    await read_stored_view_tree(governed_statement, state, gov_ctx, _travel)
    # REQ-1893: after the stored views, whose rules read tables of versions too.
    read_versions(governed_statement, state, gov_ctx, _travel)
    governed_sql = governed_statement.sql(dialect="postgres")
    return _GovernedCompiled(
        sql,
        _compiled_tree,
        gov_ctx,
        _table_ids,
        _views_read,
        governed_sql,
        governed_statement,
        _settings_read(governed_statement, governed_sql),
        travel=_travel,
    )


def _engine_session_hints(
    state: Any,
    sources: Any,
    session_props: dict[str, str] | None,
    exec_sql: str,
    *,
    writes: bool,
    tree: Any = None,
) -> dict[str, str] | None:  # REQ-281, REQ-910, REQ-348
    """The engine session properties one compiled statement runs with: each source's federation
    hints (translated from the ``@provisa`` vocabulary), then the request's own properties and the
    statement's comment hints filling only what the operator left open — and no fault-tolerant
    retry for a write or a read of a non-replayable connector (:func:`_no_retry`). A recursive
    statement (``tree``, its compiled AST) runs with the maximum recursion depth (REQ-348)."""
    from provisa.compiler.directives import merge_session_props, translate_federation_hints
    from provisa.compiler.hints import extract_hints, recursion_session_props

    _, comment_hints = extract_hints(exec_sql)
    operator_hints: dict[str, str] = recursion_session_props(tree) if tree is not None else {}
    for sid in sources or ():
        operator_hints.update(
            translate_federation_hints(getattr(state, "source_federation_hints", {}).get(sid, {}))
        )
    hints = merge_session_props(operator_hints, session_props or {}, comment_hints)
    if _no_retry(state, sources, writes=writes):
        hints = {**hints, "retry_policy": "NONE"}
    return hints or None


async def _route_compiled(
    sql: str,
    role_id: str,
    state: Any,
    *,
    role: dict,
    ctx: Any,
    gov_ctx: Any,
    governed_sql: str,
    governed_tree: Any,
    compiled_tree: Any,
    table_ids: tuple[int, ...],
    views_read: tuple[int, ...],
    audit: Any,
    cache_hint: CacheHint,
    exec_params: list | None,
    api_args: dict | None,
    deliver: Delivery | None,
    buffered: bool,
    memo: dict[str, Any],
    cache_params: list,
    cache_missed: tuple[tuple[int, ...] | None, ...],
    row_level: "_RowLevelBounds",
    travel: Any,
    as_of: str | None = None,
    steward_hint: str | None = None,
    session_props: dict[str, str] | None = None,
    api_compiled: Any | None = None,
    extra_selections: dict | None = None,
    explain: bool | None = None,
    approval_asked: bool,
    keeps_compiled: bool = False,
) -> _Plan:
    """The per-call half of the compiled stage: optimization, routing and the plan. ``memo`` is
    the governed statement's own (see :func:`_kept_lowering`). ``as_of`` reads bitemporal views
    as of that time (REQ-1163); ``steward_hint`` is the request's route hint; ``session_props``
    are the request's engine session properties, filling only what the operator left open
    (REQ-281).

    REQ-074/REQ-1386: ``audit`` is the record the compiled surfaces (GQL, Cypher, Flight, gRPC)
    open like the raw-SQL path — the terminal finalizes it. REQ-544 (amended 2026-09-30):
    ``cache_hint`` is the response-cache opt-in the REQUEST carried, handed through unchanged.
    ``governed_tree`` is the governed statement itself (REQ-913), of which ``governed_sql`` is the
    text: each stage below reads a copy of its own."""
    from provisa.compiler.sql_rewrite import (
        lowered_to_catalog_physical,
        lowered_to_physical,
    )
    from provisa.transpiler.router import Route
    from provisa.federation.typed_transpile import direct_column_types, direct_engine_kind

    _compiled_tree = compiled_tree
    _table_ids = table_ids
    # REQ-2253: as on the raw-SQL path -- per call, since the governed half is kept and reused.
    from provisa.security.selected_domains import refuse_outside

    refuse_outside(state, _table_ids)
    _audit = audit
    _cache_hint = cache_hint
    # A write on a compiled surface (a GraphQL mutation, a Cypher write over HTTP or Bolt) ends
    # like one on the raw-SQL surfaces: nothing cached, the steps after a write at the terminal.

    from provisa.compiler.write_admission import written_table_id

    _is_write = _kept_is_write(memo, _compiled_tree)
    if explain is not None:
        # REQ-1519: as on the raw-SQL stage. A write is never explained (EXPLAIN ANALYZE would
        # perform it), and an EXPLAIN has no result set to deliver.
        if _is_write:
            raise ValueError("EXPLAIN is only supported for read statements")
        if deliver is not None or buffered:
            raise ValueError("EXPLAIN cannot be combined with result delivery")
        # REQ-2426: as on the raw-SQL stage, a view's plan is its definition, expanded.
        from provisa.api.view_definitions import refuse_withheld_explain

        refuse_withheld_explain(state, role_id, (*_table_ids, *views_read))
    _written_table_id = written_table_id(_compiled_tree, gov_ctx) if _is_write else None
    from provisa.codesource.writes import is_code_table

    from provisa.audit.pipeline import begin_audit
    from provisa.compiler.directives import NO_CACHE_HINT
    from provisa.compiler.sql_rewrite import governed_step

    async def _routed_step(
        statement: Any,
        values: list | None,
        *,
        step_table_ids: tuple[int, ...] = table_ids,
        step_travel: Any = travel,
        step_as_of: str | None = as_of,
        step_audit: Any = None,
    ) -> _Plan:
        # A statement cut out of the governed one, routed here as the governed statement it is,
        # so what the statement was governed with holds on the rows it reads.
        return await _route_compiled(
            sql,
            role_id,
            state,
            role=role,
            ctx=ctx,
            gov_ctx=gov_ctx,
            governed_sql=statement.sql(dialect="postgres"),
            governed_tree=governed_step(statement.copy()),
            compiled_tree=statement,
            table_ids=step_table_ids,
            views_read=views_read,
            # A write's steps are the statement's one record; a parameter's values are read first,
            # under a record of their own (_key_reader).
            audit=step_audit,
            cache_hint=NO_CACHE_HINT,
            exec_params=values,
            api_args=None,
            deliver=None,
            buffered=False,
            memo={},
            cache_params=list(values or []),
            cache_missed=(),
            row_level=_RowLevelBounds.of(
                functools.partial(_kept_pk_bounds, {}, statement, state, values)
            ),
            travel=step_travel,
            as_of=step_as_of,
            steward_hint=steward_hint,
            approval_asked=approval_asked,
        )

    if _is_write:
        # A write in steps: its key read, and each write by key.
        assert _written_table_id is not None

        async def _read_keys(read_tree: Any, given: list | None = exec_params) -> _Plan:
            return await _routed_step(read_tree, given)

        _written = _CompiledWrite(
            governed_sql, governed_tree, _compiled_tree, role_id, table_ids, gov_ctx, ctx
        )
        if is_code_table(state, _written_table_id):
            # REQ-2100: a GraphQL mutation or a Cypher write on a code table, carried out by its
            # bound command.
            return await _code_write_plan(
                _written,
                _written_table_id,
                tree=governed_tree.copy(),
                params=exec_params,
                audit=audit,
                state=state,
                read=_read_keys,
                approval_asked=approval_asked,
            )
        # REQ-039: a write led by WITH on a source that cannot run one, in two steps.
        _keyed = await _keyed_write_plan(
            _written,
            _written_table_id,
            params=exec_params,
            audit=audit,
            state=state,
            read=_read_keys,
            route_write=_routed_step,
            ctx=ctx,
            approval_asked=approval_asked,
        )
        if _keyed is not None:
            return _keyed

    # Post-governance optimization stage (may REMOVE sources): lower to catalog-physical, then
    # inline hot/API tables as VALUES CTEs, prune unreachable union branches, and rewrite cached
    # tables. This MUST complete before extract_sources/decide_route so routing observes the
    # reduced source set (a query whose second source is fully inlined collapses to DIRECT).
    # REQ-1882: off-loaded, same rationale as the raw-SQL path's rewrite call above.
    _exec_tree = await _kept_lowering(
        memo,
        # REQ-913: lowered on a copy of the governed tree.
        lambda: lowered_to_catalog_physical(governed_tree.copy(), ctx),
    )
    # REQ-913, REQ-1877: the kept lowering is never changed. Each stage below that changes the
    # tree it is handed is handed a copy the first time one would change it (``_exec_tree is
    # _kept`` until then); a repeat no stage changes reads the kept tree and copies nothing.
    _kept = _exec_tree
    _view_map = getattr(state, "view_sql_map", None)
    # A view the statement does not reference is answered by none of the view stages: they change
    # only a reference to a view (read_views_at, answered_views).
    if _view_map and _kept_refs_view(memo, governed_tree, _view_map, gov_ctx):
        from provisa.compiler.sql_rewrite import refuse_brought_in
        from provisa.mv.view_read import answered_views, read_views_at

        _exec_tree = _exec_tree.copy()

        # Optimization, as on the raw-SQL stage: a view governance kept as its reference is
        # answered here (REQ-1163: a bitemporal view is read at its reference's time, else the
        # request's).
        _exec_tree = read_views_at(_exec_tree, state, travel)
        _exec_tree = answered_views(_exec_tree, _view_map, state, as_of=travel.default)
        refuse_brought_in(_exec_tree, ctx)  # REQ-039: the tables the views' SQL reads
    # REQ-2109: a table updated in place is read from its version log at its reference's time.
    from provisa.mv.bitemporal_capture import read_logs
    from provisa.mv.time_travel import as_travel, read_history, read_snapshots

    # Each changes a statement only for a request that reads other than current state.
    _history_read = False
    if as_travel(travel).travels():
        if _exec_tree is _kept:
            _exec_tree = _exec_tree.copy()
        _exec_tree = read_logs(_exec_tree, state, ctx, travel)
        # REQ-372: an Iceberg or Delta table read at a recorded time reads that snapshot.
        _exec_tree = read_snapshots(_exec_tree, ctx, travel)
        # REQ-2401: an ontology table read at an instant reads the model's commit then.
        _history_read = await read_history(_exec_tree, state, ctx, travel)
    from provisa.vector import similarity as _similarity

    if exec_params and _similarity.mentions(governed_sql):  # REQ-913: walk-test
        # REQ-429/430: a similar search's query value made a vector of the column's model.
        exec_params = await _similarity.bind_tree_query_vectors(
            governed_tree, exec_params, await vector_registry(state)
        )
    # REQ-1986: the one step that binds the statement's parameters, as on the raw-SQL stage.
    # REQ-2031: a table kept for good is read from its landed rows, a parameter filtering them.
    # It changes a statement that names a parameter column, in place.
    if _exec_tree is _kept and _kept_binds(memo):
        _exec_tree = _exec_tree.copy()
    _bound = await _bound_statement(
        _exec_tree,
        exec_params,
        state,
        ctx,
        # REQ-2099: a feed's source is read inside an expanded view body too.
        (*_table_ids, *views_read),
        _key_reader(
            table_ids,
            gov_ctx,
            state,
            # Cut out after the statement's times were read (read_views_at, read_logs,
            # read_snapshots, read_history above): it reads at none again.
            lambda key, ids: _routed_step(
                key,
                None,
                step_table_ids=ids,
                step_travel=as_travel(None),
                step_as_of=None,
                step_audit=begin_audit(
                    key.sql(dialect="postgres"), role_id, key, gov_ctx, state.model_stamp
                ),
            ),
        ),
        code_table_ids=_table_ids,
        kept_unbound=_exec_tree is _kept and not _kept_binds(memo),
    )
    _exec_tree, _read_args = _bound.tree, _bound.reads
    exec_params = _bound.params if _bound.params != (exec_params or []) else exec_params
    _nf_args = {**(api_args or {}), **_bound.nf_args} or None
    if api_compiled is not None:
        from provisa.api.data.hydration import _hydrate_api_tables_before_engine

        # The API stage's fills for a compiled GraphQL read, before the optimization stage reads
        # them: a child endpoint joined to its parent is fetched for the parent's keys in one
        # batch, a path-parameter endpoint once per parent key (api_source.fill_cache).
        await _hydrate_api_tables_before_engine(api_compiled, ctx, state)
    # Taken before routing: what a lowering of a statement rows held hot were put into is kept
    # under (_hot_lowered).
    _hot = await _hot_rows(
        state,
        memo,
        _table_ids,
        views_read,
        governed_sql,
        governed_tree,
        gov_ctx,
        ctx,
        is_mutation=_is_write,
        steward_hint=steward_hint,
        keeps_compiled=keeps_compiled,
    )
    _hot_gen = (
        _hot.generation
        if _hot is not None
        and _exec_tree is _kept
        and not _read_args
        and not _nf_args
        and not extra_selections
        else None
    )
    # Route on the OUTPUT of the optimization stage (REQ-863): sources whose every referenced
    # table was inlined/pruned drop out of the routing set.
    with _answered_from(_hot):
        (
            _exec_tree,
            decision,
            _optimized,
            sources,
            _opts,
            _held_rows,
        ) = await _route_by_model(
            _exec_tree,
            governed_sql,
            gov_ctx,
            ctx,
            state,
            role_id,
            governed_tree=governed_tree,
            table_ids=_table_ids,
            views_read=views_read,
            nf_args=_nf_args,
            # REQ-031: a write goes to its source's own driver. The engine reaches an attached source
            # (sqlite, a DuckDB file) through a view, which takes no write.
            is_mutation=_is_write,
            steward_hint=steward_hint,
            extra_selections=extra_selections,
            read_args=_read_args,
            kept_shape=_kept_lowering_text(memo) if _exec_tree is _kept else None,
            memo=memo,
            keeps_compiled=keeps_compiled,
        )
    _routed_out = _exec_tree if not _history_read else None
    # REQ-2401: the ontology's history is in the routed tree alone, so a direct route reads that
    # tree, never the governed statement lowered afresh.
    _optimized = _optimized or _history_read
    # REQ-1910: the sources are known now — a window opened on one of them covers this request.
    await extend_trace_scope_to_sources(state, role_id, frozenset(sources))

    from provisa.compiler import temp_tables

    if decision.route != Route.ENGINE and temp_tables.reads(compiled_tree):
        # REQ-615, REQ-2176: a session's temporary table is held in the engine's store, so a
        # compiled read of one (a Cypher read over the session's ephemeral graph) is computed by
        # the engine, whatever else it reads -- as on _govern_and_route.
        from provisa.transpiler.router import RouteDecision

        decision = RouteDecision(
            route=Route.ENGINE,
            source_id=None,
            dialect=None,
            reason="query reads a temporary table of its session",
        )
    # REQ-135/REQ-1163: a view is replaced by its SQL before governance (view_read.
    # semantic_statement), so the governed statement names only the tables it reads, and the
    # DIRECT lowering below is built from it. A view KEPT through governance -- materialized and
    # seen whole by the reader, another region's copy, a bitemporal view -- still names its view
    # here; no source's driver knows it, and its rows are put in at optimization. It goes to the
    # engine, as on _govern_and_route (the raw-SQL/pgwire path).
    if _view_map and decision.route != Route.ENGINE:
        if _kept_refs_view(memo, governed_tree, _view_map, gov_ctx):
            from provisa.transpiler.router import RouteDecision

            decision = RouteDecision(
                route=Route.ENGINE, source_id=None, dialect=None, reason="query references a view"
            )

    from provisa.executor.redirect import split_delivery

    _materialize, auto_deliver = split_delivery(
        deliver, role=role_id, buffered=buffered, is_write=_is_write
    )
    # REQ-1194/REQ-1195: sink delivery materializes via the federation engine's CTAS terminal, so the
    # plan MUST carry engine-physical SQL. Force ENGINE regardless of the route the rows would take.
    if _materialize is not None and decision.route != Route.ENGINE:
        from provisa.transpiler.router import RouteDecision

        decision = RouteDecision(
            route=Route.ENGINE, source_id=None, dialect=None, reason="result delivery requested"
        )

    # REQ-1224 (Defect 4): buffered-transport auto threshold — the terminal decides inline-vs-CTAS.
    # None when redirect is disabled (opt-in), unless the request names its own (REQ-137).
    # REQ-1224 (amended 2026-10-01): the threshold does not choose the route. A read the router
    # sends to one source's own driver stays there and is bounded by a threshold+1 probe at the
    # terminal; the engine-physical form is derived only if the result does not fit.
    _probe_direct = (
        auto_deliver is not None
        and _direct_terminal_serves(decision, state)
        and _kept_probe_bounds(memo, governed_tree)
    )
    if auto_deliver is not None and decision.route != Route.ENGINE and not _probe_direct:
        from provisa.transpiler.router import RouteDecision

        decision = RouteDecision(
            route=Route.ENGINE,
            source_id=None,
            dialect=None,
            reason="buffered-transport auto-delivery",
        )

    async def _engine_form(_tree2: Any) -> tuple[str, Any, str]:
        """The routed catalog-physical statement ``_tree2`` as the engine runs it, changed in
        place: the literal-predicate carry and catalog fold applied, then written once for the
        plan, and the engine's physical tree with its render (see :func:`_kept_engine_form`,
        which keeps them with the governed statement)."""
        from provisa.federation.query_residency import other_region_read_catalogs

        _known_cats = (
            set(getattr(state, "source_catalogs", {}).values())
            | {"iceberg", "otel", "results"}
            | other_region_read_catalogs(state)  # REQ-1921/1922: another region's stores
        )
        import sqlglot.expressions as _exp2
        from provisa.api.data.materialization import _lookup_gql_remote_table as _lookup_gql2
        from provisa.api.data.materialization import read_apis_by_stored_names

        _name_kept_copies_by_schema(_tree2, _known_cats, state.federation_engine)
        try:
            for _tbl2 in _tree2.find_all(_exp2.Table):
                if _tbl2.catalog and _tbl2.catalog not in _known_cats:
                    _, _gql_tbl2 = _lookup_gql2(state, _tbl2.name)
                    if _gql_tbl2 is not None and _gql_tbl2.get("required_args"):
                        _req2 = [a["name"] for a in _gql_tbl2["required_args"]]
                        raise ValueError(
                            f"Table {_tbl2.name!r} requires filter(s) {_req2} — "
                            "add a WHERE clause with the required parameter(s)"
                        )
        except ValueError:
            raise
        # REQ-1880: same literal-predicate carry the raw-SQL path applies (one helper, both paths).
        # REQ-913: every step below changes the one routed tree.
        await propagate_literal_predicates(_tree2, state)
        if state.federation_engine.dialect == "trino":
            # REQ-039, REQ-151: the raw-SQL path's same read of a MongoDB path column at its path
            # in the document Trino's live catalog holds (one helper, both paths).
            await _read_document_paths(_tree2, state)
        if state.federation_engine.dialect == "clickhouse":
            # REQ-2267: same push the raw-SQL/pgwire path applies in route_governed — the
            # compiled path (GraphQL, Cypher, REST, gRPC, Flight SQL) also runs through
            # _engine_form, so without this call every non-pgwire front door returned zero rows
            # from a ClickHouse code source.  One helper (_push_nf_into_select), both paths.
            from provisa.compiler.sql_rewrite import push_nf_into_subqueries

            push_nf_into_subqueries(_tree2)
        # REQ-301: after the push above, whose conditions read a column as governance does.
        read_apis_by_stored_names(state, _tree2)
        # REQ-1730: mirrors _govern_and_route_planned's identical fold — PostgreSQL cannot express
        # a catalog.schema.table reference (no cross-database queries), so an engine that declares
        # catalog_qualified=False needs the catalog folded into the schema name here too, or a
        # multi-source query on the compiled path (GQL/Cypher/Flight/gRPC) fails with "cross-
        # database references are not implemented" — confirmed live: federated_join over GraphQL
        # against the pg engine, which the raw-SQL/pgwire path handles fine because only that path
        # applied this fold before now.
        if not state.federation_engine.engine.catalog_qualified:
            from provisa.compiler.sql_rewrite import catalog_folded_into_schema

            catalog_folded_into_schema(_tree2)
        # REQ-913: written once, for the plan's exec_sql; the tree goes on to the engine.
        _exec_sql = _tree2.sql(dialect="postgres")
        # REQ-2236: the compiled path's statement is Provisa's own, from a graph IR. REQ-913: the
        # physical statement as its tree, written from a copy so the kept tree stays as produced.
        _tree = state.federation_engine.physical_tree(_tree2, generated=True)
        return _exec_sql, _tree, state.federation_engine.render(_tree.copy())

    async def _engine_forms(_routed: Any) -> tuple[str, Any, str]:
        # The routed statement written once, as the key its engine form is kept under: the kept
        # lowering's kept text when no stage changed it. _engine_form changes the tree it is
        # handed: the kept lowering is handed as a copy (REQ-913).
        _unchanged = _routed is _kept
        _engine_sql, _tree, _physical = await _kept_engine_form(
            memo,
            _kept_lowering_text(memo) if _unchanged else _routed.sql(dialect="postgres"),
            state,
            lambda: _engine_form(_routed.copy() if _unchanged else _routed),
            indexes=source_indexes.turn(state, None),
        )
        # REQ-041/402: RLS is added to the governed semantic SQL as a
        # current_setting('provisa.<var>') predicate. The request's literal is already
        # substituted on every route before routing (resolve_settings on the governed
        # statement, REQ-1120/REQ-1682), so DIRECT lowers the resolved tree. The engine form
        # is resolved here as well, so the federation engine (which has no current_setting)
        # never receives the function, whatever the requesting query language.
        from provisa.core.request_context import session_vars_for

        _session_vars = session_vars_for(role)  # REQ-1682
        # REQ-913: walk-test -- a statement naming no current_setting has no term to resolve;
        # what is resolved is decided on the tree (resolve_settings), never on the text.
        if "current_setting" not in _physical.lower():
            return _engine_sql, _tree, _physical
        _resolved = resolve_settings(_tree, _session_vars)  # a resolved copy of the kept tree
        return _engine_sql, _resolved, state.federation_engine.render(_resolved.copy())

    # (Removed 2026-09-26, REQ-1864 reversal:) a single-source neo4j pattern previously
    # reverse-compiled governed_sql back to Cypher (best_effort_cypher_for_sql) and forced
    # Route.DIRECT so Neo4j itself could resolve the join. Reverted: direct Cypher execution
    # requires a general method to resolve arbitrary SQL join patterns back into correct Cypher,
    # which the reverse compiler does not have (it mis-translated a reshaped junction table).
    # Row-level materialization (REQ-1865) is the sanctioned mechanism for neo4j read performance
    # instead. A single-source neo4j query now always falls through to Route.ENGINE.
    await _await_source_servers(decision, sources, state)
    if decision.route == Route.ENGINE:
        from provisa.api.data.materialization import land_direct_reads, tables_landed_direct

        # REQ-2100: a code source's own statement the engine runs after all is landed for it,
        # in place.
        if _exec_tree is _kept and tables_landed_direct(state, _table_ids, _exec_tree):
            _exec_tree = _exec_tree.copy()
        _exec_tree, exec_params = await land_direct_reads(
            _exec_tree, exec_params, state, _table_ids
        )
        # Before the engine's form is made of it, in place.
        _stored = _stored_views_read(memo, _exec_tree, state, kept=_exec_tree is _kept)
        _shown = _as_shown(explain, governed_tree, _exec_tree)
        _exec_sql, physical_tree, physical_sql = await _engine_forms(_exec_tree)
        _hints = _engine_session_hints(
            state, sources, session_props, _exec_sql, writes=_is_write, tree=_compiled_tree
        )
        _stages = None
        if explain is not None:
            from provisa.executor.explain import wrap_explain

            _stages = ExplainStages(sql, governed_sql, _exec_sql, physical_sql)  # REQ-2222
            if _shown is not None:
                _shown_sql, _, _shown_physical = await _engine_form(_shown.routed)
                _stages = ExplainStages(
                    sql, _shown.governed.sql(dialect="postgres"), _shown_sql, _shown_physical
                )
            physical_sql = wrap_explain(
                physical_sql, state.federation_engine.dialect, analyze=explain
            )
        return _Plan(
            route=Route.ENGINE,
            approval_asked=approval_asked,
            stages=_stages,
            sql=governed_sql,
            governed_tree=governed_tree,
            result_shape=_kept_result_shape(memo, governed_tree, gov_ctx.table_map, ctx, state),
            source_id=None,
            dialect=state.federation_engine.dialect,
            product=_engine_product(state),
            exec_params=exec_params,
            exec_sql=_exec_sql,
            physical_sql=physical_sql,
            physical_tree=physical_tree,
            stored_views=_stored,
            engine_explain=explain,
            session_hints=_hints,
            materialize=_materialize,  # REQ-1194/REQ-1195: sink delivery inherited by every transport
            auto_deliver=auto_deliver,  # REQ-1224: buffered-transport auto threshold (terminal decides)
            span_attrs=_kept_span_attrs(memo, governed_tree, role_id, sql, _audit),
            audit=_audit,  # REQ-074/REQ-1386: finalized at the terminal
            stamp=_mint_stamp(),  # governed-provenance: minted at the top of the pipeline
            # REQ-1517: the plan reports how it was built (sources, route reason, optimizations).
            sources=frozenset(sources),
            route_reason=decision.reason,
            optimizations=_opts,
            held_read=_held_rows,
            pk_bounds=_row_level_bounds(Route.ENGINE, row_level),  # REQ-1865, REQ-1915
            # REQ-1897: the compiled surfaces (GraphQL-via-plan, Cypher, REST, JSON:API, gRPC)
            # hand this function a read the compiler built from a query AST; writes take the
            # mutation executor, never this path. A sink delivery returns a handle, not rows.
            response_cacheable=deliver is None and not _is_write and explain is None,
            writes_tables=_is_write,
            written_table_id=_written_table_id,
            ctx=ctx,
            cache_sql=governed_sql,
            cache_params=cache_params,
            cache_travel=travel,
            cache_missed=cache_missed,
            role_id=role_id,  # REQ-1897
            table_ids=_table_ids,  # REQ-1897
            read_table_ids=_read_by(_table_ids, governed_tree, gov_ctx),
            cache_table_ids=_kept_by(_cache_hint, _table_ids, governed_tree, gov_ctx),
            cache_opt_in=_cache_hint.opt_in,  # REQ-544 (amended)
            cache_ttl=_cache_hint.ttl,
        )
    else:
        dialect = decision.dialect or "postgres"
        from provisa.compiler.sql_rewrite import (
            FLAT_NAMESPACE_SOURCES,
            UPPER_FOLDING_SOURCES,
            strip_schema_tree,
        )

        _direct_sid = decision.source_id
        assert _direct_sid is not None  # a DIRECT decision names its source (decide_route)
        _flat = state.source_types.get(_direct_sid) in FLAT_NAMESPACE_SOURCES
        _quoted = state.source_types.get(_direct_sid) in UPPER_FOLDING_SOURCES  # REQ-1671
        # REQ-1224: a buffered read is bounded at threshold+1 rows for the probe — the same
        # bound governance applies for a role's row ceiling (stage2.apply_row_cap).
        _cap = auto_deliver.config.threshold + 1 if _probe_direct and auto_deliver else None
        # Direct route lowers the OPTIMIZED SQL (REQ-863): when the optimization stage inlined a
        # VALUES CTE, strip the catalog so a native driver addresses schema.table with the CTE
        # carried onto the direct path. With no optimization the lowering is a function of the
        # governed text, the role's compilation context and the destination — not of the bound
        # values — so it is kept with the governed statement (as route_governed keeps its own).
        _direct_key = (
            f"direct_sql\x00{_direct_sid}\x00{dialect}\x00{_flat}\x00{_cap}\x00{zone_cache_key()}"
            f"\x00{source_indexes.turn(state, _direct_sid)}"
            # REQ-1660: what the route's file declared may be of an earlier turn than the rest.
            f"\x00{decision.declared.turn if decision.declared else None}"
        )
        _hot_direct = (
            _hot_lowered(memo, _direct_key, _hot_gen, _opts)
            if _optimized and _exec_tree is _routed_out
            else None
        )

        from provisa.transpiler.transpile import lowered_statement

        def _to_lower(governed: Any, routed_tree: Any) -> tuple[Any, dict[str, Any]]:
            """What ``lowered_statement`` lowers for the source, and how: the physical statement
            of the governed tree or, where the optimization stage changed it, of the routed one
            (its text is ``written``); neither is changed."""
            if _optimized:
                from provisa.compiler.sql_rewrite import strip_catalog_tree

                # A copy: the routed tree is the engine landing's, below, as it is.
                physical = strip_catalog_tree(routed_tree.copy())
            else:
                physical = lowered_to_physical(governed.copy(), ctx)
            if _flat:
                strip_schema_tree(physical)
            if _cap is not None:
                from provisa.compiler.stage2 import apply_row_cap

                physical = apply_row_cap(physical, _cap)
            # REQ-345: governed for its role, and kept with that role's governed statement: a table
            # joined for its key alone is left out where the source's own foreign key says its row
            # is there. The source's statement alone, which reads both tables at one moment: the
            # engine's may read a copy of one.
            from provisa.transpiler.key_only_nodes import without_key_only_nodes

            physical = without_key_only_nodes(
                physical, source_indexes.values_of(state, _direct_sid)
            )
            # The physical statement as the plan reports it, written before the dialect's
            # transpile takes the tree.
            physical_sql = physical.sql(dialect="postgres")
            from provisa.transpiler.nested_reads import mark_indexes, mark_values
            from provisa.transpiler.null_order import mark_required

            # REQ-2404: each nested read is stated by the indexes its table has at the source.
            mark_indexes(physical, source_indexes.of_source(state, _direct_sid))
            mark_values(physical, source_indexes.values_of(state, _direct_sid))
            # REQ-2404: a key its source never holds a null in is ordered by alone.
            mark_required(physical, source_indexes.required_of(state, _direct_sid))
            mark_file_columns(physical, state, _direct_sid, decision.declared)  # REQ-1660

            # REQ-913: lowered once for the source's dialect and kept as its tree; the values are
            # bound at the terminal (_Plan.bound_statement).
            return physical, dict(
                pgvector=_similarity.mentions(physical_sql)
                and state.source_pools.vector_capability(_direct_sid) == "pgvector",
                quote_identifiers=_quoted,
                # REQ-2236: Db2 and SAP HANA write by their operands' registered types.
                column_types=direct_column_types(state, _direct_sid, dialect),
                # REQ-2236: the product a dialect two products share is written for.
                engine_kind=direct_engine_kind(dialect, state.source_types.get(_direct_sid)),
                # REQ-2236: the compiled path's statement is Provisa's own, from a graph IR.
                generated=True,
                # As a source of PostgreSQL's dialect is sent it (direct_physical).
                json_build_object=dialect == "postgres",
                # REQ-2403: the physical statement's text, written above; the marks since are the
                # tables' meta, which no text holds.
                written=physical_sql,
            )

        if _hot_direct is not None:
            _direct = _hot_direct.cached()
        else:
            _direct = None if _optimized else memo.get(_direct_key)
        if _direct is None:
            _physical, _how = _to_lower(governed_tree, _exec_tree)
            _lowered_direct = lowered_statement(_physical, dialect, **_how)
            _direct = (_lowered_direct, _lowered_direct.text(), _how["written"])
            if not _optimized:
                memo[_direct_key] = _direct
            elif _hot_direct is not None:
                _hot_direct.keep(_direct)
        _lowered_direct, sql_to_run, physical_sql = _direct

        async def _engine_landing() -> Any:
            return (await _engine_forms(_exec_tree))[1]

        _stages = None
        if explain is not None:
            from provisa.executor.explain import wrap_explain

            _stages = ExplainStages(  # REQ-2222
                sql, governed_sql, _exec_tree.sql(dialect="postgres"), sql_to_run
            )
            _shown = _as_shown(explain, governed_tree, _exec_tree)
            if _shown is not None:
                _physical, _how = _to_lower(*_shown)
                _stages = ExplainStages(
                    sql,
                    _shown.governed.sql(dialect="postgres"),
                    _shown.routed.sql(dialect="postgres"),
                    lowered_statement(_physical, dialect, **_how).text(),
                )
            sql_to_run = wrap_explain(sql_to_run, dialect, analyze=explain)
        return _Plan(
            route=decision.route,
            approval_asked=approval_asked,
            stages=_stages,
            sql=sql_to_run,
            direct=_lowered_direct,
            direct_explain=explain,
            governed_tree=governed_tree,
            result_shape=_kept_result_shape(memo, governed_tree, gov_ctx.table_map, ctx, state),
            exec_sql=physical_sql,
            source_id=_direct_sid,
            dialect=dialect,
            product=direct_engine_kind(dialect, state.source_types.get(_direct_sid)),
            exec_params=exec_params,
            auto_deliver=auto_deliver,  # REQ-1224: probed at the terminal
            engine_landing=_engine_landing if _probe_direct else None,
            # REQ-1425: every route carries the plan's span attributes (see _govern_and_route).
            span_attrs=_kept_span_attrs(memo, governed_tree, role_id, sql, _audit),
            audit=_audit,  # REQ-074/REQ-1386: finalized at the terminal
            stamp=_mint_stamp(),  # governed-provenance: minted at the top of the pipeline
            # REQ-1517: the plan reports how it was built (sources, route reason, optimizations).
            sources=frozenset(sources),
            route_reason=decision.reason,
            optimizations=_opts,
            held_read=_held_rows,
            pk_bounds=_row_level_bounds(decision.route, row_level),  # REQ-1865, REQ-1915
            # REQ-1897: the compiled surfaces (GraphQL-via-plan, Cypher, REST, JSON:API, gRPC)
            # hand this function a read the compiler built from a query AST; writes take the
            # mutation executor, never this path. A sink delivery returns a handle, not rows.
            response_cacheable=deliver is None and not _is_write and explain is None,
            writes_tables=_is_write,
            written_table_id=_written_table_id,
            ctx=ctx,
            cache_sql=governed_sql,
            cache_params=cache_params,
            cache_travel=travel,
            cache_missed=cache_missed,
            role_id=role_id,  # REQ-1897
            table_ids=_table_ids,  # REQ-1897
            read_table_ids=_read_by(_table_ids, governed_tree, gov_ctx),
            cache_table_ids=_kept_by(_cache_hint, _table_ids, governed_tree, gov_ctx),
            cache_opt_in=_cache_hint.opt_in,  # REQ-544 (amended)
            cache_ttl=_cache_hint.ttl,
        )


def _refuse_explained_write(sql: str, parsed: Callable[[], Any] | None) -> Callable[[], Any]:
    """REQ-1519: a write is never explained -- EXPLAIN ANALYZE would perform it -- whatever the
    role may write: refused on the statement's tree before the statement is admitted, so the
    answer does not depend on rights. A write anywhere in it counts, a WITH's included
    (``write_admission.is_write``); a word in a comment is no verb.

    ``parsed``: the reading of ``sql`` where it arrived (:func:`govern_statement`); None for an
    EXPLAIN that arrives as text (``/data/sql/explain``, the dev analyze), which is read here
    once. Answers the reading governance takes in place of its own, the tree read here, so the
    statement is read once; each reading is a copy of it, since governance changes the one it is
    given and may read the statement again (:func:`_narrowed_by_approval`). A text that
    does not read is not refused here: governance refuses it as it refuses any."""
    from provisa.compiler.write_admission import is_write
    from provisa.pgwire.client_statement import ClientStatement

    tree = (parsed if parsed is not None else ClientStatement(sql).reading(sql))()
    if tree is not None and is_write(tree):  # pyright: ignore[reportArgumentType]  # stub: Expr
        raise ValueError("EXPLAIN is only supported for read statements")

    return lambda: None if tree is None else tree.copy()


async def plan_pgwire_sql(  # REQ-267
    sql: str, role_id: str, *, as_of: str | None = None
) -> _Plan:
    """A COPY's query, governed and routed; ``as_of`` is the session's time travel (REQ-2110)."""
    return await _govern_and_route(sql, role_id, as_of=as_of)


async def reporting_generated(plan: _Plan, state: Any) -> _Plan:  # REQ-2167
    """A pgwire INSERT written to report the identity or serial value it makes its source
    generate (pgwire.generated_keys), the columns that would be read from the source's own
    catalog. Any other plan, and one for a source with no way to report one, is unchanged."""
    from provisa.pgwire.generated_keys import LAST_INSERT_ID, GeneratedKey
    from provisa.pgwire.generated_keys import inserted_table_of
    from provisa.transpiler.router import Route

    if not (
        plan.writes_tables
        and plan.route == Route.DIRECT
        and plan.source_id
        and state.source_pools.has(plan.source_id)
    ):
        return plan
    if plan.two_step is not None or plan.code_write is not None or plan.keyed_write is not None:
        # Carried out in steps by the pipeline terminal (REQ-2001, REQ-2100, REQ-039): no one
        # statement of it runs on the source's driver, so there is none to report from.
        return plan
    driver = plan.handles(state).get(plan.source_id)
    if driver.generated_keys is None:
        return plan
    assert plan.direct is not None, "a DIRECT plan without its lowered statement"
    target = inserted_table_of(plan.direct.tree)
    if target is None:
        return plan
    columns = await driver.generated_columns(*target)
    if not columns:
        return plan
    if driver.generated_keys == LAST_INSERT_ID:
        plan.generated_key = GeneratedKey(LAST_INSERT_ID)
        return plan
    # REQ-913: the RETURNING added on the DIRECT statement's own tree, written again here and
    # bound at the terminal.
    keys: list[Any] = []
    direct = plan.direct.edited(lambda tree: tree if _added(tree, columns, keys) else None)
    if direct is not None:
        plan.direct, plan.sql, plan.generated_key = direct, direct.text(), keys[0]
    return plan


def _added(tree: Any, columns: Any, keys: list[Any]) -> bool:  # REQ-2167
    """Whether :func:`generated_keys.returning_added` changed ``tree``; its key kept in ``keys``."""
    from provisa.pgwire.generated_keys import returning_added

    key = returning_added(tree, columns)
    if key is not None:
        keys.append(key)
    return key is not None


async def govern_pgwire_plan(  # REQ-028, REQ-266
    statement: ClientStatement,
    role_id: str,
    params: list | None = None,
    wire_formats: list[int] | None = None,
    *,
    deliver: Delivery | None,
    as_of: str | None = None,
) -> _Plan | QueryResult:
    """Govern a pgwire statement to its last-mile plan WITHOUT executing the ENGINE terminal.

    ``statement`` — the statement, read where it arrived (REQ-913): every step here reads its
    tree, and the pipeline is handed the reading of its tree as written
    (``ClientStatement.reading``, see :func:`govern_statement`), so its text is not parsed again.

    ``as_of`` — the session's time travel (``SET provisa.as_of`` / ``provisa.as_recorded``,
    REQ-2110), applied to the statement as a request's headers are on the HTTP transports.

    ``deliver`` — the forced redirect the session asked for (REQ-1194), or None; pgwire is a
    streaming transport and is never delivered automatically (REQ-1224 amended 2026-10-04).

    ``wire_formats`` — the Bind's result format codes, when the client stated them. pgwire serves
    a Route.CACHE plan (its last terminal branch is ``_execute_plan``), so an opted-in read is
    looked up in the response cache before it is routed (REQ-1897) — the passthrough entry for
    those codes first, then the decoded one.

    The pgwire socketserver worker thread drains the engine's SYNC streaming terminal itself —
    the same govern-then-stream split Flight SQL uses (:func:`govern_batch_final_plan`), so a
    large user result set never materializes on the event loop. Returns a fully materialized
    :class:`QueryResult` only when the statement is a registered-function call (bounded command
    output executed through the shared function hook), otherwise the governed ENGINE/DIRECT plan.

    Raises:
        PermissionError  – role not found or access violation
        ValueError       – SQL parse / validation error
    """
    # REQ-892: rewrite enabled extension-surface operators/functions (pgvector distance,
    # JSON ->/->>/#>/#>>, compat fns) to federation-engine equivalents, rejecting any
    # unimplemented capability (e.g. ivfflat/hnsw index) loudly. Passthrough when no
    # surface is opted in for this deployment.
    from provisa.pgwire.ext_surfaces import rewrite_surface_operators

    # REQ-913: a statement whose operators were rewritten is one this step wrote from the client's;
    # it reaches the pipeline as its text (ClientStatement.written).
    statement = rewrite_surface_operators(statement)

    # REQ-872: a bare SELECT of a registered tracked function routes to the shared executor
    # (its command admission there) instead of federation, unifying invocation across surfaces.
    from provisa.api.app import state as _state
    from provisa.pgwire.function_call import maybe_invoke_registered_function

    # A registered-function call's arguments are VALUES handed to the function executor, not SQL
    # sent to a source: detection reads each $N argument as its bound value (REQ-872). Everything
    # else is governed with its $N placeholders and the values bound (REQ-589).
    fn_result = await maybe_invoke_registered_function(statement, role_id, _state, params)
    if fn_result is not None:
        return fn_result

    plan = await _govern_and_route(
        statement.text,
        role_id,
        params=params,
        serve_cached=True,
        wire_formats=wire_formats,
        deliver=deliver,
        as_of=as_of,
        parsed=statement.reading(statement.text),
        names_written=statement.names_written(),
        may_create=True,  # REQ-1926: a client's statement over pgwire
    )
    return await reporting_generated(plan, _state)  # REQ-2167


async def govern_catalog_plan(sql: str, role_id: str, request: Any) -> _Plan:  # REQ-2190
    """Govern a client's catalog statement, already addressed to the meta domain, as any read of
    it: row scope and column rules hold, the relationship guard does not (a client's join on oids
    is no registered relationship), and its terminal is told who asks."""
    token = current_catalog_request.set(request)
    try:
        return await _govern_and_route(sql, role_id)
    finally:
        current_catalog_request.reset(token)


@dataclass
class _Described:
    """A pgwire statement described without running it (REQ-589, amended 2026-10-01): its result
    columns, and the governed statement its Execute continues from."""

    shape: list[tuple[str, str]]
    # None for a registered-function call: a command has no governed statement to hold — its
    # Execute invokes it through ``govern_pgwire_plan``.
    governed: _Governed | None
    # $N -> its type, for each uncast parameter the statement types (REQ-2167).
    parameters: dict[int, str] = field(default_factory=dict)


def _function_call_shape(name: str, state: Any) -> list[tuple[str, str]]:
    """A registered command's result columns, from its declared output contract (REQ-1159)."""
    from provisa.compiler.result_shape import UnderivableColumn

    action = (getattr(state, "tracked_functions", None) or {}).get(name) or (
        getattr(state, "tracked_webhooks", None) or {}
    ).get(name)
    declared = (action or {}).get("output_columns")
    if isinstance(declared, str):
        import json

        declared = json.loads(declared)
    if declared is None:
        raise UnderivableColumn(
            f"cannot describe a call to {name!r}: it declares no output_columns, so its result "
            "columns are unknown until it runs"
        )
    # An empty list: a VOID command (REQ-2001), whose call answers no columns. REQ-1159: each
    # column under the name consumers query it by.
    from provisa.core.models import queried_name

    return [(queried_name(c), c["type"]) for c in declared]


async def describe_pgwire_statement(  # REQ-589
    statement: ClientStatement,
    role_id: str,
    *,
    as_of: str | None = None,
) -> _Described:
    """Govern ``statement`` and derive its result columns from registered metadata — nothing is
    routed, executed or sent to a source. The Execute continues from the returned governed
    statement (:func:`plan_pgwire_statement`), so the statement is governed exactly once.
    ``statement``: read where it arrived (REQ-913): every step reads its tree, and the pipeline is
    handed the reading of its tree as written (see :func:`govern_statement`)."""
    from provisa.api.app import state
    from provisa.pgwire.ext_surfaces import rewrite_surface_operators
    from provisa.pgwire.function_call import standalone_call
    from provisa.compiler.parameter_types import parameter_types
    from provisa.compiler.result_shape import derive_result_shape

    # REQ-913: a statement whose operators were rewritten is one this step wrote from the client's;
    # it reaches the pipeline as its text (ClientStatement.written).
    statement = rewrite_surface_operators(statement)
    sql = statement.text
    # Its columns are the command's declared ones, whatever its arguments: those written $N have no
    # value until the Bind.
    call = standalone_call(statement, state, role_id)
    if call is not None:
        return _Described(_function_call_shape(call[0], state), None)
    from provisa.api import property_graphs
    from provisa.compiler import temp_tables
    from provisa.compiler.table_from_query import table_from_query

    if property_graphs.statement_of(statement) is not None:
        return _Described([], None)  # REQ-2515: it answers no rows; its Execute changes the model

    if temp_tables.action_of(sql) is not None or table_from_query(sql) is not None:
        # REQ-615, REQ-1926: a statement that writes a temporary table of the session, or creates
        # a table, answers no rows; its Execute governs the rows it takes (govern_pgwire_plan).
        return _Described([], None)

    await _wake_before_governing(state)
    # REQ-2110: the session's time travel
    governed = await govern_statement(
        sql,
        role_id,
        as_of=as_of,
        parsed=statement.reading(sql),
        names_written=statement.names_written(),
    )
    # REQ-1882: the derivation parses and may annotate the statement (sqlglot); off-loaded like the
    # pipeline's other parse work (see _off_loop).
    shape = governed.memo.get("result_shape")
    if shape is None:
        shape = await _off_loop(
            derive_result_shape,
            governed.tree,
            governed.gov_ctx.table_map,
            governed.ctx,
            state.schema_build_cache["column_types"],
        )
        folded = governed.memo.get("embed")
        if folded is not None:
            from provisa.vector.embed_fn import VECTOR_TYPE

            # REQ-2002: a select-list embed() of rows holds the texts' vectors, not the texts.
            shape = list(shape)
            for spec in folded.rows:
                shape[spec.position] = (shape[spec.position][0], VECTOR_TYPE)
        transformed = governed.memo.get("columns")
        if transformed is not None:
            from provisa.codesource.columns_fold import reshape

            # REQ-2131: a column transform's inputs are read; its outputs are what is answered.
            shape = reshape(shape, transformed.calls)
        governed.memo["result_shape"] = shape
    # Kept with the governed statement as its result shape is: the same governed tree, table map,
    # context and column types (a kept statement is dropped with the generation that built them),
    # so a repeat's Describe does no typing work (REQ-1897).
    parameters = governed.memo.get("parameter_types")
    if parameters is None:
        parameters = await _off_loop(
            parameter_types,
            governed.tree,
            governed.gov_ctx.table_map,
            governed.ctx,
            state.schema_build_cache["column_types"],
        )
        governed.memo["parameter_types"] = parameters
    if governed.lifted is not None:
        # REQ-1877: the client's own parameters; the rest are values its text wrote.
        own = governed.lifted.after
        parameters = {number: kind for number, kind in parameters.items() if number <= own}
    return _Described(shape, governed, parameters)


async def plan_pgwire_statement(  # REQ-589
    governed: _Governed,
    params: list | None,
    wire_formats: list[int] | None = None,
    *,
    deliver: Delivery | None,
) -> _Plan:
    """The executable plan for a statement :func:`describe_pgwire_statement` already governed, with
    the Bind's parameter values. Routing runs here, against live state; governance does not run
    again. ``wire_formats`` and ``deliver``: see :func:`govern_pgwire_plan`. It is routed under
    the time travel it was governed under (REQ-2110)."""
    from provisa.api.app import state

    if await _models_changed(governed.memo.get("embed"), state) is not None:
        # REQ-2002: held since a model its embed() calls were resolved with was changed.
        governed = await govern_statement(
            governed.sql,
            governed.role_id,
            session_vars=governed.session_vars,
            product_statement=governed.product_statement,
            model_statement=governed.model_statement,
            names_written=governed.names_written,
            as_of=governed.as_of,
            relation_argument=governed.relation_argument,
            parsed=governed.reading,
        )
    plan = await _route_bounded(
        governed,
        params=params,
        serve_cached=True,
        wire_formats=wire_formats,
        deliver=deliver,
        as_of=governed.as_of,
    )
    plan = await _capped(plan, state)
    with _dropped_if_failed(lambda: plan.scratch, state):  # REQ-1986
        return await reporting_generated(plan, state)  # REQ-2167


async def execute_pgwire_sql(sql: str, role_id: str) -> QueryResult:  # REQ-266, REQ-267, REQ-272
    """Run *sql* through governance and return a fully materialized result.

    The govern-then-materialize path used by non-streaming pgwire callers (and the DIRECT/admin
    routes, which are async-native and buffer). The streaming ENGINE path splits this via
    :func:`govern_pgwire_plan` + the sync engine terminal instead.

    Raises:
        PermissionError  – role not found or access violation
        ValueError       – SQL parse / validation error
        RuntimeError     – routing / execution error
    """
    from provisa.pgwire.client_statement import ClientStatement

    # REQ-913: the caller's statement, read once where it enters
    res = await govern_pgwire_plan(ClientStatement(sql), role_id, deliver=None)
    if isinstance(res, _Plan):
        return await _execute_plan(res)
    return res
