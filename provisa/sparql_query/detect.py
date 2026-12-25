# Copyright (c) 2026 Kenneth Stott
# Canary: 6ab56b88-777f-4ecc-aaa3-58a9eb6d04b5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Whether a statement is SPARQL (REQ-2070): what a surface that detects the statement's language
(/data/query) asks before it reads the text as SQL, Cypher or GraphQL.

A SPARQL query opens, after its ``#`` comments, with a prologue (BASE, PREFIX) or with its form:
ASK or CONSTRUCT, which open no SQL, Cypher or GraphQL statement, or a DESCRIBE or a SELECT. A
DESCRIBE is SPARQL when it names what it describes as SPARQL does -- a variable, an IRI, a prefixed
name or ``*`` -- and not when it names a table or a query, as a SQL one does. A SELECT
is SPARQL when its projection names a variable (``?name`` or ``$name``) or is ``*`` followed by
the query's WHERE group (``WHERE`` or ``{``): a SQL projection holds neither, and a SQL parameter
is ``$1`` or a bare ``?``.
"""

# Requirements: REQ-2070

from __future__ import annotations

import re

_COMMENTS = re.compile(r"(?:\s+|#[^\n]*(?:\n|$))*")
_OPENING = re.compile(
    r"(?:(?:BASE|PREFIX|ASK|CONSTRUCT)\b"
    r"|DESCRIBE\b(?:\s|#[^\n]*(?:\n|$))*(?:[?$<*]|[\w.-]*:))",
    re.IGNORECASE,
)
_SELECT = re.compile(
    r"SELECT\b(?P<projection>[^{]*?)(?:\bWHERE\b|\{|\bFROM\b|$)", re.IGNORECASE | re.DOTALL
)
_VARIABLE = re.compile(r"[?$][A-Za-z_]\w*\b(?!\$)")
_STAR_GROUP = re.compile(r"\s*(?:DISTINCT\s+|REDUCED\s+)?\*\s*(?:WHERE\b|\{)", re.IGNORECASE)


def is_sparql(text: str) -> bool:
    """Whether ``text`` is a SPARQL query (module docstring)."""
    start = _COMMENTS.match(text)
    assert start is not None  # every part of the pattern is optional: it matches any string
    head = text[start.end() :]
    if _OPENING.match(head):
        return True
    select = _SELECT.match(head)
    if select is None:
        return False
    if _VARIABLE.search(select.group("projection")):
        return True
    return _STAR_GROUP.match(head[len("SELECT") :]) is not None
