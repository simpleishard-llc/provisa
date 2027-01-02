# Copyright (c) 2026 Kenneth Stott
# Canary: 5c1a1f2c-c478-4cb0-b137-cdfc82d195c0
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""API-source materialization for the /data/graphql endpoint (REQ-848, REQ-941).

Fetch + schema-less-store of API / graphql_remote / gRPC source rows into the
engine cache (VALUES-CTE rewrites). Extracted from endpoint.py; leaf module.

Every read lands its rows before it is answered: a failed fetch or a failed landing fails the
read, never leaving the statement rewritten to a cache table that was not written (REQ-1661).
"""

# complexity-gate: allow-cc=32 allow-ble=1 reason="materialization fetch/store paths relocated verbatim from endpoint.py (per-route split is separately-tracked debt); the one broad except is _promote_joined_from_fills, post-answer housekeeping: the hot copy serves a later request and this read is already answered"

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import threading
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx

from provisa.cache.values_cte import InlineRows
from provisa.core import identity_caches
from provisa.core.connection_loop import spawn_background
from provisa.core.read_refusal import SourceUnavailable
from provisa.federation.model_answers import answers_in_force
from provisa.security.source_errors import source_errors

if TYPE_CHECKING:
    import sqlglot.expressions as exp


log = logging.getLogger(__name__)


def _inlined_exactly(entry: Any, state: Any) -> bool:
    """REQ-2171 (amended 2026-12-11): whether the engine holds every column of hot table
    ``entry`` exactly, so its rows may be inlined; a table the engine cannot hold exactly is read
    direct instead. An API table's rows (``is_api``) have no direct read: they are always inlined."""
    from provisa.cache.values_cte import inexact_columns

    # The hot tier holds only registered tables, by their id (HotTableManager).
    registered = _table_index(state).row(entry.table_id)
    inexact = inexact_columns(
        registered["columns"], entry.rows, state.federation_engine.engine.dialect
    )
    if inexact:
        log.info("[MAT] hot table %s read direct: %s not held exactly", entry.table_name, inexact)
    return not inexact


class _StatementHot:
    """The hot tier as one statement sees it (REQ-230, REQ-236): the hot rows of the tables it
    reads — the ids the pipeline resolved for it — each under its table's id, and rows it fetched
    held under the reading table's id for the next statement. A name the tables do not carry
    exactly once is not held: the rows are substituted into this statement only. Nor are rows
    fetched with no ``reading`` (``HotTableManager.reading``) taken before the fetch."""

    def __init__(
        self, hot_mgr: Any, state: Any, table_ids: Iterable[int], reading: Any = None
    ) -> None:
        self.manager = hot_mgr
        self.reading = reading
        read = set(table_ids)
        index = _table_index(state)
        names: dict[str, set[int]] = {}
        for row in index.read(read):
            for name in index.names(row):
                names.setdefault(name, set()).add(int(row["id"]))
        self._ids = {name: next(iter(ids)) for name, ids in names.items() if len(ids) == 1}
        held = hot_mgr.entries_for(read) if hot_mgr is not None else {}
        self.entries = {i: e for i, e in held.items() if e.is_api or _inlined_exactly(e, state)}

    def table_id(self, tn: str) -> int | None:
        """The id of the table the statement reads under the name ``tn``, when exactly one does."""
        return self._ids.get(tn)

    def holds(self, tn: str) -> bool:
        """Whether rows fetched for ``tn`` are held for the next statement."""
        return self.reading is not None and tn in self._ids

    def hold(
        self,
        tn: str,
        *,
        catalog: str,
        schema: str,
        pk_column: str,
        rows: list[dict],
        column_names: list[str],
        column_types: Mapping[str, str],
        whole: bool,
    ) -> Any:
        """The rows to substitute for ``tn`` in this statement, held for the next one when
        :meth:`holds` and ``whole`` — the rows are all of the table's rows, fetched with no
        arguments. Rows fetched with arguments (a parameterized fetch, a filter pushed to the
        source) answer this statement only: held as the table's rows they would be served to a
        statement that asked for other ones. ``column_types``: each column's registered type
        (:func:`_registered_types`), which the VALUES CTE casts its literals to."""
        if not (whole and self.holds(tn)):
            return InlineRows(rows, column_names, column_types=column_types)
        from provisa.cache.hot_tables import HotTableEntry

        entry = HotTableEntry(
            table_id=self._ids[tn],
            table_name=tn,
            catalog=catalog,
            schema=schema,
            pk_column=pk_column,
            rows=rows,
            column_names=column_names,
            column_types=column_types,
            is_api=True,
        )
        self.manager.hold(entry, self.reading)
        return entry


def _statement_endpoints(state, table_ids: Iterable[int]) -> dict:
    """The endpoints of the API tables the statement reads, by the names its SQL carries. A table
    answered from its replica (``api_answered_from_replica``) has none here: nothing fetches it,
    and its reads go to its replica as a database-backed table's do."""
    from provisa.api_source.endpoints import statement_endpoints

    index = _table_index(state)
    rows = index.read(table_ids)
    replica_read = {
        name for t in rows if api_answered_from_replica(state, t) for name in index.names(t)
    }
    return {
        name: ep
        for name, ep in statement_endpoints(state, rows).items()
        if name not in replica_read
    }


def is_api_table(state, table: Mapping[str, Any]) -> bool:
    """Whether ``table`` is registered as an API endpoint (OpenAPI and the sources built on it)."""
    endpoints = getattr(state, "api_endpoints", None) or {}
    return (table["source_id"], table["table_name"]) in endpoints


def _never_expires(state, table: dict) -> bool:
    """Whether ``table``'s cache_ttl -- its own, else its source's
    (``replica_routing.resolved_cache_ttl``) -- never expires (REQ-2031)."""
    from provisa.core.cache_ttl import NEVER_EXPIRES

    own = table.get("cache_ttl")
    if own is not None:
        return own == NEVER_EXPIRES
    sources = getattr(state, "source_cache", None) or {}
    return sources.get(table["source_id"], {}).get("cache_ttl") == NEVER_EXPIRES


def _kept_api_table(state, table: dict) -> bool:
    """Whether API table ``table`` never expires and its replica has landed here (REQ-2031)."""
    return (
        is_api_table(state, table) and _never_expires(state, table) and _kept_for_good(state, table)
    )


def api_answered_from_replica(state, table: dict) -> bool:
    """REQ-2031, REQ-2089: whether API table ``table`` is answered from its replica, never from its
    endpoint: it never expires and its replica has landed here (``_kept_for_good``) -- a demo's
    declared rows, such as a Stripe source's. Refused (``ReplicaNotLanded``, naming it) when it
    never expires, its source's rows are declared and it has not landed: its rows are the declared
    ones, and the live service is never asked for them.

    REQ-030, REQ-826: any other API table the operator's setting puts on its replica (the
    published routes floor it: Always, load_protected, or promoted and serving) is answered from
    it too, when it has a whole copy (no parameter): the read backstop waits on its build and
    routing reads the replica (a Wikidata class table, replicate Always). REQ-2031 (amended
    2026-12-08): that includes a never-expiring table with no declared rows that has not landed
    (its cache_ttl floors it): the backstop (``query_residency.ensure_resident``) waits on its
    requested or running build, or refuses it by name with none pending; it is never read live.
    A parameterized table is a function of its arguments: a new argument set is read live."""
    if not is_api_table(state, table):
        return False
    if _never_expires(state, table):
        if _kept_for_good(state, table):
            return True
        from provisa.federation.declared_replica_rows import declares_rows
        from provisa.federation.replica_state import ReplicaNotLanded

        if declares_rows(table["source_id"]):
            raise ReplicaNotLanded(
                ".".join((table["source_id"], table["schema_name"], table["table_name"]))
            )
    return table["id"] in state.replica_routes.floored and not is_parameterized(table)


def remote_arguments(gql_tbl: dict) -> list[dict]:
    """A remote GraphQL table's arguments, required and optional (REQ-1986): the fetch sends those
    the read gives a value for."""
    return [*(gql_tbl.get("required_args") or []), *(gql_tbl.get("optional_args") or [])]


def _sql_name(name: str) -> str:
    from provisa.compiler.naming import apply_sql_name

    return apply_sql_name(name)


class _TableIndex:
    """The registered tables of one published ``state.tables`` list, by id (REQ-2403): a
    statement's tables are looked up by the ids the pipeline resolved for it, not found by
    scanning every registered table on each read. The list is published whole and replaced, never
    changed in place (``model_reload``, ``app.AppState.tables``), so an index of one list holds for
    as long as that list is the published one."""

    def __init__(self, tables: list[dict]) -> None:
        from provisa.compiler.naming import apply_sql_name

        self.tables = tables  # held: the list's id names this index only while the list lives
        self._rows: dict[int, list[tuple[int, dict]]] = {}
        for pos, t in enumerate(tables):
            self._rows.setdefault(int(t["id"]), []).append((pos, t))
        self._sql_names = {id(t): apply_sql_name(t["table_name"]) for t in tables}
        self._named: dict[str, list[dict]] = {}
        for t in tables:
            self._named.setdefault(t["table_name"], []).append(t)
        self.row_materialize = frozenset(
            t.get("table_name") for t in tables if t.get("row_materialize")
        )

    def named(self, table_name: str) -> list[dict]:
        """The registered tables whose registered name is ``table_name``."""
        return self._named.get(table_name, [])

    def row(self, table_id: int) -> dict:
        """The registered table of id ``table_id``, the first the list registers."""
        return self._rows[table_id][0][1]

    def read(self, table_ids: Iterable[int]) -> list[dict]:
        """The registered tables among ``table_ids``, in the order the list registers them. An id
        of no registered table (a view the statement reads, resolved by the pipeline beside its
        tables) names none: it has no row here."""
        held = [h for i in {int(i) for i in table_ids} for h in self._rows.get(i, ())]
        return [t for _pos, t in sorted(held, key=lambda h: h[0])]

    def sql_name(self, table: dict) -> str:
        """``table``'s SQL name (``naming.apply_sql_name``); ``table`` is one of the list's."""
        return self._sql_names[id(table)]

    def names(self, table: dict) -> set[str]:
        """Every name a statement's SQL may carry for ``table``: its registered name and its SQL
        name."""
        return {table["table_name"], self.sql_name(table)}


@dataclass(frozen=True)
class _TableRead:
    """One table a statement reads: its key in it (``cte_utils.read_tables``), what its rows are
    put in under; the name its references carry (a call the statement names for itself carries its
    own, ``nf_extractor.bind_parameters``); and its registered row, None for a relation that is
    no registered table (a view's store table, a session's temporary table)."""

    key: str
    name: str
    row: dict | None


def _is_read_of(state, node: exp.Table, row: dict) -> bool:
    """Whether the reference ``node``, of ``row``'s table name, is of that table: each part of its
    address the statement writes is the table's own, its catalog as the lowering names it
    (``naming.lowered_catalog``)."""
    from provisa.compiler import temp_tables
    from provisa.compiler.naming import lowered_catalog

    if not node.db:
        # REQ-615: the session's own temporary table, ahead of a model table of its name.
        return node.name not in temp_tables.names()
    if node.db != row["schema_name"]:
        return False
    catalogs = getattr(state, "source_catalogs", None)
    return not node.catalog or node.catalog == lowered_catalog(catalogs, row["source_id"])


def statement_reads(
    state, tree: exp.Expr, table_ids: Iterable[int], read_args: dict | None = None
) -> list[_TableRead]:
    """Each table the statement ``tree`` (read, never changed) reads, in the order it names them,
    as the registered table its full name is (REQ-232): among ``table_ids``, the tables the
    pipeline resolved for it, two may have one name in two schemas or sources. ``read_args``: as
    :func:`_materialize_api_to_engine_cache` takes them."""
    from provisa.compiler.cte_utils import read_tables

    by_name: dict[str, list[dict]] = {}
    index = _table_index(state)
    for row in index.read(table_ids):
        # A Class table (negative id) is served of no registration (_registered_reads).
        if row["id"] > 0:
            for name in index.names(row):
                by_name.setdefault(name, []).append(row)
    reads: list[_TableRead] = []
    for key, (node, *_) in read_tables(tree).items():
        table = (read_args or {}).get(node.name, (node.name,))[0]
        rows = [r for r in by_name.get(table, ()) if _is_read_of(state, node, r)]
        reads.append(_TableRead(key, node.name, rows[0] if len(rows) == 1 else None))
    return reads


def read_apis_by_stored_names(state, tree: exp.Expr) -> bool:  # REQ-301, REQ-2267, REQ-913
    """The routed statement ``tree``, in place, with each column of an API table it still reads at
    the table's own address read by the name it is held under there. Governance reads an API's
    column by its SQL name (``sql_rewrite.materialized_tables``), which is what the rows this
    stage puts in for the table carry. A table it put none in for is read where the engine finds
    it: at its source's sidecar, under the name the code declares (``attach.builtin_served_names``),
    or in its replica, under the name it is registered with. Whether it changed."""
    import sqlglot.expressions as exp

    from provisa.codesource.attach import attached, builtin_served_names
    from provisa.compiler.complexity import api_source_types
    from provisa.compiler.sql_rewrite import read_stored_names

    api_backed = api_source_types()
    index = _table_index(state)
    names: dict[tuple[str, str, str], dict[str, str]] = {}
    for node in tree.find_all(exp.Table):
        if not node.catalog or not node.db:
            continue
        for row in index.named(node.name):
            if state.source_types.get(row["source_id"]) not in api_backed:
                continue
            if not _is_read_of(state, node, row):
                continue
            held = (
                builtin_served_names(state, row)
                if attached(state, row)
                else {_sql_name(c["column_name"]): c["column_name"] for c in row["columns"]}
            )
            apart = {read.lower(): name for read, name in held.items() if read != name}
            if apart:
                names[(node.catalog.lower(), node.db.lower(), node.name.lower())] = apart
    return read_stored_names(tree, names)


