# Copyright (c) 2026 Kenneth Stott
# Canary: d50b6b33-25ce-413b-aafa-4da7dea9e634
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""Inline expansion of non-materialized views at query time.

Replaces table references to view tables with their defining SQL as subqueries.
"""

# Requirements: REQ-133, REQ-134, REQ-135, REQ-136

from __future__ import annotations

import functools
import secrets
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import traverse_scope

from provisa.compiler.definitions import NotAvailableHere
from provisa.compiler.name_binding import NameNotBound
from provisa.compiler.naming import physical_relation_name, source_to_catalog
from provisa.compiler.ontology_classes import IN_CLASS
from provisa.compiler.sql_rewrite import RULE_FREE
from provisa.core.domain_policy import trusted_mark
from provisa.core.json_refusal import JsonColumnDrift
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.security.rights import ONTOLOGY_DOMAIN_ID

#: The alias prefix a view's SQL is marked with where the statement governance validates is
#: expanded (:func:`expanded_statement` with ``mark``): ``(SELECT * FROM (<view SQL>) AS
#: "<prefix><view>") <alias>``. The relationship guard reads a marked derived table as the view
#: it expands -- a registered table whose own relationships relate it -- and only one carrying
#: this process's prefix, which no statement a caller writes can name (REQ-603).
VIEW_MARK = f"__view_{secrets.token_hex(8)}__"


#: REQ-2515: on a table reference Provisa wrote: it names the table's columns as the model registers
#: them, and as a view's SQL gives them.
BY_REGISTERED_NAME = trusted_mark("provisa_by_registered_name")
BY_STORED_NAME = trusted_mark("provisa_by_stored_name")


def marked_view(alias: str) -> str | None:
    """The view a derived table aliased ``alias`` expands, when the alias is a view mark."""
    return alias[len(VIEW_MARK) :] if alias.startswith(VIEW_MARK) else None


def expanded_view(derived: exp.Subquery) -> str:
    """The view ``derived`` -- a derived table expanded with ``mark`` -- was put in place of."""
    view = marked_view(derived.this.args["from_"].this.alias_or_name)
    assert view is not None  # _Expansion._finish
    return view


def without_marks(text: str) -> str:
    """``text`` with every view mark taken out: a marked alias ``"<mark>v"`` reads ``"v"``. The
    mark is this process's secret (REQ-039): no text that leaves the server carries it."""
    return text.replace(VIEW_MARK, "")


@contextmanager
def marks_withheld() -> Iterator[None]:
    """Run a step over a marked statement so an error it raises carries no view mark: each
    string argument of the error, and of every error it was raised from, is read
    :func:`without_marks`, and the same error is raised on (REQ-039)."""
    try:
        yield
    except Exception as exc:
        seen: set[int] = set()
        err: BaseException | None = exc
        while err is not None and id(err) not in seen:
            seen.add(id(err))
            err.args = tuple(without_marks(a) if isinstance(a, str) else a for a in err.args)
            err = err.__cause__ or err.__context__
        raise


#: The catalog every view in the view map is read under: a view is a table of the derived source
#: (``api.app_rebuild`` maps the registered tables whose source is it; a Class table is one too,
#: ``compiler.ontology_classes``), so a statement's reference to it is lowered to
#: ``"<this>"."<schema>"."<table>"``.
VIEW_CATALOG = source_to_catalog(DERIVED_SOURCE_ID)

#: A view's other qualified names, each to its key, from the reader's table map
#: (``mv.view_read.view_names``); a catalog-physical name (``catalog.schema.table``) another table
#: holds maps to None -- that table's name, never a view's.
ViewNames = Mapping[str, "str | None"]


def view_key(schema: str, table: str) -> str:
    """A view's key in the view map: ``<schema>.<table>``, the schema and table name it is
    registered under -- the names a statement's reference to it is lowered to (``"<catalog>".
    "<schema>"."<table>"``, under :data:`VIEW_CATALOG`). A reference is the view only under that
    schema and catalog (:func:`_catalog_reads`), or unqualified where no other view shares its
    name (:func:`_unqualified_views`)."""
    return f"{schema}.{table}"


