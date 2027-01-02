# Copyright (c) 2026 Kenneth Stott
# Canary: 7c2d9a54-8b1e-4f63-a0d7-52e9c3b81f06
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1620: the statement governed for a user whose roles read a column differently row by row, and
for one with one role, is held as text. REQ-259's condition on a key read in clear
(test_read_in_clear_condition) changes no statement that does not ask it."""

# Requirements: REQ-1620, REQ-259

from __future__ import annotations

import pytest
import sqlglot

from provisa.compiler.rls import HIDDEN, PLAIN, MemberReads
from provisa.compiler.stage2 import GovernanceContext, apply_governance
from provisa.security.masking import MaskingRule, MaskType

_ROWS = [
    ("U-1", "us", 1),
    ("U-2", "us", 2),
    ("E-1", "eu", 3),
    ("XX", "eu", 4),  # the constant mask's own text, a real key read in clear
    ("P-1", "us", 5),
    ("P-2", "eu", 6),  # what the pattern mask makes of P-1
    ("A-1", "asia", 7),
]
_CONSTANT = MaskingRule(mask_type=MaskType.constant, value="XX")
_PATTERN = MaskingRule(mask_type=MaskType.regex, pattern="^P-1$", replace="P-2")
_CLEAR = (PLAIN, None, "varchar")

_US = ("region = 'us'", (1, _CONSTANT, "varchar"))
_US_PATTERN = ("region = 'us'", (1, _PATTERN, "varchar"))
_EU = ("region = 'eu'", _CLEAR)
_ASIA = ("region = 'asia'", (HIDDEN, None, "varchar"))
_NO_REGION = ("region = NULL", _CLEAR)  # a filter that is unknown, never true


def _gov(*members) -> GovernanceContext:
    reads = MemberReads(
        flags=tuple(flag for flag, _ in members),
        columns={
            "code": tuple(treatment for _, treatment in members),
            "region": tuple(_CLEAR for _ in members),
            "n": tuple(_CLEAR for _ in members),
        },
    )
    return GovernanceContext(
        rls_rules={1: " OR ".join(f"({flag})" for flag, _ in members)},
        visible_columns={1: None},
        table_map={"t": 1, "public.t": 1},
        all_columns={1: [("code", "varchar"), ("region", "varchar"), ("n", "integer")]},
        member_reads={1: reads},
    )


_SHAPES = [
    "SELECT code, n FROM t",
    "SELECT * FROM t AS a WHERE a.code IN ('E-1', 'XX') LIMIT 2",
    "SELECT a.n FROM t AS a JOIN t AS b ON a.n = b.n WHERE a.code = 'E-1'",
    "WITH w AS (SELECT code FROM t) SELECT count(*) FROM w",
    "SELECT row_to_json(a) FROM t AS a",
]


@pytest.mark.parametrize("sql", _SHAPES)
@pytest.mark.parametrize("held", ["several roles", "one role"])
def test_a_statement_not_asking_what_is_read_in_clear(sql, held, snapshot):
    gov = _gov(_US, _EU)
    if held == "one role":
        gov.member_reads = {}
        gov.masking_rules = {(1, "code"): (_CONSTANT, "varchar")}
    assert apply_governance(sqlglot.parse_one(sql, read="postgres"), gov) == snapshot
