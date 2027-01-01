# Copyright (c) 2026 Kenneth Stott
# Canary: df3cbf02-1c72-4214-8d60-2d80ab21c4ee
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.


"""REQ-2281 (amended 2026-12-24, ONE CANONICAL MDM TABLE, AND EVERY EXTERNAL MDM IS MAPPED INTO IT;
THE CANONICAL MDM TABLE'S COLUMNS): the canonical MDM crosswalk table, read exactly.

One shape says who is the same as whom, one row per source record (:data:`COLUMNS`): the entity,
the MDM's master id, the source and table of the record by the names SQL serves, and the columns
that identify its row with their values, two JSON arrays of one length::

    company | M-1 | erp | vendors | ["country","vendor_no"] | ["US",88]

An external MDM is translated into it by one view, marked as an MDM mapping on the Tables page
(:mod:`provisa.entities.crosswalk_store`). Nothing here knows an MDM's own tables or keys.

Rows of one table sharing an entity and a master id are one record. Each row found is one row
locator observation (:func:`crosswalk_observations`) of the source row it names, in the space of
its own table (:attr:`Crosswalk.space`), so rows of any source sharing a master id merge at the
crosswalk rung (``build.RUNG_LOCATOR``). ``master_id`` ties them and is never a hub key.

The columns are named by the data, so a build first reads the distinct sets named
(:func:`named_sets`), reads each against the model (:func:`resolved`: a column a statement names
is always the registry's, never text of a row), then finds the rows of each set in one join.

A value is compared as its column's type: 1007, "1007" and "01007" find the same row of a numeric
column. A null among the keys matches nothing. A crosswalk row that finds no single row is never
dropped silently: it is one observation of role :data:`REFUSED_ROLE` in the crosswalk table's
domain with why (:data:`REFUSALS`), which resolution never reads and Context Health lists
(``runner.read_crosswalk_refusals``). Two crosswalk tables that disagree about a record are found
by the resolution (``build.Resolution``), which applies neither to it."""

# Requirements: REQ-2281

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sqlglot import exp

from provisa.entities.model import LOCATOR_ROLE, Entity
from provisa.entities.sql_tree import (
    aliased,
    and_all,
    case,
    cast,
    col,
    concat,
    count,
    derived,
    eq,
    func,
    gt,
    in_list,
    is_not_null,
    is_null,
    join,
    like,
    lit,
    not_,
    null_of,
    num,
    or_all,
    paren,
    query,
    row_key_expr,
    table_as,
    union_all,
)

__all__ = [
    "COLUMNS",
    "DISAGREE",
    "KINDS",
    "REFUSALS",
    "REFUSED_ROLE",
    "SPACE_PREFIX",
    "UNKNOWN_ENTITY",
    "Crosswalk",
    "MappedTable",
    "NamedSet",
    "ResolvedCrosswalk",
    "compared_text",
    "crosswalk_observations",
    "input_select",
    "names_row",
    "named_columns",
    "named_sets",
    "outcome_counts",
    "refused_observations",
    "resolved",
]

#: The columns of the canonical MDM crosswalk table.
COLUMNS: tuple[str, ...] = ("entity", "master_id", "source", "table", "columns", "keys")

#: The observation role of a crosswalk row that is not applied: never a node, a link or a value;
#: Context Health lists it by name.
REFUSED_ROLE = "crosswalk_refused"

#: Why a crosswalk row is not applied (the refusal's ``key_space``).
UNKNOWN_ENTITY = "unknown_entity"
NO_MASTER_ID = "no_master_id"
UNKNOWN_TABLE = "unknown_table"
UNKNOWN_COLUMNS = "unknown_columns"
BAD_KEYS = "bad_keys"
UNKNOWN_KEY = "unknown_key"
SEVERAL_ROWS = "several_rows"
DISAGREE = "mdms_disagree"
REFUSALS: tuple[str, ...] = (
    UNKNOWN_ENTITY,
    NO_MASTER_ID,
    UNKNOWN_TABLE,
    UNKNOWN_COLUMNS,
    BAD_KEYS,
    UNKNOWN_KEY,
    SEVERAL_ROWS,
    DISAGREE,
)

