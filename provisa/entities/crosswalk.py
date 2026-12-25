# Copyright (c) 2026 Kenneth Stott
# Canary: df3cbf02-1c72-4214-8d60-2d80ab21c4ee
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2281 (amended 2026-12-05, CROSS-REFERENCE ADAPTER AND ALIAS BACKPORT; amended 2026-12-20,
THE MDM ADAPTER IS BACK IN SCOPE, THE WIZARD STAYS DEFERRED): the cross-reference adapter.

An MDM hub that publishes its decisions as one cross-reference table with source keys as text
(Informatica MDM's XREF: ``ROWID_SYSTEM`` + ``PKEY_SRC_OBJECT`` text, ``ROWID_OBJECT`` golden id)
is declared directly by a steward on its entity (:class:`Crosswalk`): its golden-id column, its
source-system column (and its source-table column where the hub has one), a map from each
source-system (and source-table) value to a registered table (:class:`CrosswalkMapping`), and how
each key text decodes into that table's key columns: a cast for a single column, or a separator
and the column order for a composite key.

For each mapped table Provisa generates one view (:func:`mapped_view`): the cross-reference rows
of that system, the key text decoded to the table's typed key and joined to the table (the
identity relationship), the golden id beside it as the authoritative key. Each row of that view is
one row locator observation (:func:`crosswalk_observations`) of the mapped table's row, in the
adapter's own space (:meth:`Crosswalk.space`): rows of every mapped table sharing a golden id are
one entity and merge at the crosswalk rung (rung 1, ``build.RUNG_LOCATOR``), and the per-source
link tables record that rung with the adapter's space. A locator is never itself a link.

REFUSED BY NAME. A cross-reference row is never dropped silently: a row with no golden id, one
whose source system (and source table) no mapping names, one whose key text does not decode into
its table's key (a piece missing, empty or extra, or not a number for an integer key column) and
one whose decoded key holds no row of its table is one observation of role :data:`REFUSED_ROLE`
in the cross-reference table's domain (:func:`refused_observations`), which resolution never
reads and Context Health lists (``runner.read_crosswalk_refusals``)."""

# Requirements: REQ-2281

from __future__ import annotations

from collections.abc import Sequence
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
    eq,
    func,
    is_not_null,
    is_null,
    join,
    lit,
    not_,
    null_of,
    num,
    or_all,
    paren,
    query,
    row_key_expr,
    table_as,
)

__all__ = [
    "DECODINGS",
    "REFUSALS",
    "REFUSED_ROLE",
    "Crosswalk",
    "CrosswalkMapping",
    "crosswalk_observations",
    "mapped_view",
    "refused_observations",
    "rows_of_key",
]

#: The observation role of a cross-reference row the adapter refuses: never a node, a link or a
#: value; Context Health lists it by name.
REFUSED_ROLE = "crosswalk_refused"

#: Why a cross-reference row is refused (the refusal's ``key_space``).
NO_GOLDEN_ID = "no_golden_id"
UNMAPPED_SYSTEM = "unmapped_system"
UNDECODABLE_KEY = "undecodable_key"
NO_SOURCE_ROW = "no_source_row"
REFUSALS: tuple[str, ...] = (NO_GOLDEN_ID, UNMAPPED_SYSTEM, UNDECODABLE_KEY, NO_SOURCE_ROW)

#: How a key column's piece of key text decodes: as an integer (digits, an optional leading minus,
#: at most 18 digits so it fits a BIGINT) or as text (any piece that is not empty).
DECODINGS: tuple[str, ...] = ("integer", "text")

#: The most digits an integer key piece may hold and still decode: every value of that many digits
#: fits a BIGINT.
MAX_DIGITS = 18


@dataclass(frozen=True)
class CrosswalkMapping:
    """One source-system (and source-table) value of a cross-reference table mapped to a
    registered table: its domain, registered name and the node the serving engine reads it by, and
    its key columns in the order their pieces appear in the key text, each with its decoding
    (:data:`DECODINGS`). ``separator`` splits a composite key's text; None: the text is the one key
    column's value, cast."""

    system: str
    source_table: str | None
    domain_id: str
    table_name: str
    table_ref: exp.Table
    columns: tuple[tuple[str, str], ...]
    separator: str | None = None