# The indexes of the lists recently published, by the list's id: one per runtime serving reads
# (an org each), the oldest dropped past the bound.
_TABLE_INDEXES: dict[int, _TableIndex] = identity_caches.registered({})
_TABLE_INDEXES_HELD = 16
_TABLE_INDEXES_LOCK = threading.Lock()


def _table_index(state) -> _TableIndex:
    """The :class:`_TableIndex` of ``state``'s published tables."""
    tables = getattr(state, "tables", None) or []
    index = _TABLE_INDEXES.get(id(tables))
    if index is not None and index.tables is tables:
        return index
    index = _TableIndex(tables)
    with _TABLE_INDEXES_LOCK:  # request threads publish indexes side by side
        while len(_TABLE_INDEXES) >= _TABLE_INDEXES_HELD:
            _TABLE_INDEXES.pop(next(iter(_TABLE_INDEXES)), None)
        identity_caches.keep(_TABLE_INDEXES, tables, index)
    return index


def _registered_types(table: dict) -> dict[str, str]:
    """Each column of the registered ``table`` and its registered type, under the name it is
    registered with and the SQL name a statement's rows carry for it: the type a VALUES CTE casts
    the column's literals to (REQ-232), so a jsonb, numeric or date value is not read as text. A
    numeric whose size was measured is cast to no size: a later value may have more decimals
    (REQ-826)."""
    from provisa.core.ir_types import size_measured

    types: dict[str, str] = {}
    for c in table["columns"]:
        measured = size_measured(c["data_type"], c.get("native_type"))
        held = "numeric" if measured else c["data_type"]
        types[c["column_name"]] = held
        types[_sql_name(c["column_name"])] = held
    return types


def _registered_value_types(table: dict) -> dict[str, str]:
    """:func:`_registered_types` of ``table``'s value columns only. A parameter column
    (``native_filter_type`` set, ``_nf_<name>``) of a live read holds the argument given for it,
    typed as the read types it: a joined search carries the words it was fed under the type of the
    source column they came from (REQ-2099), while its registered type is the vector the words are
    embedded into, so cast to that type the words are refused (a text read as JSON)."""
    from provisa.core.parameters import is_parameter

    return _registered_types({"columns": [c for c in table["columns"] if not is_parameter(c)]})


def is_native_read(table: dict, types: dict[str, str], state: Any) -> bool:
    """Whether Provisa reads ``table`` itself, per statement, under the statement's arguments: a
    MongoDB pipeline table (REQ-1980), a Cosmos DB table with a query or parameters (REQ-1982),
    a Qdrant search (REQ-1983), an Elasticsearch native search (REQ-2017), or a code source's
    table, a function run in its worker (REQ-1984, REQ-1993) -- unless the engine attaches its
    built host (REQ-2100, codesource.attach), or a JDBC table its replica does not serve
    (REQ-2191). No engine runs any of them. Each is its type's ``read_once_per_statement`` hook
    (REQ-2251)."""
    from provisa.core.source_type_descriptor import descriptor

    # A view has no source of its own: it is expanded, never read. Its source (__derived__) is
    # typed by the engine's name, which is no source type and has no descriptor.
    if table.get("view_sql"):
        return False
    hook = descriptor(types[table["source_id"]]).read_once_per_statement
    return hook is not None and hook(table, state)


def _kept_for_good(state, table: dict) -> bool:
    """REQ-2031: whether ``table`` never expires and its replica has landed in this engine's store
    (``ReplicaRoutes.kept_for_good``). Such a table is read only from its replica: nothing reads
    it in place or runs it, whatever its kind."""
    key = (table["source_id"], table["schema_name"], table["table_name"])
    return key in state.replica_routes.kept_for_good


def _pipeline_tables(state, table_ids: Iterable[int]) -> dict[str, dict]:
    """The tables the statement reads that Provisa reads itself (``is_native_read``), by their
    sql names. A table kept for good is not one of them: its reads go to its replica, so a frozen
    code table never starts its worker (REQ-2031)."""
    index = _table_index(state)
    types = getattr(state, "source_types", None) or {}
    return {
        index.sql_name(t): t
        for t in index.read(table_ids)
        if is_native_read(t, types, state) and not _kept_for_good(state, t)
    }


def _unlanded_code_tables(state, table_ids: Iterable[int], exec_tree: exp.Expr) -> dict[int, dict]:
    """REQ-2100: the code tables the statement reads that are not landed for it, by their ids: those the engine attaches (codesource.attach), and those of a statement read DIRECT
    from its code (codesource.direct). Their parameters' conditions stay in the statement."""
    from provisa.codesource.attach import attached
    from provisa.codesource.direct import direct_tables

    ids = set(table_ids)
    direct = {t["id"] for t in direct_tables(state, ids, exec_tree)}
    return {
        t["id"]: t
        for t in (getattr(state, "tables", None) or [])
        if t.get("id") in ids and (t["id"] in direct or attached(state, t))
    }


def _given_in_statement(exec_tree: exp.Expr, table: dict) -> dict[str, object]:
    """REQ-2100: the parameters of an attached code table the statement gives a value in its own
    conditions (``_nf_{name} = value``, a literal or a bound parameter), by name."""
    from provisa.compiler.nf_extractor import bind_parameters
    from provisa.core.parameters import is_parameter

    names = {c["column_name"] for c in table["columns"] if is_parameter(c)}
    # Its conditions stay in the statement and are its host's to read: none is refused here.
    # A value bound when the statement runs ($N) is given, though not known here. Bound on a copy:
    # the binding changes the tree it reads, and this one only asks what it assigns.
    binding = bind_parameters(exec_tree.copy(), [], names, real=names)
    return dict.fromkeys(binding.assigned, "$bound")


def _registered_reads(state, table_ids: Iterable[int]) -> list[dict]:
    """The registered tables among those the statement reads. A table the build serves of no
    registration -- a Class table (REQ-2141), an entity's hub or link table (REQ-2281), all of
    negative id -- is none of them: keyed by its sql name, a Class named for its table (``animal
    breed`` over ``animal_breed``) would stand in for the registered table of that name, its
    columns no remote selection and no parameter of it."""
    return [t for t in _table_index(state).read(table_ids) if t["id"] > 0]


def _registrations(state, table_ids: Iterable[int]) -> dict[str, dict]:
    """The registered tables the statement reads, by their sql names: what ``landing_ttl`` reads
    a table's own TTL and parameters from (REQ-1986)."""
    return {_sql_name(t["table_name"]): t for t in _registered_reads(state, table_ids)}


def frozen_parameter_filters(state, table_ids: Iterable[int]) -> dict[str, str | None]:
    """REQ-2031: each parameter of a native-read or API table the statement reads that is kept for
    good (``_nf_<name>``; an API table's declared rows, REQ-2089), and the landed column its value
    filters: the table's column of the same name, or None when it has none. Its rows are landed,
    never fetched under the parameter, so a condition on the parameter filters them instead
    (``nf_extractor.extract_nf_args``)."""
    from provisa.core.parameters import NF_PREFIX, is_parameter

    ids = set(table_ids)
    types = getattr(state, "source_types", None) or {}
    filters: dict[str, str | None] = {}
    for t in getattr(state, "tables", None) or []:
        if t.get("id") not in ids or not (
            (is_native_read(t, types, state) and _kept_for_good(state, t))
            or _kept_api_table(state, t)
        ):
            continue
        landed = {c["column_name"] for c in t["columns"] if not is_parameter(c)}
        for c in t["columns"]:
            if is_parameter(c):
                name = c["column_name"].removeprefix(NF_PREFIX)
                filters[c["column_name"]] = name if name in landed else None
    return filters


def _real_parameters(state, table_ids: Iterable[int]) -> dict[str, str | None]:
    """The parameters of the tables the statement reads that are real columns of their tables (a
    partition key, a column value), each with the table's column it is: the one read from the
    parameter's path, else the one of its name. Their meaning is known, so a condition on one
    that assigns nothing is a filter on that column (REQ-1986)."""
    from provisa.core.parameter_binding import is_opaque
    from provisa.core.parameters import is_parameter, parameter_name

    ids = set(table_ids)
    real: dict[str, str | None] = {}
    for t in getattr(state, "tables", None) or []:
        if t.get("id") not in ids:
            continue
        held = {
            c.get("path") or c["column_name"]: c["column_name"]
            for c in t["columns"]
            if not is_parameter(c)
        }
        for c in t["columns"]:
            if is_parameter(c) and not is_opaque(c):
                real[c["column_name"]] = held.get(c.get("path") or parameter_name(c))
    return real


def _semantic_table(meta: Any, alias: str | None = None) -> exp.Table:
    """The registered table ``meta`` by its semantic name (``sql_rewrite.semantic_ref``) as a
    tree (REQ-913), aliased ``alias`` when given."""
    import sqlglot.expressions as exp

    from provisa.compiler.naming import domain_to_sql_name
    from provisa.compiler.sql_rewrite import semantic_table_name

    return exp.table_(
        semantic_table_name(meta),
        db=domain_to_sql_name(meta.domain_id),
        quoted=True,
        alias=None if alias is None else exp.to_identifier(alias, quoted=True),
    )


async def _join_keys(join, ctx, read: Callable[[exp.Expr], Awaitable[list]]) -> list:
    """The values a join or an ``IN (SELECT ...)`` gives a parameter (REQ-1986): ``join.query``,
    the read the binder derived from the governed statement, read by ``read`` as a step of that
    statement -- each governed relation in it as governance put it, over the registered table it
    reads -- so the role's row rules choose the rows and its masks the values the source is asked
    for. It is never governed again: a view a rule reads stands in it as its definition, which
    names its tables as their source does (``view_read.expand_rule_views``, REQ-1893)."""
    from provisa.compiler.governed_relation import reads_now, relations

    # The binder's tree (REQ-913), copied: ``join`` keys the values handed back, so its own tree
    # is never rewritten.
    tree = join.query.copy()
    for relation in relations(tree):
        table = relation.table
        if reads_now(table):
            # A rule's own relation, as governance put it: of a table the role need not be served.
            continue
        metas = [
            m
            for m in ctx.tables.values()
            if m.table_name == table.name
            and table.db in ("", m.schema_name)
            and table.catalog in ("", m.catalog_name)
        ]
        if not metas:
            raise LookupError(
                f"{table.name!r}, read for a parameter's values, is not in the role's model"
            )
        # The governed statement's own name for it, which the step is lowered from.
        table.replace(_semantic_table(metas[0], table.alias or None))
    return await read(tree)


def fed_join_parameters(state, table_ids: Iterable[int], tree: exp.Expr) -> set[str]:
    """REQ-2099: the parameter columns a statement joins over a relationship that feeds them --
    the relationship joins on the target's parameter column, the statement reads both of its ends
    and equates that column with the relationship's source column, and the target is a code table
    or a Qdrant search, which the feed reads. The materialize stage feeds them (``_feed_of``), each
    call given every parameter the relationship feeds from one source row; binding the join's
    column alone would give the target that one parameter, the rest unasked."""
    import sqlglot.expressions as exp

    from provisa.codesource.table import is_code_table
    from provisa.compiler.naming import apply_sql_name
    from provisa.core.parameters import NF_PREFIX
    from provisa.qdrant.table import is_search

    if not any(c.name.startswith(NF_PREFIX) for c in tree.find_all(exp.Column)):
        return set()
    ids = set(table_ids)
    types = getattr(state, "source_types", None) or {}
    targets = {t["id"]: t for t in (getattr(state, "tables", None) or []) if t.get("id") in ids}
    joins: dict[str, str] = {}
    for rel in getattr(state, "relationships", None) or []:
        target = targets.get(rel.get("target_table_id"))
        column = rel.get("target_column") or ""
        if (
            rel["parameters"]
            and target is not None
            and rel["source_table_id"] in ids
            and column.startswith(NF_PREFIX)
            and column[len(NF_PREFIX) :] in rel["parameters"]
            and (is_code_table(target, types) or is_search(target, types))
        ):
            joins[column.lower()] = apply_sql_name(rel["source_column"]).lower()
    if not joins:
        return set()
    fed: set[str] = set()
    for eq in tree.find_all(exp.EQ):
        left, right = eq.left, eq.right
        if not (isinstance(left, exp.Column) and isinstance(right, exp.Column)):
            continue
        for parameter, other in ((left, right), (right, left)):
            name = parameter.name.lower()
            if joins.get(name) == other.name.lower():
                fed.add(parameter.name)
    return fed


async def bind_statement(
    tree: exp.Expr,
    params: list | None,
    state,
    ctx,
    table_ids: Iterable[int],
    read_keys: Callable[[exp.Expr], Awaitable[list]],
    parameters: set[str],
):
    """REQ-1986: the one step that binds the parameters of the tables a governed statement reads
    (``nf_extractor.bind_parameters``), for every surface: what each read is asked for, with a
    join's distinct values read first and the calls capped by the operator's setting. Returns
    ``nf_extractor.Bound``, whose statement is ``tree`` bound in place (REQ-913).
    ``parameters``: the parameter columns that bind here. ``read_keys``: the rows' first values
    of a read cut out of the governed statement, routed as a step of it (:func:`_join_keys`)."""
    from provisa.compiler.nf_extractor import bind_parameters
    from provisa.core import settings_registry
    from provisa.core.parameter_binding import CALLS_SETTING

    table_ids = tuple(table_ids)
    # REQ-2099: a join over a relationship that feeds the target's parameters is the feed's, not
    # a join key's: the feed gives every fed parameter together, one set a source row.
    parameters = parameters - fed_join_parameters(state, table_ids, tree)
    typed = {
        name: ir_type
        for columns in ctx.native_filter_columns.values()
        for name, ir_type in columns.items()
        if name in parameters
    }
    binding = bind_parameters(
        tree,
        params or [],
        typed,
        frozen_parameter_filters(state, table_ids),
        real=_real_parameters(state, table_ids),
        cap=settings_registry.value(CALLS_SETTING),
    )
    keys = {join: await _join_keys(join, ctx, read_keys) for join in binding.joins}
    return binding.bound(keys)


