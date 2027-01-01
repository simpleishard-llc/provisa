# Copyright (c) 2026 Kenneth Stott
# Canary: c8252f0b-a880-49b1-b8a2-1dfc05bcdde4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2495: the Looker source, read against a recorded API fixture.

tests/fixtures/looker/api.json holds Looker API 4.0 answers written from the schemas of the spec
Looker publishes (the brand's shipped spec), checked against them below: an explore with an
aliased join, a derived table, a multi-column and a range join, a foreign_key join, dimensions
whose column differs from their name, a filtered and an untranslatable measure, and a query history
longer than one page.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest

from provisa.discovery import bi_model
from provisa.looker import discovery, history, metadata
from provisa.looker.api import LookerApi, LookerRefused, auth_headers, stored
from provisa.openapi.brands import BRANDS

FIXTURE = json.loads((Path(__file__).parents[1] / "fixtures" / "looker" / "api.json").read_text())
BASE = "https://acme.cloud.looker.com/api/4.0"


def _transport(seen: list[httpx.Request]) -> httpx.MockTransport:
    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path.removeprefix("/api/4.0")
        if request.headers.get("authorization") != "Bearer tok":
            return httpx.Response(401, json={"message": "Requires authentication."})
        if path == "/lookml_models":
            offset = int(request.url.params["offset"])
            limit = int(request.url.params["limit"])
            return httpx.Response(200, json=FIXTURE["lookml_models"][offset : offset + limit])
        if path.startswith("/lookml_models/"):
            _, _, model, _, explore = path.split("/")
            return httpx.Response(200, json=FIXTURE["explores"][f"{model}/{explore}"])
        if path.startswith("/connections/"):
            return httpx.Response(200, json=FIXTURE["connections"][path.rsplit("/", 1)[1]])
        if path in ("/looks/search", "/dashboards/search"):
            rows = FIXTURE["looks" if path.startswith("/looks") else "dashboards"]
            offset = int(request.url.params["offset"])
            return httpx.Response(
                200, json=rows[offset : offset + int(request.url.params["limit"])]
            )
        if path == "/queries/run/json":
            body = json.loads(request.content)
            after = int(body["filters"]["history.id"].removeprefix(">"))
            rows = [r for r in FIXTURE["history"] if r["history.id"] > after]
            rows = [{f: r[f] for f in body["fields"]} for r in rows]
            return httpx.Response(200, json=rows[: int(body["limit"])])
        if path.startswith("/queries/") and path.endswith("/run/sql"):
            query_id = path.split("/")[2]
            if query_id not in FIXTURE["query_sql"]:
                return httpx.Response(404, json={"message": "Not found"})
            return httpx.Response(
                200, text=FIXTURE["query_sql"][query_id], headers={"content-type": "text/plain"}
            )
        return httpx.Response(404, json={"message": f"no fixture for {path}"})

    return httpx.MockTransport(answer)


async def _headers() -> dict[str, str]:
    return {"Authorization": "Bearer tok"}


@pytest.fixture
def seen() -> list[httpx.Request]:
    return []


@pytest.fixture
async def api(seen):
    async with httpx.AsyncClient(transport=_transport(seen)) as client:
        yield LookerApi(BASE, _headers, client, page=2)


class TestTheBrand:
    def test_looker_is_an_openapi_brand_called_at_its_own_host(self):
        brand = BRANDS["looker"]
        setup = brand.setup({"base_url": "https://acme.cloud.looker.com"})
        assert brand.base_url(setup) == BASE
        assert brand.verify_url(setup, BASE) == f"{BASE}/user"

    def test_its_credential_is_an_api_key_pair_exchanged_at_login(self):
        brand = BRANDS["looker"]
        setup = brand.setup({"base_url": "https://acme.cloud.looker.com"})
        auth = brand.credential_auth(setup, client_id="cid", client_secret="${secret:looker}")
        assert auth == {
            "type": "oauth2_client_credentials",
            "client_id": "cid",
            "client_secret": "${secret:looker}",
            "token_url": f"{BASE}/login",
        }

    def test_its_shipped_spec_offers_the_metadata_as_tables(self):
        from provisa.openapi.mapper import parse_spec

        offered = {q.operation_id: q.path for q in parse_spec(BRANDS["looker"].spec())[0]}
        assert offered["all_lookml_models"] == "/lookml_models"
        assert offered["lookml_model_explore"] == (
            "/lookml_models/{lookml_model_name}/explores/{explore_name}"
        )
        assert offered["all_looks"] == "/looks"
        assert offered["all_dashboards"] == "/dashboards"


def _schema(name: str) -> dict:
    return BRANDS["looker"].spec()["components"]["schemas"][name]


def _undeclared(obj: dict, schema: str) -> list[str]:
    return sorted(set(obj) - set(_schema(schema)["properties"]))


class TestTheFixtureIsLookersShape:
    """Every key the fixture's answers carry is declared by the published spec's schema."""

    @pytest.mark.parametrize("key", sorted(FIXTURE["explores"]))
    def test_explore_joins_and_fields(self, key):
        explore = FIXTURE["explores"][key]
        assert _undeclared(explore, "LookmlModelExplore") == []
        for join in explore["joins"]:
            assert _undeclared(join, "LookmlModelExploreJoins") == [], join["name"]
        assert _undeclared(explore["fields"], "LookmlModelExploreFieldset") == []
        for kind in ("dimensions", "measures"):
            for f in explore["fields"][kind]:
                assert _undeclared(f, "LookmlModelExploreField") == [], f["name"]

    def test_models_connections_looks_dashboards(self):
        for model in FIXTURE["lookml_models"]:
            assert _undeclared(model, "LookmlModel") == []
            if model["explores"] is None:
                assert not model["has_content"]
                continue
            for nav in model["explores"]:
                assert _undeclared(nav, "LookmlModelNavExplore") == []
        for c in FIXTURE["connections"].values():
            assert _undeclared(c, "DBConnection") == []
        for look in FIXTURE["looks"]:
            assert _undeclared(look, "Look") == []
        for dash in FIXTURE["dashboards"]:
            assert _undeclared(dash, "DashboardBase") == []


SHOP = ("ecommerce", "orders")


class TestMetadata:
    async def test_views_are_tables_of_their_connection(self, api):
        meta = await metadata.fetch(api)
        # sql_table_name may give the relation an alias ("analytics.orders AS orders")
        assert meta.views[SHOP].backing == metadata.Backing(
            "postgres", "db.example.com", "shop", "analytics", "orders"
        )
        assert meta.views[("ecommerce", "regions")].backing.schema == "public"
        assert sorted(meta.views) == [
            ("ecommerce", "customers"),
            ("ecommerce", "fx_rates"),
            ("ecommerce", "order_facts"),
            ("ecommerce", "orders"),
            ("ecommerce", "regions"),
            ("ecommerce", "returns"),
            ("ecommerce", "stores"),
            ("finance", "customers"),
            ("finance", "orders"),
        ]

    async def test_a_model_with_no_content_lists_no_explores(self, api):
        assert (await metadata.fetch(api)).models == ["ecommerce", "finance"]

    async def test_a_derived_table_names_no_table(self, api):
        facts = (await metadata.fetch(api)).views[("ecommerce", "order_facts")]
        assert facts.backing is None
        assert facts.unresolved.startswith("derived table:")

    async def test_a_dimension_is_its_column_not_its_field_name(self, api):
        orders = (await metadata.fetch(api)).views[SHOP]
        by_field = {c.field: c for c in orders.columns}
        assert by_field["orders.id"].name == "order_id"
        assert by_field["orders.id"].primary_key
        assert by_field["orders.customer_id"].name == "cust_id"
        assert by_field["orders.billing_customer_id"].name == "bill_to"
        assert by_field["orders.gross"].name == "Order Total"
        assert by_field["orders.amount"].description == "Order total in US dollars"
        # a dimension group's raw timeframe is its column; its other timeframes truncate it
        assert by_field["orders.created_raw"].name == "created_at"
        assert "orders.created_date" not in by_field
        assert orders.dimension_columns["created_date"] is None
        # an expression is no column
        assert "orders.is_large" not in by_field

    async def test_a_view_joined_twice_is_read_once(self, api):
        customers = (await metadata.fetch(api)).views[("ecommerce", "customers")]
        assert [c.name for c in customers.columns] == ["id", "full_name", "region_code", "country"]

    async def test_a_view_is_read_per_model_with_the_fields_of_every_explore(self, api):
        meta = await metadata.fetch(api)
        # finance shows customers through order_analysis and, under another name, buyers
        finance = meta.views[("finance", "customers")]
        assert [c.name for c in finance.columns] == ["id", "full_name", "segment"]
        assert [c.name for c in meta.views[("ecommerce", "customers")].columns] == [
            "id",
            "full_name",
            "region_code",
            "country",
        ]

    async def test_joins_relate_columns_or_say_why_not(self, api):
        joins = (await metadata.fetch(api)).joins
        related = [
            (j.explore, j.from_view, j.from_column, j.to_view, j.to_column, j.cardinality)
            for j in joins
            if j.unresolved is None
        ]
        assert sorted(related) == [
            ("ecommerce.orders", "orders", "bill_to", "customers", "id", "many-to-one"),
            ("ecommerce.orders", "orders", "cust_id", "customers", "id", "many-to-one"),
            ("ecommerce.orders", "orders", "order_id", "order_facts", "order_id", "one-to-one"),
            ("ecommerce.orders", "orders", "store_id", "stores", "store_key", "many-to-one"),
            # an explore named otherwise than its view
            ("finance.order_analysis", "orders", "cust_id", "customers", "id", "many-to-one"),
        ]
        why = {j.to_view: j.unresolved for j in joins if j.unresolved}
        assert why == {
            "regions": "a join on more than one column pair is not read",
            "fx_rates": "sql_on is not an equality of two fields",
            "returns": "the join states no relationship",
        }

    async def test_measures_translate_exactly_or_say_why_not(self, api):
        meta = await metadata.fetch(api)
        measures = {m.name: m for m in meta.views[SHOP].measures}
        measures.update({m.name: m for m in meta.views[("ecommerce", "customers")].measures})
        assert measures["orders.count"].expression == "COUNT(*)"
        assert measures["orders.total_revenue"].expression == "SUM(amount_usd)"
        assert (
            measures["orders.total_revenue"].description == "Revenue in US dollars, before refunds"
        )
        assert measures["orders.average_order"].expression == "AVG(amount_usd)"
        assert measures["orders.gross_total"].expression == 'SUM("Order Total")'
        assert measures["customers.count"].expression == "COUNT(DISTINCT id)"
        untranslated = {n: m.unresolved for n, m in measures.items() if m.expression is None}
        assert untranslated == {
            "orders.completed_revenue": (
                "filtered measure: its Looker filter expressions are not translated"
            ),
            "orders.revenue_per_customer": "measure type 'number' is not translated",
            "orders.customer_revenue": "${customers.lifetime_value} is a field of another view",
            # a timeframe truncates its column: counting the column would count timestamps
            "orders.order_days": "${created_date} is not one column of view orders",
            "orders.amount_numeric": (
                "${TABLE}.amount_usd::numeric is not one column of view orders"
            ),
        }

    async def test_lookml_hidden_from_the_api_user_is_refused_by_name(self):
        hidden = {**FIXTURE["explores"]["ecommerce/orders"], "can_see_lookml": False}
        with pytest.raises(metadata.LookmlHidden, match="ecommerce.orders.*see_lookml"):
            metadata.read_explores([hidden], FIXTURE["connections"])

    async def test_an_explore_answered_without_its_joins_is_refused_by_name(self):
        holed = {**FIXTURE["explores"]["ecommerce/orders"], "joins": None}
        with pytest.raises(
            metadata.LookerAnswerIncomplete, match="explore ecommerce.orders with no joins"
        ):
            metadata.read_explores([holed], FIXTURE["connections"])

    async def test_looks_and_dashboards_are_read_in_pages(self, api, seen):
        found = await metadata.content(api)
        assert [lk["title"] for lk in found["looks"]] == ["Revenue by month"]
        assert [d["title"] for d in found["dashboards"]] == ["Sales overview"]

    async def test_a_refusal_carries_lookers_message(self, seen):
        async def none() -> dict[str, str]:
            return {}

        async with httpx.AsyncClient(transport=_transport(seen)) as client:
            with pytest.raises(LookerRefused, match=r"/lookml_models \(401\): Requires auth"):
                await metadata.fetch(LookerApi(BASE, none, client))


class TestHistory:
    async def _runs(self, api) -> list[dict]:
        return [run async for run in history.runs(api, 0)]

    async def test_every_run_is_read_across_pages_in_utc(self, api, seen):
        runs = await self._runs(api)
        assert [r["history.id"] for r in runs] == [900, 901, 905]
        asked = [json.loads(r.content) for r in seen if r.url.path.endswith("/queries/run/json")]
        assert [q["filters"] for q in asked] == [{"history.id": ">0"}, {"history.id": ">901"}]
        assert {q["limit"] for q in asked} == {"2"}
        assert {q["query_timezone"] for q in asked} == {"UTC"}
        assert {q["model"] + "/" + q["view"] for q in asked} == {"system__activity/history"}

    async def test_a_querys_sql_is_asked_for_once(self, api, seen):
        runs = await self._runs(api)
        sql_calls = [r.url.path for r in seen if r.url.path.endswith("/run/sql")]
        assert sql_calls == ["/api/4.0/queries/101/run/sql", "/api/4.0/queries/102/run/sql"]
        assert runs[0]["sql"] == runs[1]["sql"] == FIXTURE["query_sql"]["101"]
        assert runs[2]["sql"] is None
        assert "(404): Not found" in runs[2]["sql_refused"]

    async def test_each_run_is_a_statement_with_the_looker_user(self, api):
        runs = await self._runs(api)
        conn = FIXTURE["connections"]["warehouse"]
        first, second, third = (history.statement(r, conn, "shop-pg") for r in runs)
        assert first == {
            "statement_id": "900",
            "target_source_id": "shop-pg",
            "executed_at": datetime(2026, 12, 1, 9, 15, tzinfo=UTC),
            "database_name": "shop",
            "default_schema": None,
            "dialect": "postgres",
            "statement_text": FIXTURE["query_sql"]["101"],
            "db_user": None,
            "end_user": "ann@example.com",
            "client_application": "dashboard",
            "tool": "looker",
            "content_type": "dashboard",
            "content_id": "12",
            "duration_ms": 1250,
            "row_count": None,
            "outcome": "succeeded",
            "origin": "external",
        }
        # answered from Looker's cache: no runtime; a user with no email is named by their id
        assert second["duration_ms"] is None
        assert second["end_user"] == "4"
        assert (second["content_type"], second["content_id"]) == ("look", "7")
        assert third["outcome"] == "failed"
        assert third["db_user"] is None

    async def test_a_history_without_a_field_this_version_reads_is_refused(self, api, monkeypatch):
        monkeypatch.setitem(history.FIELDS, "history.not_a_field", "text")

        async def drops(path, body):
            return [{f: None for f in body["fields"] if f != "history.not_a_field"}]

        monkeypatch.setattr(api, "post", drops)
        with pytest.raises(history.HistoryChanged, match="history.not_a_field"):
            await self._runs(api)


class TestDiscovery:
    """The LookML as the BI model discovery proposes from (provisa.discovery.bi_model)."""

    SOURCES = (bi_model.RegisteredSource("shop-pg", "db.example.com", "shop"),)
    TABLES = (
        bi_model.RegisteredTable(
            1,
            "shop-pg",
            "analytics",
            "orders",
            "orders",
            frozenset({"order_id", "cust_id", "bill_to", "store_id", "amount_usd", "status"}),
        ),
        bi_model.RegisteredTable(
            2,
            "shop-pg",
            "analytics",
            "customers",
            "customers",
            frozenset({"id", "full_name", "region_code", "country"}),
        ),
    )

    async def _proposals(self, api) -> bi_model.Proposals:
        models = discovery.bi_models(await metadata.fetch(api), "looker-prod")
        assert [(m.source_id, m.name) for m in models] == [
            ("looker-prod", "ecommerce"),
            ("looker-prod", "finance"),
        ]
        return bi_model.propose(models[0], self.SOURCES, self.TABLES)

    async def test_each_model_proposes_from_its_own_views(self, api):
        finance = discovery.bi_models(await metadata.fetch(api), "looker-prod")[1]
        found = bi_model.propose(finance, self.SOURCES, self.TABLES)
        assert [(r.source_column, r.target_column) for r in found.relationships] == [
            ("cust_id", "id")
        ]
        assert {t.name: t.table_id for t in found.tables} == {"orders": 1, "customers": 2}

    async def test_views_propose_their_tables_on_the_source_that_reaches_them(self, api):
        tables = {t.name: t for t in (await self._proposals(api)).tables}
        assert (tables["orders"].source_id, tables["orders"].table_id) == ("shop-pg", 1)
        assert (tables["regions"].source_id, tables["regions"].table_id) == ("shop-pg", None)
        assert tables["regions"].backing.schema == "public"
        assert tables["order_facts"].source_id is None
        assert tables["order_facts"].unresolved.startswith("derived table:")

    async def test_joins_propose_relationships_between_registered_columns(self, api):
        found = await self._proposals(api)
        assert sorted(
            (r.source_table_id, r.source_column, r.target_table_id, r.target_column, r.cardinality)
            for r in found.relationships
        ) == [(1, "bill_to", 2, "id", "many-to-one"), (1, "cust_id", 2, "id", "many-to-one")]
        why = sorted(u.reason for u in found.unresolved)
        assert why == [
            "a join on more than one column pair is not read",
            "order_facts is backed by no registered table",
            "sql_on is not an equality of two fields",
            "stores is backed by no registered table",
            "the join states no relationship",
        ]

    async def test_measures_propose_metrics_exactly_or_say_why_not(self, api):
        metrics = {m.name: m for m in (await self._proposals(api)).metrics}
        assert (
            metrics["orders.total_revenue"].table_id,
            metrics["orders.total_revenue"].expression,
        ) == (
            1,
            "SUM(orders.amount_usd)",
        )
        assert metrics["orders.count"].expression == "COUNT(*)"
        assert metrics["customers.count"].expression == "COUNT(DISTINCT customers.id)"
        filtered = metrics["orders.completed_revenue"]
        assert filtered.expression is None
        assert filtered.unresolved.startswith("filtered measure")
        assert json.loads(filtered.definition)["filters"] == [
            {"field": "orders.status", "value": "complete"}
        ]

    async def test_descriptions_propose_glossary_terms(self, api):
        terms = {(t.of, t.of_name): t.definition for t in (await self._proposals(api)).terms}
        assert terms[("column", "orders.amount")] == "Order total in US dollars"
        assert terms[("column", "customers.name")] == "The customer's legal name"
        assert terms[("measure", "orders.total_revenue")] == "Revenue in US dollars, before refunds"


class TestTheCredential:
    """The stored API key pair is exchanged at /login, and every call carries the token."""

    async def test_the_key_pair_is_exchanged_at_login_for_a_bearer_token(self, monkeypatch, seen):
        from provisa.core.auth_models import ApiAuthOAuth2ClientCredentials

        logins: list[httpx.Request] = []

        def login(request: httpx.Request) -> httpx.Response:
            logins.append(request)
            return httpx.Response(
                200, json={"access_token": "tok", "token_type": "Bearer", "expires_in": 3600}
            )

        real = httpx.Client
        monkeypatch.setattr(
            httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(login), **kw)
        )
        brand = BRANDS["looker"]
        setup = brand.setup({"base_url": "https://acme.cloud.looker.com"})
        auth = ApiAuthOAuth2ClientCredentials(
            **brand.credential_auth(setup, client_id="cid-login-test", client_secret="sec")
        )
        async with httpx.AsyncClient(transport=_transport(seen)) as client:
            api = LookerApi(brand.base_url(setup), auth_headers(auth), client)
            assert [m["name"] for m in await api.paged("/lookml_models")][0] == "ecommerce"
        assert str(logins[0].url) == f"{BASE}/login"
        form = dict(httpx.QueryParams(logins[0].content.decode()))
        assert (form["client_id"], form["client_secret"]) == ("cid-login-test", "sec")

    async def test_a_registered_source_is_called_at_its_setup_with_its_stored_pair(
        self, monkeypatch
    ):
        from types import SimpleNamespace

        from provisa.api_source import openapi_endpoint

        row = SimpleNamespace(
            path=None,
            federation_hints={"brand": "looker"},
            brand_setup={"base_url": "https://acme.cloud.looker.com"},
        )

        class Conn:
            async def execute_core(self, _statement):
                return SimpleNamespace(fetchone=lambda: row)

        async def stored_auth(_conn, source_id):
            assert source_id == "looker-prod"
            return {
                "type": "oauth2_client_credentials",
                "client_id": "cid",
                "client_secret": "${secret:looker}",
                "token_url": f"{BASE}/login",
            }

        monkeypatch.setattr(openapi_endpoint, "stored_openapi_auth", stored_auth)
        at = await stored(Conn(), "looker-prod")
        assert at.base_url == BASE
        assert at.auth.token_url == f"{BASE}/login"

        row.federation_hints = {"brand": "datahub"}
        with pytest.raises(ValueError, match="not a Looker source"):
            await stored(Conn(), "looker-prod")
