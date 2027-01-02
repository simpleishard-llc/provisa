# Copyright (c) 2026 Kenneth Stott
# Canary: ed3e42d4-eccb-477c-8fae-d9265de1688c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

from __future__ import annotations

from collections.abc import Callable, Collection, Container, Iterator

import sqlglot.expressions as exp
from sqlglot.dialects.dialect import ASCII_LOWER

from provisa.core.domain_policy import trusted_mark

#: The mark on each column of a row rule's subquery as the rule's guard judged it
#: (``rls.qualified_filter``): the published-name lowering leaves it as written
#: (``sql_rewrite._lower_column_aliases``), so the engine reads the name the guard admitted
#: (REQ-263, REQ-039). Each column governance reads of a table by the name the table holds it
#: under carries it too (``stage2._source_column``).
RULE_NAME_AS_JUDGED = trusted_mark("provisa_rule_name_as_judged")  # REQ-039: keyed

#: The mark on each bare column of a row rule's subquery its guard judged the row's: no relation
#: of the rule around it holds the name, and the row stores it as written
#: (``rls._refuse_open_names``). On every route the rule is applied by -- the row's read, a change
#: log's version, a member flag, a faked projection, a write -- the column is qualified by the
#: relation the rule is applied over (``rls._qualify_row_names``, called by
#: ``rls.qualified_filter``), so it is read of the row and of nothing around the rule (REQ-263,
#: REQ-039, REQ-1942).
RULE_ROW_NAME = trusted_mark("provisa_rule_row_name")  # REQ-039: keyed

# Requirements: REQ-039, REQ-264, REQ-347


def cte_names(tree: exp.Expr) -> frozenset[str]:
    """Return the set of user-defined CTE alias names in the WITH clause."""
    with_clause = tree.args.get("with_")  # sqlglot 30 names the WITH arg "with_"
    if not with_clause:
        return frozenset()
    return frozenset(cte.alias for cte in with_clause.expressions)


def is_write_target(table: exp.Table) -> bool:
    """Whether ``table`` is the table a write writes (its target, not a table it reads)."""
    parent = table.parent
    if isinstance(parent, exp.Schema) and isinstance(parent.parent, exp.Insert):
        return parent.parent.this is parent
    if isinstance(parent, exp.TruncateTable):
        return True
    return (
        isinstance(parent, (exp.Insert, exp.Update, exp.Delete, exp.Merge)) and parent.this is table
    )


def names_a_cte_in_scope(table: exp.Table) -> bool:
    """Whether ``table`` reads a CTE in its lexical scope, not a relation (:func:`cte_in_scope`)."""
    return cte_in_scope(table) is not None


def folded(name: str) -> str:
    """``name`` as PostgreSQL and DuckDB fold it: A to Z in lower case, and no other letter
    (``É`` and ``é`` are two names to both)."""
    return name.lower() if name.isascii() else name.translate(ASCII_LOWER)


def folded_identifier(identifier: exp.Expr) -> str:
    """The name ``identifier`` denotes: as written when quoted, folded (:func:`folded`) when not."""
    quoted = isinstance(identifier, exp.Identifier) and identifier.quoted
    return identifier.name if quoted else folded(identifier.name)


def registered_spelling(identifier: exp.Expr, registered: Collection[str]) -> str | None:
    """The one of a table's ``registered`` column names ``identifier`` reads, or None: the name as
    PostgreSQL resolves it (:func:`folded_identifier`: unquoted in lower case, quoted as written),
    else the one registered name equal to it without case -- the save-time validator compares a
    rule's names without case (:func:`relation_gives`), so a rule it admitted reads that column."""
    name = folded_identifier(identifier)
    if name in registered:
        return name
    alike = [r for r in registered if r.lower() == name.lower()]
    return alike[0] if len(alike) == 1 else None


def folded_name(cte: exp.CTE) -> str:
    """The name the CTE ``cte`` is read by, as PostgreSQL folds it: no two of one WITH share it."""
    return folded_identifier(cte.args["alias"].this)


