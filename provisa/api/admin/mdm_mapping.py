# Copyright (c) 2026 Kenneth Stott
# Canary: 5e8d2a47-c190-4b6f-8f35-71d9e6a0b42c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2371 (amended 2026-12-24, DISCOVERY SUGGESTS THE VIEW INTO THE CANONICAL MDM TABLE): the
registered tables that look like an external MDM's crosswalk, and the one view that would translate
each into the canonical MDM crosswalk table (:mod:`provisa.entities.crosswalk`).

A table is found by the keys in it (:func:`suggest`), never by its name: its rows are read, the keys
its texts could hold are looked up in the tables that feed one entity, and
:mod:`provisa.discovery.mdm_readings` works out how each location's keys read and makes the three
checks of KEY OVERLAP ONLY MAKES A CANDIDATE. What it reads becomes rules (:class:`Rule`), and the
rules one SELECT (:func:`view_sql`): a branch for each location, and for a table of one row per
system's record a last branch that keeps every row no rule covers, naming no table, so Context
Health counts them with the other rows not applied.

What the SQL gives is counted by running it (:func:`preview`), suggested or edited alike, with the
comparison an entity build makes (``crosswalk.outcome_counts``). Every read is the caller's, through
the governed pipeline, and nothing read is stored: a suggestion is worked out each time it is
asked for. SQL a person wrote is first read as their own query, so a join no relationship approves
is refused here as it is on save."""

# Requirements: REQ-2371, REQ-2281, REQ-413

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import product
from typing import TYPE_CHECKING, Any, Protocol, cast

import sqlglot
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlglot import exp
from sqlglot.errors import SqlglotError

from provisa.api.errors import ApiError
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.core.schema_org import registered_tables
from provisa.discovery import gather
from provisa.discovery import mdm_readings as mdm
from provisa.discovery.columns import TEXT, UUID, WHOLE, TableFacts
from provisa.entities import sql_tree as st
from provisa.entities.crosswalk import (
    COLUMNS,
    UNKNOWN_TABLE,
    Crosswalk,
    MappedTable,
    compared_text,
    named_sets,
    outcome_counts,
    resolved,
)
from provisa.entities.crosswalk_store import mapped_tables
from provisa.entities.model import Entity

if TYPE_CHECKING:
    from provisa.core.database import Connection

#: The rows a table is first read for, to see whether any column holds keys at all.
PROBED = 500
#: The rows a table that does is worked out on, those of the least master ids together.
WORKED = 2_000
#: The literals of one lookup's IN list.
_CHUNK = 1_000
#: The share of a column's values that must differ for it to be looked up as keys: each key
#: appears about once, and a status or a quantity does not.
_DIFFERENT = 0.3
#: The most different values a column naming a location holds.
_LOCATIONS = 50
#: The most columns tried as naming a location.
_LOCATION_COLUMNS = 6
#: The most columns tried as the master id of one table, and the most its rows are read again by
#: when the first rows hold no key.
_MASTERS = 4
_REPROBED = 2
#: The most sources, tables and column sets one preview counts.
_MOST_SETS = 200

# Names only order what is tried; the rows decide.
_MASTER_NAMED = re.compile(r"master|golden|mdm|hub|global|rowid_object|entity|party", re.I)
_LOCATION_NAMED = re.compile(r"system|source|app|database|db|schema|table|object|type", re.I)

#: The name the previewed SQL is read under.
_MAPPING = "mapping"


class Reader(Protocol):
    """How a suggestion reads: as the caller, through the governed pipeline."""

    def relation(self, table_id: int) -> tuple[str, dict[str, str]] | None:
        """The table's quoted ``domain.table`` as the caller reads it, with each registered column
        it may read by the name it is published under; None: it may not read the table."""
        ...

    async def rows(self, table: str, statement: exp.Query) -> list[tuple]:
        """The rows of a statement the product wrote."""
        ...

    async def caller_rows(self, table: str, statement: exp.Query) -> list[tuple]:
        """The rows of a statement holding SQL a person wrote, held to every check of theirs."""
        ...


def governed_reader(state: Any, role: str) -> Reader:
    class _Reader:
        def relation(self, table_id: int) -> tuple[str, dict[str, str]] | None:
            return gather._published_as(state, role, table_id)

        async def rows(self, table: str, statement: exp.Query) -> list[tuple]:
            sql = statement.sql(dialect="postgres")
            return await gather._reading(table, gather._measured_as(sql, role))

        async def caller_rows(self, table: str, statement: exp.Query) -> list[tuple]:
            sql = statement.sql(dialect="postgres")
            return await gather._reading(table, gather._governed_as(sql, role))

    return _Reader()


# -- the rules and the view ------------------------------------------------------------------------


class Location(BaseModel):
    """A location column and the value its rows hold (None: no value)."""

    model_config = ConfigDict(extra="forbid")

    column: str
    value: str | None


class Rule(BaseModel):
    """One location's rows and how their key text reads as a registered table's key. Columns are
    the crosswalk table's registered names. ``order``: for each key column, which part holds it."""

    model_config = ConfigDict(extra="forbid")

    column: str
    where: list[Location] = Field(default_factory=list)
    prefix: str = ""
    separator: str | None = Field(default=None, min_length=1)
    order: list[int] = Field(min_length=1)
    zeros: bool = False
    table_id: int


