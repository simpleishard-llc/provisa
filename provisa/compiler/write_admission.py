# Copyright (c) 2026 Kenneth Stott
# Canary: 6f1a8c35-2d94-4b70-a5e3-9c0b7d4e1f26
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""One admission for every data write.

An ``INSERT``, ``UPDATE``, ``DELETE``, ``MERGE`` or ``TRUNCATE`` is admitted in the governance
stage of the one pipeline — the stage a read's row filter and masks are applied in — so every
surface that lowers to SQL gets the same answer. It is admitted by the role's write grant on the
table for the operation (REQ-2074), in this order:

1. **The right.** The role holds ``write`` (REQ-868).
2. **The grant.** The role holds a grant for the operation on the table: an INSERT an insert
   grant, an UPDATE an update grant, a DELETE a delete grant, a TRUNCATE a delete grant over
   every row, a MERGE both an insert and an update grant over every row, an INSERT ... ON
   CONFLICT DO UPDATE or ON DUPLICATE KEY UPDATE an update grant over every row too, an INSERT
   OR REPLACE an update and a delete grant over every row too.
3. **The columns.** Every column an INSERT lists (all of the table's when it lists none) or an
   UPDATE sets is one the grant names; whether the role can read it is not consulted. A column
   the grant presets is the grant's to set: the statement may not supply it, and the grant's
   value (a session variable, a literal, or the time of the write) is added to the statement.
4. **The rows it may touch.** The grant's rows predicate is ANDed into the WHERE of an UPDATE
   or DELETE, and beside it the role's read row rule (REQ-039: a write reaches only rows the
   role may read) and its U rule into an UPDATE and its D rule into a DELETE (REQ-2188). A rule
   only narrows: it is read after the grant, so it gives nothing to a role holding no grant for
   the operation, and a role with no rule for a right is not narrowed. A MERGE that deletes
   (a WHEN ... THEN DELETE) needs the delete grant too, and those three join each such WHEN's
   condition over the target row, as they join a DELETE's WHERE; one that reads another table
   cannot stand there and is refused. A TRUNCATE, a MERGE's insert and update, an
   ``INSERT OR REPLACE`` and the update of an INSERT in conflict cannot carry a predicate, so a
   role whose reads are narrowed is refused them.
5. **The rows it leaves behind.** An INSERT's rows, and the new values of an UPDATE that sets a
   column the grant's check reads, are checked against the check before anything is sent to a
   source: the supplied values are put in the check's place for those columns and the resulting
   constant predicate is evaluated in this process, with no round trip and no write. The answer
   given here decides admission; the source is not consulted, so where the source would compare
   differently (a case-insensitive collation, an implicit cast) the write is admitted or refused
   by this answer. A value supplied for an inet, a cidr or a macaddr is compared as an address,
   not as its text (``address_values``, REQ-2171); a test of one that is not evaluated here
   refuses the write where the answer needs it, and not where the rest of the check gives it.

A form that changes more than the operation it is written as (``INSERT OVERWRITE``, ``TRUNCATE ...
CASCADE`` and the like: ``_FORMS_NOT_SERVED``) is served to no role: it is refused before any of
these, naming the form to use instead. So is a write holding any part that is not known here
(``_KNOWN_PARTS``).

A grant that states no rows or check takes the role's read row filter on the table: a role
writes the rows it reads unless its grant says otherwise. ``TRUE`` is every row.

   Never admitted on doubt. Whatever cannot be decided here is refused by name: an
   ``INSERT … SELECT``, a MERGE, a value that is neither a literal nor a bound parameter, a
   filter that reads a column the statement does not supply or another table, a filter using a
   function or operator the evaluator does not have, a comparison it cannot make between the
   supplied types, and any error while evaluating. A statement is never rewritten to change
   only some of the rows it matched.

Nothing is written first and checked afterwards."""

from __future__ import annotations


from typing import TYPE_CHECKING

import sqlglot.expressions as exp

from provisa.compiler.address_values import (
    AddressUndecided,
    AddressUnreadable,
    addresses_keyed,
    answers,
    is_address,
    supplied_address,
)
from provisa.compiler.cte_utils import (
    folded_identifier,
    names_a_cte_in_scope,
    registered_spelling,
)
from provisa.compiler.definitions import NotAvailableHere

from provisa.compiler.rls import (
    Rule,
    _qualified_predicate,
    all_of,
    own_relations_reserved,
    refuse_row_shadowed,
    any_of,
    cast_session_terms,
    every_row,
)
from provisa.core.domain_policy import trusted_mark
from provisa.core.pg_data_type import pg_data_type
from provisa.core.session_terms import resolve_session_terms
from provisa.security.mutation_authz import ColumnNotWritable

if TYPE_CHECKING:
    from provisa.compiler.stage2 import GovernanceContext

# REQ-1942: TRUNCATE is a mutation too, run as itself -- never rewritten to a DELETE.
WRITES = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.TruncateTable)


class WriteNotAdmitted(PermissionError):
    """A data write the role's rights, or its row filter, do not admit."""


class ViewTakesNoWrite(PermissionError):  # REQ-1157
    """A data write to a view, which is query-only whatever the role holds."""


class WriteNotSupported(NotAvailableHere):
    """A data write the table's source cannot take (executor/write_capability.py) — refused
    whatever the role holds, naming the table and the operation."""

    def __init__(self, table: str, operation: str, limit: str | None = None) -> None:
        self.table = table
        self.operation = operation
        # REQ-2272: where the table's format decides its writes, the refusal names it.
        why = "its source cannot carry it" if limit is None else f"it is {limit}"
        super().__init__(f"{table!r} does not take {operation.upper()}: {why}")


class ReturningNotSupported(NotAvailableHere):
    """A write with a ``RETURNING`` clause on a table whose write route cannot return the rows it
    wrote (executor/write_capability.py) — refused whatever the role holds, naming the table."""

    def __init__(self, table: str) -> None:
        self.table = table
        super().__init__(
            f"{table!r} does not take RETURNING: its source is written through a server that "
            "does not return the rows it writes"
        )


class WriteFormNotSupported(NotAvailableHere):
    """A write in a statement form the table's write route does not carry
    (executor/write_capability.py) — refused whatever the role holds, naming the table and the
    form."""

    def __init__(self, table: str, form: str) -> None:
        self.table = table
        self.form = form
        super().__init__(
            f"{table!r} does not take {_FORM_NAMES[form]}: its source is written one plain "
            "INSERT, UPDATE or DELETE at a time"
        )


class WriteFormNotServed(WriteFormNotSupported):
    """A write in a form served to no role, on any table: it changes rows its operation's grant
    says nothing of. Refused whatever the role holds, naming what to use instead."""

    def __init__(self, table: str, form: str) -> None:
        self.table = table
        self.form = form
        said, why = _FORMS_NOT_SERVED[form]
        NotAvailableHere.__init__(self, f"{table!r} does not take {said}: {why}")


