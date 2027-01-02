# Copyright (c) 2026 Kenneth Stott
# Canary: 646f6e47-50ec-442b-ad79-176c36b61068
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Column-level data masking expression generation (REQ-087 through REQ-091).

Generates SQL expressions that replace column values per (column, role):
  - regex: REGEXP_REPLACE for string columns
  - constant: a literal on a text column; NULL on any other (REQ-2131)
  - truncate: DATE_TRUNC for date/timestamp columns

Type validation ensures invalid combinations are rejected at config load time.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

import sqlglot.expressions as exp


from dataclasses import dataclass
from enum import Enum

# Requirements: REQ-038, REQ-040, REQ-042, REQ-263


class MaskType(str, Enum):
    regex = "regex"
    constant = "constant"
    truncate = "truncate"
    # REQ-1494: the column's declared kind of fake, computed in the engine through the faked
    # projection of its table (provisa.fakes.projection), never by substituting a reference.
    fake = "fake"
    # REQ-2281 GOVERNANCE: a column holding values drawn from several columns (an entity link
    # table's raw_value), each read through its own column's mask, chosen by the row's value of a
    # sibling column (its source_ref). Derived at schema build; never declared on a column.
    by_source = "by_source"


# REQ-2142: the governed SQL's call for a regex mask, lowered per engine by the transpiler.
UNIVERSAL_REGEX_REPLACE = "provisa_regex_replace"

# REQ-2142: a regex mask fails closed. A value its pattern does not match reads as this (a text
# column) or as NULL (any other column), never in clear. The model has no column-wide constant to
# fall back to: a constant mask is one reader's entry, as a regex mask is.
FULL_MASK_TEXT = "****"
# REQ-2059: what a save of a list holding an entry no reader reaches is refused with.
UNREACHABLE_MASK = "You have defined a mask that is not reachable: "
# REQ-2131: what a save of a constant mask other than NULL on a non-text column is refused with.
NON_TEXT_CONSTANT = "A constant mask on a non-text column reads as NULL; only NULL can be saved: "
_TEXT_TYPES = {
    "varchar",
    "char",
    "text",
    "character varying",
    "character",
    "bpchar",
    "nvarchar",
    "string",
}


def is_text_type(data_type: str) -> bool:
    """Whether a column of ``data_type`` holds text: the only type a mask may read as a string."""
    return _base_type(data_type) in _TEXT_TYPES


def full_mask(data_type: str) -> str | None:
    """The complete mask of a column of ``data_type``: what a regex mask reads a value it does not
    match as, and what a reader no entry of the column's list matches reads (REQ-2059)."""
    return FULL_MASK_TEXT if is_text_type(data_type) else None


# the engine base types that support regex masking
_STRING_TYPES = {"varchar", "char", "text", "varbinary"}

# the engine base types that support truncate masking
_TEMPORAL_TYPES = {"date", "time", "timestamp", "time with time zone", "timestamp with time zone"}


def _base_type(column_type: str) -> str:
    """Normalize parameterized types: varchar(100) → varchar."""
    return column_type.lower().split("(")[0].strip()


@dataclass(frozen=True)
class MaskingRule:  # REQ-038, REQ-040, REQ-263
    """A masking rule for a specific column and role."""

    mask_type: MaskType
    # regex fields
    pattern: str | None = None
    replace: str | None = None
    # constant fields
    value: int | float | str | None = None
    # truncate fields
    precision: str | None = None
    # fake fields (REQ-1494): the column's declared fake and whether it is stable
    fake: str | None = None
    fake_stable: bool = False
    fake_stable_version: int | None = None  # the portable definition version it is pinned to
    # what the fake computes from where it is measured (provisa.fakes.measured), bound at model build
    fake_measured: Any = None
    # by_source fields (REQ-2281): the sibling column naming where a row's value came from, and
    # the rule each such source's values are read through; a row from no listed source is as is.
    source_column: str | None = None
    by_source: tuple[tuple[str, "MaskingRule"], ...] = ()
    # REQ-2281 (amended 2026-12-23): a by_source mask the other way round -- the sources whose
    # values are read (each through ``within``, the reader's own mask of the column, if any); a row
    # of any other, or naming none, reads as NULL.
    only_from: tuple[str, ...] | None = None
    within: "MaskingRule | None" = None


