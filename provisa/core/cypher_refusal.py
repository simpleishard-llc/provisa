# Copyright (c) 2026 Kenneth Stott
# Canary: 7c1f0b52-93ad-4e68-b1d7-2a5e8f46c930
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a Cypher statement is refused with as it runs: openCypher's own errors, which the engine
raises where a row reaches them (REQ-345). Each is a sentence written here whole, and holds no
value of the row. One that names nothing of the statement's is told as it is where the engine raises
it; one that names a function, a kind or an operator is told by its condition
(REQ-2087, ``security.raised_sentences``)."""

# Requirements: REQ-345, REQ-2087

from __future__ import annotations

#: openCypher's ArgumentError (NumberOutOfRange) for a range's zero step.
RANGE_STEP_ZERO = "range() takes a step other than 0"

#: Deepest list-in-list nesting a comparison of lists reads; a deeper pair is refused by name.
LIST_COMPARE_DEPTH = 4
LIST_COMPARE_TOO_DEEP = f"list comparison: lists nested deeper than {LIST_COMPARE_DEPTH} levels"

#: What each conversion takes, as its refusal names it.
_CONVERSION_TAKES = {
    "tointeger": "a number, a string or a boolean",
    "tofloat": "a number or a string",
    "toboolean": "a boolean, a string or an integer",
    "tostring": "a number, a string, a boolean or a temporal value",
}


def conversion_refusal(name: str, kind: str) -> str:
    """The conversion ``name`` of a value of a ``kind`` it does not take."""
    return (
        f"TypeError (InvalidArgumentValue): {name}() takes no {kind}; it converts "
        f"{_CONVERSION_TAKES[name.lower()]}"
    )


def arithmetic_refusal(op: str) -> str:
    """The arithmetic ``op`` of a value that is no number."""
    return f"TypeError (InvalidArgumentType): {op} takes numbers"