_USE_CONFLICT = "it replaces rows the table holds. Use INSERT ... ON CONFLICT (...) DO UPDATE"
_USE_DELETE = "it removes rows the table holds. Use DELETE, then INSERT"
_FORMS_NOT_SERVED = {
    "overwrite": ("INSERT OVERWRITE", _USE_DELETE),
    "replace_where": ("INSERT ... REPLACE WHERE", _USE_DELETE),
    "replace_using": ("INSERT ... REPLACE USING", _USE_DELETE),
    "conflict_replace": ("INSERT ... ON CONFLICT REPLACE", _USE_CONFLICT),
    "conflict_action": (
        "INSERT ... ON CONFLICT with any other action",
        "it says neither DO NOTHING nor DO UPDATE. Use INSERT ... ON CONFLICT DO NOTHING, or "
        "INSERT ... ON CONFLICT (...) DO UPDATE",
    ),
    "partition_value": (
        "INSERT ... PARTITION (column = value)",
        "it gives a column's value outside the rows. Use INSERT with the column in its list and "
        "the value in each row",
    ),
    "delete_tables": (
        "DELETE naming its tables before FROM",
        "a DELETE removes the rows of one table. Use DELETE FROM on each table",
    ),
    "target_join": (
        "a table joined to the one it writes",
        "which rows it writes would not be read from the join. Use UPDATE ... FROM or DELETE ... "
        "USING, with the join's condition in WHERE",
    ),
    "truncate_cascade": (
        "TRUNCATE ... CASCADE",
        "it empties the tables that refer to it too. Use DELETE on each table, the ones that "
        "refer to it first",
    ),
    "unknown_insert": (
        "this form of INSERT",
        "it holds a clause that is not served. Use INSERT INTO ... VALUES or INSERT INTO ... SELECT",
    ),
    "unknown_update": (
        "this form of UPDATE",
        "it holds a clause that is not served. Use UPDATE ... SET ... WHERE",
    ),
    "unknown_delete": (
        "this form of DELETE",
        "it holds a clause that is not served. Use DELETE FROM ... WHERE",
    ),
    "unknown_merge": (
        "this form of MERGE",
        "it holds a clause that is not served. Use MERGE INTO ... USING ... ON ... WHEN ... THEN "
        "INSERT, UPDATE, DELETE or DO NOTHING",
    ),
    "unknown_truncatetable": (
        "this form of TRUNCATE",
        "it holds a clause that is not served. Use TRUNCATE TABLE, or DELETE FROM ... WHERE",
    ),
}

#: REQ-2074: the parts of a parsed write that admission knows. A write is judged by the grant for
#: its operation, which says nothing of a part admission has not read, so a write holding any
#: other part is refused (:func:`form_not_served`): a clause the parser learns is not served
#: until it is known here.
_KNOWN_PARTS: dict[type[exp.Expression], frozenset[str]] = {
    exp.Insert: frozenset(
        "with_ this expression conflict returning alternative ignore by_name default settings".split()
    ),
    exp.Update: frozenset("with_ this expressions from_ where returning order limit".split()),
    exp.Delete: frozenset("with_ this using where returning order limit".split()),
    exp.Merge: frozenset("with_ this using on using_cond whens returning".split()),
    exp.TruncateTable: frozenset("expressions exists only identity option partition".split()),
    exp.OnConflict: frozenset(
        "duplicate action expressions conflict_keys constraint index_predicate where".split()
    ),
    exp.When: frozenset("matched source condition then".split()),
    exp.Returning: frozenset({"expressions"}),
    exp.Schema: frozenset({"this", "expressions"}),
    exp.Table: frozenset("this db catalog alias only hints partition".split()),
    # ``UPDATE t PARTITION (p0)`` is read as an alias with columns: a write's target has none.
    exp.TableAlias: frozenset({"this"}),
}
#: What a WHEN clause of a MERGE does, where it is no INSERT or UPDATE.
_WHEN_ACTIONS = ("DELETE", "DO NOTHING")
_WHEN_WRITES: dict[type[exp.Expression], frozenset[str]] = {
    exp.Insert: frozenset({"this", "expression", "where"}),
    exp.Update: frozenset({"expressions", "where"}),
}


def _parts(node: exp.Expression) -> set[str]:
    """The parts ``node`` holds. The parser sets one it did not read to None, False or nothing."""
    return {part for part, held in node.args.items() if held}


def _said_word(node: exp.Expression, part: str) -> str:
    """The word or words an option says, in upper case: the parser keeps them as written."""
    held = node.args.get(part)
    return (held.name if isinstance(held, exp.Expression) else str(held or "")).upper()


def _conflict_not_served(conflict: exp.Expression) -> str | None:
    action = _said_word(conflict, "action")
    if action == "REPLACE":
        return "conflict_replace"
    if conflict.args.get("duplicate"):
        return None if action == "UPDATE" else "conflict_action"
    return None if action in ("DO NOTHING", "DO UPDATE") else "conflict_action"


def _conflict_update(tree: exp.Insert) -> str | None:
    """The form by which an INSERT updates the row it is in conflict with, or None."""
    conflict = tree.args.get("conflict")
    if conflict is None or _said_word(conflict, "action") not in ("UPDATE", "DO UPDATE"):
        return None
    duplicate = conflict.args.get("duplicate")
    return "INSERT ... ON DUPLICATE KEY UPDATE" if duplicate else "INSERT ... ON CONFLICT DO UPDATE"


def _insert_not_served(tree: exp.Insert) -> str | None:
    if tree.args.get("overwrite"):
        return "overwrite"
    if tree.args.get("where") is not None:
        return "replace_where"
    if tree.args.get("using"):
        return "replace_using"
    alternative = _said_word(tree, "alternative")
    if alternative not in ("", "REPLACE", "IGNORE", "ABORT", "FAIL", "ROLLBACK"):
        return "unknown_insert"
    if tree.args.get("by_name") and not isinstance(tree.args.get("expression"), exp.Query):
        return "unknown_insert"  # rows given as VALUES have no names to go by
    conflict = tree.args.get("conflict")
    return _conflict_not_served(conflict) if conflict is not None else None


def _targets(tree: exp.Expression) -> list[exp.Expression]:
    """Each node of ``tree`` that names what it writes: its table, the columns listed with it and
    the table's alias."""
    named = tree.expressions if isinstance(tree, exp.TruncateTable) else [tree.this]
    nodes: list[exp.Expression] = []
    for node in named:
        if isinstance(node, exp.Schema):
            nodes.append(node)
            node = node.this
        if isinstance(node, exp.Table):
            nodes.append(node)
            alias = node.args.get("alias")
            if isinstance(alias, exp.TableAlias):
                nodes.append(alias)
    return nodes


def _partition_not_served(tree: exp.Expression) -> str | None:
    """A PARTITION on the target of an INSERT names partitions; one that gives a column its value
    writes a column the statement does not list. No other write names one there."""
    for table in _targets(tree):
        partition = table.args.get("partition")
        if partition is None:
            continue
        if not isinstance(tree, exp.Insert):
            return f"unknown_{tree.key}"
        if not all(isinstance(e, exp.Column) for e in partition.expressions):
            return "partition_value"
    return None


def _whens_not_served(tree: exp.Merge) -> bool:
    """Whether a WHEN of the MERGE holds a part, or does a thing, that is not known."""
    whens = tree.args.get("whens")
    for when in whens.expressions if whens is not None else []:
        then = when.args.get("then")
        known = _WHEN_WRITES.get(type(then))
        if known is None:
            if not isinstance(then, exp.Var) or then.name.upper() not in _WHEN_ACTIONS:
                return True
        elif _parts(then) - known:
            return True
        if _parts(when) - _KNOWN_PARTS[exp.When]:
            return True
    return False


def form_not_served(tree: exp.Expression) -> str | None:
    """The form of ``tree`` that is served to no role (``_FORMS_NOT_SERVED``), or None. Those
    with a form to use in their place are told apart; past them, a write is served only when
    every part of it is one admission knows (``_KNOWN_PARTS``)."""
    unknown = f"unknown_{tree.key}"
    if isinstance(tree, exp.Insert):
        named = _insert_not_served(tree)
    elif isinstance(tree, exp.Delete):
        named = "delete_tables" if tree.args.get("tables") else None
    elif isinstance(tree, exp.TruncateTable):
        option = _said_word(tree, "option")
        named = "truncate_cascade" if option == "CASCADE" else None
        if named is None and option not in ("", "RESTRICT"):
            named = unknown
    elif isinstance(tree, exp.Merge):
        named = unknown if _whens_not_served(tree) else None
    else:
        named = None
    if named is None:
        named = _partition_not_served(tree)
    if named is None and any(node.args.get("joins") for node in _targets(tree)):
        named = "target_join"
    if named is not None:
        return named
    held = [tree, *_targets(tree)]
    held += [n for n in (tree.args.get("conflict"), tree.args.get("returning")) if n is not None]
    if any(_parts(node) - _KNOWN_PARTS[type(node)] for node in held):
        return unknown
    sets = tree if isinstance(tree, exp.Update) else tree.args.get("conflict")
    if sets is not None and not all(isinstance(e, exp.EQ) for e in sets.expressions):
        return unknown  # a SET item that sets no column to a value: no grant is asked for it
    return None


