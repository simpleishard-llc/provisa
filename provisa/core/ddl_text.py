# Copyright (c) 2026 Kenneth Stott
# Canary: 3f0c6b8e-5a2d-4c1e-9b7a-2d8e4f6a1c90
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2006: the shape of declared DDL text -- what it creates in an org's schema, without what
cannot change that: SQL comments and the layout of SQL outside its quoted text.
:func:`provisa.core.schema_org.ddl_fingerprint` hashes this, so a demo template is kept across a
cloud patch that changed none of it."""

from __future__ import annotations

_QUOTES = ("'", '"')


def _dollar_tag(text: str, i: int) -> str | None:
    """The PostgreSQL dollar-quote tag (``$$`` or ``$name$``) opening at ``text[i]``, else None."""
    end = text.find("$", i + 1)
    if end < 0:
        return None
    tag = text[i : end + 1]
    inner = tag[1:-1]
    if inner and not (inner[0].isalpha() or inner[0] == "_"):
        return None
    if not all(c.isalnum() or c == "_" for c in inner):
        return None
    return tag


def _quoted_end(text: str, i: int) -> int:
    """The index past the quoted text (``'...'`` or ``"..."``, a doubled quote inside) opening at
    ``text[i]``; the end of ``text`` when it is not closed there."""
    quote = text[i]
    j = i + 1
    while j < len(text):
        if text[j] == quote:
            if j + 1 < len(text) and text[j + 1] == quote:
                j += 2
                continue
            return j + 1
        j += 1
    return len(text)


def sql_shape(text: str) -> str:
    """``text`` with its SQL comments (``--`` to the line's end, ``/* */``) dropped and each run of
    whitespace outside quoted text made one space: what PostgreSQL reads of it. Quoted strings,
    quoted identifiers and dollar-quoted bodies are kept as written."""
    out: list[str] = []
    space = False
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in _QUOTES:
            end = _quoted_end(text, i)
            piece = text[i:end]
        elif c == "$" and (tag := _dollar_tag(text, i)) is not None:
            close = text.find(tag, i + len(tag))
            end = n if close < 0 else close + len(tag)
            piece = text[i:end]
        elif text.startswith("--", i):
            newline = text.find("\n", i)
            i = n if newline < 0 else newline
            space = True
            continue
        elif text.startswith("/*", i):
            close = text.find("*/", i + 2)
            i = n if close < 0 else close + 2
            space = True
            continue
        elif c.isspace():
            space = True
            i += 1
            continue
        else:
            end = i + 1
            piece = c
        if space and out:
            out.append(" ")
        space = False
        out.append(piece)
        i = end
    return "".join(out)