class Mapping_(BaseModel):
    """What one view translates: the crosswalk table, the entity, the column that ties the rows
    and the rules. ``by_column``: a column of keys for each system, one row per real thing.
    ``locations``: the columns naming a location, which tell a row no rule covers."""

    model_config = ConfigDict(extra="forbid")

    table_id: int
    entity: str
    master: str
    by_column: bool
    locations: list[str] = Field(default_factory=list)
    rules: list[Rule] = Field(default_factory=list)


def _text(column: str, exposed: Mapping[str, str]) -> exp.Expr:
    return st.cast(st.col(exposed[column], "x", quoted=True), "TEXT")


def _json_text(value: exp.Expr) -> exp.Expr:
    """``value`` as it is written inside a JSON string."""
    slashed = st.func("replace", value, st.lit("\\"), st.lit("\\\\"))
    return st.func("replace", slashed, st.lit('"'), st.lit('\\"'))


def _quoted(name: str, value: exp.Expr) -> exp.Expr:
    return exp.Alias(this=value, alias=exp.to_identifier(name, quoted=True))


def _branch(values: Mapping[str, exp.Expr], relation: str, where: exp.Expr | None) -> exp.Select:
    table = st.table_as(exp.to_table(relation, dialect="postgres"), "x")
    return st.query([_quoted(c, values[c]) for c in COLUMNS], table, where=where)


def _covers(rule: Rule, by_column: bool, exposed: Mapping[str, str]) -> list[exp.Expr]:
    """What a row a rule covers holds."""
    tests: list[exp.Expr] = [
        st.is_null(_text(at.column, exposed))
        if at.value is None
        else st.eq(_text(at.column, exposed), st.lit(at.value))
        for at in rule.where
    ]
    if rule.prefix:
        start = st.func(
            "substring", _text(rule.column, exposed), st.num(1), st.num(len(rule.prefix))
        )
        tests.append(st.eq(start, st.lit(rule.prefix)))
    if rule.separator is not None:
        # A text of more parts than the key is not of this form.
        # Past the last part some engines answer no value and some an empty text.
        more = st.func("coalesce", _part(rule, len(rule.order), exposed), st.lit(""))
        tests.append(st.eq(more, st.lit("")))
    if by_column and not rule.prefix:
        tests.append(st.is_not_null(_text(rule.column, exposed)))
    return tests


def _rest(rule: Rule, exposed: Mapping[str, str]) -> exp.Expr:
    text = _text(rule.column, exposed)
    if not rule.prefix:
        return text
    return st.func("substring", text, st.num(len(rule.prefix) + 1))


def _part(rule: Rule, position: int, exposed: Mapping[str, str]) -> exp.Expr:
    if rule.separator is None:
        return _rest(rule, exposed)
    return st.func("split_part", _rest(rule, exposed), st.lit(rule.separator), st.num(position + 1))


def _without_zeros(value: exp.Expr) -> exp.Expr:
    """``value`` without its leading zeros; one of zeros alone keeps one."""
    dropped = st.func("ltrim", value, st.lit("0"))
    first = st.func("substring", value, st.num(1), st.num(1))
    return st.case([(st.eq(dropped, st.lit("")), first)], dropped)


def _keys(rule: Rule, kinds: Sequence[str], exposed: Mapping[str, str]) -> exp.Expr:
    """The key's values as a JSON array of strings: each is compared as its column's type."""
    pieces: list[exp.Expr] = [st.lit('["')]
    for i, (position, kind) in enumerate(zip(rule.order, kinds, strict=True)):
        value = _part(rule, position, exposed)
        if rule.zeros and kind == "text":
            value = _without_zeros(value)
        pieces += [*([st.lit('","')] if i else []), _json_text(value)]
    return st.concat([*pieces, st.lit('"]')])


def _names(columns: Iterable[str]) -> exp.Expr:
    return st.lit(json.dumps(list(columns), ensure_ascii=False, separators=(",", ":")))


def _key_columns(table: MappedTable) -> tuple[mdm.KeyColumn, ...]:
    by_name = {registered: (served, kind) for served, registered, kind in table.columns}
    return tuple(mdm.KeyColumn(c, *by_name[c]) for c in table.key_columns)


