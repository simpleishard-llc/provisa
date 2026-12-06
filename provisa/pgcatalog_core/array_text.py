# Copyright (c) 2026 Kenneth Stott
# Canary: d4927d3e-7b88-4321-95b2-1b555f68ddc7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostgreSQL's text form of an array (array_in): read by both hosts' PostgreSQL protocol (a bound
array parameter, provisa/pgwire and a code host's front end) and by Provisa's literal reading
(provisa/transpiler/pg_literals.py). Standard library only, so a built code-host image carries
it (REQ-532)."""

# Requirements: REQ-532
from __future__ import annotations


class NotAnArrayLiteral(ValueError):
    """The string is not array_in's text form of an array."""


def array_elements(text: str) -> list:
    """The elements of an array's text form (array_in), nested lists for its dimensions: each
    element its own text, or None for an unquoted NULL."""
    elements, end = _array(text, _skip_space(text, 0))
    if _skip_space(text, end) != len(text):
        raise NotAnArrayLiteral(f"junk after the array in {text!r}")
    return elements


def _skip_space(text: str, i: int) -> int:
    while i < len(text) and text[i].isspace():
        i += 1
    return i


def _array(text: str, i: int) -> tuple[list, int]:
    if i >= len(text) or text[i] != "{":
        raise NotAnArrayLiteral(f"no '{{' at {i} in {text!r}")
    out: list = []
    i = _skip_space(text, i + 1)
    if i < len(text) and text[i] == "}":
        return out, i + 1
    while True:
        i = _skip_space(text, i)
        if i < len(text) and text[i] == "{":
            element, i = _array(text, i)
        else:
            element, i = _element(text, i)
        out.append(element)
        i = _skip_space(text, i)
        if i >= len(text):
            raise NotAnArrayLiteral(f"unterminated array in {text!r}")
        if text[i] == "}":
            return out, i + 1
        if text[i] != ",":
            raise NotAnArrayLiteral(f"no ',' at {i} in {text!r}")
        i += 1


def _element(text: str, i: int) -> tuple[str | None, int]:
    if i < len(text) and text[i] == '"':
        chars: list[str] = []
        i += 1
        while i < len(text) and text[i] != '"':
            if text[i] == "\\":
                i += 1
            if i >= len(text):
                break
            chars.append(text[i])
            i += 1
        if i >= len(text):
            raise NotAnArrayLiteral(f"unterminated quoted element in {text!r}")
        return "".join(chars), i + 1
    chars = []
    escaped = False
    while i < len(text) and text[i] not in ",}{":
        if text[i] == "\\":
            escaped = True
            i += 1
            if i >= len(text):
                break
        if text[i] == '"':
            raise NotAnArrayLiteral(f"a quote inside an unquoted element in {text!r}")
        chars.append(text[i])
        i += 1
    element = "".join(chars).rstrip()
    if not element:
        raise NotAnArrayLiteral(f"an empty element in {text!r}")
    if not escaped and element.upper() == "NULL":
        return None, i
    return element, i