def cte_in_scope(table: exp.Table) -> exp.CTE | None:  # REQ-039
    """The CTE ``table`` reads, as PostgreSQL resolves a name in FROM: an unqualified name that
    folds to that of a CTE of the nearest WITH it is under that shows it one -- in that WITH's
    main body, every CTE; in a CTE's body, the CTEs before it (every one, itself included, under
    RECURSIVE). None where it reads none: a qualified name, the table a write writes, a name whose
    CTE is defined in another statement or further on. The one rule of it: every stage that
    resolves a table's name reads it here, so none takes a CTE for the registered table of that
    name, nor the table for the CTE."""
    if table.args.get("db") is not None or table.args.get("catalog") is not None:
        return None
    if not isinstance(table.this, exp.Identifier) or is_write_target(table):
        return None
    name = folded_identifier(table.this)
    alike = name.lower()
    below: exp.Expr = table
    node = table.parent
    within: exp.CTE | None = None  # the CTE, of the WITH next above, that ``table`` is in
    while node is not None:
        if isinstance(below, exp.CTE) and isinstance(node, exp.With):
            within = below
        with_ = node.args.get("with_")
        if isinstance(with_, exp.With):
            visible = list(with_.expressions)
            if below is with_ and not with_.args.get("recursive"):
                visible = visible[: next(i for i, cte in enumerate(visible) if cte is within)]
            for cte in visible:
                # Two names that fold alike are alike without case: the cheap half first, as a wide
                # statement asks this of every CTE for each of its references.
                if cte.args["alias"].this.name.lower() == alike and folded_name(cte) == name:
                    return cte
        below = node
        node = node.parent
    return None


#: What each table reference of a statement reads (:func:`reads_of`): the CTE, or None.
Reads = list[tuple[exp.Table, "exp.CTE | None"]]


def reads_of(tree: exp.Expr) -> Reads:  # REQ-039
    """Each table reference of ``tree`` with the CTE it reads (:func:`cte_in_scope`), as the
    statement stands: taken before its WITHs are put together, for :func:`keep_reads` after."""
    return [(table, cte_in_scope(table)) for table in tree.find_all(exp.Table)]


def one_with(ctes: list[exp.CTE], *parts: exp.With | None) -> exp.With:  # REQ-039
    """The WITH holding ``ctes``, those of the WITHs ``parts`` (None: none) and any the caller
    adds: RECURSIVE where one of them is, so a CTE that reads itself still does. What RECURSIVE
    then shows a CTE of the others, :func:`keep_reads` keeps from it."""
    return exp.With(
        expressions=ctes,
        recursive=any(part is not None and part.args.get("recursive") for part in parts),
    )


def keep_reads(with_: exp.With, reads: Reads) -> None:  # REQ-039
    """Make each reference of ``reads`` read what it read there, in place, after the CTEs it may
    name were put together in ``with_``: a CTE of ``with_`` that took a name from another CTE, or
    from a relation, is renamed, with each reference that reads it. A name is defined once in
    ``with_``. The one place a WITH put together from parts is made right: every caller moves
    the CTEs and their references themselves, never copies of them. A reference whose CTE is no
    longer in its scope is an error: its name would be read as a relation's."""
    taken = {table.name.lower() for table, _ in reads}
    taken |= {cte.alias.lower() for cte in with_.expressions}

    def rename(cte: exp.CTE) -> None:
        number = 1
        while (name := f"{cte.alias}_{number}").lower() in taken:
            number += 1
        taken.add(name.lower())
        for table, read in reads:
            if read is cte:
                if not table.alias:
                    table.set("alias", exp.TableAlias(this=table.this.copy()))
                table.set("this", exp.to_identifier(name, quoted=True))
        cte.args["alias"].set("this", exp.to_identifier(name, quoted=True))

    for table, read in reads:
        while (now := cte_in_scope(table)) is not read:
            if now is None:
                raise ValueError(f"the CTE {table.name!r} is read outside its scope")
            rename(now)
    defined: set[str] = set()
    for cte in with_.expressions:
        if folded_name(cte) in defined:
            rename(cte)
        defined.add(folded_name(cte))


