# Copyright (c) 2026 Kenneth Stott
# Canary: 8f6d0dbb-f2b6-4bb9-be53-6a47875db847
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A GraphQL read as the OData request that answers the same rows (REQ-2136, OPEN AS QUERY).

The read is the one ``compiler/graphql_to_api.py`` takes from the query for every API; this writes
it in OData's words, and reads what it wrote back with the service's own parser and model, so a
request it gives is one the service serves. What OData has no exact word for is refused by name.

GraphQL's conditions are SQL's: a comparison with a null holds neither way, and ``_not`` of it
neither. OData's hold or do not: ``ne`` and ``not`` keep a null. So a negation is carried down to
each comparison, and a negated one also says the property is not null. GraphQL sorts a null as the
largest value and OData as the smallest, so an order OData would place nulls otherwise in is
refused, unless its property holds none."""

# Requirements: REQ-2136, REQ-2193

from __future__ import annotations

import re
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode
from uuid import UUID

from graphql import GraphQLNonNull, get_named_type

from provisa.api.odata.errors import QueryOptionRefused
from provisa.api.odata.expand import Plan, ordered_by, plans_of, selected
from provisa.api.odata.filter_sql import KINDS, filter_condition
from provisa.api.odata.headers import SERVICE_ROOT
from provisa.api.odata.model import EntitySet, Property, entity_set
from provisa.api.odata.query import QueryOptions, parse_query_options
from provisa.api.role_surface import RoleSurface
from provisa.compiler.graphql_to_api import Read, Rows, Writer, flat_order
from provisa.compiler.naming import compiled_logical, compiled_operator
from provisa.compiler.sql_to_api import Equivalent, NoEquivalent
from provisa.compiler.sql_where import text_cast
from provisa.core.ir_types import subtype_named, to_ir

#: The comparisons, each with the one that holds where it does not and neither side is null.
_COMPARISONS = {
    "eq": ("eq", "ne"),
    "neq": ("ne", "eq"),
    "gt": ("gt", "le"),
    "gte": ("ge", "lt"),
    "lt": ("lt", "ge"),
    "lte": ("le", "gt"),
}
#: Each operator that is another's negation.
_NEGATED = {"nin": "in", "nlike": "like", "nilike": "ilike"}
#: The types whose values OData holds as strings and GraphQL compares by their own rules, with every
#: subtype (ir_types.SUBTYPES).
_NOT_TEXT = frozenset({"json", "interval"})
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
_OWN_COLUMNS = "OData filters and sorts rows by their own columns only"


def odata_writer(surface: RoleSurface) -> Writer:
    """Writes a read on the OData service as ``surface``'s role is served it."""

    def write(read: Read) -> Equivalent:
        return Equivalent(_request(surface, read))

    return write


def _request(surface: RoleSurface, read: Read) -> str:
    if read.kind != "rows":
        raise NoEquivalent(None, "OData here serves rows, not aggregates.")
    for name in (*read.native, *read.rest):
        raise NoEquivalent(name, "an OData read takes no such argument")
    assert read.rows is not None  # a read of rows
    entity = entity_set(surface, read.meta.field_name, navigations=True)
    if entity is None:
        raise NoEquivalent(read.meta.field_name, "OData serves no such entity set")
    options = _Writer(surface).options(
        entity, read.rows, read.where, read.order, read.limit, read.offset
    )
    query = urlencode(options, quote_via=quote, safe="$,/:@()'*")
    _check(surface, entity, query)
    return f"{SERVICE_ROOT}/{entity.name}" + (f"?{query}" if query else "")


def _check(surface: RoleSurface, entity: EntitySet, query: str) -> None:
    """Refuse what the service would: ``query`` read by its own parser against its own model."""

    def conditions(of: EntitySet, options: QueryOptions, plans: tuple[Plan, ...]) -> None:
        selected(of, options)
        ordered_by(of, options)
        if options.filter is not None:
            filter_condition(of, options.filter, 1)
        for plan in plans:
            conditions(plan.target, plan.options, plan.children)

    try:
        options = parse_query_options(parse_qsl(query))
        conditions(entity, options, plans_of(surface, entity, options.expand, lambda e: e.key))
    except QueryOptionRefused as exc:
        raise NoEquivalent(None, str(exc)) from exc


