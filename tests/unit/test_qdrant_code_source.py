# Copyright (c) 2026 Kenneth Stott
# Canary: 8e2b4f71-0c3a-4d95-a6e8-1f7d29b5c034
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2491: a Qdrant source's collection tables as a built-in code source -- the configuration
written from its row and registered tables, each read context compiled into one Qdrant scroll in
the driver's filter forms, and which engine-answered parts the engine reads through it."""

# Requirements: REQ-2491, REQ-2267

from __future__ import annotations

import sqlglot
import pytest

from provisa.codesource.bundle import BundleRefused
from provisa.qdrant import code_source as qc

pytestmark = pytest.mark.unit


def _column(name: str, data_type: str, path: str | None = None, **more) -> dict:
    return {"column_name": name, "data_type": data_type, "path": path, **more}


TABLE = {
    "id": 9,
    "source_id": "vec",
    "schema_name": "default",
    "table_name": "docs",
    "query_template": None,
    "columns": [
        _column("id", "bigint", "@id"),
        _column("title", "text"),
        _column("pages", "integer", "meta.pages"),
        _column("score", "double"),
        _column("ok", "boolean"),
        _column("at", "timestamptz"),
        _column("price", "numeric"),
        _column("body_vec", "json", "@vector.text"),
    ],
}
SEARCH = {**TABLE, "id": 10, "table_name": "near", "query_template": "{}"}
ROW = {"host": "http://qdrant.internal", "port": None, "username": None, "password_ref": None}


@pytest.fixture(autouse=True)
def _free_org(monkeypatch):
    from provisa.security import sandbox_egress

    monkeypatch.setattr(sandbox_egress, "held_here", lambda org_id=None: False)


def _config() -> dict:
    config, _, refused = qc.configuration("vec", ROW, [TABLE, SEARCH])
    assert refused == {}
    return config


def _context(**given) -> dict:
    return {"filters": [], "order_by": [], "limit": None, "columns": ["id"], **given}


@pytest.mark.parametrize(
    ("host", "url"),
    [
        ("http://qdrant.internal", "http://qdrant.internal:6333"),
        ("https://q.example.com:443/prefix/", "https://q.example.com:443/prefix"),
        ("http://[::1]:7000", "http://[::1]:7000"),
    ],
)
def test_the_url_is_the_one_qdrants_client_reaches(host, url):
    assert qc.rest_url("vec", host) == url


@pytest.mark.parametrize("host", ["qdrant.internal", "ftp://q", "http://"])
def test_a_host_that_is_not_the_instances_url_is_refused_by_name(host):
    with pytest.raises(BundleRefused) as refused:
        qc.connection("vec", host, None, None, None, {})
    assert refused.value.code == "codesource.qdrant_host_not_url"


def test_a_key_given_as_a_value_serves_no_table_and_a_reference_is_declared():
    reached, secrets = qc.connection("vec", "http://q", None, None, "plain-key", {})
    assert reached == {"url": "http://q:6333", "api_key": None} and secrets == {}
    config, _, refused = qc.configuration("vec", {**ROW, "password_ref": "plain-key"}, [TABLE])
    assert config["tables"] == {} and list(refused) == ["docs"]
    assert "plain-key" not in str(config) + str(refused)
    reached, secrets = qc.connection("vec", "http://q", None, None, "${secret:qdrant}", {})
    assert reached == {"url": "http://q:6333", "api_key": {"$secret": "credential"}}
    assert secrets == {"credential": "${secret:qdrant}"}


def test_a_search_table_is_not_the_codes_and_a_collection_table_is():
    config = _config()
    assert list(config["tables"]) == ["docs"]
    assert config["tables"]["docs"]["collection"] == "docs"
    assert config["tables"]["docs"]["columns"][1] == {
        "name": "title",
        "path": "title",
        "type": "text",
    }


