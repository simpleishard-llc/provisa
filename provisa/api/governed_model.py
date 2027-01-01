# Copyright (c) 2026 Kenneth Stott
# Canary: 41ee8bff-4608-45ab-a4fc-07b16c668684
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a request is governed by, as one object of one model build.

A role's rights are spread over its surface (context and row filters), its record, the masks, the
registered tables and what a meta-role is folded from. Replaced one after another they were, in
between, parts of two models: a deleted role's old surface beside masks that no longer name it, or
a mask gone before the row filter that replaces it was there. A request then read what neither
model shows it.

A build therefore fills a :class:`GovernedModel` of its own (``OrgRuntime.building``), seen by the
build's own work alone, and puts it in force with one assignment (``OrgRuntime.publish_model``).
A role's surface holds the model it was built for (``RoleSurface.model``), so a request that took
its surface before that assignment is governed by that surface's model to its end. Nothing on a
read takes a lock.

``OrgRuntime`` and ``AppState`` read and write each part under its own name, as before
(:class:`ModelPart`)."""

# Requirements: REQ-1914, REQ-040, REQ-041

from __future__ import annotations

import itertools
from collections.abc import Awaitable, Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Generic, TypeVar, overload

from provisa.api.role_surface import LazySurface, RoleSurface, SurfacePart
from provisa.core import config_stamp
from provisa.federation.replica_address import ReplicaRoutes
from provisa.gql.pgq.declared import DeclaredGraphs
from provisa.pgwire.governed_plan import acting_runtime, refused_role

if TYPE_CHECKING:
    from provisa.api.org_runtime import OrgRuntime
    from provisa.compiler.names_table import NamesTable
    from provisa.compiler.sql_gen import CompilationContext
    from provisa.core.database import Connection
    from provisa.entitlements.lists import HeldEntitlements, HeldList, IdpLists


#: One number per model made in this process, whichever org's.
_SERIALS = itertools.count(1)

#: The parts a save on this worker also sets on the model in force, at once, as it writes what they
#: hold (:func:`save_parts`): one put there after a build read them stands over what it read
#: (``OrgRuntime.save_read``).
SAVED_AT_ONCE = frozenset(
    {
        "user_attributes",
        "held_entitlements",
        "role_owner_rows",
        "idp_entitlements",
        "data_product_refs",
    }
)


@dataclass(eq=False)
class GovernedModel:
    """The parts of one model build that decide what a request reads."""

    # Compiled, role-keyed state (role_id → …).
    roles: dict[str, dict] = field(default_factory=dict)
    # role id -> everything the role is served through, from ONE build (api/role_surface.py):
    # its schema, compilation context, row filters, REST path map and proto. A build installs a
    # role's surface whole, with one assignment; a request takes it once. Replaced, never
    # changed in place (role_surface.install_surface). `schemas`, `contexts`, `rls_contexts`,
    # `table_path_maps` and `proto_files` of the runtime are views of it.
    # Each role's surface, built when first read (api/role_surface.LazySurface).
    surfaces: dict[str, RoleSurface | LazySurface] = field(default_factory=dict)
    # REQ-1677: role id → [role, parent, grandparent, …], the chain folded into the build.
    role_chains: dict[str, list[str]] = field(default_factory=dict)
    # REQ-2077 (amended 2026-12-21): a role of this build sets inactivity_days, the one reader of a
    # grant's use. With the query audit log off, a grant's use is recorded only while one does.
    inactivity_rule: bool = False
    # meta-role id → the held roles it acts as (security/meta_role.py), this generation.
    meta_roles: dict = field(default_factory=dict)
    # meta-role id -> the derived roles it was named with (REQ-2057), which enter its grants only.
    meta_qualifiers: dict = field(default_factory=dict)
    # Governance / masking. (table_id, role_id) → {col: (rule, dtype)}.
    masking_rules: dict[Any, Any] = field(default_factory=dict)
    # REQ-2059: each masked column as the masks were built from it -- (table id, column, its mask
    # list, its data type) -- what a meta-role built later resolves its own masks from.
    masked_columns: list[tuple[int, str, list[dict], str]] = field(default_factory=list)
    # REQ-2278: each column (a table's, a command's output column) a tag- or classification-keyed
    # column rule reaches, with those rules: what both kinds of column are governed by.
    ruled_columns: dict[Any, Any] = field(default_factory=dict)
    # REQ-2281 GOVERNANCE: the tagged columns each served entity link table draws on
    # (provisa.entities.governance.LinkInput): its row rules and masks are derived from theirs.
    entity_link_inputs: list[Any] = field(default_factory=list)
    # REQ-203: the further tables each served entity table's values come from, by its id
    # (provisa.entities.governance.value_inputs): what the approval hook is asked for with it.
    entity_value_inputs: dict[int, frozenset[int]] = field(default_factory=dict)
    # REQ-2281 (amended 2026-12-14): the columns each served hub and values table's rows may come
    # from (provisa.entities.governance.HeldInput): its rows of a source a role does not read
    # whole are withheld from it.
    entity_held_inputs: list[Any] = field(default_factory=list)
    # REQ-2281 (amended 2026-12-14): (role id, table id) of each hub and values table whose rule a
    # role is given withholds no row of a known source (provisa.entities.governance.held_whole).
    entity_held_whole: frozenset[tuple[str, int]] = field(default_factory=frozenset)
    # REQ-1942: why every request into this environment is refused, while it stands -- a Test
    # (fake) environment whose model holds a sensitive column with no fake. None when the
    # environment serves.
    data_refusal: str | None = None
    # REQ-1942: per table with kept mutations (Reversible), its change log's address and primary
    # key. Empty for prod.
    kept: dict[int, tuple[tuple[str, ...], list[str]]] = field(default_factory=dict)
    # Raw-SQL governance inputs (published once per org at schema-load time).
    tables: list[dict] = field(default_factory=list)
    relationships: list[dict] = field(default_factory=list)
    # REQ-1317: config-declared metric registry (name → Metric), published alongside tables
    # so the raw-SQL path can expand `metrics.<name>` queries before governance.
    metrics: dict[str, Any] = field(default_factory=dict)
    # REQ-2515: the property graphs declared over the model, read with it by GRAPH_TABLE.
    property_graphs: DeclaredGraphs = field(default_factory=DeclaredGraphs)
    # What any role's surface is built from in this generation (app_loaders.register_role_surface).
    role_build_inputs: dict = field(default_factory=dict)
    # The whole model — every registered table and column, no role's grants applied — used to
    # lower view SQL to physical (api/app_rebuild.py) and to name a table model-wide (a contract's
    # dataset, a semantic name, an approval hook's table): never every role's surface, which would
    # build them all. It belongs to no role and never answers a request: who may read a view's
    # rows is decided when the view is read.
    view_context: "CompilationContext | None" = None
    # The model-wide REST/GraphQL path map, from the same input as view_context: a table's field
    # name without building any role's surface.
    view_path_map: dict | None = None
    # REQ-194: this model version's names table -- every object's name on every surface -- built
    # from view_context with the build (provisa.compiler.names_table).
    names_table: "NamesTable | None" = None
    # REQ-2125: each checker table's id with the id of the table its contract scans, as this
    # build resolved it. A request that acts on a product (a grant, a product's promised checks)
    # reads it here; the stored checker_targets are the meta domain's, written after the answer.
    checked_targets: dict[int, int] = field(default_factory=dict)
    # The commands of this environment's model, by the names every surface calls them by
    # (app_loaders._load_tracked_functions_and_webhooks). Each environment holds its own model,
    # so its own commands: a Test (synthetic) environment defines fewer than its parent.
    tracked_functions: dict[str, dict] = field(default_factory=dict)
    # REQ-2131: its registered column transforms (``code_columns`` commands), by name: applied in a
    # projection, never called on their own, so on no surface as commands.
    column_transforms: dict[str, dict] = field(default_factory=dict)
    tracked_webhooks: dict[str, dict] = field(default_factory=dict)
    # REQ-1942: command name -> why it is not defined here: a command of a source bound to a
    # synthetic store in a Test (synthetic) environment. A call to one is refused saying so.
    undefined_commands: dict[str, str] = field(default_factory=dict)
    # REQ-1266: the SQL the org's views expand to, lowered before the model is in force
    # (app_rebuild.lower_view_sql), and its bitemporal views' reads, keyed by its view names.
    view_sql_map: dict[str, str] = field(default_factory=dict)
    bitemporal_view_reads: dict = field(default_factory=dict)
    # REQ-2131: the views that apply a column transform: each is read only from its stored table
    # (its view_sql_map entry is that read, already physical), never by expanding its SQL.
    stored_view_reads: set[str] = field(default_factory=set)
    # REQ-2282: the stored views a domain owns (its library documents and sections), among the
    # stored views: read as tables of the domain, their definitions judged for no reader.
    owned_view_reads: set[str] = field(default_factory=set)
    # REQ-1922: the views declared materialized: each judged as the table it is, by its own rules
    # alone, whatever it is built from.
    own_rules_views: set[str] = field(default_factory=set)
    # REQ-2163: the ontology schema's Class tables by name, each read through a body made for its
    # reader (compiler.ontology_classes), and each Class that could not be offered, with why.
    class_tables: dict[str, dict] = field(default_factory=dict)
    refused_classes: dict[int, str] = field(default_factory=dict)
    # Each Class table's body for one reader's visibility of its tables, lowered (mv.view_read).
    class_bodies: dict = field(default_factory=dict)
    # REQ-247: the deployment's approval hook with its configuration (None: disabled), and the
    # tables and sources of this model it is asked for (app_loaders._setup_approval_hook).
    approval_hook: Any = None
    approval_hook_config: Any = None
    table_approval_hooks: dict[str, bool] = field(default_factory=dict)
    source_approval_hooks: dict[str, bool] = field(default_factory=dict)
    # REQ-1912: the tables served from a replica on the bound engine, by the name a lowered
    # statement gives them. A table's reads leave its synthetic copy for its source (REQ-1939) with
    # the masks of the same change. Empty until the first rebuild: no table is registered yet, so
    # none is served from a replica.
    replica_routes: ReplicaRoutes = field(default_factory=ReplicaRoutes)
    # REQ-826: the state store's ``replica`` stamp ``replica_routes`` was published at (read
    # before the registry was). The stamp moves when a busy table is promoted or demoted and
    # when a promoted table's first replica completes; the watcher then republishes the routes
    # (``replica_routes.generation`` moves only when they differ).
    replica_stamp: int | None = None
    # REQ-1914: the ``build`` stamp this model was read at, taken before its rows were. None until
    # the first build, and for a model copied from another environment's.
    read_at: int | None = None
    # Each of SAVED_AT_ONCE by name -> the ``build`` stamp its rows are at least as new as: a save
    # that read its rows at an older one is not put over them (``OrgRuntime.save_read``).
    saved_at: dict[str, int] = field(default_factory=dict)
    # REQ-1491, REQ-1942: the ids of this environment's sources that have no connection (binding
    # ``unbound``). A statement naming one is refused before it is routed: the engine is shared by
    # the org's environments and still holds the attach prod made of the same source, so "no pool"
    # alone does not keep the read from prod's data. Always empty for prod.
    unbound_sources: frozenset[str] = frozenset()
    # REQ-1529: source_id → the environment whose binding supplied that source's connection values:
    # this environment, for each source it bound itself. Empty for prod: prod branches from
    # nothing, so every binding it has is its own. Read by the write path.
    source_binding_env: dict[str, str] = field(default_factory=dict)
    # REQ-1914: the ``model`` stamp taken before this model's rows were read. Its rules hold for a
    # source whose connection changed no later (``core.source_version``). 0 until the first build:
    # no table is registered yet.
    sources_at: int = 0
    # REQ-1914: the ``model`` stamp this model is loaded at: ``sources_at``, brought forward over a
    # change no build reads. What is kept of this model's answers is kept under it
    # (``cache.tenancy``), by a request still read on this model when the next is in force too.
    model_stamp: int | None = None
    # REQ-1914: the sources the rows of its stored views (read from their stored tables, not by
    # their SQL) come from, directly or through another view (app_rebuild.lower_view_sql).
    stored_inputs: frozenset[str] = frozenset()
    # The organisation's API sources (source id -> ApiSource: its address and credential) and the
    # endpoints its API tables are served from ((source id, table name) -> ApiEndpoint): a read
    # calls the address its own model was read with. Source ids repeat across organisations, so
    # these are never the process's.
    api_sources: dict[str, Any] = field(default_factory=dict)
    api_endpoints: dict[tuple[str, str], Any] = field(default_factory=dict)
    # REQ-1382: user id -> the attributes the org records for that member.
    user_attributes: dict[str, dict[str, str]] = field(default_factory=dict)
    # REQ-2219: user id -> the entitlement lists Provisa holds for that member.
    held_entitlements: dict[str, "HeldEntitlements"] = field(default_factory=dict)
    # REQ-2219 (amended 2026-11-23): role id -> the rows an Owner or Steward field wrote on the
    # role, which every person acting as it holds as well.
    role_owner_rows: dict[str, tuple["HeldList", ...]] = field(default_factory=dict)
    # REQ-2219: user id -> the lists their identity provider last sent, per role and kind.
    idp_entitlements: dict[str, dict[str, dict[str, tuple[str, ...]]]] = field(default_factory=dict)
    # REQ-2219: the data products (id, domain id) a list can name.
    data_product_refs: tuple[tuple[str, str], ...] = ()
    # REQ-2465: (name, domain id, the roles granted it) of every agent, which an agents list can name.
    agent_refs: tuple[tuple[str, str, tuple[str, ...]], ...] = ()
    # REQ-2219, OWNER KINDS: (name, domain ids) of every glossary term and the id of every
    # judgment basis, which a term_owner or judgment_basis_owner list can name.
    glossary_term_refs: tuple[tuple[str, tuple[str, ...]], ...] = ()
    judgment_basis_ids: tuple[str, ...] = ()
    # REQ-1008: the catalog search index (DuckDB VSS HNSW) over this model's catalog, built by its
    # first search (``mcp.tools.build_catalog_index``) and kept on it alone: a search running when
    # the next model is put in force keeps the index it builds on the model it read. Any so the mcp
    # package owns the type.
    mcp_catalog_index: Any = None

    def __post_init__(self) -> None:
        # Names this model in the key of everything kept that was decided under it
        # (AppState.schema_boot_id).
        self.serial: int = next(_SERIALS)

    @property
    def rls_contexts(self) -> SurfacePart:
        """Each role's row filters, as ``OrgRuntime.rls_contexts`` reads them."""
        return SurfacePart(self, "rls")

    def to_build_on(self) -> "GovernedModel":
        """A model a build starts from: these parts, which the build replaces one by one. The
        registries a build changes in place are its own copies."""
        return replace(
            self,
            roles=dict(self.roles),
            meta_roles=dict(self.meta_roles),
            meta_qualifiers=dict(self.meta_qualifiers),
            saved_at=dict(self.saved_at),
            class_bodies={},  # filled by requests, each on its own model's tables
            mcp_catalog_index=None,  # built by its first search, over its own catalog
        )