def _catalog_reads(
    catalog: str,
    schema: str,
    table: str,
    view: str,
    names: ViewNames | None,
    view_catalog: str = VIEW_CATALOG,
) -> bool:
    """Whether ``"<catalog>"."<schema>"."<table>"`` may name the view keyed ``view`` (its
    ``schema.table`` already the view's, or a name ``names`` gives it), as governance reads a
    catalog-qualified reference (``naming.table_id_of``): by its catalog-physical name first. A
    name ``names`` gives a table is that table. Else the view's own catalog (:data:`VIEW_CATALOG`)
    names it; and, read against the reader's names (``names`` given), so does a catalog no table
    of the reader is under by that name -- a client qualifying with the database it connected
    to, which governance reads by schema and name. Without the reader's names (a statement already
    lowered, every catalog in it a real one) no other catalog names a view.

    ``view_catalog``: the catalog the reader's org lowers its views under (``mv.view_read.
    lowered_view_catalog``) -- :data:`VIEW_CATALOG` in the default org, prefixed in any other
    (REQ-1266, REQ-1529). A lowered statement names its views there, and only there."""
    qualified = physical_relation_name(catalog, schema, table)
    if names is not None and qualified in names:
        return names[qualified] == view
    return catalog == view_catalog or names is not None


def view_table(key: str) -> str:
    """The table name of the view keyed ``key`` (:func:`view_key`)."""
    return key.rsplit(".", 1)[-1]


def _unqualified_views(keys: Iterable[str]) -> dict[str, str]:
    """For each name an unqualified reference may give a view, that view's key: the one view of
    the name -- two views of one name leave it ambiguous, as the statement's own qualification
    leaves it (``sql_rewrite.normalize_table_refs``). Never an ontology Class: a table grounded in
    a Class is named for it, and the name alone is the table's (REQ-2163)."""
    found: dict[str, list[str]] = {}
    for key in keys:
        schema, _, name = key.rpartition(".")
        if schema != ONTOLOGY_DOMAIN_ID:
            found.setdefault(name.lower(), []).append(key)
    return {name: named[0] for name, named in found.items() if len(named) == 1}


def _unquoted_names(keys: Iterable[str], names: ViewNames | None) -> dict[str, str]:
    """Each qualified name of a view in lower case, to its key: what an unquoted reference names
    -- read without regard to case, as a statement's own qualification reads a registered table's
    name (``sql_rewrite.normalize_table_refs``). A name two views share in lower case is
    neither's."""
    found: dict[str, set[str]] = {}
    for key in keys:
        found.setdefault(key.lower(), set()).add(key)
    for name, key in (names or {}).items():
        if key is not None:
            found.setdefault(name.lower(), set()).add(key)
    return {name: next(iter(named)) for name, named in found.items() if len(named) == 1}


def unqualified_keys(keys: Iterable[str]) -> frozenset[str]:
    """The keys of the views an unqualified reference names (:func:`_unqualified_views`)."""
    return frozenset(_unqualified_views(keys).values())


def view_of(
    tbl: exp.Table,
    keys: Collection[str],
    names: ViewNames | None = None,
    *,
    view_catalog: str = VIEW_CATALOG,
) -> str | None:
    """The key, among ``keys``, of the view the table reference ``tbl`` names, as
    :func:`expanded_statement` reads it; ``names``, the reader's (:data:`ViewNames`);
    ``view_catalog``, the catalog its org lowers views under (:func:`_catalog_reads`)."""
    return _view_named(
        tbl, keys, _unqualified_views(keys), names, _unquoted_names(keys, names), view_catalog
    )


