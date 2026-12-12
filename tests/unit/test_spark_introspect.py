# Copyright (c) 2026 Kenneth Stott
# Canary: 2c9e5b17-7a4d-4e63-9f08-6b1d3a8c4e72
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2272: a Spark source's catalog is read with SHOW and DESCRIBE written in the Spark dialect,
and a table's format, which decides its writes, from DESCRIBE TABLE EXTENDED. Its own cluster is
checked on every save."""

from __future__ import annotations

import pytest
from sqlglot import exp

from provisa.api.admin.introspect import _spark_columns, spark_described_format


def test_show_is_written_for_spark():
    import provisa.transpiler.catalog_writers  # noqa: F401  -- registers the writers

    listing = exp.Show(this="TABLES", db=exp.to_identifier("sales", quoted=True))
    assert listing.sql(dialect="spark") == "SHOW TABLES IN `sales`"


def test_describe_rows_stop_at_the_partition_section():
    rows = [
        ("id", "bigint", None),
        ("region", "string", None),
        ("", "", ""),
        ("# Partition Information", "", ""),
        ("# col_name", "data_type", "comment"),
        ("region", "string", None),
    ]
    assert list(_spark_columns(rows)) == [("id", "bigint"), ("region", "string")]


@pytest.mark.parametrize(
    "rows, found",
    [
        ([("id", "bigint", None), ("Provider", "delta", ""), ("Type", "MANAGED", "")], "delta"),
        ([("Provider", "Parquet", ""), ("Type", "EXTERNAL", "")], "parquet"),
        ([("Type", "VIEW", ""), ("View Text", "SELECT 1", "")], "view"),
    ],
)
def test_a_tables_format_is_its_provider_or_view(rows, found):
    assert spark_described_format(rows) == found


def test_an_answer_naming_no_provider_is_refused():
    with pytest.raises(ValueError, match="names no Provider or Type"):
        spark_described_format([("id", "bigint", None)])


def _spark_source(hints: dict | None):
    import json

    from provisa.api.admin.types import SourceInput

    return SourceInput(
        id="spark_jobs", type="spark", federation_hints_json=json.dumps(hints) if hints else None
    )


@pytest.mark.parametrize(
    "hints",
    [
        None,
        {"cluster": ""},
        {"cluster": "sc://spark.acme.test:15002"},
        {"cluster": "sc://spark.acme.test:15002/;use_ssl=true;token=${secret:SPARK_TOKEN}"},
    ],
)
def test_a_spark_sources_cluster_is_kept_when_unset_or_an_address(hints):
    from provisa.api.admin.schema_common import spark_source_refusal

    assert spark_source_refusal(_spark_source(hints)) is None


@pytest.mark.parametrize(
    "cluster, said",
    [
        ("spark.acme.test:15002", "is not a Spark Connect address"),
        ("sc://spark.acme.test:15002/;token=abc123", "a token value is never kept in a source"),
    ],
)
def test_a_spark_sources_cluster_is_refused_on_save_by_name(cluster, said):
    # REQ-2272: checked on every save, before the token is resolved; a token is a vault reference.
    from provisa.api.admin.schema_common import spark_source_refusal

    refused = spark_source_refusal(_spark_source({"cluster": cluster}))
    assert refused is not None and refused.code == "schema.spark_cluster_invalid"
    assert said in refused.message
    assert "abc123" not in refused.message
