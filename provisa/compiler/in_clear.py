# Copyright (c) 2026 Kenneth Stott
# Canary: 1f5a8c37-9d42-4be6-b0a1-6c7e2d94f358
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The condition that a row's column is read in clear (REQ-259).

A user acting as several roles may read a column masked on some rows and in clear on others
(REQ-1620). A subgraph's ``_entities`` read answers only the rows whose key is read in clear, and
only governance can tell which those are: the roles' row filters are evaluated on the real row.

The read asks it with a where field named by :class:`InClear`, compiled to a marked condition
(:func:`in_clear`). Governance carries the answer, 1 or 0, on the governed relation of that one
table reference, under an internal name as it carries an approved join's key (REQ-603), and reads
it in the condition's place. A statement that does not ask it is governed as if this module did
not exist, and none a client writes can ask it or name the answer."""

# Requirements: REQ-259, REQ-1620

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.core.domain_policy import KEY_MARK, trusted_mark

if TYPE_CHECKING:
    from provisa.compiler.rls import MemberReads
    from provisa.compiler.stage2 import GovernanceContext

#: The mark on the condition :func:`in_clear` writes, by which governance knows it.
IN_CLEAR = trusted_mark("provisa_in_clear")
#: The mark :func:`with_body_columns` leaves on a view's reference.
_BY_BODY = trusted_mark("provisa_in_clear_by_body")


class InClear(str):
    """The name of a where field that keeps the rows whose ``field`` the reader reads in clear.
    Provisa's own reads write it (``api.data.federation``), after the document is validated. It is
    known by this type, never by its text, so no name a client sends is one."""

    field: str

    def __new__(cls, field: str) -> InClear:
        made = super().__new__(cls, f"in clear {field}")
        made.field = field
        return made


def in_clear(column: exp.Column) -> exp.Expr:
    """The condition that a row reads ``column`` in clear, for governance to answer. Its text
    carries this process's key mark, so the statement is never kept as one a client could write."""
    condition = exp.EQ(this=column, expression=exp.Literal.string(f"{KEY_MARK}in_clear"))
    condition.meta[IN_CLEAR] = True
    return condition


def clear_name(physical: str) -> str:
    """The internal name the answer for the column ``physical`` is carried under: of one length,
    so an engine that cuts a long name short (PostgreSQL's 63 bytes) never makes two alike."""
    return f"{KEY_MARK}clear_{hashlib.sha256(physical.encode()).hexdigest()[:16]}"


def body_name(name: str) -> str:
    """The internal name a view's body carries beside its column ``name`` whether the inputs the
    column is computed from are read in clear, 1 or 0 (``mv.view_in_clear``)."""
    return f"{KEY_MARK}body_{hashlib.sha256(name.encode()).hexdigest()[:16]}"


def own_answer(gov_ctx: GovernanceContext, table_id: int, physical: str) -> bool | None:
    """Whether the reader reads the column ``physical`` of ``table_id`` in clear by that table's
    own rules, None where it depends on the row (:func:`read_by`)."""
    return read_by(
        gov_ctx.member_reads.get(table_id),
        gov_ctx.masking_rules.get((table_id, physical)),
        physical,
    )


def read_by(reads: MemberReads | None, masked: Any, physical: str) -> bool | None:
    """Whether a column is read in clear: by its reader's roles' own reads of the table where it
    acts as several (``reads``), which the governed read takes in place of the masks
    (``stage2._with_member_reads``), else by its mask (``masked``: the rule and the data type)."""
    from provisa.security.masking import bars_conditions

    if reads is not None and physical in reads.columns:
        return reads.in_clear(physical)
    return masked is None or not bars_conditions(masked[0])


