# Copyright (c) 2026 Kenneth Stott
# Canary: 630ecba5-cc10-4eb2-b6ee-b119e47e0e34
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which relation of a statement each column reference names, as PostgreSQL binds it (REQ-2204).

Later steps put a governed relation in a table's place, pin its name as a quoted alias and drop
its schema, so a reference is written here by a name that reads the same relation after them, on
PostgreSQL and on an engine that compares every name without letter case (DuckDB).

One walk (:class:`_Walk`) gives every reference the scopes around it, and in each the relations
PostgreSQL shows it there, whatever they are: a table, a CTE, VALUES, a function, unnest, LATERAL,
a derived table, a write's target. One rule binds it (:func:`_bind`); where another relation of the
name, compared without letter case, stands between the two, that one is given a name of its own
(:class:`_Names`). What cannot be written so both engines read it alike is refused by name."""

from __future__ import annotations

from collections.abc import Iterator, Set
from dataclasses import dataclass, field, replace

import sqlglot.expressions as exp

from provisa.compiler.cte_utils import (
    folded,
    folded_identifier,
    gives_columns,
    names_a_cte_in_scope,
)
from provisa.compiler.relation_columns import UNKNOWN, RegisteredColumns, columns_given
from provisa.pgcatalog_core.pg17_procs import PROCS
from provisa.transpiler.node_names import pg_call_name


class NameNotBound(PermissionError):  # REQ-2204
    """A statement whose column reference names no one relation that every engine reads it as."""


@dataclass(eq=False)
class _Relation:
    """A relation a statement reads, or a write's target."""

    node: exp.Expr
    ident: exp.Identifier | None  # what it is read by, where the statement writes it
    name: str  # that, as PostgreSQL folds it
    target: bool

    @property
    def key(self) -> str:
        return folded(self.name)

    @property
    def plain(self) -> bool:
        """An unaliased table: what PostgreSQL also reads by its schema and name."""
        node = self.node
        return (
            isinstance(node, exp.Table)
            and not node.args.get("alias")
            and (isinstance(node.this, exp.Identifier) or _travels(node))
            and not names_a_cte_in_scope(node)
        )

    @property
    def quoted_later(self) -> bool:
        """Whether a later step quotes its name as it is spelled, with the references spelled so
        (``sql_rewrite.normalized_tables``): a table's or a derived table's."""
        node = self.node
        return isinstance(node, exp.Subquery) or (
            isinstance(node, exp.Table)
            and isinstance(node.this, exp.Identifier)
            and not names_a_cte_in_scope(node)
        )


class _Held(list[_Relation]):
    """The relations of one statement, filled as its FROM is read."""

    def __init__(self, write: bool = False) -> None:
        super().__init__()
        self.write = write  # whether the statement is a write


@dataclass(eq=False)
class _Scope:
    """What a reference finds at one statement around it: ``shown``, the relations PostgreSQL
    reads it at there; ``held``, every one of that statement, any of which an engine might;
    ``rows``, the names of rows that are no relation of it; ``before``, the relations of a FROM
    written before the reference, where another engine shows it more of them than PostgreSQL;
    ``joined``, those a join gives no column of (``cte_utils.gives_columns``), which a qualifier
    past its ON may still name: ClickHouse reads them there."""

    shown: list[_Relation]
    held: _Held
    rows: frozenset[str] = frozenset()
    before: list[_Relation] | None = None
    joined: list[_Relation] = field(default_factory=list)

    @property
    def seen(self) -> list[_Relation]:
        """The relations an engine may read the reference at there."""
        if self.held.write:
            return self.held
        return self.shown if self.before is None else self.before


@dataclass(eq=False)
class _Around:
    """The scopes around a place in the statement, nearest first."""

    scope: _Scope
    outer: _Around | None

    def __iter__(self) -> Iterator[_Scope]:
        at: _Around | None = self
        while at is not None:
            yield at.scope
            at = at.outer


@dataclass(eq=False)
class _Read:
    """A qualified column reference, and the relation it names; None where PostgreSQL finds none."""

    column: exp.Column
    around: _Around | None
    relation: _Relation | None = None
    #: Nearer relations of the name in another letter case, where the reference is not quoted.
    crossed: list[_Relation] = field(default_factory=list)
    #: Whether only the model says if the reference names one of the statement's tables.
    unsure: bool = False

    @property
    def in_a_write(self) -> bool:
        """Whether it stands in a write itself, and in no query of it."""
        return self.around is not None and self.around.scope.held.write