class ViewClauseNotSupported(NotAvailableHere):
    """A view referenced with a clause that applies only to a stored relation (TABLESAMPLE, time
    travel, WITH ORDINALITY, ...): refused naming the clause, never expanded without it."""

    def __init__(self, view: str, clause: str) -> None:
        self.view = view
        self.clause = clause
        if clause == "sample":
            # As PostgreSQL refuses it on a view.
            message = f"TABLESAMPLE clause can only be applied to tables, not view {view!r}"
        else:
            message = f"{_CLAUSE_NAMES.get(clause, clause)} cannot be applied to view {view!r}"
        super().__init__(message)


#: What a table reference may carry besides its name: its alias and (in a parenthesised join
#: group) its joins, both carried onto the view's derived table; ONLY, a no-op on a view, which
#: has no inheritance children (PostgreSQL reads it so).
_CARRIED_TABLE_ARGS = frozenset({"this", "db", "catalog", "alias", "joins", "only"})
_CLAUSE_NAMES = {
    "version": "time travel (FOR ... AS OF)",
    "system_time": "time travel (FOR SYSTEM_TIME)",
    "ordinality": "WITH ORDINALITY",
    "rows_from": "ROWS FROM",
    "pivots": "PIVOT",
    "laterals": "LATERAL VIEW",
    "partition": "PARTITION",
    "changes": "CHANGES",
    "when": "WHEN",
    "hints": "a table hint",
    "indexed": "INDEXED BY",
    "format": "FORMAT",
    "pattern": "PATTERN",
}


def _folded(ident: exp.Expr) -> str:  # pyright: ignore[reportPrivateImportUsage]
    """The name ``ident`` is, as PostgreSQL folds it: quoted exactly, unquoted in lower case."""
    if isinstance(ident, exp.Identifier):
        return ident.this if ident.quoted else ident.this.lower()
    return ident.name.lower()


def _cte_of(node: exp.Expr) -> exp.CTE:  # pyright: ignore[reportPrivateImportUsage]
    """The CTE a CTE scope's expression is the body of (a recursive CTE's branch among them)."""
    cte = node.find_ancestor(exp.CTE)
    if cte is None:
        raise RuntimeError(f"a CTE scope outside a CTE: {node.sql(dialect='postgres')}")
    return cte


def _cte_reads(tree: exp.Expr) -> frozenset[int]:  # pyright: ignore[reportPrivateImportUsage]
    """The ids of the table references in ``tree`` that read a CTE, which PostgreSQL reads before
    any relation of that name: an unqualified name among the CTEs its scope sees -- a WITH it sits
    within, among a WITH's own CTEs only those before the one it is in unless the WITH is
    RECURSIVE. Read with ``sqlglot.optimizer.scope``, whose ``cte_sources`` are exactly the CTEs
    each scope sees; the names are compared as PostgreSQL folds them (quoted exactly, unquoted in
    lower case), since scope compares them as written."""
    found: set[int] = set()
    for scope in traverse_scope(tree):
        ctes = {
            _folded(_cte_of(source.expression).args["alias"].this)
            for source in scope.cte_sources.values()
        }
        for tbl in scope.tables:
            if (
                ctes
                and tbl.args.get("db") is None
                and isinstance(tbl.this, exp.Identifier)
                and _folded(tbl.this) in ctes
            ):
                found.add(id(tbl))
    return frozenset(found)


