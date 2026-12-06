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
from sqlglot.dialects.dialect import DialectType
from sqlglot.errors import ParseError, SqlglotError
from sqlglot.optimizer.scope import traverse_scope

from provisa.compiler.definitions import NotAvailableHere
from provisa.compiler.naming import physical_relation_name, source_to_catalog
from provisa.compiler.sql_gen import CompiledQuery
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.security.rights import ONTOLOGY_DOMAIN_ID

#: The alias prefix a view's SQL is marked with where the statement governance validates is
#: expanded (:func:`expand_view_refs` with ``mark``): ``(SELECT * FROM (<view SQL>) AS
#: "<prefix><view>") <alias>``. The relationship guard reads a marked derived table as the view
#: it expands -- a registered table whose own relationships relate it -- and only one carrying
#: this process's prefix, which no statement a caller writes can name (REQ-603).
VIEW_MARK = f"__view_{secrets.token_hex(8)}__"


def marked_view(alias: str) -> str | None:
    """The view a derived table aliased ``alias`` expands, when the alias is a view mark."""
    return alias[len(VIEW_MARK) :] if alias.startswith(VIEW_MARK) else None


def without_marks(text: str) -> str:
    """``text`` with every view mark taken out: a marked alias ``"<mark>v"`` reads ``"v"``. The
    mark is this process's secret (REQ-039): no text that leaves the server carries it."""
    return text.replace(VIEW_MARK, "")


def parse_marked(sql: str, read: DialectType = "postgres") -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """``sqlglot.parse_one`` of a statement whose views may be expanded marked. An error parsing
    it is the error the statement raises read without its marks -- the same tokens, a mark only
    lengthening a quoted identifier -- so the context sqlglot quotes never holds a mark, whole or
    cut at its window's edge (REQ-039)."""
    try:
        return sqlglot.parse_one(sql, read=read)
    except SqlglotError:
        if VIEW_MARK not in sql:
            raise
    sqlglot.parse_one(without_marks(sql), read=read)
    # Read without its marks it parses: what failed is the marks' own text, which no client wrote.
    raise ParseError("a statement whose views were expanded could not be read") from None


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
    :func:`expand_view_refs` reads it; ``names``, the reader's (:data:`ViewNames`);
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
        view = _view_under(view_key(_folded(db), name), keys, names, unquoted, quoted=quoted)
        catalog = tbl.args.get("catalog")
        if view is None or catalog is None:
            return view
        if _catalog_reads(_folded(catalog), _folded(db), name, view, names, view_catalog):
            return view
        return None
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
) -> str | None:
    """The view a reference qualified ``key`` (``schema.name``) names: its own key, another
    qualified name ``names`` gives it, or, wholly unquoted, ``unquoted``'s."""
    if key in keys:
        return key
    other = (names or {}).get(key)
    if other in keys:
        return other
    other = None if quoted else unquoted.get(key)
    return other if other in keys else None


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
    ) -> None:
        self.bodies = bodies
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
            self.reads[name] = _Read(view, tbl.args.get("alias"), tbl.args.get("joins"), depth)
            self.pending.append(name)
            placeholder = exp.table_(name)
            if tbl is tree:
                tree = placeholder
            else:
                tbl.replace(placeholder)
        return tree

    def _body(self, name: str) -> exp.Query:
        read = self.reads[name]
        body = parsed_view(self.bodies[read.view])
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


def statement_tree(
    sql: str | exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    read: DialectType = "postgres",
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]  # REQ-913
    """The statement a caller hands over as text, read once here (:func:`parse_marked`); an
    expression is taken as it is. The one place a view stage reads a statement given as text: a
    stage handed a tree reads none."""
    return sql if isinstance(sql, exp.Expr) else parse_marked(sql, read=read)


def read_views(
    sql: str | exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    view_sql_map: Collection[str],
    *,
    views: Collection[str] | None = None,
    names: ViewNames | None = None,
    view_catalog: str = VIEW_CATALOG,
) -> frozenset[str]:
    """The keys of the views among ``view_sql_map`` that ``sql`` reads as a table directly -- what
    :func:`expand_view_refs` replaces. ``views``, ``names`` and ``view_catalog`` as there."""
    every = view_sql_map if views is None else views
    resolver = _Resolver.of(view_sql_map, every, names, view_catalog)
    return frozenset(view for _tbl, view in resolver.reads(statement_tree(sql)))