#: REQ-1986: the scratch tables landed for the statement being planned -- rows of a table with a
#: TTL of 0 too many to inline -- each (CacheLocation, table name), dropped when it ends
#: (``pgwire._pipeline._execute_plan_in_org``). Open while the statement is routed.
_STATEMENT_SCRATCH: ContextVar[list | None] = ContextVar("statement_scratch", default=None)


@contextmanager
def statement_scratch() -> Iterator[list]:
    """Collect the scratch tables landed while one statement is planned (see
    :data:`_STATEMENT_SCRATCH`), and the API fills it fetches (``fill_cache.statement_fills``,
    REQ-1986). A nested statement's go to the one that holds it, which alone drops them when it
    ends: the nested statement is given none to drop, since the outer one may still read them."""
    from provisa.api_source.fill_cache import statement_fills

    if _STATEMENT_SCRATCH.get() is not None:
        yield []
        return
    scratch: list = []
    token = _STATEMENT_SCRATCH.set(scratch)
    try:
        with statement_fills():
            yield scratch
    finally:
        _STATEMENT_SCRATCH.reset(token)


def is_parameterized(table: dict) -> bool:  # REQ-1986
    """Whether ``table`` declares parameters: an OpenAPI/REST endpoint's path or query parameters,
    a code function's parameters, a Qdrant search's query, a GraphQL-remote or gRPC-remote
    table's arguments, a Cosmos DB partition key -- each registered as a parameter column
    (``core.parameters``)."""
    from provisa.core.parameters import is_parameter

    return any(is_parameter(c) for c in table.get("columns") or [])


def registration_of(state, source_id: str, table_name: str) -> dict:  # REQ-1986
    """The registered row of ``source_id``'s ``table_name``: what ``landing_ttl`` reads the
    table's own TTL and parameters from. A table read and not registered is an error."""
    for t in getattr(state, "tables", None) or []:
        if t.get("source_id") == source_id and t.get("table_name") == table_name:
            return t
    raise LookupError(f"table {table_name!r} of source {source_id!r} is not registered")


def landing_ttl(table: dict, state, endpoint_ttl: int | None = None) -> int:  # REQ-1986
    """The seconds a table's landed rows are kept -- the one resolver every landing surface asks.

    A parameterized table (``is_parameterized``) keeps its rows for its own TTL, else not at all
    (0): it is read live for each statement and nothing is reused across statements, whatever
    its source or the organisation says, unless the table itself sets a TTL; then the rows each
    set of arguments answers are reused for it. Any other table's is the first one set of its own,
    its source's, the response cache's default and, for an API endpoint, the endpoint's. A TTL of
    0 is set: the rows are never kept. A read live (``core.read_live``, REQ-2471) keeps and
    reuses none: 0."""
    from provisa.core.read_live import live

    if live():
        return 0
    own = table.get("cache_ttl")
    if own is not None:
        return int(own)
    if is_parameterized(table):
        return 0
    # Each asked only when every one before it is unset.
    for ttl in (
        lambda: getattr(state, "source_cache", {}).get(table["source_id"], {}).get("cache_ttl"),
        lambda: state.response_cache_default_ttl,
        lambda: endpoint_ttl,
    ):
        if (value := ttl()) is not None:
            return int(value)
    raise ValueError(f"table {table['table_name']!r}: no TTL is set, nor any default")


async def _mat_pipeline_table(
    tn: str,
    table: dict,
    state,
    cache_rewrites: dict,
    values_cte_entries: dict,
    nf_args: dict | None,
    statement: exp.Expr,
) -> None:
    """Run a pipeline table with the statement's arguments and land its rows for the engine,
    kept under those arguments for the table's TTL (REQ-1980): two argument sets are two
    answers, never one. ``statement`` is the caller's tree (REQ-913,
    ``connector_contract.Read``), read and never changed."""
    source_type = state.source_types[table["source_id"]]
    from provisa.codesource.languages import CODE_SOURCE_TYPES

    if source_type in CODE_SOURCE_TYPES:
        # REQ-2100, REQ-1756: a code table is called by its source's proxy, which plans the
        # read -- its declared predicates a pre-filter -- and its rows are kept under every
        # argument the call was given.
        from provisa.codesource.proxy import CodeProxy
        from provisa.codesource.table import cache_arguments as code_arguments
        from provisa.federation.connector_contract import Read

        proxy = CodeProxy()
        plan = await proxy.plan(
            state,
            Read(
                table=table,
                name=tn,
                statement=statement,
                source_id=table["source_id"],
                arguments=nf_args,
            ),
        )
        await _land_per_statement(
            tn,
            table,
            state,
            cache_rewrites,
            values_cte_entries,
            code_arguments(table, plan.arguments),
            lambda: proxy.call(state, plan),
        )
        return
    if source_type == "qdrant":
        # A search table is landed (REQ-1983): its connector's call, under its arguments.
        from provisa.federation.connector_contract import Plan, Read
        from provisa.qdrant.contract import QdrantContract
        from provisa.qdrant.table import cache_arguments as search_arguments

        search = Plan(
            read=Read(table=table, name=tn, statement=statement, source_id=table["source_id"]),
            arguments=dict(nf_args or {}),
        )
        await _land_per_statement(
            tn,
            table,
            state,
            cache_rewrites,
            values_cte_entries,
            search_arguments(table, nf_args),
            lambda: QdrantContract().call(state, search),
        )
        return
    if source_type == "jdbc":
        # REQ-2191: the floor -- one SELECT in the source's dialect, its parameters' equalities.
        from provisa.jdbc_source.table import cache_arguments as floor_arguments
        from provisa.jdbc_source.table import read as floor_read

        await _land_per_statement(
            tn,
            table,
            state,
            cache_rewrites,
            values_cte_entries,
            floor_arguments(table, nf_args),
            lambda: floor_read(state, table, nf_args, statement),
        )
        return
    if source_type == "cosmosdb":
        from provisa.cosmosdb.table import cache_arguments, read
    elif source_type == "elasticsearch":
        from provisa.elasticsearch.native_table import cache_arguments, read
    else:
        from provisa.mongodb.pipeline_table import cache_arguments, read
    await _land_per_statement(
        tn,
        table,
        state,
        cache_rewrites,
        values_cte_entries,
        cache_arguments(table, nf_args),
        lambda: read(state, table, nf_args),
    )


def tables_landed_direct(state, table_ids: Iterable[int], exec_tree: exp.Expr) -> list[dict]:
    """REQ-2100: the tables of ``exec_tree`` (read, never changed: REQ-913) that
    :func:`land_direct_reads` lands -- read DIRECT from their code, not attached by the engine.
    Empty: it leaves the statement as it is."""
    from provisa.codesource.attach import attached
    from provisa.codesource.direct import direct_tables

    return [t for t in direct_tables(state, table_ids, exec_tree) if not attached(state, t)]


def _put_in_for(
    read: _TableRead, landed: dict, inline: dict, cache_rewrites: dict, values_cte_entries: dict
) -> None:
    """Hand the statement what one table's read answered -- ``landed`` (its cache table) or
    ``inline`` (its rows), each holding that table's alone -- under the table's key in it."""
    for answered, into in ((landed, cache_rewrites), (inline, values_cte_entries)):
        for answer in answered.values():
            into[read.key] = answer


async def land_direct_reads(
    exec_tree: exp.Expr, params: list | None, state, table_ids: Iterable[int]
) -> tuple[exp.Expr, list | None]:
    """REQ-2100: ``exec_tree`` -- a statement read DIRECT from its code that the engine runs after
    all (it failed a routing gate) -- with each of its tables the engine does not attach landed
    now, under the arguments its parameters' conditions give it, those conditions taken out of it
    as a landed read's are, in place (REQ-913); and its parameters, renumbered with them."""
    from provisa.api_source.engine_cache import rewrite_all_from_cache
    from provisa.cache.values_cte import with_values_ctes
    from provisa.compiler.nf_extractor import extract_nf_args
    from provisa.core.parameters import is_parameter

    tables = tables_landed_direct(state, table_ids, exec_tree)
    if not tables:
        return exec_tree, params
    names = {c["column_name"] for t in tables for c in t["columns"] if is_parameter(c)}
    exec_tree, clean, given = extract_nf_args(exec_tree, params or [], names)
    reads = {r.row["id"]: r for r in statement_reads(state, exec_tree, table_ids) if r.row}
    cache_rewrites: dict = {}
    values_cte_entries: dict = {}
    for table in tables:
        read = reads[table["id"]]
        landed: dict = {}
        inline: dict = {}
        await _mat_pipeline_table(
            read.name,
            table,
            state,
            landed,
            inline,
            given or None,
            exec_tree,  # REQ-913: the statement's tree (connector_contract.Read.statement)
        )
        _put_in_for(read, landed, inline, cache_rewrites, values_cte_entries)
    exec_tree = with_values_ctes(exec_tree, values_cte_entries)
    rewrite_all_from_cache(exec_tree, cache_rewrites)
    # The bound values the conditions held went with them.
    return exec_tree, clean if params else params


async def mat_live_part(
    table_read: _TableRead, part, state, cache_rewrites: dict, values_cte_entries: dict
) -> None:
    """REQ-2000: a live-only table's part of an engine-answered statement
    (``federation.live_only``), read live from its source and landed for the engine under the
    part's text, as a pipeline table's rows are under its arguments."""
    from provisa.federation.live_only import read

    landed: dict = {}
    inline: dict = {}
    await _land_per_statement(
        table_read.name,
        part.table,
        state,
        landed,
        inline,
        # The landing's key, the part as PostgreSQL text: a name for its rows, never read as SQL.
        {"part": part.tree.sql(dialect="postgres")},
        lambda: read(state, part),
    )
    _put_in_for(table_read, landed, inline, cache_rewrites, values_cte_entries)


def _naming_the_source(source_id: str, answer):
    """``answer``, whose failure over HTTP is refused naming the source and logged: httpx's text
    is the source's internal URL."""

    async def reading():
        try:
            return await answer()
        except httpx.HTTPError as failed:
            log.warning("source %s failed a read: %s", source_id, failed)
            raise SourceUnavailable(source_id) from failed

    return reading


async def _land_per_statement(
    tn: str,
    table: dict,
    state,
    cache_rewrites: dict,
    values_cte_entries: dict,
    key: dict,
    answer,
) -> None:
    """Hand the engine the rows ``answer()`` reads for one statement's read of ``table``.

    With a TTL above 0 they are landed, kept under ``key`` for the TTL and reused by the next
    statement that asks the same: the reuse pays for the write. With a TTL of 0 the read is live
    for this statement alone (REQ-1986): rows up to the large-result threshold are inlined into
    it as a VALUES CTE, with no write on any engine -- on a warehouse engine a table write costs
    seconds -- and more are landed in a scratch table dropped when the statement ends, never
    kept or reused."""
    from provisa.api_source.engine_cache import (
        analyze_cache_table,
        cache_location,
        cache_table_name,
        ensure_cache_schema,
        org_cache_schema,
        resolved_cache_catalog,
        schedule_drop,
        table_known_live,
    )
    from provisa.executor.redirect import RedirectConfig

    source_id = table["source_id"]
    engine = state.federation_engine
    ttl = landing_ttl(table, state)
    answer = _naming_the_source(source_id, answer)
    cache_loc = cache_location(source_id, resolved_cache_catalog(engine), org_cache_schema(state))
    if ttl == 0:
        await _answer_live(
            tn,
            state,
            cache_loc,
            cache_rewrites,
            values_cte_entries,
            answer,
            _registered_value_types(table),
        )
        return
    cache_tbl = cache_table_name(source_id, f"pipeline:{tn}", key)
    if table_known_live(cache_loc, cache_tbl):
        cache_rewrites[tn] = (cache_loc, cache_tbl)
        return
    with engine.isolated_sync() as _c:
        ensure_cache_schema(_c, cache_loc)
    answer = await answer()
    await engine.land_source_table(
        schema=cache_loc.schema, table=cache_tbl, columns=answer.columns, rows=answer.rows
    )
    await analyze_cache_table(engine, cache_loc, cache_tbl)
    schedule_drop(engine, cache_loc, cache_tbl, ttl, RedirectConfig.from_env())
    cache_rewrites[tn] = (cache_loc, cache_tbl)
    log.warning("[MAT] pipeline %s: %d rows → %s", tn, len(answer.rows), cache_tbl)


@dataclass(frozen=True)
class _LiveRead:
    """The rows one statement's live read of a table answers, and their (name, type) columns."""

    rows: list[dict]
    columns: list[tuple[str, str]]


