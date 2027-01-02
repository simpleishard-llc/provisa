# Copyright (c) 2026 Kenneth Stott
# Canary: 9f2b6c1a-3d5e-4b8f-9a7c-1e6d4f0b8c2a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""In-memory, per-org, bounded cache of compiled query outcomes.

Scope (READ BEFORE EXTENDING): this caches the outcome of `validate_sql` + the domain-access
check in `_govern_and_route_planned` (`provisa/pgwire/_pipeline.py`) — the relationship-guard,
row-level SQL validation and per-table domain-access walk — for the raw-SQL pipeline. The
routing cache's entries live `PROVISA_COMPILED_QUERY_CACHE_TTL_SECONDS` (default 60 s); the
kept-plan store (`OrgRuntime.compiled_query_cache`) has no time expiry (see `CompiledQueryCache`).

ROUTING-DECISION CACHING (added 2026-09-29, REQ-1877 follow-up — read this before touching
`RoutingOutcome`/`routing_cache_key` below): `_optimize_and_route`
(`provisa/pgwire/_pipeline.py`) — the function that produces the routing `Route`/`source_id`/
`dialect` AND the physical SQL — calls `_materialize_api_to_engine_cache`
(`provisa/api/data/materialization.py`), which reads `state.hot_manager`: LIVE, time-varying
hot-table/API-cache state that is NOT bumped by `schema_version` and can flip the route (DIRECT/API
-> ENGINE, or reduce a multi-source query to single-source via VALUES-CTE inlining) between two
calls of the identical SQL shape, same role, same schema generation.

Verified by reading `_materialize_api_to_engine_cache` in full: it starts with a CHEAP, in-memory,
no-I/O pre-check — `find_api_table_names(exec_sql)` — and returns immediately, unchanged, when that
finds NO candidate API-backed table names in the exec SQL at all (`provisa/api/data/
materialization.py` lines ~925-927). When that pre-check is empty, EVERY live/time-varying branch
below it (the `hot_mgr.is_hot`/`hot_mgr.get_entry` VALUES-CTE inline, the registered-API-endpoint
TTL-cache fetch, the graphql_remote/grpc_remote/openapi remote fetch, the row_materialize skip) is
unreachable for this call — the loop body never executes because there is nothing to iterate. This
is a real, structural guarantee (an empty list has no live branch to take), not a probabilistic one.
`_pipeline.py`'s `_optimize_and_route_cached` re-does this exact cheap check on EVERY call, hit or
miss alike, and only consults the routing cache when it comes back empty; when it finds ANY
candidate table name, caching is skipped entirely and the full, uncached `_optimize_and_route` runs,
unchanged from before this addendum — including the hot-table check.

This does NOT close the general case flagged in the original REQ-1877 addendum: a query whose exec
SQL references ANY API-backed table name is never routing-cached, even if that particular table
turns out not to be hot/registered on this call (confirmed by reading `_materialize_api_to_engine_cache`:
a registered, non-hot API endpoint still runs a TTL-based cache fetch — itself time-varying — on
every call, not just a hot-table check, so "candidate present but not hot" is NOT provably a
no-op). Splitting `_optimize_and_route` into a live half and a structural half for THAT case is
still real, separate work, not done here.

ROWS HELD HOT (REQ-232, 2026-12-18): one case of a candidate table IS kept. When every table the
statement reads that the API stage acts on is held hot (`materialization.inlines_hot_rows_only`:
no endpoint, remote or pipeline table among them), the stage only puts the held rows in as VALUES
CTEs, a function of the statement, the registry and those rows. A kept statement given no
arguments of its own then keeps its whole routed result -- the optimized tree, the decision, the
sources -- with the governed statement (`_pipeline._hot_route_slot`), and its direct lowering beside
it (`_pipeline._hot_lowered`), under the hot tier's generation (`HotTableManager.generation`),
which moves whenever a table's held rows change, are loaded again or stop being held. The routing
bench measured the uncached case at about 50 ms of Provisa's CPU a request
(demo/named/perf/bench/results/routing-2026-12-18.md): every repeat built the VALUES CTE from
every row and lowered the result for its source again.