def lead_with(tree: exp.Expr, ahead: exp.With | None) -> None:  # REQ-039
    """Give ``tree`` -- a query or a write that stood under the WITH ``ahead``, taken out of it --
    the CTEs of ``ahead`` in front of its own, in place, every name reading what it read there
    (:func:`keep_reads`). ``ahead`` is read, never changed; None leads with none."""
    if ahead is None:
        return
    ahead = ahead.copy()
    own = tree.args.get("with_")
    if own is None:
        tree.set("with_", ahead)
        return
    # ``tree`` as it stood, under ``ahead``: what each name reads is judged there.
    parent = tree.parent
    stood = exp.Select(expressions=[exp.Star()], with_=ahead)
    stood.set("from_", exp.From(this=exp.Subquery(this=tree)))
    reads = reads_of(stood)
    tree.parent = parent  # where the caller holds it
    with_ = one_with([*ahead.expressions, *own.expressions], ahead, own)
    tree.set("with_", with_)
    keep_reads(with_, reads)


def ctes_read(node: exp.Expr, with_: exp.With) -> exp.With | None:  # REQ-039
    """The CTEs of ``with_`` that ``node``, standing in their scope, reads, each with those it
    reads in turn, in their order -- under RECURSIVE one may be written after ``node`` --: the
    WITH ``node`` is led by as a statement of its own (:func:`lead_with`). A copy; None: it
    reads none. A CTE that reads itself through ``node`` is refused."""
    reached: set[int] = set()
    pending = [node]
    while pending:
        for table in pending.pop().find_all(exp.Table):
            cte = cte_in_scope(table)
            if cte is None or cte.parent is not with_ or id(cte) in reached:
                continue
            reached.add(id(cte))
            pending.append(cte)
    kept = [cte for cte in with_.expressions if id(cte) in reached]
    if any(node.find_ancestor(exp.CTE) is cte for cte in kept):
        raise ValueError("a part of a statement that reads itself is no statement of its own")
    return one_with([cte.copy() for cte in kept], with_) if kept else None


def physical_tables(tree: exp.Expr) -> list[exp.Table]:
    """Return all exp.Table nodes that are physical table refs, not CTE aliases."""
    return [t for t in tree.find_all(exp.Table) if not names_a_cte_in_scope(t)]


def relations_of(statement: exp.Expr) -> list[exp.Expr]:
    """The relations ``statement`` itself reads or writes: its FROM and JOIN items, those inside a
    parenthesised group among them (:func:`relations_given`), and a write's target. None of those
    a query nested in it reads. The UPDATE or INSERT of a MERGE's WHEN names no relation: the
    MERGE does."""
    items: list[exp.Expr] = []
    if isinstance(statement.parent, exp.When):
        return items
    if isinstance(statement, (exp.Insert, exp.Update, exp.Delete, exp.Merge)):
        target = statement.this
        items.append(target.this if isinstance(target, exp.Schema) else target)
    elif not isinstance(statement, exp.Select):
        return items
    from_ = statement.args.get("from_")
    if from_ is not None:
        items += relations_given(from_.this)
    # A DELETE's USING is a list; a MERGE's, its one source; sqlglot sets a DELETE with none False.
    using = statement.args.get("using")
    for item in (
        using if isinstance(using, list) else [using] if isinstance(using, exp.Expr) else []
    ):
        items += relations_given(item)
    return items + _joined(statement.args.get("joins"))


def gives_columns(join: exp.Join) -> bool:
    """Whether the relation ``join`` joins gives its query columns: that of a SEMI or ANTI join
    gives none, by name or by ``*``, and only the join's own condition reads it."""
    return (join.args.get("kind") or "").upper() not in ("SEMI", "ANTI")