async def _answer_live(
    tn: str,
    state,
    cache_loc,
    cache_rewrites: dict,
    values_cte_entries: dict,
    answer,
    registered: Mapping[str, str],
) -> None:
    """A TTL-0 read (REQ-1986): inlined when its rows are within the large-result threshold
    (``redirect.threshold``), else landed in a scratch table of this statement alone. Inlined,
    a column keeps its ``registered`` type (:func:`_registered_value_types`) where the table
    registers it: the landing type of an API column is a projection of it (a jsonb column lands as text)."""
    from provisa.api_source.engine_cache import ensure_cache_schema
    from provisa.codesource.landed import CodeRead
    from provisa.executor.redirect import RedirectConfig

    read = await answer()
    code_read = isinstance(read, CodeRead)
    count = read.num_rows if code_read else len(read.rows)
    if count <= RedirectConfig.from_env().threshold:
        names = [name for name, _ in read.columns]
        types = {name: registered.get(name, landed) for name, landed in read.columns}
        values_cte_entries[tn] = InlineRows(read.rows, names, column_types=types)
        log.warning("[MAT] live %s: %d rows inline", tn, count)
        return
    scratch = _STATEMENT_SCRATCH.get()
    if scratch is None:
        raise RuntimeError(f"{tn!r}: a scratch table is landed only while a statement is planned")
    engine = state.federation_engine
    scratch_tbl = f"scratch__{secrets.token_hex(12)}"
    with engine.isolated_sync() as _c:
        ensure_cache_schema(_c, cache_loc)
    # REQ-2194: a code table's rows are the worker's Arrow, appended as it is to the table this
    # statement alone reads where the engine's store takes Arrow.
    as_arrow = code_read and engine.takes_arrow
    await engine.land_source_table(
        schema=cache_loc.schema,
        table=scratch_tbl,
        columns=read.columns,
        rows=[] if as_arrow else read.rows,
    )
    scratch.append((cache_loc, scratch_tbl))
    if as_arrow:
        with source_errors(of_a_role=True):  # REQ-2087: no rule of the role has read the rows
            batch = await asyncio.to_thread(read.arrow)
        await engine.append_arrow(
            schema=cache_loc.schema, table=scratch_tbl, columns=read.columns, batch=batch
        )
    cache_rewrites[tn] = (cache_loc, scratch_tbl)
    log.warning("[MAT] live %s: %d rows → scratch %s", tn, count, scratch_tbl)


async def drop_scratch(scratch, state) -> None:  # REQ-1986
    """Drop the scratch tables a statement landed, now that it has ended."""
    from provisa.api_source.engine_cache import drop_cache_table
    from provisa.executor.redirect import RedirectConfig

    for cache_loc, table in scratch:
        await drop_cache_table(
            state.federation_engine, cache_loc, table, 0, RedirectConfig.from_env()
        )


def _parameter_tables(state, table_ids: Iterable[int]) -> dict[str, list]:
    """The parameter columns of each registered table the statement reads, by its sql name. A
    native-read or API table kept for good (REQ-2089) has none to give: its landed rows are read
    whole, a condition on a parameter filtering them (``frozen_parameter_filters``, REQ-2031)."""
    from provisa.compiler.naming import apply_sql_name
    from provisa.core.parameters import is_parameter

    types = getattr(state, "source_types", None) or {}
    return {
        apply_sql_name(t["table_name"]): [c for c in t["columns"] if is_parameter(c)]
        for t in _registered_reads(state, table_ids)
        if not (
            (is_native_read(t, types, state) and _kept_for_good(state, t))
            or _kept_api_table(state, t)
        )
    }


def _missing_parameters(
    params_of: dict[str, list],
    tn: str,
    endpoint,
    nf_args: dict | None,
    ctx,
    feed: "_Feed | None" = None,
) -> list[str]:
    """The required parameters of ``tn`` the statement gives no value (REQ-1986). A join on a
    parameter gives it its values through the statement's binding (``bind_statement``); a
    parameter the relationship ``feed`` feeds from the parent the statement reads is given by
    that relationship (REQ-2099)."""
    from provisa.compiler.naming import apply_sql_name
    from provisa.core.parameters import NF_PREFIX, missing_parameters

    columns = params_of.get(apply_sql_name(tn))
    if not columns:
        return []
    fed = set() if feed is None else {apply_sql_name(p) for p in feed.parameters}
    return missing_parameters(
        columns,
        nf_args,
        lambda column: apply_sql_name(column.removeprefix(NF_PREFIX)) in fed,
    )


@dataclass(frozen=True)
class _Feed:
    """REQ-2099: a relationship that feeds a parameterized table's parameters from its source
    table, which the statement also reads: ``parameters`` maps each fed parameter to the source
    column whose value it is given, and ``source`` is the source table as the role sees it."""

    relationship: str
    parameters: dict[str, str]
    source: Any  # the source table's TableMeta in the statement's model
    # The target's column the relationship joins on (REQ-2099): a parameter column when the
    # target's rows do not carry the value they were read for, as a Qdrant search's points do not.
    target_column: str | None = None


def _feed_of(state, ctx, table: dict, table_ids: Iterable[int], given: dict | None) -> _Feed | None:
    """The relationship feeding ``table``'s parameters from a table the statement reads, or None.
    Only a table of the role's model feeds one: the source is read as the role reads it. A
    statement that gives one of the parameters the relationship feeds reads the table under its
    own arguments, and is not fed: a search for a phrase of its own, beside the lines it joins its
    points back to."""
    from provisa.compiler.naming import apply_sql_name

    if ctx is None:
        return None
    stated = {apply_sql_name(k.lstrip("_")) for k, v in (given or {}).items() if v is not None}
    ids = set(table_ids)
    metas = {m.table_id: m for m in ctx.tables.values()}
    for rel in getattr(state, "relationships", None) or []:
        if not rel["parameters"] or rel.get("target_table_id") != table["id"]:
            continue
        if stated & {apply_sql_name(p) for p in rel["parameters"]}:
            continue
        source = metas.get(rel["source_table_id"])
        if source is not None and source.table_id in ids:
            return _Feed(rel["id"], dict(rel["parameters"]), source, rel.get("target_column"))
    return None


def _carried(feed: _Feed, state) -> dict[str, tuple[str, str]]:
    """REQ-2099: the parameter column the relationship joins on, when it joins on one, as
    ``{column: (parameter, IR type)}``: each fed row carries the value its argument set gave that
    parameter, typed as the source column it was read from, so the join matches each row to the
    source row it was read for. Empty when the relationship joins on a column of the rows."""
    from provisa.core.parameters import NF_PREFIX

    column = feed.target_column
    if column is None or not column.startswith(NF_PREFIX):
        return {}
    parameter = column[len(NF_PREFIX) :]
    if parameter not in feed.parameters:
        raise ValueError(
            f"relationship {feed.relationship!r} joins on {column!r}, a parameter it does not feed"
        )
    source_column = feed.parameters[parameter]
    [source] = [t for t in state.tables if t["id"] == feed.source.table_id]
    [data_type] = [c["data_type"] for c in source["columns"] if c["column_name"] == source_column]
    return {column: (parameter, data_type)}


def _fed_argument_read(feed: _Feed) -> exp.Select:
    """REQ-2099: the read of ``feed``'s distinct argument sets, as a tree (REQ-913): each source
    column under the name of the parameter it is given, from the source table by its semantic
    name."""
    import sqlglot.expressions as exp

    from provisa.compiler.naming import apply_sql_name

    projection = [
        exp.alias_(exp.column(apply_sql_name(column), quoted=True), parameter, quoted=True)
        for parameter, column in feed.parameters.items()
    ]
    return exp.select(*projection).distinct().from_(_semantic_table(feed.source))


async def _fed_argument_sets(feed: _Feed, role_id: str) -> list[dict]:
    """The distinct argument sets ``feed`` gives: its source columns read through the one
    pipeline as ``role_id`` reads them (REQ-2099), so the role's row rules choose the rows and its
    masks the values the code is given."""
    from provisa.core.request_context import current_session_vars
    from provisa.pgwire._pipeline import _execute_plan, _govern_and_route

    plan = await _govern_and_route(
        _fed_argument_read(feed).sql(dialect="postgres"),
        role_id,
        session_vars=current_session_vars.get(),
    )
    result = await _execute_plan(plan)
    return [dict(zip(result.column_names, row, strict=True)) for row in result.rows]


async def _mat_fed_table(
    tn: str,
    table: dict,
    feed: _Feed,
    role_id: str,
    state,
    cache_rewrites: dict,
    values_cte_entries: dict,
    nf_args: dict | None,
) -> None:
    """A code table or a Qdrant search joined over a relationship that feeds its parameters
    (REQ-2099): called once per distinct argument set the source gives the role, with the
    statement's own arguments for the parameters the relationship does not feed, and landed
    together for the engine's join, kept under those argument sets for the table's TTL. A search's
    rows carry the value of the parameter the relationship joins on (:func:`_carried`)."""
    from provisa.qdrant.table import is_search

    given = dict(nf_args or {})
    sets = [{**given, **fed} for fed in await _fed_argument_sets(feed, role_id)]
    key = {"fed_by": feed.relationship, "sets": json.dumps(sets, sort_keys=True, default=str)}
    if is_search(table, state.source_types):
        from provisa.qdrant.table import read_each as search_each

        carried = _carried(feed, state)

        def answer():
            return search_each(state, table, sets, carried)
    else:
        from provisa.codesource.proxy import CodeProxy

        def answer():
            # REQ-2099: through the code source's proxy, once per set of the parent's values.
            return CodeProxy().call_each(state, table, sets, joined=True)

    await _land_per_statement(tn, table, state, cache_rewrites, values_cte_entries, key, answer)


def _refuse_or_drop(
    exec_tree: exp.Expr, read: _TableRead, missing: list[str], dropped_tables: dict
) -> None:
    """A ``read`` lacking ``missing``: refused, naming the table and the parameters -- unless it is
    only a branch of a UNION (a multi-label sweep), whose branch is dropped."""
    from provisa.compiler.nf_extractor import drop_union_branches_for_table, reads_table
    from provisa.core.parameter_binding import ParameterRequired
    from provisa.core.parameters import missing_reason

    reason = missing_reason(missing)
    # Probed on a copy: the branch is dropped by the optimize stage, after every table is weighed.
    if reads_table(drop_union_branches_for_table(exec_tree.copy(), read.key), read.key):
        raise ParameterRequired(read.name, missing)
    log.warning(
        "[MAT] %s lacks required parameter(s) %s — dropping its union branch", read.key, missing
    )
    dropped_tables[read.key] = reason


def _gql_table_in(reg: dict, table_name: str) -> dict | None:
    """The table of the graphql_remote registration ``reg`` named ``table_name`` (snake_case or
    camelCase), or None."""
    from provisa.compiler.naming import apply_sql_name as _asn

    normalised = _asn(table_name)
    return next(
        (t for t in reg.get("tables", []) if t["sql_name"] in (table_name, normalised)), None
    )


def _lookup_gql_remote_table(state, table_name: str, source_id: str | None = None):
    """Find a graphql_remote table registration by SQL table name (snake_case or camelCase), of
    ``source_id`` alone when it is given: another source may hold a table of the name. What it
    says, for work that calls nothing: a read of the remote takes its registration through
    :func:`_called_gql_remote_table`."""
    gql_srcs = getattr(state, "graphql_remote_sources", {})
    for held_by, reg in gql_srcs.items():
        if source_id not in (None, held_by):
            continue
        tbl = _gql_table_in(reg, table_name)
        if tbl is not None:
            return reg, tbl
    return None, None


def _called_gql_remote_table(state, table_name: str, source_id: str):
    """:func:`_lookup_gql_remote_table` of ``source_id``, for a read that calls the remote: its
    registration taken for the version of the model the read is governed by (REQ-1914)."""
    from provisa.api.org_runtime import sources_of

    if source_id not in getattr(state, "graphql_remote_sources", {}):
        return None, None
    reg = state.graphql_remote_sources.of(sources_of(state)).get(source_id)
    tbl = _gql_table_in(reg, table_name)
    return (reg, tbl) if tbl is not None else (None, None)


def _grpc_query_in(reg: dict, table_name: str):
    """The query method of the grpc_remote registration ``reg`` landed as ``table_name``, by its
    landed name or its SQL name, or None."""
    prefix = f"{reg.get('namespace', '')}__" if reg.get("namespace") else ""
    for q in reg.get("queries", []):
        landed = f"{prefix}{q.service}__{q.method}"
        if table_name in (landed, _sql_name(landed)):
            return q
    return None


def _lookup_grpc_remote_table(state, table_name: str, source: str | None = None):
    """Find a grpc_remote query registration by its landed table name (<ns__>service__method) or
    by the SQL name the naming convention gives it (REQ-325, REQ-194): SQL addresses the table by
    its alias, so a read names it that way. Of ``source`` alone when it is given: another source
    may hold a table of the name. What it says, for work that calls nothing: a read of the remote
    takes its registration through :func:`_called_grpc_remote_table`.

    Returns (source_id, reg, query) — the registration dict (see grpc_remote_router.py) carries
    no "source_id" key of its own, only its channel/queries/etc., so the source_id must come from
    the state.grpc_remote_sources mapping key itself.
    """
    grpc_srcs = getattr(state, "grpc_remote_sources", {})
    for source_id, reg in grpc_srcs.items():
        if source not in (None, source_id):
            continue
        q = _grpc_query_in(reg, table_name)
        if q is not None:
            return source_id, reg, q
    return None, None, None


def _called_grpc_remote_table(state, table_name: str, source_id: str):
    """:func:`_lookup_grpc_remote_table` of ``source_id``, for a read that calls the remote: its
    registration taken for the version of the model the read is governed by (REQ-1914)."""
    from provisa.api.org_runtime import sources_of

    if source_id not in getattr(state, "grpc_remote_sources", {}):
        return None, None
    reg = state.grpc_remote_sources.of(sources_of(state)).get(source_id)
    q = _grpc_query_in(reg, table_name)
    return (reg, q) if q is not None else (None, None)