def reads_view(  # REQ-135
    sql: str | exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    key: str,
    *,
    unqualified: bool,
    names: ViewNames | None = None,
    view_catalog: str = VIEW_CATALOG,
) -> bool:
    """Whether ``sql`` reads the view keyed ``key`` as a table: what :func:`expand_view_refs`
    replaces; ``unqualified``, its name alone too (:func:`unqualified_keys`); ``names``, the
    reader's (:data:`ViewNames`): under its other qualified names too. A column sharing the view's
    name is not a read of it."""
    resolver = _Resolver(
        (key,),
        {view_table(key).lower(): key} if unqualified else {},
        names,
        _unquoted_names((key,), names),
        view_catalog,
    )
    return any(True for _ in resolver.reads(statement_tree(sql)))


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
    """:func:`expand_view_refs` of a statement already read: ``tree`` changed in place, and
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
    return _Expansion(view_sql_map, resolver, mark=mark).expand(tree, len(view_sql_map))


def expand_view_refs(  # REQ-135
    sql: str,
    view_sql_map: Mapping[str, str | exp.Expr],  # pyright: ignore[reportPrivateImportUsage]
    *,
    mark: bool = False,
    views: Collection[str] | None = None,
    names: ViewNames | None = None,
    view_catalog: str = VIEW_CATALOG,
) -> str:
    """Replace view-table references in a SQL statement with inline subqueries.

    For each view in ``view_sql_map``, a table reference to it -- ``"catalog"."schema"."view"``,
    ``schema.view``, or its name alone where no other view shares it and no CTE of that name is
    in scope -- becomes ``(<view SQL>) [alias]``: the reference's alias when it has one, else the
    view's name. A column, a string literal or a comment spelled like a view is no reference.
    Shared by the GraphQL/SQL path (via expand_views) and the Cypher path.

    A view may itself reference another (nested) view -- e.g. a two-level virtual-view chain
    (REQ-966/158/133) -- so a view's body is expanded the same way, up to the map's size deep (a
    cycle could never have validated at view-creation time).

    ``mark``: each view's SQL is wrapped in a derived table carrying :data:`VIEW_MARK`, for the
    statement governance validates (REQ-603): ``(SELECT * FROM (<view SQL>) AS "<mark><view>")
    <alias>``. Read as the validator reads it (``sql_validator.READ``): each function by the name it
    is written with -- read as plain PostgreSQL, ``explode(a)`` is sqlglot's Explode and is written
    back ``UNNEST(a)``, which the validator then admits as pg_catalog's unnest (REQ-2204).

    ``views``: every view's key, when ``view_sql_map`` holds only some of them -- an unqualified
    name is a view's only when no other view has it (:func:`unqualified_keys`).

    ``names``: a view's other qualified names, each to its key -- the names governance resolves
    the view's registered table by (``mv.view_read.view_names``): a statement not yet lowered
    names it by its domain. A catalog-qualified reference is a view only under a catalog that
    names it (:func:`_catalog_reads`): without ``names``, the view's own.

    ``view_catalog``: the catalog the reader's org lowers its views under -- what a lowered
    statement names them by (``mv.view_read.lowered_view_catalog``); :data:`VIEW_CATALOG`, the
    default org's, for a statement not lowered for an org.
    """
    if not view_sql_map:
        return sql
    if mark:
        # Imported where used, as sql_validator imports this module's helpers where it uses them.
        from provisa.compiler.sql_validator import READ  # noqa: PLC0415

        read: DialectType = READ
    else:
        read = "postgres"
    expanded = expanded_statement(
        statement_tree(sql, read),
        view_sql_map,
        mark=mark,
        views=views,
        names=names,
        view_catalog=view_catalog,
    )
    # A statement that reads no view is handed back as it came.
    return sql if expanded is None else expanded.sql(dialect="postgres")


def expanded_statement(  # REQ-135, REQ-913
    tree: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    view_sql_map: Mapping[str, str | exp.Expr],  # pyright: ignore[reportPrivateImportUsage]
    *,
    mark: bool = False,
    views: Collection[str] | None = None,
    names: ViewNames | None = None,
    view_catalog: str = VIEW_CATALOG,
) -> exp.Expr | None:  # pyright: ignore[reportPrivateImportUsage]
    """:func:`expand_view_refs` of a statement already read: ``tree`` changed in place and the
    statement returned (a statement that is a view's reference alone is replaced), or None when
    it reads no view of ``view_sql_map``. A statement expanded ``mark`` is read as the validator
    reads it (``sql_validator.READ``), as :func:`expand_view_refs` reads its text."""
    if not view_sql_map:
        return None
    every = view_sql_map if views is None else views
    resolver = _Resolver.of(view_sql_map, every, names, view_catalog)
    expansion = _Expansion(view_sql_map, resolver, mark=mark)
    expanded = expansion.expand(tree, len(view_sql_map))
    return expanded if expansion.reads else None


def expand_views(  # REQ-133, REQ-134, REQ-135, REQ-136
    compiled: CompiledQuery,
    view_sql_map: dict[str, str],
) -> CompiledQuery:
    """Replace view table references in compiled SQL with inline subqueries
    (:func:`expand_view_refs`): ``FROM "schema"."view_table" "alias"`` and the catalog-qualified
    ``FROM "catalog"."schema"."view_table" "alias"`` become ``FROM (view_sql) "alias"``."""
    if not view_sql_map:
        return compiled

    sql = expand_view_refs(compiled.sql, view_sql_map)

    if sql == compiled.sql:
        return compiled

    return CompiledQuery(
        sql=sql,
        params=compiled.params,
        root_field=compiled.root_field,
        columns=compiled.columns,
        sources=compiled.sources,
        table_ids=compiled.table_ids,
    )