#: The statements that hold a FROM of their own: what an item of it may be read by ends at one.
_STATEMENTS = (exp.Select, exp.SetOperation, exp.Insert, exp.Update, exp.Delete, exp.Merge)


def shown_to(relation: exp.Expr, node: exp.Expr) -> bool:
    """Whether ``node`` may read ``relation``, an item of a FROM around it, by name or by ``*``: not
    where a join that gives no columns (:func:`gives_columns`) joins it and ``node`` stands outside
    that join. The one rule for every step that decides which relation a name is read of."""
    at = relation
    while at.parent is not None and not isinstance(at, _STATEMENTS):
        at = at.parent
        if isinstance(at, exp.Join) and not gives_columns(at):
            within: exp.Expr | None = node
            while within is not None and within is not at:
                within = within.parent
            if within is None:
                return False
    return True


def relations_starred(select: exp.Select) -> list[exp.Expr]:
    """The relations a ``*`` of ``select`` stands for, and an unqualified name of its is read of."""
    return [relation for relation in relations_of(select) if shown_to(relation, select)]


def _joined(joins: list[exp.Join] | None) -> list[exp.Expr]:
    return [member for join in joins or [] for member in relations_given(join.this)]


def relations_given(item: exp.Expr) -> list[exp.Expr]:
    """The relations the FROM item ``item`` gives its statement: its own, and those of the JOINs
    written on it (``a JOIN b JOIN c ON .. ON ..`` joins ``c`` to ``b``). A group in parentheses
    led by a derived table, ``((SELECT ..) AS x JOIN b ON ..)``, gives ``x`` and ``b`` as the same
    join written bare does. Whether a name may read each is :func:`shown_to`'s to say."""
    return _own(item) + _joined(item.args.get("joins"))


def _own(item: exp.Expr) -> list[exp.Expr]:
    """The relations ``item`` gives without the JOINs written on it: itself, or, where it is a
    parenthesised group, those in the group. A group's alias hides the names inside it, so a
    group with one is the relation itself."""
    if isinstance(item, exp.Subquery) and not item.args.get("alias"):
        if isinstance(item.this, exp.Subquery) or not isinstance(item.this, exp.Query):
            return relations_given(item.this)
    return [item]


def _in_scope(node: exp.Expr, below: exp.Expr, within: exp.Expr) -> list[exp.Expr]:
    """The relations ``node`` shows what stands in ``within``, a child of its child ``below``. What
    stands inside FROM reads the items before it, and a JOIN's condition its own item too; a CTE of
    the statement's own WITH reads none of them, only what the statements around it show; what
    stands elsewhere in a statement reads every one."""
    if isinstance(below, exp.With):
        return []
    if isinstance(node, (exp.Insert, exp.Update, exp.Delete, exp.Merge)):
        return relations_of(node)
    joins = node.args.get("joins") or []
    if isinstance(below, exp.Join) and below.parent is node:
        at = next(i for i, join in enumerate(joins) if join is below)
        from_ = node.args.get("from_") if isinstance(node, exp.Select) else None
        before = _own(node) if from_ is None else relations_given(from_.this)
        return before + _joined(joins[: at if within is below.this else at + 1])
    return [] if isinstance(below, exp.From) else relations_of(node)


def relation_named(column: exp.Column) -> exp.Expr | None:
    """The relation ``column`` names: the one its qualifier names in the nearest scope around it
    that shows it one by that name (:func:`_in_scope`), each name read as PostgreSQL folds it
    (``"O"`` is not ``o``). None for an unqualified column, or a name nothing answers to."""
    qualifier = column.args.get("table")
    if qualifier is None:
        return None
    name = folded_identifier(qualifier)
    return next((item for item in relations_around(column) if relation_name(item) == name), None)


def relations_around(column: exp.Column) -> Iterator[exp.Expr]:
    """Each relation the statement shows ``column``, those of the nearest scope first."""
    within: exp.Expr = column
    below: exp.Expr = column
    node = column.parent
    while node is not None:
        # A set operation shows no relation, and its arms are nested one in the next: a statement
        # of many is climbed through them all for each column.
        if not (isinstance(node, exp.SetOperation) and isinstance(below, exp.Query)):
            yield from (item for item in _in_scope(node, below, within) if shown_to(item, column))
        within, below, node = below, node, node.parent