async def _promote_joined_from_fills(
    state, ep, tn, hot, col_names, meta_cols, cache_loc, hot_threshold, column_types
) -> None:
    """Read a joined API table's fills from the store and hold them in the hot tier for the next
    request's Values CTE. Best effort: the hot copy is an optimization of a later request, and
    this request already has its answer -- a failure here is post-answer housekeeping, so it is
    logged rather than failing a read that has already been answered."""
    try:
        rows = await _mat_fetch_rows_from_fills(ep, col_names, meta_cols, state)
        if 0 < len(rows) <= hot_threshold:
            hot.hold(
                tn,
                catalog=cache_loc.catalog,
                schema=cache_loc.schema,
                pk_column=col_names[0] if col_names else "id",
                rows=rows,
                column_names=col_names,
                column_types=column_types,
                whole=True,
            )
            log.warning(
                "[MAT] promoted %s → hot tier (%d rows) for next-request Values CTE", tn, len(rows)
            )
    except Exception as exc:
        log.warning("[MAT] _promote_joined_from_fills failed for %s: %s", tn, exc)


def _normalize_mat_value(v):
    """Normalize a value for materialization into the engine cache (VARCHAR/scalar types)."""
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    if v is None:
        return None
    if isinstance(v, (int, float, bool)):
        return v
    return str(v)


async def _fetch_gql_remote_rows(
    tn, gql_reg, gql_tbl, col_selections, variables, gql_to_sql, max_items, max_rows
) -> tuple[list[dict], bool]:
    """Fetch a graphql_remote field (with its native-filter args) and remap each row's GQL field
    keys to the sql column names the store lands under. A single-record field returns null (→ [None])
    when nothing matches — drop non-dict rows so the caller lands an empty result, not a crash.
    The flag: the read stopped at max_rows with more to read (REQ-1350)."""
    from provisa.graphql_remote.contract import call_field
    from provisa.graphql_remote.executor import NO_POLICY

    # REQ-2061: the table's fixed arguments are sent with every read; a read gives no value for one.
    variables = {**(gql_tbl.get("arguments") or {}), **(variables or {})}
    answer = await call_field(
        gql_reg["source_id"],
        tn,
        {
            "url": gql_reg["url"],
            "auth": gql_reg.get("auth"),
            "field_name": gql_tbl.get("field_name") or gql_tbl["name"],
            "columns": col_selections,
            "required_args": remote_arguments(gql_tbl) or None,
            "limit": max_items,
            "pagination": gql_tbl.get("pagination"),
            "rows_path": gql_tbl.get("rows_path"),
            "max_rows": max_rows,
            "error_policy": gql_reg.get("error_policy") or NO_POLICY,
        },
        variables or None,
    )
    rows = [
        {gql_to_sql.get(k, k): v for k, v in row.items()}
        for row in answer.rows
        if isinstance(row, dict)
    ]
    return rows, answer.cut


def _registered_selections(registration: dict) -> list[tuple[str, str | None, str | None]]:
    """The columns the model registers for a remote GraphQL table, each ``(name, data_type,
    gql_selection)``; a parameter column is an argument of the call, never a selected field
    (REQ-1986)."""
    from provisa.core.parameters import is_parameter

    return [
        (c["column_name"], c["data_type"], c["gql_selection"])
        for c in registration["columns"]
        if not is_parameter(c)
    ]


async def _mat_gql_remote_table(
    tn: str,
    gql_reg: dict,
    gql_tbl: dict,
    state,
    hot: _StatementHot,
    _hot_threshold: int,
    cache_rewrites: dict,
    values_cte_entries: dict,
    extra_selections: dict[str, str] | None = None,
    variables: dict | None = None,
    *,
    registration: dict,
) -> None:
    """Materialize a graphql_remote-backed table into the engine cache or VALUES CTE, kept for
    ``registration``'s TTL (``landing_ttl``); with a TTL of 0 it is read live for this statement
    alone (REQ-1986)."""
    from provisa.api_source.engine_cache import (
        org_cache_schema,
        cache_location,
        cache_table_name,
        ensure_cache_schema,
        land_api_cache,
        resolved_cache_catalog,
        schedule_drop,
        table_known_live,
    )
    from provisa.executor.redirect import RedirectConfig
    from dataclasses import dataclass as _dc

    @_dc
    class _GCol:
        name: str
        type: str

    _GQL_TYPE_MAP = {
        "text": "string",
        "integer": "integer",
        "numeric": "number",
        "boolean": "boolean",
        "jsonb": "jsonb",
    }
    from provisa.graphql_remote.executor import (
        RemoteErrors,
        column_selection,
        with_registered_columns,
    )

    col_dicts = with_registered_columns(
        list(gql_tbl.get("columns", [])),
        _registered_selections(registration),
        [c["column_name"] for c in registration["columns"] if c["missing_at_source"]],  # REQ-1387
    )
    if extra_selections:
        _existing_names = {c["name"] for c in col_dicts}
        for _fname, _gql_sel in extra_selections.items():
            if _fname not in _existing_names:
                col_dicts.append({"name": _fname, "type": "jsonb", "gql_selection": _gql_sel})
    # The columns the relation holds: a field pointing at one object of a registered type is a
    # relationship, not data (graphql_remote.relation_columns -- the one statement of that rule).
    from provisa.graphql_remote.relation_columns import governed_types, reference_columns

    _governed_excluded = reference_columns(
        {"columns": col_dicts}, governed_types(getattr(state, "graphql_remote_sources", {}))
    )
    if _governed_excluded:
        col_dicts = [c for c in col_dicts if c["name"] not in _governed_excluded]
    from provisa.compiler.naming import apply_sql_name as _apply_sql_name

    def _sel_from_obj_fields(fname: str, sub_fields: list) -> str:
        parts = []
        for sf in sub_fields or []:
            if sf.get("fields"):
                parts.append(_sel_from_obj_fields(sf["name"], sf["fields"]))
            else:
                parts.append(sf["name"])
        return f"{fname} {{ {' '.join(parts)} }}" if parts else fname

    # Synthesize gql_selection from gql_object_fields when not explicitly set
    for _c in col_dicts:
        if not _c.get("gql_selection") and _c.get("gql_object_fields"):
            _c["gql_selection"] = _sel_from_obj_fields(_c["name"], _c["gql_object_fields"])

    # Map raw GQL field name → SQL name (snake_case) so CTE headers match SQL column refs
    _gql_to_sql = {c["name"]: _apply_sql_name(c["name"]) for c in col_dicts}
    col_names = [_gql_to_sql[c["name"]] for c in col_dicts]
    col_selections = [column_selection(c) for c in col_dicts]
    col_objs = [
        _GCol(name=_gql_to_sql[c["name"]], type=_GQL_TYPE_MAP.get(c.get("type", "text"), "string"))
        for c in col_dicts
    ]

    _cache_cat = resolved_cache_catalog(state.federation_engine)
    # REQ-1623: the cache belongs to the org and environment that filled it, so retiring the
    # environment removes it and no org or environment serves another's cached rows.
    gql_cache_loc = cache_location(
        gql_reg["source_id"], _cache_cat, org_cache_schema(state, "_gql_cache")
    )
    _cache_hash: dict = {"cols": sorted(col_selections)}
    if variables:
        _cache_hash.update(variables)
    gql_cache_tbl = cache_table_name(gql_reg["source_id"], tn, _cache_hash)

    redirect_config = RedirectConfig.from_env()

    # A schema-less materialization store (SQLite) has no separate cache schema to CREATE, so the
    # engine-cache path (ensure_cache_schema → CREATE SCHEMA) is unavailable. Fetch fresh from the
    # remote and inject the result INLINE as a VALUES CTE — the parameterized fetch is bounded by
    # max_list_items, and an empty result still injects an empty CTE (query returns []).
    from urllib.parse import urlparse as _urlparse

    _store_scheme = _urlparse(state.federation_engine.materialize_store_dsn()).scheme.split("+", 1)[
        0
    ]
    _max_items = state.config.graphql_remote.max_list_items
    from provisa.federation.registry_view import connection_rows

    _max_rows = await connection_rows(state, gql_reg["source_id"], tn)  # REQ-318

    async def _fetch() -> tuple[list[dict], bool]:
        try:
            return await _fetch_gql_remote_rows(
                tn, gql_reg, gql_tbl, col_selections, variables, _gql_to_sql, _max_items, _max_rows
            )
        except httpx.HTTPError as failed:
            log.warning("source %s failed a read: %s", gql_reg["source_id"], failed)
            raise SourceUnavailable(gql_reg["source_id"]) from failed
        except RemoteErrors as refused:
            # The remote refused the read (a value its argument's type rejects, say): the
            # source failed it, named to the caller; what it said is the operator's, logged.
            log.warning("source %s refused a read of %s: %s", gql_reg["source_id"], tn, refused)
            raise SourceUnavailable(gql_reg["source_id"]) from refused
        except Exception as fetch_exc:
            raise RuntimeError(f"GQL remote fetch failed for {tn!r}: {fetch_exc}") from fetch_exc

    if _store_scheme == "sqlite":
        gql_rows, _cut = await _fetch()
        # Inline THIS query only — never held by the hot tier: a parameterized fetch is keyed by
        # its arg, so holding it as the table's rows would serve one arg's rows for another.
        values_cte_entries[tn] = InlineRows(
            gql_rows, col_names, column_types=_registered_types(registration)
        )
        return

    ttl = landing_ttl(registration, state)
    if ttl == 0:
        # REQ-1986: read live for this statement alone; nothing is kept or reused.
        from provisa.api_source.engine_cache import _land_columns

        async def _answer() -> _LiveRead:
            rows, _cut = await _fetch()
            return _LiveRead(rows=rows, columns=_land_columns(col_objs))

        await _answer_live(
            tn,
            state,
            gql_cache_loc,
            cache_rewrites,
            values_cte_entries,
            _answer,
            _registered_types(registration),
        )
        return

    # Cache hit — only trust in-process table_known_live
    with state.federation_engine.isolated_sync() as _c:
        ensure_cache_schema(_c, gql_cache_loc)
    if table_known_live(gql_cache_loc, gql_cache_tbl):
        cache_rewrites[tn] = (gql_cache_loc, gql_cache_tbl)
        return

    # Cache miss — fetch from remote
    gql_rows, cut = await _fetch()
    if cut:
        # REQ-1350: an answer cut at max_rows lands under a name of this statement's own, so no
        # later statement finds it as the table's answer, and it is never held hot.
        gql_cache_tbl = cache_table_name(
            gql_reg["source_id"], tn, {**_cache_hash, "__cut__": secrets.token_hex(8)}
        )

    # Land in the engine cache. A failed landing fails the read: the statement is rewritten to
    # the cache table below, which would otherwise be read unwritten or stale (REQ-1661).
    try:
        await land_api_cache(
            state.federation_engine, gql_cache_loc, gql_cache_tbl, gql_rows, col_objs
        )
    except Exception as cache_exc:
        raise RuntimeError(f"GQL remote landing failed for {tn!r}: {cache_exc}") from cache_exc
    schedule_drop(state.federation_engine, gql_cache_loc, gql_cache_tbl, ttl, redirect_config)

    # Inline as VALUES CTE if below threshold; else use cache rewrite
    if 0 < len(gql_rows) <= _hot_threshold:
        entry = hot.hold(
            tn,
            catalog=gql_cache_loc.catalog,
            schema=gql_cache_loc.schema,
            pk_column=col_names[0] if col_names else "id",
            rows=gql_rows,
            column_names=col_names,
            column_types=_registered_types(registration),
            # A fetch with variables, or a cut answer (REQ-1350), is not the table's rows.
            whole=not variables and not cut,
        )
        values_cte_entries[tn] = entry
        log.warning("[GQL REMOTE] VALUES CTE inline for %s (%d rows)", tn, len(gql_rows))
    else:
        cache_rewrites[tn] = (gql_cache_loc, gql_cache_tbl)
        log.warning(
            "[GQL REMOTE] %d rows → the engine cache %s.%s.%s",
            len(gql_rows),
            gql_cache_loc.catalog,
            gql_cache_loc.schema,
            gql_cache_tbl,
        )