_FORM_NAMES = {
    "on_conflict": "INSERT ... ON CONFLICT",
    "update_from": "UPDATE ... FROM",
    "delete_using": "DELETE ... USING",
    "merge": "MERGE",
    "truncate": "TRUNCATE",
    "with_write": "a write led by WITH",
}


def write_form(tree: exp.Expression) -> str | None:
    """The form of ``tree`` beyond a plain INSERT, UPDATE or DELETE, or None when it is plain."""
    if isinstance(tree, exp.Merge):
        return "merge"
    if isinstance(tree, exp.TruncateTable):
        return "truncate"
    if isinstance(tree, exp.Insert) and tree.args.get("conflict"):
        return "on_conflict"
    if isinstance(tree, exp.Update) and tree.args.get("from_"):
        return "update_from"
    if isinstance(tree, exp.Delete) and tree.args.get("using"):
        return "delete_using"
    return None


class WritePartNotCarried(WriteFormNotSupported):
    """An UPDATE or DELETE holding a part that is not carried to its source: refused by name, on
    any table and whatever the role holds. Sent without that part it would write other rows."""

    def __init__(self, table: str, kind: str, part: str) -> None:
        self.table = table
        self.form = part
        clause = "FROM" if kind == "UPDATE" else "USING"
        said = part if part in _SAID_ALONE else f"this form of {kind}, with {part}"
        NotAvailableHere.__init__(
            self,
            f"{table!r} does not take {said}: name the rows it writes in its WHERE, or "
            f"in a query in its {clause}, {clause} (SELECT ...) AS k WHERE ...",
        )


#: What an UPDATE or DELETE is governed and sent with, by its argument, and what the table it
#: writes is named with. A hint or an option names no row.
_CARRIED = frozenset(
    {"with_", "this", "expressions", "from_", "using", "where", "returning", "hint", "options"}
)
_TARGET_CARRIED = frozenset({"this", "db", "catalog", "alias"})
#: Any other part, as a refusal names it; one not listed is named by its argument.
_PARTS = {
    "joins": "a table joined to the one it writes",
    "tables": "DELETE naming its tables before FROM",
    "order": "ORDER BY",
    "limit": "LIMIT",
    "only": "ONLY",
    "sample": "TABLESAMPLE",
    "version": "AS OF",
    "pivots": "PIVOT",
}
#: The parts whose name says the statement too.
_SAID_ALONE = frozenset({_PARTS["joins"], _PARTS["tables"]})
#: What a table a write reads is sent with; a hint names no row.
_READ_CARRIED = _TARGET_CARRIED | {"joins", "laterals", "hints"}


def _bounds_rows(name: str, value: object) -> bool:
    """Whether ``value`` is an ORDER BY or a LIMIT, which some sources' UPDATE and DELETE take: the
    source is not known here (``stage2.refuse_row_bounds`` judges it by the table)."""
    return name == "order" or (type(value) is exp.Limit and not value.args.get("offset"))


def refuse_row_bounds(write: exp.Update | exp.Delete, taken: frozenset[str]) -> None:
    """Raise :class:`WritePartNotCarried` where ``write``, an UPDATE or DELETE, holds an ORDER BY or
    a LIMIT that is not among ``taken``."""
    for name in ("order", "limit"):
        if write.args.get(name) and name not in taken:
            raise WritePartNotCarried(write.this.name, _kind(write), _PARTS[name])


def refuse_uncarried(write: exp.Expr) -> None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Raise :class:`WritePartNotCarried` where ``write``, an UPDATE or DELETE, holds a part that
    does not reach its source as it is written. What is carried is listed; all else is refused, so
    a part the parser learns to read is refused until it is carried. Any other statement passes."""
    if not isinstance(write, (exp.Update, exp.Delete)) or not isinstance(write.this, exp.Table):
        return  # a MERGE's WHEN ... THEN UPDATE names no table
    target = write.this
    held = [
        name
        for name, value in write.args.items()
        if value and name not in _CARRIED and not _bounds_rows(name, value)
    ]
    held += [n for n, value in target.args.items() if value and n not in _TARGET_CARRIED]
    parts = [_PARTS.get(name, name.upper()) for name in held]
    alias = target.args.get("alias")
    if isinstance(alias, exp.TableAlias) and alias.columns:
        # PARTITION (p0) is read as an alias that lists columns.
        parts.append("PARTITION, or a list of columns, after the table it writes")
    from_ = write.args.get("from_")
    beside = [from_.this] if from_ is not None else list(write.args.get("using") or [])
    joins = [join for item in beside for join in item.args.get("joins") or []]
    if any(join.side in ("RIGHT", "FULL") or join.method == "NATURAL" for join in joins):
        # They are read joined to the target (stage2._keyed_write), whose rows these would match.
        parts.append(f"a RIGHT, FULL or NATURAL join in its {'FROM' if from_ else 'USING'}")
    if parts:
        raise WritePartNotCarried(target.name, _kind(write), parts[0])


def refuse_reads_uncarried(tree: exp.Expr) -> None:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """Raise :class:`WritePartNotCarried` where ``tree`` holds an UPDATE, DELETE or MERGE and names
    a table with a part that does not reach the source: read without its ONLY or its AS OF, the
    table matches more rows, and those are written. Asked of a statement as it is written."""
    writes = [w for w in _writes(tree) if isinstance(w, (exp.Update, exp.Delete, exp.Merge))]
    if not writes:
        return
    for table in tree.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            continue  # a function's rows, not a table's
        held = [n for n, value in table.args.items() if value and n not in _READ_CARRIED]
        parts = [_PARTS.get(name, name.upper()) for name in held]
        alias = table.args.get("alias")
        if (
            isinstance(alias, exp.TableAlias)
            and alias.columns
            and not names_a_cte_in_scope(table)  # renames the statement's own rows: carried
        ):
            parts.append("PARTITION, or a list of columns, after its name")
        if parts:
            target = writes[0].this
            raise WritePartNotCarried(
                target.name, _kind(writes[0]), f"{parts[0]} on {table.name!r}"
            )


WRITE_OPS: tuple[str, ...] = ("insert", "update", "delete")
_OPERATIONS = {
    "INSERT": ("insert",),
    "UPDATE": ("update",),
    "DELETE": ("delete",),
    "TRUNCATETABLE": ("delete",),  # it removes rows, as DELETE does
}


def require_write_op(gov: "GovernanceContext", table_id: int, name: str, kind: str) -> None:
    """Refuse ``kind`` (INSERT, UPDATE, DELETE, MERGE) on a table whose source cannot take it. A
    MERGE needs every operation it may perform; a table whose capability is unknown takes none."""
    offered = gov.write_ops.get(table_id, frozenset())
    needed = _OPERATIONS.get(kind, WRITE_OPS)
    for operation in needed:
        if operation not in offered:
            raise WriteNotSupported(name, operation, gov.write_limits.get(table_id))


def is_write(tree: exp.Expression) -> bool:
    """Whether ``tree`` holds a data-modifying statement anywhere: a CTE's included (REQ-039)."""
    return bool(_writes(tree))


def _writes(tree: exp.Expr) -> list[exp.Expression]:
    """Every data-modifying statement in ``tree``: a MERGE's WHEN actions are the MERGE's own."""
    return [
        node
        for node in tree.walk()
        if isinstance(node, WRITES) and node.find_ancestor(exp.When) is None
    ]


def the_write(tree: exp.Expression) -> exp.Expression | None:  # REQ-039
    """The one write ``tree`` holds, or None for a read. A statement holds at most one write,
    either at its root or as ``WITH w AS (<write> RETURNING ...) SELECT ... FROM w``; any other
    placement, and a second write, is refused (V006): a write nested anywhere else escaped
    admission, and several writes in one statement may reach sources no route runs atomically."""
    writes = _writes(tree)
    if not writes:
        return None
    if len(writes) > 1:
        raise WriteNotAdmitted(
            "[V006] a statement holds at most one INSERT, UPDATE, DELETE or MERGE"
        )
    write = writes[0]
    if write is tree:
        return write
    cte = write.parent
    with_ = cte.parent if isinstance(cte, exp.CTE) else None
    if (
        isinstance(cte, exp.CTE)
        and cte.this is write
        and isinstance(tree, exp.Query)
        and with_ is tree.args.get("with_")
        and write.args.get("returning") is not None
    ):
        return write
    raise WriteNotAdmitted(
        "[V006] a write stands at the statement's root or as WITH w AS (<write> RETURNING ...) "
        "SELECT ... FROM w; it may not be nested anywhere else"
    )