def _view_named(
    tbl: exp.Table,
    keys: Collection[str],
    unqualified: Mapping[str, str],
    names: ViewNames | None,
    unquoted: Mapping[str, str],
    view_catalog: str,
    cte_reads: Collection[int] | None = None,
) -> str | None:
    """The key of the view the table reference ``tbl`` names: ``schema.name`` only under the
    view's own schema or another qualified name ``names`` gives it, and catalog-qualified only
    under a catalog that names it (:func:`_catalog_reads`); unqualified, the view
    ``unqualified`` gives the name (:func:`_unqualified_views`), unless it reads a CTE in scope
    (``cte_reads``, else read from ``tbl``'s statement, :func:`_cte_reads`). A quoted identifier
    is read exactly; a reference wholly unquoted without regard to case (``unquoted``,
    :func:`_unquoted_names`)."""
    if not isinstance(tbl.this, exp.Identifier):
        return None
    name = _folded(tbl.this)
    db = tbl.args.get("db")
    quoted = bool(tbl.this.quoted) or (isinstance(db, exp.Identifier) and bool(db.quoted))
    if db is not None:
        catalog = tbl.args.get("catalog")
        view = _view_under(
            view_key(_folded(db), name),
            keys,
            names,
            unquoted,
            quoted=quoted,
            cataloged=catalog is not None,
        )
        if view is None or catalog is None:
            return view
        if _catalog_reads(_folded(catalog), _folded(db), name, view, names, view_catalog):
            return view
        return None
    if names is not None and name in names:
        # The bare name governance reads the reference by: a view's served name, or another
        # table's that a view's stored name shares, which wins (REQ-1366, mv.view_read.view_names).
        view = names[name]
        if view not in keys:
            return None
    else:
        view = unqualified.get(name.lower())
        if view is None or (quoted and view_table(view) != name):
            return None
    if id(tbl) in (_cte_reads(tbl.root()) if cte_reads is None else cte_reads):
        return None
    return view


def _view_under(
    key: str,
    keys: Collection[str],
    names: ViewNames | None,
    unquoted: Mapping[str, str],
    *,
    quoted: bool,
    cataloged: bool = False,
) -> str | None:
    """The view a reference qualified ``key`` (``schema.name``) names: its own key, another
    qualified name ``names`` gives it, or, wholly unquoted, ``unquoted``'s. Not ``cataloged`` (no
    catalog before it), a key ``names`` gives another table (None) or another view is that one's:
    the name is its served name, which wins over the view's stored one (REQ-1366,
    ``mv.view_read.view_names``). Under a catalog the catalog-physical name decides
    (:func:`_catalog_reads`)."""
    if not cataloged and names is not None and key in names:
        other = names[key]
        return other if other in keys else None
    if key in keys:
        return key
    other = (names or {}).get(key)
    if other in keys:
        return other
    other = None if quoted else unquoted.get(key)
    return other if other in keys else None


class RefusedView(str):
    """The SQL of a view whose names cannot be bound (:class:`NameNotBound`), or that reads a column
    whose type at its source has changed (REQ-2320, ``drift``), as its administrator wrote it: what the model holds in the place of its lowered SQL, so the views beside it are
    lowered and read, and a statement that reads this one is refused by its name."""

    why: str
    drift: JsonColumnDrift | None = None

    @classmethod
    def of(cls, view: str, sql: str, unbound: NameNotBound | JsonColumnDrift) -> RefusedView:
        refused = cls(sql)
        if isinstance(unbound, JsonColumnDrift):
            refused.drift = unbound.of("view", view_table(view))
            refused.why = str(refused.drift)
            return refused
        reason = str(unbound).removeprefix("[V006] ")
        refused.why = f"[V006] view {view!r} cannot be read as it is defined: {reason}"
        return refused


def readable_view(body: str | exp.Expr) -> str | exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """``body``, a view's, for a statement that reads the view: refused for a refused one."""
    if isinstance(body, RefusedView):
        if body.drift is not None:
            raise body.drift.of("view", body.drift.params["view"])
        raise NameNotBound(body.why)
    return body


def lowered_view(view: str, sql: str, lower: Callable[[str], str]) -> str:
    """The SQL of ``view`` as ``lower`` gives it, or the :class:`RefusedView` it is."""
    try:
        return lower(sql)
    except (NameNotBound, JsonColumnDrift) as unbound:
        return RefusedView.of(view, sql, unbound)


@functools.lru_cache(maxsize=4096)
def _parsed_definition(sql: str) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    # REQ-913: admin-rule a view's definition is the administrator's SQL, read once and cached by its text.
    return sqlglot.parse_one(sql, read="postgres")


