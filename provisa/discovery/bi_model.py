# Copyright (c) 2026 Kenneth Stott
# Canary: 6f2d9a41-83c7-4b5e-9d10-2e7a4c8b13f5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a BI tool's model says, and what it proposes (REQ-2495).

A BI source (Power BI, Looker) reads its tool's model through the tool's API and gives it here in
one shape, :class:`BIModel`, whatever the tool: its tables with the database tables behind them,
its relationships, its measures. :func:`propose` turns that model, against the registered sources
and tables, into proposals a person accepts (as REQ-2451 and REQ-2452 propose):

- each model table proposes the database table behind it, on the registered source that reaches
  that database; registered already, the proposal names that table;
- each relationship whose two ends are registered tables proposes a relationship between them;
- each measure proposes a metric, its expression the SQL aggregate it computes over the registered
  table behind its model table;
- each field with a description proposes a glossary term with that definition.

Nothing is approximated: an end, a backing table or an expression that cannot be resolved exactly
is reported with its reason and proposes nothing.
"""

# Requirements: REQ-2495, REQ-2451, REQ-2452
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

import sqlglot
from sqlglot import expressions as exp

#: How many rows of one table meet one row of the other.
BICardinality = Literal["many-to-one", "one-to-many", "one-to-one", "many-to-many"]
#: The language a measure is written in.
#: "sql": an aggregate over the model table's backing table, its columns named unqualified (a
#: LookML measure its source translated exactly).
MeasureLanguage = Literal["dax", "lookml", "sql"]


@dataclass(frozen=True)
class Backing:
    """The database table behind a model table: the server and database its connection names,
    and the schema and table in that database. ``kind``: the connection's kind as the tool
    names it (Power BI's ``Sql.Database``, Looker's dialect)."""

    kind: str
    server: str
    database: str
    schema: str | None
    table: str


@dataclass(frozen=True)
class BIColumn:
    name: str
    data_type: str | None = None
    description: str | None = None
    #: The column of the backing table it is read from; None where the tool does not say.
    source_column: str | None = None


@dataclass(frozen=True)
class BITable:
    name: str
    description: str | None = None
    columns: tuple[BIColumn, ...] = ()
    backing: Backing | None = None
    #: Why the backing table could not be read from the tool's definition; None where it was.
    unresolved: str | None = None

    def column(self, name: str) -> BIColumn | None:
        return next((c for c in self.columns if c.name == name), None)


@dataclass(frozen=True)
class BIRelationship:
    from_table: str
    from_column: str
    to_table: str
    to_column: str
    #: None only where unresolved: the tool stated none.
    cardinality: BICardinality | None
    name: str | None = None
    #: Why the relationship is not a column equality the model can state; None where it is.
    unresolved: str | None = None

    def __post_init__(self) -> None:
        if self.cardinality is None and self.unresolved is None:
            raise ValueError(f"{self.name}: a relationship with no cardinality is unresolved")


@dataclass(frozen=True)
class BIMeasure:
    name: str
    table: str
    expression: str
    language: MeasureLanguage
    description: str | None = None
    #: Why the measure cannot be read exactly; None where it can.
    unresolved: str | None = None


@dataclass(frozen=True)
class BIModel:
    """One model of a BI tool, read from the source ``source_id``."""

    source_id: str
    name: str
    tables: tuple[BITable, ...] = ()
    relationships: tuple[BIRelationship, ...] = ()
    measures: tuple[BIMeasure, ...] = ()

    def table(self, name: str) -> BITable | None:
        return next((t for t in self.tables if t.name == name), None)


# -- what is registered ------------------------------------------------------------------------


@dataclass(frozen=True)
class RegisteredSource:
    id: str
    host: str
    database: str


@dataclass(frozen=True)
class RegisteredTable:
    id: int
    source_id: str
    schema_name: str
    table_name: str
    #: The name a metric expression names it by: its alias, else its table name.
    name: str
    columns: frozenset[str]


# -- proposals ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class TableProposal:
    """A model table's backing table: on ``source_id`` (None: no registered source reaches its
    database), registered as ``table_id`` (None: not yet registered)."""

    model: str
    name: str
    backing: Backing | None
    source_id: str | None
    table_id: int | None
    description: str | None
    unresolved: str | None


@dataclass(frozen=True)
class RelationshipProposal:
    model: str
    name: str
    source_table_id: int
    source_column: str
    target_table_id: int
    target_column: str
    cardinality: str
    reasoning: str


@dataclass(frozen=True)
class MetricProposal:
    """A measure as a metric: ``expression`` the SQL aggregate, absent where ``unresolved``;
    ``definition`` the measure as the tool writes it."""

    model: str
    name: str
    table_id: int | None
    expression: str | None
    definition: str
    language: MeasureLanguage
    description: str | None
    unresolved: str | None


@dataclass(frozen=True)
class TermProposal:
    model: str
    name: str
    definition: str
    #: What the description is of: ``table``, ``column`` or ``measure``.
    of: str
    of_name: str


@dataclass(frozen=True)
class Unresolved:
    """A relationship that proposes nothing, and why."""

    model: str
    name: str
    reason: str


@dataclass(frozen=True)
class Proposals:
    tables: tuple[TableProposal, ...] = ()
    relationships: tuple[RelationshipProposal, ...] = ()
    metrics: tuple[MetricProposal, ...] = ()
    terms: tuple[TermProposal, ...] = ()
    unresolved: tuple[Unresolved, ...] = ()


def _same(a: str, b: str) -> bool:
    return a.strip().lower() == b.strip().lower()


def _source_of(backing: Backing, sources: Sequence[RegisteredSource]) -> RegisteredSource | None:
    found = [
        s for s in sources if _same(s.host, backing.server) and _same(s.database, backing.database)
    ]
    return found[0] if len(found) == 1 else None


def _in_schema(table: RegisteredTable, backing: Backing) -> bool:
    if backing.schema is None:
        return True
    return _same(table.schema_name, backing.schema)


def _registered_of(
    backing: Backing, source: RegisteredSource, tables: Sequence[RegisteredTable]
) -> RegisteredTable | None:
    found = [
        t
        for t in tables
        if t.source_id == source.id
        and _same(t.table_name, backing.table)
        and _in_schema(t, backing)
    ]
    return found[0] if len(found) == 1 else None


def _backed(
    model: BIModel, sources: Sequence[RegisteredSource], tables: Sequence[RegisteredTable]
) -> tuple[list[TableProposal], dict[str, RegisteredTable]]:
    proposals: list[TableProposal] = []
    registered: dict[str, RegisteredTable] = {}
    for t in model.tables:
        source = None
        found = None
        reason = t.unresolved
        if t.backing is not None:
            source = _source_of(t.backing, sources)
            if source is None:
                reason = (
                    f"no one registered source reaches {t.backing.database} on {t.backing.server}"
                )
            else:
                found = _registered_of(t.backing, source, tables)
        if found is not None:
            registered[t.name] = found
        proposals.append(
            TableProposal(
                model.name,
                t.name,
                t.backing,
                None if source is None else source.id,
                None if found is None else found.id,
                t.description,
                reason,
            )
        )
    return proposals, registered


def _end_column(table: BITable, column: str) -> str:
    """The backing table's column a model column is read from: the one the tool names, else the
    model column's own name (a model column read from its backing column of the same name)."""
    held = table.column(column)
    if held is None:
        return column
    if held.source_column is None:
        return column
    return held.source_column


