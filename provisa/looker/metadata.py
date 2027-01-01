# Copyright (c) 2026 Kenneth Stott
# Canary: 2d628583-9e9d-4e9c-9067-b5897cce0d64
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a Looker instance's LookML says of the data under it (REQ-2495): each view that is a
table of a database, its columns and measures, and the joins its explores make, read from the API
(``/lookml_models``, ``/lookml_models/{model}/explores/{explore}``, ``/connections/{name}``).

A view is read per model: the fields every explore of the model shows of it together. Nothing is
guessed. A dimension is a column only where its SQL is ``${TABLE}.<column>`` and its type passes
the column through unchanged; a view is a table only where its ``sql_table_name`` names one; a join
relates two columns only where its ``sql_on`` (or ``foreign_key``) equates two such dimensions; a
measure has an expression only where it aggregates one such column, or counts rows. Everything else
is kept with the reason it was not read, never proposed from an approximation.
"""

# Requirements: REQ-2495

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Literal

from provisa.looker.api import LookerApi

#: How many rows of one table meet one row of the other.
Cardinality = Literal["many-to-one", "one-to-many", "one-to-one", "many-to-many"]

#: Looker's join relationship -> the cardinality from the explore's side to the joined view.
CARDINALITY: dict[str, Cardinality] = {
    "many_to_one": "many-to-one",
    "one_to_many": "one-to-many",
    "one_to_one": "one-to-one",
    "many_to_many": "many-to-many",
}

#: A measure type -> the SQL aggregate it is, over one column.
AGGREGATES = {
    "sum": "SUM({})",
    "average": "AVG({})",
    "min": "MIN({})",
    "max": "MAX({})",
    "count_distinct": "COUNT(DISTINCT {})",
}

#: The dimension types whose value is their SQL's, unchanged: a timeframe (``date_date``,
#: ``time_month``) truncates its column, a tier buckets it, a yesno tests it.
PASSTHROUGH = frozenset({"string", "number", "zipcode", "date_raw", "time_raw"})

_IDENT = r'(?:"[^"]+"|`[^`]+`|\[[^\]]+\]|[A-Za-z_][\w$]*)'
_TABLE_COLUMN = re.compile(rf"^\s*\$\{{TABLE\}}\.({_IDENT})\s*$")
_ONE_FIELD = re.compile(r"^\s*\$\{([\w.]+)\}\s*$")
# A relation, as sql_table_name writes it, with the alias Looker may give it ("prod.orders AS o").
_RELATION = re.compile(
    rf"^\s*({_IDENT}(?:\.{_IDENT}){{0,2}})(?:\s+(?:AS\s+)?{_IDENT})?\s*$", re.IGNORECASE
)
_EQUALITY = re.compile(r"^\s*\$\{([\w.]+)\}\s*=\s*\$\{([\w.]+)\}\s*$")
_AND = re.compile(r"\s+AND\s+", re.IGNORECASE)
_PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class LookmlHidden(RuntimeError):
    """The API user may not see an explore's LookML, so its fields carry no SQL: the source's key
    pair needs a role with the see_lookml permission on the model."""

    def __init__(self, model: str, explore: str):
        super().__init__(
            f"explore {model}.{explore}: the API user may not see its LookML (see_lookml), so "
            "its fields' SQL is not returned"
        )


class LookerAnswerIncomplete(RuntimeError):
    """Looker answered without a part this read needs: which, and of what."""


class Untranslated(ValueError):
    """Why a piece of LookML is not read as SQL."""


def _unquoted(identifier: str) -> str:
    identifier = identifier.strip()
    if identifier[:1] in '"`[' and len(identifier) > 1:
        return identifier[1:-1]
    return identifier


def _quoted(column: str) -> str:
    """``column`` as SQL names it: bare where it is a plain name, else double-quoted."""
    if _PLAIN.match(column):
        return column
    return '"' + column.replace('"', '""') + '"'


def column_of(sql: str | None, kind: str) -> str | None:
    """The column a dimension of type ``kind`` is, where its SQL is ``${TABLE}.<column>`` and the
    type passes the column through unchanged; None otherwise."""
    if sql is None or kind not in PASSTHROUGH:
        return None
    found = _TABLE_COLUMN.match(sql)
    return _unquoted(found.group(1)) if found else None


def _needed(obj: dict, key: str, of: str) -> object:
    value = obj[key]
    if value is None:
        raise LookerAnswerIncomplete(f"Looker answered {of} with no {key}")
    return value


@dataclass(frozen=True)
class Backing:
    """The table of a database a view reads: the Looker connection's dialect and host, and the
    relation its ``sql_table_name`` names (a part it leaves out is the connection's)."""

    kind: str
    server: str | None
    database: str | None
    schema: str | None
    table: str


@dataclass(frozen=True)
class Column:
    name: str  # the database column
    data_type: str  # Looker's type of the dimension
    description: str | None
    field: str  # the LookML field (view.field) that reads it
    label: str | None
    primary_key: bool


@dataclass(frozen=True)
class Measure:
    name: str  # the LookML field, view.measure
    view: str
    description: str | None
    label: str | None
    lookml: str | None  # the measure's own sql, as LookML writes it
    definition: str  # the measure as LookML states it: its type, sql and filters, as JSON
    expression: str | None  # the SQL over the view's table; None where not translated
    unresolved: str | None  # why it was not translated


@dataclass(frozen=True)
class View:
    name: str
    model: str
    connection: str
    sql_table_name: str | None
    backing: Backing | None
    unresolved: str | None  # why it names no table
    columns: tuple[Column, ...]
    measures: tuple[Measure, ...]
    #: Every dimension's column, by field name (``order_id``), None where it is not a column
    #: (:func:`column_of`); a join's ``${view.field}`` resolves through it.
    dimension_columns: dict[str, str | None]
    primary_key: str | None  # the primary key dimension's field name


@dataclass(frozen=True)
class Join:
    explore: str  # model.explore
    from_view: str | None
    from_field: str | None  # the dimension of from_view (its name in the view) it equates
    from_column: str | None  # that dimension's column
    to_view: str
    to_field: str | None
    to_column: str | None
    cardinality: Cardinality | None
    sql_on: str | None
    unresolved: str | None  # why it relates no two columns


@dataclass
class Metadata:
    #: By (model, view).
    views: dict[tuple[str, str], View]
    joins: list[Join]
    models: list[str] = field(default_factory=list)


def backing_of(sql_table_name: str | None, connection: dict) -> Backing:
    """The table ``sql_table_name`` names on ``connection`` (Looker's DBConnection). Raises
    :class:`Untranslated` where it names none."""
    if sql_table_name is None:
        raise Untranslated("no sql_table_name: a derived table, or LookML hidden from the API user")
    found = _RELATION.match(sql_table_name)
    if found is None:
        raise Untranslated(f"derived table: {sql_table_name.strip()[:200]} is not a table name")
    parts = [_unquoted(p) for p in re.findall(_IDENT, found.group(1))]
    database, schema = connection["database"], connection["schema"]
    if len(parts) == 3:
        database, schema = parts[0], parts[1]
    elif len(parts) == 2:
        schema = parts[0]
    return Backing(
        kind=connection["dialect_name"],
        server=connection["host"],
        database=database,
        schema=schema,
        table=parts[-1],
    )


def translated(measure: dict, columns: dict[str, str | None]) -> str:
    """A measure's SQL over its view's table, ``columns`` being the view's dimensions' columns: a
    count of rows, or one aggregate of one column (``${TABLE}.col`` or ``${dimension}`` of the same
    view). Raises :class:`Untranslated` naming why it has none."""
    kind = measure["type"]
    if measure["filters"]:
        raise Untranslated("filtered measure: its Looker filter expressions are not translated")
    if kind == "count":
        return "COUNT(*)"
    if kind not in AGGREGATES:
        raise Untranslated(f"measure type {kind!r} is not translated")
    sql = measure["sql"]
    if not sql:
        raise Untranslated("the measure carries no SQL (LookML hidden from the API user)")
    own = measure["original_view"]
    column = column_of(sql, "number")
    one = _ONE_FIELD.match(sql)
    if column is None and one is not None:
        view, _, dim = one.group(1).rpartition(".")
        if view not in ("", own):
            raise Untranslated(f"{sql.strip()} is a field of another view")
        column = columns.get(dim)
    if column is None:
        raise Untranslated(f"{sql.strip()[:200]} is not one column of view {own}")
    return AGGREGATES[kind].format(_quoted(column))


def _measure(f: dict, view: str, columns: dict[str, str | None]) -> Measure:
    expression: str | None = None
    why: str | None = None
    try:
        expression = translated(f, columns)
    except Untranslated as refused:
        why = str(refused)
    return Measure(
        name=f"{view}.{f['name'].rpartition('.')[2]}",
        view=view,
        description=f["description"],
        label=f["label_short"],
        lookml=f["sql"],
        definition=json.dumps(
            {"type": f["type"], "sql": f["sql"], "filters": f["filters"]}, sort_keys=True
        ),
        expression=expression,
        unresolved=why,
    )


@dataclass
class _Seen:
    """One view of one model as its explores show it: every field, by its name in the view."""

    connection: str
    sql_table_name: str | None
    dimensions: dict[str, dict]
    measures: dict[str, dict]


def _view(model: str, name: str, seen: _Seen, connection: dict) -> View:
    dimension_columns: dict[str, str | None] = {}
    columns: list[Column] = []
    primary = None
    for short, f in seen.dimensions.items():
        col = column_of(f["sql"], f["type"])
        dimension_columns[short] = col
        if f["primary_key"]:
            primary = short
        if col is not None:
            columns.append(
                Column(
                    name=col,
                    data_type=f["type"],
                    description=f["description"],
                    field=f"{name}.{short}",
                    label=f["label_short"],
                    primary_key=bool(f["primary_key"]),
                )
            )
    backing: Backing | None = None
    why: str | None = None
    try:
        backing = backing_of(seen.sql_table_name, connection)
    except Untranslated as refused:
        why = str(refused)
    return View(
        name=name,
        model=model,
        connection=seen.connection,
        sql_table_name=seen.sql_table_name,
        backing=backing,
        unresolved=why,
        columns=tuple(columns),
        measures=tuple(_measure(f, name, dimension_columns) for f in seen.measures.values()),
        dimension_columns=dimension_columns,
        primary_key=primary,
    )


def _aliases(explore: dict, joins: list[dict]) -> dict[str, str]:
    """Each name the explore's fields and sql_on name a view by -> the view's name."""
    base = str(_needed(explore, "view_name", f"explore {explore['name']}"))
    aliases = {base: base, explore["name"]: base}
    for join in joins:
        aliases[join["name"]] = join["from"] if join["from"] else join["name"]
    for kind in ("dimensions", "measures"):
        for f in explore["fields"][kind]:
            aliases[f["view"]] = f["original_view"]
    return aliases


def _seen(explore: dict, joins: list[dict], aliases: dict[str, str], into: dict) -> None:
    """Add what ``explore`` shows of its views to ``into`` (by (model, view))."""
    model, connection = explore["model_name"], explore["connection_name"]
    tables = {explore["view_name"]: explore["sql_table_name"]}
    for join in joins:
        tables[aliases[join["name"]]] = join["sql_table_name"]
    for view, sql_table_name in tables.items():
        into.setdefault((model, view), _Seen(connection, sql_table_name, {}, {}))
    for kind in ("dimensions", "measures"):
        for f in explore["fields"][kind]:
            seen = into.setdefault(
                (model, f["original_view"]),
                _Seen(connection, tables.get(f["original_view"]), {}, {}),
            )
            fields = seen.dimensions if kind == "dimensions" else seen.measures
            fields.setdefault(f["name"].rpartition(".")[2], f)


def _resolve(
    ref: str, model: str, aliases: dict[str, str], views: dict[tuple[str, str], View]
) -> tuple[str, str, str]:
    alias, _, dim = ref.rpartition(".")
    if alias not in aliases:
        raise Untranslated(f"${{{ref}}} names no view of the explore")
    view = aliases[alias]
    column = views[(model, view)].dimension_columns.get(dim)
    if column is None:
        raise Untranslated(f"${{{ref}}} is not a column")
    return view, dim, column


def _pair(
    explore: dict, join: dict, aliases: dict[str, str], views: dict[tuple[str, str], View]
) -> tuple[str, str, str, str, str]:
    """The explore's side of a join and the joined view's: (from view, from field, from column,
    to field, to column). Raises :class:`Untranslated` naming why there is none."""
    model = explore["model_name"]
    to_view = aliases[join["name"]]
    if join["foreign_key"]:
        # foreign_key: a dimension of the explore's base view equal to the joined view's key.
        base = explore["view_name"]
        from_col = views[(model, base)].dimension_columns.get(join["foreign_key"])
        key = views[(model, to_view)].primary_key
        to_col = None if key is None else views[(model, to_view)].dimension_columns[key]
        if from_col is None or key is None or to_col is None:
            raise Untranslated("foreign_key names no column pair")
        return base, join["foreign_key"], from_col, key, to_col
    sql_on = join["sql_on"]
    if not sql_on:
        raise Untranslated("the join states no sql_on (LookML hidden, or a cross join)")
    pairs: list[re.Match[str]] = []
    for part in _AND.split(sql_on.strip()):
        pair = _EQUALITY.match(part)
        if pair is None:
            raise Untranslated("sql_on is not an equality of two fields")
        pairs.append(pair)
    if len(pairs) > 1:
        raise Untranslated("a join on more than one column pair is not read")
    a = _resolve(pairs[0].group(1), model, aliases, views)
    b = _resolve(pairs[0].group(2), model, aliases, views)
    if a[0] == to_view and b[0] != to_view:
        a, b = b, a
    if b[0] != to_view or a[0] == to_view:
        raise Untranslated("sql_on does not equate the joined view with another")
    return a[0], a[1], a[2], b[1], b[2]


def _join(
    explore: dict, join: dict, aliases: dict[str, str], views: dict[tuple[str, str], View]
) -> Join:
    where = f"{explore['model_name']}.{explore['name']}"
    to_view = aliases[join["name"]]
    relationship = join["relationship"]
    cardinality = None if relationship is None else CARDINALITY[relationship]
    try:
        if cardinality is None:
            raise Untranslated("the join states no relationship")
        from_view, from_field, from_col, to_field, to_col = _pair(explore, join, aliases, views)
    except Untranslated as refused:
        return Join(
            where, None, None, None, to_view, None, None, cardinality, join["sql_on"], str(refused)
        )
    return Join(
        where, from_view, from_field, from_col, to_view, to_field, to_col, cardinality,
        join["sql_on"], None,
    )  # fmt: skip


def read_explores(explores: list[dict], connections: dict[str, dict]) -> Metadata:
    """The views and joins of ``explores`` (each Looker's LookmlModelExplore), over their
    ``connections`` by name. A view is read once per model, with the fields of every explore."""
    seen: dict[tuple[str, str], _Seen] = {}
    read: list[tuple[dict, list[dict], dict[str, str]]] = []
    models: list[str] = []
    for explore in explores:
        name = str(_needed(explore, "name", "an explore"))
        model = str(_needed(explore, "model_name", f"explore {name}"))
        _needed(explore, "connection_name", f"explore {model}.{name}")
        if explore["can_see_lookml"] is False:
            raise LookmlHidden(model, name)
        joins = _needed(explore, "joins", f"explore {model}.{name}")
        assert isinstance(joins, list)
        aliases = _aliases(explore, joins)
        _seen(explore, joins, aliases, seen)
        read.append((explore, joins, aliases))
        if model not in models:
            models.append(model)
    views = {key: _view(key[0], key[1], s, connections[s.connection]) for key, s in seen.items()}
    joins_read = [
        _join(explore, join, aliases, views) for explore, joins, aliases in read for join in joins
    ]
    return Metadata(views=views, joins=joins_read, models=models)


async def fetch(api: LookerApi) -> Metadata:
    """Every explore of every LookML model, with the connections they read. A model with no
    content lists no explores."""
    explores = []
    for model in await api.paged("/lookml_models"):
        if model["explores"] is None:
            if model["has_content"]:
                raise LookerAnswerIncomplete(
                    f"Looker answered model {model['name']} with no explores"
                )
            continue
        for nav in model["explores"]:
            explores.append(await api.get(f"/lookml_models/{model['name']}/explores/{nav['name']}"))
    connections = {
        name: await api.get(f"/connections/{name}")
        for name in sorted({e["connection_name"] for e in explores})
    }
    return read_explores(explores, connections)


async def content(api: LookerApi) -> dict[str, list[dict]]:
    """The looks and dashboards, each paged."""
    return {
        "looks": await api.paged("/looks/search"),
        "dashboards": await api.paged("/dashboards/search"),
    }