def view_sql(
    mapping: Mapping_,
    relation: tuple[str, dict[str, str]],
    tables: Mapping[int, MappedTable],
) -> str:
    """The SELECT that translates the table ``relation`` reads into the canonical MDM crosswalk
    table by ``mapping``'s rules."""
    name, exposed = relation
    entity, master = st.lit(mapping.entity), _text(mapping.master, exposed)
    branches: list[exp.Query] = []
    covered: list[exp.Expr] = []
    for rule in mapping.rules:
        table = tables[rule.table_id]
        keys = _key_columns(table)
        tests = _covers(rule, mapping.by_column, exposed)
        if tests:
            covered.append(st.paren(st.and_all([t.copy() for t in tests])))
        branches.append(
            _branch(
                {
                    "entity": entity.copy(),
                    "master_id": master.copy(),
                    "source": st.lit(table.source_id),
                    "table": st.lit(table.name),
                    "columns": _names(k.served for k in keys),
                    "keys": _keys(rule, [k.kind for k in keys], exposed),
                },
                name,
                st.and_all(tests) if tests else None,
            )
        )
    everything = any(not _covers(r, mapping.by_column, exposed) for r in mapping.rules)
    if not mapping.by_column and not everything:
        branches.append(_uncovered(mapping, name, exposed, covered))
    if not branches:
        raise ApiError(400, "discovery.mdm_no_rule", "Choose the table at least one system maps to")
    return st.union_all(branches).sql(dialect="postgres", pretty=True)


def _uncovered(
    mapping: Mapping_, name: str, exposed: Mapping[str, str], covered: Sequence[exp.Expr]
) -> exp.Select:
    """The rows no rule covers, a location added later included: each names no table, so a build
    links nothing by it and Context Health counts it under what its location is called."""
    said: list[exp.Expr] = []
    for column in mapping.locations:
        said += [
            *([st.lit(" ")] if said else []),
            st.func("coalesce", _text(column, exposed), st.lit("")),
        ]
    table = exp.to_table(name, dialect="postgres").name
    [key] = {r.column for r in mapping.rules} or {None}
    keys = (
        st.lit("[]")
        if key is None
        else st.concat([st.lit('["'), _json_text(_text(key, exposed)), st.lit('"]')])
    )
    where = None
    if covered:
        # A NULL location makes a test neither true nor false; the CASE keeps its row here.
        met = st.case([(st.or_all(list(covered)), st.num(1))], st.num(0))
        where = st.eq(met, st.num(0))
    return _branch(
        {
            "entity": st.lit(mapping.entity),
            "master_id": _text(mapping.master, exposed),
            "source": st.concat(said) if said else st.lit(table),
            "table": st.null_of("TEXT"),
            "columns": st.lit("[]"),
            "keys": keys,
        },
        name,
        where,
    )


# -- what feeds an entity --------------------------------------------------------------------------


@dataclass(frozen=True)
class Feeding:
    """An entity as it is read here: its rules, the tables that feed it, by id, and the columns
    that name or identify their records (registered name, role, kind, the column's own rules)."""

    entity: Entity
    tables: dict[int, MappedTable]
    called: dict[int, tuple[tuple[str, str, str | None, tuple[str, ...]], ...]]

    def targets(self, reader: Reader) -> dict[int, mdm.Target]:
        """Its tables whose key the caller may read and a text can hold."""
        out: dict[int, mdm.Target] = {}
        for table_id, table in self.tables.items():
            held = reader.relation(table_id)
            if held is None or not set(table.key_columns) <= set(held[1]):
                continue
            target = mdm.Target(table_id, f"{table.domain_id}.{table.name}", _key_columns(table))
            if target.readable:
                out[table_id] = target
        return out


async def feeding(conn: "Connection", name: str | None = None) -> list[Feeding]:
    """Every entity two or more tables feed (entity ``name``: whatever feeds it)."""
    from provisa.entities import store
    from provisa.entities.groundings import entity_sources

    async def node(row: dict) -> exp.Table:
        return exp.to_table(f"t{row['table_id']}")

    sources = await entity_sources(conn, name)
    rules = await store.column_rules(conn)
    out: list[Feeding] = []
    for entity in sorted({s["entity"] for s in sources}):
        mine = [s for s in sources if s["entity"] == entity]
        tables = await mapped_tables(conn, mine, node)
        if name is None and len(tables) < 2:
            continue
        called: dict[int, tuple[tuple[str, str, str | None, tuple[str, ...]], ...]] = {}
        for s in mine:
            if s["role"] in ("name", "identifier") and not s["text_array"] and not s["separator"]:
                own = tuple(rules.get((s["table_name"], s["column_name"]), []))
                column = (s["column_name"], s["role"], s["key_space"], own)
                called[s["table_id"]] = (*called.get(s["table_id"], ()), column)
        out.append(Feeding(await store.entity_for_build(conn, entity), tables, called))
    return out


