# Copyright (c) 2026 Kenneth Stott
# Canary: 5d7e2a91-3c4b-4f60-9e18-b2a7c6d40f53
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Prometheus server as a built-in code source (REQ-2491, REQ-2267), served by Provisa's Rust
worker (rust/connectors/src/prometheus.rs), which is given what it serves as data.

THE SOURCE. Its form is unchanged: the server URL (``mapping.url``, else ``host`` as a URL, else
``http://host:port``, :func:`provisa.prometheus.source.endpoint_url`), its bearer token the
source's password, a reference to the vault or the environment.

:func:`write_code` writes the code's configuration (``prometheus_source.json``): the server, the
token as the declared secret it is read from at each call, never its value
(provisa/codesource/credentials.py), and the tables. The tables are the metrics the server knows,
read at the save with the source's token (:func:`discover`): one table a metric, typed as
:func:`provisa.prometheus.fetch.metric_columns` types it, from its series' labels and its metadata
type; and each ``mapping.tables`` entry (the type's mapping DSL, REQ-251, and a defined table,
REQ-2234), its metric, value column, range and label columns as the entry names them.

THE READS. A read's filters (its read context, REQ-2100) are compiled by :func:`compiled_read`
into the ``query_range`` call the worker makes: the table's metric over its range ending now,
stepped as the Python client steps it (:func:`provisa.prometheus.fetch.range_window`), with each
filter on a label sent as a label matcher of the PromQL (eq, ne, in, like) and each bound on the
timestamp narrowing the range to the points of that same grid, so every sample read is one the
Python client reads. Every part is a hint: the engine applies the statement to the rows in any
case, so what is not sent (a bound on the value, the order, the limit) is applied there.
"""

# Requirements: REQ-2491, REQ-2267, REQ-1689, REQ-251
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from provisa.prometheus.fetch import range_window, table_metric
from provisa.prometheus.source import discover_schema

if TYPE_CHECKING:
    from provisa.codesource.manifest import Manifest
    from provisa.codesource.worker import HostCommand

#: The code's configuration: all a source's code directory holds.
CONFIG_FILE = "prometheus_source.json"
#: The fields the configuration gives; :func:`load_config` refuses one without any by name.
CONFIG_FIELDS = ("server", "token", "tables")
#: The context keys every read context gives (codehost.residual.read_context).
CONTEXT_KEYS = ("filters", "order_by", "limit", "columns")
#: Every table's column of a sample's time.
TIMESTAMP = "timestamp"
#: A metric name PromQL takes a label matcher after; another metric is an expression, sent as is.
_METRIC_NAME = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")
#: A label name a matcher can name.
_LABEL_NAME = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
#: What RE2 (Prometheus's regular expressions) reads as other than itself.
_REGEX_SPECIAL = frozenset("\\.+*?()|[]{}^$")
#: Any one character, a newline too.
_ANY = "(?s:.)"
#: The most text a read's matchers are sent as: a longer one (a long IN list) is left to the
#: engine, so the call stays within what a server takes in a URL.
_MATCHERS_MOST = 8192
#: The bounds on the timestamp a read narrows its range by.
_LOWER = frozenset({"gt", "gte", "eq"})
_UPPER = frozenset({"lt", "lte", "eq"})


class ConfigRefused(ValueError):
    """The Prometheus code source's configuration lacks a field it must give, or the server
    refused to say what it holds."""


# -- the source -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Server:
    """Where a Prometheus source is reached: its URL (no trailing slash) and its bearer token's
    reference, None where it gives none."""

    url: str
    token: str | None


def server(url: str, token: str | None) -> Server:
    """The server of a source: its URL, and its password as its bearer token (an empty password
    is none, as the Python client takes it)."""
    return Server(url=url.rstrip("/"), token=token if token else None)


def _held_token(found: Server) -> tuple[dict | None, dict[str, str]]:
    from provisa.codesource.credentials import held_as_reference

    if found.token is None:
        return None, {}
    return held_as_reference(
        {"type": "bearer", "token": found.token}, "token", f"the Prometheus source at {found.url}"
    )


def declared_secrets(found: Server) -> dict[str, str]:
    """REQ-2267: the ``secrets`` the source's mapping declares for its token, the reference as
    configured; refused by name when the token is not a reference."""
    return _held_token(found)[1]


# -- the tables -----------------------------------------------------------------------------------


def _answer_data(body: dict) -> Any:
    if body["status"] != "success":
        raise ConfigRefused(f"Prometheus API error: {body.get('errorType')}: {body.get('error')}")
    return body["data"]


def _metric_type(metadata: dict, metric: str) -> str:
    """A metric's type as ``fetch.metric_columns`` reads it: its first metadata entry's, a
    metric the server keeps no metadata for being a gauge (REQ-1689, as that reader types it)."""
    if metadata.get(metric):
        return metadata[metric][0]["type"]
    return "gauge"


def tables_of(series: list[dict], metadata: dict, mapping: dict) -> dict[str, dict]:
    """The tables of a server whose series are ``series`` (``/api/v1/series``) and whose metrics'
    metadata is ``metadata`` (``/api/v1/metadata``): each metric a table typed as
    ``fetch.metric_columns`` types it, and each ``mapping.tables`` entry as it names its metric,
    value column, range and label columns (its metric's labels where it names none). An entry's
    name prevails over a metric's."""
    labels: dict[str, set[str]] = {}
    for one in series:
        labels.setdefault(one["__name__"], set()).update(k for k in one if k != "__name__")
    tables: dict[str, dict] = {}
    for metric, named in labels.items():
        columns = discover_schema(
            {"labels": sorted(named), "type": _metric_type(metadata, metric)}, metric
        )
        metric_, value_column, spec = table_metric({}, metric)
        tables[metric] = {
            "metric": metric_,
            "value_column": value_column,
            "range": spec,
            # A label discover_schema adds again (a histogram's le, a summary's quantile) is once.
            "labels": list(
                dict.fromkeys(c["name"] for c in columns if c["name"] not in ("timestamp", "value"))
            ),
        }
    declared: dict[str, dict] = {}
    for entry in mapping["tables"] if "tables" in mapping else []:
        metric, value_column, spec = table_metric(mapping, entry["name"])
        if "labels_as_columns" in entry:
            kept = list(entry["labels_as_columns"])
        elif metric in tables:
            kept = list(tables[metric]["labels"])
        else:
            kept = []
        declared[entry["name"]] = {
            "metric": metric,
            "value_column": value_column,
            "range": spec,
            "labels": kept,
        }
    return dict(sorted({**tables, **declared}.items()))


async def discover(found: Server, token: str | None, mapping: dict) -> dict[str, dict]:
    """The source's tables (:func:`tables_of`), the server's series and metadata read with its
    token (``token``: its value, read now): every series of every metric, and every metric's
    metadata, two calls in all."""
    import httpx

    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient(base_url=found.url, headers=headers, timeout=60) as client:
        series = await client.get("/api/v1/series", params={"match[]": '{__name__=~".+"}'})
        series.raise_for_status()
        metadata = await client.get("/api/v1/metadata")
        metadata.raise_for_status()
    return tables_of(_answer_data(series.json()), _answer_data(metadata.json()), mapping)


def configuration(found: Server, tables: dict[str, dict]) -> dict:
    """The code's configuration: the server, the token as configured (its reference, None where
    the source gives none) and the tables."""
    return {"server": found.url, "token": found.token, "tables": tables}


def _checked(config: dict) -> dict:
    missing = [f for f in CONFIG_FIELDS if f not in config]
    if missing:
        raise ConfigRefused(
            f"the Prometheus code source's configuration lacks {', '.join(missing)}"
        )
    return config


def write_code(code_dir: Path, config: dict) -> Path:
    """The code source's code in ``code_dir``: ``config``, which Provisa's Rust worker serves the
    source from. Its token is written as the declared secret it is read from, never as a value or
    a reference."""
    _checked(config)
    held, _ = _held_token(server(config["server"], config["token"]))
    written = dict(config)
    if held is not None:
        written["token"] = held["token"]
    code_dir.mkdir(parents=True, exist_ok=True)
    (code_dir / CONFIG_FILE).write_text(json.dumps(written, sort_keys=True))
    return code_dir


def load_config(code_dir: Path) -> dict:
    """The configuration :func:`write_code` wrote in ``code_dir``."""
    return _checked(json.loads((code_dir / CONFIG_FILE).read_text()))


# -- the declarations -----------------------------------------------------------------------------


def columns_of(table: dict) -> list[tuple[str, dict]]:
    """A table's columns in their order, each with the kind it is declared as: the timestamp, the
    value, then each label."""
    return [
        (TIMESTAMP, {"kind": "date"}),
        (table["value_column"], {"kind": "number"}),
        *((label, {"kind": "string"}) for label in table["labels"]),
    ]


def declarations(config: dict) -> dict:
    """What the code declares: each table a function taking its read context, its rows typed as
    the Python client types them, each value nullable."""
    context = {
        "name": "context",
        "optional": False,
        "rest": False,
        "type": {"kind": "ref", "name": "ReadContext"},
    }
    types: dict[str, dict] = {}
    exports: list[dict] = []
    for name, table in config["tables"].items():
        row = f"{name}_row"
        types[row] = {
            "name": row,
            "fields": [
                {
                    "name": column,
                    "optional": False,
                    "default": False,
                    "type": {"kind": "union", "members": [kind, {"kind": "null"}]},
                    "description": "",
                }
                for column, kind in columns_of(table)
            ],
        }
        exports.append(
            {
                "name": name,
                "tags": ["table"],
                "tag_arguments": [],
                "description": f"{table['metric']} over {table['range']}",
                "signatures": [
                    {
                        "parameters": [context],
                        "returns": {"kind": "array", "element": {"kind": "ref", "name": row}},
                    }
                ],
                "handler": "serve_table",
            }
        )
    return {
        "exports": exports,
        "types": dict(sorted(types.items())),
        "relationships": [],
        "diagnostics": [],
    }


def operations(config: dict) -> dict:
    """What the worker serves the source from: the server, the token as the declared secret it is
    read from, and each table's value column."""
    from provisa.core.demo_bundles import running_provisa

    return {
        "type": "prometheus",
        "server": config["server"],
        "token": config["token"],
        "user_agent": f"Provisa/{running_provisa()} (https://provisa.dev)",
        "tables": {
            name: {"value_column": table["value_column"]}
            for name, table in config["tables"].items()
        },
    }


# -- the reads ------------------------------------------------------------------------------------


def _string(text: str) -> str:
    """``text`` as a PromQL string."""
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


def _quoted(text: str) -> str:
    """``text`` as an RE2 pattern matching it alone."""
    return "".join(f"\\{c}" if c in _REGEX_SPECIAL else c for c in text)


def _like_pattern(pattern: str) -> str:
    """A LIKE pattern (PostgreSQL's, its escape a backslash) as the RE2 pattern it matches."""
    out: list[str] = []
    at = 0
    while at < len(pattern):
        c = pattern[at]
        if c == "\\" and at + 1 < len(pattern):
            at += 1
            out.append(_quoted(pattern[at]))
        elif c == "%":
            out.append(f"{_ANY}*")
        elif c == "_":
            out.append(_ANY)
        else:
            out.append(_quoted(c))
        at += 1
    return "".join(out)


def _matcher(label: str, op: str, value: Any) -> str | None:
    """The label matcher a filter on ``label`` is sent as; None where PromQL has none for it (a
    range comparison, a value that is not text)."""
    if not _LABEL_NAME.match(label):
        return None
    if op in ("eq", "ne") and isinstance(value, str):
        return f"{label}{'=' if op == 'eq' else '!='}{_string(value)}"
    if op == "in" and value and all(isinstance(v, str) for v in value):
        return f"{label}=~{_string('|'.join(_quoted(v) for v in value))}"
    if op == "like" and isinstance(value, str):
        return f"{label}=~{_string(_like_pattern(value))}"
    return None


def promql(metric: str, matchers: list[str]) -> str:
    """The query of ``metric`` with ``matchers``: a metric that is an expression is sent as it is."""
    if not matchers or not _METRIC_NAME.match(metric):
        return metric
    return f"{metric}{{{','.join(matchers)}}}"


def _epoch(value: Any) -> float | None:
    """A timestamp bound as epoch seconds: a time without a zone is a UTC wall time; None for a
    value that is no time."""
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.timestamp()


def _milliseconds(seconds: float) -> int:
    """``seconds`` as the instant Prometheus reads it at: to the millisecond, rounded."""
    whole = math.floor(seconds)
    return whole * 1000 + round((seconds - whole) * 1000)


def _written(milliseconds: int) -> str:
    return f"{milliseconds // 1000}.{milliseconds % 1000:03d}"


def _narrowed(
    start: float, end: float, step: int, lower: float | None, upper: float | None
) -> tuple[str, str] | None:
    """The range of the grid ``start`` + k * ``step`` (as Prometheus steps it, from ``start`` to
    the millisecond) within ``lower`` .. ``upper`` and ``start`` .. ``end``; None when no point of
    it is."""
    first = _milliseconds(start)
    stride = step * 1000
    last_k = (_milliseconds(end) - first) // stride
    low_k = 0 if lower is None else max(0, math.ceil((_milliseconds(lower) - first) / stride))
    high_k = last_k if upper is None else min(last_k, (_milliseconds(upper) - first) // stride)
    if low_k > high_k:
        return None
    return _written(first + low_k * stride), _written(first + high_k * stride)


def clock() -> float:
    """Now, in epoch seconds: where a read's range ends."""
    return datetime.now(UTC).timestamp()


class ReadRefused(ValueError):
    """A read the ``query_range`` call cannot be compiled from: named, never read whole."""


def compiled_read(config: dict, export: str, context: dict | None, now: float) -> dict:
    """REQ-2491 (3): the ``query_range`` call reading ``export``'s rows as ``context`` (its read
    context) asks, its range ending at ``now``: its PromQL with each label filter a matcher, and
    its start, end and step. ``{"query": None}`` when the timestamp bounds leave no point of the
    range."""
    from provisa.codesource.worker import decode

    if context is None or any(k not in context for k in CONTEXT_KEYS):
        raise ReadRefused(
            f"{export}: a Prometheus table is read with its read context, not {context!r}"
        )
    if export not in config["tables"]:
        raise ReadRefused(f"the code has no function {export}")
    table = config["tables"][export]
    start, end, step = range_window(table["range"], now)
    labels = set(table["labels"])
    matchers: list[str] = []
    lower: float | None = None
    upper: float | None = None
    for given in context["filters"]:
        column, op, value = given["column"], given["op"], decode(given["value"])
        if column in labels:
            found = _matcher(column, op, value)
            if found is not None and len(",".join([*matchers, found])) <= _MATCHERS_MOST:
                matchers.append(found)
        elif column == TIMESTAMP:
            at = _epoch(value)
            if at is None:
                continue  # a bound that is no time is the engine's to apply
            if op in _LOWER:
                lower = at if lower is None else max(lower, at)
            if op in _UPPER:
                upper = at if upper is None else min(upper, at)
    query = promql(table["metric"], matchers)
    if lower is None and upper is None:
        # The window as the Python client sends it (provisa.prometheus.fetch), written as it is.
        return {"query": query, "start": str(start), "end": str(end), "step": str(step)}
    window = _narrowed(start, end, step, lower, upper)
    if window is None:
        return {"query": None}
    return {"query": query, "start": window[0], "end": window[1], "step": str(step)}


@dataclass(frozen=True)
class PrometheusCode:
    """One Prometheus source's code: the configuration :func:`write_code` wrote."""

    config: dict

    @classmethod
    def load(cls, directory: Path) -> PrometheusCode:
        return cls(load_config(directory))

    def declarations(self) -> dict:
        return declarations(self.config)

    def manifest(self) -> Manifest:
        """Its tables; refused with every problem by name."""
        from provisa.codesource.manifest import PYTHON_RULES, read_manifest

        return read_manifest(self.declarations(), PYTHON_RULES)

    def operations(self) -> dict:
        return operations(self.config)

    def read_context(self, export: str, context: dict | None) -> dict:
        """The read context the worker is given: ``context`` with its compiled call."""
        call = compiled_read(self.config, export, context, clock())
        assert context is not None  # compiled_read refuses a read with none
        return {**context, "range_read": call}

    def host_command(self, directory: Path, manifest: Manifest) -> HostCommand:
        """How Provisa's Rust worker serves the code ``directory`` holds, each read's call
        compiled here."""
        import dataclasses

        from provisa.codesource.connectors import connector_command

        command = connector_command(directory, self.operations(), manifest)
        return dataclasses.replace(command, reads=self.read_context)
