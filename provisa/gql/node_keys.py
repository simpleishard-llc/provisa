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

A WITH carries the real key beside the node's columns under a name of its own (:func:`apart`),
which no property is, so nothing a later clause answers can read it."""

# Requirements: REQ-394, REQ-603

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.compiler.sql_validator import GovernanceRefused, ValidationViolation
from provisa.compiler.walk_checks import as_key
from provisa.core.domain_policy import trusted_mark

if TYPE_CHECKING:
    from provisa.gql.label_map import NodeMapping

_APART = "__told_by_"
#: On a column: a hidden key an answer reads of a WITH's rows, which carry none.
_ANSWERED = trusted_mark("provisa_hidden_key_answered")
#: On the name of a WITH's row read whole: what the role is served of the node it holds.
_ROW = trusted_mark("provisa_node_row")


def key_columns(nm: "NodeMapping") -> tuple[str, ...]:
    """The columns of ``nm``'s key, in key order."""
    return nm.key_columns or (nm.id_column,)


def _column(alias: str | None, name: str) -> Any:
    return exp.Column(
        this=exp.Identifier(this=name, quoted=True),
        table=exp.Identifier(this=alias) if alias else None,
    )


def told(alias: str | None, nm: "NodeMapping", column: str) -> Any:
    """``alias``'s key column ``column``, read to tell its node from another."""
    return _column(alias, f"{_APART}{column}") if nm.key_carried else as_key(_column(alias, column))


def as_told(value: Any, *nodes: "tuple[str | None, NodeMapping]") -> Any:
    """``value``, which no answer holds, with each key column of ``nodes`` read by :func:`told`."""
    keys = {(alias or "", c): nm for alias, nm in nodes for c in key_columns(nm)}
    for column in list(value.find_all(exp.Column)):
        nm = keys.get((column.table, column.name))
        if nm is None:
            continue
        read = told(column.table, nm, column.name)
        column.set("this", read.this)
        column.meta.pop(_ANSWERED, None)
        column.meta.update(read.meta)
    return value


def answered(alias: str | None, nm: "NodeMapping", column: str) -> Any:
    """``alias``'s key column ``column``, read to be answered."""
    read = _column(alias, column)
    if nm.key_carried and nm.key_hidden:
        read.meta[_ANSWERED] = nm.label
    return read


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
    shown = [c for c in columns if not c.startswith(_APART)]
    row.meta[_ROW] = (shown, nm.label if nm.key_hidden else None)
    return row


def served_rows(tree: exp.Expr) -> None:
    """Read each WITH's row ``tree`` reads whole (ORDER BY a, max(a)) as the columns the role is
    served of it, in place: the row holds the key beside them. Refused where the key is hidden, as
    a node answered is."""
    rows = [c for c in tree.find_all(exp.Column) if _ROW in c.meta]
    hidden = {label for c in rows if (label := c.meta[_ROW][1]) is not None}
    if hidden:
        raise refused(sorted(hidden))
    for row in rows:
        row.replace(exp.Tuple(expressions=[_column(row.name, c) for c in row.meta[_ROW][0]]))


def refuse_answered(tree: exp.Expr) -> None:
    """Refuse ``tree`` where it answers a hidden key of a node a WITH carries; of any other, the
    column is its table's, which governance judges."""
    labels = {c.meta[_ANSWERED] for c in tree.find_all(exp.Column) if _ANSWERED in c.meta}
    if labels:
        raise refused(sorted(labels))


def row_columns(nm: "NodeMapping", columns: list[str]) -> list[str]:
    """``columns``, those of ``nm``'s table a WITH carries, with its key apart from them."""
    if not nm.key_apart:
        return columns
    keys = key_columns(nm)
    shown = [c for c in columns if not (nm.key_hidden and c in keys)]
    return [*shown, *(f"{_APART}{c}" for c in keys)]


def held(alias: str, nm: "NodeMapping | None", column: str) -> Any:
    """``column``, one of :func:`row_columns`, of the row ``alias`` holds."""
    if nm is not None and column.startswith(_APART):
        return told(alias, nm, column.removeprefix(_APART))
    return exp.column(column, table=alias, quoted=True)


def carried(nm: "NodeMapping") -> "NodeMapping":
    """``nm`` as it is read from a WITH's rows."""
    return replace(nm, key_carried=True) if nm.key_apart and not nm.key_carried else nm


def label_of(nodes: "Mapping[str, NodeMapping]", nm: "NodeMapping") -> str | None:
    """The label ``nodes``, a label map's, hold ``nm`` by, as its table's or a WITH's rows are read
    (:func:`carried`); None where it is none of them."""
    return next(
        (k for k, m in nodes.items() if m is nm or (nm.key_carried and carried(m) == nm)), None
    )