# -- the reads -------------------------------------------------------------------------------------


def _projected(relation: str, columns: Sequence[tuple[str, exp.Expr]]) -> exp.Subquery:
    """``columns`` of ``relation`` under the names given. A column is only projected here and
    compared outside, so a masked one is read and compared under its mask, never refused."""
    table = st.table_as(exp.to_table(relation, dialect="postgres"), "s")
    return st.derived(st.query([st.aliased(v, n) for n, v in columns], table), "r")


def _among(column: exp.Expr, kind: str, values: Sequence[str]) -> exp.Expr:
    if kind in ("integer", "number"):
        return st.in_values(column, [st.num(cast(Any, v)) for v in values])
    if kind == "uuid":
        column = st.func("lower", st.cast(column, "TEXT"))
    return st.in_values(column, [st.lit(v) for v in values])


def _chunks(values: Iterable[str]) -> list[list[str]]:
    ordered = sorted(values)
    return [ordered[i : i + _CHUNK] for i in range(0, len(ordered), _CHUNK)]


async def _rows_with_keys(
    reader: Reader,
    target: mdm.Target,
    keys: Iterable[mdm.Key],
    extra: Sequence[tuple[str, exp.Expr]] = (),
) -> list[tuple[mdm.Key, tuple]]:
    """The rows of ``target`` whose key is among ``keys``, each with its key as it is compared and
    the ``extra`` columns."""
    wanted = frozenset(keys)
    held = reader.relation(target.table_id)
    if not wanted or held is None:
        return []
    relation, exposed = held
    named = [
        (f"k{i}", st.col(exposed[k.registered], "s", quoted=True))
        for i, k in enumerate(target.keys)
    ]
    out: list[tuple[mdm.Key, tuple]] = []
    for chunk in product(*(_chunks({k[i] for k in wanted}) for i in range(len(target.keys)))):
        tests = [_among(st.col(f"k{i}", "r"), k.kind, chunk[i]) for i, k in enumerate(target.keys)]
        statement = st.query(
            [st.col(n, "r") for n, _ in (*named, *extra)],
            _projected(relation, [*((n, v.copy()) for n, v in named), *extra]),
            where=st.and_all(tests),
        )
        for row in await reader.rows(target.label, statement):
            values = row[: len(named)]
            if any(v is None for v in values):
                continue
            key = tuple(
                compared_text(k.kind, str(v)) for k, v in zip(target.keys, values, strict=True)
            )
            if key in wanted:
                out.append((key, tuple(row[len(named) :])))
    return out


class _Keys:
    """The keys each target holds of those the texts met so far could be, each looked up once."""

    def __init__(self, reader: Reader, targets: Mapping[int, mdm.Target]) -> None:
        self._reader = reader
        self.targets = targets
        self._asked: dict[int, set[mdm.Key]] = {t: set() for t in targets}
        self._held: dict[int, set[mdm.Key]] = {t: set() for t in targets}

    async def readings(self, texts: Iterable[str]) -> mdm.Readings:
        different = set(texts)
        for table_id, target in self.targets.items():
            could = {key for text in different for _, key in mdm.readings(text, target)}
            new = could - self._asked[table_id]
            self._asked[table_id] |= new
            found = await _rows_with_keys(self._reader, target, new)
            self._held[table_id] |= {key for key, _ in found}
        known = {t: frozenset(k) for t, k in self._held.items()}
        return mdm.Readings(list(self.targets.values()), known)


async def _records(
    reader: Reader, fed: Feeding, targets: Mapping[int, mdm.Target], layout: mdm.Layout
) -> dict[tuple[int, mdm.Key], mdm.Record]:
    """What the records the layout's readings name are called, normalized by the entity's own
    rules in the engine, as a build normalizes them."""
    keys: dict[int, set[mdm.Key]] = {}
    for place in layout.places:
        for option in place.options:
            target = targets[option.table_id]
            read = (option.form.key(text, target) for text in place.things)
            keys.setdefault(option.table_id, set()).update(k for k in read if k is not None)
    out: dict[tuple[int, mdm.Key], mdm.Record] = {}
    for table_id, wanted in keys.items():
        held = reader.relation(table_id)
        assert held is not None  # a target is a table the caller reads
        exposed = held[1]
        columns = [c for c in fed.called.get(table_id, ()) if c[0] in exposed]
        extra: list[tuple[str, exp.Expr]] = []
        for i, (column, role, kind, own) in enumerate(columns):
            raw = st.col(exposed[column], "s", quoted=True)
            extra.append((f"w{i}", raw))
            normal = st.value_expr(fed.entity, role, kind, own, st.cast(raw.copy(), "TEXT"))
            extra.append((f"n{i}", normal))
        for key, values in await _rows_with_keys(reader, targets[table_id], wanted, extra):
            names, identifiers, shown = set(), set(), ""
            for i, (_column, role, kind, _own) in enumerate(columns):
                raw, normal = values[2 * i], values[2 * i + 1]
                if normal is None:
                    continue
                if role == "name":
                    names.add(str(normal))
                    shown = shown or str(raw)
                else:
                    identifiers.add((str(kind), str(normal)))
            shown = shown or ", ".join(sorted(v for _, v in identifiers))
            domain = fed.tables[table_id].domain_id
            out[(table_id, key)] = mdm.Record(
                frozenset(names), frozenset(identifiers), shown, domain
            )
    return out