def _label(r: BIRelationship) -> str:
    if r.name is not None:
        return r.name
    return f"{r.from_table}.{r.from_column} -> {r.to_table}.{r.to_column}"


def _relationship(
    model: BIModel, r: BIRelationship, registered: Mapping[str, RegisteredTable]
) -> RelationshipProposal | Unresolved:
    label = _label(r)
    if r.unresolved is not None:
        return Unresolved(model.name, label, r.unresolved)
    cardinality = r.cardinality
    assert cardinality is not None  # BIRelationship.__post_init__: None only where unresolved
    if cardinality == "many-to-many":
        return Unresolved(
            model.name, label, "a many-to-many relationship is two relationships through a junction"
        )
    ends: list[tuple[RegisteredTable, str]] = []
    for table_name, column in ((r.from_table, r.from_column), (r.to_table, r.to_column)):
        table = model.table(table_name)
        held = registered.get(table_name)
        if table is None:
            return Unresolved(model.name, label, f"the model has no table {table_name}")
        if held is None:
            return Unresolved(model.name, label, f"{table_name} is backed by no registered table")
        backing_column = _end_column(table, column)
        if backing_column not in held.columns:
            return Unresolved(
                model.name,
                label,
                f"{held.schema_name}.{held.table_name} has no column {backing_column}",
            )
        ends.append((held, backing_column))
    (start, start_column), (end, end_column) = ends
    return RelationshipProposal(
        model.name,
        label,
        start.id,
        start_column,
        end.id,
        end_column,
        cardinality,
        f"the {model.name} model relates {r.from_table}[{r.from_column}] to "
        f"{r.to_table}[{r.to_column}]",
    )


#: A table as DAX names it: quoted, or a bare name.
_TABLE = r"(?P<table>'[^']+'|[A-Za-z_][\w ]*?)"
#: A DAX measure that is one aggregate of one column.
_DAX_COLUMN = re.compile(
    r"^\s*(?P<function>SUM|AVERAGE|MIN|MAX|COUNT|COUNTA|DISTINCTCOUNT)\s*\(\s*"
    + _TABLE
    + r"\s*\[(?P<column>[^\]]+)\]\s*\)\s*$",
    re.IGNORECASE,
)
#: A DAX measure that counts a table's rows.
_DAX_ROWS = re.compile(r"^\s*COUNTROWS\s*\(\s*" + _TABLE + r"\s*\)\s*$", re.IGNORECASE)
_AGGREGATE: Mapping[str, type[exp.AggFunc]] = {
    "SUM": exp.Sum,
    "AVERAGE": exp.Avg,
    "MIN": exp.Min,
    "MAX": exp.Max,
    "COUNT": exp.Count,
    "COUNTA": exp.Count,
}


