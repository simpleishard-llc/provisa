# Copyright (c) 2026 Kenneth Stott
# Canary: 3f8a2c71-5e4b-4d09-a6c2-91b7e0d4f528
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""ClickHouse table functions whose documented signature makes an argument the credential
(REQ-2087, amended 2026-12-16 after review 22): the functions that take s3's arguments (s3Cluster,
gcs, iceberg, icebergS3, deltaLake, hudi), azureBlobStorage's account_key and redis's password are
hidden as s3's secret is, in the kept statement, the log line and the error a client is returned.
Every value here is made up and none is held."""

# Requirements: REQ-2087

from __future__ import annotations

import pytest

from provisa.core.request_context import reset_current_org, set_current_org
from provisa.security import redaction

TYPED = "Zq7clickHouse"
URL = "https://b.s3.amazonaws.com/data/x.csv"


@pytest.fixture(autouse=True)
def _two_orgs():
    redaction.reset()
    for org in ("acme", "other"):
        redaction.set_org(org, [], {}, lambda reference: reference)
    token = set_current_org("acme")
    yield
    reset_current_org(token)
    redaction.reset()


def _every_reading(sql: str) -> list[str]:
    """The statement as an audit row keeps it, and as a log line and a client error carry it."""
    return [
        redaction.redact_statement(sql, "acme", "sql"),
        redaction.redact(sql, "acme"),
        redaction.client_redact(sql, "acme"),
    ]


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM gcs('https://storage.googleapis.com/b/x.csv', 'GOOG1EKEYID', '{TYPED}', 'CSV')",
        f"SELECT * FROM iceberg('{URL}', 'keyIdReader', '{TYPED}')",
        f"SELECT * FROM icebergS3('{URL}', 'keyIdReader', '{TYPED}', 'Parquet')",
        f"SELECT * FROM deltaLake('{URL}', 'keyIdReader', '{TYPED}')",
        f"SELECT * FROM hudi('{URL}', 'keyIdReader', '{TYPED}', 'Parquet')",
        f"select * from DELTALAKE ( '{URL}' , 'keyIdReader' , '{TYPED}' )",
    ],
    ids=["gcs", "iceberg", "icebergS3", "deltaLake", "hudi", "spaced_upper"],
)
def test_functions_taking_s3_arguments_hide_the_secret(sql: str) -> None:
    for out in _every_reading(sql):
        assert TYPED not in out, out
        assert "keyIdReader" in out or "GOOG1EKEYID" in out, out


# s3Cluster takes the cluster's name first and then s3's arguments.


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM s3Cluster('default', '{URL}', 'keyIdReader', '{TYPED}', 'CSV')",
        f"SELECT * FROM s3Cluster(default, '{URL}', 'keyIdReader', '{TYPED}')",
    ],
    ids=["quoted_cluster", "bare_cluster"],
)
def test_s3_cluster_hides_the_secret(sql: str) -> None:
    for out in _every_reading(sql):
        assert TYPED not in out, out
        assert "keyIdReader" in out, out


# azureBlobStorage(storage_account_url, container, blobpath, account_name, account_key, ...).


def test_azure_blob_storage_hides_the_account_key() -> None:
    sql = (
        "SELECT * FROM azureBlobStorage('https://acct.blob.core.windows.net', 'cont', 'x.csv',"
        f" 'acct', '{TYPED}', 'CSV')"
    )
    for out in _every_reading(sql):
        assert TYPED not in out, out
        assert "'cont'" in out and "'x.csv'" in out, out


# redis(host:port, key, structure, db_index, password, pool_size).


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM redis('redis1:6379', 'k', 'k String, v String', 0, '{TYPED}', 10)",
        f"SELECT * FROM redis('redis1:6379', 'k', 'k String, v String', 3, '{TYPED}')",
    ],
    ids=["with_pool_size", "without_pool_size"],
)
def test_redis_hides_the_password(sql: str) -> None:
    for out in _every_reading(sql):
        assert TYPED not in out, out
        assert "'redis1:6379'" in out, out


# What names no credential stays readable: the format form of each function, and the arguments
# before the credential.


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT * FROM gcs('{URL}', 'CSV', 'a String, b UInt32')",
        f"SELECT * FROM s3Cluster('default', '{URL}', 'CSV', 'a String, b UInt32')",
        f"SELECT * FROM iceberg('{URL}', 'Parquet', 'a String')",
        "SELECT * FROM redis('redis1:6379', 'k', 'k String, v String', 0)",
        "SELECT * FROM azureBlobStorage('https://acct.blob.core.windows.net', 'cont', 'x.csv')",
    ],
    ids=["gcs_format", "s3cluster_format", "iceberg_format", "redis_no_password", "azure_no_key"],
)
def test_format_forms_keep_their_arguments(sql: str) -> None:
    for out in _every_reading(sql):
        assert out == sql, out
