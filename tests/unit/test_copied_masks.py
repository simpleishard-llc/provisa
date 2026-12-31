# Copyright (c) 2026 Kenneth Stott
# Canary: 10ba20bf-e49d-4901-bf4b-3c0f5ac7d582
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The masks and grants a materialized view's column starts with, judged by what each reader reads.

Every list is compared with the sources' own, through the one resolver a read uses, for every
combination of roles a reader may hold."""

# Requirements: REQ-1922, REQ-2059, REQ-2278

from __future__ import annotations

from itertools import combinations, product

import pytest

from provisa.core.models import MaskEntry
from provisa.security.column_rules import FLOOR
from provisa.security.copied_masks import (
    SourceMasks,
    copied_masks,
    hidden_roles_removed,
    stated_over,
)
from provisa.security.inheritance import holds_entry
from provisa.security.masking import MaskingRule, MaskType, full_mask, masks_report, resolve

pytestmark = pytest.mark.unit

#: ``junior`` descends from ``analyst``; the others stand alone.
CHAINS = {
    "analyst": ["analyst"],
    "junior": ["junior", "analyst"],
    "support": ["support"],
    "region_eu": ["region_eu"],
}
READERS = [
    [r for role in held for r in CHAINS[role]] for n in range(4) for held in combinations(CHAINS, n)
]
LAST4 = {"type": "regex", "pattern": r"^.*(.{4})$", "replace": r"***$1"}
FIRST = {"type": "regex", "pattern": r"^(.).*$", "replace": r"$1***"}
FULL = {"type": "constant", "value": "****"}
LISTS = {
    "none": [],
    "one role clear": [{"to": ["analyst"], "mask": None}],
    "one role partly": [{"to": ["support"], "mask": LAST4}, {"to": None, "mask": None}],
    "an order": [
        {"to": ["junior"], "mask": FIRST},
        {"to": ["analyst"], "mask": None},
        {"to": None, "mask": LAST4},
    ],
    "a composite": [
        {"to": ["analyst+region_eu", "support"], "mask": None},
        {"to": ["analyst"], "mask": LAST4},
    ],
    "a rule": [{"to": ["analyst"], "mask": LAST4, FLOOR: True}],
    "a rule with no mask": [{"to": ["support"], "mask": None, FLOOR: True}],
    "own and a rule": [
        {"to": ["analyst"], "mask": None},
        {"to": None, "mask": FIRST},
        {"to": ["junior"], "mask": LAST4, FLOOR: True},
    ],
}


def _copied(*lists: list[dict], data_type: str = "varchar", carried: bool = True) -> list[dict]:
    sources = [SourceMasks(tuple(masks), "varchar") for masks in lists]
    return copied_masks(sources, data_type, carried=carried, chain_of=CHAINS.__getitem__)


def _full(data_type: str = "varchar") -> MaskingRule:
    return MaskingRule(mask_type=MaskType.constant, value=full_mask(data_type))


@pytest.mark.parametrize("name", LISTS)
def test_one_source_is_read_through_the_copy_as_it_is_itself(name) -> None:
    masks = LISTS[name]
    copy = _copied(masks)
    for reader in READERS:
        assert resolve(copy, reader, "varchar") == resolve(masks, reader, "varchar"), reader


@pytest.mark.parametrize(("one", "other"), list(product(LISTS, LISTS)))
def test_two_sources_mask_whoever_either_masks(one, other) -> None:
    copy = _copied(LISTS[one], LISTS[other])
    for reader in READERS:
        a, b = (resolve(LISTS[n], reader, "varchar") for n in (one, other))
        expected = a or b if a is None or b is None else a if a == b else _full()
        assert resolve(copy, reader, "varchar") == expected, reader


@pytest.mark.parametrize(("stated", "source"), list(product(LISTS, LISTS)))
def test_a_mask_the_view_states_stands_and_its_sources_mask_whoever_it_does_not(
    stated, source
) -> None:
    copied = _copied(LISTS[source], carried=False)
    own = SourceMasks(tuple(LISTS[stated]), "varchar")
    started = stated_over(own, copied, chain_of=CHAINS.__getitem__)
    for reader in READERS:
        mine, theirs = (resolve(masks, reader, "varchar") for masks in (LISTS[stated], copied))
        assert resolve(started, reader, "varchar") == (mine or theirs), reader


@pytest.mark.parametrize("name", LISTS)
def test_a_computed_column_is_completely_masked_for_whoever_its_source_is(name) -> None:
    for data_type in ("varchar", "integer"):
        copy = _copied(LISTS[name], data_type=data_type, carried=False)
        for reader in READERS:
            masked = resolve(LISTS[name], reader, "varchar") is not None
            assert resolve(copy, reader, data_type) == (_full(data_type) if masked else None)


@pytest.mark.parametrize(("one", "other"), list(product(LISTS, LISTS)))
def test_the_copy_is_a_list_that_can_be_saved(one, other) -> None:
    """No entry no reader reaches (REQ-2059), none marked as a rule's, each a valid entry."""
    copy = _copied(LISTS[one], LISTS[other])
    assert masks_report(copy, CHAINS.__getitem__)["unreachable"] == []
    assert not any(FLOOR in entry for entry in copy)
    for entry in copy:
        MaskEntry.model_validate(entry)


def test_a_list_no_rule_reaches_is_copied_as_it_is() -> None:
    assert _copied(LISTS["an order"]) == LISTS["an order"]
    assert _copied(LISTS["one role clear"]) == LISTS["one role clear"]
    assert _copied([]) == []


def test_a_mask_that_does_not_fit_the_views_column_masks_it_completely() -> None:
    """A date truncated at the source is text in a golden record."""
    month = [{"to": None, "mask": {"type": "truncate", "precision": "month"}}]
    source = [SourceMasks(tuple(month), "date")]
    as_text = copied_masks(source, "varchar", carried=True, chain_of=CHAINS.__getitem__)
    assert as_text == [{"to": None, "mask": FULL}]
    as_date = copied_masks(source, "date", carried=True, chain_of=CHAINS.__getitem__)
    assert as_date == month


@pytest.mark.parametrize(
    ("visible_to", "hidden", "expected"),
    [
        (["analyst", "support"], set(), ["analyst", "support"]),
        (["analyst", "support"], {"support"}, ["analyst"]),
        (["analyst"], {"junior"}, []),  # analyst named would serve junior too
        (["analyst"], {"analyst"}, ["junior"]),
        (["analyst+region_eu", "support"], {"region_eu"}, ["analyst+region_eu", "support"]),
        (["support"], {"support"}, []),
    ],
)
def test_a_hidden_role_holds_no_entry_of_the_grant(visible_to, hidden, expected) -> None:
    grant = hidden_roles_removed(visible_to, frozenset(hidden), CHAINS)
    assert grant == expected
    for role in hidden:
        assert not any(holds_entry(entry, CHAINS[role]) for entry in grant)