def parsed_view(body: str | exp.Expr) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """A view's body as an expression of the caller's own: a definition is parsed once and kept by
    its text (REQ-913), and each caller gets a copy, since the nodes are mutable."""
    if isinstance(body, exp.Expr):
        return body.copy()
    return _parsed_definition(body).copy()


#: The prefix of the name a view's reference is renamed to for ``exp.expand``: this process's
#: secret, so no table a statement names can be taken for one.
_READ_PREFIX = f"__read_{secrets.token_hex(8)}_"


@dataclass(frozen=True)
class _Resolver:
    """Which view a table reference names (:func:`_view_named`), read against one view map."""

    keys: Collection[str]
    unqualified: Mapping[str, str]
    names: ViewNames | None
    unquoted: Mapping[str, str]
    view_catalog: str

    @classmethod
    def of(
        cls,
        keys: Collection[str],
        every: Collection[str],
        names: ViewNames | None,
        view_catalog: str,
    ) -> "_Resolver":
        unqualified = {name: key for name, key in _unqualified_views(every).items() if key in keys}
        return cls(keys, unqualified, names, _unquoted_names(every, names), view_catalog)

    def reads(self, tree: exp.Expr) -> Iterator[tuple[exp.Table, str]]:  # pyright: ignore[reportPrivateImportUsage]
        """Each table reference in ``tree`` that names a view, with the view's key."""
        cte_reads = _cte_reads(tree)
        for tbl in list(tree.find_all(exp.Table)):
            view = _view_named(
                tbl,
                self.keys,
                self.unqualified,
                self.names,
                self.unquoted,
                self.view_catalog,
                cte_reads,
            )
            if view is not None:
                yield tbl, view


@dataclass(frozen=True)
class _Read:
    """One reference to a view, renamed for ``exp.expand``: what its derived table carries."""

    view: str
    alias: exp.TableAlias | None
    joins: list | None
    depth: int
    stands: bool  # sql_rewrite.RULE_FREE: its derived table stands as the reference did
    # REQ-2515: ontology_classes.IN_CLASS: the Class whose rows of the view it reads, if one
    in_class: str | None
    by_stored_name: bool  # BY_STORED_NAME


