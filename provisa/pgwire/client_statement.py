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
mention (a walk test) where it can; the tree is read the first time one asks. It is read as
written (``sql_validator.READ``); the steps read its PostgreSQL reading, and the pipeline entry is
handed the reading of the tree as written (:meth:`ClientStatement.reading`), so the statement is
parsed once from arrival through governance and routing, and not at all where the pipeline keeps
the statement governed (a repeat, REQ-1877) and each step's answer is kept per text
(:func:`kept_per_text`)."""

# Requirements: REQ-913

from __future__ import annotations

import functools
import threading
from collections.abc import Callable
from typing import TypeVar

import sqlglot
import sqlglot.expressions as exp
from sqlglot.errors import ParseError, SqlglotError


class ClientStatement:
    """A statement as the client sent it (``text``), read once: its tree as written
    (``sql_validator.READ``, which the pipeline validates and governs) and the PostgreSQL reading
    of that one parse (``sql_validator.as_postgres``), which the protocol steps read."""

    __slots__ = (
        "_as_written",
        "_error",
        "_names_written",
        "_read",
        "_tree",
        "_written_from",
        "text",
    )

    def __init__(
        self,
        text: str,
        tree: exp.Expr | None = None,
        *,
        written_from: ClientStatement | None = None,
    ) -> None:
        """``written_from``: the statement a step of Provisa's wrote this one from."""
        self.text = text
        self._written_from = written_from
        self._names_written: frozenset[str] | None = None
        self._tree = tree
        # Only a statement read from its own text has a reading as written: one a step wrote from
        # another (``tree`` given) reaches the pipeline as its text.
        self._as_written: exp.Expr | None = None
        self._error: SqlglotError | None = None
        self._read = tree is not None

    def _parsed(self) -> None:
        from provisa.compiler.sql_validator import READ, as_postgres

        try:
            # REQ-913: client-statement -- the client's statement, read once where it enters
            read = sqlglot.parse(self.text, read=READ)
        except SqlglotError as exc:
            self._error = exc
            self._read = True
            return
        # A part refused by its name where it is read (NotAvailableHere, as a GRAPH_TABLE's) leaves
        # the statement unread: each step that asks is given that refusal, never "no statement".
        self._read = True
        # As sqlglot.parse_one reads it: several statements are one Block; none is no tree.
        written = exp.Block(expressions=read) if len(read) > 1 else read[0]
        if written is None:
            return
        self._as_written = written
        self._tree = as_postgres(written.copy())

    def as_written(self, text: str) -> exp.Expr | None:
        """A copy of the statement's tree as written, for the pipeline entry handed ``text``
        (REQ-913): its own, so the pipeline may change it. None where ``text`` is not the text
        this statement was read from, unchanged (the pipeline reads that text itself), where a
        step wrote this statement from another, or where the text could not be read (the
        pipeline's own reading refuses it, as it refuses any)."""
        if text != self.text:
            return None
        if not self._read:
            self._parsed()
        if self._as_written is None:
            return None
        return self._as_written.copy()

    def reading(self, text: str) -> Callable[[], exp.Expr | None]:
        """:meth:`as_written` for ``text``, read only when the pipeline entry asks (REQ-913): a
        statement the pipeline keeps governed (REQ-1877) is never read again."""
        return functools.partial(self.as_written, text)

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
        return ClientStatement(tree.sql(dialect="postgres"), tree, written_from=self)

    def names_written(self) -> frozenset[str]:
        """The names, in lower case, of the functions the steps that wrote this statement from the
        client's wrote calls of and the statement they wrote it from called none of: each call of
        one here is Provisa's own (REQ-870). A name the client's statement calls is never one, so
        what its caller calls is judged as its caller's; nor is any where either text could not be
        read, which tells nothing of who wrote what. Empty for a statement as it arrived."""
        if self._written_from is None:
            return frozenset()
        if self._names_written is None:
            from provisa.compiler.called_functions import names_called

            tree, source = self.tree(), self._written_from.tree()
            if tree is None or source is None:
                added = frozenset()
            else:
                added = names_called(tree) - names_called(source)
            self._names_written = added | self._written_from.names_written()
        return self._names_written


_T = TypeVar("_T")

#: How many statement texts each step keeps its answer for (the texts kept longest go first).
_KEPT_MAX = 4096


def kept_per_text(
    read: Callable[[ClientStatement], _T],
) -> Callable[[ClientStatement], _T]:
    """``read``, a function of the statement's text alone, its answer kept per text: the
    statement's tree is read only the first time a text is asked (REQ-913). A step asked on every
    execution of a statement -- a repeat answered from the response cache included (REQ-1897) --
    reads nothing again. What ``read`` raises is raised each time, never kept."""
    kept: dict[str, _T] = {}
    lock = threading.Lock()

    @functools.wraps(read)
    def answer(statement: ClientStatement) -> _T:
        key = statement.text.strip()
        try:
            return kept[key]
        except KeyError:
            pass
        answered = read(statement)
        with lock:
            if len(kept) >= _KEPT_MAX:
                del kept[next(iter(kept))]  # the text kept longest
            kept[key] = answered
        return answered

    return answer