# -- finding a crosswalk ---------------------------------------------------------------------------


def _columns(table: TableFacts, exposed: Mapping[str, str]) -> list[str]:
    """The columns that could hold a key, a master id or a location."""
    return [c.name for c in table.columns if c.groups & {TEXT, WHOLE, UUID} and c.name in exposed]


async def _sample(
    reader: Reader, table: TableFacts, columns: Sequence[str], limit: int, by: str | None = None
) -> list[dict[str, str | None]]:
    """Up to ``limit`` rows of ``table`` as text, the least values of ``by`` first."""
    held = reader.relation(table.table_id)
    assert held is not None  # asked only of a table the caller reads
    relation, exposed = held
    named = [(f"c{i}", st.col(exposed[c], "s", quoted=True)) for i, c in enumerate(columns)]
    statement = st.query([st.col(n, "r") for n, _ in named], _projected(relation, named))
    if by is not None:
        at = st.col(f"c{columns.index(by)}", "r")
        statement.set("where", exp.Where(this=st.is_not_null(at)))
        statement = st.ordered(statement, [at.copy()])
    label = f"{table.domain_id}.{table.shown}"
    rows = await reader.rows(label, statement.limit(limit, copy=False))
    return [
        {c: None if v is None else str(v) for c, v in zip(columns, row, strict=True)}
        for row in rows
    ]


def _different(rows: Sequence[Mapping[str, str | None]], column: str) -> float:
    """The share of the column's values that differ, of the rows that hold one."""
    values = _values(rows, column)
    return len(set(values)) / len(values) if values else 0.0


def _masters(rows: Sequence[Mapping[str, str | None]], columns: Sequence[str]) -> list[str]:
    """The columns that could hold the master id, the likeliest first: by its name, then by how
    many real things it tells apart. The rows decide (``mdm_readings.judged``)."""
    apart = {c: len(set(_values(rows, c))) for c in columns}
    return sorted(
        (c for c in columns if apart[c] >= mdm.LEAST),
        key=lambda c: (_MASTER_NAMED.search(c) is None, -apart[c], columns.index(c)),
    )


async def _holding(
    rows: Sequence[Mapping[str, str | None]], columns: Sequence[str], keys: _Keys
) -> list[str]:
    """The columns whose texts are keys of the entity's tables. A few are enough: most systems of
    an MDM may be registered nowhere, and each location's keys are judged on their own."""
    out: list[str] = []
    for column in columns:
        texts = set(_values(rows, column))
        if len(texts) < mdm.LEAST or _different(rows, column) < _DIFFERENT:
            continue
        read = await keys.readings(texts)
        if sum(1 for t in texts if read.of(t)) >= mdm.LEAST:
            out.append(column)
    return out


def _values(rows: Sequence[Mapping[str, str | None]], column: str) -> list[str]:
    return [v for row in rows if (v := row[column])]


async def _verdict(
    reader: Reader, fed: Feeding, keys: _Keys, layout: mdm.Layout | None
) -> mdm.Verdict | None:
    if layout is None or len({o.table_id for p in layout.places for o in p.options}) < 2:
        return None
    records = await _records(reader, fed, keys.targets, layout)
    return mdm.judged(layout, keys.targets, records)