def relation_name(item: exp.Expr) -> str:
    """The name the statement reads the relation ``item`` by, folded as PostgreSQL folds it."""
    alias = item.args.get("alias")
    said = alias.this if isinstance(alias, exp.TableAlias) else alias
    if said is None and isinstance(item, exp.Table):
        said = item.this
    return (
        folded_identifier(said) if isinstance(said, exp.Identifier) else folded(item.alias_or_name)
    )


def table_read(column: exp.Column) -> exp.Table | None:
    """The table the qualified ``column`` reads, through each derived table that passes the column
    on under a name. None where it reads none."""
    return _table_behind(relation_named(column), column.name)


def _table_behind(relation: exp.Expr | None, name: str) -> exp.Table | None:
    if isinstance(relation, exp.Table):
        return relation
    if not isinstance(relation, exp.Subquery) or not isinstance(relation.this, exp.Select):
        return None
    for projection in relation.this.expressions:
        if projection.alias_or_name.lower() == name.lower():
            read = projection.find(exp.Column)
            if read is None:
                return None
            if read.table:
                return table_read(read)
            sole = relations_starred(relation.this)
            return _table_behind(sole[0], read.name) if len(sole) == 1 else None
    return None


def tables_read(column: exp.Column) -> list[exp.Table]:
    """The tables whose column the qualified ``column`` hands on, through each derived table and
    CTE that passes it under a name or by a ``*``, one for each branch of a set operation. Empty
    where it reads none, or a branch whose column is none's."""
    return _tables_behind(relation_named(column), column.name, frozenset()) or []


def _tables_behind(
    relation: exp.Expr | None, name: str, within: frozenset[int]
) -> list[exp.Table] | None:
    """The tables ``relation``'s column ``name`` is of; None where one it reads is not known.
    ``within``: the CTEs being read, so a recursive one is read once."""
    cte = cte_in_scope(relation) if isinstance(relation, exp.Table) else None
    if isinstance(relation, exp.Table) and cte is None:
        return [relation]
    given = relation if cte is None else cte
    if not isinstance(given, (exp.Subquery, exp.CTE)) or not isinstance(given.this, exp.Query):
        return None
    if cte is not None:
        if id(cte) in within:
            return []
        within |= {id(cte)}
    place: int | None = None
    for named in (relation, cte):  # ``c(a, b)``: a name of the list is the output in its place
        alias = None if named is None else named.args.get("alias")
        listed = alias.args.get("columns") if isinstance(alias, exp.TableAlias) else None
        if listed and place is None:
            place = next((i for i, c in enumerate(listed) if c.name.lower() == name.lower()), None)
    return _tables_of_output(given.this, name, place, within)


def _tables_of_output(
    query: exp.Expr, name: str, place: int | None, within: frozenset[int]
) -> list[exp.Table] | None:
    """The tables the output ``name`` of ``query``, or the one at ``place``, is of."""
    while isinstance(query, exp.Subquery):
        query = query.this
    if isinstance(query, exp.SetOperation):
        first = first_select(query)
        if place is None and first is not None and not first.is_star:
            names = [p.alias_or_name.lower() for p in first.expressions]
            place = names.index(name.lower()) if name.lower() in names else None
        branches = [
            _tables_of_output(b, name, place, within) for b in (query.this, query.expression)
        ]
        known = [tables for tables in branches if tables is not None]
        return sum(known, []) if len(known) == len(branches) else None
    if not isinstance(query, exp.Select):
        return None
    items = query.expressions
    if place is not None and not query.is_star:
        items = items[place : place + 1]
        name = items[0].alias_or_name if items else name
    for item in items:
        if not item.is_star and item.alias_or_name.lower() == name.lower():
            read = item.find(exp.Column)
            if read is None:
                return [] if isinstance(item.unalias().unnest(), exp.Null) else None
            if read.args.get("table") is not None:
                return _tables_behind(relation_named(read), read.name, within)
            sole = relations_starred(query)
            return _tables_behind(sole[0], read.name, within) if len(sole) == 1 else None
    for item in items:
        if item.is_star:
            named = relation_named(item) if isinstance(item, exp.Column) else None
            stood_for = [named] if isinstance(item, exp.Column) else relations_starred(query)
            if len(stood_for) == 1:
                return _tables_behind(stood_for[0], name, within)
    return None


