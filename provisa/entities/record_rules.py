# Copyright (c) 2026 Kenneth Stott
# Canary: 8b0f3d52-6c1e-4a97-9d24-e5b7f1a3c680
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""By which rules the source rows of an entity's records belong to them (REQ-2375), counted for
each source column: what a catalog an adopted view of the records is published to is told.

A record's own rows, values and keys are for its readers (:mod:`provisa.entities.record_view`); a
catalog holds facts of a model and no row's value, so it is told how many rows each column brought
in by each rule, and the least and greatest score they were matched with."""

# Requirements: REQ-2375

from __future__ import annotations

from collections.abc import Collection, Mapping

from sqlglot import exp

from provisa.entities.build import RUNG_IDENTIFIER, RUNG_KEY, RUNG_NAME, RUNGS
from provisa.entities.model import KEY_ROLE
from provisa.entities.record_view import _is, _members, _text

#: What divides the column holding an alias from what says so, in a name's source
#: (``build.alias_side``).
_MATCHED_BY = " matched by "
#: The columns of :func:`rules_sql`'s rows, in order.
RULES_READ = (
    "source_table",
    "decided_by",
    "rung",
    "rung_key_space",
    "aliased",
    "matched_rows",
    "least",
    "greatest",
)


def _eq(left: exp.Expr, right: exp.Expr) -> exp.Expr:
    return exp.EQ(this=left, expression=right)


def _served(columns: Mapping[str, Collection[str]]) -> exp.Expr:
    """The links drawn from ``columns``, by table."""
    return exp.or_(
        *(
            exp.and_(
                _is("source_table", table),
                exp.In(
                    this=exp.column("source_column"), expressions=[_text(c) for c in sorted(cs)]
                ),
            )
            for table, cs in sorted(columns.items())
        )
    )


def _deciding_column() -> exp.Expr:
    """The column of a link holding a value of its row's rung (``record_view.decides``), else
    NULL."""
    rung = exp.column("rung")
    return exp.Case(
        ifs=[
            exp.If(
                this=exp.or_(
                    exp.and_(
                        _eq(rung.copy(), _text(RUNGS[RUNG_IDENTIFIER])),
                        _is("role", "identifier"),
                        _eq(exp.column("key_space"), exp.column("rung_key_space")),
                    ),
                    exp.and_(_eq(rung.copy(), _text(RUNGS[RUNG_NAME])), _is("role", "name")),
                    exp.and_(_eq(rung.copy(), _text(RUNGS[RUNG_KEY])), _is("role", KEY_ROLE)),
                ),
                true=exp.column("source_column"),
            )
        ]
    )


def _alias_names(values: exp.Table) -> exp.Select:
    """The names records were matched by through an alias, each with the column its alias was read
    from."""
    ref = exp.column("source_ref")
    own = exp.SplitPart(
        this=ref.copy(), delimiter=_text(_MATCHED_BY), part_index=exp.Literal.number(1)
    )
    return (
        exp.select(exp.column("hub_key"), exp.column("value"), exp.alias_(own, "own"))
        .from_(values)
        .where(_is("role", "name"))
        .where(exp.Like(this=ref, expression=_text(f"%{_MATCHED_BY}%")))
    )


def _aliased() -> exp.Expr:
    """Whether an alias matched a row of ``l``, over its record's names in ``v``: its record was
    matched by one the row's column holds, and its own name is none an alias stands for."""

    def some(test: exp.Expr) -> exp.Expr:
        one, none = exp.Literal.number(1), exp.Literal.number(0)
        return exp.Max(this=exp.Case(ifs=[exp.If(this=test, true=one)], default=none))

    its_name = _eq(exp.column("value", "v"), exp.column("norm_value", "l"))
    its_column = _eq(exp.column("own", "v"), exp.column("source_ref", "l"))
    matched = exp.and_(
        _eq(exp.column("rung", "l"), _text(RUNGS[RUNG_NAME])),
        _eq(some(its_column), exp.Literal.number(1)),
        _eq(some(its_name), exp.Literal.number(0)),
    )
    return exp.Case(ifs=[exp.If(this=matched, true=exp.true())], default=exp.false())


def rules_sql(
    links: exp.Table,
    names: tuple[exp.Table, exp.Table] | None,
    entity: str,
    columns: Mapping[str, Collection[str]],
) -> str:
    """The governed count of ``entity``'s member rows of one domain by source table, the column
    whose value their rule compared (NULL for a rule that compares no linked value), rung, key
    space and whether an alias matched them (:data:`RULES_READ`). ``columns``: those the reader is
    served, by table. ``names``: the entity's hub and values table, None for a reader not served
    both, who is told no alias. The links reach the values through the hub, each join an approved
    relationship, as the governed pipeline holds any read to (V002).

    A row is matched by an alias when its record was, by one its column holds, and the row's own
    name is not the one an alias stands for. So a row whose column matched its record both by an
    alias and by another plain name is counted as the alias's: a link does not say which."""
    picked = ("hub_key", "row_key", "source_ref", "norm_value", "source_table", "rung")
    linked = (
        exp.select(
            *(exp.column(c) for c in (*picked, "rung_key_space", "score")),
            exp.alias_(_deciding_column(), "decided_by"),
        )
        .from_(links)
        .where(exp.and_(_members(entity), _served(columns)))
    )
    keys = ("source_table", "decided_by", "rung", "rung_key_space")
    grouped = [exp.column(c, "l") for c in (*keys, "row_key")]
    rows = exp.select(
        *(c.copy() for c in grouped),
        exp.alias_(exp.false() if names is None else _aliased(), "aliased"),
        exp.alias_(exp.Max(this=exp.column("score", "l")), "score"),
    ).from_(linked.subquery("l"))
    if names is not None:
        hub, values = names
        on_hub = exp.column("hub_key", "h")
        rows = rows.join(
            exp.alias_(hub, "h", table=True),
            on=_eq(on_hub, exp.column("hub_key", "l")),
            join_type="left",
        ).join(
            _alias_names(values).subquery("v"),
            on=_eq(exp.column("hub_key", "v"), on_hub.copy()),
            join_type="left",
        )
    rows = rows.group_by(*grouped)
    compared = [_text(RUNGS[r]) for r in (RUNG_IDENTIFIER, RUNG_NAME, RUNG_KEY)]
    score = exp.column("score", "r")
    by = [exp.column(c, "r") for c in (*keys, "aliased")]
    return (
        exp.select(
            *(c.copy() for c in by),
            exp.alias_(exp.Count(this=exp.Star()), "matched_rows"),
            exp.alias_(exp.Min(this=score.copy()), "least"),
            exp.alias_(exp.Max(this=score.copy()), "greatest"),
        )
        .from_(rows.subquery("r"))
        # A compared row's other links hold values its rule did not compare.
        .where(
            exp.or_(
                exp.column("decided_by", "r").is_(exp.null()).not_(),
                exp.In(this=exp.column("rung", "r"), expressions=compared).not_(),
            )
        )
        .group_by(*(c.copy() for c in by))
        .order_by(*(c.copy() for c in by))
        .sql(dialect="postgres")
    )
