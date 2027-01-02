# Copyright (c) 2026 Kenneth Stott
# Canary: 2354c5e4-1e69-43ec-91bd-5aaf3ec633df
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1929: a JSON:API root resource's id, and the single-resource lookup it allows."""

# Requirements: REQ-1929

from __future__ import annotations

from collections.abc import Iterable
from functools import cached_property
from typing import TYPE_CHECKING, Any

from provisa.api.governed_model import model_in_force
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.security.masking import columns_read_as_null

if TYPE_CHECKING:
    from provisa.compiler.sql_types import TableMeta
    from provisa.vector.text_reader import TextReader


class NullReads:
    """What a role reads as NULL (REQ-742, REQ-2131), for one request: a column its own mask
    makes NULL, and one computed from such a column -- a plain view's, which has no mask of its
    own. Neither names a row to that role."""

    def __init__(self, state: Any, surface: Any, role_id: str) -> None:  # noqa: ANN401
        self._state = state
        self._surface = surface
        self._role_id = role_id

    @cached_property
    def _nulled(self) -> frozenset[tuple[int, str]]:
        # What governs a surface is the model it was built for; one no build made is governed by
        # the model in force (RoleSurface.model).
        built_for = self._surface.model
        model = model_in_force(self._state) if built_for is None else built_for
        return columns_read_as_null(model.masking_rules, self._role_id)

    @cached_property
    def _reader(self) -> "TextReader":
        from provisa.pgwire.governed_plan import role_governance  # noqa: PLC0415
        from provisa.vector.text_reader import TextReader  # noqa: PLC0415

        gov = role_governance(self._state, self._surface, self._role_id)
        return TextReader(self._state, gov)

    def any_of(self, table: "TableMeta", columns: Iterable[str]) -> bool:
        """Whether the role reads one of ``columns`` (physical) of ``table`` as NULL."""
        if not self._nulled:
            return False
        named = {(table.table_id, c) for c in columns}
        if table.source_id == DERIVED_SOURCE_ID:
            named = named.union(*(self._reader.computed_from(*c) for c in named))
        return not self._nulled.isdisjoint(named)


def key_reads_null(ctx: Any, table: "TableMeta", nulls: NullReads) -> bool:  # noqa: ANN401
    """Whether the role reads a column of the table's declared primary key as NULL (REQ-2131,
    REQ-742): that key identifies no row to it, and is served as the nullable column it is."""
    return nulls.any_of(table, ctx.pk_columns.get(table.table_id) or [])


def resource_id_columns(
    ctx: Any,  # noqa: ANN401
    table: "TableMeta",
    physical_to_gql: dict[str, str],
    nulls: NullReads,
) -> list[str]:
    """A root resource's id columns, physical, in key order: its declared primary key;
    otherwise the column an approved relationship points at; otherwise a column named id;
    otherwise none, and its id is its position in the response. No read is refused for want of
    a key. Only a type with id columns offers a single-resource lookup.

    A resource whose id columns the role reads as NULL (:class:`NullReads`), declared its key or
    not, has its position too."""
    if key_reads_null(ctx, table, nulls):
        return []
    columns = _identifying_columns(ctx, table.table_id, physical_to_gql)
    return [] if nulls.any_of(table, columns) else columns


def _identifying_columns(
    ctx: Any,  # noqa: ANN401
    table_id: int,
    physical_to_gql: dict[str, str],
) -> list[str]:
    """:func:`resource_id_columns`, whatever the role reads in them."""
    keys = ctx.pk_columns.get(table_id) or []
    if keys and all(k in physical_to_gql for k in keys):
        return list(keys)
    for join in ctx.joins.values():
        if (
            join.target.table_id == table_id
            and join.target_expr is None
            and join.target_column in physical_to_gql
        ):
            return [join.target_column]
    if "id" in physical_to_gql:
        return ["id"]
    return []


def relationship_links(
    ctx: Any,  # noqa: ANN401
    type_name: str,
    rel_gql_to_physical: dict[str, str],
    physical_to_gql: dict[str, str],
) -> list[tuple[str, str]]:
    """Each relationship a row links by itself, physical, with the column it is joined on: a
    many-to-one or one-to-one joined on a column of the row the role reads, whose value is the
    related resource's id. A to-many names its rows only when included, and a computed, junction or
    JSON-key join has no column holding the id."""
    links = []
    for gql, physical in rel_gql_to_physical.items():
        join = ctx.joins[(type_name, gql)]
        if (
            join.cardinality != "one-to-many"
            and join.source_expr is None
            and join.target_expr is None
            and join.source_constant is None
            and join.source_json_key is None
            and join.via is None
            and join.source_column in physical_to_gql
        ):
            links.append((physical, join.source_column))
    return links


def split_resource_id(text: str, count: int) -> list[str] | None:
    """The key values a resource id names, the inverse of the encoder's ``resource_id``: one
    key's text as itself; several joined by ':' with each ':' and '\\' escaped by '\\'. None
    when the text does not name ``count`` values."""
    if count == 1:
        return [text]
    parts: list[str] = []
    cur: list[str] = []
    chars = iter(text)
    for ch in chars:
        if ch == "\\":
            nxt = next(chars, None)
            if nxt not in (":", "\\"):
                return None
            cur.append(nxt)
        elif ch == ":":
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    parts.append("".join(cur))
    return parts if len(parts) == count else None
