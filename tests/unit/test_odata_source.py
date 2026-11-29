# Copyright (c) 2026 Kenneth Stott
# Canary: 1b5f4cd8-0364-4f9b-be32-2206b20f2e1f
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2192 (amended 2026-11-29): the generic OData source, V4, as a built-in code source.

The service is a real OData V4 fixture over HTTP on an ephemeral loopback port (its $metadata,
its entity sets, $select, $filter, $top, $skip and server-driven paging, each switchable); the
source is saved through the admin save path, its code read by the real Python reader and served
by a real host process under Provisa's own Python.

Scenarios: tables offered with typed columns and keys; a navigation property a relationship;
a filter with a limit sent as $filter and $top with only those rows read; a filter the service
ignores still answered right; a read spanning pages returns every row; a write refused by name.
"""

# Requirements: REQ-2192, REQ-2267, REQ-2138
from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qsl, unquote, urlsplit

import pytest

from provisa.codesource import source as code_source
from provisa.codesource import table as code_table
from provisa.codesource import worker as w
from provisa.codesource.arrow_rows import row_schema, schema_text
from provisa.codesource.discovery import declared_columns
from provisa.odata_source import metadata as md
from provisa.odata_source import uri as ou
from provisa.odata_source.reader import Capability, condition, plan_request

pytestmark = pytest.mark.unit

METADATA = """<?xml version="1.0" encoding="utf-8"?>
<edmx:Edmx Version="4.0" xmlns:edmx="http://docs.oasis-open.org/odata/ns/edmx">
  <edmx:Reference Uri="https://oasis-tcs.github.io/odata-vocabularies/vocabularies/Org.OData.Capabilities.V1.xml">
    <edmx:Include Namespace="Org.OData.Capabilities.V1" Alias="Capabilities"/>
  </edmx:Reference>
  <edmx:DataServices>
    <Schema Namespace="Shop" Alias="self" xmlns="http://docs.oasis-open.org/odata/ns/edm">
      <EntityType Name="Customer">
        <Key><PropertyRef Name="CustomerID"/></Key>
        <Property Name="CustomerID" Type="Edm.String" Nullable="false"/>
        <Property Name="Name" Type="Edm.String"/>
        <Property Name="Since" Type="Edm.Date"/>
        <NavigationProperty Name="Orders" Type="Collection(self.Order)" Partner="Customer"/>
      </EntityType>
      <EntityType Name="Order">
        <Key><PropertyRef Name="OrderID"/></Key>
        <Property Name="OrderID" Type="Edm.Int32" Nullable="false"/>
        <Property Name="CustomerID" Type="Edm.String"/>
        <Property Name="Amount" Type="Edm.Decimal" Scale="2"/>
        <Property Name="Weight" Type="Edm.Double"/>
        <Property Name="Shipped" Type="Edm.Boolean"/>
        <Property Name="Placed" Type="Edm.DateTimeOffset"/>
        <Property Name="Note" Type="Edm.String"/>
        <NavigationProperty Name="Customer" Type="self.Customer" Partner="Orders">
          <ReferentialConstraint Property="CustomerID" ReferencedProperty="CustomerID"/>
        </NavigationProperty>
      </EntityType>
      <EntityContainer Name="Container">
        <EntitySet Name="Customers" EntityType="self.Customer">
          <NavigationPropertyBinding Path="Orders" Target="Orders"/>
          <Annotation Term="Capabilities.SkipSupported" Bool="false"/>
        </EntitySet>
        <EntitySet Name="Orders" EntityType="Shop.Order">
          <NavigationPropertyBinding Path="Customer" Target="Customers"/>
        </EntitySet>
      </EntityContainer>
      <Annotations Target="Shop.Container/Orders">
        <Annotation Term="Org.OData.Capabilities.V1.FilterRestrictions">
          <Record>
            <PropertyValue Property="NonFilterableProperties">
              <Collection><PropertyPath>Note</PropertyPath></Collection>
            </PropertyValue>
          </Record>
        </Annotation>
      </Annotations>
    </Schema>
  </edmx:DataServices>