def _kind(tree: exp.Expression) -> str:
    return type(tree).__name__.upper()


def target_table(tree: exp.Expression) -> exp.Table:
    """The table a write targets: the statement's one write, wherever it stands."""
    return _target(_located(tree))[0]


def _located(tree: exp.Expression) -> exp.Expression:
    """The statement's one write (``the_write``); the statement itself when it is one."""
    if isinstance(tree, WRITES):
        return tree
    write = the_write(tree)
    if write is None:
        raise WriteNotAdmitted("the statement holds no write")
    return write


def _target(tree: exp.Expression) -> tuple[exp.Table, list[str] | None]:
    """The table a write targets, and for an INSERT the columns it lists (None: none listed)."""
    if isinstance(tree, exp.TruncateTable):
        tables = [t for t in tree.expressions if isinstance(t, exp.Table)]
        if len(tables) != 1:
            raise WriteNotAdmitted("TRUNCATE empties one table at a time")
        return tables[0], None
    this = tree.this
    if isinstance(this, exp.Schema):
        return this.this, [c.name for c in this.expressions]
    if isinstance(this, exp.Table):
        return this, None
    raise WriteNotAdmitted(f"{_kind(tree)}: the statement names no table to write")


def _resolve(table: exp.Table, gov: "GovernanceContext") -> int:
    from provisa.compiler.stage2 import _table_id_for_node

    table_id = _table_id_for_node(table, gov)
    if table_id is None:
        raise WriteNotAdmitted(f"{table.sql(dialect='postgres')} is not a registered table")
    return table_id


def no_grant(role_id: str | None, name: str, operation: str) -> WriteNotAdmitted:
    """The refusal of ``operation`` on table ``name`` to a role holding no grant for it
    (REQ-2074), as every surface gives it."""
    return WriteNotAdmitted(
        f"{operation.upper()} on {name!r}: role {role_id!r} is not permitted to {operation} this table"
    )


def _grant(gov: "GovernanceContext", table_id: int, name: str, operation: str) -> dict:
    """The role's write grant on the table for ``operation`` (REQ-2074); refused by name when it
    holds none."""
    grant = gov.write_grants.get(table_id, {}).get(operation)
    if grant is None:
        raise no_grant(gov.role_id, name, operation)
    return grant


def for_columns(grant: dict, columns: list[str]) -> dict:  # REQ-1620
    """``grant`` as it applies to a write of ``columns``. A meta-role's grant (one holding its
    members' own, ``holders``) writes a column on a row only where a member granting that column
    admits the row: its rows and check are, per column written, the OR of the rows (and checks)
    of the members granting it, ANDed over the columns. A write naming no column (a DELETE)
    takes the grant's own. Any other grant is as it is."""
    holders = grant.get("holders")
    if not holders or not columns:
        return grant
    applied = dict(grant)
    for stated in ("rows", "check"):
        if grant.get(stated) is None:
            continue
        per_column: list[Rule | None] = []
        for column in dict.fromkeys(columns):
            terms = [h[stated] for h in holders if column in h["columns"]]
            if not terms or any(every_row(t) for t in terms):
                continue  # no holder grants it (refused by name) / a holder admits every row
            per_column.append(any_of(terms))
        applied[stated] = all_of(per_column) or exp.true()
    return applied


def _require_columns(gov: "GovernanceContext", grant: dict, name: str, columns: list[str]) -> None:
    """Every column written is one the grant names; a column the grant presets is the grant's
    to set, never the statement's."""
    preset = {p["column"] for p in grant.get("presets") or []}
    allowed = set(grant.get("columns") or [])
    for column in columns:
        if column in preset:
            raise WriteNotAdmitted(
                f"{grant['operation'].upper()} on {name!r}: {column!r} is set by role "
                f"{gov.role_id!r}'s {grant['operation']} grant; the statement may not supply it"
            )
        if column not in allowed:
            raise ColumnNotWritable(gov.role_id, column)


def _predicate(gov: "GovernanceContext", table_id: int, stated: Rule | None) -> Rule | None:
    """The predicate a grant states for its rows or its check. REQ-2074: a grant that states none
    takes the role's read row filter on the table -- a role writes the rows it reads unless its
    grant says otherwise -- and a table the role reads unfiltered gives none (every row)."""
    if stated is not None:
        return stated
    return gov.rls_rules.get(table_id)


def _rule(gov: "GovernanceContext", table_id: int, operation: str) -> Rule | None:  # REQ-2188
    """The role's U rule on the table for an update, its D rule for a delete, or None."""
    return gov.write_rules.get(operation, {}).get(table_id)


def _label(grant: dict, stated: str) -> str:
    """What a predicate is called in a refusal: the grant's own, or the read row filter it took."""
    return (
        f"{grant['operation']} grant's {stated}" if grant.get(stated) is not None else "row filter"
    )


def _every_row(predicate: Rule | None) -> bool:
    """Whether ``predicate`` admits every row: none at all, or the literal TRUE."""
    return predicate is None or every_row(predicate)


def _preset_values(
    gov: "GovernanceContext",
    table_id: int,
    name: str,
    grant: dict,
    session_vars: dict[str, str],
) -> dict[str, exp.Expression]:
    """The value each of the grant's presets sets, typed as its column is."""
    types = dict(gov.all_columns.get(table_id, []))
    values: dict[str, exp.Expression] = {}
    for preset in grant.get("presets") or []:
        column, source = preset["column"], preset["source"]
        if source == "now":
            values[column] = exp.CurrentTimestamp()
            continue
        if source == "session":
            raw = session_vars.get(preset["name"])
            if raw is None:
                raise WriteNotAdmitted(
                    f"{grant['operation'].upper()} on {name!r}: role {gov.role_id!r}'s "
                    f"{grant['operation']} grant sets {column!r} from session variable "
                    f"{preset['name']!r}, which this request does not carry"
                )
        else:
            raw = preset["value"]
        literal: exp.Expression = exp.Literal.string(str(raw))
        column_type = types.get(column)
        values[column] = (
            exp.Cast(this=literal, to=pg_data_type(column_type)) if column_type else literal
        )
    return values


def _registered_column(gov: "GovernanceContext", table_id: int, column: exp.Column) -> str:
    """REQ-1366: the registered column of ``table_id`` that ``column`` -- a check's, or a SET
    target's -- reads, however it is spelled: as PostgreSQL reads the name (unquoted folds to lower
    case, quoted is exact) or, as the save-time validator does, without case
    (:func:`cte_utils.registered_spelling`); else its published name resolved to its physical
    column, as lowering resolves it (:func:`stage2.registered_name`). ``REGION``, ``Region`` and a
    published ``order_region`` are each the column ``region``, so every check reads the one column
    its WHERE was qualified by."""
    from provisa.compiler.stage2 import registered_name

    if not isinstance(column.this, exp.Identifier):
        return column.name
    registered = [name for name, _type in gov.all_columns.get(table_id, [])]
    spelled = registered_spelling(column.this, registered)
    if spelled is not None:
        return spelled
    return registered_name(gov, table_id, folded_identifier(column.this))


def _filter_over(
    predicate: Rule,
    gov: "GovernanceContext",
    table_id: int,
    session_vars: dict[str, str],
    values: dict[str, exp.Expression],
) -> Rule:
    """``predicate`` with every column in ``values`` -- keyed by registered column -- replaced by
    the expression the statement supplies for it, each column of the predicate found by its
    registered column however it is spelled (:func:`_registered_column`). One of addresses is
    marked as such, to be compared as one (REQ-2171, :func:`_holds`)."""
    column_types = dict(gov.all_columns.get(table_id, []))
    subtypes = gov.subtypes.get(table_id, {})
    qualified = _qualified_predicate(predicate, None)
    cast_session_terms(qualified, column_types)
    # REQ-2188, REQ-1682: list variables expanded, every other term the request's value (NULL
    # when unbound) -- what the pipeline does to a governed read -- on the tree.
    resolved = resolve_session_terms(qualified, session_vars)
    for column in list(resolved.find_all(exp.Column)):
        registered = _registered_column(gov, table_id, column)
        if registered in values:
            value, subtype = values[registered].copy(), subtypes.get(registered)
            if subtype is not None and is_address(subtype):
                value = supplied_address(value, subtype)
            column.replace(exp.paren(value))
    return resolved