class _Writer:
    def __init__(self, surface: RoleSurface) -> None:
        self.surface = surface
        self.ctx = surface.context

    def options(
        self,
        entity: EntitySet,
        rows: Rows,
        where: dict[str, Any],
        order: list[tuple[str, str]],
        limit: int | None,
        offset: int,
    ) -> list[tuple[str, str]]:
        """A read's system query options, an expansion's among them."""
        for name in rows.columns:
            _property(entity, name, "OData serves the table's columns only")
        out: list[tuple[str, str]] = []
        if where:
            out.append(("$filter", self._condition(entity, where, negated=False)))
        if rows.columns:
            out.append(("$select", ",".join(rows.columns)))
        if rows.related:
            expanded = [self._expansion(entity, *related) for related in rows.related.items()]
            out.append(("$expand", ",".join(expanded)))
        if order:
            out.append(("$orderby", self._order(entity, order)))
        if limit is not None:
            out.append(("$top", str(limit)))
        if offset:
            out.append(("$skip", str(offset)))
        return out

    def _expansion(self, parent: EntitySet, name: str, rows: Rows) -> str:
        navigation = parent.navigation(name)
        if navigation is None:
            raise NoEquivalent(name, "OData serves no such navigation property")
        target = entity_set(self.surface, navigation.target_set, navigations=True)
        assert target is not None  # model._navigations keeps only a target the role has a set for
        args = dict(rows.args)
        where = args.pop("where", {})
        order = args.pop("order_by", [])
        limit = args.pop("limit", None)
        offset = args.pop("offset", 0)
        for argument in args:
            raise NoEquivalent(f"{name}({argument})", "an OData expansion takes no such argument")
        options = self.options(target, rows, where, flat_order(order), limit, offset)
        return f"{name}({';'.join(f'{option}={value}' for option, value in options)})"

    def _order(self, entity: EntitySet, order: list[tuple[str, str]]) -> str:
        fields = get_named_type(self.surface.schema.query_type.fields[entity.name].type).fields  # pyright: ignore[reportAttributeAccessIssue] -- a table's field is of an object
        keys: dict[str, str] = {}
        for path, direction in order:
            found = _property(entity, path, _OWN_COLUMNS)
            way, _, nulls = direction.partition("_")
            descending = way == "desc"
            nulls_first = nulls == "nulls_first" if nulls else descending
            never_null = path in entity.key or isinstance(fields[path].type, GraphQLNonNull)
            if nulls_first == descending and not never_null:
                raise NoEquivalent(
                    f"{path}: {direction}", "OData sorts a null first ascending, last descending"
                )
            # A property sorted by again orders nothing the first did not.
            keys.setdefault(found.name, " desc" if descending else "")
        return ",".join(f"{name}{way}" for name, way in keys.items())

    def _condition(self, entity: EntitySet, where: dict[str, Any], *, negated: bool) -> str:
        """``where`` as a filter that keeps the rows GraphQL's keeps; ``negated``, the rows its
        ``_not`` keeps, which are those it is false of and not those it is neither of."""
        parts = []
        for key, value in where.items():
            if value is None:
                raise NoEquivalent(f"{key}: null", "a null is no condition")
            if entity.table_id in self.ctx.postgraphile_tables:
                key = compiled_logical(key)
            if key in ("_and", "_or"):
                each = value if isinstance(value, list) else [value]
                if None in each:
                    raise NoEquivalent(f"{key}: [null]", "a null is no condition")
                said = [self._condition(entity, one, negated=negated) for one in each]
                parts.append(_joined(said, every=(key == "_and") != negated))
            elif key == "_not":
                parts.append(self._condition(entity, value, negated=not negated))
            else:
                parts += self._comparisons(entity, key, value, negated)
        return _joined(parts, every=not negated)

    def _comparisons(
        self, entity: EntitySet, name: str, tests: dict[str, Any], negated: bool
    ) -> list[str]:
        found = _property(entity, name, _OWN_COLUMNS)
        if self.ctx.where_values.get(entity.table_id, {}).get(found.column) is not None:
            # An enum's or a money's value has a form of its own in GraphQL (sql_where.WhereValues).
            raise NoEquivalent(name, "OData compares the column by another form of its values")
        return [_comparison(found, op, value, negated) for op, value in tests.items()]


def _property(entity: EntitySet, name: str, reason: str) -> Property:
    found = entity.property(name)
    if found is None:
        raise NoEquivalent(name, reason)
    return found


def _joined(parts: list[str], *, every: bool) -> str:
    """The rows all of ``parts`` keep, or any of them: of none, every row, or no row."""
    if not parts:
        return "true" if every else "false"
    if len(parts) == 1:
        return parts[0]
    return f"({(' and ' if every else ' or ').join(parts)})"