</edmx:Edmx>
"""

CUSTOMERS = [
    {"CustomerID": "C1", "Name": "Ada", "Since": "2020-01-02"},
    {"CustomerID": "C2", "Name": "Grace", "Since": "2021-03-04"},
]
ORDERS = [
    {
        "OrderID": i,
        "CustomerID": "C1" if i % 3 else "C2",
        "Amount": f"{i * 10}.50",
        "Weight": i * 1.5,
        "Shipped": i % 2 == 0,
        "Placed": f"2026-01-{i:02d}T10:00:00Z",
        "Note": f"note {i}",
    }
    for i in range(1, 13)
]

# -- the fixture service ------------------------------------------------------------------------

_COMPARE = re.compile(r"^(\w+) (eq|ne|gt|ge|lt|le) (.+)$")
_FUNCTION = re.compile(r"^(contains|startswith|endswith)\((\w+),'(.*)'\)$")


def _value(text: str):
    if text.startswith("'"):
        return text[1:-1].replace("''", "'")
    if text in ("true", "false"):
        return text == "true"
    if text == "null":
        return None
    return float(text) if "." in text else int(text)


def _split(text: str, word: str) -> list[str]:
    """``text`` split on `` word `` outside parentheses."""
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


def _holds(entity: dict, text: str) -> bool:
    text = text.strip()
    ands = _split(text, "and")
    if len(ands) > 1:
        return all(_holds(entity, part) for part in ands)
    ors = _split(text, "or")
    if len(ors) > 1:
        return any(_holds(entity, part) for part in ors)
    if text.startswith("(") and text.endswith(")"):
        return _holds(entity, text[1:-1])
    found = _FUNCTION.match(text)
    if found:
        fn, column, arg = found.groups()
        have = entity.get(column) or ""
        return {"contains": arg in have, "startswith": have.startswith(arg),
                "endswith": have.endswith(arg)}[fn]  # fmt: skip
    column, op, literal = _COMPARE.match(text).groups()
    have, want = entity.get(column), _value(literal)
    if isinstance(have, str) and column == "Amount":
        have = float(have)
    if op in ("eq", "ne"):
        return (have == want) is (op == "eq")
    if have is None:
        return False
    return {"gt": have > want, "ge": have >= want, "lt": have < want, "le": have <= want}[op]


class Service:
    """An OData V4 service over HTTP. ``ignore_filter``: it answers as if no $filter was sent;
    ``page_size``: its server-driven page (a nextLink beyond it); every request is recorded."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.ignore_filter = False
        self.page_size: int | None = None
        self.metadata = METADATA
        service = self

        class _Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 -- the base class's name
                parts = urlsplit(self.path)
                options = dict(parse_qsl(parts.query, keep_blank_values=True))
                path = unquote(parts.path)
                service.requests.append({"path": path, "options": options})
                if path == "/svc/$metadata":
                    return self._send(200, service.metadata.encode(), "application/xml")
                status, body = service.answer(path, options)
                return self._send(status, json.dumps(body).encode(), "application/json")

            def _send(self, status: int, data: bytes, kind: str) -> None:
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args) -> None:  # noqa: A002 -- its base's name
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.root = f"http://127.0.0.1:{self.server.server_address[1]}/svc"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def answer(self, path: str, options: dict) -> tuple[int, dict]:
        nav = re.match(r"^/svc/Customers\('(\w+)'\)/Orders$", path)
        if nav:
            rows = [o for o in ORDERS if o["CustomerID"] == nav.group(1)]
        elif path == "/svc/Orders":
            rows = ORDERS
        elif path == "/svc/Customers":
            rows = CUSTOMERS
        else:
            return 404, {"error": {"code": "404", "message": f"no resource {path}"}}
        if "$filter" in options and not self.ignore_filter:
            if "Bogus" in options["$filter"]:
                return 400, {"error": {"code": "400", "message": "Bogus is not a property"}}
            rows = [r for r in rows if _holds(r, options["$filter"])]
        skip = int(options.get("$skiptoken") or options.get("$skip") or 0)
        rows = rows[skip:]
        if "$top" in options:
            rows = rows[: int(options["$top"])]
        body: dict = {}
        if self.page_size is not None and len(rows) > self.page_size:
            rows = rows[: self.page_size]
            kept = {k: v for k, v in options.items() if k not in ("$skiptoken", "$skip")}
            kept["$skiptoken"] = str(skip + self.page_size)
            if "$top" in kept:
                kept["$top"] = str(int(kept["$top"]) - self.page_size)
            query = "&".join(f"{k}={v}" for k, v in kept.items())
            body["@odata.nextLink"] = f"{path.rsplit('/', 1)[-1]}?{query}"
        if "$select" in options:
            wanted = options["$select"].split(",")
            rows = [{k: r[k] for k in wanted} for r in rows]
        return 200, {"@odata.context": "$metadata#x", "value": rows, **body}

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def service():
    found = Service()
    yield found
    found.stop()