class _Expansion:
    """Expands every view a statement reads with ``sqlglot.exp.expand``.

    ``exp.expand`` matches a table by its normalized name alone, in every scope, and keeps only an
    alias's name. So each reference :class:`_Resolver` reads as a view (in its scope: a CTE of the
    view's name is the CTE) is first renamed to a name of its own (:data:`_READ_PREFIX`), the one
    ``exp.expand`` source that answers it; after it is expanded, the derived table takes the
    reference's alias whole (its column list too) and its joins, and loses the comment
    ``exp.expand`` writes on it. A view's body is expanded the same way, ``depth`` levels deep (a
    cycle could never have validated)."""

    def __init__(
        self,
        bodies: Mapping[str, str | exp.Expr],
        resolver: _Resolver,
        *,
        mark: bool,  # pyright: ignore[reportPrivateImportUsage]
        by_stored_name: Mapping[str, str | exp.Expr],  # pyright: ignore[reportPrivateImportUsage]
    ) -> None:
        self.bodies = bodies
        self.by_stored_name = by_stored_name
        self.resolver = resolver
        self.mark = mark
        self.reads: dict[str, _Read] = {}
        self.pending: list[str] = []

    def _rename(self, tree: exp.Expr, depth: int) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
        for tbl, view in list(self.resolver.reads(tree)):
            for arg, value in tbl.args.items():
                if arg not in _CARRIED_TABLE_ARGS and value not in (None, False, []):
                    raise ViewClauseNotSupported(view, arg)
            name = f"{_READ_PREFIX}{len(self.reads)}"
            self.reads[name] = _Read(
                view,
                tbl.args.get("alias"),
                tbl.args.get("joins"),
                depth,
                bool(tbl.meta.get(RULE_FREE)),
                tbl.meta.get(IN_CLASS),
                bool(tbl.meta.get(BY_STORED_NAME)),
            )
            self.pending.append(name)
            placeholder = exp.table_(name)
            if tbl is tree:
                tree = placeholder
            else:
                tbl.replace(placeholder)
        return tree

    def _body(self, name: str) -> exp.Query:
        read = self.reads[name]
        bodies = self.by_stored_name if read.by_stored_name else self.bodies
        body = parsed_view(readable_view(bodies[read.view]))
        if read.depth > 0:
            body = self._rename(body, read.depth - 1)
        if not isinstance(body, exp.Query):
            raise ValueError(f"view {read.view!r} is defined by no query")
        return body

    def _finish(self, sub: exp.Subquery, read: _Read) -> None:
        sub.comments = None
        if self.mark:
            sub.set(
                "this",
                exp.select("*").from_(
                    exp.Subquery(
                        this=sub.this,
                        alias=exp.TableAlias(
                            this=exp.to_identifier(f"{VIEW_MARK}{read.view}", quoted=True)
                        ),
                    )
                ),
            )
        alias = read.alias or exp.TableAlias(
            this=exp.to_identifier(view_table(read.view), quoted=True)
        )
        sub.set("alias", alias)
        if read.joins:
            sub.set("joins", read.joins)
        if read.stands:
            sub.meta[RULE_FREE] = True
        if read.in_class is not None:
            sub.meta[IN_CLASS] = read.in_class
        if read.by_stored_name:
            sub.meta[BY_STORED_NAME] = True

    def expand(self, tree: exp.Expr, depth: int) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
        tree = self._rename(tree, depth)
        while self.pending:
            wanted, self.pending = self.pending, []
            sources: dict[str, exp.Query | Callable[[], exp.Query]] = {
                name: functools.partial(self._body, name) for name in wanted
            }
            tree = exp.expand(tree, sources, copy=False)
            done: set[str] = set()
            for sub in list(tree.find_all(exp.Subquery)):
                comments = sub.comments or []
                name = comments[0].removeprefix("source: ") if len(comments) == 1 else None
                if name in sources:
                    self._finish(sub, self.reads[name])
                    done.add(name)
            # A reference in a join group's joins is in the tree again only now.
            left = [name for name in wanted if name not in done]
            if left and not done:
                raise RuntimeError(f"view references not found to expand: {left}")
            self.pending.extend(left)
        return tree


def read_views(
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    view_sql_map: Collection[str],
    *,
    views: Collection[str] | None = None,
    names: ViewNames | None = None,
    view_catalog: str = VIEW_CATALOG,
) -> frozenset[str]:
    """The keys of the views among ``view_sql_map`` that the statement ``tree`` -- read, never
    changed (REQ-913) -- reads as a table directly: what :func:`expanded_statement` replaces.
    ``views``, ``names`` and ``view_catalog`` as there."""
    every = view_sql_map if views is None else views
    resolver = _Resolver.of(view_sql_map, every, names, view_catalog)
    return frozenset(view for _tbl, view in resolver.reads(tree))


def reads_view(  # REQ-135
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    key: str,
    *,
    unqualified: bool,
    names: ViewNames | None = None,
    view_catalog: str = VIEW_CATALOG,
) -> bool:
    """Whether the statement ``tree`` reads the view keyed ``key`` as a table: what
    :func:`expanded_statement` replaces; ``unqualified``, its name alone too
    (:func:`unqualified_keys`); ``names``, the reader's (:data:`ViewNames`): under its other
    qualified names too. A column sharing the view's name is not a read of it."""
    resolver = _Resolver(
        (key,),
        {view_table(key).lower(): key} if unqualified else {},
        names,
        _unquoted_names((key,), names),
        view_catalog,
    )
    return any(True for _ in resolver.reads(tree))


