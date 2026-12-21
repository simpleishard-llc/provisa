# Copyright (c) 2026 Kenneth Stott
# Canary: d857615d-1001-42ac-bdf3-c8921f32e6d1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.


"""An action relation's id lies in its own range: never a Class table's, a registered table's
(positive) or another synthetic id's (REQ-1679, REQ-2281)."""

from __future__ import annotations

import pytest

from provisa.api.data.action_governance import synthetic_table_id
from provisa.compiler.ontology_classes import class_table_id, is_class_table_id

# Names whose crc32 spans the whole 31-bit range, plus the one row-rule-table-names-fix-4 met.
_NAMES = ["refund", "a", "b", "f", "lookup", *(f"action_{i}" for i in range(2000))]


@pytest.mark.parametrize("name", _NAMES[:5])
def test_action_relation_id_is_never_a_class_id(name):
    tid = synthetic_table_id(name)
    assert tid < 0
    assert not is_class_table_id(tid)


def test_no_action_relation_id_is_a_class_id():
    assert [n for n in _NAMES if is_class_table_id(synthetic_table_id(n))] == []


def test_class_ids_and_action_ids_do_not_meet():
    classes = {class_table_id(t) for t in (1, 2, 7, 1 << 20, 1 << 36, (1 << 40) - 1)}
    assert all(is_class_table_id(c) for c in classes)
    assert classes.isdisjoint(synthetic_table_id(n) for n in _NAMES)


def test_one_function_decides_each_range():
    from provisa.compiler.ontology_classes import (
        ACTION_RELATION,
        CLASS_TABLE,
        REGISTERED_TABLE,
        table_id_kind,
    )

    assert table_id_kind(1) == REGISTERED_TABLE
    assert table_id_kind(class_table_id(1)) == CLASS_TABLE
    assert table_id_kind(class_table_id((1 << 40) - 1)) == CLASS_TABLE
    assert {table_id_kind(synthetic_table_id(n)) for n in _NAMES} == {ACTION_RELATION}
    assert table_id_kind(0) is None


def test_ids_outside_a_range_are_refused():
    from provisa.compiler.ontology_classes import action_table_id

    with pytest.raises(ValueError, match="Class table id range"):
        class_table_id(1 << 40)
    with pytest.raises(ValueError, match="Class table id range"):
        class_table_id(0)
    with pytest.raises(ValueError, match="action relation id range"):
        action_table_id(1 << 31)
    assert action_table_id(0) == -(1 << 40) - 1
    assert action_table_id((1 << 31) - 1) == -(1 << 40) - (1 << 31)