def test_a_column_with_no_live_read_refuses_its_table_alone():
    odd = {**TABLE, "id": 11, "table_name": "odd", "columns": [_column("u", "uuid")]}
    config, _, refused = qc.configuration("vec", ROW, [TABLE, odd])
    assert list(config["tables"]) == ["docs"]
    assert refused == {"odd": "odd.u: a Qdrant column of type 'uuid' has no live read"}


def test_a_held_orgs_tables_are_not_served(monkeypatch):
    from provisa.security import sandbox_egress

    monkeypatch.setattr(sandbox_egress, "held_here", lambda org_id=None: True)
    config, _, refused = qc.configuration("vec", ROW, [TABLE])
    assert config["tables"] == {}
    assert list(refused) == ["docs"]


def test_the_operations_name_each_columns_path_type_and_decoding():
    operations = qc.operations(_config())
    assert operations["type"] == "qdrant" and operations["url"] == "http://qdrant.internal:6333"
    assert operations["api_key"] is None
    assert operations["tables"]["docs"]["columns"]["at"] == {
        "path": "at",
        "type": "timestamptz",
        "decoding": "timestamp",
    }


def test_the_declarations_type_each_column_as_registered():
    manifest = qc.QdrantCode(_config()).manifest()
    assert [e.name for e in manifest.exports] == ["docs"]


@pytest.mark.parametrize(
    ("given", "held"),
    [
        ({"op": "eq", "value": "a"}, {"key": "title", "match": {"value": "a"}}),
        ({"op": "in", "value": ["a", "b"]}, {"key": "title", "match": {"any": ["a", "b"]}}),
        (
            {"op": "ne", "value": "a"},
            {
                "must_not": [
                    {"key": "title", "match": {"value": "a"}},
                    {"is_empty": {"key": "title"}},
                ]
            },
        ),
    ],
)
def test_a_text_filter_has_the_drivers_form(given, held):
    read = qc.compiled_read(
        _config(), "docs", _context(filters=[{"column": "title", **given}], limit=3)
    )
    assert read["body"]["filter"] == {"must": [held]}
    assert read["limit"] == 3


def test_numbers_booleans_and_ids_have_the_drivers_forms():
    filters = [
        {"column": "score", "op": "eq", "value": 2.5},
        {"column": "score", "op": "lt", "value": 9},
        {"column": "ok", "op": "in", "value": [True]},
        {"column": "id", "op": "in", "value": [1, 2]},
        {"column": "id", "op": "ne", "value": 3},
    ]
    read = qc.compiled_read(_config(), "docs", _context(filters=filters))
    assert read["body"]["filter"]["must"] == [
        {"key": "score", "range": {"gte": 2.5, "lte": 2.5}},
        {"key": "score", "range": {"lt": 9}},
        {"should": [{"key": "ok", "match": {"value": True}}]},
        {"has_id": [1, 2]},
        {"must_not": [{"has_id": [3]}]},
    ]


@pytest.mark.parametrize(
    "given",
    [
        {"column": "pages", "op": "gt", "value": 3},  # a dotted path: sent, not exact
        {"column": "title", "op": "like", "value": "a%"},
        {"column": "at", "op": "gt", "value": {"$date": "2024-01-01T00:00:00+00:00"}},
        {"column": "price", "op": "eq", "value": {"$decimal": "1.5"}},
        {"column": "id", "op": "eq", "value": -1},
        {"column": "body_vec", "op": "eq", "value": "x"},
        {"column": "title", "op": "eq", "value": 3},
    ],
)
def test_a_filter_not_sent_exactly_drops_the_limit(given):
    read = qc.compiled_read(_config(), "docs", _context(filters=[given], limit=3))
    assert read["limit"] is None


def test_the_limit_is_sent_only_in_the_scrolls_own_order():
    config = _config()
    own = [{"column": "id", "descending": False}]
    assert qc.compiled_read(config, "docs", _context(order_by=own, limit=4))["limit"] == 4
    other = [{"column": "title", "descending": False}]
    assert qc.compiled_read(config, "docs", _context(order_by=other, limit=4))["limit"] is None


