# Copyright (c) 2026 Kenneth Stott
# Canary: f1fdfd5d-faa2-4e32-9957-6fde643996b4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``$expand``: a navigation property read in its parent's one statement (REQ-2193).

A navigation property is a relationship field of the read's GraphQL text, compiled as GraphQL
compiles it: one grouped read per field, joined by key (``sql_selection.rel_read``), so a parent
stays one row whatever it expands, and two to-many fields do not multiply each other. GraphQL's own
``where`` and ``order_by`` on a relationship compile to a lateral join instead, which repeats the
parent per related row, so a nested ``$filter``, ``$orderby`` and ``$skip`` are added to that read's
rows here, as ``$filter`` is added to the root's: the filter on its rows, the order the one each
key's rows are numbered and listed in, the skip the numbers the page starts past.
``validate_sql`` and ``apply_governance`` then read the read as they read any SELECT: the related
table's masks, row rules and column grants are theirs, and a role's row ceiling bounds the list.

A to-many field reads one row past its page: that row says the list has more, and is not returned.
The rest is read from ``set(key)/navigation``, which is the same read for one parent, so the parent
must be addressable: a set with no key, or whose key the role reads masked, has no address.
"""

# Requirements: REQ-2193

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from urllib.parse import urlencode

from sqlglot import exp

from provisa.api.odata.errors import QueryOptionRefused
from provisa.api.odata.filter_sql import filter_condition
from provisa.api.odata.model import EntitySet, Navigation, entity_set
from provisa.api.odata.query import Expansion, QueryOptions
from provisa.api.role_surface import RoleSurface
from provisa.compiler.sql_types import CompiledQuery

EXPAND_PAGE_SIZE = 1000

#: The key properties a set's rows are addressed by, for this role: none where it has no address.
Addressing = Callable[[EntitySet], tuple[str, ...]]


def page_of(top: int | None, size: int) -> tuple[int, int]:
    """The rows a page holds, and the one past them read to see whether the rows go on: none when
    ``top`` is what ends them."""
    page = size if top is None else min(top, size)
    return page, 1 if top is None or top > page else 0


def _no_property(name: str, entity: EntitySet) -> QueryOptionRefused:
    # A column the role cannot see is unknown, as one that does not exist is.
    return QueryOptionRefused(400, "invalid_query_option", f"no property {name!r} of {entity.name}")


def selected(entity: EntitySet, options: QueryOptions) -> tuple[str, ...]:
    if options.select is None:
        return tuple(p.name for p in entity.properties)
    for name in options.select:
        if entity.property(name) is None:
            raise _no_property(name, entity)
    return options.select


def ordered_by(entity: EntitySet, options: QueryOptions) -> list[dict[str, str]]:
    """The client's order, then the read's own, so a page boundary between rows equal in the
    client's keys loses none. OData sorts a null first ascending and last descending."""
    for key in options.order_by:
        if entity.property(key.name) is None:
            raise _no_property(key.name, entity)
    asked = [
        {"field": key.name, "dir": "desc_nulls_last" if key.descending else "asc_nulls_first"}
        for key in options.order_by
    ]
    named = {key.name for key in options.order_by}
    return asked + [{"field": n, "dir": "asc"} for n in entity.ordering if n not in named]


@dataclass(frozen=True)
class Plan:
    """One expansion against the role's model."""

    navigation: Navigation
    target: EntitySet
    parent_key: tuple[str, ...]  # the parent's address; empty when it has none
    options: QueryOptions
    raw: tuple[tuple[str, str], ...]
    fields: tuple[str, ...]  # the properties written
    children: tuple[Plan, ...]
    page: int
    probe: int


def _plan(
    surface: RoleSurface, parent: EntitySet, expansion: Expansion, addressing: Addressing
) -> Plan:
    navigation = parent.navigation(expansion.name)
    if navigation is None:
        # A relationship into a table the role cannot see is unknown, as one that does not exist.
        raise QueryOptionRefused(
            400,
            "invalid_query_option",
            f"no navigation property {expansion.name!r} of {parent.name}",
        )
    target = entity_set(surface, navigation.target_set, navigations=True)
    assert target is not None  # _navigations keeps only a target the role has a set for
    options = expansion.options
    if not navigation.collection and (
        options.filter is not None or options.order_by or options.top is not None or options.skip
    ):
        raise QueryOptionRefused(
            400,
            "invalid_query_option",
            f"$expand: {navigation.name} is single-valued, so it takes only $select and $expand",
        )
    page, probe = page_of(options.top, EXPAND_PAGE_SIZE) if navigation.collection else (1, 0)
    return Plan(
        navigation,
        target,
        addressing(parent),
        options,
        expansion.raw,
        selected(target, options),
        plans_of(surface, target, options.expand, addressing),
        page,
        probe,
    )


def plans_of(
    surface: RoleSurface,
    entity: EntitySet,
    expansions: tuple[Expansion, ...],
    addressing: Addressing,
) -> tuple[Plan, ...]:
    return tuple(_plan(surface, entity, e, addressing) for e in expansions)


def read_fields(fields: tuple[str, ...], plans: tuple[Plan, ...]) -> list[str]:
    """The GraphQL selection of one level: its properties, the key a nextLink addresses its rows
    by (read whether or not it is written), and each expansion. ``$top=0`` selects no rows."""
    keys = [k for plan in plans if plan.navigation.collection for k in plan.parent_key]
    return [
        *dict.fromkeys((*fields, *keys)),
        *(_field(plan) for plan in plans if plan.page > 0),
    ]