async def _mat_grpc_remote_table(
    tn: str,
    source_id: str,
    reg: dict,
    grpc_query,
    state,
    hot: _StatementHot,
    _hot_threshold: int,
    cache_rewrites: dict,
    values_cte_entries: dict,
    nf_args: dict | None = None,
    *,
    registration: dict,
) -> None:
    """Materialize a grpc_remote query's result into the engine cache or VALUES CTE, kept for
    ``registration``'s TTL (``landing_ttl``); with a TTL of 0 it is read live for this statement
    alone (REQ-1986).

    Mirrors _mat_gql_remote_table: the raw-SQL surface (/data/sql, pgwire) has no live-fetch
    handler of its own, so without this a grpc_remote table left decide_route at Route.API with
    no source_pools entry, and _execute_plan_in_org's no-native-pool fallback ran the query
    against tenant_db instead of the engine ("no such table"). The same PG-cache-table +
    VALUES-CTE mechanism serves every surface, compiled GraphQL included, through the pipeline's
    API stage.
    """
    from dataclasses import dataclass as _dc

    from provisa.api_source.engine_cache import (
        org_cache_schema,
        cache_location,
        cache_table_name,
        ensure_cache_schema,
        land_api_cache,
        resolved_cache_catalog,
        schedule_drop,
        table_known_live,
    )
    from provisa.api.data.endpoint_helpers import _grpc_cache_type
    from provisa.cache.store import NoopCacheStore
    from provisa.executor.redirect import RedirectConfig
    from provisa.source_adapters.grpc_remote_contract import call_method

    @_dc
    class _GCol:
        name: str
        type: str

    col_names = [c.name for c in grpc_query.columns] if grpc_query.columns else []
    cache_cols = (
        [_GCol(name=c.name, type=_grpc_cache_type(c.type)) for c in grpc_query.columns]
        if grpc_query.columns
        else [_GCol(name=n, type="string") for n in col_names]
    )

    _cache_cat = resolved_cache_catalog(state.federation_engine)
    cache_loc = cache_location(source_id, _cache_cat, org_cache_schema(state))
    cache_tbl = cache_table_name(source_id, tn, nf_args or {})
    redirect_config = RedirectConfig.from_env()
    # REQ-2003, REQ-1986: the one resolver -- a parameterized table keeps its rows only for a TTL
    # of its own.
    ttl = landing_ttl(registration, state)

    async def _fetch() -> list[dict]:
        return await call_method(
            source_id,
            tn,
            {
                "full_method_path": grpc_query.full_method_path,
                "input_message_name": grpc_query.input_message,
                "output_message_name": grpc_query.output_message,
                "pb2": reg["pb2"],
                # REQ-1914: the registration this read took for its model's version, alone.
                "grpc_remote_sources": {source_id: reg},
                "response_cache_store": NoopCacheStore(),  # the PG cache table is the cache, not Redis
                "ttl": ttl,
                "server_streaming": grpc_query.server_streaming,
            },
            nf_args or {},
        )

    def _columns(rows: list[dict]) -> list:
        if grpc_query.columns:
            return cache_cols
        return [_GCol(name=n, type="string") for n in (list(rows[0].keys()) if rows else [])]

    if ttl == 0:
        # REQ-1986: read live for this statement alone; nothing is kept or reused.
        from provisa.api_source.engine_cache import _land_columns

        async def _answer() -> _LiveRead:
            rows = await _fetch()
            return _LiveRead(rows=rows, columns=_land_columns(_columns(rows)))

        await _answer_live(
            tn,
            state,
            cache_loc,
            cache_rewrites,
            values_cte_entries,
            _answer,
            _registered_types(registration),
        )
        return

    with state.federation_engine.isolated_sync() as _c:
        ensure_cache_schema(_c, cache_loc)

    if table_known_live(cache_loc, cache_tbl):
        cache_rewrites[tn] = (cache_loc, cache_tbl)
        return

    rows = await _fetch()
    if not col_names:
        cache_cols = _columns(rows)
        col_names = [c.name for c in cache_cols]

    if rows:
        # A failed landing fails the read: the statement is rewritten to the cache table below,
        # which would otherwise be read unwritten or stale (REQ-1661).
        try:
            await land_api_cache(state.federation_engine, cache_loc, cache_tbl, rows, cache_cols)
        except Exception as cache_exc:
            raise RuntimeError(f"gRPC remote landing failed for {tn!r}: {cache_exc}") from cache_exc
        schedule_drop(state.federation_engine, cache_loc, cache_tbl, ttl, redirect_config)

    if 0 < len(rows) <= _hot_threshold:
        entry = hot.hold(
            tn,
            catalog=cache_loc.catalog,
            schema=cache_loc.schema,
            pk_column=col_names[0] if col_names else "id",
            rows=rows,
            column_names=col_names,
            column_types=_registered_types(registration),
            whole=not nf_args,
        )
        values_cte_entries[tn] = entry
        log.warning("[GRPC REMOTE] VALUES CTE inline for %s (%d rows)", tn, len(rows))
    else:
        cache_rewrites[tn] = (cache_loc, cache_tbl)
        log.warning(
            "[GRPC REMOTE] %d rows → the engine cache %s.%s.%s",
            len(rows),
            cache_loc.catalog,
            cache_loc.schema,
            cache_tbl,
        )


async def _mat_fetch_rows_from_fills(
    ep,
    col_names: list,
    _META_COLS: set,
    state,
    args: dict | None = None,
    *,
    hashes: frozenset[str] | None = None,
) -> list[dict]:
    """The rows this API table's fills hold in the store (``api_source.fill_cache``): every
    argument set's, or only the answer to ``args`` when one is given -- ``[]`` when no fill
    has made its table yet (a miss the caller fills live); ``hashes`` limits them to those
    argument sets. A failed read raises: it is never a cue to fetch from REST instead
    (REQ-1661, amended 2026-09-30)."""
    from provisa.api_source import fill_cache

    table = fill_cache.fill_table(state, ep, getattr(state, "api_sources", {}).get(ep.source_id))
    with state.federation_engine.isolated_sync() as conn:
        raw = fill_cache.read_rows(conn, table, args, hashes=hashes)
    col_set = set(col_names)
    return [
        {k: _normalize_mat_value(v) for k, v in r.items() if k not in _META_COLS and k in col_set}
        for r in raw
    ]


async def _fills_fetched_this_statement(
    ep, col_names: list, _META_COLS: set, state, args: dict | None
) -> list[dict] | None:
    """A TTL-0 read's fills (REQ-1986): only those the statement being planned fetched, never
    another statement's -- None when it fetched none of them; an answer it fetched may be
    empty."""
    from provisa.api_source import fill_cache

    table = fill_cache.fill_table(state, ep, getattr(state, "api_sources", {}).get(ep.source_id))
    fetched = fill_cache.fetched_this_statement(table)
    if args is not None:
        fetched = fetched & {fill_cache.params_hash(args)}
    if not fetched:
        return None
    return await _mat_fetch_rows_from_fills(ep, col_names, _META_COLS, state, args, hashes=fetched)


async def _mat_fetch_rows_from_rest(
    ep,
    col_names: list,
    engine,
    api_source,
    _cache_loc,
    cache_tbl,
    cache_rewrites: dict,
    params: dict | None = None,
    *,
    ttl: int,
) -> list | None:
    """Fetch rows for an API endpoint from REST fallback, under the table's resolved ``ttl``
    (``landing_ttl``; 0 reads no cache).

    Returns rows list, or None if the table is in cache_rewrites (already handled).
    Raises on unrecoverable REST failure.
    """
    from provisa.api_source.router_integration import handle_api_query

    rest_result = await handle_api_query(
        ep, params or {}, engine, source=api_source, ttl=ttl, loc=_cache_loc
    )
    log.warning(
        "[MAT] REST fallback for %s: from_cache=%s rows=%d",
        ep.table_name,
        rest_result.from_cache,
        len(rest_result.rows),
    )
    if rest_result.from_cache:
        cache_rewrites[ep.table_name] = (_cache_loc, cache_tbl)
        return None
    col_set = set(col_names)
    return [
        {k: _normalize_mat_value(v) for k, v in r.items() if k in col_set} for r in rest_result.rows
    ]


def _missing_path_params(ep, args: dict) -> list[str]:
    """The endpoint's path parameters ``args`` gives no value for: without them it cannot be
    called generically."""
    return [
        c.name
        for c in ep.columns
        if c.param_type == "path" and (c.param_name or c.name) not in args
    ]


def _rest_live_read(rows: list, response_cols: list, all_ep_col_names: list) -> _LiveRead:
    """A TTL-0 REST read's rows as the engine reads them (REQ-1986): under the compiler's
    snake_case names, every endpoint column present -- a parameter column NULL -- as
    ``_mat_store_rows`` lands them."""
    from provisa.api_source.engine_cache import _land_columns
    from provisa.compiler.naming import apply_sql_name as _apply_sql_name

    snake_cols = [c.model_copy(update={"name": _apply_sql_name(c.name)}) for c in response_cols]
    name_map = {c.name: _apply_sql_name(c.name) for c in response_cols}
    columns = _land_columns(snake_cols)
    landed = {name for name, _type in columns}
    columns += [(name, "VARCHAR") for name in all_ep_col_names if name not in landed]
    names = [name for name, _type in columns]
    snake_rows = [{name_map.get(k, k): v for k, v in r.items()} for r in rows]
    return _LiveRead(rows=[{n: r.get(n) for n in names} for r in snake_rows], columns=columns)


def _mat_store_rows(
    tn: str,
    rows: list,
    col_names: list,
    _cache_loc,
    cache_tbl: str,
    _hot_threshold: int,
    hot: _StatementHot,
    response_cols: list,
    engine,
    ttl,
    redirect_config,
    cache_rewrites: dict,
    values_cte_entries: dict,
    all_ep_col_names: list | None = None,
    *,
    column_types: Mapping[str, str],
    whole: bool,
) -> None:
    """ALWAYS persist rows to the materialization store (the durable source of truth), then inline a
    small table as a VALUES CTE for this query — the hot cache is a rebuildable projection of the
    store, so an inlined small table survives a restart (re-promoted from the store, not re-fetched)."""
    from provisa.api_source.engine_cache import (
        analyze_cache_table,
        create_and_insert,
        schedule_drop,
    )
    from provisa.compiler.naming import apply_sql_name as _apply_sql_name

    # Column names must match the compiler's snake_case output.
    _name_map = {c.name: _apply_sql_name(c.name) for c in response_cols}
    _snake_cols = [c.model_copy(update={"name": _apply_sql_name(c.name)}) for c in response_cols]
    _snake_rows = [{_name_map.get(k, k): v for k, v in r.items()} for r in rows]
    with engine.isolated_sync() as _c:
        create_and_insert(_c, _cache_loc, cache_tbl, _snake_rows, _snake_cols)
    # REQ-1688: statistics where the table lives, off the query's critical path.
    spawn_background(analyze_cache_table(engine, _cache_loc, cache_tbl))
    schedule_drop(engine, _cache_loc, cache_tbl, ttl, redirect_config)
    log.warning("[MAT] persisted %d rows → store %s", len(rows), cache_tbl)

    if 0 < len(rows) <= _hot_threshold:
        # Small + not hot → promote to the hot cache and inline for THIS query. Include all endpoint
        # columns (response + params) so generated SQL referencing a param column resolves to NULL.
        hot_col_names = all_ep_col_names if all_ep_col_names else col_names
        entry = hot.hold(
            tn,
            catalog=_cache_loc.catalog,
            schema=_cache_loc.schema,
            pk_column=col_names[0] if col_names else "id",
            # _snake_rows, not rows: the CTE reads row[c] for c in column_names, and those
            # names are snake_case. Raw camelCase keys would silently inline NULL.
            rows=_snake_rows,
            column_names=hot_col_names,
            column_types=column_types,
            whole=whole,
        )
        values_cte_entries[tn] = entry
        log.warning("[MAT] + hot VALUES CTE inline for %s (%d rows)", tn, len(rows))
    else:
        cache_rewrites[tn] = (_cache_loc, cache_tbl)


