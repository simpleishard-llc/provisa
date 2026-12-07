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

A statement is read where it arrives: a Query's statement where the session is handed it, a
Parse message's where the message arrives (held by the session for its Describe and Execute).
Each step pgwire takes with it -- syntax refusal at Parse, catalog classification, advisory
locks, current_query(), the catalog's answers, parameter values -- is handed this one statement
and reads its tree, so no step parses the statement again. Each step first tests the text for a
mention (a walk test) where it can; the tree is read the first time one asks."""

# Requirements: REQ-913

from __future__ import annotations

import sqlglot
import sqlglot.expressions as exp
from sqlglot.errors import ParseError, SqlglotError


class ClientStatement:
    """A statement as the client sent it (``text``) and its PostgreSQL tree, read once."""

    __slots__ = ("_error", "_read", "_tree", "text")

    def __init__(self, text: str, tree: exp.Expr | None = None) -> None:
        self.text = text
        self._tree = tree
        self._error: SqlglotError | None = None
        self._read = tree is not None

    def _parsed(self) -> None:
        self._read = True
        try:
            # REQ-913: client-statement -- the client's statement, read once where it enters
            read = sqlglot.parse(self.text, read="postgres")
        except SqlglotError as exc:
            self._error = exc
            return
        # As sqlglot.parse_one reads it: several statements are one Block; none is no tree.
        self._tree = exp.Block(expressions=read) if len(read) > 1 else read[0]

    def tree(self) -> exp.Expr | None:
        """The statement's tree; None for a text PostgreSQL's grammar (as sqlglot reads it) does
        not hold, or that holds no statement, which no step here reads by its tree (each says what
        it does with one). Shared by every step: a step that writes the statement writes a copy."""
        if not self._read:
            self._parsed()
        return self._tree

    def required(self) -> exp.Expr:
        """The statement's tree, for a step that holds only a statement it can read: the error the
        text could not be read with is raised, as ``sqlglot.parse_one`` raises it."""
        tree = self.tree()
        if tree is not None:
            return tree
        if self._error is not None:
            raise self._error
        raise ParseError(f"No expression was parsed from '{self.text}'")

    def error(self) -> SqlglotError | None:
        """Why the text could not be read: None where it was (or holds no statement)."""
        if not self._read:
            self._parsed()
        return self._error

    def written(self, tree: exp.Expr) -> ClientStatement:
        """The statement a step wrote from this one: ``tree`` (a copy, never this one's tree) and
        its PostgreSQL text; this statement itself where ``tree`` is unchanged."""
        if tree == self._tree:
            return self
        return ClientStatement(tree.sql(dialect="postgres"), tree)
