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

The writes by key of a statement, and its query over the rows they return, are one transaction on
the target's source where its driver opens one (``DirectDriver.one_transaction``): a write or a
query that fails leaves nothing written, as it does in one statement. The key read is not part of
it: a row can change between the read and the writes. The second step carries
the grant's rows, the role's read row rule and its U or D rule in its WHERE, so it never writes a
row the role may not both read and write, whatever the first step read.

A statement that reads the rows the write returns (``WITH w AS (<write> RETURNING ..) SELECT ..
FROM w``) is answered as PostgreSQL answers it (lead decision 2026-12-19): a list of columns and
stars over ``w`` alone is the write's own RETURNING (:func:`_returns_as_asked`); any other query
over ``w`` -- a computed item, a filter, a grouping, an aggregate, a window, an order, a limit -- is
read in this process over the rows the write returned (:func:`answer`), each of them already in its
served, masked form and inside the role's row rules. A query that reads any relation besides ``w`` and
CTEs over it alone is refused by name (V006): its other rows are not here to read."""

# Requirements: REQ-039
from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field
from typing import Any

import sqlglot.expressions as exp

from provisa.codesource.mutations import BATCH, key_select
from provisa.core.domain_policy import trusted_mark


@dataclass
class RowsRead:
    """The statement's own query over the rows a write in two steps returns (:func:`answer`)."""

    #: The query, the write's CTE taken out of its WITH: ``name`` reads the rows written.
    query: exp.Query
    #: The name the query reads the rows written by (the write's CTE's).
    name: str
    #: The names of the columns of the rows written, in order, as the query reads them.
    columns: list[str]
    #: The key read's rows the query reads beside them, under the name of stage 2's key-set CTE
    #: (the columns of the relations an UPDATE ... FROM or DELETE ... USING reads beside its
    #: target, held there by key): the names of its columns the query reads, in order (the key
    #: read gives their values, :attr:`TwoStepWrite.brought`). Empty: it reads none.
    keys: list[str] = field(default_factory=list)
    #: The registered type of each of ``columns`` that is a column of the target as it is stored,
    #: by its name: what types it where the rows hold no value of it.
    types: dict[str, str] = field(default_factory=dict)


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
    #: The columns of stage 2's key-set CTE the statement's query reads beside the rows written
    #: (:attr:`RowsRead.keys`), in order: the key read gives each one's value after the new values.
    brought: list[str] = field(default_factory=list)
    #: The target columns the terms :func:`kept_where` took out read, in order: the key read gives
    #: each one's value after the brought ones, and the write by key holds the live row to it.
    held: list[str] = field(default_factory=list)
    #: The statement's query over the rows written, read over them in this process
    #: (:func:`answer`). None: what the write returns is the statement's answer.
    over: RowsRead | None = None

    @property
    def returned(self) -> list[str]:
        """The names of the columns the write returns (its served, masked RETURNING)."""
        returning = self.write.args.get("returning")
        return [_returned_name(e) for e in returning.expressions] if returning is not None else []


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


def split(
    tree: exp.Expr, key: list[str] | None = None, types: Mapping[str, str] | None = None
) -> TwoStepWrite:
    """:func:`_split`, the write returning what the statement asked for (REQ-1366, REQ-039): where
    ``tree`` reads the rows the write returns (``WITH .., <w> AS (<write> RETURNING <served>)
    SELECT .. FROM <w>``), a list of columns over ``<w>`` alone is what the write returns, and any
    other query over ``<w>`` is read over the rows it returns (:func:`_returns_as_asked`). ``types``: the
    target's columns' registered types, by their stored names. ``tree`` is not changed."""
    from provisa.compiler.write_admission import the_write

    found = the_write(tree)  # pyright: ignore[reportArgumentType]  # sqlglot stub types Expr apart from Expression
    two = _split(tree, key)
    if found is not None and found is not tree:
        _returns_as_asked(tree, found, two)
        if two.over is not None and types is not None:
            two.over.types = _stored_types(two.write.args["returning"], two.over.columns, types)
        check_over(two)
    return two