@dataclass(frozen=True)
class Crosswalk:
    """A cross-reference table declared on an entity: its domain, registered name and table node,
    its golden-id, source-system, optional source-table and source-key columns, and its
    mappings."""

    domain_id: str
    table_name: str
    table_ref: exp.Table
    golden_column: str
    system_column: str
    key_column: str
    mappings: tuple[CrosswalkMapping, ...]
    source_table_column: str | None = None

    @property
    def space(self) -> str:
        """The key space its golden ids are compared in: the adapter's own, so no other row
        locator's values meet them."""
        return f"crosswalk:{self.table_name}.{self.golden_column}"

    @property
    def source_ref(self) -> str:
        return f"{self.table_name}.{self.golden_column}"


def _text(column: str, alias: str = "x") -> exp.Expr:
    return cast(col(column, alias, quoted=True), "TEXT")


def _matches(crosswalk: Crosswalk, mapping: CrosswalkMapping) -> exp.Expr:
    """A cross-reference row (``x``) of ``mapping``'s system (and source table)."""
    parts = [eq(_text(crosswalk.system_column), lit(mapping.system))]
    if crosswalk.source_table_column is not None:
        assert mapping.source_table is not None
        parts.append(eq(_text(crosswalk.source_table_column), lit(mapping.source_table)))
    return and_all(parts)


def _piece(crosswalk: Crosswalk, mapping: CrosswalkMapping, position: int) -> exp.Expr:
    """The text of the ``position``-th (from 1) key piece of a cross-reference row."""
    key = _text(crosswalk.key_column)
    if mapping.separator is None:
        return key
    return func("split_part", key, lit(mapping.separator), num(position))


def _digits(value: exp.Expr) -> exp.Expr:
    """Whether ``value`` (not empty) holds digits only."""
    return eq(func("translate", value, lit("0123456789"), lit("")), lit(""))


def _decodes(piece: exp.Expr, decoding: str) -> exp.Expr:
    """Whether a key ``piece`` decodes by ``decoding``: not empty, and for an integer an optional
    leading minus and at most :data:`MAX_DIGITS` digits."""
    held = and_all([is_not_null(piece.copy()), not_(eq(piece.copy(), lit("")))])
    if decoding == "text":
        return held
    unsigned = func("ltrim", piece.copy(), lit("-"))
    return and_all(
        [
            held,
            not_(eq(unsigned.copy(), lit(""))),
            # A minus only as the first character: the text is the digits, or minus and digits.
            paren(
                or_all(
                    [
                        eq(piece.copy(), unsigned.copy()),
                        eq(piece.copy(), concat([lit("-"), unsigned.copy()])),
                    ]
                )
            ),
            _digits(unsigned.copy()),
            exp.LTE(this=func("length", unsigned), expression=num(MAX_DIGITS)),
        ]
    )


def _decodable(crosswalk: Crosswalk, mapping: CrosswalkMapping) -> exp.Expr:
    """Whether a cross-reference row's key text decodes into ``mapping``'s key columns: each piece
    decodes by its column's decoding and, split on a separator, no piece is left over."""
    parts = [
        _decodes(_piece(crosswalk, mapping, i), decoding)
        for i, (_column, decoding) in enumerate(mapping.columns, start=1)
    ]
    if mapping.separator is not None:
        extra = _piece(crosswalk, mapping, len(mapping.columns) + 1)
        parts.append(paren(or_all([is_null(extra.copy()), eq(extra, lit(""))])))
    return and_all(parts)


def _decoded(crosswalk: Crosswalk, mapping: CrosswalkMapping, position: int) -> exp.Expr:
    """The ``position``-th key piece decoded into its column's type, NULL where the key text does
    not decode (a CASE, so the cast never runs on text that is not a number)."""
    _column, decoding = mapping.columns[position - 1]
    piece = _piece(crosswalk, mapping, position)
    typed = cast(piece, "BIGINT") if decoding == "integer" else piece
    return case([(_decodable(crosswalk, mapping), typed)], null_of(_KINDS[decoding]))


_KINDS = {"integer": "BIGINT", "text": "TEXT"}


def _decoded_name(position: int) -> str:
    return f"k{position}"


def _keyed_rows(crosswalk: Crosswalk, mapping: CrosswalkMapping) -> exp.Select:
    """The cross-reference rows of ``mapping``'s system, each with its golden id, its key text,
    whether that text decodes and its decoded key pieces (``k1``, ``k2``...)."""
    return query(
        [
            aliased(_text(crosswalk.golden_column), "golden_id"),
            aliased(_text(crosswalk.key_column), "key_text"),
            aliased(case([(_decodable(crosswalk, mapping), lit("1"))], lit("0")), "decodes"),
            *(
                aliased(_decoded(crosswalk, mapping, i), _decoded_name(i))
                for i in range(1, len(mapping.columns) + 1)
            ),
        ],
        table_as(crosswalk.table_ref, "x"),
        where=_matches(crosswalk, mapping),
    )