def model_in_force(state: Any) -> Any:
    """The governed model of the bound org, for a reader of more than one part of it: read from
    ``state`` one by one, a rebuild may come between them. A state that routes nothing (one made
    for one org) holds the parts itself."""
    return state._active_runtime().model if hasattr(type(state), "_active_runtime") else state


async def save_parts(
    conn: "Connection", state: Any, **reads: "Callable[[Connection], Awaitable[Any]]"
) -> None:
    """Put in force, at once, the parts of SAVED_AT_ONCE a save on this worker wrote the rows of:
    each read again whole on ``conn`` by its reader, once the write is committed. A save that
    stalls after reading, while another one or a build reads newer rows, reads its own again: what
    the newer one took from a person is not given back. A state that routes nothing (one made for
    one org) holds the parts itself."""
    if not hasattr(type(state), "_active_runtime"):
        for part, read in reads.items():
            setattr(state, part, await read(conn))
        return
    await _save(conn, reads, lambda *read: state._active_runtime().save_read(*read))


async def save_parts_on(
    conn: "Connection", runtime: "OrgRuntime", **reads: "Callable[[Connection], Awaitable[Any]]"
) -> None:
    """:func:`save_parts` on ``runtime``, for work that is not bound to its org."""
    await _save(conn, reads, runtime.save_read)