#: What the key space of every crosswalk table starts with (:attr:`Crosswalk.space`).
SPACE_PREFIX = "crosswalk:"

#: How a key value and its column's are compared: a whole number and any other number by value,
#: a boolean and a UUID in one case, a timestamp with or without its ``T``, all else as text.
KINDS: tuple[str, ...] = ("integer", "number", "boolean", "uuid", "timestamp", "text")

# A JSON array is read by regular expressions, the one form every engine writes: an engine without
# a guarded JSON parse fails the whole build on one malformed row. The escapes of a string are
# stood in for by two control characters first (JSON allows neither unescaped), so a string ends
# at the next quote.
_QUOTE, _BACKSLASH = "\x02", "\x01"
_SPACE = r"[ \t\r\n]*"
_VALUE = r'(?:"[^"\\]*"|-?[0-9][0-9.eE+-]*|true|false|null)'
_ANY = r'"?[^"]*"?'
_ZEROS_AFTER = (("([.][0-9]*[1-9])0+$", "\\1"), ("[.]0+$", ""))
_ZEROS_BEFORE = ("^(-?)0+([0-9])", "\\1\\2")


@dataclass(frozen=True)
class MappedTable:
    """A table feeding an entity, as a crosswalk row may name it: its source and the name SQL
    serves it by, its domain, registered name, the node the serving engine reads it by and the key
    columns that locate its rows, and each column by the name SQL serves it, with its registered
    name and how its values are compared (:data:`KINDS`)."""

    source_id: str
    name: str
    domain_id: str
    table_name: str
    table_ref: exp.Table
    key_columns: tuple[str, ...]
    columns: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class Crosswalk:
    """A table or view marked as an MDM mapping, as one entity's build reads it: its domain,
    registered name and table node, the registered name of each of :data:`COLUMNS` in that order,
    and the tables feeding the entity.

    ``entities`` (REQ-2281, a row naming no entity): the name of every entity in service, given to
    the build of one of them alone (``plans.load_plans``: the first by name), which lists each row
    naming none of them (:data:`UNKNOWN_ENTITY`); None for every other build, so each such row is
    listed once."""

    domain_id: str
    table_name: str
    table_ref: exp.Table
    columns: tuple[str, ...]
    tables: tuple[MappedTable, ...]
    entities: tuple[str, ...] | None = None

    @property
    def space(self) -> str:
        """The key space its master ids are compared in: its own, so no other table's meet them."""
        return f"{SPACE_PREFIX}{self.domain_id}.{self.table_name}"

    @property
    def domains(self) -> frozenset[str]:
        """The domains its observations are written to: its own (what is not applied) and that of
        each table its rows may name."""
        return frozenset({self.domain_id, *(t.domain_id for t in self.tables)})

    def column(self, name: str) -> str:
        """The registered name of canonical column ``name``."""
        return self.columns[COLUMNS.index(name)]


@dataclass(frozen=True)
class NamedSet:
    """One source, table and set of columns a crosswalk table's rows name, as they write it, read
    against the model: the table and its columns (registered name and kind, in the order named),
    or why there are none."""

    source: str | None
    table: str | None
    columns: str | None
    reason: str | None = None
    mapped: MappedTable | None = None
    held: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ResolvedCrosswalk:
    """A crosswalk table with the sets its rows name now."""

    crosswalk: Crosswalk
    sets: tuple[NamedSet, ...]


def _text(crosswalk: Crosswalk, name: str, alias: str = "x") -> exp.Expr:
    return cast(col(crosswalk.column(name), alias, quoted=True), "TEXT")


def _of(entity: Entity, crosswalk: Crosswalk) -> exp.Expr:
    return eq(_text(crosswalk, "entity"), lit(entity.name))