What IS safely cacheable, confirmed by reading: `validate_sql` (relationship-guard + row-level
violations) and the standalone domain-access table-walk block right after it are pure functions of
(SQL shape, the few literals a rule reads, role, schema generation), with no live/time-varying
dependency (no hot-table or tier-cap read anywhere in either). A statement that fails either check
raises before reaching the cache-store call below, so a cache HIT means only "an identical shape
already validated clean for this role under this schema generation" — never a stale allow.

Key components (see `compiled_query_cache_key`):
  - a SHAPE hash of the statement the rules judge — its tree, every view it reads expanded and
    marked, with each `exp.Literal` blanked except those a rule reads (`_read_by_a_rule`) — NOT a
    hash of the raw text. Since REQ-589's 2026-09-30 amendment pgwire keeps a prepared statement's
    `$1`/`$2` placeholders and binds the values, so bound values never reach this text at all; a
    client that inlines its own literals (a simple-query or ad-hoc SQL client) still produces
    per-value text, which the shape hash still maps to one entry. The view marks stay in: the rules
    read a view's body as its administrator's, and the same text from a caller as the caller's.
  - the acting role id
  - the acting person id (`provisa.audit.context.current_audit_identity()`'s `user_id`, or `None`
    when no principal is bound — a background/system call, not a missing value)
  - `state.schema_boot_id` + `state.schema_version` — bumped by `_rebuild_schemas_impl` on every
    schema/masking/RLS/relationship change, and (as of the fix landed alongside REQ-1866, already
    on this branch) also by RLS-rule and role create/delete/mutation — closing the invalidation
    gap the background plan flagged as a prerequisite.
  - whether the relationship guard was bypassed for this call (`_bypass_guard`) — a role- and
    SQL-opt-out-comment-derived boolean that changes `validate_sql`'s own behavior, so it must
    partition the cache exactly as it partitions that function's result.
"""

# Requirements: REQ-1877

from __future__ import annotations

import functools
import hashlib
import threading
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from provisa._encoders import plans
from provisa.compiler.governed_relation import reserved_names_written
from provisa.compiler.walk_checks import keys_marked

if TYPE_CHECKING:
    import sqlglot.expressions as exp

    from provisa.compiler.sql_types import CompilationContext
    from provisa.transpiler.sqlite_direct import FileDeclared


def _default_ttl_seconds() -> float:
    """REQ-1913: an operator setting, read when a cache is built."""
    from provisa.core import settings_registry

    return settings_registry.value("compiler.compiled_query_cache_ttl")


# Bounded so a caller issuing endless distinct one-off SQL shapes cannot grow this without
# limit — a pure speed optimization, never a correctness dependency, so an evicted entry only
# costs a future cache miss. At the bound the least recently used entry goes.
_MAX_ENTRIES = 4096


# Pure text -> digest. Building a key must not cost a parse per lookup: a repeated statement's
# digest is answered from this memo, and only a text not seen before is digested (bounded; an
# evicted text is simply digested again).
@functools.lru_cache(maxsize=8192)
def digest_held(sql_text: str) -> list[str]:
    """Where `sql_text`'s shape digest is held: empty until `sql_shape_digest` derives it. Keyed by
    the text alone, so a tree the digest is derived from is not kept."""
    return []


def sql_shape_digest(sql_text: str, tree: Any) -> str:
    """SHA-256 of `sql_text` with every literal blanked — the cache-key SQL component.

    `tree` is the statement `sql_text` was written from: the digest is derived from it, and the
    text is not parsed back (REQ-913). It is not changed.

    Two calls differing only in a bind-parameter or literal-embedded value hash identically; a
    literal's kind, text or a number, is part of the shape (REQ-1660).
    """
    held = digest_held(sql_text)
    if not held:
        from provisa.compiler.prepared import _shape_digest_from_tree

        held.append(_shape_digest_from_tree(tree))
    return held[0]


@dataclass(frozen=True)
class CompiledOutcome:
    """The cached result: `validate_sql` + the domain-access check passed clean for this key.

    A dataclass (not a bare sentinel) so a future extension — once `_optimize_and_route` is split
    into its live and structural halves (see module docstring) — has somewhere to add the
    structural routing/physical-SQL fields without changing every call site's cache-hit handling.
    """

    validated: bool = True


def source_constants(ctx: CompilationContext) -> frozenset[str]:
    """The constants the registered relationships' source sides are, as the relationship guard
    compares a statement's literal with them (`sql_validator.constant_side`)."""
    from provisa.compiler.sql_validator import constant_side

    return frozenset(
        constant_side(jm.source_constant)
        for jm in ctx.joins.values()
        if jm.source_constant is not None
    )


