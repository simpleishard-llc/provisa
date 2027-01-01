# Copyright (c) 2026 Kenneth Stott
# Canary: 777ee792-0015-41bc-93e6-953320c57dc9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-03, ENTITY MAP AND INSTANCE GRAPH): finding the one hub row the
instance graph opens on, by name, alias or identifier.

The text searched for is normalized as a source's value is: by the entity's name rules for a name,
by each identifier kind's rules for an identifier of that kind. A hub row is found where one of its
values holds the text, so a part of a name or of an identifier finds it; a steward's alias finds
the rows of the name it stands for. The rows are read through the governed pipeline as the
caller's role, and an excluded or retired row is never found."""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

from sqlglot import exp

from provisa.api.mcp.entity_tools import _governed, _hub, _live, _values, hub_built
from provisa.entities import groundings, store
from provisa.entities.model import KEY_ROLE

if TYPE_CHECKING:
    from provisa.core.database import Connection, Database

#: The most hub rows one search answers with; a search finding more says so.
ROWS_SHOWN = 20


@dataclass(frozen=True)
class RowSearch:
    """What a hub row's values are compared with: a part of a name, the whole names the aliases
    holding the text stand for, a part of an identifier by its kind, and a part of an authoritative
    key (compared as written)."""

    name: str | None
    alias_names: tuple[str, ...] = ()
    identifiers: Mapping[str, str] = field(default_factory=dict)
    key: str | None = None


def _text(value: str) -> exp.Expr:
    return exp.Literal.string(value)


def _value() -> exp.Expr:
    return exp.column("value", table="v")


def _holds(text: str) -> exp.Expr:
    """The value holds ``text``: a position test, so no character of it is a pattern."""
    return exp.GT(
        this=exp.StrPosition(this=_value(), substr=_text(text)), expression=exp.Literal.number(0)
    )


def _of_role(role: str, *tests: exp.Expr) -> exp.Expr:
    return exp.and_(exp.EQ(this=exp.column("role", table="v"), expression=_text(role)), *tests)


def _tests(search: RowSearch) -> tuple[list[exp.Expr], list[exp.Expr]]:
    """The values that find a row, and those among them that are the text itself."""
    found: list[exp.Expr] = []
    exact: list[exp.Expr] = []

    def whole(names: tuple[str, ...]) -> exp.Expr:
        return exp.In(this=_value(), expressions=[_text(n) for n in names])

    if search.name is not None:
        found.append(_of_role("name", _holds(search.name)))
        exact.append(_of_role("name", whole((search.name,))))
    if search.alias_names:
        found.append(_of_role("name", whole(search.alias_names)))
    for kind, text in sorted(search.identifiers.items()):
        of_kind = exp.EQ(this=exp.column("key_space", table="v"), expression=_text(kind))
        found.append(_of_role("identifier", of_kind, _holds(text)))
        exact.append(_of_role("identifier", of_kind.copy(), whole((text,))))
    if search.key is not None:
        found.append(_of_role(KEY_ROLE, _holds(search.key)))
        exact.append(_of_role(KEY_ROLE, whole((search.key,))))
    return found, exact


def rows_sql(entity: str, search: RowSearch | None) -> str:
    """The governed read of the hub rows of ``entity`` that ``search`` finds, a row holding the
    text itself before one holding it as a part; every row by its name where there is no search.
    One row more than is shown, which says there are more."""
    cols = [exp.column("hub_key", table="h"), exp.column("display_name", table="h")]
    select = exp.select(*cols).from_(_hub(entity, "h"))
    order: list[exp.Expr] = [c.copy() for c in reversed(cols)]
    if search is None:
        select = select.where(_live("h"))
    else:
        found, exact = _tests(search)
        is_exact = exp.Case(
            ifs=[exp.If(this=exp.or_(*exact), true=exp.Literal.number(1))],
            default=exp.Literal.number(0),
        )
        select = (
            select.select(exp.alias_(exp.Max(this=is_exact), "exact_match"))
            .join(
                _values(entity, "v"),
                on=exp.EQ(
                    this=exp.column("hub_key", table="v"),
                    expression=exp.column("hub_key", table="h"),
                ),
            )
            .where(exp.and_(_live("h"), exp.or_(*found)))
            .group_by(*(c.copy() for c in cols))
        )
        order = [exp.Ordered(this=exp.column("exact_match"), desc=True), *order]
    return select.order_by(*order).limit(ROWS_SHOWN + 1).sql(dialect="postgres")


async def _search_of(conn: "Connection", entity: str, text: str, role: str) -> RowSearch | None:
    """``text`` as entity ``entity``'s values are normalized; None where no value can hold it: it
    is a negative alias, or normalizes to nothing under every rule. An alias finds a row for a role
    shown the entity's aliases alone (REQ-2281, amended 2026-12-14)."""
    from provisa.api._entity_admission import built_as_told

    built = await built_as_told(conn, role, entity)
    name = await store.normalize_value(conn, built.name_rules, text)
    if name is not None and name in built.negative_aliases:
        return None
    sources = await groundings.entity_sources(conn, entity)
    identifiers: dict[str, str] = {}
    for kind in sorted({s["key_space"] for s in sources if s["role"] == "identifier"}):
        value = await store.normalize_value(conn, built.rules_for("identifier", kind), text)
        if value is not None:
            identifiers[kind] = value
    key = text.strip() if built.keyed else None
    if name is None and not identifiers and key is None:
        return None
    return RowSearch(
        name=name,
        alias_names=()
        if name is None
        else tuple(sorted({to for alias, to in built.aliases.items() if name in alias})),
        identifiers=identifiers,
        key=key,
    )


async def find_rows(pool: "Database", entity: str, text: str, role: str) -> dict:
    """The hub rows of ``entity`` that ``text`` finds, read as ``role``, and whether there are
    more than those answered. Blank text finds every row, the first by name answered. An entity
    not built yet has no rows."""
    from provisa.api.app import state

    async with pool.acquire() as acquired:
        conn = cast("Connection", acquired)
        if text.strip():
            search = await _search_of(conn, entity, text, role)
            if search is None:
                return {"rows": [], "more": False}
        else:
            from provisa.api._entity_admission import built_as_told

            await built_as_told(conn, role, entity)  # refuses one the store cannot build
            search = None
    if not await hub_built(state, entity):
        return {"rows": [], "more": False}
    rows = await _governed(rows_sql(entity, search), role)
    return {
        "rows": [{"hub_key": r[0], "display_name": r[1]} for r in rows[:ROWS_SHOWN]],
        "more": len(rows) > ROWS_SHOWN,
    }