def _of_none(crosswalk: Crosswalk, entities: Sequence[str]) -> exp.Expr:
    """A crosswalk row (``x``) naming none of ``entities``: its entity empty, null or another
    name, the exact complement of :func:`_of` over them."""
    written = _text(crosswalk, "entity")
    return paren(or_all([is_null(written), not_(in_list(written.copy(), entities))]))


def input_select(crosswalk: Crosswalk, columns: Iterable[tuple[str, str]]) -> exp.Select:
    """The crosswalk table as an input of a link view it feeds, in the view's ``columns``: what
    the view's definition says it reads."""
    return query(
        [
            aliased(
                _text(crosswalk, "master_id") if name == "raw_value" else null_of(kind),
                name,
            )
            for name, kind in columns
        ],
        table_as(crosswalk.table_ref, "x"),
    )


def named_sets(entity: Entity, crosswalk: Crosswalk) -> exp.Select:
    """Each source, table and set of columns the rows of ``entity`` name, once."""
    return query(
        [aliased(_text(crosswalk, n), f"x_{n}") for n in ("source", "table", "columns")],
        table_as(crosswalk.table_ref, "x"),
        where=_of(entity, crosswalk),
        distinct=True,
    )


def named_columns(text: str | None) -> tuple[str, ...] | None:
    """The column names of the JSON array ``text``; None where it is not an array of one or more
    different names."""
    if text is None:
        return None
    try:
        names = json.loads(text)
    except json.JSONDecodeError:
        return None  # a row's own text: refused by name (UNKNOWN_COLUMNS), never dropped
    if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
        return None
    return tuple(names) if len(set(names)) == len(names) else None


def _resolved_set(
    crosswalk: Crosswalk, source: str | None, table: str | None, columns: str | None
) -> NamedSet:
    found = [t for t in crosswalk.tables if (t.source_id, t.name) == (source, table)]
    if len(found) != 1:
        return NamedSet(source, table, columns, reason=UNKNOWN_TABLE)
    [mapped] = found
    served = {name: (registered, kind) for name, registered, kind in mapped.columns}
    names = named_columns(columns)
    if names is None or not set(names) <= set(served):
        return NamedSet(source, table, columns, reason=UNKNOWN_COLUMNS)
    return NamedSet(source, table, columns, mapped=mapped, held=tuple(served[n] for n in names))


def resolved(crosswalk: Crosswalk, rows: Iterable[Sequence[str | None]]) -> ResolvedCrosswalk:
    """``crosswalk`` with ``rows`` (what :func:`named_sets` reads) against the tables feeding its
    entity: a set naming no single one of them, or a column it does not have, says why."""
    ordered = sorted(rows, key=lambda r: tuple(v or "" for v in r))
    return ResolvedCrosswalk(crosswalk, tuple(_resolved_set(crosswalk, *r) for r in ordered))


# -- a key value, as SQL compares it ---------------------------------------------------------------


def _replaced(value: exp.Expr, pairs: Iterable[tuple[str, str]]) -> exp.Expr:
    for old, new in pairs:
        value = func("replace", value, lit(old), lit(new))
    return value


def _rewritten(value: exp.Expr, pattern: str, new: str) -> exp.Expr:
    return func("regexp_replace", value, lit(pattern), lit(new))


def _standing(keys: exp.Expr) -> exp.Expr:
    """The JSON text ``keys`` with each escaped quote and backslash stood in for."""
    return _replaced(keys, [("\\\\", _BACKSLASH), ('\\"', _QUOTE), ("\\/", "/")])


def _array(items: Sequence[str]) -> str:
    return f"^{_SPACE}\\[" + ",".join(f"{_SPACE}{i}{_SPACE}" for i in items) + f"\\]{_SPACE}$"


def _is_array(standing: exp.Expr, length: int) -> exp.Expr:
    """Whether ``standing`` is a JSON array of ``length`` values, none an array or an object."""
    return exp.RegexpLike(this=standing, expression=lit(_array([_VALUE] * length)))