def _admit_row(
    gov: "GovernanceContext",
    table_id: int,
    name: str,
    check: Rule,
    supplied: dict[str, exp.Expression],
    session_vars: dict[str, str],
    *,
    kind: str = "INSERT into",
    label: str = "row filter",
) -> None:
    """Refuse a row the check would not admit, or whose admission cannot be decided here."""
    try:
        outcome = _holds(_filter_over(check, gov, table_id, session_vars, supplied))
    except _CheckUndecided as why:
        raise WriteNotAdmitted(
            f"{kind} {name!r}: role {gov.role_id!r}'s {label} on this table cannot be decided "
            f"before writing -- {why}."
        ) from why
    if not outcome:
        raise WriteNotAdmitted(
            f"{kind} {name!r}: the row is outside role {gov.role_id!r}'s {label} on this table "
            f"({check.sql(dialect='postgres')}). A role may only write the rows its grant admits."
        )


def _apply_insert_presets(
    tree: exp.Insert, listed: list[str] | None, presets: dict[str, exp.Expression], name: str
) -> list[str] | None:
    """Add each preset column and its value to the INSERT's rows; the columns it lists after."""
    if not presets:
        return listed
    source = tree.args.get("expression")
    schema = tree.this
    if listed is None or not isinstance(schema, exp.Schema) or not isinstance(source, exp.Values):
        raise WriteNotAdmitted(
            f"INSERT into {name!r}: the grant sets {sorted(presets)} itself, which it can add "
            "only to an INSERT that lists its columns and gives its rows as VALUES"
        )
    for column, value in presets.items():
        schema.append("expressions", exp.to_identifier(column))
        for row in source.expressions:
            row.append("expressions", value.copy())
    return [*listed, *presets]


def _admit_inserted_rows(
    tree: exp.Insert,
    gov: "GovernanceContext",
    table_id: int,
    name: str,
    listed: list[str] | None,
    check: Rule,
    session_vars: dict[str, str],
    params: list | None,
    label: str,
) -> None:
    source = tree.args.get("expression")
    if not isinstance(source, exp.Values):
        raise WriteNotAdmitted(
            f"INSERT into {name!r}: role {gov.role_id!r}'s {label} on this table cannot be "
            "applied to the rows of an INSERT … SELECT before they are written. Insert the rows "
            "as VALUES."
        )
    columns = listed if listed is not None else [c for c, _ in gov.all_columns.get(table_id, [])]
    for row in source.expressions:
        supplied: dict[str, exp.Expression] = {}
        for column, value in zip(columns, row.expressions, strict=False):
            literal = (
                value
                if isinstance(value, (exp.Cast, exp.CurrentTimestamp))
                else _supplied(value, params)
            )
            if literal is None:
                raise WriteNotAdmitted(
                    f"INSERT into {name!r}: role {gov.role_id!r} has a {label} on this table, and "
                    "a value that is neither a literal nor a bound parameter cannot be checked "
                    "against it before the row is written. Supply the values as literals."
                )
            supplied[column] = literal
        _admit_row(gov, table_id, name, check, supplied, session_vars, label=label)


def admit_rows(
    gov: "GovernanceContext",
    table_id: int,
    name: str,
    columns: list[str],
    rows: list[list] | None = None,
    session_vars: dict[str, str] | None = None,
) -> None:
    """Admit a bulk load -- rows given as values, not as a statement (pgwire ``COPY ... FROM
    STDIN``) -- by the rules an INSERT of the same columns is admitted by. Called once with
    ``rows`` None before any data is read (the right, the grant and its columns), and again with
    the rows before any of them is written (the grant's check)."""
    require_write_op(gov, table_id, name, "INSERT")
    if not gov.can_write:
        raise WriteNotAdmitted(
            f"COPY into {name!r}: role {gov.role_id!r} does not hold the 'write' right"
        )
    grant = _grant(gov, table_id, name, "insert")
    if grant.get("presets"):
        raise WriteNotAdmitted(
            f"COPY into {name!r}: role {gov.role_id!r}'s insert grant sets "
            f"{sorted(p['column'] for p in grant['presets'])} itself (presets), which a COPY "
            "cannot add. Use INSERT."
        )
    from provisa.compiler.stage2 import registered_name

    columns = [registered_name(gov, table_id, c) for c in columns]
    _require_columns(gov, grant, name, columns)
    grant = for_columns(grant, columns)
    check = _predicate(gov, table_id, grant.get("check"))
    if rows is None or _every_row(check):
        return
    assert check is not None
    hold_rows(
        gov,
        table_id,
        name,
        check,
        columns,
        rows,
        session_vars or {},
        kind="COPY into",
        label=_label(grant, "check"),
    )


def hold_rows(
    gov: "GovernanceContext",
    table_id: int,
    name: str,
    check: Rule,
    columns: list[str],
    rows: list[list],
    session_vars: dict[str, str],
    *,
    kind: str,
    label: str,
) -> None:
    """Refuse rows given as values, each in the order of ``columns``, unless every one of them
    passes ``check``; nothing is written yet."""
    read = {_registered_column(gov, table_id, c) for c in check.find_all(exp.Column)}
    for row in rows:
        supplied: dict[str, exp.Expression] = {
            column: exp.convert(value)  # pyright: ignore[reportAssignmentType]  # sqlglot stub types convert as Expr
            for column, value in zip(columns, row, strict=False)
            if column in read
        }
        _admit_row(gov, table_id, name, check, supplied, session_vars, kind=kind, label=label)


def _matched_by_joins(
    gov: "GovernanceContext", table_id: int, rule: Rule
) -> set[str]:  # REQ-2188, REQ-039
    """The registered columns of ``table_id`` that a join of ``rule`` may match by name, which the
    rule names as no column: those its USING lists, whatever relation holds them, as a named column
    is counted. A NATURAL join lists none, and matches what the physical tables hold, which the
    model may not register: every column of a table the rule reads is counted for one."""
    from provisa.compiler.stage2 import columns_in_order

    joins = list(rule.find_all(exp.Join))
    matched = {
        _registered_column(gov, table_id, exp.Column(this=name.copy()))
        for join in joins
        for name in join.args.get("using") or []
    }
    if not any((join.args.get("method") or "").upper() == "NATURAL" for join in joins):
        return matched
    own = {name for name, _type in gov.all_columns.get(table_id, [])}
    in_order = columns_in_order(gov)
    for table in rule.find_all(exp.Table):
        if names_a_cte_in_scope(table):
            continue
        held = in_order(table)
        # A relation the model does not register may hold any name.
        matched |= own if held is None else own.intersection(held)
    return matched