def withholds(rule: MaskingRule) -> bool:
    """Whether ``rule`` reads a value as it is or as NULL, by its row's source
    (``only_from``): a condition over what it reads tells nothing of a value it does not."""
    return rule.only_from is not None and rule.within is None


def bars_conditions(rule: MaskingRule) -> bool:
    """Whether a condition on a column ``rule`` masks is refused (V005), for it would read the
    real value under the mask. A faked column's conditions read its fake (REQ-1494), and a value
    withheld by its row's source is read as it is or as NULL (:func:`withholds`)."""
    return rule.mask_type != MaskType.fake and not withholds(rule)


class MaskingValidationError(Exception):
    """Raised when masking config is invalid for the column type."""


class MaskConstantNotText(MaskingValidationError):
    """A constant mask with a value other than NULL on a non-text column, which is not saved: it
    can only read as NULL (REQ-2131)."""

    def __init__(self, column: str, data_type: str) -> None:
        self.column, self.data_type = column, data_type
        super().__init__(f"{NON_TEXT_CONSTANT}{column} ({data_type})")


def refuse_non_text_constant(column: str, masks: Iterable[dict], data_type: str) -> None:
    """Raise :class:`MaskConstantNotText` when an entry of ``column``'s mask list is a constant
    other than NULL and the column, of ``data_type``, is not text (REQ-2131)."""
    if is_text_type(data_type):
        return
    for entry in masks:
        mask = entry.get("mask")
        if mask is not None and mask["type"] == MaskType.constant.value:
            if mask.get("value") is not None:
                raise MaskConstantNotText(column, data_type)


def validate_masking_rule(  # REQ-038, REQ-040, REQ-042
    rule: MaskingRule,
    column_name: str,
    data_type: str,
) -> None:
    """Validate a masking rule against the column's data type. Whether the column is NOT NULL is
    no part of it: a masked column is nullable to the readers it masks, so NULL is a constant
    mask of any column (REQ-742, REQ-091, REQ-2131).

    Raises MaskingValidationError on invalid combinations.
    """
    base = _base_type(data_type)

    if rule.mask_type == MaskType.regex:
        if base not in _STRING_TYPES:
            raise MaskingValidationError(
                f"Column {column_name!r} has type {data_type!r}: "
                f"regex masking is only supported on string types "
                f"({', '.join(sorted(_STRING_TYPES))})"
            )
        if not rule.pattern or rule.replace is None:
            raise MaskingValidationError(
                f"Column {column_name!r}: regex masking requires 'pattern' and 'replace'"
            )

    elif rule.mask_type == MaskType.truncate:
        if base not in _TEMPORAL_TYPES:
            raise MaskingValidationError(
                f"Column {column_name!r} has type {data_type!r}: "
                f"truncate masking is only supported on date/timestamp types "
                f"({', '.join(sorted(_TEMPORAL_TYPES))})"
            )
        if not rule.precision:
            raise MaskingValidationError(
                f"Column {column_name!r}: truncate masking requires 'precision'"
            )

    elif rule.mask_type == MaskType.fake:
        if not rule.fake:
            raise MaskingValidationError(
                f"Column {column_name!r} is masked with a fake but declares no kind of fake"
            )

    elif rule.mask_type == MaskType.constant:
        if rule.value is not None and not is_text_type(data_type):
            raise MaskConstantNotText(column_name, data_type)  # REQ-2131


def _resolve_constant(value: int | float | str | None, data_type: str) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """Resolve a constant mask value to a literal of the column's type.

    REQ-2131 (amended 77da388aa6): a masked value keeps its column's type. A text column reads its
    constant as text; any other column (numeric, boolean, date and time, binary) reads it as NULL.
    """
    if value is None or not is_text_type(data_type):
        return null_of(data_type)
    return exp.Literal.string(str(value))


def null_of(data_type: str) -> exp.Cast:  # pyright: ignore[reportPrivateImportUsage]
    """NULL of a column of ``data_type`` (an engine type, as the model records it): a filter, join
    or order on a column masked as NULL compares as the column's own type and matches no row,
    where a bare NULL is typed by the engine (as text on PostgreSQL). The transpiler writes the
    type in each engine's own name."""
    return exp.Cast(this=exp.Null(), to=exp.DataType.build(data_type, dialect="trino", udt=True))