def test_only_the_fields_and_vectors_read_are_asked_for():
    read = qc.compiled_read(
        _config(), "docs", _context(columns=["id", "pages", "title", "body_vec"])
    )
    assert read["body"]["with_payload"] == ["meta", "title"]
    assert read["body"]["with_vector"] == ["text"]
    assert "filter" not in read["body"]


def test_a_read_with_no_context_or_an_unknown_column_is_refused():
    with pytest.raises(qc.ReadRefused):
        qc.compiled_read(_config(), "docs", None)
    with pytest.raises(qc.ReadRefused):
        qc.compiled_read(_config(), "docs", _context(columns=["nope"]))


def _part(sql: str):
    return sqlglot.parse_one(sql, read="postgres")


@pytest.mark.parametrize(
    ("sql", "through_code"),
    [
        ('SELECT "title" FROM "docs" WHERE "title" = \'a\'', True),
        ('SELECT "title" FROM "docs" WHERE "id" IN (1, 2) AND "score" > 3', True),
        ('SELECT "title" FROM "docs" WHERE "title" = \'a\' OR "score" > 3', False),
        ('SELECT "title" FROM "docs" WHERE "title" IS NULL', False),
        ('SELECT "title" FROM "docs" WHERE "pages" > 3', False),
        ('SELECT "title" FROM "docs" WHERE "ok" = TRUE', False),
        ('SELECT "title" FROM "docs" WHERE "title" = \'a\' LIMIT 5', False),
        ('SELECT "title" FROM "docs"', False),
    ],
)
def test_a_part_is_read_through_the_code_only_where_every_condition_is_sent_exactly(
    sql, through_code
):
    assert qc.reads_part(TABLE, _part(sql)) is through_code


# -- the save (REQ-2491): written from its tables, as a Cosmos DB source's is ----------------------


def test_qdrant_cosmosdb_neo4j_and_sparql_code_is_written_from_their_tables_never_at_a_save():
    from provisa.codesource import builtin

    assert builtin.TABLE_WRITTEN_TYPES == {"cosmosdb", "qdrant", "neo4j", "sparql"}
    for source_type in builtin.TABLE_WRITTEN_TYPES:
        assert source_type in builtin.BUILTIN_TYPES
        assert not builtin.written_at_save(source_type)


async def _saved(monkeypatch, source_type: str, host: str, password: str):
    from types import SimpleNamespace

    from provisa.api import app
    from provisa.api.admin._code_source_registration import record_code
    from provisa.codesource import builtin
    from provisa.federation.engine import build_duckdb_engine

    engine = SimpleNamespace(engine=build_duckdb_engine())
    monkeypatch.setattr(app.state, "federation_engine", engine, raising=False)
    row = {
        "host": host,
        "port": 0,
        "database": "",
        "username": "",
        "password_ref": password,
        "federation_hints": {},
    }
    mapping: dict = {}
    refused = await record_code(
        "vec",
        source_type,
        mapping,
        None,
        base_url=None,
        reached=builtin.reached_of(source_type, row),
    )
    assert mapping == {}  # nothing is written or recorded at the save
    return refused


async def test_a_qdrant_save_is_refused_by_name_for_a_host_that_is_no_url(monkeypatch):
    refused = await _saved(monkeypatch, "qdrant", "qdrant.internal", "")
    assert refused is not None and not refused.success
    assert refused.code == "codesource.qdrant_host_not_url"
    assert await _saved(monkeypatch, "qdrant", "http://qdrant.internal", "plain-key") is None


async def test_a_cosmosdb_save_is_not_checked_for_its_code(monkeypatch):
    """A Cosmos DB source its code cannot be written for (a key given as a value) is saved, and
    read by its Python reader."""
    assert await _saved(monkeypatch, "cosmosdb", "https://acct.example", "plain-key") is None
