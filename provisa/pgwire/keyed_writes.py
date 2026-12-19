# Copyright (c) 2026 Kenneth Stott
# Canary: 2b7e4f19-8c63-4a05-9d1e-6f3a0c8b5e47
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A governed write led by WITH, in two steps, for a source that cannot run it as one (REQ-039).

Stage 2 gives an UPDATE or DELETE that reads beyond its target a leading key-set CTE over the
role's governed relation (``WITH k AS (SELECT <key>, <new values> FROM <governed relation> WHERE
<role's WHERE>) UPDATE t ... FROM k WHERE t.<key> = k.<key> AND <grant> AND <rules>``), and a write
whose RETURNING is read stands in a CTE (``WITH w AS (<write> RETURNING <served>) SELECT ... FROM
w``). Where the target's source refuses that form (``with_write``, executor/writable.py), the
same write runs in two steps:

1. the key read (codesource.mutations.key_select, the read a code table's write makes): the
   target's key and each row's new values, over the statement's own WITH, FROM and WHERE -- read
   as any read is;
2. a plain write by key: ``UPDATE t SET <column> = <value> WHERE <key> IN (<keys>) AND <grant>
   AND <rules>``, one a set of new values (a DELETE one a batch of keys), RETURNING the served,
   masked columns of the rows it wrote.

An UPDATE or DELETE whose statement or row rules read a table of a source other than its target's
takes the same two steps (REQ-1366): its key read is a governed, federated read, and the write by
key keeps only the terms of its WHERE that read the target's source alone (:func:`kept_where`).
Each column of the target a term it drops reads is read with the keys and held on the live row by
the write by key (``<column> IS NOT DISTINCT FROM <value read>``): the key read may be answered from
a copy of the target fresh within its TTL, or the row may change between the steps, and a row whose
held columns no longer match what the key read judged is not written.

The two steps are not one transaction: a row can change between them. The second step carries
the grant's rows, the role's read row rule and its U or D rule in its WHERE, so it never writes a
row the role may not both read and write, whatever the first step read."""

# Requirements: REQ-039
from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any

import sqlglot.expressions as exp

from provisa.codesource.mutations import BATCH, key_select
from provisa.core.domain_policy import trusted_mark


@dataclass
class TwoStepWrite:
    """A WITH-led write split in two (:func:`split`)."""

    #: The write as it runs: no WITH. An UPDATE's SET values and its key match are given per batch
    #: (:func:`writes`) when it is keyed.
    write: exp.Expr
    #: The key read: the target's key, then the UPDATE's new values. None: the write needs none.
    read: exp.Select | None = None
    #: The target's key columns, each as the write names it (qualified to its alias).
    key: list[exp.Column] = field(default_factory=list)
    #: The columns an UPDATE sets, in order, as the key read gives their new values.
    columns: list[str] = field(default_factory=list)
    #: The target columns the terms :func:`kept_where` took out read, in order: the key read gives
    #: each one's value after the new values, and the write by key holds the live row to it.
    held: list[str] = field(default_factory=list)

    @property
    def returned(self) -> list[str]:
        """The names of the columns the write returns (its served, masked RETURNING)."""
        returning = self.write.args.get("returning")
        return [e.alias_or_name for e in returning.expressions] if returning is not None else []


def leads_with_a_write(tree: exp.Expr) -> bool:
    """Whether ``tree``, a governed write, is in the WITH-led form: a WITH on the write, or the
    write in a CTE."""
    from provisa.compiler.write_admission import the_write

    write = the_write(tree)  # pyright: ignore[reportArgumentType]  # sqlglot stub types Expr apart from Expression
    return write is not None and (write is not tree or write.args.get("with_") is not None)


def _conjuncts(where: exp.Where | None) -> list[exp.Expr]:
    if where is None:
        return []
    return (
        list(where.this.flatten(unnest=False)) if isinstance(where.this, exp.And) else [where.this]
    )


def _reads(node: exp.Expr, name: str) -> bool:
    return any(c.table == name for c in node.find_all(exp.Column)) or any(
        t.name == name and not t.db for t in node.find_all(exp.Table)
    )


def split(tree: exp.Expr, key: list[str] | None = None) -> TwoStepWrite:
    """:func:`_split`, a write carried across sources by its keys (given the target's ``key``)
    returning what the statement asked for: where ``tree`` is the wrapped form of a write's
    RETURNING (``WITH .., <w> AS (<write> RETURNING <served>) SELECT <list> FROM <w>``), the write
    by key returns ``<list>`` (:func:`_returns_as_asked`, REQ-1366). A write led by WITH that its
    source cannot run (REQ-039, no ``key``) returns its target's served columns, as it always has,
    where the statement reads them as a list; any other read of them is refused by name (V006).
    ``tree`` is not changed."""
    from provisa.compiler.write_admission import the_write

    found = the_write(tree)  # pyright: ignore[reportArgumentType]  # sqlglot stub types Expr apart from Expression
    two = _split(tree, key)
    if found is not None and found is not tree:
        _returns_as_asked(tree, found, two.write, as_asked=key is not None)
    return two


#: The parts of the wrapped form's read of the rows a write returns: its list, its one relation
#: (the write's CTE) and the WITH it is led by. A read with any other part is the statement's own.
_READ_PARTS = frozenset({"expressions", "from_", "with_"})


def _reads_its_rows_alone(tree: exp.Expr, found: exp.Expr) -> bool:
    """Whether ``tree`` reads the rows ``found``, the write in its CTE, returns as a list alone:
    a SELECT of no part but its list, its WITH and one relation, the write's CTE."""
    from provisa.compiler.cte_utils import cte_in_scope

    if not isinstance(tree, exp.Select):
        return False
    if any(value for arg, value in tree.args.items() if arg not in _READ_PARTS):
        return False
    source = tree.args.get("from_")
    if source is None:
        return False
    read = source.this
    return isinstance(read, exp.Table) and cte_in_scope(read) is found.parent


def _returned_name(item: exp.Expr) -> str:
    """The name a RETURNING item is read by, as PostgreSQL names it: its alias, else a bare
    column's name as PostgreSQL folds it (``RETURNING id`` is read as ``id``)."""
    from provisa.compiler.cte_utils import folded_identifier

    if isinstance(item, exp.Alias):
        return item.alias
    if isinstance(item, exp.Column) and isinstance(item.this, exp.Identifier):
        return folded_identifier(item.this)
    return item.alias_or_name


def _returns_as_asked(tree: exp.Expr, found: exp.Expr, write: exp.Expr, as_asked: bool) -> None:
    """REQ-1366: give ``write`` -- the write cut from ``found``, the write ``tree`` holds,
    returning the target's served, masked columns -- the RETURNING list ``tree`` reads over those
    rows, in place, each column of the rows written in its served, masked form: what the
    statement reads, read on the rows it writes. A column of them the role is not served is
    refused (V003), as it is not there to read. The list reads no CTE of the statement (refused):
    the write by key is led by none.

    Where ``tree`` reads the rows in a query of its own -- more than a list over the write's CTE
    (a join, a filter, a grouping, DISTINCT, an order, a limit, a set operation, a derived table,
    or no read of the CTE at all) -- the write in two steps, by key or not, cannot answer that
    query: it is refused by name (V006, the maintainer's decision), never answered with the
    target's served set. So is a list no write returns row by row (an aggregate or a window over
    the rows written), and a list over the CTE renamed by its alias (``FROM w AS x(a, b)``). A
    list a write not carried across sources by its keys answers (not ``as_asked``) is left as it
    is: the target's served columns."""
    from provisa.compiler.cte_utils import (
        cte_in_scope,
        folded_identifier,
        relation_gives,
        relation_named,
        relations_around,
        unregistered,
    )

    returning = write.args.get("returning")
    if returning is None:
        return
    name = write.this.name
    if not _reads_its_rows_alone(tree, found):
        raise PermissionError(
            f"[V006] a write to {name!r} written in two steps returns a list of the columns of "
            "the rows it writes; the statement reads those rows in a query of its own (a join, a "
            "filter, a grouping, DISTINCT, an order, a limit, a set operation, a derived table or "
            "no read of them), which a write in two steps cannot answer"
        )
    assert isinstance(tree, exp.Select)
    asked = tree.copy()
    rows = asked.args["from_"].this
    alias = rows.args.get("alias")
    if isinstance(alias, exp.TableAlias) and alias.columns:
        raise PermissionError(
            f"[V006] the statement reads the rows a write to {name!r} returns as "
            f"{rows.sql(dialect='postgres')}, renaming their columns; a write in two steps "
            "returns them under the names its RETURNING gives, so the renames are not read"
        )
    for item in asked.expressions:
        if item.find(exp.AggFunc, exp.Window) is not None:
            raise PermissionError(
                f"[V006] the RETURNING of a write to {name!r} written in two steps holds "
                f"{item.sql(dialect='postgres')}, an aggregate or a window over the rows it "
                "writes; a write returns its rows one by one, so it returns no aggregate or "
                "window over all of them"
            )
    if not as_asked:
        return
    served = {
        _returned_name(e): e.this if isinstance(e, exp.Alias) else e for e in returning.expressions
    }
    for table in (t for item in asked.expressions for t in item.find_all(exp.Table)):
        if cte_in_scope(table) is not None:
            raise PermissionError(
                f"[V006] the RETURNING of a write to {name!r} reads {table.name!r}, a CTE of the "
                "statement; a write carried across sources by its keys returns what it reads of "
                "the rows it writes and its target's source, not a CTE"
            )

    def in_place(column: exp.Column) -> None:
        said = folded_identifier(column.this)
        if said not in served:
            raise PermissionError(f"[V003] Column {column.name!r} is not visible to this role")
        column.replace(exp.paren(served[said].copy()))

    def reads_rows(column: exp.Column) -> bool:
        if column.args.get("table") is not None:
            return relation_named(column) is rows
        for relation in relations_around(column):
            if relation is rows:
                return True
            given = relation_gives(relation, column, unregistered)
            if given:
                return False
            if given is None:
                raise PermissionError(
                    f"[V006] the RETURNING of a write to {name!r} reads {column.name!r}, and "
                    "which relation of it answers that name cannot be decided"
                )
        return False

    listed: list[exp.Expr] = []
    for at, item in enumerate(list(asked.expressions)):
        star = isinstance(item, exp.Star) or (
            isinstance(item, exp.Column)
            and isinstance(item.this, exp.Star)
            and relation_named(item) is rows
        )
        if star:
            listed.extend(e.copy() for e in returning.expressions)
            continue
        # A bare column is named as PostgreSQL names it, in its served, masked form too.
        said = (
            folded_identifier(item.this)
            if isinstance(item, exp.Column) and isinstance(item.this, exp.Identifier)
            else None
        )
        for column in list(item.find_all(exp.Column)):
            if isinstance(column.this, exp.Identifier) and reads_rows(column):
                in_place(column)
        value = asked.expressions[at]
        listed.append(exp.alias_(value, said, quoted=True) if said is not None else value)
    write.set("returning", exp.Returning(expressions=listed))


def _split(tree: exp.Expr, key: list[str] | None = None) -> TwoStepWrite:
    """``tree`` -- a governed write in the WITH-led form (:func:`leads_with_a_write`), or, given
    the target's ``key``, any governed UPDATE or DELETE -- as its two steps. ``key`` carries an
    UPDATE or DELETE that is not keyed by its key all the same (REQ-1366: a write whose statement
    or rules read another source's table has its keys read as a federated read). ``tree`` is not
    changed."""
    from provisa.compiler.cte_utils import ctes_read, lead_with
    from provisa.compiler.write_admission import WriteFormNotSupported, _target, the_write
    from provisa.core.domain_policy import KEY_MARK

    found = the_write(tree)  # pyright: ignore[reportArgumentType]  # sqlglot stub types Expr apart from Expression
    assert found is not None
    write = found.copy()
    if found is not tree:
        # The CTEs of the statement the write reads lead it, ahead of its own WITH.
        lead_with(write, ctes_read(found, tree.args["with_"]))
    led = write.args.get("with_")
    write.set("with_", None)
    keyed = f"{KEY_MARK}k"
    if isinstance(write, (exp.Update, exp.Delete)) and _reads(write, keyed):
        return _keyed(write, led, keyed)
    if key is not None and isinstance(write, (exp.Update, exp.Delete)):
        return _by_key(write, led, key)
    if led is None:
        return TwoStepWrite(write=write)
    source = write.args.get("expression")
    if isinstance(write, exp.Insert) and isinstance(source, exp.Query):
        # An INSERT ... SELECT reading the statement's CTEs reads them in its own SELECT.
        lead_with(source, led)
        return TwoStepWrite(write=write)
    if any(_reads(write, c.alias) for c in led.expressions):
        # A MERGE whose source is a CTE of the statement has no form without a leading WITH.
        raise WriteFormNotSupported(_target(write)[0].name, "with_write")
    return TwoStepWrite(write=write)


def _keyed(write: exp.Expr, led: exp.With | None, keyed: str) -> TwoStepWrite:
    """A keyed UPDATE or DELETE: its key read, and the write by key left once the key-set CTE
    and the key match are taken out."""
    matches: list[exp.Column] = []
    kept: list[exp.Expr] = []
    for term in _conjuncts(write.args.get("where")):
        if (
            isinstance(term, exp.EQ)
            and isinstance(term.this, exp.Column)
            and isinstance(term.expression, exp.Column)
            and term.expression.table == keyed
        ):
            matches.append(term.this)
        elif _reads(term, keyed):
            raise ValueError(
                f"a keyed write's WHERE reads its key set outside the key match: {term}"
            )
        else:
            kept.append(term)
    assert matches, "a keyed write matches its key set by key"
    _keeps_its_key(write, [c.name for c in matches])
    reader = write.copy()
    reader.set("with_", led)
    read, columns = key_select(reader, [c.name for c in matches])
    for arg in ("from_", "using", "joins"):
        write.set(arg, None)
    write.set("where", exp.Where(this=exp.and_(*kept)) if kept else None)
    return TwoStepWrite(write=write, read=read, key=matches, columns=columns)


def _keeps_its_key(write: exp.Expr, key: list[str]) -> None:
    """Refuse an UPDATE written in two steps, by its ``key``, that changes its key."""
    if not isinstance(write, exp.Update):
        return
    changed = {a.this.name for a in write.expressions if isinstance(a, exp.EQ)}
    moved = sorted(changed & set(key))
    if moved:
        # Written by key in batches, a row whose key one batch changes could be matched again
        # by the next (or fail half written on a unique key): the key is never changed in two steps.
        raise PermissionError(
            f"[V006] {write.this.name!r} is written in two steps, by its key, so a write "
            f"that reads beyond it may not change its key ({', '.join(moved)})"
        )


def _by_key(write: exp.Expr, led: exp.With | None, key: list[str]) -> TwoStepWrite:
    """An UPDATE or DELETE not keyed by stage 2, keyed by the target's ``key`` columns: its key
    read over the write's own WITH and WHERE (rules included), and the write by key, whose WHERE
    keeps the write's own."""
    _keeps_its_key(write, key)
    reader = write.copy()
    reader.set("with_", led)
    read, columns = key_select(reader, key)
    alias = write.this.alias_or_name
    for arg in ("from_", "using", "joins"):
        write.set(arg, None)
    return TwoStepWrite(
        write=write,
        read=read,
        key=[exp.column(k, table=alias, quoted=True) for k in key],
        columns=columns,
    )


#: The meta key of a value the write by key holds a column to, bound per statement (:func:`writes`).
_HELD = trusted_mark("provisa_held")  # REQ-039: keyed, as every trusted mark is
#: The prefix of the key read's name for a held column's value.
_HELD_PREFIX = "__held_"


def kept_where(
    two: TwoStepWrite, stays: Callable[[exp.Expr], bool], columns: Collection[str]
) -> None:
    """Take out of the write by key, in place, each term of its WHERE ``stays`` refuses (REQ-1366:
    a term reading a table of a source other than the target's, which the key read has applied
    and the target cannot read). Each of the target's ``columns`` such a term reads -- named by
    the target's alias, or bare -- is read with the keys and held on the live row by the write by
    key (compare-and-set): a row that no longer matches what the key read judged is not written.
    A column is found by its registered name however the term spells it
    (:func:`cte_utils.registered_spelling`): ``REGION`` unquoted is the column ``region``."""
    from provisa.compiler.cte_utils import folded_identifier, registered_spelling

    assert two.read is not None, "a write by key reads its keys first"
    alias = two.write.this.alias_or_name
    terms: list[exp.Expr] = []
    # The key needs no holding: the write by key matches it.
    key = {c.name for c in two.key}
    held: list[str] = []
    for term in _conjuncts(two.write.args.get("where")):
        if stays(term):
            terms.append(term)
            continue
        for column in term.find_all(exp.Column):
            qualifier = column.args.get("table")
            # A qualifier names the target as PostgreSQL reads it: ``O`` unquoted is ``o``.
            if (qualifier is not None and folded_identifier(qualifier) != alias) or not isinstance(
                column.this, exp.Identifier
            ):
                continue
            name = registered_spelling(column.this, columns)
            if name is not None and name not in key | set(held):
                held.append(name)
    for at, name in enumerate(held):
        two.read.select(
            exp.alias_(
                exp.column(name, table=alias, quoted=True), f"{_HELD_PREFIX}{name}", quoted=True
            ),
            copy=False,
        )
        value = exp.Placeholder()
        value.meta[_HELD] = at
        terms.append(
            exp.NullSafeEQ(this=exp.column(name, table=alias, quoted=True), expression=value)
        )
    two.held = held
    two.write.set("where", exp.Where(this=exp.and_(*terms)) if terms else None)


def _parameter(values: list[Any], value: Any) -> exp.Parameter:
    values.append(value)
    return exp.Parameter(this=exp.Literal.number(len(values)))


def writes(two: TwoStepWrite, rows: list[tuple] | None) -> list[tuple[exp.Expr, list[Any]]]:
    """The second step's statements, each with the values its ``$n`` bind: the write as it is
    when it needs no key read, else one for each set of new values and held values the key read's
    ``rows`` give (a DELETE: one for each set of held values), :data:`BATCH` keys a statement. A
    key read more than once is written once, with the first values read for it."""
    if two.read is None:
        return [(two.write.copy(), [])]
    assert rows is not None
    width = len(two.key)
    seen: set[tuple] = set()
    once: list[tuple] = []
    for row in rows:
        if tuple(row[:width]) not in seen:
            seen.add(tuple(row[:width]))
            once.append(row)
    sets = len(two.columns) if isinstance(two.write, exp.Update) else 0
    groups: dict[tuple, list[tuple]] = {}
    for row in once:
        held = tuple(row[width + sets :])
        assert len(held) == len(two.held), "the key read gives each held column's value"
        changes = tuple(zip(two.columns, row[width : width + sets], strict=True)) if sets else ()
        groups.setdefault((changes, held), []).append(row)
    statements: list[tuple[exp.Expr, list[Any]]] = []
    for (changes, held), grouped in groups.items():
        for at in range(0, len(grouped), BATCH):
            values: list[Any] = []
            statement = two.write.copy()
            for assignment, (_column, value) in zip(statement.expressions, changes, strict=True):
                assignment.set("expression", _parameter(values, value))
            for placeholder in list(statement.find_all(exp.Placeholder)):
                if _HELD in placeholder.meta:
                    placeholder.replace(_parameter(values, held[placeholder.meta[_HELD]]))
            batch = grouped[at : at + BATCH]
            if width == 1:
                match: exp.Expr = exp.In(
                    this=two.key[0].copy(),
                    expressions=[_parameter(values, row[0]) for row in batch],
                )
            else:
                match = exp.or_(
                    *(
                        exp.and_(
                            *(
                                exp.EQ(this=column.copy(), expression=_parameter(values, v))
                                for column, v in zip(two.key, row[:width], strict=True)
                            )
                        )
                        for row in batch
                    )
                )
            where = statement.args.get("where")
            terms = [exp.paren(match), *([where.this] if where is not None else [])]
            statement.set("where", exp.Where(this=exp.and_(*terms)))
            statements.append((statement, values))
    return statements