#: The columns the model registers for a table, as a container a column's name (folded as
#: PostgreSQL folds it: as written when quoted, else in lower case) is looked up in as it stands:
#: the container decides how names match. None where the model does not say.
ColumnsOf = Callable[[exp.Table], Container[str] | None]


def unregistered(_table: exp.Table) -> None:
    """A :data:`ColumnsOf` of no model: what any table holds is not known."""
    return None


def relation_gives(
    relation: exp.Expr, column: exp.Column, columns_of: ColumnsOf, *, any_case: bool = False
) -> bool | None:
    """Whether ``relation``, the one ``column`` names (:func:`relation_named`), has a column of its
    name. None where neither the statement nor ``columns_of`` says: a table the model does not
    hold, a function's rows, an expression given no name. ``any_case``: an output of a derived
    relation, a CTE or a column alias list answers the name in any letter case, as an engine that
    binds names case-insensitively (DuckDB) reads it; a registered table's names match as
    ``columns_of``'s container decides (REQ-263)."""
    if isinstance(column.this, exp.Star):
        return True
    return _gives(relation, folded_identifier(column.this), columns_of, frozenset(), any_case)


def _among(name: str, said: list[str], any_case: bool) -> bool:
    """Whether ``name`` is one of ``said``: exactly, or in any letter case under ``any_case``."""
    return folded(name) in [folded(s) for s in said] if any_case else name in said


def _gives(
    relation: exp.Expr,
    name: str,
    columns_of: ColumnsOf,
    read: frozenset[int],
    any_case: bool = False,
) -> bool | None:
    """:func:`relation_gives` for the folded ``name``; ``read`` holds the CTEs already being
    read, so that a recursive one is read once."""
    alias = relation.args.get("alias")
    listed = alias.args.get("columns") if isinstance(alias, exp.TableAlias) else None
    if listed:  # ``t(a, b)``: these names, in place of the relation's first columns
        said = [folded_identifier(c.this if isinstance(c, exp.ColumnDef) else c) for c in listed]
        if _among(name, said, any_case):
            return True
        return _gives_past(relation, len(listed), name, any_case)
    if isinstance(relation, exp.Table):
        cte = cte_in_scope(relation)
        if cte is not None:
            if id(cte) in read:
                return None
            return _gives(cte, name, columns_of, read | {id(cte)}, any_case)
        registered = columns_of(relation) if isinstance(relation.this, exp.Identifier) else None
        return None if registered is None else name in registered
    body = relation.this
    if isinstance(relation, (exp.Subquery, exp.CTE, exp.Lateral)):
        if isinstance(relation, exp.Subquery) and is_a_group(body):
            shown = [member for member in relations_given(body) if shown_to(member, relation)]
            return _any_gives(shown, name, columns_of, read, any_case)
        if isinstance(body, exp.Query):
            return _query_gives(body, name, columns_of, read, any_case)
    return None


def _gives_past(relation: exp.Expr, renamed: int, name: str, any_case: bool = False) -> bool | None:
    """Whether a column of ``relation`` after its first ``renamed`` is called ``name``."""
    if isinstance(relation, (exp.Values, exp.Unnest)) or isinstance(
        relation.this, (exp.Unnest, exp.GenerateSeries, exp.ExplodingGenerateSeries)
    ):
        return False
    if not isinstance(relation, (exp.Subquery, exp.CTE, exp.Lateral)) or is_a_group(relation.this):
        return None
    select = first_select(relation.this)
    if select is None or select.is_star:
        return None
    return _names_one(select.expressions[renamed:], name, any_case)