def _item(standing: exp.Expr, length: int, position: int) -> exp.Expr:
    """The JSON text of the value at ``position`` of ``standing``, an array of ``length``."""
    items = [f"({_ANY})" if i == position else _ANY for i in range(length)]
    return func("trim", _rewritten(standing, _array(items), "\\1"))


def _said(item: exp.Expr) -> exp.Expr:
    """The text of a JSON value: a string's without its quotes and escapes, a number's or a
    boolean's as written, and NULL for null."""
    unquoted = func(
        "substring",
        item.copy(),
        num(2),
        exp.Sub(this=func("length", item.copy()), expression=num(2)),
    )
    return case(
        [
            (eq(item.copy(), lit("null")), null_of("TEXT")),
            (like(item.copy(), '"%'), _replaced(unquoted, [(_QUOTE, '"'), (_BACKSLASH, "\\")])),
        ],
        item,
    )


def _compared(value: exp.Expr, kind: str) -> exp.Expr:
    """A key value's text ``value`` as it is compared with a column of ``kind``."""
    if kind in ("integer", "number"):
        for pattern, new in (*_ZEROS_AFTER, _ZEROS_BEFORE):
            value = _rewritten(value, pattern, new)
        return value
    if kind in ("boolean", "uuid"):
        return func("lower", value)
    if kind == "timestamp":
        return func("replace", value, lit("T"), lit(" "))
    return value


def _held(column: str, kind: str) -> exp.Expr:
    """A source column (of ``t``) of ``kind`` as a key value is compared with it: a whole number's
    text is already the one its value has."""
    text = cast(col(column, "t", quoted=True), "TEXT")
    return text if kind == "integer" else _compared(text, kind)


def _numeric_text(text: str) -> str:
    for pattern, new in (*_ZEROS_AFTER, _ZEROS_BEFORE):
        text = re.sub(pattern, new, text)
    return text


def compared_text(kind: str, text: str) -> str:
    """A key value's text as it is compared with a column of ``kind``: what :func:`_compared`
    gives in SQL, of a value already read."""
    if kind in ("integer", "number"):
        return _numeric_text(text)
    if kind in ("boolean", "uuid"):
        return text.lower()
    return text.replace("T", " ") if kind == "timestamp" else text


def _same(kind: str, said: str, held: str) -> bool:
    return compared_text(kind, said) == compared_text(kind, held)


def names_row(keys: str | None, held: Sequence[tuple[str, str | None]]) -> bool:
    """REQ-2450: whether the JSON array ``keys`` names the row whose columns, in the order the
    crosswalk row names them, are of these kinds and hold these values as text: the comparison the
    build makes in SQL, of one row already read."""
    if keys is None:
        return False
    try:
        # Each number as it is written: 0.10 and 1e3 are compared as their text, as in SQL.
        values = json.loads(keys, parse_int=str, parse_float=str)
    except json.JSONDecodeError:
        return False  # such a row was refused by the build (BAD_KEYS) and named no row
    if not isinstance(values, list) or len(values) != len(held):
        return False
    for value, (kind, text) in zip(values, held, strict=True):
        if isinstance(value, bool):
            value = "true" if value else "false"
        if not isinstance(value, str) or text is None or not _same(kind, value, text):
            return False
    return True


# -- the observations ------------------------------------------------------------------------------


def _part(value: exp.Expr) -> exp.Expr:
    return func("coalesce", value, lit(""))


def _record(crosswalk: Crosswalk) -> exp.Expr:
    """What a crosswalk row says it names, as a person reads it:
    ``erp.vendors ["country","vendor_no"] = ["US",88]``."""
    return concat(
        [
            _part(_text(crosswalk, "source")),
            lit("."),
            _part(_text(crosswalk, "table")),
            lit(" "),
            _part(_text(crosswalk, "columns")),
            lit(" = "),
            _part(_text(crosswalk, "keys")),
        ]
    )