async def read_table(
    reader: Reader, table: TableFacts, fed: Feeding
) -> tuple[mdm.Verdict, list[str]] | None:
    """``table`` read as a crosswalk of ``fed``'s entity, with its location columns; None where it
    is none."""
    held = reader.relation(table.table_id)
    targets = fed.targets(reader)
    if held is None or len(targets) < 2:
        return None
    columns = _columns(table, held[1])
    if len(columns) < 2:
        return None
    keys = _Keys(reader, targets)
    rows = await _sample(reader, table, columns, PROBED)
    holding = await _holding(rows, columns, keys)
    if not holding and len(rows) == PROBED:
        # The rows first read may all be one system's, and one no registered table holds. Read by
        # what looks like the master id, the systems of each real thing come together.
        for master in _masters(rows, columns)[:_REPROBED]:
            rows = await _sample(reader, table, columns, PROBED, by=master)
            holding = await _holding(rows, columns, keys)
            if holding:
                break
    if not holding:
        return None

    locations = [
        c
        for c in columns
        if c not in holding
        and len(set(_values(rows, c))) <= _LOCATIONS
        and 2 * len(set(_values(rows, c))) <= len(rows)
    ]
    locations.sort(key=lambda c: _LOCATION_NAMED.search(c) is None)
    found: list[tuple[mdm.Verdict, list[str]]] = []
    for key in holding:
        masters = [c for c in _masters(rows, columns) if c != key]
        for master in masters[:_MASTERS]:
            worked = await _sample(reader, table, columns, WORKED, by=master)
            read = await keys.readings(_values(worked, key))
            within = [c for c in locations if c != master][:_LOCATION_COLUMNS]
            layout = mdm.by_system(worked, key=key, master=master, locations=within, read=read)
            verdict = await _verdict(reader, fed, keys, layout)
            if verdict is not None:
                named = sorted(
                    {at for p in verdict.layout.places for at, _ in p.where}, key=columns.index
                )
                found.append((verdict, named))
    if found:
        return max(found, key=lambda f: f[0].compared)
    if len(holding) < 2:
        return None
    worked = await _sample(reader, table, columns, WORKED)
    tying = _row_master(table, worked, columns, holding)
    if tying is None:
        return None
    read = await keys.readings(t for c in holding for t in _values(worked, c))
    verdict = await _verdict(
        reader, fed, keys, mdm.by_column(worked, keys=holding, master=tying, read=read)
    )
    return None if verdict is None else (verdict, [])


def _row_master(
    table: TableFacts,
    rows: Sequence[Mapping[str, str | None]],
    columns: Sequence[str],
    holding: Sequence[str],
) -> str | None:
    """The column that tells the rows of a table of one row per real thing apart: its key, else
    a column whose every value is different, one that holds no system's keys first."""
    whole = [c for c in columns if len(set(_values(rows, c))) == len(rows)]
    whole.sort(
        key=lambda c: ((c,) != table.primary_key, c in holding, _MASTER_NAMED.search(c) is None)
    )
    return whole[0] if whole else None


async def _candidates(
    state: Any, conn: "Connection", ids: Sequence[int], reader: Reader
) -> list[TableFacts]:
    """The tables of ``ids`` that could be an external MDM's: read whole, no view, and read by no
    view already marked as an MDM mapping."""
    t = registered_tables.c
    listed = (
        await conn.execute_core(select(t.id, t.source_id, t.view_sql).where(t.id.in_(list(ids))))
    ).fetchall()
    derived = {r.id for r in listed if r.view_sql or r.source_id == DERIVED_SOURCE_ID}
    marked = (
        await conn.execute_core(
            select(t.id, t.view_sql).where(t.mdm_mapping.is_(True), t.retired.is_(False))
        )
    ).fetchall()
    used = {
        (table.db.lower(), table.name.lower())
        for r in marked
        if r.view_sql
        for table in sqlglot.parse_one(r.view_sql, read="postgres").find_all(exp.Table)
    }
    out: list[TableFacts] = []
    for facts in await gather.registered_facts(state, conn, ids):
        held = reader.relation(facts.table_id)
        if held is None or facts.reduced or facts.table_id in derived:
            continue
        if facts.table_id in {r.id for r in marked}:
            continue
        node = exp.to_table(held[0], dialect="postgres")
        if (node.db.lower(), node.name.lower()) not in used:
            out.append(facts)
    return out


async def suggest(
    state: Any, conn: "Connection", ids: Sequence[int], reader: Reader
) -> dict[str, list[dict[str, Any]]]:
    """``suggestions``: every table of ``ids`` that looks like an external MDM's crosswalk of an
    entity, with the view that would translate it, what that view gives and the evidence.
    ``unread``: each table that could not be read (one of ``ids``, or one feeding an entity), with
    why, so nothing is left unlooked at in silence."""
    out: list[dict[str, Any]] = []
    unread: dict[str, str] = {}
    entities = await feeding(conn)
    if not entities:
        return {"suggestions": out, "unread": []}
    for table in await _candidates(state, conn, ids, reader):
        for fed in entities:
            if table.table_id in fed.tables:
                continue  # its rows are records of the entity
            try:
                found = await read_table(reader, table, fed)
            except gather.TableUnreadable as exc:
                unread[exc.table] = exc.reason
                continue
            if found is not None:
                out.append(await _described(reader, table, fed, *found))
    return {
        "suggestions": out,
        "unread": [{"table": t, "reason": unread[t]} for t in sorted(unread)],
    }