# -- the save: a built-in code source whose @discover offers the URI's tables ------------------------


@pytest.fixture
def saving(tmp_path, monkeypatch):
    from provisa.api.app import state
    from provisa.core import org_files
    from provisa.core.models import GraphQLRemoteConfig

    monkeypatch.setattr(org_files, "data_dir", lambda: tmp_path / "data")
    (tmp_path / "data" / "orgs" / "acme" / "code" / "builtin").mkdir(parents=True)
    ctx = code_source.Context(
        cache_root=tmp_path / "cache", registries=[], egress=[], admin_db=None, org_id="acme"
    )

    async def _context(_state):
        return ctx

    monkeypatch.setattr(code_source, "context_for", _context)
    monkeypatch.setattr(code_source, "_prepared", {})
    monkeypatch.setattr(state, "config", SimpleNamespace(graphql_remote=GraphQLRemoteConfig()))
    yield SimpleNamespace(ctx=ctx, code=tmp_path / "data" / "orgs" / "acme" / "code" / "builtin")
    w.pool.stop_source("od-src")


async def _saved(saving, monkeypatch, path: str, mapping: dict | None = None):
    from provisa.api.admin._code_source_registration import record_code

    mapping = {} if mapping is None else mapping
    (saving.code / "od-src").mkdir(exist_ok=True)
    refusal = await record_code("od-src", "odata", mapping, path)
    assert refusal is None, refusal and refusal.message
    source = SimpleNamespace(id="od-src", type=SimpleNamespace(value="odata"), mapping=mapping)

    async def _sources(_state):
        return [source]

    monkeypatch.setattr("provisa.federation.registry_view.registered_sources", _sources)
    ready = await code_source.prepare("od-src", "odata", mapping, saving.ctx)
    return ready, mapping


def _code_table(manifest, name: str) -> dict:
    columns = [
        {**c, "column_name": c["name"]} for c in declared_columns(manifest, manifest.export(name))
    ]
    return {"table_name": name, "source_id": "od-src", "columns": columns}


def _rows(ready, name: str, context: dict) -> list[dict]:
    export = ready.manifest.export(name)
    full = {"filters": [], "order_by": [], "limit": None, "columns": [], "keys": None, **context}
    return [
        row
        for batch in ready.worker().rows(
            name,
            "table",
            [],
            [],
            schema=schema_text(row_schema(ready.manifest, export)),
            takes=export.takes,
            context=full,
        )
        for row in batch
    ]


def _data_requests(service: Service) -> list[dict]:
    return [r for r in service.requests if not r["path"].endswith("$metadata")]


async def test_tables_are_offered_with_typed_columns_and_keys(saving, monkeypatch, service):
    ready, mapping = await _saved(saving, monkeypatch, service.root)
    assert mapping["code"] == {"kind": "builtin"}
    tables = {e.name for e in ready.manifest.exports if e.kind == "table"}
    assert tables == {"Customers", "Orders"}
    orders = declared_columns(ready.manifest, ready.manifest.export("Orders"))
    assert [(c["name"], c["data_type"], c["is_primary_key"]) for c in orders] == [
        ("OrderID", "bigint", True),
        ("CustomerID", "text", False),
        ("Amount", "numeric", False),
        ("Weight", "double", False),
        ("Shipped", "boolean", False),
        ("Placed", "timestamp", False),
        ("Note", "text", False),
    ]
    customers = declared_columns(ready.manifest, ready.manifest.export("Customers"))
    assert [(c["name"], c["data_type"], c["is_primary_key"]) for c in customers] == [
        ("CustomerID", "text", True),
        ("Name", "text", False),
        ("Since", "date", False),
    ]
    # No command: the source is read only.
    assert not [e for e in ready.manifest.exports if e.kind == "command"]


async def test_the_navigation_property_is_a_relationship(saving, monkeypatch, service):
    from provisa.codesource.manifest import Relationship

    ready, _ = await _saved(saving, monkeypatch, service.root)
    assert set(ready.manifest.relationships) == {
        Relationship(
            "Orders_Customer", "Orders", "CustomerID", "Customers", "CustomerID", "many-to-one"
        ),  # fmt: skip
        Relationship(
            "Customers_Orders", "Customers", "CustomerID", "Orders", "CustomerID", "one-to-many"
        ),  # fmt: skip
    }


