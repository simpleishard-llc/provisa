# Copyright (c) 2026 Kenneth Stott
# Canary: c70c942b-f4ca-4a6c-be09-e4ce3ec6ec8d
#
# This source code is licensed under the Business Source License 1.1
"""A Logs source's settings, as its mapping holds them (REQ-1996, REQ-2451). A source holds many
logs, each one table, listed under ``logs``; the form of one log, its settings at the top of the
mapping, is read as a list of one whose table is named for the source.

A log is files -- a glob, and the format their records are in, with a pattern and the pattern a
record's first line matches for a regular expression -- or it is ``via`` a registered source that
keeps it as a table. A preset names a log Provisa knows (``logs.presets``).

A glob may name what the server's environment holds (``${env:LOG_DIR}/*.log``), as a source's other
connection settings may (REQ-1919): it is resolved where that log is read, so a variable that is
unset stops its own log and no other. A credential's password stays the reference it is until the
log is read. A pattern is a regular expression, and is read as written."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from provisa.core.secrets import resolve_secrets
from provisa.core.table_log import TableLog
from provisa.logparse import LINE_PREFIX_FORMAT, Format, format_for
from provisa.logs import SOURCE_TYPE
from provisa.logs.presets import PRESETS, FilePreset, SourcePreset

#: The mapping's key for the logs of a source that lists them.
LOGS = "logs"
_FILE_KEYS = ("glob", "format", "pattern", "record_start", "line_prefix")
_VIA_KEYS = ("via", "credential")
_KEYS = frozenset({"name", "preset", "kind", "describes", "mapping", *_FILE_KEYS, *_VIA_KEYS})
#: A log's name is its table's, and begins what is kept of where each of its files was read to.
_NAME = re.compile(r"[A-Za-z0-9_-]+")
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
    via: str | None = None
    preset: str | None = None
    credential: Credential | None = None
    #: What the log's table says of itself; None for a native table only.
    log: TableLog | None = None

    def parser(self) -> Format:
        if self.format is None:
            raise ValueError("a log read via a registered source has no file format")
        return format_for(self.format, self.pattern, self.record_start, self.line_prefix)

    def files(self) -> str:
        """The glob of the files to read."""
        if self.glob is None:
            raise ValueError("a log read via a registered source has no files")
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


def parse(mapping: dict[str, Any]) -> LogsSettings:
    """One log's settings, checked, with what its glob refers to resolved."""
    unknown = sorted(set(mapping) - _KEYS)
    if unknown:
        raise InvalidLogsSource(f"a log has no setting {', '.join(unknown)}")
    glob, via = _text(mapping, "glob"), _text(mapping, "via")
    if glob is not None and via is not None:
        raise InvalidLogsSource(
            f"a log is files or a registered source's, not both: it names {glob} and via {via}"
        )
    if glob is None and via is None:
        raise InvalidLogsSource(
            "name the files to read, a path or a glob such as /var/log/system.log*, or the "
            "registered source to read the log via"
        )
    if glob is not None:
        try:
            glob = resolve_secrets(glob)
        except (KeyError, ValueError) as exc:
            raise InvalidLogsSource(f"glob {glob}: {exc}") from exc
    name = _text(mapping, "preset")
    preset = PRESETS.get(name) if name is not None else None
    if name is not None and preset is None:
        raise InvalidLogsSource(f"no log preset {name!r}; the presets are {', '.join(PRESETS)}")
    if via is not None:
        if not isinstance(preset, SourcePreset):
            raise InvalidLogsSource(
                f"a log read via {via} names the preset that says which of its tables is the log: "
                + ", ".join(p.name for p in PRESETS.values() if isinstance(p, SourcePreset))
            )
        extra = [key for key in _FILE_KEYS if _text(mapping, key) is not None]
        if extra:
            raise InvalidLogsSource(f"a log read via {via} is no file: remove {', '.join(extra)}")
        settings = LogsSettings(via=via, preset=name, credential=_credential(mapping, preset))
    else:
        assert glob is not None
        if isinstance(preset, SourcePreset):
            raise InvalidLogsSource(
                f"a {preset.name} log is read via a registered {preset.source_type} source, "
                "not from files"
            )
        if mapping.get("credential") is not None:
            raise InvalidLogsSource(
                "a log of files on the Provisa server signs in to nothing: remove its credential"
            )
        settings = _files(mapping, glob, preset)
    log = _table_log(mapping, preset, settings)
    return LogsSettings(**{**settings.__dict__, "log": log})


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


def entries(source_id: str, mapping: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Each log of the source as its mapping writes it, by the name of its table. Only the names
    are checked here, so one log's settings are no other's concern."""
    if LOGS not in mapping:
        return {source_id: mapping}
    beside = sorted(set(mapping) - {LOGS})
    if beside:
        raise InvalidLogsSource(
            f"a source that lists its logs has no setting of its own: move {', '.join(beside)} "
            "into the log it is of"
        )
    listed = mapping[LOGS]
    if not isinstance(listed, list) or not listed:
        raise InvalidLogsSource("logs is a list of at least one log")
    out: dict[str, dict[str, Any]] = {}
    taken: set[str] = set()
    for at, entry in enumerate(listed, start=1):
        if not isinstance(entry, dict):
            raise InvalidLogsSource(f"log {at} is not a set of settings")
        name = _text(entry, "name")
        if name is None:
            raise InvalidLogsSource(f"log {at} has no name; its name is its table's")
        if not _NAME.fullmatch(name):
            raise InvalidLogsSource(
                f"log name {name!r}: use letters, digits, hyphens and underscores"
            )
        if name.lower() in taken:
            raise InvalidLogsSource(f"two logs are named {name}; each log is a table of its own")
        taken.add(name.lower())
        out[name] = entry
    return out


def logs_of(source_id: str, mapping: dict[str, Any]) -> dict[str, LogsSettings]:
    """Every log of the source, checked, by the name of its table; refused by the log's name."""
    out: dict[str, LogsSettings] = {}
    for name, entry in entries(source_id, mapping).items():
        try:
            out[name] = parse(entry)
        except InvalidLogsSource as exc:
            if LOGS not in mapping:
                raise
            raise InvalidLogsSource(f"log {name}: {exc}") from exc
    return out


def log_of(source_id: str, mapping: dict[str, Any], table: str) -> LogsSettings:
    """The log that is the source's table ``table``, the other logs left unread. A source of one
    log written without a list has one table, whatever it was registered as."""
    if LOGS not in mapping:
        return parse(mapping)
    found = entries(source_id, mapping).get(table)
    if found is None:
        raise InvalidLogsSource(f"source {source_id} has no log named {table}")
    return parse(found)


def kept_under(source_id: str, mapping: dict[str, Any], table: str) -> str:
    """What the kept positions of the log's files begin with, so that each log of a source has
    its own. Nothing for the log named for the source: a source of one log that is given a
    second reads its first on from where it was."""
    if LOGS not in mapping or table.lower() == source_id.lower():
        return ""
    return f"{table.lower()}/"


def log_held_by(source: Any, table: Any) -> TableLog | None:
    """The log a registered ``table`` of ``source`` holds: the table's own word, or, for a table
    of a Logs source that has none, its log's. None for a table that is no log."""
    if table.log is not None:
        return table.log
    if str(getattr(source.type, "value", source.type)) != SOURCE_TYPE:
        return None
    return log_of(source.id, dict(source.mapping or {}), table.table_name).log
