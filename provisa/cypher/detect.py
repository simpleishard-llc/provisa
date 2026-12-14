# Copyright (c) 2026 Kenneth Stott
# Canary: ff3728d7-563e-4846-8b93-a228e5581fad
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which language a statement that opens with WITH is in: the one rule of the surfaces that take SQL
and Cypher on one door and detect the statement's language (Flight, Flight SQL, /data/query).

SQL's WITH defines common table expressions: ``WITH [RECURSIVE] name [(columns)] AS [[NOT]
MATERIALIZED] (``. Cypher's carries values on under names (``WITH n``, ``WITH 1 AS x``): what follows
its AS is a name, never a parenthesis. A leading comment of either language, and a comment between
the words, says nothing about which it is.
"""

# Requirements: REQ-274, REQ-345

from __future__ import annotations

import re
from typing import Literal

# Each alternative starts with a character no other one does and ends at its first terminator, so a
# text that does not match is given up on in one pass.
_BLOCK_COMMENT = r"/\*(?:[^*]|\*(?!/))*\*/"
_SQL_GAP = rf"(?:\s|--[^\n]*(?:\n|$)|{_BLOCK_COMMENT})"
_LEADING = rf"(?:\s|--[^\n]*(?:\n|$)|//[^\n]*(?:\n|$)|{_BLOCK_COMMENT})*"
_QUOTED = r'"(?:[^"]|"")*"'

# REQ-913: client-statement a pattern the client's own text is told SQL from Cypher by, unchanged
_WITH = re.compile(rf"{_LEADING}WITH\b", re.IGNORECASE)
# REQ-913: client-statement a pattern the client's own text is told SQL from Cypher by, unchanged
_COMMON_TABLE_EXPRESSION = re.compile(
    rf"{_SQL_GAP}*(?:RECURSIVE\b{_SQL_GAP}*)?"
    rf"(?:[^\W\d][\w$]*|{_QUOTED}){_SQL_GAP}*"
    rf'(?:\((?:[^()"]|{_QUOTED})*\){_SQL_GAP}*)?'
    rf"AS\b{_SQL_GAP}*(?:(?:NOT\b{_SQL_GAP}+)?MATERIALIZED\b{_SQL_GAP}*)?\(",
    re.IGNORECASE,
)


def with_language(text: str) -> Literal["sql", "cypher"] | None:
    """The language of ``text`` when it opens with WITH (module docstring); None when it does not."""
    opening = _WITH.match(text)
    if opening is None:
        return None
    return "sql" if _COMMON_TABLE_EXPRESSION.match(text, opening.end()) else "cypher"
