# Copyright (c) 2026 Kenneth Stott
# Canary: 41296aa2-9541-4ca3-aff0-5b8e4e8af603
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2394: a statement of the system's own work as a span or a log records it: with no value in
it, whatever the redaction setting. A build's statements may be written with values a reader is
never served; a user's own query is recorded as the redaction setting says."""

# Requirements: REQ-2394

from __future__ import annotations

from sqlglot.errors import TokenError
from sqlglot.tokens import TokenType

from provisa.transpiler.dialects import tokens as dialect_tokens

#: What a value is written as: a string of any spelling, or a number.
_VALUES = frozenset(
    {
        TokenType.STRING,
        TokenType.NUMBER,
        TokenType.NATIONAL_STRING,
        TokenType.RAW_STRING,
        TokenType.HEREDOC_STRING,
        TokenType.UNICODE_STRING,
        TokenType.BIT_STRING,
        TokenType.HEX_STRING,
        TokenType.BYTE_STRING,
    }
)


def without_values(text: str, dialect: str) -> str:
    """``text``, a statement written in ``dialect``, with ``?`` for each value and without its
    comments. Read by that dialect's own tokenizer, which knows how it quotes and escapes."""
    try:
        tokens = dialect_tokens(text, dialect)
    except TokenError:
        # What the dialect's tokenizer cannot read is recorded by its verb alone (REQ-2394: no
        # value is recorded); the engine is given the statement either way.
        return text.split(None, 1)[0]
    out: list[str] = []
    end = -1
    for token in tokens:
        if token.start > end + 1:
            out.append(" ")
        out.append("?" if token.token_type in _VALUES else text[token.start : token.end + 1])
        end = token.end
    return "".join(out)
