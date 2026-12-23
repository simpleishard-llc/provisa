# Copyright (c) 2026 Kenneth Stott
# Canary: ab9301d9-2815-4b09-89ca-151d4792024d
#
# This source code is licensed under the Business Source License 1.1
"""The shared log-parser library (REQ-1996): the built-in formats by name, grouped as the source
form's format select shows them, and the regular-expression format a source defines."""

from __future__ import annotations

from provisa.logparse.base import COLUMN_TYPES, Column, FileContext, Format, ParseError
from provisa.logparse.formats import (
    CEF,
    CLF,
    COMBINED,
    GELF,
    MACOS_INSTALL,
    RFC3164,
    RFC5424,
    W3C,
    JsonLines,
    Logfmt,
    regex_format,
)
from provisa.logparse.framing import records

__all__ = [
    "COLUMN_TYPES",
    "Column",
    "FileContext",
    "Format",
    "ParseError",
    "BUILT_IN",
    "catalog",
    "format_for",
    "records",
]

BUILT_IN: dict[str, Format] = {
    f.name: f
    for f in (
        RFC3164,
        RFC5424,
        MACOS_INSTALL,
        CLF,
        COMBINED,
        JsonLines(),
        Logfmt(),
        W3C(),
        CEF(),
        GELF(),
    )
}


def _with_presets() -> None:
    from provisa.logparse.presets import presets

    for preset in presets():
        if preset.name in BUILT_IN or preset.name == "regex":
            raise ValueError(f"two log formats are named {preset.name!r}")
        BUILT_IN[preset.name] = preset


_with_presets()


def catalog() -> list[dict[str, str | bool]]:
    """The formats a source may name, in their groups' order, the regular expression last."""
    out: list[dict[str, str | bool]] = [
        {"name": f.name, "label": f.label, "group": f.group, "pattern": False}
        for f in BUILT_IN.values()
    ]
    out.append({"name": "regex", "label": "Regular expression", "group": "custom", "pattern": True})
    return out


#: The format that is read by the server's own setting for how a line begins (REQ-2451).
LINE_PREFIX_FORMAT = "postgresql_stderr"


def format_for(
    name: str,
    pattern: str | None = None,
    record_start: str | None = None,
    line_prefix: str | None = None,
) -> Format:
    """The format a source names; ``regex`` takes the source's pattern and record start, and
    PostgreSQL's plain log its server's log_line_prefix (PostgreSQL's default where none is
    given, as the server's is)."""
    if line_prefix is not None:
        if name != LINE_PREFIX_FORMAT:
            raise ValueError(f"the {name} format takes no log_line_prefix")
        from provisa.logparse.presets.databases import pg_stderr

        return pg_stderr(line_prefix)
    if name == "regex":
        if not pattern:
            raise ValueError("the regex format needs a pattern")
        return regex_format(pattern, record_start)
    if name not in BUILT_IN:
        raise ValueError(
            f"no log format named {name!r}; the formats are {', '.join([*BUILT_IN, 'regex'])}"
        )
    if pattern or record_start:
        raise ValueError(f"the {name} format takes no pattern or record start")
    return BUILT_IN[name]