def mask_expression(  # REQ-040, REQ-263, REQ-913
    rule: MaskingRule,
    column: exp.Expr,  # pyright: ignore[reportPrivateImportUsage]
    data_type: str,
) -> exp.Expr:  # pyright: ignore[reportPrivateImportUsage]
    """The expression that reads ``column`` -- a column reference, e.g. ``"t0"."email"`` --
    through ``rule``, built on the AST (REQ-913): ``column`` is copied in, never rendered as text
    and parsed back. ``data_type`` is the engine data type of the column."""
    if rule.mask_type == MaskType.regex:
        assert rule.pattern is not None
        assert rule.replace is not None
        full = full_mask(data_type)
        otherwise = exp.Null() if full is None else exp.Literal.string(full)
        # REQ-2142: the pattern and replacement are universal; the transpiler lowers this call to
        # the engine's own REGEXP_REPLACE, every match replaced, in its regex flavour -- and a
        # value the pattern does not match to ``otherwise`` (fail closed).
        return exp.func(
            UNIVERSAL_REGEX_REPLACE,
            column.copy(),
            exp.Literal.string(rule.pattern),
            exp.Literal.string(rule.replace),
            otherwise,
            dialect="postgres",
        )

    if rule.mask_type == MaskType.constant:
        return _resolve_constant(rule.value, data_type)

    if rule.mask_type == MaskType.truncate:
        return exp.func(
            "DATE_TRUNC", exp.Literal.string(str(rule.precision)), column.copy(), dialect="postgres"
        )

    if rule.mask_type == MaskType.fake:
        raise MaskingValidationError(
            "a fake is read through its table's faked projection, not substituted per reference"
        )

    if rule.mask_type == MaskType.by_source:
        # REQ-2281: the row's source, read beside ``column`` in the same relation.
        assert rule.source_column is not None
        source = exp.column(rule.source_column, table=column.args.get("table"), quoted=True)
        if rule.only_from is not None:
            if not rule.only_from:
                return null_of(data_type)
            read = column.copy()
            return exp.Case(
                ifs=[
                    exp.If(
                        this=exp.In(
                            this=source,
                            expressions=[exp.Literal.string(ref) for ref in rule.only_from],
                        ),
                        true=read
                        if rule.within is None
                        else mask_expression(rule.within, column, data_type),
                    )
                ],
                default=null_of(data_type),
            )
        assert rule.by_source
        return exp.Case(
            ifs=[
                exp.If(
                    this=exp.EQ(this=source.copy(), expression=exp.Literal.string(ref)),
                    true=mask_expression(inner, column, data_type),
                )
                for ref, inner in rule.by_source
            ],
            default=column.copy(),
        )

    raise MaskingValidationError(f"Unknown mask type: {rule.mask_type!r}")


def is_mask(value: exp.Expr) -> bool:  # pyright: ignore[reportPrivateImportUsage]
    """Whether ``value`` is a mask :func:`mask_expression` builds: a constant or complete mask, or
    a regex or truncate mask of one column (the only column it reads). A mask keeps its column's
    declared type (REQ-2131)."""
    if isinstance(value, (exp.Null, exp.Literal)):
        return True
    if isinstance(value, exp.Cast) and isinstance(value.this, exp.Null):
        return True
    if isinstance(value, exp.Anonymous) and value.name.lower() == UNIVERSAL_REGEX_REPLACE:
        read = value.expressions[0] if value.expressions else None
    elif isinstance(value, (exp.TimestampTrunc, exp.DateTrunc)):
        read = value.this
    else:
        return False
    if not isinstance(read, exp.Column) or isinstance(read.this, exp.Star):
        return False
    return all(c is read for c in value.find_all(exp.Column))


def build_mask_expression(  # REQ-040, REQ-263
    rule: MaskingRule,
    column_ref: str,
    data_type: str,
) -> str:
    """:func:`mask_expression` as text, for a reader holding the column reference as text (the
    governance path builds on the AST and does not call this)."""
    import sqlglot

    column = sqlglot.parse_one(column_ref, read="postgres")
    return mask_expression(rule, column, data_type).sql(dialect="postgres")


