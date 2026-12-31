# Copyright (c) 2026 Kenneth Stott
# Canary: e9dc23b5-8d04-4204-89f5-05ac9d15547c
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The mask list a materialized view's column starts with: its sources', as one list of its own.

A view declared materialized is judged by its own rules (REQ-1922). When it is created, each column
starts with the masks of the source columns it comes from. Every reader the copy is read by is
masked where its sources mask it: by the one mask where one applies, completely where two differ,
where the column computes with what is masked, or where the mask does not fit its type. A mask the
view's registration states for a reader is its owner's choice, and stands (:func:`stated_over`). A
column rule reaching a source (REQ-2278) is written out as entries, since it does not reach the
view: only the view's own list is read."""

# Requirements: REQ-1922, REQ-2059, REQ-2278

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from provisa.security.masking import (
    MaskingValidationError,
    MaskType,
    _own_and_floor,
    full_mask,
    masks_report,
    rule_of,
    validate_masking_rule,
)


@dataclass(frozen=True)
class SourceMasks:
    """A source column's mask list, with the entries column rules add to it
    (``column_rules.floor_entries``), and the column's type."""

    masks: tuple[dict, ...]
    data_type: str


#: One reading: None is unmasked, :data:`_FULL` completely masked, else a mask entry's ``mask``.
_FULL = "full"
_Reading = Any
#: A first-match list every reader finds an entry of: its last has no ``to``.
_Read = list[tuple[list[str] | None, _Reading]]


def _fitting(mask: dict | None, data_type: str) -> _Reading:
    """``mask`` as a column of ``data_type`` is read through it, completely masked where it does
    not fit. A fake is its own column's declaration, which the view's does not have."""
    if mask is None:
        return None
    rule = rule_of(mask)
    if rule.mask_type == MaskType.fake:
        return _FULL
    try:
        validate_masking_rule(rule, "", data_type, True)
    except MaskingValidationError:
        return _FULL
    return {k: v for k, v in mask.items() if v is not None or k == "value"}


def _joined(
    one: list[str] | None, other: list[str] | None, chain_of: Callable[[str], list[str]]
) -> list[str] | None:
    """The grant held by whoever holds both: each pair of entries as one composite (REQ-2058),
    less a role another of its roles descends from."""
    from provisa.security.inheritance import COMPOSITE, grant_parts

    if one is None or other is None:
        return other if one is None else one
    out: list[str] = []
    for a in one:
        for b in other:
            parts = grant_parts(a) | grant_parts(b)
            kept = [p for p in parts if not any(p in chain_of(q) for q in parts if q != p)]
            entry = COMPOSITE.join(sorted(kept))
            if entry not in out:
                out.append(entry)
    return out


def _both(
    one: _Read,
    other: _Read,
    chosen: Callable[[_Reading, _Reading], _Reading],
    chain_of: Callable[[str], list[str]],
) -> _Read:
    """The list by which each reader reads ``chosen`` of what the two give it. The pairs are taken
    in the order of the first list, then the second, so a reader's first pair is that of its first
    entry of each."""
    return [(_joined(to_a, to_b, chain_of), chosen(a, b)) for to_a, a in one for to_b, b in other]


def _read_of(source: SourceMasks, chain_of: Callable[[str], list[str]]) -> _Read:
    """``source``'s list as its readers read it (``masking.resolve``)."""
    own, floor = _own_and_floor(list(source.masks))
    own_read: _Read = [(e.get("to"), _fitting(e.get("mask"), source.data_type)) for e in own]
    if not own_read or own_read[-1][0] is not None:
        # A reader no entry matches: unmasked by an empty list, completely masked by any other.
        own_read.append((None, _FULL if own_read else None))
    if not floor:
        return own_read
    floor_read: _Read = [
        (
            e.get("to"),
            _FULL if e.get("mask") is None else _fitting(e.get("mask"), source.data_type),
        )
        for e in floor
    ]
    floor_read.append((None, None))
    return _both(own_read, floor_read, lambda a, b: b if a is None else a, chain_of)