def _read_by_a_rule(tree: exp.Expr, constants: frozenset[str]) -> set[int]:
    """The literals of `tree`, by `id`, that a validation rule reads the value of:

    - one equated with something, when it is a registered relationship's constant; any other is
      no relationship's, whatever its value, and is blanked;
    - those in a side of an equality that also holds a column: the side is compared, literals and
      all, with a registered relationship's computed side (`join_guard.form_of`);
    - every one of an equality on a string position, and of an OR that holds one: a graph walk's
      own trail check is known by its whole text (`walk_checks.compiled`);
    - the arguments of a call in FROM: a code command's name the tables it reads
      (`sql_validator.view_command_reads`);
    - a type's parameters, which are part of the type an expression is compared by."""
    import sqlglot.expressions as exp

    read: set[int] = set()

    def keep(node: exp.Expr) -> None:
        read.update(id(literal) for literal in node.find_all(exp.Literal))

    for node in tree.find_all(exp.EQ, exp.Or, exp.Table, exp.DataTypeParam):
        if isinstance(node, exp.DataTypeParam):
            keep(node)
        elif isinstance(node, exp.Or):
            # Of a chain of them the outermost holds the rest: it alone is searched.
            if not isinstance(node.parent, exp.Or) and node.find(exp.StrPosition):
                keep(node)
        elif isinstance(node, exp.Table):
            if isinstance(node.this, exp.Anonymous):
                keep(node.this)
        else:
            sides = (node.left.unnest(), node.right.unnest())
            if any(isinstance(side, exp.StrPosition) for side in sides):
                keep(node)
                continue
            for side in sides:
                if isinstance(side, exp.Literal):
                    if side.sql(dialect="postgres") in constants:
                        read.add(id(side))
                elif side.find(exp.Column) and not side.find(exp.Query):
                    # A side reading a subquery is no one table's, so no relationship's.
                    keep(side)
    return read


def judged_shape_digest(judged: exp.Expr, constants: frozenset[str]) -> str:
    """SHA-256 of `judged`, the statement the validation rules read, with every literal blanked
    that none of them reads (`_read_by_a_rule`). `judged` is not changed."""
    import sqlglot.expressions as exp

    tree = judged.copy()
    read = _read_by_a_rule(tree, constants)
    for literal in list(tree.find_all(exp.Literal)):
        if id(literal) not in read:
            literal.replace(exp.Placeholder())
    from provisa.compiler.prepared import shape_text

    return hashlib.sha256(shape_text(tree).encode()).hexdigest()