def _admit_new_values(
    tree: exp.Update,
    gov: "GovernanceContext",
    table_id: int,
    name: str,
    check: Rule,
    session_vars: dict[str, str],
    params: list | None,
    label: str,
) -> None:
    """Refuse an UPDATE whose new values would leave a row outside the check, or whose outcome
    cannot be decided before writing. An UPDATE that sets no column the check reads needs
    nothing here when the check is its rows predicate too: the WHERE carries it."""
    from provisa.compiler.rule_column_lists import names_written_out, read_by_place
    from provisa.compiler.stage2 import columns_in_order, rule_as_applied

    # REQ-039: under the names a read gives the rule's relations, so what a read takes this takes.
    applied = own_relations_reserved(rule_as_applied(check, gov))
    read = _qualified_predicate(names_written_out(applied), None)
    # REQ-263: a name a column alias list gives a column is that column, as the rule's rows are
    # read by it; a name of another relation is counted as it is written.
    read_by_place(read, columns_in_order(gov), bound=False)
    read_by_check = {_registered_column(gov, table_id, c) for c in read.find_all(exp.Column)}
    read_by_check |= _matched_by_joins(gov, table_id, read)
    assignments: dict[str, exp.Expression] = {}
    for assignment in tree.expressions:
        if not isinstance(assignment, exp.EQ):
            continue
        target = assignment.this
        column = (
            _registered_column(gov, table_id, target)
            if isinstance(target, exp.Column)
            else target.name
        )
        if column not in read_by_check:
            continue
        value = assignment.expression
        literal = (
            value
            if isinstance(value, (exp.Cast, exp.CurrentTimestamp))
            else _supplied(value, params)
        )
        if literal is None:
            raise WriteNotAdmitted(
                f"UPDATE of {name!r}: role {gov.role_id!r}'s {label} on this table reads column "
                f"{column!r}, and its new value is neither a literal nor a bound parameter, so "
                "whether each row passes cannot be decided before writing. Set the column to a "
                "literal value."
            )
        assignments[column] = literal
    if not assignments:
        return
    _admit_row(gov, table_id, name, check, assignments, session_vars, kind="UPDATE of", label=label)


class _CheckUndecided(ValueError):
    """A check whose answer is not known before the write; its text says what is not."""


def _holds(predicate: Rule) -> bool:
    """Whether a predicate that reads no column is true (False also for NULL: a filter that is
    not true does not admit a row). :class:`_CheckUndecided` when it cannot be decided here — it
    still reads a column or another table, or evaluating it failed for any reason — which every
    caller treats as a refusal, never as true.

    The filter arrives as the governed read predicate (the stored filter text parsed as
    PostgreSQL, the dialect filters are written and governed in); it is evaluated as that tree by
    the SQL library's own executor, in this process. It is not rendered to any engine's dialect
    and nothing is sent anywhere. A supplied address is compared as one, not as its text
    (``address_values``, REQ-2171)."""
    if predicate.find(exp.Column) is not None or predicate.find(exp.Select) is not None:
        raise _CheckUndecided(
            "it reads another table, or a column the statement does not supply. Supply every "
            "column the check reads as a literal value"
        )
    try:
        keyed, why = addresses_keyed(predicate)
    except AddressUnreadable as unreadable:
        raise _CheckUndecided(str(unreadable)) from unreadable
    found = answers(keyed, _evaluated)
    if found == {True}:
        return True
    if True not in found:
        return False
    raise _CheckUndecided(why or _NOT_EVALUATED)


_NOT_EVALUATED = (
    "it uses a function or comparison that cannot be evaluated before the row is written"
)


def _evaluated(predicate: exp.Expr) -> bool | None:
    """The answer of a predicate of values; :class:`AddressUndecided` where there is none."""
    from sqlglot.executor import execute  # noqa: PLC0415

    try:
        result = execute(exp.select(exp.alias_(predicate.copy(), "admitted")))
    except Exception as exc:  # noqa: BLE001  # allow-blind-except: an evaluator failure of ANY kind (a function it lacks, a comparison between types, a planner error) must become "not decided", which refuses the write; letting one kind through would be a 500 on a statement the caller can fix, and none may ever admit
        raise AddressUndecided(_NOT_EVALUATED) from exc
    if not result.rows:
        return False
    answer = result.rows[0][0]
    if answer is None or isinstance(answer, bool):
        return answer
    raise AddressUndecided(_NOT_EVALUATED)  # no answer of a check


def _supplied(value: exp.Expression, params: list | None) -> exp.Expression | None:
    """The value a statement supplies, as a literal: itself when it is one, the bound value when
    it is a parameter (``$n``) and the request's values are known, else None (not decidable
    before the write)."""
    if isinstance(value, (exp.Literal, exp.Null, exp.Boolean)):
        return value
    if isinstance(value, exp.Neg) and isinstance(value.this, exp.Literal):
        return value
    if isinstance(value, exp.Parameter) and params is not None:
        position = value.this
        if isinstance(position, exp.Literal) and not position.is_string:
            index = int(position.name) - 1
            if 0 <= index < len(params):
                return exp.convert(params[index])  # pyright: ignore[reportReturnType]  # sqlglot stub types convert as Expr
    return None


#: REQ-039: the name a rule's references to its target are qualified by while it is bound. It
#: begins with the reserved prefix, which no statement's text and no rule's may carry (REQ-266),
#: so the client can neither choose nor shadow it.
TARGET = "_provisa_target"


def over_target(
    gov: "GovernanceContext", table_id: int, rule: Rule, table: exp.Table
) -> Rule:  # REQ-039, REQ-1676, REQ-2188
    """``rule``, a row rule on ``table_id``, bound to the row of the write's target ``table``: its
    references to its row -- bare, or qualified by a name the table goes by -- read the target
    under the alias the statement gives it, and every relation of the rule's own is read under a
    reserved name (``rls.own_relations_reserved``). The rule is bound as a read's is
    (``stage2._own_rule``), under :data:`TARGET`, which nothing the client writes can name; a
    reference the rule makes to the client's own alias is no reference to its row, and is refused
    by name (``RuleNameUnanswered``). Only then do the row's references take the target's alias.
    The bound rule is governance's own (``stage2.as_governance_own``): the tables it reads are
    read as its author defined them, not through the writer's row rules and masks on them, as a
    read's rule reads them (REQ-263). A relation inside a join group the rule gives an alias keeps
    its own name: where that is the target's alias, the row cannot be named beside it, and the
    rule is refused (:func:`rls.refuse_row_shadowed`)."""
    from provisa.compiler.stage2 import (  # noqa: PLC0415
        _alias_for,
        _own_rule,
        as_governance_own,
    )

    bound = _own_rule(gov, table_id, rule, TARGET)
    alias = _alias_for(table)
    for column in bound.find_all(exp.Column):
        qualifier = column.args.get("table")
        if isinstance(qualifier, exp.Identifier) and qualifier.name == TARGET:
            refuse_row_shadowed(column, alias)
            column.set("table", exp.to_identifier(alias, quoted=True))
    return as_governance_own(bound)


def _deletes(when: exp.When) -> bool:
    """Whether a MERGE's WHEN is THEN DELETE: SQLGlot holds the action as the word it reads."""
    then = when.args["then"]
    return isinstance(then, exp.Var) and then.name.upper() == "DELETE"


def _merge_deletes(tree: exp.Merge) -> bool:
    """Whether a MERGE deletes: one of its WHENs, matched or not matched by source, is THEN
    DELETE."""
    whens = tree.args.get("whens")
    return any(_deletes(w) for w in (whens.expressions if whens is not None else []))


#: The mark on a column admission adds to a MERGE's WHEN: the target's own, read by the rule the
#: role deletes under, which governance does not refuse as a WHEN reading the target row.
ADMITTED = trusted_mark("provisa_admitted")  # REQ-039: keyed, as every trusted mark is


def _narrow_merge_deletes(
    tree: exp.Merge, gov: "GovernanceContext", table_id: int, table: exp.Table, name: str
) -> None:
    """Narrow each of a MERGE's THEN DELETE clauses to the rows the role may delete, as a DELETE
    statement's WHERE is (REQ-2001, REQ-2188, REQ-039): the delete grant's rows, the role's read
    row rule and its D rule join the clause's condition over the target row. A rule that reads
    another table cannot stand in a WHEN condition and is refused by name."""
    grant = _grant(gov, table_id, name, "delete")
    rows = _predicate(gov, table_id, grant.get("rows"))
    rule = _rule(gov, table_id, "delete")
    narrowing = []
    for predicate in dict.fromkeys((rows, gov.rls_rules.get(table_id), rule)):
        if _every_row(predicate):
            continue
        assert predicate is not None
        if predicate.find(exp.Query) is not None:
            stated = "D rule" if predicate is rule else _label(grant, "rows")
            raise WriteNotAdmitted(
                f"MERGE into {name!r}: role {gov.role_id!r}'s {stated} on this table "
                f"({predicate.sql(dialect='postgres')}) reads another table, which a MERGE's "
                "WHEN condition cannot. Use DELETE, which applies it."
            )
        touched = over_target(gov, table_id, predicate, table)
        for column in touched.find_all(exp.Column):
            column.meta[ADMITTED] = True
        narrowing.append(exp.paren(touched))
    if not narrowing:
        return
    for when in tree.args["whens"].expressions:
        if not _deletes(when):
            continue
        condition = when.args.get("condition")
        terms = [condition, *(n.copy() for n in narrowing)] if condition else narrowing
        when.set("condition", exp.and_(*(t.copy() for t in terms)))


