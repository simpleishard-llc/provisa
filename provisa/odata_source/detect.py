# Copyright (c) 2026 Kenneth Stott
# Canary: fe2bbdee-c41b-4857-a4bd-37b23689b836
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Detect, from an OData source's form (REQ-2192): small real requests per table against the
service, through the same URI interpreter (provisa/odata_source/uri.py) and the same request and
response handling as a read (provisa/odata_source/reader.py). It runs only from the button and
saves nothing.

Each table's checks, every request bounded by ``$top=1`` except the paging one:

- ``top``: ``$top=1`` answers at most one row.
- ``skip``: ``$top=1&$skip=1`` answers a row other than the first (a table of fewer than two rows
  cannot show it, and says so).
- ``select``: ``$select`` of one column answers no other column.
- ``orderby``: ``$orderby`` of the key ascending and descending answer different first rows (a
  table of fewer than two rows cannot show it, and says so).
- ``count``: the inline count (V4 ``$count=true``, V2 ``$inlinecount=allpages``) is answered.
- ``filter``, per column of a type a filter can be written for: ``<column> ne <the first row's
  value>`` answers no row holding that value, so a service that ignores the filter fails it.
- ``nextlink``: a read of the key column alone returns the service's next-page link, so the
  service pages itself (a service that answers every row in one page does not).

A failed check carries the service's own error text, or what it answered instead. The checks give
the table's capability settings (code_source.py): the columns whose filter passed, and ``top``
and ``skip``. Paging works when the service pages itself or takes both ``$top`` and ``$skip``.
"""

# Requirements: REQ-2192
from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from provisa.odata_source.metadata import V4_VERSIONS
from provisa.odata_source.reader import (
    FILTERABLE_TYPES,
    Capability,
    ODataError,
    _page,
    _query,
    literal,
    value_of,
)
from provisa.odata_source.uri import Interpreted, TableDef

#: The checks a table gets, in the order the form lists them.
CHECKS = ("filter", "orderby", "top", "skip", "count", "select", "nextlink")


@dataclass(frozen=True)
class Check:
    """One check's outcome: ``column`` names the column a filter check is on (None otherwise);
    ``reason`` why it failed (empty when it passed)."""

    capability: str
    column: str | None
    passed: bool
    reason: str


@dataclass(frozen=True)
class TableDetection:
    table: str
    checks: tuple[Check, ...]
    capability: Capability  # the settings the checks give

    @property
    def paging(self) -> bool:
        """Whether the table pages: by the service's next-page link, or by $top and $skip."""
        pages_itself = any(c.capability == "nextlink" and c.passed for c in self.checks)
        return pages_itself or (self.capability.top and self.capability.skip)


#: GET a URL: its status and its body (parsed JSON, or the text when it is not JSON).
Get = Callable[[str], Awaitable[tuple[int, Any]]]


def _error_text(status: int, body: Any) -> str:
    """The service's own error message, as the reader reads it."""
    try:
        message = body["error"]["message"]
        if isinstance(message, dict):  # V2: {"lang": ..., "value": ...}
            message = message["value"]
    except (KeyError, TypeError):
        message = body
    return f"the service answered {status}: {message}"


def _data(entity: dict) -> set[str]:
    """An entity's properties, without the annotations the service adds."""
    return {k for k in entity if not k.startswith("@") and not k.startswith("__")}


class _Prober:
    def __init__(self, root: str, table: TableDef, v2: bool, get: Get) -> None:
        self.url = f"{root}/{table.path}"
        self.table = table
        self.v2 = v2
        self.get = get

    async def ask(self, options: list[tuple[str, str]]) -> tuple[list | None, Any, str]:
        """The rows one request answers and its body, or None and why it failed."""
        fixed = self.table.fixed_filter
        if fixed:
            given = [v for k, v in options if k == "$filter"]
            options = [(k, v) for k, v in options if k != "$filter"]
            conditions = [f"({fixed})", *given]
            options.append(("$filter", " and ".join(conditions)))
        status, body = await self.get(f"{self.url}?{_query(tuple(options))}")
        if status >= 400:
            return None, body, _error_text(status, body)
        try:
            page, _ = _page(body, self.v2, self.table.name)
        except (ODataError, AttributeError) as refused:
            return None, body, str(refused)
        return page, body, ""


def _next_link(body: Any, v2: bool) -> str | None:
    if v2:
        d = body.get("d") if isinstance(body, dict) else None
        return d.get("__next") if isinstance(d, dict) else None
    return body.get("@odata.nextLink") if isinstance(body, dict) else None


def _inline_count(body: Any, v2: bool) -> Any:
    if v2:
        d = body.get("d") if isinstance(body, dict) else None
        return d.get("__count") if isinstance(d, dict) else None
    return body.get("@odata.count") if isinstance(body, dict) else None


