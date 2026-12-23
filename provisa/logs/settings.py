# Copyright (c) 2026 Kenneth Stott
# Canary: c70c942b-f4ca-4a6c-be09-e4ce3ec6ec8d
#
# This source code is licensed under the Business Source License 1.1
"""One log's settings (REQ-1996, REQ-2451), in the two places a log is set up.

A Logs source holds one log read from files, its settings at the top of its mapping: a glob, and
the format the records are in, with a pattern and the pattern a record's first line matches for a
regular expression (:func:`parse`). It has no list of logs and reads through no other source.

A registered source holds its own log, one of each kind it keeps, under ``log`` in its mapping:
``{"query": {"on": true, ...}}`` (:func:`held`). What the log is follows from the source's type
(``logs.presets``), and it describes that source: neither is entered. A log its server writes to
files names them; one the source keeps as a table may have a credential of its own.

A glob may name what the server's environment holds (``${env:LOG_DIR}/*.log``), as a source's other
connection settings may (REQ-1919): it is resolved where the log is read. A credential's password
stays the reference it is until the log is read. A pattern is a regular expression, and is read as
written."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from typing import Any

from pydantic import ValidationError

from provisa.core.secrets import resolve_secrets
from provisa.core.table_log import TableLog
from provisa.logparse import LINE_PREFIX_FORMAT, Format, format_for
from provisa.logs import SOURCE_TYPE
from provisa.logs.presets import PRESETS, FilePreset, SourcePreset, held_presets

#: The mapping's key for the logs a registered source holds, by their kinds.
HELD = "log"
_FILE_KEYS = ("glob", "format", "pattern", "record_start", "line_prefix")
_KEYS = frozenset({"preset", "kind", "describes", "mapping", *_FILE_KEYS})
#: What the log of a registered source is, which a Logs source is refused by name.
_AT_ITS_SOURCE = "the log of a registered source is switched on at that source, which holds it"
_NOT_HERE = {
    "logs": f"a logs source holds one log read from files, not a list of logs: {_AT_ITS_SOURCE}",
    "via": f"a logs source reads files, not a log via another source: {_AT_ITS_SOURCE}",
}
_ON = "on"
_REFERENCE = re.compile(r"\$\{[^}]+\}")


class InvalidLogsSource(ValueError):
    """The settings cannot be a Logs source; the reason is the setup's own words."""


@dataclass(frozen=True)
class Credential:
    """A log's own login, used to read that log and for nothing else. ``password`` is the
    reference to it, never the value."""

    username: str
    password: str
    #: What its preset takes beside a login: a warehouse, a role.
    settings: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class LogsSettings:
    """One log."""

    glob: str | None = None
    format: str | None = None
    pattern: str | None = None
    record_start: str | None = None
    line_prefix: str | None = None
    preset: str | None = None
    credential: Credential | None = None
    #: What the log's table says of itself; None for a native table only.
    log: TableLog | None = None
    #: Whether it is read: False for a source's own log switched off.
    on: bool = True

    @property
    def of_files(self) -> bool:
        """Whether the log is files; else it is a table the source it is of keeps."""
        return not isinstance(PRESETS.get(self.preset or ""), SourcePreset)

    def parser(self) -> Format:
        if self.format is None:
            raise ValueError("a log its source keeps as a table has no file format")
        return format_for(self.format, self.pattern, self.record_start, self.line_prefix)

    def files(self) -> str:
        """The glob of the files to read."""
        if self.glob is None:
            raise ValueError("a log its source keeps as a table has no files")
        return self.glob

    def source_preset(self) -> SourcePreset:
        preset = PRESETS.get(self.preset or "")
        if not isinstance(preset, SourcePreset):
            raise ValueError("a log of files is of no registered source's table")
        return preset


def _text(mapping: dict[str, Any], key: str) -> str | None:
    value = mapping.get(key)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise InvalidLogsSource(f"{key} must be text, not {type(value).__name__}")
    return value


def _credential(mapping: dict[str, Any], preset: SourcePreset) -> Credential | None:
    given = mapping.get("credential")
    if given is None:
        return None
    if not isinstance(given, dict):
        raise InvalidLogsSource("credential must be a username and a password reference")
    unknown = sorted(set(given) - {"username", "password", *preset.credential_settings})
    if unknown:
        raise InvalidLogsSource(
            f"the credential of a {preset.name} log has no setting {', '.join(unknown)}"
        )
    username, password = _text(given, "username"), _text(given, "password")
    if username is None or password is None:
        raise InvalidLogsSource("a log's credential names its username and its password")
    if not _REFERENCE.fullmatch(password):
        raise InvalidLogsSource(
            "a log's password is a reference to a secret, such as ${secret:NAME}, never the value"
        )
    settings = {k: v for k in preset.credential_settings if (v := _text(given, k)) is not None}
    return Credential(username, password, settings)


def _table_log(
    mapping: dict[str, Any], preset: FilePreset | SourcePreset | None, given: LogsSettings
) -> TableLog | None:
    kind, describes = _text(mapping, "kind"), _text(mapping, "describes")
    if preset is not None and kind is not None and kind != preset.kind:
        raise InvalidLogsSource(f"a {preset.name} log is of kind {preset.kind}, not {kind}")
    columns = mapping.get("mapping")
    if columns is None and isinstance(preset, SourcePreset):
        columns = preset.mapping
    elif columns is None and isinstance(preset, FilePreset):
        has = {c.name for c in given.parser().columns([])}
        columns = {
            value: of
            for value, of in preset.mappings[given.format or ""].items()
            if (of if isinstance(of, str) else of["column"]) in has
        }
    kind = preset.kind if preset is not None else kind
    if kind is None:
        if describes is not None or columns is not None:
            raise InvalidLogsSource(
                "a log with no kind feeds no common view: name its kind (query, usage or access) "
                "beside what it describes and its mapping"
            )
        return None
    try:
        return TableLog.model_validate(
            {"kind": kind, "describes": describes, "mapping": columns or {}}
        )
    except ValidationError as exc:
        raise InvalidLogsSource(
            "; ".join(str(e["msg"]).removeprefix("Value error, ") for e in exc.errors())
        ) from exc