async def save_idp_lists(conn: "Connection", state: Any, person: str) -> None:
    """Put in force the lists ``person``'s identity provider sends, as the store holds them now,
    and no one else's: :func:`save_parts` for one person."""
    from provisa.entitlements import store

    async def _lists(on: "Connection") -> "IdpLists | None":
        return (await store.load_idp(on, person)).get(person)

    if not hasattr(type(state), "_active_runtime"):
        state.idp_entitlements = with_person(state.idp_entitlements, person, await _lists(conn))
        return
    await _save(
        conn,
        {person: _lists},
        lambda read, read_at, after: state._active_runtime().save_idp_lists(
            person, read[person], read_at, after
        ),
    )


async def _save(
    conn: "Connection",
    reads: "dict[str, Callable[[Connection], Awaitable[Any]]]",
    put: Callable[[dict[str, Any], int, int | None], int | None],
) -> None:
    """Read and ``put`` until nothing newer stands in the way. The stamp is read before the rows,
    so they are at least as new as it."""
    newer: int | None = None
    while True:
        read_at = (await config_stamp.read_on(conn))[config_stamp.BUILD]
        newer = put({name: await read(conn) for name, read in reads.items()}, read_at, newer)
        if newer is None:
            return


def with_person(
    held: "dict[str, IdpLists]", person: str, lists: "IdpLists | None"
) -> "dict[str, IdpLists]":
    """``held`` with ``person``'s lists replaced, or ended (None)."""
    others = {p: kept for p, kept in held.items() if p != person}
    return others if lists is None else {**others, person: lists}


