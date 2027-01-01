# Copyright (c) 2026 Kenneth Stott
# Canary: 0b6e3f19-7a24-4c58-9d01-e2c4f8a7b365
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Cosmos DB source's built-in code (REQ-2491): written from the source's row and its registered
container tables, its credential a declared secret, and each read compiled into Cosmos DB SQL that
keeps every document the statement keeps -- its filters sent where exact, its limit only where every
filter was, and an order by one number column read as two queries per range."""

# Requirements: REQ-2491, REQ-2267, REQ-1982
from __future__ import annotations

from decimal import Decimal

import pytest

from provisa.codesource.bundle import BundleRefused
from provisa.cosmosdb import code_source as cc

pytestmark = pytest.mark.unit

_ENDPOINT = "https://acct.documents.azure.com:443/"


def _row(**kw) -> dict:
    row = {
        "host": _ENDPOINT,
        "database": "shop",
        "password_ref": "${secret:cosmos_key}",
        "federation_hints": {},
    }
    row.update(kw)
    return row


def _column(name: str, data_type: str, path: str | None = None, kind: str | None = None) -> dict:
    return {
        "column_name": name,
        "data_type": data_type,
        "path": path,
        "native_filter_type": kind,
    }


def _table(name: str, *columns: dict, query: str | None = None, source: str = "cosmos") -> dict:
    return {
        "source_id": source,
        "schema_name": "shop",
        "table_name": name,
        "query_template": query,
        "columns": list(columns),
    }


ORDERS = _table(
    "orders",
    _column("id", "varchar"),
    _column("total", "double"),
    _column("count", "integer"),
    _column("amount", "numeric(10,2)"),
    _column("paid", "boolean"),
    _column("city", "text", "address.city"),
    _column("placed", "date"),
    _column("at", "timestamptz"),
    _column("meta", "json"),
    _column("rid", "varchar", "_rid"),
)


def _config() -> dict:
    config, _, _ = cc.configuration("cosmos", _row(), [ORDERS])
    return config


def _read(**context) -> dict:
    given = {"filters": [], "order_by": [], "limit": None, "columns": ["id"], **context}
    return cc.compiled_read(_config(), "orders", given)


# -- the source -----------------------------------------------------------------------------------


def test_the_account_key_is_a_declared_secret_never_its_value():
    config, secrets, unserved = cc.configuration("cosmos", _row(), [ORDERS])
    assert secrets == {"credential": "${secret:cosmos_key}"}
    assert config["secret"] == {"$secret": "credential"}
    assert (config["endpoint"], config["database"], config["auth"]) == (_ENDPOINT, "shop", "key")
    assert unserved == {}


def test_an_entra_service_principal_names_its_tenant_and_client():
    hints = {"auth": "entra", "tenant_id": "t1", "client_id": "c1"}
    config, secrets, _ = cc.configuration("cosmos", _row(federation_hints=hints), [])
    assert (config["auth"], config["tenant_id"], config["client_id"]) == ("entra", "t1", "c1")
    assert secrets == {"credential": "${secret:cosmos_key}"}


def test_an_endpoint_given_as_a_reference_is_declared_too():
    config, secrets, _ = cc.configuration("cosmos", _row(host="${env:COSMOS_URL}"), [])
    assert config["endpoint"] == {"$secret": "endpoint"}
    assert secrets["endpoint"] == "${env:COSMOS_URL}"


@pytest.mark.parametrize(
    ("kw", "said"),
    [
        ({"password_ref": "C2y6yDjf5"}, "credential_not_reference"),
        ({"host": "acct.documents.azure.com"}, "account endpoint URL"),
        ({"database": ""}, "database is required"),
        ({"password_ref": ""}, "account key is required"),
        ({"federation_hints": {"auth": "entra", "tenant_id": "t1"}}, "needs client_id"),
        ({"federation_hints": {"auth": "sas"}}, "auth is 'key' or 'entra'"),
    ],
)
def test_a_source_the_code_cannot_sign_in_as_is_refused_by_name(kw, said):
    with pytest.raises(BundleRefused) as refused:
        cc.configuration("cosmos", _row(**kw), [])
    assert said in f"{refused.value.code} {refused.value}"
    assert "C2y6yDjf5" not in str(refused.value)


# -- the tables -----------------------------------------------------------------------------------


def test_only_container_tables_of_the_source_are_served():
    query_table = _table("big", _column("id", "varchar"), query='{"container":"o","query":"x"}')
    keyed = _table(
        "by_customer", _column("id", "varchar"), _column("_nf_c", "text", kind="partition_key")
    )
    other = _table("elsewhere", _column("id", "varchar"), source="other")
    served, refused = cc.tables_of("cosmos", [ORDERS, query_table, keyed, other])
    assert list(served) == ["orders"] and refused == {}
    assert served["orders"]["columns"][5] == {
        "name": "city",
        "path": "address.city",
        "type": "text",
    }


def test_a_table_of_a_type_no_document_value_is_read_into_is_not_served():
    odd = _table("odd", _column("id", "varchar"), _column("u", "uuid"))
    served, refused = cc.tables_of("cosmos", [odd])
    assert served == {} and "odd.u" in refused["odd"] and "uuid" in refused["odd"]


def test_each_table_is_a_function_of_its_rows_typed_as_registered(tmp_path):
    cc.write_code(tmp_path, _config())
    manifest = cc.CosmosCode.load(tmp_path).manifest()
    export = manifest.export("orders")
    fields = {f.name: f.shape for f in manifest.types[export.returns.name].fields}
    assert list(fields) == [c["column_name"] for c in ORDERS["columns"]]
    operations = cc.operations(_config())
    assert operations["tables"]["orders"]["columns"]["amount"] == {
        "decoding": "decimal",
        "type": "numeric(10,2)",
    }


def test_the_serves_as_table_hook_keeps_parameterised_tables_on_the_python_reader():
    from types import SimpleNamespace

    keyed = _table(
        "by_customer", _column("id", "varchar"), _column("_nf_c", "text", kind="partition_key")
    )
    state = SimpleNamespace(tables=[keyed])
    assert cc.serves_as_table(state, "cosmos", "by_customer") is False


# -- the reads ------------------------------------------------------------------------------------


def test_the_columns_read_are_projected_and_a_dropped_system_field_is_read_from_none():
    read = _read(columns=["id", "city", "rid"])
    (query,) = read["queries"]
    assert query == {
        "query": 'SELECT VALUE {"v0": c["id"], "v1": c["address"]["city"]} FROM c',
        "parameters": [],
    }
    assert read["aliases"] == {"id": "v0", "city": "v1"} and read["stop"] is None


def test_exact_filters_are_sent_as_parameters():
    read = _read(
        filters=[
            {"column": "total", "op": "gte", "value": 10.5},
            {"column": "count", "op": "in", "value": [1, 2]},
            {"column": "paid", "op": "eq", "value": True},
            {"column": "city", "op": "ne", "value": "Oslo"},
            {"column": "id", "op": "like", "value": "a[1]%\\_"},
        ]
    )
    (query,) = read["queries"]
    assert query["query"] == (
        'SELECT VALUE {"v0": c["id"]} FROM c WHERE (c["total"] >= @p0) AND '
        '(c["count"] IN (@p1, @p2)) AND (c["paid"] = @p3) AND (c["address"]["city"] != @p4) '
        "AND (c[\"id\"] LIKE @p5 ESCAPE '\\\\')"
    )
    assert [p["value"] for p in query["parameters"]] == [10.5, 1, 2, True, "Oslo", "a\\[1]%\\_"]


@pytest.mark.parametrize(
    "given",
    [
        {"column": "city", "op": "gt", "value": "M"},  # a text range: collations differ
        {"column": "placed", "op": "eq", "value": "2025-03-02"},  # ISO text has many forms
        {"column": "at", "op": "lt", "value": "2025-03-02T00:00:00"},
        {"column": "meta", "op": "eq", "value": "{}"},
        {
            "column": "amount",
            "op": "lt",
            "value": Decimal("0.10000000000000001"),
        },  # a double rounds it
        # A scaled decimal: the engine compares 12.499 rounded to 12.50, Cosmos 12.499 itself.
        {"column": "amount", "op": "eq", "value": Decimal("12.5")},
        {"column": "rid", "op": "eq", "value": "x"},  # read as null by the reader
        {"column": "total", "op": "eq", "value": None},
    ],
)
def test_a_filter_that_could_drop_a_kept_row_is_not_sent_and_the_limit_with_it(given):
    read = _read(filters=[given], limit=5)
    (query,) = read["queries"]
    assert "WHERE" not in query["query"] and "TOP" not in query["query"]
    assert read["stop"] is None and read["plain"] is None


def test_a_limit_with_no_order_is_a_top_and_a_stop():
    read = _read(filters=[{"column": "total", "op": "gt", "value": 1}], limit=3)
    (query,) = read["queries"]
    assert query["query"].startswith("SELECT TOP 3 VALUE")
    assert read["stop"] == 3


def test_an_order_by_one_number_reads_its_valued_and_unvalued_documents_apart():
    read = _read(order_by=[{"column": "total", "descending": True, "nulls_first": True}], limit=2)
    valued, unvalued = read["queries"]
    assert valued["query"] == (
        'SELECT TOP 2 VALUE {"v0": c["id"]} FROM c WHERE (IS_DEFINED(c["total"]) AND '
        'NOT IS_NULL(c["total"])) ORDER BY c["total"] DESC'
    )
    assert unvalued["query"] == (
        'SELECT TOP 2 VALUE {"v0": c["id"]} FROM c WHERE (NOT IS_DEFINED(c["total"]) OR '
        'IS_NULL(c["total"]))'
    )
    assert read["stop"] is None
    # Sent instead where the container does not index every path (an ORDER BY is refused there).
    assert read["plain"] == [{"query": 'SELECT VALUE {"v0": c["id"]} FROM c', "parameters": []}]


@pytest.mark.parametrize(
    "order_by",
    [
        [{"column": "id", "descending": False, "nulls_first": False}],  # text: collations differ
        [{"column": "amount", "descending": False, "nulls_first": False}],  # a scaled decimal
        [
            {"column": "total", "descending": False, "nulls_first": False},
            {"column": "count", "descending": False, "nulls_first": False},
        ],
    ],
)
def test_another_order_sends_no_limit(order_by):
    read = _read(order_by=order_by, limit=2)
    (query,) = read["queries"]
    assert "TOP" not in query["query"] and "ORDER BY" not in query["query"]
    assert read["stop"] is None


def test_a_read_naming_a_column_the_table_lacks_is_refused():
    with pytest.raises(cc.ReadRefused, match="orders has no column nope"):
        _read(columns=["nope"])


@pytest.mark.parametrize("engine_attaches_it", [True, False])
def test_a_container_table_the_engine_does_not_attach_is_read_by_the_python_reader(
    monkeypatch, engine_attaches_it
):
    """REQ-2491: a container table is read per statement by the Python reader wherever the engine
    does not attach it -- its source's code refused (a credential written in the config) or not
    yet prepared, or a landing TTL -- as a code table not attached is read in its worker."""
    from types import SimpleNamespace

    from provisa.api.data.materialization import is_native_read
    from provisa.codesource import attach

    monkeypatch.setattr(attach, "attached", lambda state, table: engine_attaches_it)
    state = SimpleNamespace(source_types={"cosmos": "cosmosdb"})
    container = {"source_id": "cosmos", "query_template": None, "columns": ORDERS["columns"]}
    assert is_native_read(container, state.source_types, state) is not engine_attaches_it