def _stored_types(
    returning: exp.Returning, columns: list[str], types: Mapping[str, str]
) -> dict[str, str]:
    """The registered type of each of ``columns``, the names ``returning``'s items are read by,
    that is a column of the target as it is stored: a masked or computed one has none."""
    values = [e.this if isinstance(e, exp.Alias) else e for e in returning.expressions]
    return {
        name: types[value.name]
        for name, value in zip(columns, values, strict=True)
        if isinstance(value, exp.Column) and value.name in types
    }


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
    column's name as PostgreSQL folds it (``RETURNING id`` is read as ``id``), else the name it
    gives what is computed (``RETURNING upper(id)`` is read as ``upper``)."""
    from provisa.compiler.cte_utils import folded_identifier
    from provisa.transpiler.function_macros import column_name

    if isinstance(item, exp.Alias):
        return item.alias
    if isinstance(item, exp.Column) and isinstance(item.this, exp.Identifier):
        return folded_identifier(item.this)
    return column_name(item)


def _plainly_read(item: exp.Expr) -> bool:
    """Whether ``item`` of a list is one column by its name, given another or not, or a star with
    nothing taken from it or put in it: all the write's own RETURNING may stand for. Anything else
    may read the row by a name that is not a column's -- ``COLUMNS(..)``, a star or the row itself
    inside an expression, a lambda's parameter -- and there it would read the base table's."""
    if isinstance(item, exp.Alias):
        return isinstance(item.this, exp.Column) and isinstance(item.this.this, exp.Identifier)
    star = item.this if isinstance(item, exp.Column) else item
    if isinstance(star, exp.Star):
        return not any(star.args.values())
    return isinstance(item, exp.Column) and isinstance(star, exp.Identifier)


def _name_items(query: exp.Expr) -> None:
    """Name, in place, each unnamed computed item of ``query``'s list as PostgreSQL names it: an
    engine names one by its text. One holding ``COLUMNS(..)`` may be several, each named by it."""
    from provisa.transpiler.function_macros import column_name

    if not isinstance(query, exp.Select):
        return
    for item in list(query.expressions):
        if _plainly_read(item) or isinstance(item, exp.Alias) or _is_star(item):
            continue
        if item.find(exp.Columns) is None:
            alias = exp.Alias(alias=exp.to_identifier(column_name(item), quoted=True))
            item.replace(alias)
            alias.set("this", item)


def _is_star(item: exp.Expr) -> bool:
    return isinstance(item.this if isinstance(item, exp.Column) else item, exp.Star)


def _returns_as_asked(tree: exp.Expr, found: exp.Expr, two: TwoStepWrite) -> None:
    """REQ-1366, REQ-039 (lead decision 2026-12-19: as PostgreSQL answers it): ``tree`` reads the
    rows ``found`` -- the write in its CTE, cut to ``two.write``, returning its served, masked
    columns -- returns. Where it reads them as a list of columns and stars (:func:`_plainly_read`)
    over the write's CTE alone (renamed by its alias or not), ``two.write`` returns that list in
    place, each column of the rows written in its served, masked form. A column of them the role is
    not served is refused (V003), as it is not there to read.

    Any other read of them -- a computed item (the write's own RETURNING reads the base table, so
    none is put there), a filter, a grouping, DISTINCT, an order, a limit, a set operation,
    a derived table, an aggregate or a window, a CTE over the write's, or no read of it at all --
    is the statement's own query, read in this process over the rows the write returns
    (``two.over``, :func:`answer`). A query that reads a relation besides the write's CTE and
    CTEs over it alone is refused by name (V006, :func:`_rows_read`)."""
    from provisa.compiler.cte_utils import (
        cte_in_scope,
        folded_identifier,
        relation_gives,
        relation_named,
        relations_around,
        unregistered,
    )
    from provisa.transpiler.function_macros import column_name

    write = two.write
    returning = write.args.get("returning")
    if returning is None:
        return
    name = _target_name(write)
    columns = _columns_read(found, returning)
    if not _reads_its_rows_alone(tree, found):
        two.over = _rows_read(tree, found, name, columns, two)
        return
    assert isinstance(tree, exp.Select)
    asked = tree.copy()
    rows = asked.args["from_"].this
    alias = rows.args.get("alias")
    renamed = list(alias.columns) if isinstance(alias, exp.TableAlias) else []
    if (
        len(renamed) > len(columns)
        or any(item.find(exp.AggFunc, exp.Window) is not None for item in asked.expressions)
        or any(
            cte_in_scope(t) is not None
            for item in asked.expressions
            for t in item.find_all(exp.Table)
        )
    ):
        # Over every row written at once, or reading a CTE of the statement: read over the rows.
        two.over = _rows_read(tree, found, name, columns, two)
        return
    names = columns
    # ``FROM w AS x(a, b)`` reads w's first columns as a and b (PostgreSQL), the rest as named.
    columns = [folded_identifier(c) for c in renamed] + columns[len(renamed) :]
    values = [e.this if isinstance(e, exp.Alias) else e for e in returning.expressions]
    served = dict(zip(columns, values, strict=True))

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

    in_the_write = all(_plainly_read(item) for item in asked.expressions)
    listed: list[exp.Expr] = []
    for at, item in enumerate(list(asked.expressions)):
        star = isinstance(item, exp.Star) or (
            isinstance(item, exp.Column)
            and isinstance(item.this, exp.Star)
            and relation_named(item) is rows
        )
        if star:
            # A computed item already read by the name PostgreSQL gives it is returned as it is.
            listed.extend(
                exp.alias_(value.copy(), column, quoted=True)
                if isinstance(value, exp.Column) or column != column_name(value)
                else value.copy()
                for column, value in zip(columns, values, strict=True)
            )
            continue
        # A bare column is named as PostgreSQL names it, in its served, masked form too.
        said = (
            folded_identifier(item.this)
            if isinstance(item, exp.Column) and isinstance(item.this, exp.Identifier)
            else None
        )
        for column in list(item.find_all(exp.Column)):
            qualified = column.args.get("table") is not None
            by_schema = column.args.get("db") is not None or column.args.get("catalog") is not None
            if by_schema or (qualified and relation_named(column) is None):
                # In the write's RETURNING a qualifier no relation answers is read as PostgreSQL
                # 18's row before or after the write, or as its target, and one named by its
                # schema (``sales.customer.c``) as the unaliased target: not there to read.
                raise PermissionError(
                    f"[V003] {column.sql('postgres')!r} names no relation by the name PostgreSQL "
                    "reads it by"
                )
            if isinstance(column.this, exp.Identifier) and reads_rows(column):
                in_place(column)
        value = asked.expressions[at]
        listed.append(exp.alias_(value, said, quoted=True) if said is not None else value)
    if not in_the_write:
        # Each of its columns is one the role reads: it is computed over the rows as served.
        two.over = _rows_read(tree, found, name, names, two)
        return
    write.set("returning", exp.Returning(expressions=listed))


def _target_name(write: exp.Expr) -> str:
    """The name of the table ``write`` writes: an INSERT's target stands in its column list
    (``INSERT INTO t (a, b)``, a Schema) where it has one."""
    target = write.this
    return (target.this if isinstance(target, exp.Schema) else target).name


def _columns_read(found: exp.Expr, returning: exp.Returning) -> list[str]:
    """The names the statement reads the columns of the rows ``found`` returns by, in order: its
    RETURNING's (:func:`_returned_name`), the first renamed by its CTE's column list where it
    has one (``WITH w(a, b) AS (..)``), as PostgreSQL names them."""
    from provisa.compiler.cte_utils import folded_identifier

    columns = [_returned_name(e) for e in returning.expressions]
    cte = found.parent
    assert isinstance(cte, exp.CTE), "a write read by its statement stands in a CTE"
    alias = cte.args.get("alias")
    renamed = (
        [folded_identifier(c) for c in alias.columns] if isinstance(alias, exp.TableAlias) else []
    )
    if len(renamed) > len(columns):
        raise PermissionError(
            f"[V006] the CTE {cte.alias!r} names {len(renamed)} columns; the write in it returns "
            f"{len(columns)}"
        )
    return renamed + columns[len(renamed) :]


def _within(node: exp.Expr, ancestor: exp.Expr) -> bool:
    parent = node.parent
    while parent is not None:
        if parent is ancestor:
            return True
        parent = parent.parent
    return False


def _rows_read(
    tree: exp.Expr, found: exp.Expr, name: str, columns: list[str], two: TwoStepWrite
) -> RowsRead:
    """``tree``'s query over the rows ``found``, the write in its CTE, returns: ``tree`` without
    the write's CTE, the CTEs it does not read, or the WITH where none is left, the write's CTE's
    name reading the rows written (:func:`answer`). Every relation it reads is the write's CTE or
    a CTE reading only that in turn: one that reads anything else -- a table, a view, a CTE over
    one -- is refused by name (V006), its rows not being here; so is a second write. Stage 2's
    key-set CTE, where the write is keyed by it, is the key read's rows: the columns of it the
    query reads are read with the keys (:func:`_bring`)."""
    from provisa.compiler.cte_utils import cte_in_scope, folded_identifier
    from provisa.core.domain_policy import KEY_MARK

    written = found.parent
    assert isinstance(written, exp.CTE)
    with_ = tree.args.get("with_")
    if not isinstance(tree, exp.Query) or not isinstance(with_, exp.With):
        raise PermissionError(
            f"[V006] a write to {name!r} written in two steps is read by a statement that is not "
            "a query over the rows it returns"
        )
    kept: list[exp.CTE] = []
    keyed: exp.CTE | None = None
    pending = [t for t in tree.find_all(exp.Table) if not _within(t, with_)]
    while pending:
        table = pending.pop()
        cte = cte_in_scope(table)
        if cte is written:
            continue
        if (
            cte is not None
            and cte.parent is with_
            and cte.alias == f"{KEY_MARK}k"
            and two.read is not None
        ):
            keyed = cte  # REQ-039: the key read's rows, read with the keys
            continue
        if cte is None:
            raise PermissionError(
                f"[V006] a write to {name!r} written in two steps is read over the rows it returns "
                f"alone; the statement reads {table.sql(dialect='postgres')} besides them"
            )
        if cte.parent is not with_ or any(cte is k for k in kept):
            continue
        if cte.this.find(exp.Insert, exp.Update, exp.Delete, exp.Merge) is not None:
            raise PermissionError(
                f"[V006] a write to {name!r} written in two steps is read by a statement holding "
                f"a second write, in {cte.alias!r}"
            )
        kept.append(cte)
        pending.extend(cte.this.find_all(exp.Table))
    at = [i for i, c in enumerate(with_.expressions) if any(c is k for k in kept)]
    query = tree.copy()
    _name_items(query)
    own = query.args["with_"]
    ctes = [own.expressions[i] for i in at]
    query.set(
        "with_",
        exp.With(expressions=ctes, recursive=own.args.get("recursive")) if ctes else None,
    )
    return RowsRead(
        query=query,
        name=folded_identifier(written.args["alias"].this),
        columns=columns,
        keys=[] if keyed is None else _bring(query, keyed.alias, two),
    )


def _bring(query: exp.Query, keyed: str, two: TwoStepWrite) -> list[str]:
    """The columns of stage 2's key-set CTE ``keyed`` that ``query`` reads, each read by the key
    read after the new values (:attr:`TwoStepWrite.brought`): what the relations an UPDATE ...
    FROM or DELETE ... USING reads beside its target give, governed there, of each row it keys.
    The query reads them joined to the rows written, by key, so none is answered for a row the
    write did not write."""
    assert two.read is not None
    for column in query.find_all(exp.Column):
        if column.table == keyed and column.name not in two.brought:
            two.brought.append(column.name)
    for name in two.brought:
        two.read.select(exp.column(name, table=keyed, quoted=True), copy=False)
    return list(two.brought)


def answer(
    two: TwoStepWrite, rows: list[tuple], params: list | None, keys: list[tuple] | None
) -> tuple[list[str], list[tuple]]:
    """The statement's answer, its column names and rows, over ``rows``, the rows the write
    returned: those rows, where the write's RETURNING is the answer; else the statement's query
    over them (``two.over``), read in this process with its ``$n`` bound to ``params``. ``keys``:
    the key read's rows (None where the write needs no key read), which give what the query reads
    of stage 2's key-set CTE (:attr:`RowsRead.keys`)."""
    if two.over is None:
        return two.returned, rows
    from provisa.security.source_errors import source_errors

    # The rows are the source's: an error over them is told as a source's is, with no value.
    with source_errors(of_a_role=True):
        return _read_over(two.over, rows, params, _brought_rows(two, keys))