def _glob(mapping: dict[str, Any]) -> str | None:
    """The files the log names, with what the glob refers to resolved."""
    glob = _text(mapping, "glob")
    if glob is None:
        return None
    try:
        return resolve_secrets(glob)
    except (KeyError, ValueError) as exc:
        raise InvalidLogsSource(f"glob {glob}: {exc}") from exc


def parse(mapping: dict[str, Any]) -> LogsSettings:
    """A Logs source's log, checked, with what its glob refers to resolved."""
    for key, why in _NOT_HERE.items():
        if key in mapping:
            raise InvalidLogsSource(f"{key}: {why}")
    unknown = sorted(set(mapping) - _KEYS)
    if unknown:
        raise InvalidLogsSource(f"a log has no setting {', '.join(unknown)}")
    glob = _glob(mapping)
    if glob is None:
        raise InvalidLogsSource(
            "name the files to read, a path or a glob such as /var/log/system.log*"
        )
    name = _text(mapping, "preset")
    preset = PRESETS.get(name) if name is not None else None
    if name is not None and preset is None:
        raise InvalidLogsSource(f"no log preset {name!r}; the presets are {', '.join(PRESETS)}")
    if isinstance(preset, SourcePreset):
        raise InvalidLogsSource(f"a {preset.name} log is not in files: {_AT_ITS_SOURCE}")
    settings = _files(mapping, glob, preset)
    return replace(settings, log=_table_log(mapping, preset, settings))


def held(source_id: str, source_type: str, kind: str, given: Any) -> LogsSettings:
    """The log of ``kind`` a registered source holds, checked, as ``given`` in its mapping: what
    it is follows from the source's type, and it describes that source. One switched off is
    checked for what it says and may leave out what a log that is read needs."""
    preset = held_presets(source_type).get(kind)
    if preset is None:
        raise InvalidLogsSource(f"a {source_type} source keeps no {kind} log Provisa can read")
    if not isinstance(given, dict):
        raise InvalidLogsSource(f"the {kind} log is not a set of settings")
    files = isinstance(preset, FilePreset)
    allowed = {_ON, *(("glob", "format", "line_prefix") if files else ("credential",))}
    unknown = sorted(set(given) - allowed)
    if unknown:
        raise InvalidLogsSource(
            f"the {kind} log of a {source_type} source has no setting {', '.join(unknown)}"
        )
    on = given.get(_ON)
    if not isinstance(on, bool):
        raise InvalidLogsSource(f"the {kind} log says whether it is on: true or false")
    if isinstance(preset, SourcePreset):
        settings = LogsSettings(preset=preset.name, credential=_credential(given, preset))
    else:
        glob = _glob(given) if on else _text(given, "glob")
        if glob is None:
            if on:
                raise InvalidLogsSource(
                    f"name the files the {source_type} server writes its {kind} log to, a path or "
                    "a glob such as /var/lib/postgresql/data/log/*.csv"
                )
            return LogsSettings(preset=preset.name, on=False)
        settings = _files(given, glob, preset)
    log = _table_log({"describes": source_id}, preset, settings)
    return replace(settings, log=log, on=on)


def held_logs(source_id: str, source_type: str, mapping: dict[str, Any]) -> dict[str, LogsSettings]:
    """Every log a registered source holds, by kind, checked."""
    given = mapping.get(HELD)
    if given is None:
        return {}
    if not isinstance(given, dict):
        raise InvalidLogsSource("log is a set of logs by their kinds, such as query")
    return {kind: held(source_id, source_type, kind, entry) for kind, entry in given.items()}


def _files(mapping: dict[str, Any], glob: str, preset: FilePreset | None) -> LogsSettings:
    fmt = _text(mapping, "format")
    # A prefix ends in the blank that keeps it apart from the message: kept as written.
    line_prefix = _text(mapping, "line_prefix")
    try:
        if fmt is None and preset is not None:
            fmt = LINE_PREFIX_FORMAT if line_prefix is not None else preset.format_of(glob)
        if fmt is None:
            raise InvalidLogsSource("choose the format the files are in")
        if preset is not None and fmt not in preset.formats:
            raise InvalidLogsSource(
                f"a {preset.name} log is in the format {' or '.join(preset.formats)}, not {fmt}"
            )
        settings = LogsSettings(
            glob=glob,
            format=fmt,
            pattern=_text(mapping, "pattern"),
            record_start=_text(mapping, "record_start"),
            line_prefix=line_prefix,
            preset=preset.name if preset is not None else None,
        )
        settings.parser()
    except InvalidLogsSource:
        raise
    except ValueError as exc:
        raise InvalidLogsSource(str(exc)) from exc
    return settings


def log_held_by(source: Any, table: Any) -> TableLog | None:
    """The log a registered ``table`` of ``source`` holds: the table's own word, or, for a table
    of a Logs source that has none, its log's. None for a table that is no log."""
    if table.log is not None:
        return table.log
    if str(getattr(source.type, "value", source.type)) != SOURCE_TYPE:
        return None
    return parse(dict(source.mapping or {})).log
