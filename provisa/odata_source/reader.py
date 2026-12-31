# Copyright (c) 2026 Kenneth Stott
# Canary: 73a9ad66-f5ad-4190-b942-348a19eba28e
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An OData table's read (REQ-2192): the URI written per read, as the remote GraphQL source writes
its query, from the table's definition, its capability settings and what the read asks (its
provisa_services.ReadContext).

- The read's columns become ``$select``.
- Its filters on the columns the settings mark filterable become ``$filter`` (with the table's own
  condition, when its URI states one); a filter on another column, or one OData cannot state, is
  not sent.
- Its limit becomes ``$top`` only when every filter was sent and the read asks no order (the
  read-context rule: a function that applies the limit applies every filter and the order first),
  and only where the service takes ``$top``.
- Paging is the service's ``@odata.nextLink`` wherever it gives one, else ``$skip`` where the
  service takes it.
- OData V2 (``v2``) differs in what is written and read, not in what is sent: its literals carry
  their type (``datetime'...'``, ``10.5M``, ``5L``, ``guid'...'``), a contains is
  ``substringof``, its page is ``d.results`` (or ``d`` itself, V1's JSON), its next page
  ``d.__next``, its ``Edm.DateTime`` values ``/Date(ms)/``, and its error message an object.
- The query parameters every request of the source carries (``params``: a brand's, SAP's
  ``sap-client``; none for a plain source) are on each request, a next page's link included.
- A read follows at most the source's ``max_pages`` pages (a setting, code_source.py). One that
  reaches it with more to read is refused by name (:class:`ReadBoundReached`), never cut: the
  statement's filters and order are applied to every row the read returns, so a cut read would
  answer wrong, not merely short. A read its limit stops within the bound is answered.

The pushed condition stays in the statement and is applied again to the rows (REQ-2138's rule):
Provisa applies the whole statement to what the read returns. So a service that ignores a filter
costs reads and not answers -- a read stops at its limit only once that many rows it read meet
every filter -- and one that errors on a filter fails the query with the service's own error.
"""

# Requirements: REQ-2192, REQ-2138
from __future__ import annotations

import datetime
import decimal
import json
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urljoin

#: Edm types by how their values are read and written.
INTEGER_TYPES = frozenset({"Edm.Int16", "Edm.Int32", "Edm.Int64", "Edm.Byte", "Edm.SByte"})
FLOAT_TYPES = frozenset({"Edm.Double", "Edm.Single"})
TEXT_TYPES = frozenset(
    {"Edm.String", "Edm.Guid", "Edm.TimeOfDay", "Edm.Duration", "Edm.Binary", "Edm.Time"}
)
#: The Edm types read as a timestamp: V4's DateTimeOffset, V2's DateTime and DateTimeOffset.
TIMESTAMP_TYPES = frozenset({"Edm.DateTimeOffset", "Edm.DateTime"})
#: The Edm types a filter's value can be written as a literal of.
FILTERABLE_TYPES = (
    INTEGER_TYPES
    | FLOAT_TYPES
    | frozenset({"Edm.String", "Edm.Guid", "Edm.Decimal", "Edm.Boolean", "Edm.Date"})
    | TIMESTAMP_TYPES
)
_COMPARISON = {"eq": "eq", "ne": "ne", "gt": "gt", "gte": "ge", "lt": "lt", "lte": "le"}
#: V2's JSON date: milliseconds since the epoch (UTC), with an optional offset in minutes.
_V2_DATE = re.compile(r"^/Date\((-?\d+)(?:([+-])(\d{4}))?\)/$")


class ODataError(RuntimeError):
    """The service refused a read: its status and its own message."""


class ReadBoundReached(ODataError):
    """A read followed its ``max_pages`` pages and the service had more (see the module's
    docstring): refused by name, never cut."""

    def __init__(self, table: str, max_pages: int, rows: int) -> None:
        self.params = {"table": table, "max_pages": max_pages, "rows": rows}
        super().__init__(
            f"{table}: the read was refused at max_pages={max_pages} ({rows:,} rows read): the "
            "OData service has more. A read is never cut, since the statement applies its filters "
            "and order to every row; filter on a column the service filters, or raise the "
            "source's max_pages setting."
        )


@dataclass(frozen=True)
class Capability:
    """A table's capability settings (REQ-2192: settings on the source and its tables, kept in
    the model): the columns a filter on is sent as ``$filter``, and whether the service takes
    ``$top`` and ``$skip``."""

    filterable: frozenset[str]
    top: bool
    skip: bool

    def as_setting(self) -> dict:
        return {"filterable": sorted(self.filterable), "top": self.top, "skip": self.skip}

    @classmethod
    def of_setting(cls, setting: dict) -> Capability:
        return cls(frozenset(setting["filterable"]), bool(setting["top"]), bool(setting["skip"]))


# -- values ---------------------------------------------------------------------------------------


def value_of(edm: str, raw: Any) -> Any:
    """A property's JSON value as its Edm type's Python value."""
    if raw is None:
        return None
    if edm in INTEGER_TYPES:
        return int(raw)
    if edm in FLOAT_TYPES:
        return float(raw)
    if edm == "Edm.Decimal":
        return decimal.Decimal(str(raw))
    if edm == "Edm.Boolean":
        return bool(raw)
    if edm in TIMESTAMP_TYPES:
        found = raw if isinstance(raw, datetime.datetime) else _timestamp(raw)
        return found if found.tzinfo else found.replace(tzinfo=datetime.UTC)
    if edm == "Edm.Date":
        if isinstance(raw, datetime.date):
            return raw
        return datetime.date.fromisoformat(raw)
    if edm in TEXT_TYPES:
        return str(raw)
    return raw  # a complex, enum or collection value, as the service wrote it


def _timestamp(raw: str) -> datetime.datetime:
    """A timestamp as the service wrote it: ISO 8601, or V2's ``/Date(ms)/``."""
    found = _V2_DATE.match(raw)
    if found is None:
        return datetime.datetime.fromisoformat(raw)
    ms, sign, minutes = found.groups()
    tz = datetime.UTC
    if sign is not None:
        offset = datetime.timedelta(minutes=int(minutes))
        tz = datetime.timezone(offset if sign == "+" else -offset)
    return datetime.datetime.fromtimestamp(int(ms) / 1000, tz)


def row_of(columns: tuple[tuple[str, str], ...], entity: dict) -> dict:
    """An entity's columns ``(name, Edm type)`` as a row."""
    return {name: value_of(edm, entity.get(name)) for name, edm in columns}


def literal(edm: str, value: Any, *, v2: bool = False) -> str | None:
    """``value`` as an OData literal of ``edm`` (V4's, or V2's with ``v2``); None when it cannot
    be written as one."""
    if value is None:
        return "null"
    try:
        typed = value_of(edm, value)
    except (TypeError, ValueError, decimal.InvalidOperation):
        return None
    if edm == "Edm.String":
        return "'" + str(typed).replace("'", "''") + "'"
    if edm == "Edm.Boolean":
        return "true" if typed else "false"
    if v2:
        return _v2_literal(edm, typed)
    if edm == "Edm.DateTimeOffset":
        return typed.isoformat().replace("+00:00", "Z")
    if edm == "Edm.Date":
        return typed.isoformat()
    if edm in INTEGER_TYPES or edm in FLOAT_TYPES or edm in ("Edm.Decimal", "Edm.Guid"):
        return str(typed)
    return None


def _v2_literal(edm: str, typed: Any) -> str | None:
    """A typed value (not a string, boolean or null) as V2 writes its literal."""
    if edm == "Edm.DateTime":
        utc = typed.astimezone(datetime.UTC).replace(tzinfo=None)
        return f"datetime'{utc.isoformat()}'"
    if edm == "Edm.DateTimeOffset":
        return "datetimeoffset'" + typed.isoformat().replace("+00:00", "Z") + "'"
    if edm == "Edm.Guid":
        return f"guid'{typed}'"
    if edm == "Edm.Decimal":
        return f"{typed}M"
    if edm == "Edm.Int64":
        return f"{typed}L"
    if edm == "Edm.Single":
        return f"{typed}f"
    if edm in INTEGER_TYPES or edm == "Edm.Double":
        return str(typed)
    return None  # Edm.Date is not a V2 type


def _like(column: str, pattern: Any, v2: bool) -> str | None:
    """A SQL LIKE as startswith, endswith or contains; None for any other pattern."""
    if not isinstance(pattern, str) or "_" in pattern or "\\" in pattern:
        return None
    inner = pattern.strip("%")
    if not inner or "%" in inner:
        return None
    text = "'" + inner.replace("'", "''") + "'"
    starts, ends = pattern.startswith("%"), pattern.endswith("%")
    if starts and ends:
        return f"substringof({text},{column})" if v2 else f"contains({column},{text})"
    if ends:
        return f"startswith({column},{text})"
    if starts:
        return f"endswith({column},{text})"
    return f"{column} eq {text}"


def condition(column: str, edm: str, op: str, value: Any, *, v2: bool = False) -> str | None:
    """One read filter as an OData condition (V4's, or V2's with ``v2``); None when OData cannot
    state it."""
    if edm not in FILTERABLE_TYPES:
        return None
    if op in _COMPARISON:
        written = literal(edm, value, v2=v2)
        if written is None or (written == "null" and op not in ("eq", "ne")):
            return None
        return f"{column} {_COMPARISON[op]} {written}"
    if op == "in":
        if not isinstance(value, list) or not value:
            return None
        written = [literal(edm, v, v2=v2) for v in value]
        if any(w is None or w == "null" for w in written):
            return None
        return "(" + " or ".join(f"{column} eq {w}" for w in written) + ")"
    if op == "like" and edm == "Edm.String":
        return _like(column, value, v2)
    return None


# -- the rows a read keeps counting -----------------------------------------------------------------


def _like_regex(pattern: str) -> re.Pattern:
    out = "".join(".*" if ch == "%" else "." if ch == "_" else re.escape(ch) for ch in pattern)
    return re.compile(out, re.DOTALL)


def meets(row: dict, edm: dict[str, str], filters: list) -> bool:
    """Whether ``row`` certainly meets every one of ``filters`` (each a provisa_services.Filter).
    Any doubt is a no: a row counted short only costs another page."""
    for f in filters:
        have = row.get(f.column)
        try:
            if f.op == "in":
                wanted = [value_of(edm[f.column], v) for v in f.value]
                if have is None or have not in wanted:
                    return False
                continue
            if f.op == "like":
                if not isinstance(have, str) or not _like_regex(f.value).fullmatch(have):
                    return False
                continue
            want = value_of(edm[f.column], f.value)
            if f.op == "eq" and want is None:
                if have is not None:
                    return False
                continue
            if f.op == "ne" and want is None:
                if have is None:
                    return False
                continue
            if have is None or want is None:
                return False
            if not {
                "eq": have == want,
                "ne": have != want,
                "gt": have > want,
                "gte": have >= want,
                "lt": have < want,
                "lte": have <= want,
            }[f.op]:
                return False
        except (TypeError, ValueError, KeyError, decimal.InvalidOperation):
            return False
    return True


# -- the request ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Request:
    """What one read sends: the base URL, its options in order, the filters it sent, and the
    limit it applies (None: it reads every row)."""

    url: str
    options: tuple[tuple[str, str], ...]
    sent: tuple  # the provisa_services.Filter it sent
    limit: int | None
    top: int | None
    #: The source's own query parameters, on every page's request.
    params: tuple[tuple[str, str], ...]


def _query(options: tuple[tuple[str, str], ...]) -> str:
    return "&".join(f"{k}={quote(v, safe=chr(39) + '(),:/')}" for k, v in options)


def with_params(url: str, params: tuple[tuple[str, str], ...]) -> str:
    """``url`` with each of ``params`` it does not carry yet appended (a next page's link the
    service wrote without a brand's parameter)."""
    from urllib.parse import parse_qsl, urlsplit

    have = {k for k, _ in parse_qsl(urlsplit(url).query, keep_blank_values=True)}
    missing = tuple((k, v) for k, v in params if k not in have)
    if not missing:
        return url
    return f"{url}{'&' if urlsplit(url).query else '?'}{_query(missing)}"


def plan_request(
    root: str,
    path: str,
    columns: tuple[tuple[str, str], ...],
    fixed_filter: str | None,
    capability: Capability,
    context: Any,  # a provisa_services.ReadContext
    *,
    v2: bool = False,  # the service speaks V2 (its literals); V4 otherwise
    params: tuple[tuple[str, str], ...],  # the source's own query parameters (a brand's)
) -> Request:
    """The request a read with ``context`` sends (see the module's docstring)."""
    edm = dict(columns)
    wanted = [c for c in (context.columns or ()) if c in edm] or [name for name, _ in columns]
    options: list[tuple[str, str]] = [("$select", ",".join(wanted))]
    conditions = [f"({fixed_filter})"] if fixed_filter else []
    sent = []
    for f in context.filters:
        if f.column not in capability.filterable or f.column not in edm:
            continue
        written = condition(f.column, edm[f.column], f.op, f.value, v2=v2)
        if written is not None:
            conditions.append(written)
            sent.append(f)
    if conditions:
        options.append(("$filter", " and ".join(conditions)))
    every_filter_sent = len(sent) == len(context.filters)
    limit = context.limit if every_filter_sent and not context.order_by else None
    # $top only where the read could page on past a page the service ignored a filter on.
    top = limit if limit is not None and capability.top and capability.skip else None
    if top is not None:
        options.append(("$top", str(top)))
    options.extend(params)
    return Request(f"{root}/{path}", tuple(options), tuple(sent), limit, top, params)


async def _get(client: Any, source: str, url: str, headers: dict, table: str) -> dict:
    """The page at ``url`` of the service at ``source``, whose requests carry ``headers``."""
    from provisa.security.next_address import headers_for, withheld

    resp = await client.get(url, headers=headers_for(source, url, headers))
    if resp.status_code >= 400:
        try:
            message = resp.json()["error"]["message"]
            if isinstance(message, dict):  # V2: {"lang": ..., "value": ...}
                message = message["value"]
        except (ValueError, KeyError, TypeError):
            message = resp.text
        kept = withheld(source, url, headers, resp.status_code)
        raise ODataError(
            f"{table}: the OData service answered {resp.status_code}: {message}"
            + (f"; {kept}" if kept else "")
        )
    return resp.json()


def _page(body: Any, v2: bool, table: str) -> tuple[list, str | None]:
    """A response's rows and its next page's link (None: it is the last)."""
    if not v2:
        page, next_link = body.get("value"), body.get("@odata.nextLink")
    else:
        d = body.get("d") if isinstance(body, dict) else None
        if isinstance(d, dict):  # V2: {"d": {"results": [...], "__next": ..., "__count": ...}}
            page, next_link = d.get("results"), d.get("__next")
        else:  # V1's JSON: {"d": [...]}, never a next page
            page, next_link = d, None
    if not isinstance(page, list):
        raise ODataError(f"{table}: the OData service answered with no value collection")
    return page, next_link


async def read(
    table: str,
    request: Request,
    columns: tuple[tuple[str, str], ...],
    capability: Capability,
    headers: dict,
    max_pages: int,
    *,
    v2: bool = False,  # the service speaks V2 (its response shape); V4 otherwise
) -> list[dict]:
    """Every row ``request`` reads, page by page, at most ``max_pages`` pages (see the module's
    docstring)."""
    import httpx

    edm = dict(columns)
    rows: list[dict] = []
    matched = 0
    skip = 0
    url = f"{request.url}?{_query(request.options)}"
    last_page: str | None = None
    sent = list(request.sent)
    pages = 0
    async with httpx.AsyncClient(timeout=60.0) as client:
        while True:
            if pages == max_pages:
                raise ReadBoundReached(table, max_pages, len(rows))
            body = await _get(client, request.url, url, headers, table)
            pages += 1
            page, next_link = _page(body, v2, table)
            fingerprint = json.dumps(page[:1], sort_keys=True, default=str) + str(len(page))
            if skip and fingerprint == last_page:
                raise ODataError(f"{table}: the OData service answers $skip with the same page")
            last_page = fingerprint
            for entity in page:
                row = row_of(columns, entity)
                rows.append(row)
                if request.limit is not None and meets(row, edm, sent):
                    matched += 1
            if request.limit is not None and matched >= request.limit:
                return rows
            if next_link:
                url = with_params(urljoin(url, next_link), request.params)
                continue
            if request.top is not None and capability.skip and len(page) == request.top:
                skip += len(page)
                url = f"{request.url}?{_query(request.options + (('$skip', str(skip)),))}"
                continue
            return rows
