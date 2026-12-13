# Copyright (c) 2026 Kenneth Stott
# Canary: c0fb6397-e7ff-46b8-b1a3-2177987cbbd3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The defaults in which Provisa and Hasura do different work or answer differently, read from both
as they ship and tested, not assumed (REQ-2396, REQ-2404: like for like by flags).

``probes`` reads every behaviour of ``FLAGS`` from one product by asking it: a table of one column
of each type, a role with no right past reading, the PostgreSQL log and the counters of the trace
receiver. It is read from both as shipped (no setting of ours), and from Provisa again with the
settings of ``FLAGS`` on. A flag that still differs has no setting that makes the two match.
"""

# Requirements: REQ-2396, REQ-2404

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

import competitor_check as cc
import competitor_volume as cv
import configurations as cf
import nested_forms as nf
import statements as st

if TYPE_CHECKING:
    import competitor_stack as cs

TABLE = "bench_types"
ROWS = 150
# A role that may read the table and nothing more; the administrator may not read ``HIDDEN``.
READER, HIDDEN = "types_reader", "hidden"
NO_SETTING = "NO SETTING EXISTS"


@dataclass(frozen=True)
class Typed:
    """A column whose spelling in an answer is compared: its types and the value of row 1."""

    name: str
    sql_type: str
    provisa_type: str
    value: str


COLUMNS = (
    Typed("id", "integer", "integer", "1"),
    Typed("big", "bigint", "bigint", "9007199254740993"),
    Typed("money", "numeric(10,2)", "numeric(10,2)", "12.30"),
    Typed("ratio", "double precision", "double", "0.1"),
    Typed("day", "date", "date", "'2024-01-31'"),
    Typed("at", "timestamp", "timestamp", "'2024-01-31 08:05:09.5'"),
    Typed("at_zone", "timestamptz", "timestamptz", "'2024-01-31 08:05:09.5+02'"),
    Typed("doc", "jsonb", "jsonb", """'{"b": 1, "a": [1, 2]}'"""),
    Typed(HIDDEN, "text", "text", "'kept'"),
)


def table_sql() -> str:
    columns = ", ".join(f"{c.name} {c.sql_type}" for c in COLUMNS)
    values = ", ".join(c.value for c in COLUMNS[1:])
    return (
        f"DROP TABLE IF EXISTS {TABLE}; CREATE TABLE {TABLE} ({columns}, PRIMARY KEY (id)); "
        f"INSERT INTO {TABLE} SELECT n, {values} FROM generate_series(1, {ROWS}) n; "
        f"ANALYZE {TABLE}"
    )


def declare_provisa(config: dict[str, Any]) -> None:
    trips = next(t for t in config["tables"] if t["table"] == "taxi_trips")
    everyone = trips["columns"][0]["visible_to"]
    config["tables"].append(
        {
            "source_id": cc.PROVISA_SOURCE,
            "domain_id": trips["domain_id"],
            "schema": "public",
            "table": TABLE,
            "description": "One column of each type",
            "replicate": -1,
            "columns": [
                {
                    "name": c.name,
                    "data_type": c.provisa_type,
                    "visible_to": [READER] if c.name == HIDDEN else [*everyone, READER],
                }
                | ({"is_primary_key": True} if c.name == "id" else {})
                for c in COLUMNS
            ],
        }
    )
    reader = {
        "id": READER,
        "description": "Reads the types table, with no right past reading.",
        "capabilities": ["usage"],
        "domain_access": [trips["domain_id"]],
    }
    config["roles"] = [*config["roles"], reader]


def declare_hasura(metadata: dict[str, Any]) -> None:
    granted = {"columns": [c.name for c in COLUMNS], "filter": {}}
    metadata["sources"][0]["tables"].append(
        {
            "table": {"schema": "public", "name": TABLE},
            "select_permissions": [{"role": READER, "permission": granted}],
        }
    )


# --------------------------------------------------------------------------------------------
# The flags
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Setting:
    """A Provisa setting: its key in the settings registry, and the environment that sets it."""

    key: str
    env: Mapping[str, str]


@dataclass(frozen=True)
class Flag:
    """A behaviour the two may differ in: the probe that reads it, and the Provisa setting that
    makes it Hasura's, when the product declares one. ``note`` is what the table says beside it."""

    name: str
    probe: str
    setting: Setting | None = None
    note: str = ""