def _travels(table: exp.Table) -> bool:
    """Whether ``table`` is a table read in the call form time travel writes
    (``s.t(as_of => ...)``), and no function."""
    call = table.this
    return isinstance(call, exp.Anonymous) and any(
        isinstance(a, exp.Kwarg) and folded(a.this.name) in ("as_of", "as_recorded")
        for a in call.expressions
    )


def _exposed(node: exp.Expr) -> tuple[exp.Identifier | None, str]:
    """What ``node``, an item of FROM, is read by: its alias, or a table's or function's name."""
    alias = node.args.get("alias")
    ident = alias.this if isinstance(alias, exp.TableAlias) else alias
    if ident is None and isinstance(node, exp.Table):
        ident = node.this.this if isinstance(node.this, exp.Anonymous) else node.this
    if isinstance(ident, exp.Identifier):
        return ident, folded_identifier(ident)
    if isinstance(ident, str):
        return None, folded(ident)
    body = node.this if isinstance(node, (exp.Table, exp.Lateral)) else node
    if isinstance(body, exp.Unnest):
        return None, "unnest"
    if isinstance(body, exp.GenerateSeries):  # ExplodingGenerateSeries is one
        return None, "generate_series"
    return None, ""


def is_comma(join: exp.Join) -> bool:
    """Whether ``join`` is a comma of FROM, which ends the join a later ON may read."""
    return not any(join.args.get(k) for k in ("on", "using", "kind", "side", "method"))