def _names(crosswalk: Crosswalk, named: NamedSet) -> exp.Expr:
    """A crosswalk row (``x``) that writes the source, table and columns of ``named``."""
    said = (("source", named.source), ("table", named.table), ("columns", named.columns))
    return and_all(
        [
            is_null(_text(crosswalk, name))
            if value is None
            else eq(_text(crosswalk, name), lit(value))
            for name, value in said
        ]
    )


def _key(position: int) -> str:
    return f"k{position}"


def _rows_of(entity: Entity, crosswalk: Crosswalk, named: NamedSet) -> exp.Select:
    """The crosswalk rows of ``entity`` that name ``named``: each its master id, what it names
    and, where the set was read, whether its keys are an array of as many values (``ok``) and each
    value as its column is compared (``k0``, ``k1``...)."""
    rows = query(
        [
            aliased(_text(crosswalk, "master_id"), "master_id"),
            aliased(_record(crosswalk), "record"),
            aliased(_standing(_text(crosswalk, "keys")), "j"),
        ],
        table_as(crosswalk.table_ref, "x"),
        where=and_all([_of(entity, crosswalk), _names(crosswalk, named)]),
    )
    if named.reason is not None:
        return query([col("master_id", "a"), col("record", "a")], derived(rows, "a"))
    n = len(named.held)
    items = query(
        [
            col("master_id", "a"),
            col("record", "a"),
            aliased(case([(_is_array(col("j", "a"), n), num(1))], num(0)), "ok"),
            *(aliased(_item(col("j", "a"), n, i), f"e{i}") for i in range(n)),
        ],
        derived(rows, "a"),
    )
    return query(
        [
            col("master_id", "b"),
            col("record", "b"),
            col("ok", "b"),
            *(
                aliased(
                    case(
                        [(eq(col("ok", "b"), num(1)), _compared(_said(col(f"e{i}", "b")), kind))],
                        null_of("TEXT"),
                    ),
                    _key(i),
                )
                for i, (_column, kind) in enumerate(named.held)
            ),
        ],
        derived(items, "b"),
    )


def _found(entity: Entity, crosswalk: Crosswalk, named: NamedSet) -> exp.Select:
    """Each set of key values the rows naming ``named`` give, once, with how many rows of its
    table hold it (``n``) and the key of one (``row_key``), exactly the key the table's own
    observations locate the row by."""
    mapped = named.mapped
    assert mapped is not None  # asked of a set that was read against the model
    keys = [col(_key(i), "g") for i in range(len(named.held))]
    given = query(
        [col(_key(i), "d") for i in range(len(named.held))],
        derived(_rows_of(entity, crosswalk, named), "d"),
        where=eq(col("ok", "d"), num(1)),
        distinct=True,
    )
    row_key = row_key_expr(
        entity.name, mapped.table_name, mapped.key_columns, lambda c: col(c, "t", quoted=True)
    )
    rows = query(
        [
            *(aliased(k.copy(), k.name) for k in keys),
            aliased(row_key, "row_key"),
        ],
        derived(given, "g"),
        joins=[
            join(
                table_as(mapped.table_ref, "t"),
                and_all(
                    [
                        eq(_held(column, kind), key.copy())
                        for (column, kind), key in zip(named.held, keys, strict=True)
                    ]
                ),
            )
        ],
    )
    held = [col(_key(i), "h") for i in range(len(named.held))]
    return query(
        [
            *held,
            aliased(func("min", col("row_key", "h")), "row_key"),
            aliased(count(col("row_key", "h"), distinct=True), "n"),
        ],
        derived(rows, "h"),
        group=[h.copy() for h in held],
    )