async def test_capability_settings_are_seeded_from_metadata_and_kept(saving, monkeypatch, service):
    _, mapping = await _saved(saving, monkeypatch, service.root)
    assert mapping["capabilities"]["Orders"] == {
        "filterable": ["Amount", "CustomerID", "OrderID", "Placed", "Shipped", "Weight"],
        "top": True,
        "skip": True,
    }
    assert mapping["capabilities"]["Customers"]["skip"] is False
    # A steward's setting prevails on the next save.
    mapping["capabilities"]["Orders"] = {"filterable": [], "top": False, "skip": False}
    _, again = await _saved(saving, monkeypatch, service.root, mapping)
    assert again["capabilities"]["Orders"] == {"filterable": [], "top": False, "skip": False}


async def test_a_filter_and_limit_are_sent_as_filter_and_top_and_only_those_rows_read(
    saving, monkeypatch, service
):
    ready, _ = await _saved(saving, monkeypatch, service.root)
    before = len(service.requests)
    rows = _rows(
        ready,
        "Orders",
        {
            "filters": [{"column": "CustomerID", "op": "eq", "value": "C1"}],
            "limit": 3,
            "columns": ["OrderID", "CustomerID", "Amount"],
        },
    )
    (sent,) = service.requests[before:]
    assert sent["options"]["$filter"] == "CustomerID eq 'C1'"
    assert sent["options"]["$top"] == "3"
    assert sent["options"]["$select"] == "OrderID,CustomerID,Amount"
    assert [r["OrderID"] for r in rows] == [1, 2, 4]
    assert str(rows[0]["Amount"]) == "10.50"


async def test_a_filter_the_service_ignores_is_still_answered_right(saving, monkeypatch, service):
    ready, _ = await _saved(saving, monkeypatch, service.root)
    service.ignore_filter = True
    before = len(service.requests)
    rows = _rows(
        ready,
        "Orders",
        {"filters": [{"column": "CustomerID", "op": "eq", "value": "C2"}], "limit": 3},
    )
    # It reads on, page after page, until three rows it read meet the filter.
    assert len(service.requests[before:]) > 1
    # Provisa applies the statement again to what was read (REQ-2138's rule).
    answered = [r["OrderID"] for r in rows if r["CustomerID"] == "C2"][:3]
    assert answered == [3, 6, 9]


async def test_a_read_spanning_pages_returns_every_row(saving, monkeypatch, service):
    ready, _ = await _saved(saving, monkeypatch, service.root)
    service.page_size = 5
    before = len(service.requests)
    rows = _rows(ready, "Orders", {})
    assert len(service.requests[before:]) == 3  # 5 + 5 + 2, by the service's nextLink
    assert [r["OrderID"] for r in rows] == list(range(1, 13))
    read = await code_table.read(None, _code_table(ready.manifest, "Orders"), {})
    assert sorted(r["OrderID"] for r in read.rows) == list(range(1, 13))


async def test_a_limit_pages_by_skip_where_the_service_gives_no_next_link(
    saving, monkeypatch, service
):
    ready, _ = await _saved(saving, monkeypatch, service.root)
    service.ignore_filter = True
    before = len(service.requests)
    _rows(ready, "Orders", {"filters": [{"column": "OrderID", "op": "gt", "value": 9}], "limit": 2})
    sent = service.requests[before:]
    assert [r["options"].get("$skip") for r in sent] == [None, "2", "4", "6", "8", "10"]


async def test_a_filter_on_a_column_not_filterable_is_not_sent(saving, monkeypatch, service):
    ready, _ = await _saved(saving, monkeypatch, service.root)
    before = len(service.requests)
    rows = _rows(
        ready,
        "Orders",
        {"filters": [{"column": "Note", "op": "eq", "value": "note 4"}], "limit": 1},
    )
    (sent,) = service.requests[before:]
    assert "$filter" not in sent["options"] and "$top" not in sent["options"]
    assert len(rows) == len(ORDERS)  # every row read; the statement keeps the one


async def test_a_filter_the_service_errors_on_fails_with_its_own_error(
    saving, monkeypatch, service
):
    ready, _ = await _saved(saving, monkeypatch, service.root)
    # The fixture refuses a $filter naming Bogus, as a service refuses one it cannot run.
    with pytest.raises(Exception, match="Bogus is not a property"):
        _rows(
            ready, "Orders", {"filters": [{"column": "CustomerID", "op": "eq", "value": "Bogus"}]}
        )