class _Walk:
    """The one walk of a statement: every relation it reads, and every column reference with the
    scopes around it. Held on a list, not the call stack: a statement may nest deeply."""

    def __init__(self, tree: exp.Expr) -> None:
        self.relations: list[_Relation] = []
        self.statements: list[tuple[exp.Expr, list[_Relation]]] = []
        self.reads: list[_Read] = []
        self.bare: list[_Read] = []  # a column with no qualifier: it may name a relation's row
        self._due: list[tuple[exp.Expr, _Around | None]] = [(tree, None)]
        while self._due:
            node, around = self._due.pop()
            if isinstance(node, exp.Column):
                (self.reads if node.args.get("table") else self.bare).append(_Read(node, around))
                self._children(node, around)  # a star's REPLACE, the arguments of a call
            elif isinstance(node, exp.Select):
                self._select(node, around)
            elif isinstance(node, exp.Merge):
                self._merge(node, around)
            elif isinstance(node, (exp.Update, exp.Delete)) and isinstance(node.this, exp.Table):
                self._write(node, around)
            elif isinstance(node, exp.Insert) and isinstance(node.this, (exp.Schema, exp.Table)):
                self._insert(node, around)
            else:
                self._children(node, around)

    def _children(self, node: exp.Expr, around: _Around | None, but: tuple[str, ...] = ()) -> None:
        for key, value in node.args.items():
            if key in but:
                continue
            for child in value if isinstance(value, list) else (value,):
                if isinstance(child, exp.Expr) and not isinstance(child, exp.Identifier):
                    self._due.append((child, around))

    def _relation(self, node: exp.Expr, held: _Held, target: bool = False) -> _Relation:
        ident, name = _exposed(node)
        relation = _Relation(node, ident, name, target)
        held.append(relation)
        self.relations.append(relation)
        return relation

    def _statement(self, node: exp.Expr) -> _Held:
        """The relations of the statement ``node``, filled as its FROM is read."""
        held = _Held(isinstance(node, (exp.Update, exp.Delete, exp.Merge, exp.Insert)))
        self.statements.append((node, held))
        return held

    def _item(
        self,
        item: exp.Expr,
        before: list[_Relation],
        held: _Held,
        around: _Around | None,
    ) -> list[_Relation]:
        """Reads ``item`` of a FROM whose earlier items are ``before``: the relations it gives the
        statement, those of the JOINs written on it among them (``a JOIN b JOIN c ON .. ON ..``)."""
        # What an item reads is what is before it if it is LATERAL, as a function always is.
        lateral = _Around(_Scope(list(before), held), around)
        given: list[_Relation]
        if isinstance(item, exp.Subquery) and _is_group(item):
            if item.args.get("alias"):  # its alias hides the names in the group
                given = [self._relation(item, held)]
                inner = self._statement(item)
                self._item(item.this, before, inner, _Around(_Scope([], held), around))
            else:
                given = self._item(item.this, before, held, around)
        else:
            given = [self._relation(item, held)]
            if isinstance(item, (exp.Subquery, exp.Values)):
                lateral = _Around(_Scope([], held, before=list(before)), around)
            self._children(item, lateral, but=("joins", "alias", "pivots"))
        # A PIVOT reads the columns of the item it is written on.
        for pivot in item.args.get("pivots") or []:
            self._due.append((pivot, _Around(_Scope([*before, *given], held), around)))
        self._joined(item.args.get("joins"), given, before, held, around)
        return given

    def _joined(
        self,
        joins: list[exp.Join] | None,
        given: list[_Relation],
        before: list[_Relation],
        held: _Held,
        around: _Around | None,
    ) -> None:
        """Reads ``joins``, written after the items ``given``, which theirs are added to."""
        side = list(given)  # what an ON reads: its own join's two sides, not past a comma
        for join in joins or []:
            read = self._item(join.this, [*before, *given], held, around)
            both = read if is_comma(join) else [*side, *read]
            condition = _Scope(both, held, before=[*before, *given, *read])
            self._children(join, _Around(condition, around), but=("this",))
            if gives_columns(join):  # else nothing past its ON reads what it joined
                side = both
                given.extend(read)

    def _select(self, node: exp.Select, around: _Around | None) -> None:
        held = self._statement(node)
        given: list[_Relation] = []
        from_ = node.args.get("from_")
        if from_ is not None:
            given = self._item(from_.this, [], held, around)
        self._joined(node.args.get("joins"), given, [], held, around)
        for lateral in node.args.get("laterals") or []:
            given.extend(self._item(lateral, given, held, around))
        # A CTE of the statement reads none of its FROM; a row lock's names are no columns.
        self._under(node, "with_", around)
        joined = [r for r in held if not any(r is g for g in given)]
        inside = _Around(_Scope(given, held, joined=joined), around)
        self._children(node, inside, but=("with_", "from_", "joins", "laterals", "locks"))

    def _under(self, node: exp.Expr, key: str, around: _Around | None) -> None:
        child = node.args.get(key)
        if isinstance(child, exp.Expr):
            self._due.append((child, around))

    def _write(self, node: exp.Update | exp.Delete, around: _Around | None) -> None:
        held = self._statement(node)
        target = self._relation(node.this, held, target=True)
        given: list[_Relation] = []
        from_, using = node.args.get("from_"), node.args.get("using")
        for item in ([from_.this] if from_ is not None else []) + list(using or []):
            given.extend(self._item(item, given, held, around))
        self._joined(node.args.get("joins"), given, [], held, around)
        self._under(node, "with_", around)
        inside = _Scope([target, *given], held)
        self._under(node, "returning", _Around(replace(inside, rows=_RETURNED), around))
        self._children(
            node,
            _Around(inside, around),
            but=("this", "with_", "from_", "using", "joins", "returning"),
        )

    def _merge(self, node: exp.Merge, around: _Around | None) -> None:
        held = self._statement(node)
        target = self._relation(node.this, held, target=True)
        source = self._item(node.args["using"], [], held, around)
        self._under(node, "with_", around)
        both = _Around(_Scope([target, *source], held), around)
        whens = node.args.get("whens")
        for when in whens.expressions if whens is not None else []:
            # A row matched on neither side has no other: the target's, or the source's.
            shown = [target, *source]
            if not when.args.get("matched"):
                shown = [target] if when.args.get("source") else source
            self._children(when, _Around(_Scope(shown, held), around))
        self._under(node, "returning", _Around(replace(both.scope, rows=_RETURNED), around))
        self._children(node, both, but=("this", "using", "with_", "whens", "returning"))

    def _insert(self, node: exp.Insert, around: _Around | None) -> None:
        """Only ON CONFLICT and RETURNING read the target; the query inserted does not."""
        held = self._statement(node)
        table = node.this.this if isinstance(node.this, exp.Schema) else node.this
        target = self._relation(table, held, target=True)
        inside = _Scope([target], held)
        # ON CONFLICT reads the row as it was proposed too.
        self._under(node, "conflict", _Around(replace(inside, rows=_PROPOSED), around))
        self._under(node, "returning", _Around(replace(inside, rows=_RETURNED), around))
        self._children(node, around, but=("this", "conflict", "returning"))


_PROPOSED = frozenset({"excluded"})
#: What a write's RETURNING reads the row by, before the write and after it (PostgreSQL 18); a
#: relation of the name it is shown is read first (:func:`_bind`).
_RETURNED = frozenset({"old", "new"})