def _brought_rows(two: TwoStepWrite, keys: list[tuple] | None) -> list[tuple]:
    """The values of :attr:`TwoStepWrite.brought` in ``keys``, the key read's rows: one row a key,
    the first read for it, as :func:`writes` writes it."""
    if not two.brought:
        return []
    assert keys is not None, "a query reading the key-set CTE is answered with the key read's rows"
    width = len(two.key)
    start = width + (len(two.columns) if isinstance(two.write, exp.Update) else 0)
    seen: set[tuple] = set()
    out: list[tuple] = []
    for row in keys:
        if tuple(row[:width]) in seen:
            continue
        seen.add(tuple(row[:width]))
        out.append(tuple(row[start : start + len(two.brought)]))
    return out


def check_over(two: TwoStepWrite) -> None:
    """Refuse by name (V006), before anything is written, a statement whose query over the rows
    the write returns cannot be read over them: a column they do not have, a function the reader
    lacks. It is read over no rows, each of its columns and parameters of no type yet."""
    if two.over is None:
        return
    import duckdb

    try:
        _read_over(two.over, [], None, [], unbound=True)
    except duckdb.Error as refused:
        raise PermissionError(
            f"[V006] the statement's query over the rows a write to {_target_name(two.write)!r} "
            f"written in two steps returns cannot be read over them: {refused}"
        ) from refused