async def _mat_api_ep_table(
    tn: str,
    ep,
    state,
    hot: _StatementHot,
    _hot_threshold: int,
    _META_COLS: set,
    cache_rewrites: dict,
    values_cte_entries: dict,
    nf_args: dict | None = None,
    ctx=None,
    pushed: dict | None = None,
    *,
    registration: dict,
) -> None:
    """Materialize a REST API endpoint-backed table into the engine cache or VALUES CTE, kept for
    ``registration``'s TTL (``landing_ttl``, the endpoint's last); with a TTL of 0 it is read live
    for this statement alone, its fills and cache never read (REQ-1986).

    The cache table is kept under the arguments the statement gives the endpoint (REQ-318): an
    endpoint with a parameter is a function of its arguments, so the answer to one argument set
    is never another's. ``ctx`` is the model the statement compiled against, for the joins that
    feed a parameter from a parent's keys. ``pushed``: the arguments the statement's own
    conditions narrow the call by (a SPARQL table's narrowed query, REQ-2138), part of the call
    and of the name its answer is kept under."""
    from provisa.api_source.engine_cache import (
        cache_table_name,
        ensure_cache_schema,
        table_exists,
        table_known_live,
    )
    from provisa.executor.redirect import RedirectConfig

    source_id = ep.source_id
    api_source = getattr(state, "api_sources", {}).get(source_id)

    # REQ-1730/REQ-1623: the source's API cache, where its fills are too.
    from provisa.api_source.fill_cache import (
        endpoint_args,
        source_cache_location,
    )

    _cache_loc = source_cache_location(state, source_id, api_source)
    args = {**endpoint_args(ep, nf_args), **(pushed or {})}
    # The table is the answer to its arguments (REQ-1986: a join on a parameter is bound to one
    # call per key before this, each call a read of its own): named as the fetch names it, with
    # the endpoint's default parameters under the arguments.
    cache_tbl = cache_table_name(source_id, tn, {**ep.default_params, **args})
    # REQ-1986: the one resolver; a TTL of 0 is set, and keeps nothing.
    ttl = landing_ttl(registration, state, endpoint_ttl=ep.ttl)
    from provisa.compiler.naming import apply_sql_name

    # param_only, not param_type: a query/path param whose name collides with a response field is
    # merged into one column that carries BOTH. Excluding it on param_type would drop its value.
    response_cols = [c for c in ep.columns if not c.param_only]
    col_names = [c.name for c in response_cols]
    all_ep_col_names = [apply_sql_name(c.name) for c in ep.columns]
    redirect_config = RedirectConfig.from_env()
    # An endpoint with a parameter is a function of its arguments: what its fills or a fetch hold
    # is the rows for some arguments, never the table's whole rows, so none of it is held hot.
    whole = not any(c.param_type for c in ep.columns) and not pushed

    if not response_cols:
        log.warning("[MAT] %s has no response columns — skipping", tn)
        return

    if ttl == 0:
        # REQ-1986: read live for this statement alone. Its cache is never read and nothing it
        # answers is kept or reused; of its fills it takes only the ones this statement fetched
        # (hydration's call for these arguments), else it calls the endpoint.
        rows = await _fills_fetched_this_statement(ep, col_names, _META_COLS, state, args)
        if rows is None:
            missing = _missing_path_params(ep, args)
            if missing:
                # REQ-1986: never called without it, and never answered as if it held no row.
                from provisa.core.parameter_binding import ParameterRequired

                raise ParameterRequired(tn, missing)
            live = await _mat_fetch_rows_from_rest(
                ep,
                col_names,
                state.federation_engine,
                api_source,
                _cache_loc,
                cache_tbl,
                cache_rewrites,
                params=args,
                ttl=0,
            )
            assert live is not None  # a TTL-0 call never answers from a cache
            rows = live
        read = _rest_live_read(rows, response_cols, all_ep_col_names)

        async def _answer() -> _LiveRead:
            return read

        await _answer_live(
            tn,
            state,
            _cache_loc,
            cache_rewrites,
            values_cte_entries,
            _answer,
            _registered_types(registration),
        )
        return

    # Priority 2: the engine cache hit
    if table_known_live(_cache_loc, cache_tbl):
        log.warning(
            "[MAT] the engine cache hit for %s → %s.%s.%s",
            tn,
            _cache_loc.catalog,
            _cache_loc.schema,
            cache_tbl,
        )
        cache_rewrites[tn] = (_cache_loc, cache_tbl)
        if whole and hot.holds(tn):
            spawn_background(
                _promote_joined_from_fills(
                    state,
                    ep,
                    tn,
                    hot,
                    col_names,
                    _META_COLS,
                    _cache_loc,
                    _hot_threshold,
                    _registered_types(registration),
                )
            )
        return

    with state.federation_engine.isolated_sync() as _c:
        ensure_cache_schema(_c, _cache_loc)
    _cache_hit = await table_exists(state.federation_engine, _cache_loc, cache_tbl, ttl=ttl)
    if _cache_hit:
        log.warning(
            "[MAT] the engine cache hit for %s → %s.%s.%s",
            tn,
            _cache_loc.catalog,
            _cache_loc.schema,
            cache_tbl,
        )
        cache_rewrites[tn] = (_cache_loc, cache_tbl)
        if whole and hot.holds(tn):
            spawn_background(
                _promote_joined_from_fills(
                    state,
                    ep,
                    tn,
                    hot,
                    col_names,
                    _META_COLS,
                    _cache_loc,
                    _hot_threshold,
                    _registered_types(registration),
                )
            )
        return

    # Priority 3: cache miss — the fills in the store, then REST
    rows = await _mat_fetch_rows_from_fills(ep, col_names, _META_COLS, state, args)
    # REQ-2100: a fill fresh within the TTL that holds no row is the remote's answer of none (a
    # key its batch answered nothing for), never a cue to call again.
    answered = bool(rows) or _fill_is_fresh(state, ep, api_source, args)
    fetched = not answered  # the rows are a live fetch's, not the fills'

    if not answered:
        missing = _missing_path_params(ep, args)
        if missing:
            # REQ-1986: never called without it, and never answered as if it held no row.
            from provisa.core.parameter_binding import ParameterRequired

            raise ParameterRequired(tn, missing)
        # REQ-1661 (amended 2026-09-30): a failed live fetch fails the query -- it is never
        # logged and skipped, which left the engine answering from whatever cache it held.
        rows = await _mat_fetch_rows_from_rest(
            ep,
            col_names,
            state.federation_engine,
            api_source,
            _cache_loc,
            cache_tbl,
            cache_rewrites,
            # No argument when the table is all its parent-keyed fills: its name carries none.
            params=args,
            ttl=ttl,
        )
        if rows is None:
            return  # already written to cache_rewrites by _mat_fetch_rows_from_rest

    # A cut answer (the call stopped at max_pages with more to read, warned earlier in this
    # statement) is never cached as complete: its rows go to a table of this statement's own,
    # which no later request looks up, and never to the hot tier.
    cut = _cut_in_statement(ep.table_name)
    if cut:
        cache_tbl = cache_table_name(source_id, tn, {"__cut__": secrets.token_hex(8)})
    _mat_store_rows(
        tn,
        rows,
        col_names,
        _cache_loc,
        cache_tbl,
        _hot_threshold,
        hot,
        response_cols,
        state.federation_engine,
        ttl,
        redirect_config,
        cache_rewrites,
        values_cte_entries,
        all_ep_col_names=all_ep_col_names,
        column_types=_registered_types(registration),
        # A cut answer (REQ-1350) is the rows this statement asked for, never the table's.
        whole=whole and not cut,
    )
    if fetched and ep.promotions and _cache_loc.backend != "iceberg":
        # REQ-119: JSON fields promoted to generated columns of the (PG-backed) cache table a
        # live fetch was stored in, as the fetch itself did when it wrote the table. The table
        # holds its columns under their SQL names. Iceberg has no generated columns.
        from provisa.api_source.router_integration import _apply_cache_promotions

        promoted = ep.model_copy(
            update={
                "promotions": [
                    p.model_copy(update={"jsonb_column": apply_sql_name(p.jsonb_column)})
                    for p in ep.promotions
                ]
            }
        )
        await _apply_cache_promotions(_cache_loc, cache_tbl, promoted)


def _cut_in_statement(table_name: str) -> bool:
    """Whether this statement already warned that ``table_name``'s answer was cut."""
    from provisa.core.statement_warnings import raised

    return any(w.code == "api.answer_cut" and w.params.get("table") == table_name for w in raised())


def would_materialize_optimize(
    exec_tree: exp.Expr, state, *, table_ids: Iterable[int], kept: bool = False
) -> bool:
    """REQ-1877 routing addendum: cheap, no-I/O predictor of whether
    `_materialize_api_to_engine_cache(exec_tree, state, ...)` would do ANYTHING for this call —
    i.e. whether its LIVE/time-varying branches (hot-table inline, TTL-cached API-endpoint fetch,
    graphql_remote/grpc_remote remote fetch) are reachable at all.

    Mirrors that function's own control flow table name-by-name, using the exact same lookups
    (`find_api_table_names`, `_statement_endpoints`, `_lookup_gql_remote_table`,
    `_lookup_grpc_remote_table`) — all in-memory dict lookups, never I/O. An OpenAPI table is an
    API endpoint (`_statement_endpoints`), like every other. Returns True the moment any table COULD
    reach a live branch; a caller must treat True as "cannot prove this call is a no-op" and take
    the full, uncached path.

    IMPORTANT: `find_api_table_names` returns every table name in the query's FROM/JOIN clauses,
    not only API-backed ones — an ordinary multi-table SQL query is NOT "no candidates" just
    because it has tables; it only returns False here once every one of those tables is checked
    and none is hot or registered as an API/graphql_remote/grpc_remote table (a
    row_materialize table is skipped). A table registered as a (non-hot) API endpoint is ALWAYS
    live here: its TTL cache can go stale between calls -- unless it is answered from its replica
    (``api_answered_from_replica``, REQ-2089), which is not an endpoint of the statement's.

    ``kept``: ``exec_tree`` is a kept statement, never changed (REQ-913, ``_kept_lowering``): the
    tables it names are read once for it (``nf_extractor.kept_table_names``). The tables the state
    registers are looked up by id (:func:`_table_index`), never scanned per call (REQ-2403).
    """
    return _materialize_reach(exec_tree, state, table_ids=table_ids, kept=kept) is not None


def inlines_hot_rows_only(
    exec_tree: exp.Expr, state, *, table_ids: Iterable[int], kept: bool = False
) -> bool:
    """Whether the only thing :func:`_materialize_api_to_engine_cache` does for ``exec_tree`` is
    put rows held hot in for the tables they are of: every table it reads that the stage acts on
    at all is held hot, and none is an API endpoint, a remote or a pipeline table. What it does is
    then a function of the statement, the registry and the hot tier's rows, which move its
    generation (``HotTableManager.generation``) whenever they change, so a route decided under one
    generation holds while it does."""
    return _materialize_reach(exec_tree, state, table_ids=table_ids, kept=kept) == "hot"


def _materialize_reach(
    exec_tree: exp.Expr, state, *, table_ids: Iterable[int], kept: bool
) -> str | None:
    """What the API stage reaches for ``exec_tree`` (:func:`would_materialize_optimize`): None,
    nothing; ``"hot"``, rows held hot alone; ``"live"``, a table read live, fetched or landed."""
    from provisa.compiler.nf_extractor import find_api_table_names, kept_table_names, read_base

    # A read named for itself (nf_extractor.bind_parameters) is its table's.
    named = kept_table_names(exec_tree) if kept else find_api_table_names(exec_tree)
    table_names = [read_base(tn) for tn in named]
    if not table_names:
        return None
    table_ids = tuple(table_ids)
    answers = answers_in_force(state)
    hot_manager = getattr(state, "hot_manager", None)
    if answers is not None and not answers.fills:
        # REQ-2403: no source of this model has rows Provisa fetches itself: only rows held hot
        # can stand in for a read's.
        if hot_manager is None or not hot_manager.entries_for(table_ids):
            return None
    hot = {
        name
        for entry in _StatementHot(hot_manager, state, table_ids).entries.values()
        for name in (entry.table_name, _sql_name(entry.table_name))
    }
    # One table at a time: two of them may have one name (statement_reads).
    endpoints = {name for i in table_ids for name in _statement_endpoints(state, (i,))}
    row_materialize_table_names = _table_index(state).row_materialize
    pipelines = _pipeline_tables(state, table_ids)
    reach = None
    for tn in table_names:
        if tn in row_materialize_table_names:
            continue
        if _sql_name(tn) in pipelines:  # REQ-1980: run on every read, kept for its TTL
            return "live"
        if tn in hot:
            # Its held rows are put in, ahead of its endpoint (_ApiStage.endpoint).
            reach = "hot"
            continue
        if tn in endpoints:
            return "live"
        gql_reg, _gql_tbl = _lookup_gql_remote_table(state, tn)
        if gql_reg is not None:
            return "live"
        _grpc_source_id, grpc_reg, _grpc_query = _lookup_grpc_remote_table(state, tn)
        if grpc_reg is not None:
            return "live"
    return reach


def _fill_is_fresh(state, ep, api_source, args: dict) -> bool:
    """Whether this process holds ``ep``'s fill of ``args`` within its TTL (fill_cache)."""
    from provisa.api_source import fill_cache

    return fill_cache.is_mem_fresh(fill_cache.fill_table(state, ep, api_source), args)


def _key_fetch_of(state, ep, args: dict) -> dict | None:
    """The key fetch (REQ-2100, openapi_endpoint.table_key_fetches) a read of OpenAPI table
    ``ep`` given ``args`` alone is one key of: the read gives exactly the fetch's input. None for
    a read with other arguments, and for a table of no OpenAPI source or with no such fetch."""
    from provisa.api_source.openapi_endpoint import held_key_fetches

    if len(args) != 1 or ep.source_id not in state.openapi_specs:
        return None
    [given] = args
    fetches = held_key_fetches(state, ep.source_id, ep.table_name).values()
    return next((f for f in fetches if f["input"] == given), None)


async def _fill_bound_reads_by_keys(state, reads: list[tuple[Any, dict, dict]]) -> None:
    """REQ-2100: an OpenAPI table the statement reads once per key of a join (``reads``, each its
    endpoint, its registered table and its arguments: nf_extractor.bind_parameters), each read giving only the parameter its key fetch takes, is
    fetched a batch of keys a call -- at most one page, or the parameter's maxItems -- and each
    key's answer kept as that read's own fill (fill_cache.fill_by_keys), so each read is then
    answered from its fill without a call of its own."""
    from provisa.api_source import fill_cache

    grouped: dict[int, tuple[Any, dict, list]] = {}
    registrations: dict[int, dict] = {}
    for ep, registration, given in reads:
        table = registration["id"]
        registrations[table] = registration
        args = fill_cache.endpoint_args(ep, given)
        fetch = _key_fetch_of(state, ep, args)
        if fetch is None:
            continue
        held = grouped.setdefault(table, (ep, fetch, []))
        if held[1] is not fetch:
            continue  # another parameter of the table: its reads are made one by one
        held[2].append(args[fetch["input"]])
    for table, (ep, fetch, values) in grouped.items():
        if len(values) < 2:
            continue  # one key is one call either way
        ttl = landing_ttl(registrations[table], state, endpoint_ttl=ep.ttl)
        await fill_cache.fill_by_keys(
            state, ep, state.api_sources.get(ep.source_id), fetch, values, ttl
        )


