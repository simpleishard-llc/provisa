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

from collections.abc import Iterator
from dataclasses import dataclass, field

import sqlglot.expressions as exp
from sqlglot.helper import find_new_name

from provisa.compiler.cte_utils import folded_identifier, names_a_cte_in_scope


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
        return self.name.lower()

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


@dataclass(eq=False)
class _Scope:
    """What a reference finds at one statement around it: ``shown``, the relations PostgreSQL
    reads it at there; ``held``, every one of that statement, any of which an engine might."""

    shown: list[_Relation]
    held: list[_Relation]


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


def _travels(table: exp.Table) -> bool:
    """Whether ``table`` is a table read in the call form time travel writes
    (``s.t(as_of => ...)``), and no function."""
    call = table.this
    return isinstance(call, exp.Anonymous) and any(
        isinstance(a, exp.Kwarg) and a.this.name.lower() in ("as_of", "as_recorded")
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
        return None, ident.lower()
    body = node.this if isinstance(node, (exp.Table, exp.Lateral)) else node
    if isinstance(body, exp.Unnest):
        return None, "unnest"
    if isinstance(body, exp.GenerateSeries):  # ExplodingGenerateSeries is one
        return None, "generate_series"
    return None, ""


def _is_comma(join: exp.Join) -> bool:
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

    def _relation(self, node: exp.Expr, held: list[_Relation], target: bool = False) -> _Relation:
        ident, name = _exposed(node)
        relation = _Relation(node, ident, name, target)
        held.append(relation)
        self.relations.append(relation)
        return relation

    def _statement(self, node: exp.Expr) -> list[_Relation]:
        """The relations of the statement ``node``, filled as its FROM is read."""
        held: list[_Relation] = []
        self.statements.append((node, held))
        return held

    def _item(
        self,
        item: exp.Expr,
        before: list[_Relation],
        held: list[_Relation],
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
                lateral = _Around(_Scope([], held), around)
            self._children(item, lateral, but=("joins", "alias"))
        self._joined(item.args.get("joins"), given, before, held, around)
        return given

    def _joined(
        self,
        joins: list[exp.Join] | None,
        given: list[_Relation],
        before: list[_Relation],
        held: list[_Relation],
        around: _Around | None,
    ) -> None:
        """Reads ``joins``, written after the items ``given``, which theirs are added to."""
        side = list(given)  # what an ON reads: its own join's two sides, not past a comma
        for join in joins or []:
            read = self._item(join.this, [*before, *given], held, around)
            side = read if _is_comma(join) else [*side, *read]
            given.extend(read)
            self._children(join, _Around(_Scope(side, held), around), but=("this",))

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
        inside = _Around(_Scope(given, held), around)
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
        inside = _Around(_Scope([target, *given], held), around)
        self._children(node, inside, but=("this", "with_", "from_", "using", "joins"))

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
        self._children(node, both, but=("this", "using", "with_", "whens"))

    def _insert(self, node: exp.Insert, around: _Around | None) -> None:
        """Only ON CONFLICT and RETURNING read the target; the query inserted does not."""
        held = self._statement(node)
        table = node.this.this if isinstance(node.this, exp.Schema) else node.this
        target = self._relation(table, held, target=True)
        inside = _Around(_Scope([target], held), around)
        for key in ("conflict", "returning"):
            self._under(node, key, inside)
        self._children(node, around, but=("this", "conflict", "returning"))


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

    Refused where that scope shows two; and where an engine that compares names without letter
    case would stop at a nearer scope, at a relation the statement does not name."""
    said = read.column.args["table"]
    name, key = folded_identifier(said), said.name.lower()
    if read.column.args.get("db") is not None:
        return _bind_by_schema(read, name, key)
    alike: list[_Relation] = []  # of the nearest scope that shows the name in any letter case
    count = 0
    for scope in read.around or ():
        here = [r for r in scope.shown if r.key == key]
        named = [r for r in here if r.name == name]
        if len(named) > 1:
            raise _ambiguous(_said(read.column))
        if named and not alike:
            return named[0]
        if named:
            break
        alike = alike or here
        count += len(here)
    else:
        # PostgreSQL finds none. A later step quotes a table's name and its references as each is
        # spelled, so the one spelled as the reference is read by it, on every engine.
        # Not where the FROM has the one named, out of the reference's reach (past a comma).
        spelled = [r for r in alike if r.ident is not None and r.ident.name == said.name]
        unseen = any(r.name == name for scope in read.around or () for r in scope.held)
        if len(alike) == len(spelled) == 1 and not unseen:
            return alike[0]
        if count < 2 and not (alike and unseen):
            return None
    raise NameNotBound(
        f"[V006] {_said(read.column)!r} is read as another relation by an engine that compares "
        "names without letter case: give the two relations names that differ by more than that"
    )


def _bind_by_schema(read: _Read, name: str, key: str) -> _Relation | None:
    db, catalog = read.column.args["db"], read.column.args.get("catalog")
    for scope in read.around or ():
        named = []
        for relation in scope.shown:
            if relation.key != key or relation.name != name or not relation.plain:
                continue
            table = relation.node
            its_db, its_catalog = table.args.get("db"), table.args.get("catalog")
            if its_db is None:
                return None  # it may be the table meant: what it is, only the model says
            same = folded_identifier(its_db) == folded_identifier(db)
            if catalog is not None:
                if its_catalog is None:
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
        said = said.lower().encode()[:50].decode(errors="ignore")
        self.given[relation] = find_new_name(self.taken, said)
        self.taken.add(self.given[relation])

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
                    (r.node.text("catalog").lower(), r.node.text("db").lower())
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


def _one_column(node: exp.Expr) -> bool:
    """Whether ``node`` is a function of one column, which has the alias's name."""
    body = node.this if isinstance(node, (exp.Table, exp.Lateral)) else node
    if isinstance(body, exp.Unnest):
        return len(body.expressions) == 1 and not body.args.get("offset")
    return isinstance(body, exp.GenerateSeries) and not node.args.get("ordinality")


def _rename(relation: _Relation, name: str) -> None:
    """``relation`` read by ``name``; the column of a function of one keeps the name it had."""
    node = relation.node
    ident = exp.to_identifier(name, quoted=True)
    alias = node.args.get("alias")
    columns = list(alias.args.get("columns") or []) if isinstance(alias, exp.TableAlias) else []
    if not columns and not _columns_named(node):
        columns = [exp.to_identifier(relation.name, quoted=True)]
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
    walk = _Walk(tree)
    repeated: set[str] = set()
    keys: set[str] = set()
    for relation in walk.relations:
        if relation.name:
            (repeated if relation.key in keys else keys).add(relation.key)
    reads = [
        r
        for r in walk.reads
        if r.column.args.get("db") is not None or r.column.table.lower() in repeated
    ]
    if not reads and not repeated:
        return
    for read in reads:
        read.relation = _bind(read)
    names = _Names({i.name.lower() for i in tree.find_all(exp.Identifier)})
    if repeated:
        rows = [(read, _rows_named(read, repeated)) for read in walk.bare]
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
        _rename(relation, name)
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


def _rows_named(read: _Read, repeated: set[str]) -> list[_Relation]:
    """The relations the unqualified ``read`` may name the whole row of."""
    said = read.column.this
    if not isinstance(said, exp.Identifier) or said.name.lower() not in repeated:
        return []
    name = folded_identifier(said)
    for scope in read.around or ():
        named = [r for r in scope.shown if r.name == name]
        if named:
            return named
    return []