class Asked:
    """The conditions of a statement about to be governed that ask what is read in clear."""

    def __init__(self, tree: exp.Expr, gov_ctx: GovernanceContext) -> None:
        """One whose table is not read here as a registered table is refused: nothing else can
        answer it."""
        self._conditions: list[tuple[exp.EQ, str]] = []
        self._columns: dict[int, set[str]] = {}
        for condition, table, _tid, physical in _asked(tree, gov_ctx):
            if table is None:
                raise PermissionError(
                    f"[V005] Column {condition.this.name!r} is read masked on some rows"
                )
            self._conditions.append((condition, physical))
            self._columns.setdefault(id(table), set()).add(physical)

    def of(self, table: exp.Table) -> frozenset[str]:
        """The physical names of the columns asked of ``table``."""
        return frozenset(self._columns.get(id(table), ()))

    def answer(self) -> None:
        """Read, IN PLACE, the answer each table's governed relation now carries."""
        for condition, physical in self._conditions:
            _read_answer(condition, physical)


def _asked(
    tree: exp.Expr, gov_ctx: GovernanceContext
) -> Iterable[tuple[exp.EQ, exp.Table | None, int, str]]:
    """Each condition :func:`in_clear` wrote in ``tree``, with the registered table it asks of,
    that table's id and the column's physical name; no table where none is in its scope, or the
    one that is has no such column."""
    from provisa.compiler.stage2 import (
        _get_tables_from_select,
        _table_node_in_scope,
        column_read,
    )

    # Each SELECT's tables, read once: no caller changes the statement between two conditions.
    scopes: dict[int, list[tuple[exp.Table, int | None]]] = {}
    for condition in list(tree.find_all(exp.EQ)):
        if IN_CLEAR not in condition.meta:
            continue
        column = condition.this
        select = condition.find_ancestor(exp.Select)
        assert select is not None  # written in a root read's WHERE
        if column.table:
            read = _table_node_in_scope(column.table, select, gov_ctx, scopes)
        else:
            read = next(
                ((t, i) for t, i in _get_tables_from_select(select, gov_ctx) if i is not None),
                None,
            )
        physical = None if read is None else column_read(gov_ctx, read[1], column.this)
        if read is None or physical is None:
            yield condition, None, 0, column.name
        else:
            yield condition, *read, physical


def _read_answer(condition: exp.EQ, physical: str) -> None:
    from provisa.compiler.stage2 import _GOVERNED, _key_identifier

    condition.this.set("this", _key_identifier(clear_name(physical)))
    condition.this.meta[_GOVERNED] = True
    condition.set("expression", exp.Literal.number(1))
    del condition.meta[IN_CLEAR]


def relation_answers(
    gov_ctx: GovernanceContext,
    tid: int,
    asked: Iterable[str],
    members: list[str] | None,
    source: str,
    by_body: frozenset[str] = frozenset(),
) -> dict[str, exp.Expr]:
    """What the governed relation of table ``tid`` carries for the columns ``asked``, by internal
    name: its member projection's answer (:func:`member_answers`) for one of ``members``, the
    columns read differently row by row; for any other, the one answer of every row. For one of
    ``by_body`` (:func:`body_columns`), only where the view's body answers 1 as well."""
    from provisa.security.masking import bars_conditions

    answers: dict[str, exp.Expr] = {}
    for physical in sorted(asked):
        name = clear_name(physical)
        if members is not None and physical in members:
            answers[name] = exp.column(name, table=source, quoted=True)
            continue
        entry = gov_ctx.masking_rules.get((tid, physical))
        answers[name] = _flag(entry is None or not bars_conditions(entry[0]))
    for physical in by_body.intersection(asked):
        name = clear_name(physical)
        both = exp.and_(
            *(
                exp.EQ(this=answer, expression=_flag(True))
                for answer in (
                    answers[name],
                    exp.column(body_name(physical), table=source, quoted=True),
                )
            )
        )
        answers[name] = exp.Case(ifs=[exp.If(this=both, true=_flag(True))], default=_flag(False))
    return answers