def _row_values(value: exp.Expression) -> list[exp.Expression] | None:
    """The values of a row a column list is set to -- ``(a, b)``, ``ROW(a, b)`` or ``(a)`` -- or
    None when ``value`` is not written as one (a sub-SELECT, a column of a row type)."""
    if isinstance(value, exp.Tuple):
        return list(value.expressions)
    if isinstance(value, exp.Anonymous) and value.name.upper() == "ROW":
        return list(value.expressions)
    if isinstance(value, exp.Paren):
        return [value.this]
    return None


def columns_set(
    assignment: exp.Expression,
) -> list[tuple[exp.Expression, exp.Expression]] | None:
    """Each column a SET item writes with the value it is set to: ``a = 1``, or a list of columns
    set to a row of as many values (``(a, b) = (1, 2)``, ``(a) = ROW(1)``). None where the item is
    written as neither."""
    if not isinstance(assignment, exp.EQ):
        return None
    target = assignment.this
    if isinstance(target, exp.Column):
        return [(target, assignment.expression)]
    if isinstance(target, exp.Paren):
        columns = [target.this]
    elif isinstance(target, exp.Tuple):
        columns = list(target.expressions)
    else:
        return None
    values = _row_values(assignment.expression)
    if (
        values is None
        or len(values) != len(columns)
        or not all(isinstance(c, exp.Column) for c in columns)
    ):
        return None
    return list(zip(columns, values, strict=True))


def _spread_set_lists(assignments: list[exp.Expression], name: str) -> list[exp.Expression]:
    """REQ-2074: each SET item of ``assignments`` as one column set to one value: a column list
    set to a row -- ``SET (a, b) = (1, 2)``, ``SET (a) = ROW(1)`` -- is its columns, each set to
    its value, as PostgreSQL writes it, so every step after (the grant's columns, its check, the
    published names) reads each column set. A target that is not a column or a list of columns,
    and a list set to anything but a row of as many values, is refused by name (V006): what it
    writes cannot be checked against the grant. So is a qualified column (``SET a.b = 1``):
    PostgreSQL reads it as the field ``b`` of the column ``a``, whatever the table goes by."""
    spread: list[exp.Expression] = []
    for assignment in assignments:
        if not isinstance(assignment, exp.EQ):
            spread.append(assignment)
            continue
        if isinstance(assignment.this, exp.Column):
            spread.append(assignment)
            continue
        pairs = columns_set(assignment)
        if pairs is None:
            raise WriteNotAdmitted(
                f"[V006] a write to {name!r} sets {assignment.sql(dialect='postgres')}: a SET "
                "item names a column, or a list of columns set to a row of as many values. Set "
                "each column to its own value."
            )
        spread.extend(exp.EQ(this=c.copy(), expression=v.copy()) for c, v in pairs)
    for assignment in spread:
        if isinstance(assignment, exp.EQ) and assignment.this.args.get("table") is not None:
            written = assignment.this.sql(dialect="postgres")
            raise WriteNotAdmitted(
                f"[V006] a write to {name!r} sets {written}: a SET item names its column alone, "
                "with no table before it"
            )
    return spread


def _spread_every_set_list(tree: exp.Expression, name: str) -> None:
    """:func:`_spread_set_lists` in place on every SET of ``tree``: an UPDATE's, an INSERT's ON
    CONFLICT DO UPDATE's and each of a MERGE's WHEN ... THEN UPDATE's."""
    if isinstance(tree, exp.Update):
        sets = [tree]
    elif isinstance(tree, exp.Insert):
        conflict = tree.args.get("conflict")
        sets = [conflict] if conflict is not None else []
    elif isinstance(tree, exp.Merge):
        sets = [w.args["then"] for w in tree.find_all(exp.When)]
        sets = [then for then in sets if isinstance(then, exp.Update)]
    else:
        sets = []
    for node in sets:
        node.set("expressions", _spread_set_lists(list(node.expressions), name))


def _set_columns(assignments: list[exp.Expression]) -> list[str]:
    """The columns a SET writes, its lists spread (:func:`_spread_set_lists`)."""
    return [a.this.name for a in assignments if isinstance(a, exp.EQ)]


def written_columns(tree: exp.Expression, gov: "GovernanceContext", table_id: int) -> list[str]:
    """The columns a write writes: an INSERT the columns it lists (all of the table's when it
    lists none), an UPDATE the columns it sets, a DELETE or MERGE every column (whole rows)."""
    every_column = [c for c, _ in gov.all_columns.get(table_id, [])]
    if isinstance(tree, exp.Insert):
        listed = _target(tree)[1]
        return listed if listed is not None else every_column
    if isinstance(tree, exp.Update):
        return _set_columns(tree.expressions)
    return every_column


def _with_partition_columns(
    gov: "GovernanceContext", table_id: int, table: exp.Table, columns: list[str]
) -> list[str]:
    """``columns`` and those an INSERT's ``PARTITION (...)`` names beside them: a name in it is a
    column the rows give (``PARTITION (region)``), written like one listed, or a partition's own
    name (``PARTITION (p0)``), which writes none."""
    partition = table.args.get("partition")
    named = partition.expressions if partition is not None else []
    every = {c for c, _ in gov.all_columns.get(table_id, [])}
    written = [_registered_column(gov, table_id, c) for c in named]
    return [*columns, *(c for c in written if c in every and c not in columns)]


def _fold_insert_columns(tree: exp.Expression) -> None:
    """REQ-1366: the columns an INSERT lists, each unquoted one as PostgreSQL reads it -- in lower
    case -- in place, quoted: ``INSERT INTO t (id, REGION)`` writes the column ``region``, which
    the grant names. A quoted name is exact and stays as written (``"REGION"`` is no column
    ``region``)."""
    if not isinstance(tree, exp.Insert) or not isinstance(tree.this, exp.Schema):
        return
    for listed in tree.this.expressions:
        if isinstance(listed, exp.Identifier) and not listed.quoted:
            listed.replace(exp.to_identifier(folded_identifier(listed), quoted=True))


def _fold_target_alias(tree: exp.Expression, table: exp.Table) -> None:
    """REQ-1366: the write's target alias, written unquoted, as PostgreSQL reads it -- in lower
    case -- in place, with every unquoted qualifier of ``tree`` that is the same name: ``UPDATE
    sales.orders AS O ... O.note`` is ``AS o ... o.note``. Every step after names the target by
    its alias, quoted (the rules it qualifies, the key a write by key matches), and ``"O"`` is no
    relation of a statement whose alias PostgreSQL folds to ``o``. A quoted alias is exact and
    stays as written."""
    alias = table.args.get("alias")
    said = alias.this if isinstance(alias, exp.TableAlias) else None
    if not isinstance(said, exp.Identifier) or said.quoted:
        return
    folded = folded_identifier(said)
    if folded == said.name:
        return
    said.set("this", folded)
    for column in tree.find_all(exp.Column):
        qualifier = column.args.get("table")
        if (
            isinstance(qualifier, exp.Identifier)
            and not qualifier.quoted
            and folded_identifier(qualifier) == folded
        ):
            qualifier.set("this", folded)