def _is_group(item: exp.Subquery) -> bool:
    """Whether ``item`` is a parenthesised join, or parentheses about one item, and no query."""
    return isinstance(item.this, (exp.Table, exp.Subquery)) or not isinstance(item.this, exp.Query)


def _said(column: exp.Column) -> str:
    """The relation ``column`` names, as the statement writes it."""
    parts = [column.args.get(k) for k in ("catalog", "db", "table")]
    return ".".join(p.sql(dialect="postgres") for p in parts if p is not None)


def _ambiguous(name: str) -> NameNotBound:
    return NameNotBound(
        f"[V006] {name!r} names more than one relation of the same FROM: give each an alias"
    )


def _bind(read: _Read) -> _Relation | None:
    """The relation ``read`` names, as PostgreSQL binds it: at the nearest scope that shows one of
    its name -- of its schema and name, for a reference that says one, which only an unaliased
    table answers -- compared unquoted without letter case and quoted as written.

    Refused where that scope shows two. An engine that compares names without letter case would
    stop at a nearer scope's relation of the name: an unquoted reference that goes past one keeps
    it (``read.crossed``), for :func:`_told_apart`."""
    said = read.column.args["table"]
    name, key = folded_identifier(said), folded(said.name)
    if read.column.args.get("db") is not None:
        return _bind_by_schema(read, name, key)
    alike: list[_Relation] = []  # of the nearest scope that shows the name in any letter case
    passed: list[_Relation] = []  # every one, of any scope
    for scope in read.around or ():
        here = [r for r in scope.shown if r.key == key]
        named = [r for r in here if r.name == name]
        if len(named) > 1:
            raise _ambiguous(_said(read.column))
        if named:
            read.crossed = [] if said.quoted else passed
            return named[0]
        if name in scope.rows:
            return None  # a row of the write, not a relation (_named_in_a_write)
        alike = alike or here
        passed += here
    # PostgreSQL finds none. A later step quotes a table's name and its references as each is
    # spelled, so the one spelled as the reference is read by it, on every engine.
    # Not where the FROM has the one named, out of the reference's reach (past a comma).
    spelled = [r for r in alike if r.ident is not None and r.ident.name == said.name]
    unseen = any(r.name == name for scope in read.around or () for r in scope.held)
    if len(alike) == len(spelled) == 1 and not unseen:
        return alike[0]
    if len(passed) < 2 and not (alike and unseen):
        return None
    raise _read_apart(read)


def _read_apart(read: _Read) -> NameNotBound:
    return NameNotBound(
        f"[V006] {_said(read.column)!r} is read as another relation by an engine that compares "
        "names without letter case: give the two relations names that differ by more than that"
    )


def _told_apart(reads: list[_Read]) -> None:
    """Refuses an unquoted reference that goes past a nearer relation of its name in another
    letter case, unless the statement reads that one by its own name: it then says the two are
    two, and each is read as it says."""
    said = {read.relation for read in reads}
    for read in reads:
        if any(relation not in said for relation in read.crossed):
            raise _read_apart(read)


def _named_in_a_write(read: _Read, registered: RegisteredColumns) -> None:
    """Refuses ``read``, which stands in a write itself, where it names nothing there: neither a
    relation, as PostgreSQL compares names, nor a row, nor a value a derived relation gives (a
    field of which it then reads), as PostgreSQL refuses it."""
    said = read.column.args["table"]
    if read.unsure or not isinstance(read.column.this, (exp.Identifier, exp.Star)):
        return  # a call qualified by its schema parses as a column
    name = folded_identifier(said)
    for scope in read.around or ():
        if name in scope.rows and read.column.args.get("db") is None:
            return
        for relation in scope.shown:
            node = relation.node
            if (
                isinstance(node, exp.Table)
                and isinstance(node.this, exp.Identifier)
                and not names_a_cte_in_scope(node)
            ):
                continue  # a table's own columns are read through the table
            given = columns_given(node, registered)
            if given.has_name(name) or name in given.several:
                return
    raise NameNotBound(
        f"[V006] {_said(read.column)!r} names no relation of the statement: a column is qualified "
        "by its relation's name or alias as the statement writes it"
    )


def _given_by_its_relation(read: _Read, registered: RegisteredColumns) -> None:
    """Refuses ``read`` where the relation it names has no such column and one of the same name
    stands further out: PostgreSQL refuses it, and DuckDB reads the further one's column."""
    bound = read.relation
    if bound is None:
        return
    past = False
    for scope in read.around or ():
        if past and any(r.key == bound.key for r in scope.held):
            if columns_given(bound.node, registered).has(read.column, any_case=True) is False:
                raise NameNotBound(
                    f"[V006] {_said(read.column)!r} has no column {read.column.name!r}: it names "
                    "the nearest relation of that name"
                )
            return
        past = past or any(r is bound for r in scope.held)