def with_body_columns(view: exp.Table, asked: Iterable[str]) -> None:
    """Say of the reference ``view`` that the SQL about to replace it carries, for each column of
    ``asked``, whether its inputs are read in clear (:func:`body_name`)."""
    view.meta[_BY_BODY] = frozenset(asked)


def body_columns(table: exp.Table) -> frozenset[str]:
    """The columns :func:`with_body_columns` named of ``table``."""
    return table.meta.get(_BY_BODY, frozenset())


def member_answers(
    reads: MemberReads, differing: list[str], asked: Iterable[str]
) -> list[exp.Expr]:
    """The answers a member projection carries for those of the ``differing`` columns ``asked``:
    1 or 0 by the branch the row's value is read by, over the projection's own member flags."""
    from provisa.compiler.rls import read_in_clear
    from provisa.compiler.stage2 import _member_branches

    answers: list[exp.Expr] = []
    for name in sorted(set(differing).intersection(asked)):
        treatments = reads.columns[name]
        whens, rest = _member_branches(reads, name)
        case = exp.Case(
            ifs=[
                exp.If(
                    this=exp.or_(*(exp.column(f"__m_{i}", quoted=True) for i in group)),
                    true=_flag(read_in_clear(treatments[member])),
                )
                for group, member in whens
            ],
            default=_flag(rest is not None and read_in_clear(treatments[rest])),
        )
        answers.append(exp.alias_(case, clear_name(name), quoted=True))
    return answers


def _flag(clear: bool) -> exp.Expr:
    return exp.Literal.number(int(clear))


# -- a view, which its own SQL replaces before the statement is governed ----------------------------


def asked_of(tree: exp.Expr, gov_ctx: GovernanceContext) -> dict[int, set[str]]:
    """The columns ``tree`` asks of registered tables, by table id."""
    columns: dict[int, set[str]] = {}
    for _condition, table, tid, physical in _asked(tree, gov_ctx):
        if table is not None:
            columns.setdefault(tid, set()).add(physical)
    return columns


def read_carried(tree: exp.Expr, gov_ctx: GovernanceContext, tids: Iterable[int | None]) -> None:
    """Read, IN PLACE, the answers the SQL about to replace the views ``tids`` carries
    (:func:`carried_columns`)."""
    of = set(tids)
    for condition, table, tid, physical in list(_asked(tree, gov_ctx)):
        if table is not None and tid in of:
            _read_answer(condition, physical)


def settle(
    tree: exp.Expr, gov_ctx: GovernanceContext, answer: Callable[[int, str], bool | None]
) -> None:
    """Write, IN PLACE, each condition of ``tree`` that ``answer`` (table id, column) answers alike
    for every row as that answer; one it answers None stays asked."""
    for condition, table, tid, physical in list(_asked(tree, gov_ctx)):
        said = None if table is None else answer(tid, physical)
        if said is not None:
            condition.replace(exp.Boolean(this=said))


def carried_columns(gov_ctx: GovernanceContext, tid: int, asked: Iterable[str]) -> list[Any]:
    """The select-list items by which the governed read of a view, registered as ``tid``, carries
    the answers ``asked`` to the statement it is put into."""
    from provisa.compiler.stage2 import exposed_names

    names = exposed_names(gov_ctx, tid)
    return [
        exp.alias_(
            exp.Case(
                ifs=[
                    exp.If(
                        this=in_clear(exp.column(names[physical], quoted=True)),
                        true=_flag(True),
                    )
                ],
                default=_flag(False),
            ),
            clear_name(physical),
            quoted=True,
        )
        for physical in sorted(asked)
    ]


__all__ = [
    "IN_CLEAR",
    "Asked",
    "InClear",
    "asked_of",
    "body_columns",
    "body_name",
    "carried_columns",
    "clear_name",
    "in_clear",
    "member_answers",
    "own_answer",
    "read_by",
    "read_carried",
    "relation_answers",
    "settle",
    "with_body_columns",
]
