# Copyright (c) 2026 Kenneth Stott
# Canary: 2c9d7a40-6e1b-4f85-b3a7-08f4d15c92e6
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A node's key where the statement tells one node from another by it (REQ-394, REQ-603).

The key is the model's, whatever the role is served of it. Where the statement only tells nodes
apart -- counts them, groups by them, tests whether one is there, compares two -- its real value is
read, as a relationship's join reads it, and no answer holds it (:func:`told_by`). Where the
statement answers the key (a node's identity, ``_id``, ``id(n)``), it is a column as any other:
masked as the role's mask says, or refused.

A WITH carries the real key beside the node's columns, and a union of labels its nodes' real
identity beside the one the role reads, each under a name reserved to Provisa
(``domain_policy.RESERVED_PREFIX``): the identifier is marked as the compiler's own, and a statement
that writes the name itself is refused (V008), so no alias is ever the column a key is in. Where the
key goes from there is governance's to judge (``compiler.key_flow``)."""

# Requirements: REQ-394, REQ-603

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.compiler.sql_validator import GovernanceRefused, ValidationViolation
from provisa.compiler.walk_checks import as_key, not_withheld, withheld
from provisa.compiler.governed_relation import OWN_IDENTIFIER
from provisa.compiler.sql_nodes import named_row
from provisa.core.domain_policy import RESERVED_PREFIX, reserved_name, trusted_mark

if TYPE_CHECKING:
    from provisa.gql.label_map import NodeMapping

_APART = f"{RESERVED_PREFIX}told_"
#: The column of a union of labels' rows that holds a node's real identity, "Label|key", where the
#: role does not read the key of one of them as it is stored, by whether the key of one is hidden
#: from it. ``__id`` is the identity it reads.
_UNION_TOLD = {False: f"{_APART}id", True: f"{_APART}id_hidden"}
UNION_TOLD_NAMES = frozenset(_UNION_TOLD.values())
#: On the name of a WITH's row read whole: what the role is served of the node it holds.
_ROW = trusted_mark("provisa_node_row")


def key_columns(nm: "NodeMapping") -> tuple[str, ...]:
    """The columns of ``nm``'s key, in key order."""
    return nm.key_columns or (nm.id_column,)


def identifier(name: str) -> exp.Identifier:
    """``name``, quoted, marked as the compiler's own where it is one reserved to Provisa."""
    written = exp.Identifier(this=name, quoted=True)
    if reserved_name(name):
        written.meta[OWN_IDENTIFIER] = True
    return written


def _carried_name(nm: "NodeMapping", column: str) -> str:
    """The name a WITH carries ``nm``'s key column ``column`` under: by its place in the key, as an
    engine cuts a long name short."""
    return f"{_APART}{key_columns(nm).index(column)}"


def beside(key: str, column: str) -> str:
    """The name a WITH carries ``column`` of the node ``key`` under, beside another node's."""
    return f"{column}.{key}" if names_carried_key(column) else f"{key}.{column}"


def _column(alias: str | None, name: str) -> Any:
    return exp.Column(
        this=identifier(name),
        table=exp.Identifier(this=alias) if alias else None,
    )


def told(alias: str | None, nm: "NodeMapping", column: str) -> Any:
    """``alias``'s key column ``column``, read to tell its node from another."""
    if nm.key_carried:
        return _column(alias, _carried_name(nm, column))
    return as_key(_column(alias, column))


def as_told(value: Any, *nodes: "tuple[str | None, NodeMapping]") -> Any:
    """``value``, which no answer holds, with each key column of ``nodes`` read by :func:`told`."""
    keys = {(alias or "", c): nm for alias, nm in nodes for c in key_columns(nm)}
    for column in list(value.find_all(exp.Column)):
        nm = keys.get((column.table, column.name))
        if nm is None:
            continue
        read = told(column.table, nm, column.name)
        column.set("this", read.this)
        not_withheld(column)
        column.meta.update(read.meta)
    return value


def union_told(alias: str, columns: Iterable[str]) -> Any:
    """The real identity of ``alias``'s node, a row of a union of labels held in ``columns``; None
    where ``__id`` is it."""
    return next((_column(alias, c) for c in columns if c in UNION_TOLD_NAMES), None)


def union_told_as(identity: Any, nodes: "Iterable[NodeMapping]") -> Any:
    """``identity``, a node's real one, as the column of a union of ``nodes`` that holds it."""
    return exp.alias_(identity, identifier(_UNION_TOLD[any(nm.key_hidden for nm in nodes)]))


def answered(alias: str | None, nm: "NodeMapping", column: str) -> Any:
    """``alias``'s key column ``column``, read to be answered. Hidden, and of a WITH's rows, which
    carry none, it is marked for governance to refuse; of any other, it is its table's column."""
    read = _column(alias, column)
    return withheld(read) if nm.key_carried and nm.key_hidden else read


def refused(labels: list[str]) -> GovernanceRefused:
    """The refusal of a statement that reads the key of a node of each of ``labels``, hidden from
    the role: named by the node, as the column is not the role's to know."""
    return GovernanceRefused(
        [
            ValidationViolation("V003", f"The key of {label} is not visible to this role")
            for label in labels
        ]
    )


def names_carried_key(name: str) -> bool:
    """Whether ``name`` is one a WITH carries a key under (:func:`row_columns`), however an engine
    reads a name's case."""
    return name.lower().startswith(_APART)


def whole_row(row: Any, nm: "NodeMapping", columns: list[str]) -> Any:
    """``row``, the name of a WITH's row that holds ``nm`` in ``columns`` (:func:`row_columns`),
    marked as it is to be read where it is read whole (:func:`served_rows`)."""
    row.meta[_ROW] = (
        [c for c in columns if not names_carried_key(c)],
        key_columns(nm) if nm.key_hidden else (),
        [c for c in columns if names_carried_key(c)],
    )
    return row


def whole_union_row(row: Any, columns: Iterable[str]) -> Any:
    """:func:`whole_row` of a node of a union of labels, held in ``columns``."""
    told_by = [c for c in columns if c in UNION_TOLD_NAMES]
    if told_by:
        shown = [c for c in columns if c not in UNION_TOLD_NAMES]
        row.meta[_ROW] = (shown, ("__id",) if told_by == [_UNION_TOLD[True]] else (), told_by)
    return row


def served_rows(tree: exp.Expr) -> None:
    """Read each WITH's row ``tree`` reads whole (ORDER BY a, max(a)) as the columns the role is
    served of it, in place: the row holds the key beside them. A hidden key is among them, for
    governance to refuse, as a node answered is. Where the row is only counted or tested for null,
    it is its key."""
    for row in [c for c in tree.find_all(exp.Column) if _ROW in c.meta]:
        shown, hidden, told_by = row.meta[_ROW]
        if isinstance(row.parent, (exp.Is, exp.Count)):
            row.replace(_column(row.name, told_by[0]))
            continue
        read = [(c, _column(row.name, c)) for c in shown]
        read += [(c, withheld(_column(row.name, c))) for c in hidden]
        row.replace(named_row(read))


def row_columns(nm: "NodeMapping", columns: list[str]) -> list[str]:
    """``columns``, those of ``nm``'s table a WITH carries, with its key apart from them."""
    if not nm.key_apart:
        return columns
    keys = key_columns(nm)
    shown = [c for c in columns if not (nm.key_hidden and c in keys)]
    return [*shown, *(_carried_name(nm, c) for c in keys)]


def held(alias: str, nm: "NodeMapping | None", column: str) -> Any:
    """``column``, one of :func:`row_columns`, of the row ``alias`` holds."""
    if nm is not None and names_carried_key(column):
        return told(alias, nm, key_columns(nm)[int(column.removeprefix(_APART))])
    return exp.Column(this=identifier(column), table=exp.to_identifier(alias, quoted=True))


def carried(nm: "NodeMapping") -> "NodeMapping":
    """``nm`` as it is read from a WITH's rows."""
    return replace(nm, key_carried=True) if nm.key_apart and not nm.key_carried else nm


def label_of(nodes: "Mapping[str, NodeMapping]", nm: "NodeMapping") -> str | None:
    """The label ``nodes``, a label map's, hold ``nm`` by, as its table's or a WITH's rows are read
    (:func:`carried`); None where it is none of them."""
    return next(
        (k for k, m in nodes.items() if m is nm or (nm.key_carried and carried(m) == nm)), None
    )
