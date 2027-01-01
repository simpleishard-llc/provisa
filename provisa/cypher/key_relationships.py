# Copyright (c) 2026 Kenneth Stott
# Canary: 6c1f7d52-0f0e-4b6a-9a55-2b7d9e4c81fa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Cypher write of a relationship a foreign key gives (REQ-665, amended 2026-12-29): what could
update the model does, otherwise it goes into the session.

- :func:`plan_of` says, from the model alone, which end's row holds the key, which of its
  properties name the other end's row, and, where no write of the key can make the relationship,
  why it is the session's. A key the role does not read as it is stored (hidden, masked, faked)
  always is: neither what is done nor what is said depends on where the row points.
- :func:`relate` makes one between two rows: nothing where the row points there already, else the
  key set by a governed UPDATE whose own WHERE is the row's key column being empty, so of two
  writers at once neither overwrites the other. What was decided goes to the caller's
  :func:`deciding`, which keeps the relationship in the session where it was not made.
- :func:`create` writes a new row with the key in its INSERT.
- :func:`cleared` gives the properties a DELETE of one empties, refusing by name.
"""

# Requirements: REQ-665, REQ-2176

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

import sqlglot.expressions as exp

from provisa.compiler.sql_types import key_list
from provisa.core.statement_warnings import ServerWarning
from provisa.cypher import counters
from provisa.gql.label_map import CypherLabelMap, NodeMapping, RelationshipMapping

if TYPE_CHECKING:
    from provisa.cypher.write_translator import WriteAST, WriteTranslator

#: Why a relationship is kept in the session. Each is said whatever the row holds, never a
#: refusal's own words, which may name a rule or a column the role does not read.
HAS_PROPERTIES = "it has properties, which a key column does not hold"
NO_ONE_ROW = "the key it joins on does not name exactly one row"
NOT_THE_ROLES = "this role may not write the key that relates them"
NOT_THE_SOURCES = "the source of the row holding the key does not take the write"
HELD = "the row holding the key already has another, or is not one this role may change"


@dataclass(frozen=True)
class KeyPlan:
    """How a relationship a foreign key gives is written between a ``start`` and an ``end`` row."""

    rel_type: str
    #: Whether the start's row holds the key (else the end's), and the two ends' nodes by that.
    start_holds: bool
    holder: NodeMapping
    other: NodeMapping
    #: Why no write of the key makes it; None where one can.
    kept: str | None
    #: Each key property of the holder's row, with the property of the other's it is equal to.
    pairs: tuple[tuple[str, str], ...] = ()
    #: The properties naming the holder's own row.
    row_key: tuple[str, ...] = ()


def by_key(rel: RelationshipMapping) -> bool:
    """Whether ``rel`` is a registered foreign key's: a column of one end equal to a column of the
    other. One on a constant, an expression or a function is none."""
    return (
        rel.via is None
        and rel.registered
        and rel.source_constant is None
        and rel.source_expr is None
        and rel.target_expr is None
    )


def of_key_type(label_map: CypherLabelMap, rel_type: str) -> bool:
    """Whether a relationship ``rel_type`` may be a foreign key's."""
    return any(r.rel_type == rel_type and by_key(r) for r in label_map.relationships.values())


def _read_plainly(nm: NodeMapping, columns: Sequence[str]) -> tuple[str, ...] | None:
    """The property of each of ``columns``, None where the role does not read one of them as it is
    stored: it is hidden from the role, or read through a mask."""
    facts = nm.column_facts
    assert facts is not None, f"{nm.label} is written over a label map built for writes"
    served = {*nm.physical_properties.values(), *nm.properties.values()}
    if not served.issuperset(columns):
        return None
    props = tuple(nm.property_of(c) for c in columns)
    return None if facts.masked.intersection(props) else props


def plan_of(between: list[RelationshipMapping], start: NodeMapping, end: NodeMapping) -> KeyPlan:
    """The plan of a relationship from a ``start`` row to an ``end`` row, by the foreign keys the
    model declares it by (``between``, each :func:`by_key`)."""
    rel = between[0]
    source, target = key_list(rel.join_source_column), key_list(rel.join_target_column)
    # The end the key names one row of is the one joined on its own registered key.
    names_end = bool(end.pk_columns) and set(target) == set(end.pk_columns)
    names_start = bool(start.pk_columns) and set(source) == set(start.pk_columns)
    start_holds = not rel.many if names_end == names_start else names_end
    if start_holds:
        holder, other, key, referenced = start, end, source, target
    else:
        holder, other, key, referenced = end, start, target, source
    ends = (rel.rel_type, start_holds, holder, other)
    if not start.key_readable or not end.key_readable:
        return KeyPlan(*ends, NOT_THE_ROLES)
    names_one = names_end or names_start
    if not names_one or not holder.pk_columns or len({r.join for r in between}) > 1:
        return KeyPlan(*ends, NO_ONE_ROW)
    held = _read_plainly(holder, key)
    named = _read_plainly(other, referenced)
    row_key = _read_plainly(holder, holder.pk_columns)
    if held is None or named is None or row_key is None:
        return KeyPlan(*ends, NOT_THE_ROLES)
    return KeyPlan(*ends, None, tuple(zip(held, named, strict=True)), row_key)