def _resolve_constant_value(value: int | float | str | None, data_type: str) -> str | None:
    """Python equivalent of _resolve_constant: the masked value itself, not a SQL literal."""
    if value is None or not is_text_type(data_type):
        return None
    return str(value)


def _truncate_temporal(value, precision: str):
    """Python equivalent of DATE_TRUNC for change-event rows (datetime/date or ISO string)."""
    import datetime as _dt

    if isinstance(value, str):
        parsed = _dt.datetime.fromisoformat(value)  # raises ValueError on a non-ISO string
    elif isinstance(value, _dt.datetime):
        parsed = value
    elif isinstance(value, _dt.date):
        parsed = _dt.datetime(value.year, value.month, value.day)
    else:
        raise MaskingValidationError(
            f"truncate mask cannot be applied to value of type {type(value).__name__}"
        )

    p = precision.lower()
    if p == "year":
        return parsed.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    if p == "quarter":
        q_month = 3 * ((parsed.month - 1) // 3) + 1
        return parsed.replace(month=q_month, day=1, hour=0, minute=0, second=0, microsecond=0)
    if p == "month":
        return parsed.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if p == "week":  # DATE_TRUNC week → Monday
        monday = parsed - _dt.timedelta(days=parsed.weekday())
        return monday.replace(hour=0, minute=0, second=0, microsecond=0)
    if p == "day":
        return parsed.replace(hour=0, minute=0, second=0, microsecond=0)
    if p == "hour":
        return parsed.replace(minute=0, second=0, microsecond=0)
    if p == "minute":
        return parsed.replace(second=0, microsecond=0)
    if p == "second":
        return parsed.replace(microsecond=0)
    raise MaskingValidationError(f"Unknown truncate precision: {precision!r}")


def apply_mask_to_value(rule: MaskingRule, value, data_type: str):  # REQ-040, REQ-263, REQ-336
    """Apply a masking rule to a Python value (REQ-336).

    Mirrors build_mask_expression in Python for change-event subscription rows, which
    never pass through a SQL projection. Subscriptions thus enforce the same column
    masking as local-table queries.
    """
    if rule.mask_type == MaskType.constant:
        return _resolve_constant_value(rule.value, data_type)
    if value is None:
        return None
    if rule.mask_type == MaskType.regex:
        assert rule.pattern is not None
        assert rule.replace is not None
        import re

        from provisa.security.universal_regex import lower

        pattern, replace = lower(rule.pattern, rule.replace, "python")
        if re.search(pattern, str(value)) is None:
            return full_mask(data_type)  # REQ-2142: fail closed
        return re.sub(pattern, replace, str(value))
    if rule.mask_type == MaskType.truncate:
        assert rule.precision is not None
        return _truncate_temporal(value, rule.precision)
    if rule.mask_type == MaskType.fake:
        # REQ-1494: every fake a reader receives is computed by the engine serving the read.
        raise MaskingValidationError(
            "a faked column is computed by the engine; a row outside a read cannot show its fake"
        )
    if rule.mask_type == MaskType.by_source:
        # REQ-2281: which source's mask applies is the row's, which a lone value does not carry.
        raise MaskingValidationError(
            "a value masked by its source is masked in the read that carries its source"
        )
    raise MaskingValidationError(f"Unknown mask type: {rule.mask_type!r}")


# --------------------------------------------------------------------------- #
# REQ-2059: a column's ordered mask list
# --------------------------------------------------------------------------- #


def holds_mask_entry(to: list[str] | None, chain: list[str]) -> bool:
    """Whether a reader whose roles (each with its ancestors, and the derived roles it acts with)
    are ``chain`` holds a mask entry granted ``to``: any of its grant entries (composites
    included, REQ-2058), or every reader for the list's last entry with no ``to`` (REQ-2153)."""
    from provisa.security.inheritance import holds_entry

    return to is None or any(holds_entry(e, chain) for e in to)


def entry_for(masks: list[dict], chain: list[str]) -> int | None:
    """The index of the first entry of ``masks`` the reader holds, or None when it holds none."""
    # An entry with no "to" is the one for every other reader (REQ-2153).
    return next((i for i, e in enumerate(masks) if holds_mask_entry(e.get("to"), chain)), None)


def rule_of(mask: dict) -> MaskingRule:
    """The masking rule of a mask entry's ``mask`` ({type, pattern, replace, value, precision};
    a fake's {type, fake, fake_stable, fake_stable_version}, REQ-1494)."""
    return MaskingRule(
        mask_type=MaskType(mask["type"]),
        pattern=mask.get("pattern"),
        replace=mask.get("replace"),
        value=mask.get("value"),
        precision=mask.get("precision"),
        fake=mask.get("fake"),
        fake_stable=bool(mask.get("fake_stable")),
        fake_stable_version=mask.get("fake_stable_version"),
    )


def synthetic_masks(  # REQ-2180, REQ-1494
    masks: list[dict], roles: list[str], data_type: str, fake: dict | None
) -> list[dict]:
    """A column's mask list with a role-wide fake mask for ``roles`` -- the roles of a synthetic
    offer of a product the column's table is a dataset of -- ahead of its own entries: those roles
    read the column through its declared fake (``fake``: {fake, fake_stable,
    fake_stable_version}), or completely masked where it declares none, never its real value.
    Every other reader reads it through the column's own list, unmasked where it has none."""
    mask = (
        {"type": MaskType.fake.value, **fake}
        if fake is not None
        else {"type": MaskType.constant.value, "value": full_mask(data_type)}
    )
    return [{"to": list(roles), "mask": mask}, *(masks or [{"to": None, "mask": None}])]


def _own_and_floor(masks: list[dict]) -> tuple[list[dict], list[dict]]:
    """A mask list split into the column's own entries and the floor entries column rules added
    (REQ-2278, :data:`provisa.security.column_rules.FLOOR`)."""
    from provisa.security.column_rules import FLOOR

    own = [e for e in masks if not e.get(FLOOR)]
    return own, [e for e in masks if e.get(FLOOR)]


def _floor_rule(floor: list[dict], chain: list[str], data_type: str) -> MaskingRule | None:
    """The floor a column rule sets for the reader (REQ-2278): the first floor entry it holds, its
    mask, or completely masked when the rule names no mask. None: no rule masks it."""
    i = entry_for(floor, chain)
    if i is None:
        return None
    mask = floor[i].get("mask")
    if mask is None:
        return MaskingRule(mask_type=MaskType.constant, value=full_mask(data_type))
    rule = rule_of(mask)
    try:
        validate_masking_rule(rule, "", data_type)
    except MaskingValidationError:
        # REQ-2278 with REQ-2142 (a mask fails closed): a rule keyed on a tag reaches columns of
        # any type, and a mask that does not fit this one's (a regex on a number) reads it
        # completely masked, never in clear.
        return MaskingRule(mask_type=MaskType.constant, value=full_mask(data_type))
    return rule


def resolve(masks: list[dict], chain: list[str], data_type: str) -> MaskingRule | None:
    """The rule the reader reads a column of ``data_type`` through: the first entry it holds
    decides, and an entry with no mask leaves it unmasked. Once a column has any mask, a reader
    holding no entry reads it completely masked: only an entry gives unmasked (REQ-2059).

    REQ-2278: the column's own entries decide first; a reader they leave unmasked reads the column
    through the floor a column rule sets for it, if any -- the stricter result holds."""
    if not masks:
        return None
    own, floor = _own_and_floor(masks)
    if own:
        i = entry_for(own, chain)
        if i is None:
            return MaskingRule(mask_type=MaskType.constant, value=full_mask(data_type))
        if own[i].get("mask") is not None:
            return rule_of(own[i]["mask"])
    return _floor_rule(floor, chain, data_type)


def masked_for(masks: list[dict], chain: list[str]) -> bool:
    """Whether a reader reads a column with this list through any mask at all (REQ-2059), a column
    rule's floor included (REQ-2278)."""
    if not masks:
        return False
    own, floor = _own_and_floor(masks)
    if own:
        i = entry_for(own, chain)
        if i is None or own[i].get("mask") is not None:
            return True
    return entry_for(floor, chain) is not None


def columns_masked_for(
    masking_rules: Mapping[tuple[int, str], Mapping[str, tuple[MaskingRule, str]]], reader_id: str
) -> frozenset[tuple[int, str]]:
    """(table id, column) of each column ``reader_id`` reads under a mask, of
    ``state.masking_rules``: what every catalog reports nullable to that reader, whatever the
    column declares (REQ-2131). A fake is the column's own declaration, never a mask (REQ-1942)."""
    return frozenset(
        (table_id, column)
        for (table_id, reader), columns in masking_rules.items()
        if reader == reader_id
        for column, (rule, _data_type) in columns.items()
        if rule.mask_type != MaskType.fake
    )


def reads_null(rule: MaskingRule, data_type: str) -> bool:
    """Whether ``rule`` reads every value of a column of ``data_type`` as NULL (REQ-2131)."""
    return rule.mask_type == MaskType.constant and (
        rule.value is None or not is_text_type(data_type)
    )


def columns_read_as_null(
    masking_rules: Mapping[tuple[int, str], Mapping[str, tuple[MaskingRule, str]]],
    reader_id: str,
) -> frozenset[tuple[int, str]]:
    """Each column, (table id, name), that ``reader_id`` reads as NULL in every row, of
    ``state.masking_rules``: none of them names a row to that reader."""
    return frozenset(
        (table_id, column)
        for (table_id, reader), masks in masking_rules.items()
        if reader == reader_id
        for column, (rule, data_type) in masks.items()
        if reads_null(rule, data_type)
    )


def reader_masks(
    masked_columns: list[tuple[int, str, list[dict], str]], reader_id: str, chain: list[str]
) -> dict[tuple[int, str], dict[str, tuple[MaskingRule, str]]]:
    """The masks of one reader (a role or a meta-role, its chain ``chain``) over
    ``masked_columns`` -- (table id, column, mask list, data type) -- keyed as
    ``state.masking_rules`` is: {(table id, reader): {column: (rule, data type)}}."""
    out: dict[tuple[int, str], dict[str, tuple[MaskingRule, str]]] = {}
    for table_id, column, masks, data_type in masked_columns:
        rule = resolve(masks, chain, data_type)
        if rule is not None:
            out.setdefault((table_id, reader_id), {})[column] = (rule, data_type)
    return out


def masks_report(masks: list[dict], chain_of: Any, roles: list[str] | None = None) -> dict:
    """What the editor shows about a mask list (REQ-2059), from ``chain_of(role id)`` -- a role's
    chain (itself and its ancestors; a derived role's, its parent):

    - ``unreachable``: each entry no reader reaches, with the earlier entry that covers it
      (``covered_by``, None for an entry granted to no one). Holding is monotonic -- a reader
      holding more holds every entry it held -- so an entry's grant is reached only if the
      reader holding exactly that grant's roles reaches it;
    - ``applies``: with ``roles``, the entry a reader acting as them reads the column through
      (None: no entry, so completely masked, on a column with a list)."""
    from provisa.security.inheritance import grant_parts

    def chain(parts: Iterable[str]) -> list[str]:
        out: list[str] = []
        for p in parts:
            out += [r for r in chain_of(p) if r not in out]
        return out

    unreachable = []
    for i, entry in enumerate(masks):
        # The entry for every other reader is first held by a reader with no role of the list.
        grants = entry.get("to")
        firsts = (
            [entry_for(masks, [])]
            if grants is None
            else [entry_for(masks, chain(grant_parts(grant))) for grant in grants]
        )
        if i not in firsts:
            covers = [j for j in firsts if j is not None]
            unreachable.append({"entry": i, "covered_by": min(covers) if covers else None})
    return {
        "unreachable": unreachable,
        "applies": None if roles is None else entry_for(masks, chain(roles)),
    }


class MaskUnreachable(ValueError):
    """A mask list holding an entry no reader can reach, which is not saved (REQ-2059)."""

    def __init__(self, entries: str, column: str) -> None:
        self.entries, self.column = entries, column
        super().__init__(UNREACHABLE_MASK + entries)


def _readers_of(entry: dict) -> str:
    to = entry.get("to")
    if to is None:
        return "everyone"
    return ", ".join(to) if to else "no one"


def unreachable_entries(masks: list[dict], chain_of: Any) -> str | None:
    """The entries no reader reaches, each named by its roles; None when every entry is reached."""
    found = masks_report(masks, chain_of)["unreachable"]
    return ", ".join(f"[{_readers_of(masks[u['entry']])}]" for u in found) or None