def is_a_group(body: exp.Expr) -> bool:
    """Whether the parentheses around ``body`` hold relations -- a table, a named derived table, a
    join -- and not a query."""
    if isinstance(body, exp.Subquery):
        named_or_more = any(body.args.get(k) for k in ("alias", "joins", "pivots"))
        return named_or_more or is_a_group(body.this)
    return not isinstance(body, exp.Query)


def first_select(query: exp.Expr) -> exp.Select | None:
    """The SELECT whose outputs name those of ``query``: a set operation's first branch."""
    while isinstance(query, (exp.SetOperation, exp.Subquery)):
        query = query.this
    return query if isinstance(query, exp.Select) else None


def _names_one(projections: list[exp.Expr], name: str, any_case: bool = False) -> bool | None:
    """Whether one of ``projections``, none a ``*``, is an output called ``name``."""
    said = [
        folded_identifier(p.args["alias"] if isinstance(p, exp.Alias) else p.this)
        for p in projections
        if isinstance(p, (exp.Alias, exp.Column))
    ]
    return True if _among(name, said, any_case) else None if len(said) < len(projections) else False


def _any_gives(
    relations: list[exp.Expr],
    name: str,
    columns_of: ColumnsOf,
    read: frozenset[int],
    any_case: bool = False,
) -> bool | None:
    given = [_gives(relation, name, columns_of, read, any_case) for relation in relations]
    return True if True in given else None if None in given else False


def _query_gives(
    query: exp.Expr,
    name: str,
    columns_of: ColumnsOf,
    read: frozenset[int],
    any_case: bool = False,
) -> bool | None:
    """Whether an output of ``query`` is called ``name``; a ``*`` gives what the relations it
    stands for do."""
    select = first_select(query)
    if select is None:
        return None
    starred = [p for p in select.expressions if p.is_star]
    given = [_names_one([p for p in select.expressions if not p.is_star], name, any_case)]
    for projection in starred:
        named = relation_named(projection) if isinstance(projection, exp.Column) else None
        stood_for = [named] if isinstance(projection, exp.Column) else relations_starred(select)
        star = projection.this if isinstance(projection, exp.Column) else projection
        known = [relation for relation in stood_for if relation is not None]
        whole = known and not any(star.args.values())  # no ``* EXCLUDE``, no name unanswered
        given.append(_any_gives(known, name, columns_of, read, any_case) if whole else None)
    return True if True in given else None if None in given else False


def table_address(table: exp.Table) -> str:
    """``table``'s full name as the statement writes it -- its catalog, schema and name, each
    quoted: two tables of one name in two schemas or sources have two."""
    parts = (table.catalog, table.db, table.name)
    return ".".join('"' + p.replace('"', '""') + '"' for p in parts if p)


def read_tables(tree: exp.Expr) -> dict[str, list[exp.Table]]:  # REQ-232
    """The references of each table the statement ``tree`` reads, by the one key that names that
    table in it: its name, or its full name (:func:`table_address`) where the statement reads
    another table of the name. What a stage puts in a table's place is keyed by it, and
    :func:`read_key` gives a reference its key back."""
    by_name: dict[str, dict[str, list[exp.Table]]] = {}
    for table in physical_tables(tree):
        if table.name:
            by_name.setdefault(table.name, {}).setdefault(table_address(table), []).append(table)
    return {
        name if len(addresses) == 1 else address: tables
        for name, addresses in by_name.items()
        for address, tables in addresses.items()
    }


def read_key(table: exp.Table, keys: Container[str]) -> str | None:  # REQ-232
    """Which of ``keys`` (:func:`read_tables`) the reference ``table`` is of, or None: a CTE, or a
    table none of them names."""
    key = next((k for k in (table.name, table_address(table)) if k in keys), None)
    return None if key is None or names_a_cte_in_scope(table) else key
