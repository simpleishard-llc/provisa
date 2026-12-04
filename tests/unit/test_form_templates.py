# Copyright (c) 2026 Kenneth Stott
# Canary: c5cbe32b-bbea-4644-9962-4f71be914202
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A form's holes filled with nodes (REQ-913): a hole in a unit's place is filled too."""

# Requirements: REQ-913

from __future__ import annotations

import pytest
import sqlglot.expressions as exp

from provisa.transpiler.form_templates import fill


@pytest.mark.parametrize("dialect", ["trino", "postgres"])
def test_a_hole_in_a_units_place_takes_its_value(dialect):
    tree = fill("date_trunc(__unit, __v)", dialect=dialect, unit=exp.Literal.string("day"), v="c")
    sql = tree.sql(dialect=dialect)
    assert "__" not in sql
    assert "'day'" in sql.lower()


def test_a_hole_in_a_units_place_given_no_value_is_raised():
    with pytest.raises(KeyError):
        fill("date_trunc(__unit, __v)", dialect="trino", v="c")