def compiled_query_cache_key(
    judged: exp.Expr,
    constants: frozenset[str],
    role_id: str,
    person_id: str | None,
    schema_boot_id: str,
    schema_version: int,
    bypass_relationship_guard: bool,
) -> str:
    """Build the cache key described in the module docstring. `judged`, the statement the
    rules judge, is shape-hashed less the literals they read (`judged_shape_digest`), `constants`
    being the model's (`source_constants`); every other component is small and included verbatim.
    A set of held roles acts as its meta-role, whose id is ``role_id``, so an outcome reached
    under a wider set never answers for a narrower one."""
    return "\x00".join(
        [
            schema_boot_id,
            str(schema_version),
            role_id,
            person_id or "",
            "g1" if bypass_relationship_guard else "g0",
            judged_shape_digest(judged, constants),
            # REQ-266: a name Provisa marked as its own is allowed where the same text is refused.
            *reserved_names_written(judged),
            # REQ-394, REQ-603: a key the graph compiler marked is judged as no other column is.
            "k" + ",".join(keys_marked(judged)),
        ]
    )


@dataclass(frozen=True)
class RoutingOutcome:
    """The cached structural routing result — `_optimize_and_route`'s output for a query whose
    exec SQL referenced NO candidate API-backed table (see the module docstring's "ROUTING-DECISION
    CACHING" section for the exact safety boundary). A hit means the identical exec-SQL shape,
    under this role and schema generation, is guaranteed to produce this route/source/dialect/
    source-set with no optimization applied — `_optimize_and_route`'s own `exec_sql` output is
    always the caller's unmodified input in this case (nothing rewrites/inlines/drops when there
    are no candidate tables to begin with), so the caller reuses its own already-computed exec_sql
    rather than this dataclass carrying a second copy of it.
    """

    route: str
    source_id: str | None
    dialect: str | None
    reason: str
    sources: frozenset[str]
    # REQ-1660: what a SQLite file declared when the route was decided (RouteDecision.declared).
    declared: FileDeclared | None = field(default=None, compare=False, repr=False)


def routing_cache_key(
    exec_sql: str,
    role_id: str,
    schema_boot_id: str,
    schema_version: int,
    replica_generation: int,
    exec_tree: Any,
) -> str:
    """Build the routing-cache key. Deliberately narrower than `compiled_query_cache_key`: routing
    (`extract_sources`/`decide_route`) depends only on the exec SQL's table/join STRUCTURE, the
    role (via `gov_ctx`/`ctx`, both role-derived) and the schema generation — never on the acting
    person or the relationship-guard-bypass flag, neither of which `_optimize_and_route` reads.
    `exec_sql` here is the already-governed, catalog-physical SQL passed into `_optimize_and_route`
    (post-`apply_governance`/post-session-var-resolution), not the caller's original raw text —
    shape-hashed for the same literal-independence reason `compiled_query_cache_key` shape-hashes
    its SQL component. `exec_tree`: the tree `exec_sql` was written from (`sql_shape_digest`).

    ``replica_generation`` (REQ-826): the route also depends on which of the statement's tables
    are served from a replica (the operator's floor). That set changes without a schema build —
    a busy table is promoted or demoted, a promoted table's replica completes — and each change
    advances this generation, so no cached route outlives the routes it was decided under."""
    return "\x00".join(
        [
            schema_boot_id,
            str(schema_version),
            str(replica_generation),
            role_id,
            sql_shape_digest(exec_sql, exec_tree),
        ]
    )


@dataclass
class _Entry:
    # A CompiledOutcome, a RoutingOutcome, or a GraphQLPlan (provisa/api/data/graphql_plan.py) —
    # each kind lives in its own CompiledQueryCache instance, so a reader knows what it stored.
    outcome: Any
    expires_at: float