def _rule(place: mdm.Place, option: mdm.Option) -> Rule:
    return Rule(
        column=place.column,
        where=[Location(column=c, value=v) for c, v in place.where],
        prefix=place.prefix,
        separator=option.form.separator,
        order=list(option.form.order),
        zeros=option.form.zeros,
        table_id=option.table_id,
    )


async def _described(
    reader: Reader, table: TableFacts, fed: Feeding, verdict: mdm.Verdict, locations: list[str]
) -> dict[str, Any]:
    """A suggestion as it is shown. A place with one reading is mapped by it; one with several
    lists them and is left for the person to choose."""
    targets = fed.targets(reader)
    places: list[dict[str, Any]] = []
    for place in verdict.layout.places:
        options = []
        for option in place.options:
            target = targets[option.table_id]
            key = option.form.key(place.example, target)
            assert key is not None or option.found < option.of  # the example is of this form
            options.append(
                {
                    "rule": _rule(place, option).model_dump(),
                    "table": target.label,
                    "found": option.found,
                    "of": option.of,
                    "agree": option.agree,
                    "compared": option.compared,
                    "reads": None
                    if key is None
                    else [[k.served, v] for k, v in zip(target.keys, key, strict=True)],
                }
            )
        places.append(
            {
                "column": place.column,
                "where": [[c, v] for c, v in place.where],
                "prefix": place.prefix,
                "rows": place.rows,
                "example": place.example,
                "options": options,
            }
        )
    mapping = Mapping_(
        table_id=table.table_id,
        entity=fed.entity.name,
        master=verdict.layout.master,
        by_column=verdict.layout.by_column,
        locations=locations,
        rules=[Rule(**p["options"][0]["rule"]) for p in places if len(p["options"]) == 1],
    )
    return {
        "mapping": mapping.model_dump(),
        "table": f"{table.domain_id}.{table.shown}",
        "domain_id": table.domain_id,
        "name": f"{table.shown}_mdm_mapping",
        "places": places,
        "checks": {
            "tables": [targets[t].label for t in verdict.tables],
            "once": verdict.once,
            "agreeing": verdict.agreeing,
            "compared": verdict.compared,
            "pairs": [list(p) for p in verdict.pairs],
        },
        **(await _view(reader, mapping, fed)),
    }


async def _view(reader: Reader, mapping: Mapping_, fed: Feeding) -> dict[str, Any]:
    """The view ``mapping`` makes and what it gives; neither while no rule is chosen."""
    if not mapping.rules:
        return {"sql": None, "preview": None}
    relation = reader.relation(mapping.table_id)
    assert relation is not None  # a mapping is made of a table the caller reads
    sql = view_sql(mapping, relation, fed.tables)
    return {"sql": sql, "preview": await preview(reader, fed, sql)}


def _stale(what: str) -> ApiError:
    return ApiError(
        409, "discovery.mdm_rule_stale", f"The rules name {what}, which is not there now", what=what
    )


async def _entity(conn: "Connection", name: str) -> Feeding:
    found = await feeding(conn, name)
    if not found:
        raise _stale(name)
    return found[0]


async def chosen(conn: "Connection", reader: Reader, mapping: Mapping_) -> dict[str, Any]:
    """The view for the readings a person chose, and what it gives. A rule naming a table that no
    longer feeds the entity, or a column that is not there, is refused by name."""
    fed = await _entity(conn, mapping.entity)
    relation = reader.relation(mapping.table_id)
    if relation is None:
        raise _stale(str(mapping.table_id))
    named = {mapping.master, *mapping.locations}
    for rule in mapping.rules:
        named |= {rule.column, *(at.column for at in rule.where)}
        table = fed.tables.get(rule.table_id)
        if table is None or sorted(rule.order) != list(range(len(table.key_columns))):
            raise _stale(str(rule.table_id))
    if not mapping.by_column and len({r.column for r in mapping.rules}) > 1:
        raise _stale("more than one key column")
    for column in sorted(named - set(relation[1])):
        raise _stale(column)
    return await _view(reader, mapping, fed)


# -- what a view gives -----------------------------------------------------------------------------


def _refused(reason: str) -> ApiError:
    return ApiError(
        400, "discovery.mdm_sql_refused", f"The SQL cannot be read: {reason}", reason=reason
    )


def _parsed(sql: str) -> exp.Query:
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except SqlglotError as exc:
        raise _refused(str(exc)) from exc
    if not isinstance(tree, exp.Query):
        raise _refused("it is not a SELECT")
    return tree