@contextmanager
def on_model_read_now(state: Any) -> Iterator[None]:
    """Do this work on the model it reads now, to its end: every part it reads from ``state``, and
    sets on it, is that model's, whatever is put in force meanwhile. A state that routes nothing
    (one made for one org) holds its model itself."""
    runtime = acting_runtime(state)
    if runtime is state:
        yield
        return
    with runtime.reading(runtime.model):
        yield


def governed_on(
    state: Any, surface: RoleSurface, role_id: str, statement: str = "", runtime: Any = None
) -> AbstractContextManager[None]:
    """Do this work on the model ``surface`` was built for: every part read from ``state`` in it
    is that model's, whatever is in force by then, and so is the key of everything it keeps
    (``AppState.schema_boot_id``). A role the model in force no longer has is refused, and the
    refusal recorded for ``statement``, the request's text (REQ-1386). A surface no build made
    (``RoleSurface.model``) is governed by the state it is read with. ``runtime``: the bound org's,
    where the caller has resolved it (REQ-2403); None: it is resolved here.

    Work already bound to that model (a later stage of the same request) is not bound again: the
    role is checked against the model in force on every entry all the same (REQ-2396)."""
    return _GovernedOn(state, surface, role_id, statement, runtime)


class _GovernedOn:
    """:func:`governed_on`, entered once. A class, not a generator: it is entered by every stage
    of every read (REQ-2396)."""

    __slots__ = ("_state", "_surface", "_role_id", "_statement", "_runtime", "_bound")

    def __init__(
        self, state: Any, surface: RoleSurface, role_id: str, statement: str, runtime: Any
    ) -> None:
        self._state = state
        self._surface = surface
        self._role_id = role_id
        self._statement = statement
        self._runtime = runtime
        self._bound: AbstractContextManager[None] | None = None

    def __enter__(self) -> None:
        state, model, role_id = self._state, self._surface.model, self._role_id
        runtime = acting_runtime(state) if self._runtime is None else self._runtime
        if model is None or runtime is state:
            if role_id not in runtime.roles:
                raise refused_role(state, role_id, self._statement)
            return
        held = runtime._bound_here()
        if held is None or held.builds or held.model is not model:
            bound = runtime.reading(model)
            bound.__enter__()
            self._bound = bound
        if role_id not in runtime.roles_in_force:
            self.__exit__(None, None, None)
            raise refused_role(state, role_id, self._statement)

    def __exit__(self, *exc: Any) -> None:
        bound, self._bound = self._bound, None
        if bound is not None:
            bound.__exit__(*exc)


_T = TypeVar("_T")


class ModelPart(Generic[_T]):
    """One part of a runtime's governed model, read and written on the runtime under its name: of
    the model in force, or, for the work building one, of the model it builds
    (``OrgRuntime.model``). A part of SAVED_AT_ONCE set by any other work goes to the model in
    force, whichever that work reads, and whatever it held: for a runtime being made, which no
    request reads yet. A save of one goes through :func:`save_parts`."""

    def __set_name__(self, owner: type, name: str) -> None:
        self._name = name

    @overload
    def __get__(self, runtime: None, owner: type) -> "ModelPart[_T]": ...

    @overload
    def __get__(self, runtime: "OrgRuntime", owner: type) -> _T: ...

    def __get__(self, runtime: "OrgRuntime | None", owner: type) -> "ModelPart[_T] | _T":
        if runtime is None:
            return self
        return getattr(runtime.model, self._name)

    def __set__(self, runtime: "OrgRuntime", value: _T) -> None:
        if self._name in SAVED_AT_ONCE:
            put = runtime.set_by_build if runtime.builds_here else runtime.save_part
            put(self._name, value)
        else:
            setattr(runtime.model, self._name, value)