def _bind_by_schema(read: _Read, name: str, key: str) -> _Relation | None:
    db, catalog = read.column.args["db"], read.column.args.get("catalog")
    for scope in read.around or ():
        named = []
        for relation in scope.shown:
            if relation.key != key or relation.name != name or not relation.plain:
                continue
            table = relation.node
            its_db, its_catalog = table.args.get("db"), table.args.get("catalog")
            if its_db is None:  # it may be the table meant: what it is, only the model says
                read.unsure = True
                return None
            same = folded_identifier(its_db) == folded_identifier(db)
            if catalog is not None:
                if its_catalog is None:
                    read.unsure = True
                    return None
                same = same and folded_identifier(its_catalog) == folded_identifier(catalog)
            if same:
                named.append(relation)
        if len(named) > 1:
            raise _ambiguous(_said(read.column))
        if named:
            return named[0]
    return None


@dataclass
class _Names:
    """The names given to relations so that no reference is read at another of the same name."""

    taken: set[str]
    #: The number the next name made of each base ends in.
    following: dict[str, int] = field(default_factory=dict)
    given: dict[_Relation, str] = field(default_factory=dict)
    #: The relations an unqualified column may name the whole row of.
    rows: set[_Relation] = field(default_factory=set)

    def give(self, relation: _Relation) -> None:
        said = relation.name
        if relation.plain:
            node = relation.node
            said = "_".join(
                [node.text(k) for k in ("catalog", "db") if node.text(k)] + [relation.name]
            )
        # Short of the 63 bytes PostgreSQL cuts a name at, so no two are cut to one.
        said = folded(said).encode()[:50].decode(errors="ignore")
        name, number = said, self.following.get(said, 2)
        while name in self.taken:
            name, number = f"{said}_{number}", number + 1
        self.following[said] = number
        self.given[relation] = name
        self.taken.add(name)

    def may_give(self, relation: _Relation) -> bool:
        """Whether ``relation`` can be read by another name: not a write's target, which every
        engine writes by its own; nor one whose row an unqualified column may be; nor a function
        whose name may be its column's too, unless it has the one column, which then keeps it."""
        if relation.target:
            return False
        if _columns_named(relation.node):
            return relation not in self.rows
        return _one_column(relation.node)

    def in_one_from(self, held: list[_Relation]) -> None:
        """Tables of one name in one FROM, told apart by schema, are each given a name
        (``sales.customer JOIN hr.customer``: ``sales_customer``, which a refusal of its column
        then says); relations whose names differ by quoted letter case, all but one. What
        PostgreSQL refuses, one name for two relations, is refused."""
        alike: dict[str, list[_Relation]] = {}
        for relation in held:
            if relation.name:
                alike.setdefault(relation.key, []).append(relation)
        for of_key in alike.values():
            if len(of_key) < 2:
                continue
            by_name: dict[str, list[_Relation]] = {}
            for relation in of_key:
                by_name.setdefault(relation.name, []).append(relation)
            for name, named in by_name.items():
                if len(named) < 2:
                    continue
                tables = {
                    (folded(r.node.text("catalog")), folded(r.node.text("db")))
                    for r in named
                    if r.plain
                }
                if len(tables) < len(named):
                    raise _ambiguous(name)
                for relation in named:
                    if not relation.target:
                        self.give(relation)
            left = [r for r in of_key if r not in self.given]
            for relation in sorted(left, key=self.may_give)[1:]:
                self._give_one(relation)

    def _give_one(self, *either: _Relation) -> None:
        """Gives the first of ``either`` that can be read by another name one."""
        for relation in either:
            if self.may_give(relation):
                self.give(relation)
                return
        raise NameNotBound(
            f"[V006] {either[0].name!r} names two relations of the statement, one inside the "
            "other: give one of them an alias of its own"
        )

    def apart(self, read: _Read) -> None:
        """Where a relation of its name stands between ``read`` and the one it names, or beside
        that one, one of the two is given a name. So is the one it names where a write's target
        round it has that name: DuckDB reads there a column the nearer one lacks, and a target is
        read as it is stored, not through governance's relation."""
        bound = read.relation
        if bound is None:
            return
        past = False
        for scope in read.around or ():
            for other in scope.held:
                if bound in self.given:
                    return
                if past and not other.target:
                    continue
                if other is not bound and other.key == bound.key and other not in self.given:
                    self._give_one(other, bound)
            past = past or any(r is bound for r in scope.held)