async def test_an_entity_set_uri_with_options_offers_that_table(saving, monkeypatch, service):
    uri = f"{service.root}/Orders?$select=OrderID,Amount&$filter=Shipped eq true"
    ready, _ = await _saved(saving, monkeypatch, uri)
    assert {e.name for e in ready.manifest.exports if e.kind == "table"} == {"Orders"}
    columns = declared_columns(ready.manifest, ready.manifest.export("Orders"))
    assert [c["name"] for c in columns] == ["OrderID", "Amount"]
    before = len(service.requests)
    rows = _rows(
        ready, "Orders", {"filters": [{"column": "OrderID", "op": "lt", "value": 7}], "limit": 5}
    )
    (sent,) = service.requests[before:]
    assert sent["options"]["$filter"] == "(Shipped eq true) and OrderID lt 7"
    assert [r["OrderID"] for r in rows] == [2, 4, 6]


async def test_a_navigation_path_offers_its_target_table(saving, monkeypatch, service):
    ready, _ = await _saved(saving, monkeypatch, f"{service.root}/Customers('C2')/Orders")
    assert {e.name for e in ready.manifest.exports if e.kind == "table"} == {"Orders"}
    rows = _rows(ready, "Orders", {})
    assert [r["OrderID"] for r in rows] == [3, 6, 9, 12]
    assert _data_requests(service)[-1]["path"] == "/svc/Customers('C2')/Orders"


async def test_a_write_to_an_odata_table_is_refused_by_name(saving, monkeypatch, service):
    from sqlglot import parse_one

    from provisa.codesource import writes
    from provisa.codesource.mutations import MutationRefused

    ready, _ = await _saved(saving, monkeypatch, service.root)
    table = {**_code_table(ready.manifest, "Orders"), "id": 7}
    state = SimpleNamespace(tables=[table], source_types={"od-src": "odata"})
    tree = parse_one("INSERT INTO Orders (OrderID) VALUES (99)", read="postgres")
    with pytest.raises(MutationRefused, match="Orders"):
        await writes.plan(state, 7, tree, None)


# -- the read's bound and the whole-table replica ------------------------------------------------------


async def test_the_page_bound_is_a_setting_seeded_and_kept(saving, monkeypatch, service):
    from provisa.odata_source.code_source import DEFAULT_MAX_PAGES

    _, mapping = await _saved(saving, monkeypatch, service.root)
    assert mapping["max_pages"] == DEFAULT_MAX_PAGES
    # A steward's setting prevails on the next save.
    mapping["max_pages"] = 7
    _, again = await _saved(saving, monkeypatch, service.root, mapping)
    assert again["max_pages"] == 7


async def test_a_page_bound_that_is_not_a_positive_whole_number_is_refused_by_name(
    saving, monkeypatch, service
):
    from provisa.api.admin._code_source_registration import record_code

    (saving.code / "od-src").mkdir(exist_ok=True)
    refusal = await record_code("od-src", "odata", {"max_pages": 0}, service.root)
    assert refusal is not None and "max_pages" in refusal.message


async def test_a_read_within_its_page_bound_returns_every_row(saving, monkeypatch, service):
    ready, _ = await _saved(saving, monkeypatch, service.root, {"max_pages": 3})
    service.page_size = 5
    before = len(service.requests)
    rows = _rows(ready, "Orders", {})
    assert len(service.requests[before:]) == 3  # 5 + 5 + 2: three pages, the bound
    assert [r["OrderID"] for r in rows] == list(range(1, 13))


async def test_a_read_past_its_page_bound_is_refused_by_name_never_cut(
    saving, monkeypatch, service
):
    ready, _ = await _saved(saving, monkeypatch, service.root, {"max_pages": 2})
    service.page_size = 5
    before = len(service.requests)
    with pytest.raises(Exception, match=r"Orders: .*max_pages=2.*10 rows"):
        _rows(ready, "Orders", {})
    # It stops at the bound: no third page is asked for.
    assert len(service.requests[before:]) == 2


async def test_a_read_its_limit_stops_within_the_bound_is_answered(saving, monkeypatch, service):
    # A read that stops at its limit on the first page never meets the bound.
    ready, _ = await _saved(saving, monkeypatch, service.root, {"max_pages": 1})
    service.page_size = 5
    rows = _rows(ready, "Orders", {"limit": 3})
    assert [r["OrderID"] for r in rows] == [1, 2, 3]