ROW_LIMIT = Setting("limits.default_row_limit", {"PROVISA_DEFAULT_ROW_LIMIT": "1000000"})
FLAGS = (
    Flag(
        "Audit log", "query_log", Setting("audit.query_log", {"PROVISA_AUDIT_QUERY_LOG": "false"})
    ),
    Flag(
        "Tracing",
        "traces",
        Setting("", {"OTEL_SDK_DISABLED": "true"}),
        "OpenTelemetry's own variable, not a Provisa setting",
    ),
    Flag(
        "Decimal", "money", Setting("responses.exact_decimals", {"PROVISA_EXACT_DECIMALS": "false"})
    ),
    Flag("Bigint", "big"),
    Flag("Double", "ratio"),
    Flag("Date", "day"),
    Flag("Timestamp", "at"),
    Flag("Timestamp with time zone", "at_zone"),
    Flag("JSON value", "doc"),
    Flag(
        "Row limit of a request that asks for none",
        "rows_unlimited",
        ROW_LIMIT,
        f"a role without full_results, on a table of {ROWS} rows",
    ),
    Flag(
        "Row limit of a nested read whose children have one and whose parents ask for none",
        "parents_unlimited",
        ROW_LIMIT,
        "the unrestricted caller, every zone with its first 8 trips",
    ),
    Flag("Access checks of the unrestricted caller", "admin_hidden_column"),
    Flag("Response cache", "second_answer"),
    Flag("Compression when the client accepts gzip", "encoding"),
    Flag("Connection of the client kept open", "keep_alive"),
    Flag("Statements prepared by name", "prepared"),
    Flag("Statements a request sends PostgreSQL", "statement_count"),
)


def declared_settings() -> set[str]:
    """The keys of the product's settings registry."""
    from provisa.core import settings_catalog

    return {s.key for s in settings_catalog.DECLARED}


def available(flag: Flag, declared: set[str]) -> Setting | None:
    """The flag's setting when the product under test has it."""
    s = flag.setting
    return s if s is not None and (not s.key or s.key in declared) else None