def _columns_named(node: exp.Expr) -> bool:
    """Whether what ``node`` reads has columns named by something other than its alias."""
    alias = node.args.get("alias")
    if isinstance(alias, exp.TableAlias) and alias.args.get("columns"):
        return True
    if isinstance(node, exp.Table):
        return isinstance(node.this, exp.Identifier) or _travels(node)
    body = node.this if isinstance(node, exp.Lateral) else node
    return isinstance(body, (exp.Subquery, exp.Values))


def names_its_column(node: exp.Expr) -> bool:
    """Whether ``node``'s alias is the name of its one column too."""
    return not _columns_named(node) and _one_column(node)


def _one_column(node: exp.Expr) -> bool:
    """Whether ``node`` is a function of one column, which has the alias's name."""
    body = node.this if isinstance(node, (exp.Table, exp.Lateral)) else node
    if isinstance(body, exp.Unnest):
        return len(body.expressions) == 1 and not body.args.get("offset")
    return isinstance(body, exp.GenerateSeries) and not node.args.get("ordinality")


#: The types PostgreSQL's functions return that may be a row: ``record``, and those its arguments
#: say. ``upper`` and ``lower`` give the second of a range alone, whose bounds are values.
_MAY_BE_ROWS = frozenset({2249, 2283, 5077})
#: The functions of one value a row that name its column themselves, by their one OUT argument,
#: whatever alias they are read under (``jsonb_array_elements(..) AS t`` gives ``t.value``).
_NAMED_COLUMN: dict[str, str] = {
    p[1]: p[21][p[20].index("o")]
    for p in PROCS
    if p[17] not in _MAY_BE_ROWS and p[20] is not None and p[20].count("o") == 1
}
#: The functions that give one value a row, whatever their arguments, in a column that has the name
#: they are read under: PostgreSQL's, by its catalog, and DuckDB's ``range``.
_OF_ONE_VALUE = (
    frozenset(p[1] for p in PROCS)
    - {p[1] for p in PROCS if p[17] in _MAY_BE_ROWS}
    - _NAMED_COLUMN.keys()
) | {"upper", "lower", "range"}


def names_first_column(node: exp.Expr) -> bool:
    """Whether ``node``'s alias is the name of its first column too: a function of one value a
    row, beside which ``WITH ORDINALITY`` puts the row's number."""
    if _columns_named(node):
        return False
    body = node.this if isinstance(node, (exp.Table, exp.Lateral)) else node
    if isinstance(body, exp.Unnest):
        return len(body.expressions) == 1
    if isinstance(body, exp.GenerateSeries):
        return True
    return _catalog_function(node) in _OF_ONE_VALUE


def names_own_column(node: exp.Expr) -> str | None:
    """The name of ``node``'s one column where it is a function that names it itself, whatever its
    alias (:data:`_NAMED_COLUMN`)."""
    return None if _columns_named(node) else _NAMED_COLUMN.get(_catalog_function(node))


def _catalog_function(node: exp.Expr) -> str:
    """The name of the function ``node``, an item of FROM, calls, one of no other schema than
    PostgreSQL's own; else ""."""
    body = node.this if isinstance(node, (exp.Table, exp.Lateral)) else node
    if not isinstance(body, exp.Func) or node.text("db").lower() not in ("", "pg_catalog"):
        return ""
    return pg_call_name(body)


def rename_item(node: exp.Expr, was: str, name: str) -> None:
    """``node``, an item of FROM read by ``was``, read by ``name``; the column of a function that
    had its name keeps it."""
    ident = exp.to_identifier(name, quoted=True)
    alias = node.args.get("alias")
    columns = list(alias.args.get("columns") or []) if isinstance(alias, exp.TableAlias) else []
    if not columns and names_first_column(node):
        columns = [exp.to_identifier(was, quoted=True)]
    if isinstance(alias, exp.TableAlias):
        alias.set("this", ident)
        alias.set("columns", columns)
    else:
        node.set("alias", exp.TableAlias(this=ident, columns=columns))