def _admit_held_rows(
    gov: "GovernanceContext",
    table_id: int,
    name: str,
    said: str,
    operations: tuple[str, ...],
    columns: list[str],
) -> None:
    """Admit what an INSERT in the form ``said`` does to the rows the table holds: ``operations``
    (REQ-2074), writing ``columns``. Which rows it meets is the source's to find, so each
    operation's grant is over every row, and no rule of the role narrows them (REQ-039,
    REQ-2188)."""
    held = gov.write_grants.get(table_id, {})
    missing = [operation for operation in operations if held.get(operation) is None]
    if missing:
        raise WriteNotAdmitted(
            f"{said} on {name!r}: role {gov.role_id!r} is not permitted to "
            f"{' or '.join(missing)} this table, and the statement needs the "
            f"{' and '.join(missing)} grant{'s' if len(missing) > 1 else ''} beside the insert grant"
        )
    for operation in operations:
        grant = held[operation]
        if operation == "update":
            _require_columns(gov, grant, name, columns)
            grant = for_columns(grant, columns)
        if (
            grant.get("presets")
            or _rule(gov, table_id, operation) is not None
            or not _every_row(gov.rls_rules.get(table_id))
            or not _every_row(_predicate(gov, table_id, grant.get("rows")))
            or not _every_row(_predicate(gov, table_id, grant.get("check")))
        ):
            raise WriteNotAdmitted(
                f"{said} on {name!r}: role {gov.role_id!r}'s {operation} grant limits or presets "
                f"the rows it may {operation}, which the statement cannot apply to the rows the "
                f"table holds. Use INSERT and {operation.upper()}."
            )


def written_table_id(tree: exp.Expression, gov: "GovernanceContext") -> int:
    """The registered table a write targets — what the steps after a successful write act on
    (its cached reads dropped, its views marked stale, its change event and sinks)."""
    return _resolve(_target(_located(tree))[0], gov)


def admit_write(
    tree: exp.Expression,
    gov: "GovernanceContext",
    session_vars: dict[str, str] | None = None,
    params: list | None = None,
) -> exp.Expression:
    """Admit ``tree`` -- an INSERT, UPDATE, DELETE, MERGE or TRUNCATE -- for the role ``gov`` was
    built for, by its write grant for the operation (REQ-2074), and return it with the grant's
    presets and rows in place. ``params`` are the request's bound values (``$1`` ...), which the
    check reads where the statement supplies a value as a parameter. Raises
    :class:`WriteNotAdmitted` or :class:`ColumnNotWritable` (both ``PermissionError``) when the
    write is not admitted."""
    session_vars = session_vars or {}
    kind = _kind(tree)
    table, listed = _target(tree)
    table_id = _resolve(table, gov)
    name = table.name
    _fold_target_alias(tree, table)
    _fold_insert_columns(tree)
    _spread_every_set_list(tree, name)
    table, listed = _target(tree)
    # Its columns are named as registered already (REQ-2074, stage2._name_target_columns).
    # The form is judged first: a MERGE on a table that takes no UPDATE is refused as a MERGE, the
    # statement the caller sent, not as the UPDATE it would perform.
    unserved = form_not_served(tree)
    if unserved is not None:
        raise WriteFormNotServed(name, unserved)
    form = write_form(tree)
    if form is not None and form in gov.write_refused_forms[table_id]:
        raise WriteFormNotSupported(name, form)
    require_write_op(gov, table_id, name, kind)
    if tree.args.get("returning") is not None and not gov.write_returns_rows[table_id]:
        raise ReturningNotSupported(name)
    if not gov.can_write:
        raise WriteNotAdmitted(
            f"{kind} on {name!r}: role {gov.role_id!r} does not hold the 'write' right"
        )

    if isinstance(tree, exp.TruncateTable):
        grant = _grant(gov, table_id, name, "delete")
        rows = _predicate(gov, table_id, grant.get("rows"))
        if not _every_row(rows):
            # REQ-1942: a TRUNCATE empties the table; it cannot carry a predicate.
            raise WriteNotAdmitted(
                f"TRUNCATE of {name!r}: role {gov.role_id!r} has a {_label(grant, 'rows')} on "
                f"this table ({rows}), which a TRUNCATE cannot apply. Use DELETE, which does."
            )
        readable = gov.rls_rules.get(table_id)  # REQ-039: it would empty rows the role cannot read
        if not _every_row(readable):
            raise WriteNotAdmitted(
                f"TRUNCATE of {name!r}: role {gov.role_id!r} has a row filter on this table "
                f"({readable}), which a TRUNCATE cannot apply. Use DELETE, which does."
            )
        rule = _rule(gov, table_id, "delete")  # REQ-2188
        if rule is not None:
            raise WriteNotAdmitted(
                f"TRUNCATE of {name!r}: role {gov.role_id!r} has a D rule on this table ({rule}), "
                "which a TRUNCATE cannot apply. Use DELETE, which does."
            )
        return tree

    if isinstance(tree, exp.Merge):
        every = [c for c, _ in gov.all_columns.get(table_id, [])]
        for operation in ("insert", "update"):
            grant = _grant(gov, table_id, name, operation)
            _require_columns(gov, grant, name, every)
            grant = for_columns(grant, every)
            stated = [grant.get("check")] + ([grant.get("rows")] if operation == "update" else [])
            narrowed = operation == "update" and (
                _rule(gov, table_id, "update") is not None
                or not _every_row(gov.rls_rules.get(table_id))  # REQ-039: rows it cannot read
            )
            if narrowed or not all(_every_row(_predicate(gov, table_id, p)) for p in stated):
                raise WriteNotAdmitted(
                    f"MERGE into {name!r}: role {gov.role_id!r}'s {operation} grant limits the "
                    "rows it may write, and the rows a MERGE would write cannot be checked "
                    "against it. Use INSERT and UPDATE."
                )
        if _merge_deletes(tree):  # REQ-2001: a WHEN ... THEN DELETE removes rows
            _narrow_merge_deletes(tree, gov, table_id, table, name)
        return tree

    if isinstance(tree, exp.Insert):
        grant = _grant(gov, table_id, name, "insert")
        columns = (
            listed if listed is not None else [c for c, _ in gov.all_columns.get(table_id, [])]
        )
        columns = _with_partition_columns(gov, table_id, table, columns)
        _require_columns(gov, grant, name, columns)
        updates = _conflict_update(tree)
        if updates is not None:
            set_columns = _set_columns(tree.args["conflict"].expressions)
            _admit_held_rows(gov, table_id, name, updates, ("update",), set_columns)
        if _said_word(tree, "alternative") == "REPLACE":
            # What the grant presets is written over the replaced row too.
            replaced = [*columns, *(p["column"] for p in grant.get("presets") or [])]
            operations = ("update", "delete")
            _admit_held_rows(gov, table_id, name, "INSERT OR REPLACE", operations, replaced)
        presets = _preset_values(gov, table_id, name, grant, session_vars)
        listed = _apply_insert_presets(tree, listed, presets, name)
        grant = for_columns(grant, columns)
        check = _predicate(gov, table_id, grant.get("check"))
        if not _every_row(check):
            assert check is not None
            _admit_inserted_rows(
                tree,
                gov,
                table_id,
                name,
                listed,
                check,
                session_vars,
                params,
                _label(grant, "check"),
            )
        return tree

    assert isinstance(tree, (exp.Update, exp.Delete))
    operation = "update" if isinstance(tree, exp.Update) else "delete"
    grant = _grant(gov, table_id, name, operation)
    if isinstance(tree, exp.Update):
        _require_columns(gov, grant, name, written_columns(tree, gov, table_id))
        grant = for_columns(grant, written_columns(tree, gov, table_id))
        for column, value in _preset_values(gov, table_id, name, grant, session_vars).items():
            tree.append("expressions", exp.EQ(this=exp.column(column), expression=value))
        check = _predicate(gov, table_id, grant.get("check"))
        if not _every_row(check):
            assert check is not None
            _admit_new_values(
                tree, gov, table_id, name, check, session_vars, params, _label(grant, "check")
            )
    rows = _predicate(gov, table_id, grant.get("rows"))
    # REQ-039: a write reaches only rows the role may both read and write -- the role's read row
    # rule beside the grant's rows (the same rule when the grant states none) and its U or D rule,
    # so nothing is changed blind and the affected-row count reveals no row outside the read rule.
    readable = gov.rls_rules.get(table_id)
    for predicate in dict.fromkeys((rows, readable, _rule(gov, table_id, operation))):
        if _every_row(predicate):
            continue
        assert predicate is not None
        touched = over_target(gov, table_id, predicate, table)
        tree = tree.where(exp.paren(touched), append=True)
    return tree