def same(a: Any, b: Any) -> bool:
    """Whether two key values are one: a key read through one type and written in another (an
    integer and its text) is the same key. An empty key is no key."""
    return a is not None and b is not None and (a == b or str(a) == str(b))


# --- what was decided ----------------------------------------------------------------------------


@dataclass
class Deciding:
    """What one governed write decided of the relationships it was to make."""

    #: The key properties the row its CREATE makes is given for them, and how many they are.
    added: dict[str, Any]
    links: int
    decided: bool = False
    #: Why they are the session's; None where they are the model's.
    kept: str | None = None

    def is_(self, kept: str | None) -> None:
        self.decided, self.kept = True, kept


_open: ContextVar[Deciding | None] = ContextVar("provisa_key_relationship", default=None)


@contextmanager
def deciding(added: dict[str, Any], links: int = 1) -> Generator[Deciding]:
    """The governed write made inside the block decides ``links`` relationships of foreign keys,
    for a caller that keeps in the session what it did not make. Only inside one is any written: a
    statement with no session to keep it in is refused by name."""
    found = Deciding(added, links)
    token = _open.set(found)
    try:
        yield found
    finally:
        _open.reset(token)


def open_decision() -> Deciding | None:
    """What the governed write being made is to decide, None where it decides nothing."""
    return _open.get()


def kept_warning(rel_type: str, reason: str) -> ServerWarning:
    """What an answer says of a relationship kept in the session only."""
    return ServerWarning(
        code="cypher.relationship_kept_in_session",
        params={"type": rel_type, "reason": reason},
        message=f"The relationship {rel_type} was kept in the session only: {reason}",
    )


def _not_taken(exc: Exception) -> str | None:
    """Why the model did not take a write refused with ``exc``: the role's rights, or what its
    source takes. None for any other error, which is the statement's own."""
    from provisa.compiler.write_admission import (
        ViewTakesNoWrite,
        WriteFormNotSupported,
        WriteNotSupported,
    )

    if isinstance(exc, (ViewTakesNoWrite, WriteNotSupported, WriteFormNotSupported)):
        return NOT_THE_SOURCES
    if isinstance(exc, PermissionError):
        return NOT_THE_ROLES
    return None


# --- the writes ----------------------------------------------------------------------------------


async def relate(
    ast: "WriteAST",
    plan: KeyPlan,
    translator: "WriteTranslator",
    provided: dict[str, Any],
    read: Any,
    write: Any,
    decision: Deciding,
) -> None:
    """Make the relationship ``ast`` creates between the two rows it matches by their keys."""
    if plan.kept is not None:
        return decision.is_(plan.kept)

    async def pointed() -> list[tuple[Any, Any]] | None:
        """Each key property's value in the holder's row, and the value naming the other's; None
        where the two rows are not there, as where one was deleted since the statement read it."""
        answers = [(await read(q, p))[1] for q, p in translator.matched_reads(ast, provided)]
        rows = translator.pairs(ast, answers)
        if len(rows) != 1:
            return None
        width = len(plan.pairs)
        start, end = rows[0][:width], rows[0][width:]
        return list(zip(start, end) if plan.start_holds else zip(end, start))

    def there(values: list[tuple[Any, Any]] | None) -> bool:
        return values is not None and all(same(held, named) for held, named in values)

    found = await pointed()
    if there(found):
        return decision.is_(None)
    if found is None or any(named is None for _, named in found):
        return decision.is_(NO_ONE_ROW)
    if any(held is not None and not same(held, named) for held, named in found):
        return decision.is_(HELD)
    try:
        _, _, rowcount = await write(_setting(ast, plan, translator, provided, found), [])
    except Exception as exc:  # allow-ble: raised on unless it is the model not taking the write
        why = _not_taken(exc)
        if why is None:
            raise
        return decision.is_(why)
    if rowcount == 1:
        counters.count(relationships_created=1)
        return decision.is_(None)
    # Another writer was there first, the role may not change the row, or the source counts
    # nothing: what the row holds now says which.
    if not there(await pointed()):
        return decision.is_(HELD)
    if rowcount is None:
        counters.unknown("the source reported no row count for UPDATE")
    decision.is_(None)