def check_values(two: TwoStepWrite, params: list | None) -> None:
    """Refuse, before anything is written, a statement whose query over the rows the write returns
    cannot be read with the values its ``$n`` bind: one not given, or of a type the reader does not
    hold or the query does not take. It is read with them over no rows, an error told as one over
    the rows is (:func:`answer`); one a row alone meets is met there."""
    if two.over is None or two.over.query.find(exp.Parameter) is None:
        return
    from provisa.security.source_errors import source_errors

    with source_errors(of_a_role=True):
        _read_over(two.over, [], params, [])


#: What asks who the session's user is, and which database and schema it is in, by its name.
_USERS: dict[type[exp.Expr], str] = {
    exp.CurrentUser: "current_user",
    exp.SessionUser: "session_user",
    exp.CurrentRole: "current_role",
}
_PLACES: dict[type[exp.Expr], str] = {
    exp.CurrentSchema: "current_schema",
    exp.CurrentDatabase: "current_database",
    exp.CurrentCatalog: "current_catalog",
}
#: The user's names sqlglot reads as a column: PostgreSQL reads one as a column only where it is
#: quoted or qualified.
_USER_COLUMNS = frozenset({"user", "current_role"})


def _session_names(query: exp.Expr, *, users: bool) -> list[str]:
    """The names ``query`` asks its session's database and schema by, and, with ``users``, its
    user. A call qualified by ``pg_catalog`` is one sqlglot does not know, read by its name."""
    kinds = {**_PLACES, **_USERS} if users else _PLACES
    names: list[str] = []
    for node in query.walk():
        if type(node) in kinds:
            names.append(kinds[type(node)])
        elif isinstance(node, exp.Anonymous) and node.name.lower() in _PLACES.values():
            names.append(node.name.lower())
    return names


