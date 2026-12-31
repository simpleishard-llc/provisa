# Copyright (c) 2026 Kenneth Stott
# Canary: 9afc555f-9812-431f-88a4-34676f08c9aa
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostgreSQL's dollar signs, as its own lexer reads them (REQ-913).

One class, compiled with sqlglot's modules in one mypyc build (scripts/build_sqlglot_compiled.py):
a compiled TokenizerCore refuses an interpreted subclass. provisa.pgcatalog_core.pg_text holds the
tokenizer built on it."""

# Requirements: REQ-913, REQ-2242

from __future__ import annotations

from sqlglot.tokenizer_core import TokenizerCore
from sqlglot.tokens import TokenType


def _opens_quote(sql: str, at: int) -> bool:
    """Whether the ``$`` just before ``at`` opens a dollar quote: a second ``$`` follows it, with
    nothing or a tag between. A tag is PostgreSQL's unquoted identifier without its ``$``: ASCII
    letters, underscores, characters past ASCII, and digits after the first of these."""
    end = at
    while end < len(sql):
        char = sql[end]
        if char == "$":
            return True
        if char.isascii() and not (char.isalpha() or char == "_" or (char.isdigit() and end > at)):
            return False
        end += 1
    return False


class ProvisaPostgresTokenizerCore(TokenizerCore):
    """sqlglot's tokenizer core, a ``$`` that opens no dollar quote read as a placeholder's.

    PostgreSQL reads ``$1,$2`` as two placeholders. sqlglot takes all up to the next ``$`` for a
    tag (``1,``) and the rest for a dollar quote."""

    def _scan_string(self, start: str) -> bool:
        if start == "$" and not _opens_quote(self.sql, self._current):
            self._add(TokenType.PARAMETER)
            return True
        return super()._scan_string(start)
