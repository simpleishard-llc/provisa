# Copyright (c) 2026 Kenneth Stott
# Canary: 82d16e75-b8d2-4719-af2e-42ab72c2b9e8
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A local SAP Gateway that replays what the S/4HANA Cloud sandbox answered (REQ-2192, amended
2026-11-30): its $metadata with SAP's ``sap:`` attributes, its sales orders, its catalog service's
ServiceCollection, and the CSRF token round trip a write needs.

The captures (this directory) were taken from the SAP Business Accelerator Hub sandbox,
https://sandbox.api.sap.com/s4hanacloud, read only: ``API_SALES_ORDER_SRV.metadata.xml`` is that
service's $metadata trimmed to three entity sets (``trim_capture.py``), ``A_SalesOrder.json`` its
first twenty sales orders as V2 JSON, ``CATALOGSERVICE.ServiceCollection.json`` four entries of
its ServiceCollection. The server answers them over HTTP on an ephemeral loopback port, with the
captured system's address replaced by its own:

- ``GET <service>/$metadata``: the captured document, as captured.
- ``GET <service>/<set>``: the captured rows, with ``$select``, ``$filter`` (eq, ne, gt, ge, lt,
  le, ``and``, ``or``, parentheses; V2's typed literals), ``$top``, ``$skip`` and, with
  ``page_size``, Gateway's server-driven paging: ``d.__next`` with a ``$skiptoken``, carrying the
  request's options but ``sap-client``.
- ``GET <service>/`` with ``X-CSRF-Token: Fetch``: a token in ``x-csrf-token`` and the session
  cookie it is bound to.
- ``POST <service>/<set>``, ``MERGE``/``PATCH``/``DELETE <service>/<set>(<key>)``: carried out on
  the rows when the request carries the token of its session's cookie, else Gateway's refusal:
  403, ``x-csrf-token: Required``, "CSRF token validation failed".
- ``GET <system>/sap/opu/odata/IWFND/CATALOGSERVICE;v=2/ServiceCollection``: the captured entries,
  ``catalog_page`` to a page.
- ``POST <system>/oauth/token``: an OAuth client-credentials grant, when ``oauth`` is set.

Each request is recorded (method, path, query options, headers, body). Auth: ``api_key`` (the
``APIKey`` header, as the sandbox takes it), ``basic`` (user, password) or ``oauth`` (client id,
secret); a request without it is answered 401.
"""

from __future__ import annotations

import base64
import datetime
import decimal
import json
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

HERE = Path(__file__).parent
#: Where the captures were taken: the sandbox's system address.
CAPTURED_SYSTEM = "https://sandbox.api.sap.com/s4hanacloud"
SYSTEM_PATH = "/s4hanacloud"
SERVICE_PATH = f"{SYSTEM_PATH}/sap/opu/odata/sap/API_SALES_ORDER_SRV"
CATALOG_PATH = f"{SYSTEM_PATH}/sap/opu/odata/IWFND/CATALOGSERVICE;v=2/ServiceCollection"
TOKEN_PATH = f"{SYSTEM_PATH}/oauth/token"
#: The query options the replay answers; any other is refused, as Gateway refuses an unknown one.
OPTIONS = frozenset(
    {"$select", "$filter", "$top", "$skip", "$skiptoken", "$format", "$inlinecount", "sap-client"}
)
#: The key of each replayed entity set.
KEYS = {
    "A_SalesOrder": ("SalesOrder",),
    "A_SalesOrderItem": ("SalesOrder", "SalesOrderItem"),
    "A_SalesOrderPrecdgProcFlow": ("SalesOrder", "DocRelationshipUUID"),
}

_COMPARE = re.compile(r"^(\w+) (eq|ne|gt|ge|lt|le) (.+)$")
_V2_DATE = re.compile(r"^/Date\((-?\d+)(?:[+-]\d{4})?\)/$")
_TYPED = re.compile(r"^(datetime|datetimeoffset|guid)'(.*)'$")


def metadata() -> str:
    return (HERE / "API_SALES_ORDER_SRV.metadata.xml").read_text()


def captured_orders() -> list[dict]:
    return json.loads((HERE / "A_SalesOrder.json").read_text())["d"]["results"]


def captured_catalog() -> list[dict]:
    return json.loads((HERE / "CATALOGSERVICE.ServiceCollection.json").read_text())["d"]["results"]


def _literal(text: str):
    typed = _TYPED.match(text)
    if typed:
        kind, inner = typed.groups()
        if kind == "guid":
            return inner
        return datetime.datetime.fromisoformat(inner.replace("Z", "+00:00"))
    if text.startswith("'"):
        return text[1:-1].replace("''", "'")
    if text[-1] in "Mm":
        return decimal.Decimal(text[:-1])
    if text[-1] in "Ll":
        return int(text[:-1])
    if text in ("true", "false"):
        return text == "true"
    if text == "null":
        return None
    return decimal.Decimal(text) if "." in text else int(text)


def _as(value, like):
    """A row's ``value`` as the type of the literal ``like`` it is compared with."""
    if value is None or like is None:
        return value
    if isinstance(like, datetime.datetime):
        found = _V2_DATE.match(value)
        when = datetime.datetime.fromtimestamp(int(found.group(1)) / 1000, datetime.UTC)
        return when if like.tzinfo else when.replace(tzinfo=None)
    if isinstance(like, decimal.Decimal):
        return decimal.Decimal(str(value))
    if isinstance(like, bool):
        return bool(value)
    if isinstance(like, int):
        return int(value)
    return value


def _split(text: str, word: str) -> list[str]:
    parts, depth, start, i = [], 0, 0, 0
    while i < len(text):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
        elif depth == 0 and text.startswith(f" {word} ", i):
            parts.append(text[start:i])
            i += len(word) + 2
            start = i
            continue
        i += 1
    parts.append(text[start:])
    return parts


def holds(entity: dict, text: str) -> bool:
    """Whether ``entity`` meets the V2 ``$filter`` ``text``."""
    text = text.strip()
    ors = _split(text, "or")
    if len(ors) > 1:
        return any(holds(entity, part) for part in ors)
    ands = _split(text, "and")
    if len(ands) > 1:
        return all(holds(entity, part) for part in ands)
    if text.startswith("(") and text.endswith(")"):
        return holds(entity, text[1:-1])
    column, op, written = _COMPARE.match(text).groups()
    want = _literal(written)
    have = _as(entity.get(column), want)
    if op in ("eq", "ne"):
        return (have == want) is (op == "eq")
    if have is None or want is None:
        return False
    return {"gt": have > want, "ge": have >= want, "lt": have < want, "le": have <= want}[op]


def _key_of(predicate: str, key: tuple[str, ...]) -> dict:
    """A key predicate's values: ``'1'`` for a one-column key, ``A='1',B='2'`` for a composite."""
    if len(key) == 1 and "=" not in predicate:
        return {key[0]: _literal(predicate)}
    out = {}
    for part in predicate.split(","):
        name, _, written = part.partition("=")
        out[name] = _literal(written)
    return out


class Gateway:
    """The replaying SAP Gateway (see the module's docstring)."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        basic: tuple[str, str] | None = None,
        oauth: tuple[str, str] | None = None,
        page_size: int | None = None,
        catalog_page: int = 2,
    ) -> None:
        self.api_key = api_key
        self.basic = basic
        self.oauth = oauth
        self.page_size = page_size
        self.catalog_page = catalog_page
        self.requests: list[dict] = []
        self.rows: dict[str, list[dict]] = {
            "A_SalesOrder": [self._here(r) for r in captured_orders()],
            "A_SalesOrderItem": [],
            "A_SalesOrderPrecdgProcFlow": [],
        }
        #: Each session cookie's CSRF token.
        self.sessions: dict[str, str] = {}
        self.access_tokens: set[str] = set()
        self.tokens_fetched = 0
        gateway = self

        class _Handler(BaseHTTPRequestHandler):
            def _serve(self) -> None:
                parts = urlsplit(self.path)
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                gateway.requests.append(
                    {
                        "method": self.command,
                        "path": unquote(parts.path),
                        "query": parts.query,
                        "options": dict(parse_qsl(parts.query, keep_blank_values=True)),
                        "headers": dict(self.headers),
                        "body": body,
                    }
                )
                status, headers, data = gateway.answer(
                    self.command, unquote(parts.path), parts.query, dict(self.headers), body
                )
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PATCH = do_DELETE = do_MERGE = _serve  # noqa: N815

            def log_message(self, format: str, *args) -> None:  # noqa: A002 -- its base's name
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.system = f"http://127.0.0.1:{self.server.server_address[1]}{SYSTEM_PATH}"
        self.service_root = f"{self.system}/sap/opu/odata/sap/API_SALES_ORDER_SRV"
        self.token_url = f"{self.system}/oauth/token"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    # -- helpers ------------------------------------------------------------------------------

    def _here(self, captured: dict) -> dict:
        """A captured value with the sandbox's address replaced by this server's."""
        text = json.dumps(captured).replace(CAPTURED_SYSTEM, "{system}")
        return json.loads(text)

    def _out(self, value) -> bytes:
        return json.dumps(value).replace("{system}", self.system).encode()

    @staticmethod
    def _error(status: int, message: str, extra: dict | None = None) -> tuple[int, dict, bytes]:
        body = {
            "error": {
                "code": f"/IWBEP/CM_MGW_RT/{status}",
                "message": {"lang": "en", "value": message},
            }
        }
        return (
            status,
            {"Content-Type": "application/json", **(extra or {})},
            json.dumps(body).encode(),
        )

    def expire_tokens(self) -> None:
        """Gateway's tokens time out: every session's token is refused from now on."""
        self.sessions = {sid: f"expired-{token}" for sid, token in self.sessions.items()}

    def data_requests(self) -> list[dict]:
        """The requests other than $metadata."""
        return [r for r in self.requests if not r["path"].endswith("$metadata")]

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    # -- the answer ---------------------------------------------------------------------------

    def _authorized(self, headers: dict) -> bool:
        lower = {k.lower(): v for k, v in headers.items()}
        if self.api_key is not None:
            return lower.get("apikey") == self.api_key
        given = lower.get("authorization", "")
        if self.basic is not None:
            expected = base64.b64encode(":".join(self.basic).encode()).decode()
            return given == f"Basic {expected}"
        if self.oauth is not None:
            return given.startswith("Bearer ") and given[7:] in self.access_tokens
        return True

    def answer(
        self, method: str, path: str, query: str, headers: dict, body: bytes
    ) -> tuple[int, dict, bytes]:
        options = dict(parse_qsl(query, keep_blank_values=True))
        if path == TOKEN_PATH and method == "POST":
            return self._grant(body)
        if not self._authorized(headers):
            return self._error(401, "Logon failed")
        unknown = sorted(set(options) - OPTIONS)
        if unknown:
            return self._error(400, f"The query option {unknown[0]} is not supported")
        if path == CATALOG_PATH:
            return self._catalog(options)
        if not path.startswith(SERVICE_PATH):
            return self._error(404, f"No service found for namespace , name {path}")
        rest = path[len(SERVICE_PATH) :].strip("/")
        lower = {k.lower(): v for k, v in headers.items()}
        if rest == "$metadata":
            return 200, {"Content-Type": "application/xml"}, metadata().encode()
        if rest == "" and method == "GET":
            return self._service_document(lower)
        if method != "GET":
            refused = self._csrf_refusal(lower)
            if refused is not None:
                return refused
        found = re.match(r"^(\w+)(?:\((.*)\))?$", rest)
        if found is None or found.group(1) not in self.rows:
            return self._error(404, f"Resource not found for segment '{rest}'")
        entity_set, predicate = found.groups()
        if method == "GET" and predicate is None:
            return self._read(entity_set, options)
        if method == "POST" and predicate is None:
            return self._insert(entity_set, body)
        if predicate is not None and method in ("MERGE", "PATCH"):
            return self._update(entity_set, predicate, body)
        if predicate is not None and method == "DELETE":
            return self._delete(entity_set, predicate)
        return self._error(405, f"{method} is not supported on {rest}")

    def _grant(self, body: bytes) -> tuple[int, dict, bytes]:
        form = dict(parse_qsl(body.decode()))
        if (
            self.oauth is None
            or form.get("grant_type") != "client_credentials"
            or (form.get("client_id"), form.get("client_secret")) != self.oauth
        ):
            return 401, {"Content-Type": "application/json"}, b'{"error":"invalid_client"}'
        token = secrets.token_hex(8)
        self.access_tokens.add(token)
        answer = {"access_token": token, "token_type": "bearer", "expires_in": 3600}
        return 200, {"Content-Type": "application/json"}, json.dumps(answer).encode()

    def _service_document(self, lower: dict) -> tuple[int, dict, bytes]:
        out = {"Content-Type": "application/json"}
        if lower.get("x-csrf-token", "").lower() == "fetch":
            session = secrets.token_hex(8)
            token = secrets.token_urlsafe(16)
            self.sessions[session] = token
            self.tokens_fetched += 1
            out["x-csrf-token"] = token
            out["Set-Cookie"] = f"SAP_SESSIONID_RPL_100={session}; path=/; HttpOnly"
        return 200, out, json.dumps({"d": {"EntitySets": sorted(self.rows)}}).encode()

    def _csrf_refusal(self, lower: dict) -> tuple[int, dict, bytes] | None:
        cookie = lower.get("cookie", "")
        found = re.search(r"SAP_SESSIONID_RPL_100=(\w+)", cookie)
        token = lower.get("x-csrf-token")
        if found is not None and token is not None and self.sessions.get(found.group(1)) == token:
            return None
        return (
            403,
            {"Content-Type": "text/plain", "x-csrf-token": "Required"},
            (b"CSRF token validation failed"),
        )

    def _catalog(self, options: dict) -> tuple[int, dict, bytes]:
        entries = [self._here(e) for e in captured_catalog()]
        skip = int(options.get("$skiptoken") or 0)
        page = entries[skip : skip + self.catalog_page]
        d: dict = {"results": page}
        if skip + self.catalog_page < len(entries):
            d["__next"] = (
                "{system}/sap/opu/odata/IWFND/CATALOGSERVICE;v=2/ServiceCollection"
                f"?$skiptoken={skip + self.catalog_page}"
            )
        return 200, {"Content-Type": "application/json"}, self._out({"d": d})

    def _read(self, entity_set: str, options: dict) -> tuple[int, dict, bytes]:
        rows = self.rows[entity_set]
        if "$filter" in options:
            try:
                rows = [r for r in rows if holds(r, options["$filter"])]
            except (AttributeError, KeyError, decimal.InvalidOperation, ValueError, TypeError):
                return self._error(400, f"Invalid filter expression: '{options['$filter']}'")
        skip = int(options.get("$skiptoken") or options.get("$skip") or 0)
        rows = rows[skip:]
        if "$top" in options:
            rows = rows[: int(options["$top"])]
        d: dict = {}
        if self.page_size is not None and len(rows) > self.page_size:
            rows = rows[: self.page_size]
            kept = {
                k: v for k, v in options.items() if k not in ("$skiptoken", "$skip", "sap-client")
            }
            if "$top" in kept:
                kept["$top"] = str(int(kept["$top"]) - self.page_size)
            kept["$skiptoken"] = str(skip + self.page_size)
            query = "&".join(f"{k}={v}" for k, v in kept.items())
            d["__next"] = f"{{system}}/sap/opu/odata/sap/API_SALES_ORDER_SRV/{entity_set}?{query}"
        if "$select" in options:
            wanted = options["$select"].split(",")
            rows = [{"__metadata": r["__metadata"], **{k: r.get(k) for k in wanted}} for r in rows]
        d["results"] = rows
        return 200, {"Content-Type": "application/json"}, self._out({"d": d})

    def _metadata_of(self, entity_set: str, values: dict) -> dict:
        key = KEYS[entity_set]
        predicate = (
            ",".join(f"{k}='{values[k]}'" for k in key) if len(key) > 1 else f"'{values[key[0]]}'"
        )
        uri = f"{{system}}/sap/opu/odata/sap/API_SALES_ORDER_SRV/{entity_set}({predicate})"
        return {"id": uri, "uri": uri, "type": f"API_SALES_ORDER_SRV.{entity_set}Type"}

    def _insert(self, entity_set: str, body: bytes) -> tuple[int, dict, bytes]:
        values = json.loads(body)
        if any(k not in values for k in KEYS[entity_set]):
            return self._error(400, f"The key of {entity_set} is not given")
        row = {"__metadata": self._metadata_of(entity_set, values), **values}
        self.rows[entity_set].append(row)
        return 201, {"Content-Type": "application/json"}, self._out({"d": row})

    def _find(self, entity_set: str, predicate: str) -> dict | None:
        key = _key_of(predicate, KEYS[entity_set])
        return next(
            (r for r in self.rows[entity_set] if all(r.get(k) == v for k, v in key.items())), None
        )

    def _update(self, entity_set: str, predicate: str, body: bytes) -> tuple[int, dict, bytes]:
        row = self._find(entity_set, predicate)
        if row is None:
            return self._error(404, f"Resource {entity_set}({predicate}) not found")
        row.update(json.loads(body))
        return 204, {}, b""

    def _delete(self, entity_set: str, predicate: str) -> tuple[int, dict, bytes]:
        row = self._find(entity_set, predicate)
        if row is None:
            return self._error(404, f"Resource {entity_set}({predicate}) not found")
        self.rows[entity_set].remove(row)
        return 204, {}, b""