async def detect_table(root: str, table: TableDef, v2: bool, get: Get) -> TableDetection:
    """The checks of one table (see the module's docstring)."""
    probe = _Prober(root, table, v2, get)
    edm = {c.name: c.type for c in table.columns}
    order_column = table.key[0] if table.key else table.columns[0].name
    checks: list[Check] = []

    first, _, why = await probe.ask([("$top", "1")])
    if first is None:
        checks.append(Check("top", None, False, why))
    elif len(first) > 1:
        checks.append(Check("top", None, False, f"$top=1 answered {len(first)} rows"))
    else:
        checks.append(Check("top", None, True, ""))
    head = first[0] if first else None

    second, _, why = await probe.ask([("$top", "1"), ("$skip", "1")])
    if second is None:
        checks.append(Check("skip", None, False, why))
    elif head is None or not second:
        checks.append(Check("skip", None, False, "the table has fewer than two rows to test on"))
    elif second[0] == head:
        checks.append(Check("skip", None, False, "$skip=1 answered the first row again"))
    else:
        checks.append(Check("skip", None, True, ""))
    many = bool(second)  # the table holds a second row

    rows, _, why = await probe.ask([("$select", order_column), ("$top", "1")])
    if rows is None:
        checks.append(Check("select", None, False, why))
    elif rows and _data(rows[0]) - {order_column}:
        extra = ", ".join(sorted(_data(rows[0]) - {order_column}))
        checks.append(Check("select", None, False, f"$select={order_column} also answered {extra}"))
    else:
        checks.append(Check("select", None, True, ""))

    checks.append(await _orderby_check(probe, order_column, many))

    count_option = ("$inlinecount", "allpages") if v2 else ("$count", "true")
    rows, body, why = await probe.ask([count_option, ("$top", "1")])
    if rows is None:
        checks.append(Check("count", None, False, why))
    elif _inline_count(body, v2) is None:
        checks.append(Check("count", None, False, f"{count_option[0]} answered no count"))
    else:
        checks.append(Check("count", None, True, ""))

    filterable: set[str] = set()
    for column in table.columns:
        if column.type not in FILTERABLE_TYPES:
            continue
        check = await _filter_check(probe, column.name, edm[column.name], head, v2)
        checks.append(check)
        if check.passed:
            filterable.add(column.name)

    rows, body, why = await probe.ask([("$select", order_column)])
    if rows is None:
        checks.append(Check("nextlink", None, False, why))
    elif _next_link(body, v2) is None:
        checks.append(
            Check("nextlink", None, False, f"the service answered all {len(rows)} rows in one page")
        )
    else:
        checks.append(Check("nextlink", None, True, ""))

    passed = {c.capability for c in checks if c.passed}
    return TableDetection(
        table.name,
        tuple(checks),
        Capability(frozenset(filterable), "top" in passed, "skip" in passed),
    )


async def _orderby_check(probe: _Prober, column: str, many: bool) -> Check:
    """``$orderby`` of ``column`` ascending and descending answer different first rows."""
    ascending, _, why = await probe.ask([("$orderby", f"{column} asc"), ("$top", "1")])
    if ascending is None:
        return Check("orderby", None, False, why)
    descending, _, why = await probe.ask([("$orderby", f"{column} desc"), ("$top", "1")])
    if descending is None:
        return Check("orderby", None, False, why)
    if not many:
        return Check("orderby", None, False, "the table has fewer than two rows to test on")
    if ascending[:1] == descending[:1]:
        return Check("orderby", None, False, f"$orderby={column} desc answered the same row")
    return Check("orderby", None, True, "")


async def _filter_check(
    probe: _Prober, column: str, edm: str, head: dict | None, v2: bool
) -> Check:
    """``column ne <the first row's value>``: no answered row may hold that value."""
    raw = None if head is None else head.get(column)
    written = literal(edm, raw, v2=v2)
    if written is None:
        return Check("filter", column, False, f"{raw!r} cannot be written as an OData literal")
    rows, _, why = await probe.ask([("$filter", f"{column} ne {written}"), ("$top", "1")])
    if rows is None:
        return Check("filter", column, False, why)
    want = value_of(edm, raw)
    if rows and value_of(edm, rows[0].get(column)) == want:
        return Check("filter", column, False, f"$filter={column} ne {written} was not applied")
    return Check("filter", column, True, "")


async def detect(interpreted: Interpreted, get: Get) -> list[TableDetection]:
    """Every offered table's checks."""
    v2 = interpreted.metadata.version not in V4_VERSIONS
    return [await detect_table(interpreted.root, t, v2, get) for t in interpreted.tables]


async def detect_uri(
    uri: str, auth: dict | None, params: tuple[tuple[str, str], ...]
) -> tuple[str, list[TableDetection]]:
    """``uri`` interpreted and every table it offers checked, ``auth`` (its credential read
    now) and the source's query parameters (a brand's) on every request: the service's version
    and the detections."""
    import httpx

    from provisa.odata_source.auth import auth_headers
    from provisa.odata_source.code_source import interpret
    from provisa.odata_source.reader import with_params
    from provisa.security.redirects import credential_hooks

    interpreted = await interpret(uri, auth, params)
    v2 = interpreted.metadata.version not in V4_VERSIONS
    version = {"MaxDataServiceVersion": "2.0"} if v2 else {"OData-MaxVersion": "4.0"}
    headers = {"Accept": "application/json", **version, **auth_headers(auth)}
    hooks = credential_hooks(uri, headers, {}, sync=False)
    async with httpx.AsyncClient(timeout=30.0, follow_redirects=True, event_hooks=hooks) as client:

        async def _get(url: str) -> tuple[int, Any]:
            resp = await client.get(with_params(url, params), headers=headers)
            try:
                return resp.status_code, resp.json()
            except ValueError:  # an error page that is not JSON: its text is the reason
                return resp.status_code, resp.text

        return interpreted.metadata.version, await detect(interpreted, _get)
