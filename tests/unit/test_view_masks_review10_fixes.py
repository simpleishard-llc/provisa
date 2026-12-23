# Copyright (c) 2026 Kenneth Stott
# Canary: 5d2e8a71-3c94-4f06-b1e7-90a4c6d2f817
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2131: every argument of each node type the lineage trace reads is read, by name, or
refused; one sqlglot adds later is refused."""

# Requirements: REQ-2131

from __future__ import annotations

import pytest
from sqlglot import exp

from provisa.mv.transform_view_rules import _READ, untraced_form

pytestmark = pytest.mark.unit

_ARGUMENTS = [(cls, name) for cls in _READ for name in sorted(cls.arg_types)]


@pytest.mark.parametrize(
    "cls, name", _ARGUMENTS, ids=[f"{cls.__name__}.{name}" for cls, name in _ARGUMENTS]
)
def test_an_argument_is_read_or_refused(cls, name):
    refused = untraced_form(cls(**{name: exp.Literal.number(1)})) is not None
    assert refused == (name not in _READ[cls]) or (cls, name) in _BY_VALUE


#: Arguments read by some of their values alone: a Literal is none of them.
_BY_VALUE = {(exp.Join, "method"), (exp.Join, "side"), (exp.Join, "kind")}


@pytest.mark.parametrize("cls", list(_READ), ids=lambda cls: cls.__name__)
def test_an_argument_sqlglot_adds_later_is_refused(cls):
    assert untraced_form(cls(added_later=exp.Literal.number(1))) is not None


@pytest.mark.parametrize("cls", list(_READ), ids=lambda cls: cls.__name__)
def test_what_is_read_is_an_argument_of_the_node(cls):
    assert _READ[cls] <= set(cls.arg_types)


@pytest.mark.parametrize("value", ["SEMI", "ANTI", "STRAIGHT"])
def test_a_join_of_another_kind_is_refused(value):
    assert untraced_form(exp.Join(this=exp.to_table("t"), kind=value)) is not None


@pytest.mark.parametrize("arg, value", [("side", "LEFT"), ("kind", "CROSS"), ("method", "NATURAL")])
def test_a_join_of_a_known_kind_is_read(arg, value):
    assert untraced_form(exp.Join(this=exp.to_table("t"), **{arg: value})) is None