def expand_view_tree(  # REQ-135
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    view_sql_map: Mapping[str, str | exp.Expr],  # pyright: ignore[reportPrivateImportUsage]
    *,
    mark: bool = False,
    views: Collection[str] | None = None,
    names: ViewNames | None = None,
    view_catalog: str = VIEW_CATALOG,
    unqualified: bool = False,
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """:func:`expanded_statement` of ``tree``, changed in place, and
    returned (a statement that is a view's reference alone is replaced). ``unqualified``: every
    view in ``view_sql_map`` is read by its name alone too, whatever other view shares it."""
    if not view_sql_map:
        return tree
    every = view_sql_map if views is None else views
    resolver = _Resolver.of(view_sql_map, every, names, view_catalog)
    if unqualified:
        resolver = _Resolver(
            resolver.keys,
            {view_table(key).lower(): key for key in view_sql_map},
            names,
            resolver.unquoted,
            view_catalog,
        )
    expansion = _Expansion(view_sql_map, resolver, mark=mark, by_stored_name=view_sql_map)
    return expansion.expand(tree, len(view_sql_map))


def expanded_statement(  # REQ-135, REQ-913
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    view_sql_map: Mapping[str, str | exp.Expr],  # pyright: ignore[reportPrivateImportUsage]
    *,
    mark: bool = False,
    views: Collection[str] | None = None,
    names: ViewNames | None = None,
    view_catalog: str = VIEW_CATALOG,
    by_stored_name: Mapping[str, str | exp.Expr] | None = None,  # pyright: ignore[reportPrivateImportUsage]
) -> exp.Expr | None:  # pyright: ignore[reportPrivateImportUsage]
    """Replace view-table references in the statement ``tree`` with inline subqueries: ``tree``
    changed in place and the statement returned (a statement that is a view's reference alone is
    replaced), or None when it reads no view of ``view_sql_map``.

    For each view in ``view_sql_map``, a table reference to it -- ``"catalog"."schema"."view"``,
    ``schema.view``, or its name alone where no other view shares it and no CTE of that name is
    in scope -- becomes ``(<view SQL>) [alias]``: the reference's alias when it has one, else the
    view's name. A column spelled like a view is no reference.

    A view may itself reference another (nested) view -- e.g. a two-level virtual-view chain
    (REQ-966/158/133) -- so a view's body is expanded the same way, up to the map's size deep (a
    cycle could never have validated at view-creation time).

    ``mark``: each view's SQL is wrapped in a derived table carrying :data:`VIEW_MARK`, for the
    statement governance validates (REQ-603): ``(SELECT * FROM (<view SQL>) AS "<mark><view>")
    <alias>``. A statement expanded ``mark`` is read as the validator reads it
    (``sql_validator.READ``).

    ``views``: every view's key, when ``view_sql_map`` holds only some of them -- an unqualified
    name is a view's only when no other view has it (:func:`unqualified_keys`).

    ``names``: a view's other qualified names, each to its key -- the names governance resolves
    the view's registered table by (``mv.view_read.view_names``): a statement not yet lowered
    names it by its domain. A catalog-qualified reference is a view only under a catalog that
    names it (:func:`_catalog_reads`): without ``names``, the view's own.

    ``view_catalog``: the catalog the reader's org lowers its views under -- what a lowered
    statement names them by (``mv.view_read.lowered_view_catalog``); :data:`VIEW_CATALOG`, the
    default org's, for a statement not lowered for an org.

    ``by_stored_name``: the SQL of each view a reference marked :data:`BY_STORED_NAME` reads, where
    it is not the one in ``view_sql_map``."""
    if not view_sql_map:
        return None
    every = view_sql_map if views is None else views
    resolver = _Resolver.of(view_sql_map, every, names, view_catalog)
    stored = view_sql_map if by_stored_name is None else by_stored_name
    expansion = _Expansion(view_sql_map, resolver, mark=mark, by_stored_name=stored)
    expanded = expansion.expand(tree, len(view_sql_map))
    return expanded if expansion.reads else None