def _user_columns(query: exp.Expr) -> list[str]:
    """The names of :data:`_USER_COLUMNS` ``query`` asks its session's user by."""
    return [
        column.name.lower()
        for column in query.find_all(exp.Column)
        if column.args.get("table") is None
        and isinstance(column.this, exp.Identifier)
        and not column.this.quoted
        and column.name.lower() in _USER_COLUMNS
    ]


def refuse_session_user(
    two: TwoStepWrite, asked: exp.Expr, *, across: bool, own_user: bool
) -> None:
    """Refuse by name (V006) a write that asks who the session's user is, or which database or
    schema it is in, where its source is not what answers: in the query over the rows it returns,
    read in this process, and, ``across`` sources, in its key read, which the engine reads: each
    would be told its own. ``own_user``: the source names its user as those do (a DuckDB source),
    so the user is not refused.

    ``asked`` is the statement before governance. The key read holds the row rules and masks too:
    a name they alone ask is not told, nor that they ask one."""
    target = _target_name(two.write)
    told: list[str] = []
    if two.over is not None:
        # The statement's own query: no row rule or mask stands in it.
        told = _session_names(two.over.query, users=not own_user)
        if not own_user:
            told += _user_columns(two.over.query)
    read: list[str] = []
    if across and two.read is not None:
        read = _session_names(two.read, users=not own_user)
        written = set(_session_names(asked, users=not own_user))
        told += [name for name in read if name in written]
    if told:
        raise PermissionError(
            f"[V006] a write to {target!r} written in two steps reads {told[0]} where its source "
            "does not answer it"
        )
    if read:
        raise PermissionError(
            f"[V006] a write to {target!r} that reads another source cannot be carried across "
            "sources for this role"
        )