def matching_environment(declared: set[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for flag in FLAGS:
        setting = available(flag, declared)
        if setting is not None:
            out.update(setting.env)
    return out


def table(
    shipped: Mapping[str, Mapping[str, Any]], matched: Mapping[str, Any], declared: set[str]
) -> list[dict[str, Any]]:
    """A row a flag: what each product does as shipped, the setting, and what Provisa then does."""
    out = []
    for flag in FLAGS:
        provisa, hasura = shipped["provisa"][flag.probe], shipped["hasura"][flag.probe]
        setting, after = available(flag, declared), matched[flag.probe]
        differs = provisa != hasura
        if not differs:
            said = "the same as shipped"
        elif setting is not None and after == hasura:
            said = ", ".join(f"{k}={v}" for k, v in setting.env.items())
        else:
            said = NO_SETTING
        out.append(
            {
                "flag": flag.name,
                "provisa": provisa,
                "hasura": hasura,
                "differs": differs,
                "setting": said,
                "provisa_matched": after,
                "note": flag.note,
            }
        )
    return out


# --------------------------------------------------------------------------------------------
# Reading them
# --------------------------------------------------------------------------------------------


class _Number(str):
    """A JSON number as it was spelled."""


def spelling(value: Any) -> str:
    if isinstance(value, _Number):
        return f"number {value}"
    if isinstance(value, str):
        return f'string "{value}"'
    return f"JSON {json.dumps(_plain(value))}"


def _plain(value: Any) -> Any:
    if isinstance(value, _Number):
        return json.loads(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return [_plain(v) for v in value] if isinstance(value, list) else value


def parsed(answer: bytes) -> Any:
    return json.loads(answer, parse_float=_Number, parse_int=_Number)


def _root(product: str) -> str:
    return f"pb__{cv.camel(TABLE)}" if product == "provisa" else TABLE


def _named(product: str, column: str) -> str:
    return cv.camel(column) if product == "provisa" else column


def _query(product: str, columns: list[str], where_id: int | None) -> dict[str, Any]:
    eq = "eq" if product == "provisa" else "_eq"
    args = f"(where: {{id: {{{eq}: {where_id}}}}})" if where_id is not None else ""
    fields = " ".join(_named(product, c) for c in columns)
    return {"query": f"{{ {_root(product)}{args} {{ {fields} }} }}"}


def _headers(product: str, role: str | None) -> dict[str, str]:
    if role is None:
        return cf.role_headers(product, False)
    if product == "provisa":
        return {"X-Provisa-Role": role}
    return cc.headers_for(product) | {"x-hasura-role": role}


# How long a record of the probes is waited for: an exporter sends what it holds every few seconds.
EVIDENCE_S, PROBES = 20.0, 20


def _changed(read: Callable[[], int], act: Callable[[], Any], wait_s: float = EVIDENCE_S) -> bool:
    """Whether ``read`` goes up within ``wait_s`` of ``PROBES`` of ``act``."""
    before = read()
    for _ in range(PROBES):
        act()
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if read() > before:
            return True
        time.sleep(0.5)
    return False


def probes(stack: cs.Stack, product: str) -> dict[str, Any]:
    """Every behaviour of ``FLAGS`` as ``product``, up alone, has it."""
    url = stack.url(product)
    typed = [c.name for c in COLUMNS if c.name != HIDDEN]
    out: dict[str, Any] = {}
    with httpx.Client(timeout=60.0, headers={"Accept-Encoding": "identity"}) as client:

        def ask(body: Mapping[str, Any], role: str | None = None, **headers: str) -> httpx.Response:
            return client.post(url, json=dict(body), headers=_headers(product, role) | headers)

        def rows(body: Mapping[str, Any], role: str | None = None) -> list[dict[str, Any]]:
            resp = ask(body, role)
            data = parsed(resp.content)
            if resp.status_code != 200 or "errors" in data:
                raise RuntimeError(f"{product}: {resp.text[:600]} to {body}")
            return data["data"][_root(product)]

        one = _query(product, typed, 1)
        (row,) = rows(one)
        for c in COLUMNS:
            if c.name in typed:
                out[c.name] = spelling(row[_named(product, c.name)])

        out["rows_unlimited"] = len(rows(_query(product, ["id"], None), READER))
        zones = nf.spelled(product, nf.KINDS["zones_few"], {"n": 8}, True)
        answer = ask(zones).json()["data"]
        out["parents_unlimited"] = len(answer[nf.NAMES[product]["zones"]])
        refused = "errors" in ask(_query(product, [HIDDEN], 1)).json()
        out["admin_hidden_column"] = "refused" if refused else "answered: no check applies"

        only_ratio = _query(product, ["ratio"], 2)
        rows(only_ratio), rows(only_ratio)
        stack.execute(f"UPDATE {TABLE} SET ratio = ratio + 1 WHERE id = 2")
        (after,) = rows(only_ratio)
        read_again = float(after["ratio"]) > 1
        out["second_answer"] = "read again" if read_again else "from a cache"

        large = ask(_query(product, typed, None), READER, **{"Accept-Encoding": "gzip"})
        out["encoding"] = large.headers.get("content-encoding", "none")

        log = st.Log(stack.container("postgresql"), stack.dsn)
        ran = log.of(lambda: rows(one) and None)
        out["prepared"] = "yes" if all(s.named for s in ran) else "no"
        out["statement_count"] = len(ran)
        out["statements"] = [s.sql for s in ran]

        out["query_log"] = _on(_changed(lambda: stack.queries_logged(product), lambda: ask(one)))
        out["traces"] = _on(_changed(stack.traces_received, lambda: ask(one)))
    out["keep_alive"] = _keep_alive(url, one, _headers(product, None))
    return out


def _on(is_on: bool) -> str:
    return "on" if is_on else "off"


def _keep_alive(url: str, body: Mapping[str, Any], headers: Mapping[str, str]) -> str:
    """Whether a second request is answered on the same connection."""
    import http.client

    at = urlsplit(url)
    conn = http.client.HTTPConnection(str(at.hostname), at.port, timeout=60)
    sockets = []
    for _ in range(2):
        conn.request(
            "POST", at.path, json.dumps(dict(body)), {"Content-Type": "application/json", **headers}
        )
        sockets.append(conn.sock)
        conn.getresponse().read()
    kept = conn.sock is not None and sockets[0] is sockets[1]
    conn.close()
    return "yes" if kept else "no"