def _dax_table(match: re.Match[str]) -> str:
    name = match.group("table").strip()
    if name.startswith("'"):
        return name[1:-1]
    return name


def _dax_sql(
    m: BIMeasure, model: BIModel, registered: Mapping[str, RegisteredTable]
) -> tuple[int | None, str | None, str | None]:
    """The registered table and the SQL aggregate ``m`` computes; or two Nones and why not."""
    found = _DAX_COLUMN.match(m.expression)
    rows = _DAX_ROWS.match(m.expression)
    match = rows if found is None else found
    if match is None:
        return None, None, "only one aggregate of one column, or a count of rows, is read exactly"
    table_name = _dax_table(match)
    held = registered.get(table_name)
    table = model.table(table_name)
    if table is None:
        return None, None, f"the model has no table {table_name}"
    if held is None:
        return None, None, f"{table_name} is backed by no registered table"
    if found is None:
        return held.id, exp.Count(this=exp.Star()).sql(), None
    column = _end_column(table, found.group("column"))
    if column not in held.columns:
        return None, None, f"{held.schema_name}.{held.table_name} has no column {column}"
    ref = exp.column(column, table=held.name)
    function = found.group("function").upper()
    if function == "DISTINCTCOUNT":
        node: exp.Expr = exp.Count(this=exp.Distinct(expressions=[ref]))
    else:
        node = _AGGREGATE[function](this=ref)
    return held.id, node.sql(), None


def _sql_sql(
    m: BIMeasure, model: BIModel, registered: Mapping[str, RegisteredTable]
) -> tuple[int | None, str | None, str | None]:
    """The registered table and the SQL aggregate ``m`` states over its model table's backing
    columns, each named unqualified and then qualified by the registered table's name; or two
    Nones and why not."""
    if model.table(m.table) is None:
        return None, None, f"the model has no table {m.table}"
    held = registered.get(m.table)
    if held is None:
        return None, None, f"{m.table} is backed by no registered table"
    tree = sqlglot.parse_one(m.expression)
    for col in tree.find_all(exp.Column):
        if col.table:
            return None, None, f"{col.sql()} names a table; a sql measure names columns only"
        if col.name not in held.columns:
            return None, None, f"{held.schema_name}.{held.table_name} has no column {col.name}"
        col.set("table", exp.to_identifier(held.name))
    return held.id, tree.sql(), None


def _metric(
    model: BIModel, m: BIMeasure, registered: Mapping[str, RegisteredTable]
) -> MetricProposal:
    if m.unresolved is not None:
        table_id, sql, reason = None, None, m.unresolved
    elif m.language == "dax":
        table_id, sql, reason = _dax_sql(m, model, registered)
    elif m.language == "sql":
        table_id, sql, reason = _sql_sql(m, model, registered)
    else:
        table_id, sql, reason = None, None, f"a {m.language} measure is read by its own source"
    return MetricProposal(
        model.name, m.name, table_id, sql, m.expression, m.language, m.description, reason
    )


def _terms(model: BIModel) -> list[TermProposal]:
    found: list[TermProposal] = []
    for t in model.tables:
        if t.description:
            found.append(TermProposal(model.name, t.name, t.description, "table", t.name))
        for c in t.columns:
            if c.description:
                found.append(
                    TermProposal(model.name, c.name, c.description, "column", f"{t.name}.{c.name}")
                )
    for m in model.measures:
        if m.description:
            found.append(TermProposal(model.name, m.name, m.description, "measure", m.name))
    return found


def propose(
    model: BIModel,
    sources: Iterable[RegisteredSource],
    tables: Iterable[RegisteredTable],
) -> Proposals:
    """What ``model`` proposes against the registered ``sources`` and ``tables``."""
    table_proposals, registered = _backed(model, list(sources), list(tables))
    relationships: list[RelationshipProposal] = []
    unresolved: list[Unresolved] = []
    for r in model.relationships:
        read = _relationship(model, r, registered)
        if isinstance(read, RelationshipProposal):
            relationships.append(read)
        else:
            unresolved.append(read)
    return Proposals(
        tables=tuple(table_proposals),
        relationships=tuple(relationships),
        metrics=tuple(_metric(model, m, registered) for m in model.measures),
        terms=tuple(_terms(model)),
        unresolved=tuple(unresolved),
    )


def as_dict(p: Any) -> dict[str, Any]:
    """A proposal as the JSON its record keeps."""
    return asdict(p)