def _comparison(found: Property, given: str, value: Any, negated: bool) -> str:
    """One comparison of a property as a condition that is false of a null, as SQL's keeps none."""
    name = found.name
    op = compiled_operator(given)
    if op in _NEGATED:
        op, negated = _NEGATED[op], not negated
    if value is None:
        raise NoEquivalent(f"{name}: {{{given}: null}}", "a comparison with null keeps no row")
    if op == "is_null":
        return f"{name} {'eq' if value != negated else 'ne'} null"
    if to_ir(found.data_type) in _NOT_TEXT or subtype_named(found.data_type) is not None:
        # A string to OData only for want of a type of its own (edm.edm_type).
        raise NoEquivalent(name, f"OData compares a {found.data_type} as text")
    if op in _COMPARISONS:
        said = _COMPARISONS[op][negated]
        compared = f"{name} {said} {_literal(found, value)}"
        return f"({compared} and {name} ne null)" if said == "ne" else compared
    if op == "in":
        return _listed(found, value if isinstance(value, list) else [value], negated)
    if op in ("like", "ilike"):
        return _not_null(name, _pattern(name, op, value), negated)
    raise NoEquivalent(f"{name}: {{{given}: ...}}", "OData has no such comparison")


def _not_null(name: str, condition: str, negated: bool) -> str:
    return f"(not ({condition}) and {name} ne null)" if negated else condition


def _listed(found: Property, values: list[Any], negated: bool) -> str:
    if not values:
        return "true" if negated else "false"
    held = [v for v in values if v is not None]
    if not held or (negated and len(held) < len(values)):
        return "false"  # a value that is none of them may be the null among them: neither holds
    said = ",".join(_literal(found, v) for v in held)
    return _not_null(found.name, f"{found.name} in ({said})", negated)


def _pattern(name: str, op: str, pattern: Any) -> str:
    """LIKE's ``pattern`` as the text function that matches the same values."""
    clause = f"{name}: {{{op}: {pattern!r}}}"
    if not isinstance(pattern, str):
        raise NoEquivalent(clause, "OData matches a pattern in text only")
    runs: list[str] = [""]  # the text between the pattern's %
    characters = iter(pattern)
    for character in characters:
        if character == "%":
            runs.append("")
        elif character == "_":
            raise NoEquivalent(clause, "OData has no form for a pattern's _")
        elif character == "\\":
            escaped = next(characters, None)
            if escaped is None:
                raise NoEquivalent(clause, "the pattern ends in its escape")
            runs[-1] += escaped
        else:
            runs[-1] += character
    subject = name
    if op == "ilike":
        text = "".join(runs)
        if not text.isascii():
            # The engine lowers the property by its own collation and this lowers the pattern.
            raise NoEquivalent(clause, "OData ignores the case of plain ASCII text only")
        subject = f"tolower({name})"
        runs = [run.lower() for run in runs]
    held = [run for run in runs if run]
    if len(held) > 1:
        raise NoEquivalent(clause, "OData has no form for a % inside a pattern")
    if not held:
        return f"{name} eq ''" if len(runs) == 1 else f"{name} ne null"
    text = _quoted(held[0])
    opens, closes = not runs[0], not runs[-1]
    if opens and closes:
        return f"contains({subject},{text})"
    if opens:
        return f"endswith({subject},{text})"
    return f"startswith({subject},{text})" if closes else f"{subject} eq {text}"


def _quoted(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _literal(found: Property, value: Any) -> str:
    """``value`` as a literal of the property's Edm type."""
    kind = KINDS[found.type.name]
    try:
        text = _LITERALS[kind](value, found) if kind in _LITERALS else None
    except ValueError:
        text = None
    if text is None:
        raise NoEquivalent(f"{found.name}: {value!r}", f"is no OData value of {found.type.name}")
    return text


def _string(value: Any, _found: Property) -> str | None:
    return _quoted(value) if isinstance(value, str) else None


def _number(value: Any, _found: Property) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return format(Decimal(repr(value)), "f")
    return value if isinstance(value, str) and _NUMBER.fullmatch(value) else None


def _boolean(value: Any, _found: Property) -> str | None:
    return ("true" if value else "false") if isinstance(value, bool) else None


def _date(value: Any, _found: Property) -> str | None:
    return date.fromisoformat(value).isoformat() if isinstance(value, str) else None


def _datetime(value: Any, found: Property) -> str | None:
    """The instant in UTC. A timestamp with no offset is UTC's, as the service reads one
    (filter_sql._utc_text). A column without a zone drops an offset the value gives, where the
    service applies it, so there only UTC's says the same."""
    if not isinstance(value, str):
        return None
    given = datetime.fromisoformat(value)
    if given.utcoffset() and text_cast(found.data_type) != "TIMESTAMPTZ":
        return None
    utc = given if given.tzinfo is None else given.astimezone(timezone.utc)
    return utc.replace(tzinfo=None).isoformat() + "Z"


def _time(value: Any, _found: Property) -> str | None:
    if not isinstance(value, str):
        return None
    given = time.fromisoformat(value)
    return given.isoformat() if given.tzinfo is None else None


def _guid(value: Any, _found: Property) -> str | None:
    return str(UUID(value)) if isinstance(value, str) else None


_LITERALS = {
    "string": _string,
    "number": _number,
    "boolean": _boolean,
    "date": _date,
    "datetime": _datetime,
    "time": _time,
    "guid": _guid,
}