class CompiledQueryCache:
    """A per-org, in-memory, bounded cache of compiled-query outcomes (`CompiledOutcome`, a
    `RoutingOutcome`, or a kept governed plan — `pgwire.governed_plan`).

    One instance lives on each `OrgRuntime` (mirroring how `contexts`/`rls_contexts` are scoped
    per org — see `provisa/api/org_runtime.py`), so a compiled outcome for one org's role never
    leaks into another org's cache. Thread-safe: every request runs on its own thread.

    `compiled_query_cache_key` and `routing_cache_key` build unrelated key shapes (different
    components, no shared prefix), so a validate/domain-access outcome and a routing outcome are
    kept in two separate `CompiledQueryCache` instances (`OrgRuntime.compiled_query_cache` and
    `OrgRuntime.routing_cache`) rather than one shared dict — cheaper than a type-prefixed key and
    makes an accidental cross-kind collision structurally impossible.

    Bound: `_MAX_ENTRIES`, evicting the LEAST RECENTLY USED entry (a read refreshes an entry), so
    the statements in use stay and the one-off ones go.

    `expires`: whether an entry also has a lifetime (`ttl_seconds`). The routing cache does. The
    kept-plan store does NOT (`expires=False`): a kept plan is invalidated by its schema
    generation and its anchors — every governance input outside the statement is one — so a
    lifetime only rebuilt each plan once per minute per worker for nothing (REQ-1877, amended
    2026-10-01). The plans themselves are in `plans`, the compiled registry every surface's
    lookup uses (REQ-2404, `provisa._encoders.plans`), under the same bound.
    """

    def __init__(self, ttl_seconds: float | None = None, *, expires: bool = True) -> None:
        self._ttl = ttl_seconds if ttl_seconds is not None else _default_ttl_seconds()
        self._expires = expires
        self._lock = threading.Lock()
        self._entries: dict[str, _Entry] = {}  # insertion order = recency order (oldest first)
        self.plans = plans.Registry(_MAX_ENTRIES)
        #: Its runtime is served no more (:meth:`close`): nothing more is kept here.
        self.closed = False

    def get(self, key: str) -> Any:
        now = time.monotonic()
        with self._lock:
            entry = self._entries.pop(key, None)
            if entry is None:
                return None
            if self._expires and entry.expires_at <= now:
                return None  # an expired entry is evicted on read, not just masked
            self._entries[key] = entry  # re-inserted last: the most recently used
            return entry.outcome

    def put(self, key: str, outcome: Any) -> None:
        now = time.monotonic()
        with self._lock:
            self._entries.pop(key, None)
            if len(self._entries) >= _MAX_ENTRIES:
                self._evict_for_room(now)
            self._entries[key] = _Entry(outcome=outcome, expires_at=now + self._ttl)

    def _evict_for_room(self, now: float) -> None:
        """Called with the lock held. Drop expired entries first (a store that expires them); if
        still at capacity, drop the least recently used — never a correctness concern, only a
        future cache miss (see module docstring)."""
        if self._expires:
            for k in [k for k, e in self._entries.items() if e.expires_at <= now]:
                del self._entries[k]
        while len(self._entries) >= _MAX_ENTRIES:
            del self._entries[next(iter(self._entries))]

    def clear(self) -> None:
        """Drop every cached entry. Exposed for tests and for an explicit invalidation caller;
        production invalidation is generation-keyed (see module docstring); a rebuilt model's store
        is renewed (:meth:`renew`), and a retired runtime's closed (:meth:`close`)."""
        with self._lock:
            self._entries.clear()
        self.plans.clear()

    def renew(self) -> None:
        """Keep the new model's outcomes from here on: a rebuild has put it in force (REQ-2149).
        Every key names the model it was made under, so none of the old one's answers a request of
        the new one, and each plan holds the old model whole. The old plans are let go of, not
        cleared: a statement still running on the old model holds their registry through its own
        slots (``pgwire.governed_plan``) and finds its plans there until it ends, and the registry
        goes with the last of them."""
        with self._lock:
            self._entries = {}
        self.plans = plans.Registry(_MAX_ENTRIES)

    def close(self) -> None:
        """Keep nothing from here on: the runtime this is on is served no more (REQ-2149). A plan
        holds the surface it was made from, whose model holds the runtime, which holds this; and
        the collector does not see into the compiled registry, so that ring is never freed unless
        it is opened here. A request still running on the runtime compiles for itself."""
        self.closed = True
        self.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries) + len(self.plans)
