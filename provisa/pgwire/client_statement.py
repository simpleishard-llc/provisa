# Copyright (c) 2026 Kenneth Stott
# Canary: 24c26187-b051-4eeb-bd57-2b3cd257ac93
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The client's statement on the wire, read once (REQ-913).

Each check pgwire makes of a statement before it is planned (its source enums, a form bound to
UTC) first tests the statement's text for a mention (a walk test) and only then reads its tree.
The tree is read the first time one asks, and every later step is handed the same one, so no
step parses the statement again."""

# Requirements: REQ-913

from __future__ import annotations

import sqlglot
import sqlglot.expressions as exp
from sqlglot.errors import SqlglotError


class ClientStatement:
    """A statement as the client sent it (``text``) and its PostgreSQL tree, read once."""

    __slots__ = ("_read", "_tree", "text")

    def __init__(self, text: str, tree: exp.Expr | None = None) -> None:
        self.text = text
        self._tree = tree
        self._read = tree is not None

    def tree(self) -> exp.Expr | None:
        """The statement's tree; None for a text PostgreSQL's grammar (as sqlglot reads it) does
        not hold, which no step here reads by its tree (each says what it does with one)."""
        if not self._read:
            self._read = True
            try:
                # REQ-913: client-statement -- the client's statement, read once where it enters
                self._tree = sqlglot.parse_one(self.text, read="postgres")
            except SqlglotError:
                self._tree = None
        return self._tree