def _folded(relation: _Relation) -> None:
    """``relation``'s name written in the letter case it folds to, where no later step quotes it as
    it is spelled: it is then one name quoted or not. A table named without its schema may be one
    such (a session's temporary table)."""
    ident = relation.ident
    if relation.target or ident is None or ident.name == relation.name:
        return
    if relation.quoted_later and not (relation.plain and relation.node.args.get("db") is None):
        return
    relation.ident = exp.to_identifier(relation.name)
    alias = relation.node.args.get("alias")
    if isinstance(alias, exp.TableAlias):
        alias.set("this", relation.ident.copy())
    else:
        relation.node.set("alias", exp.TableAlias(this=relation.ident.copy()))


def _spelled(read: _Read, relation: _Relation) -> None:
    """``read``'s table name spelled as ``relation``'s: a later step quotes a table's name and the
    references spelled as it is, and quoted, two spellings of one name are two names. Any other
    relation's name is left unquoted, so a reference to it is written in lower case, the one
    spelling that is the same name quoted."""
    said = read.column.args["table"]
    ident = relation.ident
    if ident is not None and (relation.quoted_later or ident.quoted):
        if ident.name != said.name:
            read.column.set("table", ident.copy())
    elif said.name != relation.name:
        read.column.set("table", exp.to_identifier(relation.name))


def shown_to_each(tree: exp.Expr) -> Iterator[tuple[exp.Column, list[list[exp.Expr]]]]:
    """Each qualified column reference of ``tree``, with the FROM items, a write's target among
    its own, that PostgreSQL shows it at each statement around it, nearest first."""
    for read in _Walk(tree).reads:
        yield read.column, [[r.node for r in scope.shown] for scope in read.around or ()]


@dataclass(frozen=True, eq=False)
class ItemsShown:
    """The FROM items of one statement around a column reference, a write's target among its own:
    ``shown``, those PostgreSQL shows it; ``seen``, those any engine does; ``named``, those a
    qualifier may name, the relation of a SEMI or ANTI join among them; ``held``, them all.
    ``write``: whether the statement is a write."""

    shown: list[exp.Expr]
    seen: list[exp.Expr]
    named: list[exp.Expr]
    held: list[exp.Expr]
    write: bool


def items_around_each(tree: exp.Expr) -> dict[int, list[ItemsShown]]:  # REQ-039
    """For each column reference of ``tree``, qualified or not, by its ``id``: the FROM items of
    each statement around it, nearest first. An item reads those written before it, never one
    after it; a CTE, none of the statement it is written in."""
    walk = _Walk(tree)
    made: dict[int, ItemsShown] = {}

    def items(scope: _Scope) -> ItemsShown:
        if id(scope) not in made:
            seen = scope.seen
            shown, seen, named, held = (
                [r.node for r in of]
                for of in (scope.shown, seen, [*seen, *scope.joined], scope.held)
            )
            made[id(scope)] = ItemsShown(shown, seen, named, held, scope.held.write)
        return made[id(scope)]

    return {
        id(read.column): [items(scope) for scope in read.around or ()]
        for read in (*walk.reads, *walk.bare)
    }


def rows_shown(tree: exp.Expr) -> dict[int, list[tuple[str, exp.Expr]]]:
    """By the id of each column reference of ``tree``, qualified or not: each relation PostgreSQL
    shows it, nearest first, with the name it is read by, as PostgreSQL folds it. A write's
    ``excluded``, ``old`` and ``new`` are rows of its target."""
    walk = _Walk(tree)
    return {
        id(read.column): [
            named
            for scope in read.around or ()
            for named in (
                *((r.name, r.node) for r in scope.shown),
                *((row, r.node) for row in sorted(scope.rows) for r in scope.shown if r.target),
            )
        ]
        for read in (*walk.reads, *walk.bare)
    }


def bind_written_columns(tree: exp.Expr, registered: RegisteredColumns) -> None:  # REQ-2204
    """:func:`bind_schema_qualified_columns` of a statement as its author wrote it, judged against
    the model, which ``registered`` reads: refused too are a reference in a write that names
    nothing, and a column its relation has not where another relation of the name has it."""
    _bind_columns(tree, registered)


def bind_schema_qualified_columns(tree: exp.Expr) -> None:  # REQ-2204
    """Each column reference of ``tree`` written by the name of the relation PostgreSQL binds it
    to, in place: one qualified by its table's schema -- ``"s"."t"."c"``, as Metabase writes every
    data query -- by the table's name in FROM, ``"t"."c"``. While the table is unaliased the two
    are one reference to PostgreSQL; once a later step aliases it (normalize_table_refs pins its
    own name) or puts a governed projection in its place (stage2), the schema-qualified form names
    nothing and PostgreSQL refuses it (42P01 "invalid reference to FROM-clause entry").

    Where another relation of the name, in any letter case, stands between a reference and the
    relation it names, or beside that relation, one of the two is first given a name of its own;
    never a write's target. A reference that names no relation is left as written, for the
    validator to judge (REQ-039). Raises :class:`NameNotBound`, the tree unchanged, for what
    PostgreSQL finds ambiguous and what the engines would read at different relations."""
    _bind_columns(tree, None)