def _field(plan: Plan) -> str:
    arguments = f"(limit: {plan.page + plan.probe})" if plan.navigation.collection else ""
    selection = " ".join(read_fields(plan.fields, plan.children))
    return f"{plan.navigation.name}{arguments} {{ {selection} }}"


def _value_of(select: exp.Select, name: str) -> exp.Expr:
    """What ``select`` holds for the relationship field ``name``: a projection of the root, a
    key of a relationship's json_object."""
    for projection in select.expressions:
        if projection.alias == name:
            return projection.this
        value = projection.unalias()
        if isinstance(value, exp.JSONObject):
            for pair in value.expressions:
                if pair.this.name == name:
                    return pair.expression
    raise AssertionError(f"the statement has no field {name}")


def _from_of(select: exp.Select) -> exp.Expr:
    return (select.args.get("from_") or select.args["from"]).this


def _read_of(select: exp.Select, value: exp.Expr) -> tuple[exp.Select, exp.Select]:
    """The grouped read a relationship field's ``value`` is the column of
    (``sql_selection.rel_read``: ``r._value``, a list's coalesced to []), joined in ``select``,
    and the SELECT of its rows that builds each one's json_object: the read's numbered rows (a
    to-one, a list with a cap -- a to-many expansion always has one), else the read itself."""
    from provisa.compiler.sql_selection import READ_ROWS

    column = value.this if isinstance(value, exp.Coalesce) else value
    assert isinstance(column, exp.Column), value.sql()
    join = next(j for j in select.args.get("joins") or [] if j.this.alias == column.table)
    read = join.this.this
    source = _from_of(read)
    if isinstance(source, exp.Subquery) and source.alias == READ_ROWS:
        return read, source.this
    return read, read


def _ordering(rows: exp.Select, plan: Plan) -> list[exp.Ordered]:
    alias = _from_of(rows).alias_or_name
    keys = []
    for key in ordered_by(plan.target, plan.options):
        found = plan.target.property(key["field"])
        assert found is not None
        keys.append(
            exp.Ordered(
                this=exp.column(found.column, table=alias, quoted=True),
                desc=key["dir"] == "desc_nulls_last",
                nulls_first=key["dir"] == "asc_nulls_first",
            )
        )
    return keys


def _narrow(read: exp.Select, rows: exp.Select, plan: Plan, params: list) -> None:
    """The expansion's filter on the read's rows, its order the order each key's rows are
    numbered and listed in, and its skip the numbers the list starts past."""
    from provisa.compiler.sql_selection import READ_ROW, READ_ROWS

    if plan.options.filter is not None:
        where, bound = filter_condition(plan.target, plan.options.filter, len(params) + 1)
        rows.where(where, copy=False)
        params.extend(bound)
    keys = _ordering(rows, plan)
    if keys:
        numbering = next(p.this for p in rows.expressions if p.alias == READ_ROW)
        assert isinstance(numbering, exp.Window)
        numbering.set("order", exp.Order(expressions=keys))
        listed = read.find(exp.JSONArrayAgg)
        assert listed is not None
        listed.set(
            "this",
            exp.Order(
                this=listed.this,
                expressions=[exp.Ordered(this=exp.column(READ_ROW, table=READ_ROWS, quoted=True))],
            ),
        )
    if plan.options.skip:
        # The page's numbers: past the skip, as many as the read's cap reads.
        cap = read.args["where"].this
        assert isinstance(cap, exp.LTE), cap.sql()
        cap.set(
            "expression",
            exp.Literal.number(int(cap.expression.name) + plan.options.skip),
        )
        read.where(
            exp.GT(
                this=exp.column(READ_ROW, quoted=True),
                expression=exp.Literal.number(plan.options.skip),
            ),
            copy=False,
        )


def _shape(select: exp.Select, plans: tuple[Plan, ...], params: list) -> None:
    for plan in plans:
        if plan.page == 0:
            continue
        read, rows = _read_of(select, _value_of(select, plan.navigation.name))
        if plan.navigation.collection:
            _narrow(read, rows, plan, params)
        _shape(rows, plan.children, params)


def with_expansions(compiled: CompiledQuery, plans: tuple[Plan, ...]) -> CompiledQuery:
    """``compiled`` with each expansion's filter, order and skip on its rows."""
    if not plans:
        return compiled
    if any(column.nested_in is not None for column in compiled.columns):
        # A to-one field over a table replicated row by row is joined, not aggregated
        # (sql_where._joins_row_level_to_one), and has no subquery to read.
        raise QueryOptionRefused(
            501, "not_implemented", "$expand of a table replicated row by row is not served"
        )
    # REQ-913: the compiler's tree, never a parse of its text.
    statement = compiled.statement_copy()
    assert isinstance(statement, exp.Select)
    params = list(compiled.params)
    _shape(statement, plans, params)
    sql = statement.sql(dialect="postgres")
    return replace(compiled, sql=sql, params=params, built=(sql, statement))


def page_link(
    url: str, items: tuple[tuple[str, str], ...], options: QueryOptions, taken: int
) -> str:
    """The read at ``url`` from the row after this page, keeping the client's own options."""
    query = [(k, v) for k, v in items if k not in ("$top", "$skip")]
    if options.top is not None:
        query.append(("$top", str(options.top - taken)))
    query.append(("$skip", str(options.skip + taken)))
    return f"{url}?{urlencode(query, safe='$,*')}"


def context_selection(options: QueryOptions) -> str:
    """What a read selects, as a context URL states it: an expansion appears where it narrows what
    is read of its target."""
    selection = list(options.select or ())
    nested = [
        f"{e.name}({inner})" for e in options.expand if (inner := context_selection(e.options))
    ]
    if nested and options.select is None:
        selection.append("*")
    return ",".join([*selection, *nested])