def _value(value: Any) -> exp.Expr:
    """``value``, one a ``$n`` binds, as the query over the rows written reads it."""
    from datetime import timedelta
    from uuid import UUID

    from dateutil.relativedelta import relativedelta

    from provisa.compiler.sql_literals import literal_expr

    if isinstance(value, UUID):
        return exp.cast(exp.Literal.string(str(value)), exp.DataType.build(exp.DType.UUID))
    if isinstance(value, (timedelta, relativedelta)):
        return literal_expr(value)
    try:
        return exp.convert(value)
    except ValueError as refused:
        raise PermissionError(
            f"[V006] a {type(value).__name__} value cannot be read over the rows a write in two "
            "steps returns"
        ) from refused


def _read_over(
    over: RowsRead,
    rows: list[tuple],
    params: list | None,
    keys: list[tuple],
    *,
    unbound: bool = False,
) -> tuple[list[str], list[tuple]]:
    """``over``'s query read over ``rows`` in an in-memory DuckDB of this process, under the
    deployment's cap (core.engine_memory), and ``keys``, the values of :attr:`RowsRead.keys`, under
    the key-set CTE's name. ``params``: the values its ``$n`` bind, None where the statement was
    given none. ``unbound`` reads each ``$n`` as NULL: the query is only being checked, before its
    values are known (:func:`check_over`)."""
    import pyarrow as pa

    from provisa.compiler.params import ParametersDoNotFit
    from provisa.core.catalog_types import column_arrow_type
    from provisa.core.engine_memory import connect
    from provisa.transpiler.transpile import duckdb_lowered, written

    given = params or []
    query = over.query.copy()
    for node in list(query.find_all(exp.Parameter)):
        if unbound:
            node.replace(exp.null())
            continue
        number = int(node.name)
        if not 1 <= number <= len(given):
            raise ParametersDoNotFit(
                f"placeholder ${number} has no value ({len(given)} value(s) were sent)"
            )
        node.replace(_value(given[number - 1]))
    arrays = []
    for at, column in enumerate(over.columns):
        values = pa.array([row[at] for row in rows])
        stored = column_arrow_type(over.types.get(column))
        # No value to type the column by: its registered type, which its functions are chosen by.
        typed = pa.types.is_null(values.type) and stored is not None
        arrays.append(values.cast(stored) if typed else values)
    table = pa.Table.from_arrays(arrays, names=over.columns)
    con = connect()
    try:
        con.register(over.name, table)
        if over.keys:
            from provisa.core.domain_policy import KEY_MARK

            brought = pa.Table.from_arrays(
                [pa.array([row[at] for row in keys]) for at in range(len(over.keys))],
                names=over.keys,
            )
            con.register(f"{KEY_MARK}k", brought)
        # REQ-913: the one render of the lowered tree, for this process's DuckDB.
        cursor = con.execute(written(duckdb_lowered(query, generated=False), "duckdb"))
        names = [d[0] for d in cursor.description or []]
        return names, [tuple(r) for r in cursor.fetchall()]
    finally:
        con.close()