def rows_of_key(crosswalk: Crosswalk, mapping: CrosswalkMapping, key: Sequence[str]) -> exp.Select:
    """REQ-2450: the cross-reference rows, each its golden id and key text, whose key text decodes
    to ``key``: a row of ``mapping``'s table, its key columns' values as text in mapping order."""
    held = [eq(col("decodes", "d"), lit("1"))]
    for i, ((_column, decoding), value) in enumerate(
        zip(mapping.columns, key, strict=True), start=1
    ):
        typed = num(int(value)) if decoding == "integer" else lit(value)
        held.append(eq(col(_decoded_name(i), "d"), typed))
    decoded = exp.Subquery(
        this=_keyed_rows(crosswalk, mapping), alias=exp.TableAlias(this=exp.to_identifier("d"))
    )
    return query(
        [col("golden_id", "d"), col("key_text", "d")], decoded, where=and_all(held), distinct=True
    )


def _joined(mapping: CrosswalkMapping, alias: str = "d") -> exp.Expr:
    """A mapped table's row (``t``) holding the decoded key of a cross-reference row (``alias``):
    an integer key column compared as a number, a text one as its text."""
    parts = []
    for i, (column, decoding) in enumerate(mapping.columns, start=1):
        held = col(column, "t", quoted=True)
        left = cast(held, "BIGINT") if decoding == "integer" else cast(held, "TEXT")
        parts.append(eq(left, col(_decoded_name(i), alias)))
    return and_all(parts)


def mapped_view(entity: Entity, crosswalk: Crosswalk, mapping: CrosswalkMapping) -> exp.Select:
    """The view Provisa generates for ``mapping``'s table: each cross-reference row of its system
    whose key text decodes and holds a row of the table, with that row's key (``row_key``,
    exactly the key the table's own observations locate the row by) and the golden id, its
    authoritative key, beside it."""
    key = row_key_expr(
        entity.name,
        mapping.table_name,
        [c for c, _ in mapping.columns],
        lambda c: col(c, "t", quoted=True),
    )
    decoded = exp.Subquery(
        this=_keyed_rows(crosswalk, mapping), alias=exp.TableAlias(this=exp.to_identifier("d"))
    )
    return query(
        [aliased(key, "row_key"), aliased(col("golden_id", "d"), "golden_id")],
        decoded,
        joins=[join(table_as(mapping.table_ref, "t"), _joined(mapping))],
        where=and_all(
            [
                eq(col("decodes", "d"), lit("1")),
                is_not_null(col("golden_id", "d")),
                not_(eq(col("golden_id", "d"), lit(""))),
            ]
        ),
        distinct=True,
    )


def _observation(
    entity: Entity,
    *,
    row_key: exp.Expr,
    source_ref: str,
    source_table: str,
    source_column: exp.Expr,
    role: str,
    key_space: exp.Expr,
    raw_value: exp.Expr,
    norm_value: exp.Expr,
    canonical: exp.Expr,
) -> list[exp.Expr]:
    """An observation row's columns, in the observation table's order (``build.OBS_COLUMNS``)."""
    return [
        aliased(lit(entity.name), "entity"),
        aliased(row_key, "row_key"),
        aliased(lit(source_ref), "source_ref"),
        aliased(lit(source_table), "source_table"),
        aliased(source_column, "source_column"),
        aliased(lit(role), "role"),
        aliased(key_space, "key_space"),
        aliased(raw_value, "raw_value"),
        aliased(norm_value, "norm_value"),
        aliased(null_of("TIMESTAMP"), "seen_at"),
        aliased(canonical, "canonical"),
        aliased(null_of("DOUBLE PRECISION"), "score"),
    ]


def crosswalk_observations(
    entity: Entity, crosswalks: "list[Crosswalk]", domain_id: str
) -> list[exp.Select]:
    """Domain ``domain_id``'s row locator observations from ``crosswalks``: one per row of each
    mapped table of the domain that its mapped view (:func:`mapped_view`) names, its value the
    golden id in the adapter's space."""
    out: list[exp.Select] = []
    for crosswalk in crosswalks:
        for mapping in crosswalk.mappings:
            if mapping.domain_id != domain_id:
                continue
            view = mapped_view(entity, crosswalk, mapping)
            out.append(
                query(
                    _observation(
                        entity,
                        row_key=col("row_key", "v"),
                        source_ref=crosswalk.source_ref,
                        source_table=mapping.table_name,
                        source_column=lit(crosswalk.golden_column),
                        role=LOCATOR_ROLE,
                        key_space=lit(crosswalk.space),
                        raw_value=col("golden_id", "v"),
                        norm_value=col("golden_id", "v"),
                        canonical=null_of("TEXT"),
                    ),
                    exp.Subquery(this=view, alias=exp.TableAlias(this=exp.to_identifier("v"))),
                )
            )
    return out