async def _materialize_api_to_engine_cache(
    exec_tree: exp.Expr,
    state,
    gql_remote_extra_selections: dict | None = None,
    nf_args: dict | None = None,
    *,
    table_ids: Iterable[int],
    ctx=None,
    read_args: dict | None = None,
    role_id: str | None = None,
) -> tuple[dict, dict, dict[str, str]]:
    """Materialize API-backed tables into the engine cache (VARCHAR columns) before the engine SQL runs.
    ``exec_tree``, the statement, is read and never changed (REQ-913).

    Avoids INVALID_CAST_ARGUMENT: the engine's PG connector exposes JSONB as json type;
    cache tables store all columns as VARCHAR/scalar types instead.

    Reads the fills the API stage keeps in the store (a compiled GraphQL read fills them first,
    ``hydration._hydrate_api_tables_before_engine``), and fetches over REST on a miss.
    Returns (cache_rewrites, values_cte_entries, dropped_tables):
      cache_rewrites: {table key: (CacheLocation, cache_tbl)}
      values_cte_entries: {table key: rows} — inlined as VALUES CTEs
    Each is keyed by the table's key in the statement (``cte_utils.read_tables``): its name, or
    its full name where the statement reads another table of that name (REQ-232).

    ``table_ids`` are the registered tables the statement reads, as the pipeline resolved them:
    the hot rows substituted are theirs, and rows fetched here are held under them. A view read
    through its expansion is among them (``view_read.expanded_views``), though the statement no
    longer names it: a relationship whose source it is feeds the code table it joins (REQ-2099).

    ``role_id``: the role the statement is governed for, as which a relationship that feeds a
    code table's parameters reads its source (REQ-2099).

    ``read_args``: each call the statement names for itself (nf_extractor.bind_parameters -- one
    table read under several sets of arguments), as (the table it reads, its arguments).
    Such a read is answered under its own arguments and put in for itself alone.
      dropped_tables: {table key: reason} whose UNION branches should be dropped -- a
        table the query cannot address because it gives none of the table's required filter /
        path parameters. A table with no UNION to drop from survives the branch-drop, and
        ``nf_extractor.apply_dropped_tables`` raises the reason for it. A remote that fails is
        never dropped: its error fails the query (REQ-1661, amended 2026-09-30).
    """
    cache_rewrites: dict = {}
    values_cte_entries: dict = {}
    dropped_tables: dict[str, str] = {}
    table_ids = tuple(table_ids)
    from provisa.core.read_live import live

    # REQ-2471: a read live answers from no rows held hot, and holds none it fetches.
    hot_mgr = None if live() else getattr(state, "hot_manager", None)
    reads = [r for r in statement_reads(state, exec_tree, table_ids, read_args) if r.row]
    if not reads:
        return cache_rewrites, values_cte_entries, dropped_tables
    stage = _ApiStage(
        state=state,
        tree=exec_tree,
        table_ids=table_ids,
        ctx=ctx,
        role_id=role_id,
        hot=_StatementHot(hot_mgr, state, table_ids),
        hot_threshold=hot_mgr.auto_threshold if hot_mgr is not None else 500,
        attached=_unlanded_code_tables(state, table_ids, exec_tree),
        extra_selections=gql_remote_extra_selections or {},
        dropped=dropped_tables,
    )
    # REQ-2100: a table read one call per key of a join is fetched a batch of keys a call first.
    given = {r.key: (read_args or {}).get(r.name, (r.name, nf_args))[1] for r in reads}
    bound = [(r, stage.endpoint(r)) for r in reads if r.name in (read_args or {})]
    await _fill_bound_reads_by_keys(
        state, [(ep, r.row, given[r.key]) for r, ep in bound if ep is not None and r.row]
    )
    for read in reads:
        landed: dict = {}
        inline: dict = {}
        await stage.materialize(read, given[read.key], landed, inline)
        _put_in_for(read, landed, inline, cache_rewrites, values_cte_entries)
    return cache_rewrites, values_cte_entries, dropped_tables


def promote_on_read(state, tree: exp.Expr, table_ids: Iterable[int], *, by_engine: bool) -> None:
    """REQ-236: the statement ``tree``, as it was routed, reads tables of ``table_ids``. When the
    engine runs it (``by_engine``), each small candidate for the hot tier it reads is loaded whole
    into it for the next one, in the background. One sent straight to its source promotes only the
    tables declared ``hot: true``. A write promotes nothing: rows read beside it may be those
    before it. Nor does a read not made of the source in place (the operator's floor, REQ-030, or
    an engine that reaches the source only by replicating it): the tier loads from the source."""
    from provisa.compiler.write_admission import the_write
    from provisa.federation.strategy import engine_attaches

    manager = getattr(state, "hot_manager", None)
    if manager is None:
        return
    promotable = manager.promotable_of(table_ids, by_engine=by_engine)
    if not promotable:
        return
    engine = state.federation_engine
    index = _table_index(state)
    wanted = [
        i
        for i in promotable
        if i not in state.replica_routes.floored
        and not index.row(i).get("row_materialize")
        and engine_attaches(engine, state.source_types[index.row(i)["source_id"]])
    ]
    if not wanted or the_write(tree) is not None:  # pyright: ignore[reportArgumentType]  # sqlglot stub types Expr apart from Expression
        return
    unlanded = _unlanded_code_tables(state, wanted, tree)  # REQ-2100: its rows are its arguments'
    # A table a materialized view or rows put in stand for is not read.
    read = {r.row["id"] for r in statement_reads(state, tree, wanted) if r.row is not None}
    for table_id in wanted:
        if table_id in unlanded or table_id not in read:
            continue
        spawn_background(manager.promote_on_read(engine, table_id), name="hot-table-promote")


@dataclass(frozen=True)
class _ApiStage:
    """The API stage of one statement (:func:`_materialize_api_to_engine_cache`): what every table
    it reads is answered under."""

    state: Any
    tree: exp.Expr  # read, never changed (REQ-913)
    table_ids: tuple[int, ...]
    ctx: Any
    role_id: str | None
    hot: _StatementHot
    hot_threshold: int
    attached: dict[int, dict]
    extra_selections: dict
    dropped: dict[str, str]

    def endpoint(self, read: _TableRead) -> Any:
        """The endpoint ``read``'s table is fetched from, or None: it has none, or its rows are
        answered another way."""
        row = read.row
        assert row is not None
        # REQ-1865: a row_materialize=True table's residency is governed EXCLUSIVELY by the
        # row-level cache (ensure_rows_resident, invoked later once routing/pk_bounds resolve) --
        # never by this whole-table API-cache materialize, which has no keyed/filtered fetch
        # concept at all and would otherwise fetch every row via REST on every cache miss
        # regardless of how narrow the query's own predicate is. Confirmed live: a single-key
        # point lookup against a row_materialize-enabled neo4j table (itself registered as an
        # ApiEndpoint, REQ-1668) paid the full-table REST fetch cost here, entirely bypassing the
        # row cache -- this runs earlier in the pipeline (_optimize_and_route, before routing)
        # than ensure_resident/ensure_rows_resident ever get a chance to engage.
        if row.get("row_materialize") or row["id"] in self.hot.entries:
            return None
        if _pipeline_tables(self.state, (row["id"],)):
            return None
        return _statement_endpoints(self.state, (row["id"],)).get(row["table_name"])

    def feed(self, table: dict, nf_args: dict | None) -> _Feed | None:
        return _feed_of(self.state, self.ctx, table, self.table_ids, nf_args)

    def lacks(
        self, read: _TableRead, endpoint: Any, nf_args: dict | None, feed: _Feed | None
    ) -> bool:
        """REQ-1986: whether ``read`` gives a required parameter of its table no value. It is then
        refused before anything is sent to its source -- every source kind, one rule -- or its
        UNION branch is dropped (:func:`_refuse_or_drop`)."""
        row = read.row
        assert row is not None
        params_of = _parameter_tables(self.state, (row["id"],))
        missing = _missing_parameters(
            params_of, row["table_name"], endpoint, nf_args, self.ctx, feed
        )
        if missing:
            _refuse_or_drop(self.tree, read, missing, self.dropped)
        return bool(missing)

    async def materialize(
        self, read: _TableRead, nf_args: dict | None, landed: dict, inline: dict
    ) -> None:
        """Answer ``read``'s table, under its arguments ``nf_args``, into ``landed`` or
        ``inline``, where this stage answers it at all."""
        table = read.row
        assert table is not None
        if table["id"] in self.attached:
            await self._attached(read, table, nf_args, landed, inline)
            return
        if _pipeline_tables(self.state, (table["id"],)):
            await self._pipeline(read, table, nf_args, landed, inline)
            return
        endpoint = _statement_endpoints(self.state, (table["id"],)).get(table["table_name"])
        if self.lacks(read, endpoint, nf_args, None) or table.get("row_materialize"):
            return
        # Hot cache: inline rows as VALUES CTE — avoids cross-catalog JOIN entirely
        entry = self.hot.entries.get(table["id"])
        if entry is not None:
            inline[read.name] = entry
            log.warning("[MAT] hot VALUES CTE for %s (%d rows inline)", read.key, len(entry.rows))
            return
        if endpoint is None:
            await self._remote(read, table, nf_args, landed, inline)
            return
        await self._endpoint_rows(read, table, endpoint, nf_args, landed, inline)

    async def _attached(
        self, read: _TableRead, table: dict, nf_args: dict | None, landed: dict, inline: dict
    ) -> None:
        # REQ-2099: a code table the statement joins to a table whose relationship feeds its
        # parameters is given them by the join -- called once per argument set and landed -- even
        # where the engine would attach it (REQ-2267): an attached read takes its arguments only
        # from the statement's own conditions, which a fed join does not hold.
        feed = self.feed(table, nf_args)
        if feed is not None:
            if not self.lacks(read, None, nf_args, feed):
                await self._fed(read, table, feed, nf_args, landed, inline)
            return
        # REQ-2100: read from its code, DIRECT or by the engine attaching its host: its
        # parameters' conditions are left in the statement, whose arguments they are.
        self.lacks(read, None, {**(nf_args or {}), **_given_in_statement(self.tree, table)}, None)

    async def _fed(
        self,
        read: _TableRead,
        table: dict,
        feed: _Feed,
        nf_args: dict | None,
        landed: dict,
        inline: dict,
    ) -> None:
        assert self.role_id is not None
        await _mat_fed_table(
            read.name, table, feed, self.role_id, self.state, landed, inline, nf_args
        )

    async def _pipeline(
        self, read: _TableRead, table: dict, nf_args: dict | None, landed: dict, inline: dict
    ) -> None:
        from provisa.codesource.table import is_code_table
        from provisa.qdrant.table import is_search

        # REQ-2099: a code table or a Qdrant search the statement joins to a table whose
        # relationship feeds its parameters is given them by the join.
        types = self.state.source_types
        feeds = is_code_table(table, types) or is_search(table, types)
        feed = self.feed(table, nf_args) if feeds else None
        endpoint = _statement_endpoints(self.state, (table["id"],)).get(table["table_name"])
        if self.lacks(read, endpoint, nf_args, feed) or table.get("row_materialize"):
            return
        # REQ-1980: a MongoDB pipeline table is run by the native reader on every engine; no
        # engine connector runs a pipeline.
        if feed is not None:
            await self._fed(read, table, feed, nf_args, landed, inline)
            return
        # REQ-2100 (amended 2026-10-23): a code table's rows are landed, its arguments a
        # pre-filter, and the engine runs the statement over them.
        await _mat_pipeline_table(
            read.name,
            table,
            self.state,
            landed,
            inline,
            nf_args,
            self.tree,  # REQ-913: the statement's tree (connector_contract.Read.statement)
        )

    async def _remote(
        self, read: _TableRead, table: dict, nf_args: dict | None, landed: dict, inline: dict
    ) -> None:
        """A remote GraphQL or gRPC table's rows; nothing for a table the engine reads. A remote
        that fails fails the whole query (REQ-1661, amended 2026-09-30): its UNION branch is never
        dropped to return the rest as complete."""
        from provisa.compiler.naming import apply_sql_name as _apply_sql_name

        name, source_id = table["table_name"], table["source_id"]
        gql_reg, gql_tbl = _called_gql_remote_table(self.state, name, source_id)
        if gql_reg is not None and gql_tbl is not None:
            assert isinstance(gql_tbl, dict)
            # The arguments carry the REMOTE name (e.g. ``name``, ``breedName``); the
            # extracted nf_args are keyed by the GraphQL schema arg, which Provisa prefixes
            # with ``_`` when it collides with a scalar field and stores in sql convention
            # (``breedName`` → ``_breed_name``). Match through the naming authority: both
            # sides reduce to the same sql name once the disambiguation ``_`` is dropped.
            # A required one left without a value was refused above (REQ-1986).
            _nf_canon = {_apply_sql_name(k.lstrip("_")): v for k, v in (nf_args or {}).items()}
            # Every nf_arg the query pushed down for this table must distinguish the
            # materialized cache entry — an argument resolves to its REMOTE name (so it is
            # also forwarded to the remote fetch); any other filter still keyed here under
            # its canonical name so two queries that differ only by that filter never
            # collide on the same cache_table_name (REQ-848/REQ-941).
            resolved = dict(_nf_canon)
            for a in remote_arguments(gql_tbl):
                canon = _apply_sql_name(a["name"].lstrip("_"))
                if canon in _nf_canon:
                    resolved[a["name"]] = resolved.pop(canon)
            await _mat_gql_remote_table(
                read.name,
                gql_reg,
                gql_tbl,
                self.state,
                await self._held(table, whole=not resolved),
                self.hot_threshold,
                landed,
                inline,
                extra_selections=self.extra_selections.get(read.name),
                variables=resolved or None,
                registration=table,
            )
            return
        grpc_reg, grpc_query = _called_grpc_remote_table(self.state, name, source_id)
        if grpc_reg is not None and grpc_query is not None:
            await _mat_grpc_remote_table(
                read.name,
                source_id,
                grpc_reg,
                grpc_query,
                self.state,
                await self._held(table, whole=not nf_args),
                self.hot_threshold,
                landed,
                inline,
                nf_args=nf_args,
                registration=table,
            )

    async def _held(self, table: dict, *, whole: bool) -> _StatementHot:
        """The hot tier for rows fetched for ``table`` after this: held under its own id, whatever
        other table of its name the statement reads. Not held unless ``whole``: rows fetched under
        arguments are not the table's."""
        manager = self.hot.manager
        reading = await manager.reading(table["id"]) if manager is not None and whole else None
        return _StatementHot(manager, self.state, (table["id"],), reading)

    async def _endpoint_rows(
        self,
        read: _TableRead,
        table: dict,
        endpoint: Any,
        nf_args: dict | None,
        landed: dict,
        inline: dict,
    ) -> None:
        from provisa.quickbooks import pushdown as quickbooks_pushdown
        from provisa.sparql import pushdown as sparql_pushdown

        await _mat_api_ep_table(
            read.name,
            endpoint,
            self.state,
            await self._held(table, whole=not any(c.param_type for c in endpoint.columns)),
            self.hot_threshold,
            {"_params_hash", "_cached_at"},
            landed,
            inline,
            nf_args=nf_args,
            ctx=self.ctx,
            pushed=(
                sparql_pushdown.pushed_arguments(endpoint, self.tree, read.name)
                or quickbooks_pushdown.pushed_arguments(endpoint, self.tree, read.name)  # REQ-2197
            ),
            registration=table,
        )
        if not landed and not inline:
            log.warning("[MAT] %s could not be materialized — dropping union branch", read.key)
            self.dropped[read.key] = "could not be materialized"