def _split(tree: exp.Expr, key: list[str] | None = None) -> TwoStepWrite:
    """``tree`` -- a governed write in the WITH-led form (:func:`leads_with_a_write`), or, given
    the target's ``key``, any governed UPDATE or DELETE -- as its two steps. ``key`` carries an
    UPDATE or DELETE that is not keyed by its key all the same (REQ-1366: a write whose statement
    or rules read another source's table has its keys read as a federated read). ``tree`` is not
    changed."""
    from provisa.compiler.cte_utils import ctes_read, lead_with
    from provisa.compiler.write_admission import (
        WriteFormNotSupported,
        _target,
        refuse_row_bounds,
        the_write,
    )
    from provisa.core.domain_policy import KEY_MARK

    found = the_write(tree)  # pyright: ignore[reportArgumentType]  # sqlglot stub types Expr apart from Expression
    assert found is not None
    write = found.copy()
    if found is not tree:
        # The CTEs of the statement the write reads lead it, ahead of its own WITH.
        lead_with(write, ctes_read(found, tree.args["with_"]))
    led = write.args.get("with_")
    write.set("with_", None)
    if isinstance(write, (exp.Update, exp.Delete)):
        # A rule of the grant reads another source: written by key, a LIMIT would bound each step.
        refuse_row_bounds(write, frozenset())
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


def writes(
    two: TwoStepWrite, rows: list[tuple] | None, params: list | None = None
) -> list[tuple[exp.Expr, list[Any]]]:
    """The second step's statements, each with the values its ``$n`` bind: the write as it is
    when it needs no key read, else one for each set of new values and held values the key read's
    ``rows`` give (a DELETE: one for each set of held values), :data:`BATCH` keys a statement. A
    key read more than once is written once, with the first values read for it.

    ``params``: the values the statement's own ``$n`` bind. A write by key keeps the statement's
    WHERE and RETURNING, so it binds those they name first, and what was read after them."""
    from provisa.codesource.columns_stage import own_params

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
        held = tuple(row[width + sets + len(two.brought) :])
        assert len(held) == len(two.held), "the key read gives each held column's value"
        changes = tuple(zip(two.columns, row[width : width + sets], strict=True)) if sets else ()
        groups.setdefault((changes, held), []).append(row)
    template = two.write.copy()
    if sets:
        # What the SET computes was read with the keys: its own parameters go with it.
        for assignment in template.expressions:
            assignment.set("expression", exp.null())
    template, own = own_params(template, params or [])
    statements: list[tuple[exp.Expr, list[Any]]] = []
    for (changes, held), grouped in groups.items():
        for at in range(0, len(grouped), BATCH):
            values: list[Any] = list(own)
            statement = template.copy()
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
