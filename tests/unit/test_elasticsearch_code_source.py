# Copyright (c) 2026 Kenneth Stott
# Canary: 0d3a7e58-61c2-4b9f-a8d4-2f5c7b91e063
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An Elasticsearch source's built-in code (REQ-2487): its tables from the index mappings, nested
fields flattened and the indices of an alias or a pattern merged, defined tables kept, a table
discovery refuses left to the source's reader; and each read's filters, columns, order and limit
compiled into the ``_search`` request the worker sends, every filter sent as a query that keeps
every row the filter keeps, the limit sent only where every filter and the order were sent
exactly."""

# Requirements: REQ-2487, REQ-250, REQ-251, REQ-252

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import pytest

from provisa.codesource.bundle import BundleRefused
from provisa.elasticsearch import code_source as ec

pytestmark = pytest.mark.unit

MAPPINGS = {
    "reviews": {
        "mappings": {
            "properties": {
                "review_id": {"type": "keyword"},
                "rating": {"type": "integer"},
                "score": {"type": "float"},
                "text": {"type": "text"},
                "title": {
                    "type": "text",
                    "fields": {"keyword": {"type": "keyword", "ignore_above": 256}},
                },
                "sku": {"type": "keyword", "ignore_above": 8},
                "email": {"type": "keyword", "normalizer": "lowercase"},
                "verified": {"type": "boolean"},
                "at": {"type": "date"},
                "at_ns": {"type": "date_nanos"},
                "author": {"properties": {"name": {"type": "keyword"}}},
                "comments": {
                    "type": "nested",
                    "properties": {"by": {"type": "keyword"}},
                },
                "secret": {"type": "keyword", "index": False},
            }
        }
    },
    "logs-1": {"mappings": {"properties": {"level": {"type": "keyword"}}}},
    "logs-2": {"mappings": {"properties": {"level": {"type": "keyword"}}}},
    "mixed-1": {"mappings": {"properties": {"code": {"type": "keyword"}}}},
    "mixed-2": {"mappings": {"properties": {"code": {"type": "long"}}}},
    ".kibana": {"mappings": {"properties": {"x": {"type": "keyword"}}}},
    "empty": {"mappings": {}},
}
ALIASES = {
    "logs-1": {"aliases": {"logs": {}}},
    "logs-2": {"aliases": {"logs": {}}},
    "reviews": {"aliases": {}},
}


def _tables(defined: list[tuple[dict, dict]] | None = None) -> dict:
    return ec.tables_of(MAPPINGS, ALIASES, defined or [])


def _config(tables: dict | None = None) -> dict:
    return {
        "server": "http://es:9200",
        "user": None,
        "password": None,
        "tables": _tables() if tables is None else tables,
    }


def _column(table: dict, name: str) -> dict:
    return next(c for c in table["columns"] if c["name"] == name)


# -- the tables -----------------------------------------------------------------------------------


def test_each_index_and_alias_is_a_table_but_the_hidden_and_the_fieldless():
    assert set(_tables()) == {"reviews", "logs-1", "logs-2", "logs", "mixed-1", "mixed-2"}


def test_nested_fields_are_flattened_as_register_table_names_them():
    reviews = _tables()["reviews"]
    names = [c["name"] for c in reviews["columns"]]
    assert "author_name" in names and "comments_by" in names
    assert _column(reviews, "author_name")["path"] == "author.name"


def test_an_alias_reads_its_indices_merged():
    logs = _tables()["logs"]
    assert logs["index"] == "logs"
    assert [c["name"] for c in logs["columns"]] == ["level"]
    assert _column(logs, "level")["facts"] == {"kind": "keyword", "ignore_above": None}


def test_a_pattern_whose_indices_type_a_field_differently_is_left_to_the_reader(caplog):
    defined = [
        ({"name": "mixed", "index": "mixed-*"}, {k: MAPPINGS[k] for k in ("mixed-1", "mixed-2")})
    ]
    with caplog.at_level(logging.WARNING):
        tables = _tables(defined)
    assert "mixed" not in tables
    assert "'mixed'" in caplog.text and "code" in caplog.text


def test_a_defined_table_keeps_its_index_and_its_columns():
    defined = [
        (
            {
                "name": "review_authors",
                "index": "rev*",
                "columns": [
                    {"name": "who", "data_type": "varchar", "path": "author.name"},
                    {"name": "rating", "data_type": "integer"},
                ],
            },
            {"reviews": MAPPINGS["reviews"]},
        )
    ]
    table = _tables(defined)["review_authors"]
    assert table["index"] == "rev*"
    assert [(c["name"], c["path"], c["decoding"]) for c in table["columns"]] == [
        ("who", "author.name", "text"),
        ("rating", "rating", "integer"),
    ]


def test_columns_are_declared_as_the_mapping_types_them():
    manifest = ec.ElasticsearchCode(_config()).manifest()
    row = manifest.types["reviews_row"]
    kinds = {f.name: f for f in row.fields}
    assert set(kinds) >= {"rating", "score", "verified", "at", "text"}
    reviews = _tables()["reviews"]
    assert _column(reviews, "rating")["decoding"] == "integer"
    assert _column(reviews, "score")["decoding"] == "double"
    assert _column(reviews, "verified")["decoding"] == "boolean"
    assert _column(reviews, "at")["decoding"] == "timestamp"
    assert _column(reviews, "at")["dated"] is True
    assert _column(reviews, "text")["decoding"] == "text"


# -- the source -----------------------------------------------------------------------------------


def test_the_cluster_is_reached_as_its_reader_reaches_it():
    assert ec.cluster("es", 9200, None, None, {}).server == "http://es:9200"
    assert ec.cluster("es", 9243, None, None, {"tls": True}).server == "https://es:9243"
    assert (
        ec.cluster("https://cloud.es:443/", None, None, None, {}).server == "https://cloud.es:443"
    )
    # A credential is sent only when both the user and the password are given.
    assert ec.cluster("es", 9200, "elastic", None, {}).user is None
    found = ec.cluster("es", 9200, "elastic", "${env:ES_PASSWORD}", {})
    assert (found.user, found.password) == ("elastic", "${env:ES_PASSWORD}")


def test_a_cluster_without_a_host_is_refused_by_name():
    with pytest.raises(ec.ConfigRefused, match="host"):
        ec.cluster("", 9200, None, None, {})
    with pytest.raises(ec.ConfigRefused, match="port"):
        ec.cluster("es", None, None, None, {})


def test_a_literal_password_is_refused_and_a_reference_declared():
    with pytest.raises(BundleRefused):
        ec.declared_secrets(ec.Cluster("http://es:9200", "elastic", "hunter2"))
    assert ec.declared_secrets(ec.Cluster("http://es:9200", "elastic", "${secret:es}")) == {
        "credential": "${secret:es}"
    }


def test_the_password_is_written_as_its_declared_secret(tmp_path):
    config = {**_config(), "user": "elastic", "password": "${secret:es}"}
    ec.write_code(tmp_path, config)
    written = json.loads((tmp_path / ec.CONFIG_FILE).read_text())
    assert written["password"] == {"$secret": "credential"}
    assert "${secret:es}" not in (tmp_path / ec.CONFIG_FILE).read_text()


# -- the reads ------------------------------------------------------------------------------------


def _read(columns=("review_id",), filters=(), order_by=(), limit=None) -> tuple[dict, dict]:
    context = {
        "columns": list(columns),
        "filters": [{"column": c, "op": op, "value": v} for c, op, v in filters],
        "order_by": [{"column": c, "descending": d, "nulls_first": n} for c, d, n in order_by],
        "limit": limit,
    }
    compiled = ec.compiled_read(_config(), "reviews", context)
    return compiled, json.loads(compiled["search"])


def _query(search: dict) -> list[dict]:
    return search["query"]["bool"]["filter"]


def test_an_exact_filter_and_limit_reach_elasticsearch():
    compiled, search = _read(filters=[("review_id", "eq", "r1")], limit=5)
    assert compiled["path"] == "/reviews/_search"
    assert _query(search) == [{"term": {"review_id": "r1"}}]
    assert compiled["stop_at"] == 5 and search["size"] == ec.PLAIN_PAGE
    assert search["_source"] == ["review_id"]
    # A hit counts towards the limit where the field filtered by is read through no list.
    assert compiled["plain"] == ["review_id"]
    # Elasticsearch refuses track_total_hits turned off in a scroll.
    assert "track_total_hits" not in search


def test_only_the_columns_read_are_asked_for_and_a_date_from_its_fields():
    _, search = _read(columns=["review_id", "author_name", "at"])
    assert search["_source"] == ["review_id", "author.name"]
    assert search["fields"] == [{"field": "at", "format": "epoch_millis"}]
    _, count = _read(columns=[])
    assert count["_source"] is False and "fields" not in count
    assert count["query"] == {"match_all": {}}


def test_a_text_equality_is_a_match_and_the_limit_is_then_not_sent():
    compiled, search = _read(filters=[("text", "eq", "the battery dies")], limit=5)
    assert _query(search) == [
        {
            "match": {
                "text": {"query": "the battery dies", "operator": "and", "zero_terms_query": "all"}
            }
        }
    ]
    assert compiled["stop_at"] is None and search["size"] == ec.PAGE


def test_a_text_field_is_filtered_by_its_keyword_sub_field_where_it_indexes_the_value():
    compiled, search = _read(filters=[("title", "eq", "Great")], limit=3)
    assert _query(search) == [{"term": {"title.keyword": "Great"}}]
    assert compiled["stop_at"] == 3
    # Past its ignore_above the sub-field holds nothing: the analyzed field's match is sent.
    long = "x" * 300
    compiled, search = _read(filters=[("title", "eq", long)], limit=3)
    assert list(_query(search)[0]) == ["match"] and compiled["stop_at"] is None


def test_a_value_past_ignore_above_is_not_sent_as_a_term():
    compiled, search = _read(filters=[("sku", "eq", "far-too-long-a-sku")], limit=1)
    assert search["query"] == {"match_all": {}} and compiled["stop_at"] is None
    _, search = _read(filters=[("sku", "eq", "short")])
    assert _query(search) == [{"term": {"sku": "short"}}]
    _, search = _read(filters=[("sku", "gt", "a")])
    assert search["query"] == {"match_all": {}}


def test_numbers_booleans_and_ranges_are_sent_exactly():
    compiled, search = _read(
        filters=[("rating", "gte", 2), ("rating", "lt", 5), ("verified", "eq", True)], limit=10
    )
    assert _query(search) == [
        {"range": {"rating": {"gte": 2}}},
        {"range": {"rating": {"lt": 5}}},
        {"term": {"verified": True}},
    ]
    assert compiled["stop_at"] == 10


def test_an_inequality_keeps_documents_holding_another_value():
    _, search = _read(filters=[("rating", "ne", 3)])
    assert _query(search) == [
        {
            "bool": {
                "filter": [{"exists": {"field": "rating"}}],
                "must_not": [{"term": {"rating": 3}}],
            }
        }
    ]


def test_no_text_filter_a_list_read_as_its_json_text_meets_is_sent():
    """tags ["a", "b"] is read as the text '["a", "b"]', which the index holds no term of."""
    not_sent = [
        ("review_id", "ne", "a"),  # '["a", "b"]' <> 'a' holds; must_not term a would drop it
        ("review_id", "eq", '["a", "b"]'),
        ("review_id", "in", ["r1", '["a", "b"]']),
        ("review_id", "lt", "b"),  # '[' sorts before 'b'
        ("review_id", "gte", "A"),  # and after 'A'
        ("review_id", "like", "%a%b%"),
        ("review_id", "like", "_x"),
        ("review_id", "like", "[%"),
        ("text", "eq", '["the battery dies"]'),
        ("email", "eq", '["A@x.io"]'),
        ("sku", "ne", "short"),  # a value past ignore_above holds no term either
    ]
    for column, op, value in not_sent:
        compiled, search = _read(filters=[(column, op, value)], limit=1)
        assert search["query"] == {"match_all": {}}, (column, op, value)
        assert compiled["stop_at"] is None
    sent = [
        ("review_id", "gt", "a", {"range": {"review_id": {"gt": "a"}}}),
        ("review_id", "lte", "Z", {"range": {"review_id": {"lte": "Z"}}}),
        ("review_id", "like", "r%", {"wildcard": {"review_id": {"value": "r*"}}}),
        ("review_id", "like", "\\%x%", {"wildcard": {"review_id": {"value": "%x*"}}}),
    ]
    for column, op, value, query in sent:
        compiled, search = _read(filters=[(column, op, value)], limit=1)
        assert _query(search) == [query], (column, op, value)
        assert compiled["stop_at"] == 1


def test_a_rounded_number_a_nested_field_and_an_unindexed_field_are_not_sent():
    for column, value in (("score", 1.5), ("comments_by", "ann"), ("secret", "s")):
        compiled, search = _read(filters=[(column, "eq", value)], limit=1)
        assert search["query"] == {"match_all": {}}, column
        assert compiled["stop_at"] is None


def test_a_normalized_keyword_equality_is_sent_but_not_as_exact():
    compiled, search = _read(filters=[("email", "eq", "A@x.io")], limit=1)
    assert _query(search) == [{"term": {"email": "A@x.io"}}] and compiled["stop_at"] is None


def test_like_is_a_wildcard_its_own_wildcards_escaped():
    _, search = _read(filters=[("review_id", "like", "r_*%")])
    assert _query(search) == [{"wildcard": {"review_id": {"value": "r?\\**"}}}]
    assert ec.wildcard_of("100\\%") == "100%"


def test_in_and_comparisons_with_null():
    _, search = _read(filters=[("review_id", "in", ["r1", None, "r2"])])
    assert _query(search) == [{"terms": {"review_id": ["r1", "r2"]}}]
    _, search = _read(filters=[("review_id", "eq", None)])
    assert _query(search) == [{"match_none": {}}]


def test_a_date_is_filtered_to_the_millisecond_around_a_finer_instant():
    at = {"$date": "2024-01-02T01:04:05.000+00:00"}
    compiled, search = _read(filters=[("at", "gte", at)], limit=2)
    assert _query(search) == [
        {"range": {"at": {"gte": "2024-01-02T01:04:05.000000Z", "format": ec.INSTANT_FORMAT}}}
    ]
    assert compiled["stop_at"] == 2
    finer = {"$date": "2024-01-02T01:04:05.123456+00:00"}
    compiled, search = _read(filters=[("at", "lt", finer)], limit=2)
    assert _query(search) == [
        {"range": {"at": {"lte": "2024-01-02T01:04:05.124000Z", "format": ec.INSTANT_FORMAT}}}
    ]
    assert compiled["stop_at"] is None
    # A date_nanos is indexed finer than a microsecond: exact.
    compiled, search = _read(filters=[("at_ns", "eq", finer)], limit=2)
    assert compiled["stop_at"] == 2


def test_an_instant_at_an_offset_is_sent_in_utc():
    value = datetime(2024, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert ec._instant(value) == "2024-01-02T03:04:05.000000Z"


def test_the_order_is_sent_with_its_nulls_and_the_limit_after_it():
    # title's keyword sub-field has an ignore_above: no field orders it exactly, so no key is
    # sent, nor the limit.
    compiled, search = _read(order_by=[("rating", True, False), ("title", False, True)], limit=4)
    assert compiled["stop_at"] is None and search["sort"] == ["_doc"]
    compiled, search = _read(order_by=[("rating", True, False), ("at", False, False)], limit=4)
    assert search["sort"] == [
        {"rating": {"order": "desc", "missing": "_last"}},
        {"at": {"order": "asc", "missing": "_last"}},
        "_doc",
    ]
    assert compiled["stop_at"] == 4
    # rating is read from the document; at from the hit's fields.
    assert compiled["plain"] == ["rating"]


def test_a_text_order_or_one_with_its_nulls_first_is_sent_without_the_limit():
    # A list read as its JSON text is ordered by its '[', the index orders it by a value.
    compiled, search = _read(order_by=[("review_id", False, False)], limit=4)
    assert search["sort"] == [{"review_id": {"order": "asc", "missing": "_last"}}, "_doc"]
    assert compiled["stop_at"] is None
    # A value read null from a list of objects is first in the statement, not in the index.
    compiled, search = _read(order_by=[("rating", False, True)], limit=4)
    assert search["sort"] == [{"rating": {"order": "asc", "missing": "_first"}}, "_doc"]
    assert compiled["stop_at"] is None


def test_a_limit_with_nothing_counted_is_the_page():
    compiled, search = _read(limit=5)
    assert compiled["stop_at"] == 5 and compiled["plain"] == [] and search["size"] == 5


def test_a_field_indexing_null_as_a_value_is_neither_filtered_nor_ordered_by():
    mappings = {
        "graded": {
            "mappings": {
                "properties": {
                    "grade": {"type": "integer", "null_value": 0},
                    "status": {"type": "keyword", "null_value": "NONE"},
                    "label": {
                        "type": "text",
                        "fields": {"raw": {"type": "keyword", "null_value": "NONE"}},
                    },
                }
            }
        }
    }
    config = {**_config(), "tables": ec.tables_of(mappings, {}, [])}

    def compiled(**given):
        context = {"columns": [], "filters": [], "order_by": [], "limit": 3, **given}
        out = ec.compiled_read(config, "graded", context)
        return out, json.loads(out["search"])

    for column, value in (("status", "NONE"), ("grade", 0)):
        out, search = compiled(filters=[{"column": column, "op": "eq", "value": value}])
        assert search["query"] == {"match_all": {}}, column
        assert out["stop_at"] is None
    # The keyword sub-field is not used; the analyzed field indexes no null: its match is sent.
    out, search = compiled(filters=[{"column": "label", "op": "eq", "value": "NONE"}])
    assert list(search["query"]["bool"]["filter"][0]) == ["match"]
    assert out["stop_at"] is None
    out, search = compiled(
        order_by=[{"column": "grade", "descending": False, "nulls_first": False}]
    )
    assert search["sort"] == ["_doc"] and out["stop_at"] is None


def test_a_read_of_a_column_the_table_lacks_is_refused_by_name():
    with pytest.raises(ec.ReadRefused, match="nope"):
        ec.compiled_read(
            _config(),
            "reviews",
            {"columns": ["nope"], "filters": [], "order_by": [], "limit": None},
        )
    with pytest.raises(ec.ReadRefused, match="read context"):
        ec.compiled_read(_config(), "reviews", None)
