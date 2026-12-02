# Copyright (c) 2026 Kenneth Stott
# Canary: 2863f86e-399e-4ff6-96ec-5c4708956966
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""REQ-1865: Table.row_materialize validation — PK required, conflict with materialize (CTAS),
and the cache_ttl-resolution + query_template $keys checks in config_loader."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from provisa.core.config_loader import _validate_row_materialize
from provisa.core.models import Column, Table


def _pk_column(name: str = "id") -> Column:
    return Column(name=name, visible_to=["public"], data_type="integer", is_primary_key=True)


def _plain_column(name: str = "status") -> Column:
    return Column(name=name, visible_to=["public"], data_type="text")


def _table(**kwargs) -> Table:
    defaults = dict(
        source_id="src1",
        domain_id="dom1",
        schema_name="public",
        table_name="orders",
        columns=[_pk_column(), _plain_column()],
    )
    defaults.update(kwargs)
    return Table(**defaults)


def test_row_materialize_requires_primary_key():
    with pytest.raises(ValidationError, match="requires at least one is_primary_key column"):
        Table(
            source_id="src1",
            domain_id="dom1",
            schema_name="public",
            table_name="orders",
            columns=[_plain_column()],
            row_materialize=True,
        )


def test_row_materialize_conflicts_with_materialize():
    with pytest.raises(ValidationError, match="mutually exclusive"):
        _table(row_materialize=True, materialize=True)


def test_row_materialize_with_pk_and_no_materialize_ok():
    t = _table(row_materialize=True)
    assert t.row_materialize is True


class _FakeSource:
    def __init__(self, cache_ttl=None, type="neo4j"):
        self.id = "src1"
        self.cache_ttl = cache_ttl
        self.type = type
        self.mapping: dict = {}  # as Source declares it: nothing stored


class _FakeConfig:
    def __init__(self, tables, sources):
        self.tables = tables
        self.sources = sources


def test_config_loader_rejects_row_materialize_with_no_resolvable_cache_ttl():
    table = _table(row_materialize=True, cache_ttl=None)
    config = _FakeConfig([table], [_FakeSource(cache_ttl=None)])
    with pytest.raises(ValueError, match="resolved cache_ttl"):
        _validate_row_materialize(config)


def test_config_loader_accepts_row_materialize_with_table_own_cache_ttl():
    table = _table(row_materialize=True, cache_ttl=60)
    config = _FakeConfig([table], [_FakeSource(cache_ttl=None)])
    _validate_row_materialize(config)  # does not raise


def test_config_loader_accepts_row_materialize_inheriting_source_cache_ttl():
    table = _table(row_materialize=True, cache_ttl=None)
    config = _FakeConfig([table], [_FakeSource(cache_ttl=300)])
    _validate_row_materialize(config)  # does not raise


def test_config_loader_rejects_query_template_not_projecting_the_pk():
    """The PK's own column name ("id") is never returned by this template -- the keyed-fetch
    filter can only bind to a property the template already projects, never an invented one."""
    table = _table(
        row_materialize=True,
        cache_ttl=60,
        query_template="MATCH (o:Order) RETURN o.status AS status",
    )
    config = _FakeConfig([table], [_FakeSource(cache_ttl=None, type="neo4j")])
    with pytest.raises(ValueError, match="projected elements"):
        _validate_row_materialize(config)


def test_config_loader_accepts_query_template_projecting_the_pk():
    table = _table(
        row_materialize=True,
        cache_ttl=60,
        query_template="MATCH (o:Order) RETURN o.id AS id, o.status AS status",
    )
    config = _FakeConfig([table], [_FakeSource(cache_ttl=None, type="neo4j")])
    _validate_row_materialize(config)  # does not raise


def test_config_loader_rejects_query_template_on_non_neo4j_source():
    """sparql has no parser/AST to safely resolve a projected property or splice a filter against
    -- it declares no row fetch by keys (REQ-1865), so its query_template table is refused that."""
    table = _table(
        row_materialize=True,
        cache_ttl=60,
        query_template="SELECT ?id ?status WHERE { ?o :id ?id ; :status ?status }",
    )
    config = _FakeConfig([table], [_FakeSource(cache_ttl=None, type="sparql")])
    with pytest.raises(ValueError, match="needs row fetch by primary keys, which sparql sources"):
        _validate_row_materialize(config)


@pytest.mark.parametrize(
    ("source_type", "why"),
    [
        ("openapi", "filtered by its own parameters"),
        ("govdata", "read live on every request"),
    ],
)
def test_config_loader_refuses_row_materialize_on_a_type_it_cannot_apply_to(source_type, why):
    """REQ-1915: an API source is filtered by its parameters and govdata is never replicated: a
    row-level flag on either is refused by name at registration, naming the type and its reason."""
    table = _table(row_materialize=True, cache_ttl=60)
    config = _FakeConfig([table], [_FakeSource(cache_ttl=60, type=source_type)])
    with pytest.raises(ValueError, match=f"source type '{source_type}': .*{why}"):
        _validate_row_materialize(config)


@pytest.mark.parametrize("source_type", ["dynamodb", "stripe", "sparql", "prometheus"])
def test_config_loader_refuses_row_materialize_on_a_type_with_no_row_fetch_by_keys(source_type):
    """REQ-1865: a type that declares no row fetch by primary keys -- nothing reaches it yet, or
    nothing it is read by fetches a row by its key -- is refused by name."""
    table = _table(row_materialize=True, cache_ttl=60)
    config = _FakeConfig([table], [_FakeSource(cache_ttl=60, type=source_type)])
    with pytest.raises(ValueError, match=f"which {source_type} sources don't support"):
        _validate_row_materialize(config)


@pytest.mark.parametrize("source_type", ["postgresql", "mongodb", "clickhouse", "iceberg"])
def test_config_loader_accepts_row_materialize_on_a_fetchable_type(source_type):
    table = _table(row_materialize=True, cache_ttl=60)
    config = _FakeConfig([table], [_FakeSource(cache_ttl=60, type=source_type)])
    _validate_row_materialize(config)  # does not raise