async def test_an_odata_table_replicates_whole_through_the_code_loader(
    saving, monkeypatch, service
):
    from provisa.events.app_wiring import build_adapter_loaders
    from provisa.events.source_loader import _ADAPTER_FETCH_ONLY
    from provisa.federation.engine import build_duckdb_engine

    engine = SimpleNamespace(engine=build_duckdb_engine())
    loaders = build_adapter_loaders(SimpleNamespace(federation_engine=engine), engine)
    assert "odata" in loaders and "odata" in _ADAPTER_FETCH_ONLY
    ready, mapping = await _saved(saving, monkeypatch, service.root)
    service.page_size = 5
    source = SimpleNamespace(id="od-src", type=SimpleNamespace(value="odata"), mapping=mapping)
    rows = await loaders["odata"](source, _code_table(ready.manifest, "Orders"))
    assert sorted(r["OrderID"] for r in rows) == list(range(1, 13))


async def test_a_replica_past_its_page_bound_is_refused_by_name(saving, monkeypatch, service):
    from provisa.codesource.table import make_code_loader

    ready, mapping = await _saved(saving, monkeypatch, service.root, {"max_pages": 2})
    service.page_size = 5
    source = SimpleNamespace(id="od-src", type=SimpleNamespace(value="odata"), mapping=mapping)
    with pytest.raises(Exception, match=r"Orders: .*max_pages=2"):
        await make_code_loader()(source, _code_table(ready.manifest, "Orders"))


# -- the interpreter and the metadata reader, without a service --------------------------------------


def test_metadata_reads_types_keys_navigation_and_capabilities():
    meta = md.parse(METADATA)
    order = meta.entity_type("self.Order")
    assert order.key == ("OrderID",)
    assert order.property("Placed").type == "Edm.DateTimeOffset"
    assert not order.property("OrderID").nullable
    nav = order.nav("Customer")
    assert nav.constraint == (("CustomerID", "CustomerID"),) and not nav.collection
    assert meta.entity_sets["Orders"].capabilities.non_filterable == ("Note",)
    assert meta.entity_sets["Customers"].capabilities.skip_supported is False
    assert meta.entity_sets["Orders"].bindings == {"Customer": "Customers"}


def test_a_v2_document_is_refused_by_name():
    v2 = (
        '<edmx:Edmx Version="1.0" xmlns:edmx="http://schemas.microsoft.com/ado/2007/06/edmx">'
        "</edmx:Edmx>"
    )
    with pytest.raises(md.VersionRefused, match="V2"):
        md.parse(v2)


@pytest.mark.parametrize(
    "query, refused",
    [("$expand=Customer", "not used"), ("$orderby=OrderID", "does not define a table")],
)
def test_options_that_do_not_define_a_table_are_refused_by_name(query, refused):
    meta = md.parse(METADATA)
    with pytest.raises(ou.UriRefused, match=refused):
        ou.offered(meta, ["Orders"], query, f"http://x/svc/Orders?{query}")


def test_a_condition_is_written_per_edm_type():
    assert condition("Placed", "Edm.DateTimeOffset", "gte", "2026-01-05T00:00:00Z") == (
        "Placed ge 2026-01-05T00:00:00Z"
    )
    assert condition("Name", "Edm.String", "eq", "O'Neil") == "Name eq 'O''Neil'"
    assert condition("OrderID", "Edm.Int32", "in", [1, 2]) == "(OrderID eq 1 or OrderID eq 2)"
    assert condition("Name", "Edm.String", "like", "Ad%") == "startswith(Name,'Ad')"
    assert condition("Name", "Edm.String", "like", "A_a") is None


def test_a_limit_is_not_sent_unless_every_filter_was():
    ctx = SimpleNamespace(
        filters=(
            SimpleNamespace(column="A", op="eq", value=1),
            SimpleNamespace(column="B", op="eq", value=2),
        ),
        order_by=(),
        limit=5,
        columns=(),
    )
    cols = (("A", "Edm.Int32"), ("B", "Edm.Int32"))
    only_a = Capability(frozenset({"A"}), True, True)
    request = plan_request("http://x/svc", "T", cols, None, only_a, ctx)
    assert dict(request.options)["$filter"] == "A eq 1"
    assert "$top" not in dict(request.options) and request.limit is None
    both = Capability(frozenset({"A", "B"}), True, True)
    assert dict(plan_request("http://x/svc", "T", cols, None, both, ctx).options)["$top"] == "5"