def _outcomes(entity: Entity, crosswalk: Crosswalk, named: NamedSet) -> exp.Select:
    """Each crosswalk row naming ``named``: its master id, what it names, the key of the one row
    it finds, or why it is not applied (``reason``), the first in :data:`REFUSALS`' order."""
    master = col("master_id", "d")
    no_master = paren(or_all([is_null(master.copy()), eq(master.copy(), lit(""))]))
    if named.reason is not None:
        return query(
            [
                col("master_id", "d"),
                col("record", "d"),
                aliased(null_of("TEXT"), "row_key"),
                aliased(case([(no_master, lit(NO_MASTER_ID))], lit(named.reason)), "reason"),
            ],
            derived(_rows_of(entity, crosswalk, named), "d"),
        )
    reason = case(
        [
            (no_master, lit(NO_MASTER_ID)),
            (eq(col("ok", "d"), num(0)), lit(BAD_KEYS)),
            (is_null(col("n", "f")), lit(UNKNOWN_KEY)),
            (gt(col("n", "f"), num(1)), lit(SEVERAL_ROWS)),
        ],
        null_of("TEXT"),
    )
    return query(
        [
            col("master_id", "d"),
            col("record", "d"),
            col("row_key", "f"),
            aliased(reason, "reason"),
        ],
        derived(_rows_of(entity, crosswalk, named), "d"),
        joins=[
            join(
                derived(_found(entity, crosswalk, named), "f"),
                and_all([eq(col(_key(i), "f"), col(_key(i), "d")) for i in range(len(named.held))]),
                side="LEFT",
            )
        ],
    )


def outcome_counts(entity: Entity, walk: ResolvedCrosswalk) -> exp.Query:
    """REQ-2371: what a build would do with each row of ``walk`` naming ``entity``, counted: for
    each set its rows name (its position in ``walk.sets``), each reason a row of it is not applied
    (NULL: it finds its row), how many rows, and the first and last thing such rows name."""
    counted: list[exp.Query] = []
    for position, named in enumerate(walk.sets):
        counted.append(
            query(
                [
                    aliased(num(position), "named_set"),
                    aliased(col("reason", "o"), "reason"),
                    aliased(count(), "n"),
                    aliased(func("min", col("record", "o")), "first_record"),
                    aliased(func("max", col("record", "o")), "last_record"),
                ],
                derived(_outcomes(entity, walk.crosswalk, named), "o"),
                group=[col("reason", "o")],
            )
        )
    return union_all(counted)


def _observation(
    entity: Entity,
    crosswalk: Crosswalk,
    *,
    row_key: exp.Expr,
    source_table: str,
    role: str,
    key_space: exp.Expr,
    raw_value: exp.Expr,
    canonical: exp.Expr,
    norm_value: exp.Expr | None = None,
) -> list[exp.Expr]:
    """An observation row's columns, in the observation table's order (``build.OBS_COLUMNS``):
    ``norm_value`` is ``raw_value`` unless given (a refusal's is the entity its row names)."""
    master = crosswalk.column("master_id")
    return [
        aliased(lit(entity.name), "entity"),
        aliased(row_key, "row_key"),
        aliased(lit(f"{crosswalk.table_name}.{master}"), "source_ref"),
        aliased(lit(source_table), "source_table"),
        aliased(lit(master), "source_column"),
        aliased(lit(role), "role"),
        aliased(key_space, "key_space"),
        aliased(raw_value, "raw_value"),
        aliased(raw_value.copy() if norm_value is None else norm_value, "norm_value"),
        aliased(null_of("TIMESTAMP"), "seen_at"),
        aliased(canonical, "canonical"),
        aliased(null_of("DOUBLE PRECISION"), "score"),
        aliased(null_of("TEXT"), "served_name"),
    ]