def _bind_columns(tree: exp.Expr, registered: RegisteredColumns | None) -> None:
    walk = _Walk(tree)
    repeated: set[str] = set()
    keys: set[str] = set()
    for relation in walk.relations:
        if relation.name:
            (repeated if relation.key in keys else keys).add(relation.key)
    reads = [
        r
        for r in walk.reads
        if r.column.args.get("db") is not None or folded(r.column.table) in repeated
    ]
    for read in reads:
        read.relation = _bind(read)
    _told_apart(reads)
    if registered is not None:
        _judge(walk, reads, registered)
    if not reads and not repeated:
        return
    names = _Names({folded(i.name) for i in tree.find_all(exp.Identifier)})
    if repeated:
        model = registered or (lambda _table: UNKNOWN)
        rows = [(read, _rows_named(read, repeated, model)) for read in walk.bare]
        for _, named in rows:
            names.rows.update(named)
        for _, held in walk.statements:
            names.in_one_from(held)
        for read in reads:
            names.apart(read)
        for read, named in rows:
            # Of a name both tables of a FROM lose here, it may be a column's; the row of neither.
            if any(r in names.given and _columns_named(r.node) for r in named):
                name = folded_identifier(read.column.this)
                shown = [r for scope in read.around or () for r in scope.shown]
                if any(r.name == name and r not in names.given for r in shown):
                    raise _ambiguous(name)
        for relation in walk.relations:
            if relation.key in repeated and relation not in names.given:
                _folded(relation)
    for relation, name in names.given.items():
        rename_item(relation.node, relation.name, name)
    renamed = {relation.key for relation in names.given}
    for read in walk.bare:
        if read.relation is not None and folded(read.column.name) in renamed:
            _qualified(read, read.relation, names.given.get(read.relation))
    for read in reads:
        relation = read.relation
        if relation is None:
            continue
        if relation in names.given:
            read.column.set("table", exp.to_identifier(names.given[relation], quoted=True))
        else:
            _spelled(read, relation)
        read.column.set("db", None)
        read.column.set("catalog", None)


def _qualified(read: _Read, relation: _Relation, given: str | None) -> None:
    """The unqualified ``read`` written as the column of ``relation`` it is: with a relation of its
    name read by another now, it might be taken for the row of one further out."""
    column = read.column
    key = column.parent
    if read.in_a_write or (
        isinstance(key, exp.Ordered)
        and isinstance(key.parent, exp.Order)
        and isinstance(key.parent.parent, exp.Select)
        and column.name in key.parent.parent.named_selects
    ):
        return  # the write's own column, or an output of the query, which ORDER BY reads first
    ident = relation.ident if given is None else exp.to_identifier(given, quoted=True)
    if ident is not None:
        column.set("table", ident.copy())


def _judge(walk: _Walk, reads: list[_Read], registered: RegisteredColumns) -> None:
    """Each reference judged as :func:`bind_written_columns` says; ``reads``, those bound."""
    bound = set(map(id, reads))
    for read in walk.reads:
        if not read.in_a_write:
            continue
        if id(read) not in bound:
            read.relation = _bind(read)
        name = folded_identifier(read.column.args["table"])
        if read.relation is None or read.relation.name != name:
            _named_in_a_write(read, registered)
    for read in reads:
        _given_by_its_relation(read, registered)


def _rows_named(read: _Read, repeated: Set[str], registered: RegisteredColumns) -> list[_Relation]:
    """The relations the unqualified ``read`` may name the whole row of: none where one it is shown
    at least as near has a column of the name, which PostgreSQL and DuckDB both read. That one is
    ``read.relation``, where no nearer one may have it."""
    said = read.column.this
    if not isinstance(said, exp.Identifier) or folded(said.name) not in repeated:
        return []
    name = folded_identifier(said)
    sure = True
    for scope in read.around or ():
        has = [columns_given(r.node, registered).has(read.column) for r in scope.shown]
        if has.count(True) == 1:
            read.relation = scope.shown[has.index(True)] if sure else None
            return []
        sure = sure and None not in has
        named = [r for r in scope.shown if r.name == name]
        if named:
            return named
    return []