def _refused_select(
    entity: Entity,
    crosswalk: Crosswalk,
    reason: exp.Expr,
    source: exp.Expr,
    *,
    joins: "list[exp.Join] | None" = None,
    where: exp.Expr,
) -> exp.Select:
    """The refusal observations of the cross-reference rows (``x``) ``where`` holds, each for
    ``reason``: its row located by its values, its key text, its system (``norm_value``), its
    source table where the hub has one (``source_column``) and its golden id (``canonical``)."""
    system = _text(crosswalk.system_column)
    table = (
        null_of("TEXT")
        if crosswalk.source_table_column is None
        else _text(crosswalk.source_table_column)
    )
    located = func(
        "md5",
        concat(
            [
                lit(f"{entity.name}|{crosswalk.table_name}|"),
                func("coalesce", system.copy(), lit("")),
                lit("|"),
                func("coalesce", table.copy(), lit("")),
                lit("|"),
                func("coalesce", _text(crosswalk.key_column), lit("")),
                lit("|"),
                func("coalesce", _text(crosswalk.golden_column), lit("")),
            ]
        ),
    )
    return query(
        _observation(
            entity,
            row_key=located,
            source_ref=f"{crosswalk.table_name}.{crosswalk.key_column}",
            source_table=crosswalk.table_name,
            source_column=table,
            role=REFUSED_ROLE,
            key_space=reason,
            raw_value=_text(crosswalk.key_column),
            norm_value=system,
            canonical=_text(crosswalk.golden_column),
        ),
        source,
        joins=joins or [],
        where=where,
    )


def refused_observations(
    entity: Entity, crosswalks: "list[Crosswalk]", domain_id: str
) -> list[exp.Select]:
    """Domain ``domain_id``'s refusals: each row of a cross-reference table of the domain that no
    mapped view takes, with why (:data:`REFUSALS`), the first reason in that order."""
    out: list[exp.Select] = []
    for crosswalk in crosswalks:
        if crosswalk.domain_id != domain_id:
            continue
        golden = _text(crosswalk.golden_column)
        no_golden = paren(or_all([is_null(golden.copy()), eq(golden.copy(), lit(""))]))
        whens: list[tuple[exp.Expr, exp.Expr]] = [(no_golden, lit(NO_GOLDEN_ID))]
        mapped = [_matches(crosswalk, m) for m in crosswalk.mappings]
        whens.append(
            (
                not_(paren(or_all(mapped))) if mapped else eq(num(1), num(1)),
                lit(UNMAPPED_SYSTEM),
            )
        )
        whens.extend(
            (
                and_all([_matches(crosswalk, m), not_(paren(_decodable(crosswalk, m)))]),
                lit(UNDECODABLE_KEY),
            )
            for m in crosswalk.mappings
        )
        reason = case(whens)
        out.append(
            _refused_select(
                entity,
                crosswalk,
                reason,
                table_as(crosswalk.table_ref, "x"),
                where=is_not_null(reason.copy()),
            )
        )
        # A decodable key of a mapped system whose table holds no row with that key.
        for m in crosswalk.mappings:
            decoded = exp.Subquery(
                this=query(
                    [
                        exp.Star(),
                        *(
                            aliased(_decoded(crosswalk, m, i), _decoded_name(i))
                            for i in range(1, len(m.columns) + 1)
                        ),
                    ],
                    table_as(crosswalk.table_ref, "x"),
                ),
                alias=exp.TableAlias(this=exp.to_identifier("x")),
            )
            held = exp.Exists(
                this=query(
                    [num(1)],
                    table_as(m.table_ref, "t"),
                    where=_joined(m, "x"),
                )
            )
            out.append(
                _refused_select(
                    entity,
                    crosswalk,
                    lit(NO_SOURCE_ROW),
                    decoded,
                    where=and_all(
                        [
                            not_(no_golden.copy()),
                            _matches(crosswalk, m),
                            _decodable(crosswalk, m),
                            not_(held),
                        ]
                    ),
                )
            )
    return out