def crosswalk_observations(
    entity: Entity, crosswalks: "Iterable[ResolvedCrosswalk]", domain_id: str
) -> list[exp.Select]:
    """Domain ``domain_id``'s row locator observations from ``crosswalks``: one per master id of
    each row of the domain's tables they name, its value the master id and beside it
    (``canonical``) what the crosswalk row names."""
    out: list[exp.Select] = []
    for r in crosswalks:
        by_table: dict[str, list[NamedSet]] = {}
        for named in r.sets:
            if named.mapped is not None and named.mapped.domain_id == domain_id:
                by_table.setdefault(named.mapped.table_name, []).append(named)
        for table_name, sets in sorted(by_table.items()):
            outcomes = union_all([_outcomes(entity, r.crosswalk, named) for named in sets])
            found = query(
                [
                    aliased(col("master_id", "o"), "master_id"),
                    aliased(col("row_key", "o"), "row_key"),
                    aliased(func("min", col("record", "o")), "record"),
                ],
                derived(outcomes, "o"),
                where=is_null(col("reason", "o")),
                group=[col("master_id", "o"), col("row_key", "o")],
            )
            out.append(
                query(
                    _observation(
                        entity,
                        r.crosswalk,
                        row_key=col("row_key", "v"),
                        source_table=table_name,
                        role=LOCATOR_ROLE,
                        key_space=lit(r.crosswalk.space),
                        raw_value=col("master_id", "v"),
                        canonical=col("record", "v"),
                    ),
                    derived(found, "v"),
                )
            )
    return out


def refusal_key(
    entity: Entity, table_name: str, reason: exp.Expr, parts: Sequence[exp.Expr]
) -> exp.Expr:
    """What locates a refusal: its entity, crosswalk table, reason and values, hashed."""
    pieces: list[exp.Expr] = [lit(f"{entity.name}|{table_name}|"), reason]
    for part in parts:
        pieces += [lit("|"), _part(part)]
    return func("md5", concat(pieces))


def _unknown_entity(crosswalk: Crosswalk, entities: Sequence[str]) -> exp.Select:
    """Each crosswalk row naming none of ``entities`` (:func:`_of_none`), as :func:`_outcomes`
    gives a row that is not applied, with the entity it names (``written``)."""
    return query(
        [
            aliased(_text(crosswalk, "master_id"), "master_id"),
            aliased(_record(crosswalk), "record"),
            aliased(null_of("TEXT"), "row_key"),
            aliased(lit(UNKNOWN_ENTITY), "reason"),
            aliased(_text(crosswalk, "entity"), "written"),
        ],
        table_as(crosswalk.table_ref, "x"),
        where=_of_none(crosswalk, entities),
    )


def refused_observations(
    entity: Entity, crosswalks: "Iterable[ResolvedCrosswalk]", domain_id: str
) -> list[exp.Select]:
    """Domain ``domain_id``'s refusals: each row of a crosswalk table of the domain that is not
    applied, with why, what it names (``raw_value``), its master id (``canonical``) and the entity
    it names (``norm_value``): ``entity``'s rows, and (REQ-2281) where its build lists them
    (:attr:`Crosswalk.entities`) each row naming no entity in service."""
    out: list[exp.Select] = []
    for r in crosswalks:
        if r.crosswalk.domain_id != domain_id:
            continue
        parts: list[exp.Query] = [
            query(
                [
                    col("master_id", "u"),
                    col("record", "u"),
                    col("row_key", "u"),
                    col("reason", "u"),
                    aliased(lit(entity.name), "written"),
                ],
                derived(_outcomes(entity, r.crosswalk, named), "u"),
            )
            for named in r.sets
        ]
        if r.crosswalk.entities is not None:
            parts.append(_unknown_entity(r.crosswalk, r.crosswalk.entities))
        if not parts:
            continue
        outcomes = union_all(parts)
        out.append(
            query(
                _observation(
                    entity,
                    r.crosswalk,
                    row_key=refusal_key(
                        entity,
                        r.crosswalk.table_name,
                        col("reason", "o"),
                        [col("master_id", "o"), col("record", "o"), col("written", "o")],
                    ),
                    source_table=r.crosswalk.table_name,
                    role=REFUSED_ROLE,
                    key_space=col("reason", "o"),
                    raw_value=col("record", "o"),
                    canonical=col("master_id", "o"),
                    norm_value=col("written", "o"),
                ),
                derived(outcomes, "o"),
                where=is_not_null(col("reason", "o")),
            )
        )
    return out
