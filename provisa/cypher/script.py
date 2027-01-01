# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0c7e92-1b64-4f3a-9e28-c4a6f1838b07
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Cypher statements that ran with parameters, written as one script that runs without them
(REQ-2446): each parameter the Cypher literal of the value it was given, the statements separated
by ``;`` as ``provisa.cypher.parser.split_cypher_statements`` splits them."""

# Requirements: REQ-2446

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any

from provisa.cypher.parser import (
    _MASTER_RE,
    CypherParseError,
    _normalize_legacy_params,
    parse_cypher_statement,
    split_cypher_statements,
)

_NAME = re.compile(r"[A-Za-z_]\w*", re.ASCII)
_ESCAPES = {"\\": "\\\\", "'": "\\'", "\n": "\\n", "\r": "\\r", "\t": "\\t", "\b": "\\b"}
#: What a reader of the statement's text would take for a parameter inside a string: ``$name``
#: (params.collect_param_names) and the legacy ``{name}`` (parser._normalize_legacy_params).
_LOOKS_LIKE_PARAM = re.compile(r"\$(?=\w)|\{(?=[A-Za-z_]\w*\})")


def _string(value: str) -> str:
    text = "".join(_ESCAPES.get(c, c) for c in value)
    return "'" + _LOOKS_LIKE_PARAM.sub(lambda m: f"\\u{ord(m.group()):04x}", text) + "'"


def _float(value: float) -> str:
    if not math.isfinite(value):
        name = "NaN" if math.isnan(value) else ("Infinity" if value > 0 else "-Infinity")
        # REQ-913: client-statement a Cypher literal in the script a person saves (Cypher, not SQL)
        return f"toFloat('{name}')"
    text = repr(value)
    # 1e+16 is written 1.0e+16: a number with no dot may be read as an integer.
    return text if "." in text else text.replace("e", ".0e")


def _name(name: str) -> str:
    return name if _NAME.fullmatch(name) else "`" + name.replace("`", "``") + "`"


def _map(entries: Iterable[tuple[str, str]]) -> str:
    return "{" + ", ".join(f"{_name(k)}: {v}" for k, v in entries) + "}"


def literal(value: Any) -> str:
    """The Cypher literal of ``value``, a client's parameter value."""
    from provisa.gql.spatial import Point
    from provisa.gql.temporal import DURATION, value_kind, value_zone

    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (float, Decimal)):
        return _float(float(value))  # Cypher has no decimal
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(literal(v) for v in value) + "]"
    if isinstance(value, Mapping):
        return _map((str(k), literal(v)) for k, v in value.items())
    if isinstance(value, Point):
        # REQ-913: client-statement a Cypher literal in the script a person saves (Cypher, not SQL)
        return f"point({_map((k, literal(v)) for k, v in value.as_map().items())})"
    kind = value_kind(value)
    if kind == DURATION:
        parts = {"months": value.months, "days": value.days, "microseconds": value.micros}
        # REQ-913: client-statement a Cypher literal in the script a person saves (Cypher, not SQL)
        return f"duration({_map((k, str(v)) for k, v in parts.items())})"
    if kind is not None:
        text = value.isoformat()
        zone = value_zone(value)
        if zone is not None and zone[0] not in "+-":
            text += f"[{zone}]"  # a region, beside the offset it had then
        return f"{kind}('{text}')"
    raise CypherParseError(
        f"A parameter that is {type(value).__name__} has no Cypher literal: the graph session's "
        f"script cannot hold the statement"
    )


def _parameters(statement: str) -> Iterable[tuple[int, int, str]]:
    """Each parameter ``statement`` names, ``$name`` or the legacy ``{name}``: where it starts and
    ends, and its name. One inside a string or a comment is no parameter."""
    # REQ-913: client-statement the client's Cypher statement, read by its tokens (Cypher, not SQL)
    tokens = [m for m in _MASTER_RE.finditer(statement) if m.lastgroup not in ("STRING", "COMMENT")]
    for i, m in enumerate(tokens):
        if m.lastgroup == "PARAM":
            yield m.start(), m.end(), m.group()[1:]
        elif m.lastgroup == "LBRACE" and i + 2 < len(tokens):
            start, end = m.start(), tokens[i + 2].end()
            legacy = _normalize_legacy_params(statement[start:end])
            if legacy.startswith("$"):
                yield start, end, legacy[1:]


def creates(statement: str) -> bool:
    """Whether ``statement`` (one that was run) holds a CREATE or a MERGE: over other rows than
    those it was run over, it may make what it did not make then."""
    from provisa.gql.ir import CreateClause, MergeClause

    return any(
        isinstance(w, (CreateClause, MergeClause)) for w in parse_cypher_statement(statement).writes
    )


def literals(statement: str, params: Mapping[str, Any]) -> dict[str, str]:
    """Each parameter ``statement`` names, as the Cypher literal of its value in ``params``."""
    return {name: literal(params[name]) for _, _, name in _parameters(statement)}


def refuse_unwritten(statement: str, params: Mapping[str, Any]) -> None:
    """Refuse ``statement`` by name where a value it is given has no Cypher literal (bytes): the
    graph session's script could not hold it. A parameter it is not given is left to the
    statement's own error."""
    for _, _, name in _parameters(statement):
        if name in params:
            literal(params[name])


def inlined(statement: str, values: Mapping[str, str]) -> str:
    """``statement`` with each parameter it names replaced by its literal in ``values``."""
    out: list[str] = []
    at = 0
    for start, end, name in _parameters(statement):
        out += [statement[at:start], values[name]]
        at = end
    return "".join([*out, statement[at:]])


def script(statements: Iterable[tuple[str, Mapping[str, str]]]) -> str:
    """``statements``, each with its parameters' literals (:func:`literals`), as one Cypher
    script in their order."""
    out = ""
    for statement, values in statements:
        [text] = split_cypher_statements(inlined(statement, values))
        # A comment ending the statement would take the semicolon after it as its own.
        # REQ-913: client-statement the client's Cypher statement, read by its tokens (Cypher, not SQL)
        last = [m.lastgroup for m in _MASTER_RE.finditer(text)][-1]
        out += text + ("\n;\n" if last == "COMMENT" else ";\n")
    return out