async def edited(conn: "Connection", reader: Reader, entity: str, sql: str) -> dict[str, Any]:
    """What the SQL a person edited gives."""
    return await preview(reader, await _entity(conn, entity), sql)


async def preview(reader: Reader, fed: Feeding, sql: str) -> dict[str, Any]:
    """What a build would do with the rows ``sql`` gives: for each registered table they name, how
    many rows and how many find their record, the rest by why, with samples; the rows that name no
    table, by location; and the rows that name another entity."""
    tree = _parsed(sql)

    def over(statement: exp.Query, *more: tuple[str, exp.Query]) -> exp.Query:
        for name, query in ((_MAPPING, tree), *more):
            statement = statement.with_(name, as_=query.copy(), copy=False)
        return statement

    readable = {
        t: held
        for t, table in fed.tables.items()
        if (held := reader.relation(t)) is not None and set(table.key_columns) <= set(held[1])
    }
    walk = Crosswalk(
        domain_id="",
        table_name=_MAPPING,
        table_ref=exp.to_table(_MAPPING),
        columns=COLUMNS,
        tables=tuple(fed.tables[t] for t in sorted(readable)),
    )
    said = st.cast(st.col("entity", "x", quoted=True), "TEXT")
    by_entity = st.query(
        [st.aliased(said, "entity"), st.aliased(st.count(), "n")],
        st.table_as(walk.table_ref, "x"),
        group=[said.copy()],
    )
    try:
        # Read first as the person's own query, so what their SQL may not do is refused here.
        others = await reader.caller_rows(_MAPPING, over(by_entity))
        sets = await reader.caller_rows(_MAPPING, over(named_sets(fed.entity, walk)))
    except gather.TableUnreadable as exc:
        raise _refused(exc.reason) from exc
    if len(sets) > _MOST_SETS:
        raise _refused(f"its rows name {len(sets)} different sets of source, table and columns")
    against = resolved(walk, sets)
    lines: dict[tuple[str | None, str | None], dict[str, Any]] = {}
    uncovered: dict[str, dict[str, Any]] = {}
    counts: list[tuple] = []
    if against.sets:
        named = {
            n.mapped.table_ref.name: (n.mapped, readable[_id_of(n.mapped)])
            for n in against.sets
            if n.mapped is not None
        }
        projected = [
            (name, _under_registered_names(table, *held))
            for name, (table, held) in sorted(named.items())
        ]
        try:
            counts = await reader.rows(
                _MAPPING, over(outcome_counts(fed.entity, against), *projected)
            )
        except gather.TableUnreadable as exc:
            raise _refused(exc.reason) from exc
    for position, reason, n, first, last in sorted(counts, key=lambda c: (c[0], c[1] or "")):
        held = against.sets[int(position)]
        samples = list(dict.fromkeys(s for s in (first, last) if s is not None))
        if held.reason == UNKNOWN_TABLE:
            line = uncovered.setdefault(
                f"{held.source or ''}.{held.table}" if held.table else held.source or "",
                {"rows": 0, "samples": []},
            )
            line["rows"] += int(n)
            line["samples"] = [*line["samples"], *samples][:2]
            continue
        line = lines.setdefault(
            (held.source, held.table),
            {"source": held.source, "table": held.table, "rows": 0, "found": 0, "refused": []},
        )
        line["rows"] += int(n)
        if reason is None:
            line["found"] += int(n)
        else:
            line["refused"].append({"reason": reason, "rows": int(n), "samples": samples})
    return {
        "lines": list(lines.values()),
        "uncovered": [{"location": k, **v} for k, v in sorted(uncovered.items())],
        "other_entities": [
            {"entity": e, "rows": int(n)}
            for e, n in sorted(others, key=lambda o: o[0] or "")
            if e != fed.entity.name
        ],
    }


def _id_of(table: MappedTable) -> int:
    """The id its node was named by (:func:`feeding`)."""
    return int(table.table_ref.name.removeprefix("t"))


def _under_registered_names(
    table: MappedTable, relation: str, exposed: Mapping[str, str]
) -> exp.Query:
    """The caller's read of ``table`` under its columns' registered names, which the comparison is
    written in."""
    return st.query(
        [
            _quoted(registered, st.col(exposed[registered], "s", quoted=True))
            for _served, registered, _kind in table.columns
            if registered in exposed
        ],
        st.table_as(exp.to_table(relation, dialect="postgres"), "s"),
    )


async def accept(info: Any, name: str, domain_id: str, sql: str) -> dict[str, Any]:
    """Create the view, marked as an MDM mapping, by the save every view is created by."""
    from provisa.api.view_commands import register_view

    _parsed(sql)
    [created] = await register_view(info, name, domain_id, sql, settings={"mdmMapping": True})
    return created