def _setting(
    ast: "WriteAST",
    plan: KeyPlan,
    translator: "WriteTranslator",
    provided: dict[str, Any],
    found: list[tuple[Any, Any]],
) -> exp.Update:  # pyright: ignore[reportPrivateImportUsage]  # lib omits __all__
    """The UPDATE setting each empty key property of the holder's row, where they are empty still
    and the others are as they were read."""
    from provisa.cypher.write_translator import (
        _all,
        _eq,
        _read_column_expr,
        _update,
        _write_value,
        _written_column,
    )

    holder = plan.holder
    types = dict(holder.property_types)
    variable = ast.variable if plan.start_holds else ast.end
    [matched] = [n for n in ast.matched if n.variable == variable]
    stated = dict(
        zip(matched.props, counters.set_values(list(matched.props.values()), provided), strict=True)
    )
    where = [
        _eq(_read_column_expr(holder, p), _write_value(stated[p], types[p])) for p in plan.row_key
    ]
    sets = []
    for (prop, _), (held, named) in zip(plan.pairs, found, strict=True):
        value = _write_value(named, types[prop])
        column = _read_column_expr(holder, prop)
        if held is None:
            sets.append(_eq(_written_column(holder, prop), value))
            where.append(exp.Is(this=column, expression=exp.Null()))
        elif prop not in plan.row_key:
            where.append(_eq(column, value))
    return _update(translator._qualified_table(holder), sets, _all(where))


async def create(
    ast: "WriteAST",
    translator: "WriteTranslator",
    provided: dict[str, Any],
    write: Any,
    decision: Deciding,
) -> None:
    """The row ``ast`` creates, written with the key of the relationships ``decision`` gives it.
    Where the model takes the row and not its key, the row alone: they are the session's."""
    from provisa.cypher.write_translator import (
        _KEY_PARAM,
        CypherParam,
        CypherWriteParseError,
        bind_write_params,
        created_node,
    )

    per_row = created_node(translator, ast, provided)
    names = {prop: f"{_KEY_PARAM}key{i}" for i, prop in enumerate(decision.added)}
    given = {**provided, **{names[p]: v for p, v in decision.added.items()}}
    keyed = replace(ast, props={**ast.props, **{p: CypherParam(n) for p, n in names.items()}})
    try:
        await counters.written_rows(
            write,
            *bind_write_params(translator.statement(keyed), given),
            **per_row,
            relationships_created=decision.links,
        )
    except Exception as exc:  # allow-ble: raised on unless it is the model not taking the key
        why = _not_taken(exc)
        if why is None or not decision.added:
            raise
        holder = translator._resolve_mapping(ast.label)
        columns = holder.key_columns or (holder.id_column,)
        unnamed = [p for p in map(holder.property_of, columns) if p not in ast.props]
        if unnamed:
            with (
                counters.only_judged()
            ):  # a row the role may not make is refused as that, named or not
                await write(*bind_write_params(translator.statement(ast), provided))
            # Kept in the session, a relationship names the row it is of by its key.
            raise CypherWriteParseError(
                f"a relationship of the {holder.label} this creates is kept in the session "
                f"({why}), which names the row by its {', '.join(unnamed)}: state it"
            ) from exc
        await counters.written_rows(
            write, *bind_write_params(translator.statement(ast), provided), **per_row
        )
        return decision.is_(why)
    decision.is_(None)


def cleared(plan: KeyPlan) -> list[str]:
    """The key properties of the holder's row a DELETE of the relationship empties: those that may
    be empty and are no part of the row's own key. Refused by name where there is none."""
    from provisa.cypher.write_translator import CypherWriteParseError

    if plan.kept is not None:
        raise CypherWriteParseError(f"a {plan.rel_type} relationship is not deleted: {plan.kept}")
    facts = plan.holder.column_facts
    assert facts is not None, "a plan is made of nodes built for writes"
    emptied = [p for p, _ in plan.pairs if p not in facts.not_null and p not in plan.row_key]
    if not emptied:
        held = ", ".join(p for p, _ in plan.pairs)
        raise CypherWriteParseError(
            f"a {plan.rel_type} relationship is the {held} of its {plan.holder.label}, which may "
            f"not be empty, so it is not deleted: set {held} to another row's key, or delete the "
            f"{plan.holder.label}"
        )
    return emptied