def _stricter(one: _Reading, other: _Reading) -> _Reading:
    if one is None or other is None:
        return other if one is None else one
    return one if one == other else _FULL


def copied_masks(
    sources: Iterable[SourceMasks],
    data_type: str,
    *,
    carried: bool,
    chain_of: Callable[[str], list[str]],
) -> list[dict]:
    """The mask list a view's column of ``data_type`` starts with, made from ``sources``.
    ``carried``: it holds their values as they are; one computed from them is read completely
    masked by whoever any of them is masked for."""
    read: _Read = [(None, None)]
    for source in sources:
        read = _both(read, _read_of(source, chain_of), _stricter, chain_of)
        read = _pruned(read, chain_of)
    return _written(read, data_type, carried, chain_of)


def stated_over(
    stated: SourceMasks, copied: Sequence[dict], *, chain_of: Callable[[str], list[str]]
) -> list[dict]:
    """The mask list of a view's column whose registration states masks of its own: a reader those
    mask is masked as they say, its owner's choice; any other as the sources' ``copied`` list
    does."""
    of_sources = _read_of(SourceMasks(tuple(copied), stated.data_type), chain_of)
    read = _both(
        _read_of(stated, chain_of),
        of_sources,
        lambda own, copy: copy if own is None else own,
        chain_of,
    )
    return _written(_pruned(read, chain_of), stated.data_type, True, chain_of)


def _written(
    read: _Read, data_type: str, carried: bool, chain_of: Callable[[str], list[str]]
) -> list[dict]:
    """``read`` as the mask list of a column of ``data_type``."""
    if all(reading is None for _to, reading in read):
        return []
    fitted: _Read = []
    for to, reading in read:
        if reading is not None and reading != _FULL:
            reading = _fitting(reading, data_type) if carried else _FULL
        fitted.append((to, reading))
    fitted = _pruned(fitted, chain_of)
    if len(fitted) > 1 and fitted[-1] == (None, _FULL):
        fitted.pop()  # what a list with entries reads as for everyone it does not name
    full = {"type": MaskType.constant.value, "value": full_mask(data_type)}
    return [{"to": to, "mask": full if r == _FULL else r} for to, r in fitted]


def _pruned(read: _Read, chain_of: Callable[[str], list[str]]) -> _Read:
    """``read`` without the entries that change no reading: those no reader reaches, and those
    right before the last that read as it does."""
    entries = [{"to": to, "mask": None} for to, _reading in read]
    dead = {u["entry"] for u in masks_report(entries, chain_of)["unreachable"]}
    kept = [entry for i, entry in enumerate(read) if i not in dead]
    while len(kept) > 1 and kept[-2][1] == kept[-1][1]:
        del kept[-2]
    return kept


def hidden_roles_removed(
    visible_to: Sequence[str],
    hidden: frozenset[str],
    chains: dict[str, list[str]],
) -> list[str]:
    """``visible_to`` as a grant no role of ``hidden`` holds: an entry such a role holds is
    replaced by the roles that hold it and are not hidden, each once, the highest of them; a
    composite one is taken out. ``chains``: each role with its ancestors."""
    from provisa.security.inheritance import grant_parts, holds_entry

    out: list[str] = []
    for entry in visible_to:
        if not any(holds_entry(entry, chains[role]) for role in hidden if role in chains):
            kept = [entry]
        elif len(grant_parts(entry)) > 1:
            kept = []
        else:
            # A role a hidden one descends from cannot be named: the hidden one would hold it.
            free = [
                role
                for role, chain in chains.items()
                if entry in chain and not any(role in chains[h] for h in hidden if h in chains)
            ]
            kept = [r for r in free if not any(o != r and o in chains[r] for o in free)]
        out += [k for k in kept if k not in out]
    return out
