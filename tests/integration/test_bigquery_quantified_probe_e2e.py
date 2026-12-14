# Copyright (c) 2026 SimpleIsHard LLC
# Canary: d348cf29-3a1d-48d7-9ace-5c0ab8852eb8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Probe, replaced by the test of the forms: what BigQuery answers each raw statement."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.requires_warehouse]
bq = pytest.importorskip("google.cloud.bigquery")

from tests.integration.live_teardown import none_remain, run_name  # noqa: E402

_DS = run_name("provisa_quant_it")


class _NullArray(bq.ArrayQueryParameter):
    def __init__(self, name, array_type, value):
        super().__init__(name, array_type, [])
        self._value = value

    def to_api_repr(self):
        out = {
            "name": self.name,
            "parameterType": {"type": "ARRAY", "arrayType": {"type": self.array_type}},
        }
        if self._value != "absent":
            out["parameterValue"] = self._value
        return out


_OPS = ["=", "<>", ">", ">=", "<", "<="]
_RAW = []
for _q in ("ANY", "SOME", "ALL"):
    for _op in _OPS:
        _RAW.append(f"SELECT id, n {_op} {_q} (SELECT n FROM p) FROM t ORDER BY id")
        _RAW.append(f"SELECT id, n {_op} {_q} ([2, 3]) FROM t ORDER BY id")
        _RAW.append(f"SELECT id, n {_op} {_q} (@ints) FROM t ORDER BY id")
        _RAW.append(f"SELECT id, n {_op} {_q} UNNEST([2, 3]) FROM t ORDER BY id")


def _any(x, op, listed):
    return (
        f"(SELECT CASE WHEN LOGICAL_OR(_t) THEN TRUE WHEN COUNT(_t) = COUNT(*) THEN FALSE END "
        f"FROM (SELECT {x} {op} _v AS _t FROM UNNEST({listed}) AS _v))"
    )


_S = "ARRAY(SELECT n FROM p)"
_RAW += [
    "SELECT id, n IN (SELECT n FROM p) FROM t ORDER BY id",
    "SELECT id, n NOT IN (SELECT n FROM p) FROM t ORDER BY id",
    "SELECT id, n IN (SELECT n FROM p WHERE FALSE) FROM t ORDER BY id",
    "SELECT id, n NOT IN (SELECT n FROM p WHERE FALSE) FROM t ORDER BY id",
    "SELECT id, n IN UNNEST([]) FROM t ORDER BY id",
    "SELECT id, n IN (SELECT p.n FROM p WHERE p.k = t.id) FROM t ORDER BY id",
    "SELECT id, n IN (SELECT p.n FROM p WHERE p.k > t.id) FROM t ORDER BY id",
    f"SELECT id, {_any('n', '>', '@ints')} FROM t ORDER BY id",
    f"SELECT id, {_any('n', '>', '[1, NULL]')} FROM t ORDER BY id",
    f"SELECT id, {_any('n', '>', _S)} FROM t ORDER BY id",
    f"SELECT id FROM t WHERE {_any('n', '>', _S)} ORDER BY id",
    f"SELECT id FROM t WHERE {_any('t.n', '>', 'ARRAY(SELECT p.n FROM p WHERE p.k = t.id)')} ORDER BY id",
    f"SELECT id FROM t WHERE {_any('t.n', '>', 'ARRAY(SELECT p.n FROM p WHERE p.k > t.id)')} ORDER BY id",
    f"SELECT t.id, p.k FROM t JOIN p ON {_any('t.n', '>', '@ints')} AND p.k = t.id",
    f"SELECT t.id, p.k FROM t JOIN p ON {_any('t.n', '>', _S)} AND p.k = t.id",
    f"SELECT t.id, p.k FROM t LEFT JOIN p ON {_any('p.n', '>', '@ints')} AND p.k = t.id",
    "SELECT t.id, p.k FROM t JOIN p ON t.n IN (SELECT n FROM p) AND p.k = t.id",
    f"SELECT region, {_any('MAX(n)', '>', '@ints')} FROM t GROUP BY region",
    f"SELECT region FROM t GROUP BY region HAVING {_any('MAX(n)', '>', '@ints')}",
    f"SELECT region FROM t GROUP BY region HAVING {_any('COUNT(*)', '>', '@ints')}",
    f"SELECT id, {_any('ROW_NUMBER() OVER (ORDER BY id)', '>', '@ints')} FROM t",
    f"SELECT n, {_any('n', '>', '@ints')} FROM t GROUP BY n",
    f"SELECT COUNT(*) FROM t GROUP BY {_any('n', '>', '@ints')}",
    f"SELECT id FROM t ORDER BY {_any('n', '>', '@ints')}, id",
    f"SELECT SUM(IF({_any('n', '>', '@ints')}, 1, 0)) FROM t",
    f"SELECT id, {_any('(SELECT MAX(n) FROM p)', '>', '@ints')} FROM t",
    # ARRAY of rows as an array held by name, no correlated aggregate
    "SELECT MAX(n) > (SELECT MIN(_v) FROM UNNEST(@ints) AS _v) FROM t",
    # null lists
    "SELECT id, n IN UNNEST(IFNULL(@nolist, [NULL])), NOT n IN UNNEST(IFNULL(@ints, [NULL])) FROM t",
    "SELECT id, n IN UNNEST(IFNULL(@absent, [NULL])) FROM t",
    "SELECT id, n IN UNNEST(IFNULL(@emptyval, [NULL])) FROM t",
    "SELECT id, region IN UNNEST(IFNULL(CAST(NULL AS ARRAY<STRING>), [NULL])) FROM t",
    "SELECT id, CASE WHEN NOT @absent IS NULL THEN n IN UNNEST(@absent) END FROM t",
    "SELECT id, CASE WHEN NOT @emptyval IS NULL THEN n IN UNNEST(@emptyval) END FROM t",
    "SELECT id FROM t WHERE @absent IS NULL OR n IN UNNEST(@absent)",
    "SELECT id, n IN UNNEST(CAST(@absent AS ARRAY<INT64>)), CAST(@absent AS ARRAY<INT64>) IS NULL FROM t",
    "SELECT id, region IN UNNEST(ARRAY(SELECT CAST(_e AS STRING) FROM UNNEST(['west', NULL]) AS _e)) FROM t",
    "SELECT id, n IN UNNEST([CAST('1' AS INT64), CAST(NULL AS INT64)]) FROM t",
    "SELECT id, n IN UNNEST([1, NULL]), placed IN UNNEST(['2026-01-01', NULL]) FROM t",
    "SELECT id, placed IN UNNEST([NULL, '2026-01-01']), region IN UNNEST([NULL]) FROM t",
    "SELECT @nolist IS NULL, ARRAY_LENGTH(@nolist), 1 IN UNNEST(@nolist)",
    "SELECT @emptyval IS NULL, ARRAY_LENGTH(@emptyval), 1 IN UNNEST(@emptyval)",
    "SELECT @absent IS NULL, ARRAY_LENGTH(@absent), 1 IN UNNEST(@absent)",
    "SELECT @nullvals IS NULL, ARRAY_LENGTH(@nullvals), 1 IN UNNEST(@nullvals)",
    "SELECT 1 IN UNNEST(CAST(NULL AS ARRAY<INT64>)), CAST(NULL AS ARRAY<INT64>) IS NULL",
    "SELECT id, CASE WHEN NOT IF(id = 1, NULL, [1, 2]) IS NULL THEN n IN UNNEST(IF(id = 1, NULL, [1, 2])) END FROM t ORDER BY id",
    "SELECT CASE WHEN NOT CAST(NULL AS ARRAY<STRING>) IS NULL THEN 'a' IN UNNEST(CAST(NULL AS ARRAY<STRING>)) END",
    "SELECT id, n IN UNNEST(NULL) FROM t ORDER BY id",
    "SELECT id, n IN UNNEST(IF(FALSE, @ints, NULL)) FROM t ORDER BY id",
    # text lists
    "SELECT id FROM t WHERE region IN UNNEST(['west', 'north'])",
    "SELECT id FROM t WHERE n IN UNNEST(['1', '2'])",
    "SELECT id FROM t WHERE n IN ('1', '2')",
    "SELECT id FROM t WHERE n = '1'",
    "SELECT id FROM t WHERE placed IN UNNEST(['2026-01-01'])",
    "SELECT id FROM t WHERE placed IN ('2026-01-01')",
    "SELECT id FROM t WHERE region IN UNNEST('{west,north}')",
    "SELECT id FROM t WHERE region IN UNNEST(CAST('{west,north}' AS ARRAY<STRING>))",
    "SELECT id FROM t WHERE region IN UNNEST(CAST(['west', NULL] AS ARRAY<STRING>))",
    "SELECT id FROM t WHERE n IN UNNEST(CAST(['1', NULL] AS ARRAY<INT64>))",
    "SELECT id FROM t WHERE region IN UNNEST(CAST([] AS ARRAY<STRING>))",
    # functions over a list without a scan of it
    "SELECT ARRAY_LENGTH(ARRAY_FILTER([1, 2, NULL], e -> e > 1))",
    "SELECT ARRAY_TRANSFORM([1, 2, NULL], e -> e > 1)",
]
#: Dry runs with no parameter sent: the types BigQuery reads.
_DRY = [
    "SELECT id FROM t WHERE region IN UNNEST(IFNULL(@p1, [NULL]))",
    "SELECT id FROM t WHERE @p1 IS NULL OR region IN UNNEST(@p1)",
    "SELECT id FROM t WHERE @p1 IS NULL",
    "SELECT id FROM t WHERE region IN UNNEST(@p1)",
    "SELECT id FROM t WHERE CASE WHEN NOT @p1 IS NULL THEN region IN UNNEST(@p1) END",
    f"SELECT id FROM t WHERE {_any('region', '>', '@p1')}",
    f"SELECT id FROM t WHERE {_any('n', '>', '@p1')}",
    "SELECT id FROM t WHERE n IN UNNEST(IF(FALSE, @p1, NULL))",
    "SELECT id FROM t WHERE region IN UNNEST(CAST(@p1 AS ARRAY<STRING>))",
    "SELECT id FROM t WHERE region = @p1 OR @p1 IS NULL",
]


def test_probe():
    client = bq.Client(project=os.environ["GOOGLE_CLOUD_PROJECT"], location="US")
    project = client.project
    client.query(f"CREATE SCHEMA `{project}`.`{_DS}`").result()
    out = []
    try:
        default = bq.QueryJobConfig(default_dataset=f"{project}.{_DS}")
        client.query(
            "CREATE TABLE t AS SELECT * FROM UNNEST([STRUCT(1 AS id, 'west' AS region, 1 AS n, "
            "DATE '2026-01-01' AS placed), (2, NULL, NULL, NULL), (3, 'east', 3, DATE '2026-01-02')])",
            job_config=default,
        ).result()
        client.query(
            "CREATE TABLE p AS SELECT * FROM UNNEST([STRUCT(1 AS k, 0 AS n), (2, NULL), (3, 2), (9, 1)])",
            job_config=default,
        ).result()

        def run(sql):
            sent = [
                p
                for p in (
                    bq.ArrayQueryParameter("ints", "INT64", [2, 3]),
                    _NullArray("nolist", "INT64", None),
                    _NullArray("emptyval", "INT64", {}),
                    _NullArray("absent", "INT64", "absent"),
                    _NullArray("nullvals", "INT64", {"arrayValues": None}),
                )
                if f"@{p.name}" in sql
            ]
            config = bq.QueryJobConfig(
                default_dataset=f"{project}.{_DS}", query_parameters=sent, use_query_cache=False
            )
            try:
                rows = [tuple(r.values()) for r in client.query(sql, job_config=config).result()]
                return f"OK {sql}\n   -> {rows}"
            except Exception as exc:  # noqa: BLE001 -- the probe reports every answer
                return f"NO {sql}\n   -> {str(exc).split('Location:')[0][:400]}"

        def dry(sql):
            config = bq.QueryJobConfig(default_dataset=f"{project}.{_DS}", dry_run=True)
            try:
                job = client.query(sql, job_config=config)
                return (
                    f"DRY {sql}\n   -> {[p.to_api_repr() for p in job.undeclared_query_parameters]}"
                )
            except Exception as exc:  # noqa: BLE001 -- the probe reports every answer
                return f"DRYNO {sql}\n   -> {str(exc)[:400]}"

        with ThreadPoolExecutor(8) as pool:
            out = [*pool.map(run, _RAW), *pool.map(dry, _DRY)]
    finally:
        client.query(f"DROP SCHEMA IF EXISTS `{project}`.`{_DS}` CASCADE").result()
        none_remain(
            "BigQuery datasets",
            [d.dataset_id for d in client.list_datasets(project) if d.dataset_id == _DS],
        )
    pytest.fail("PROBE\n" + "\n".join(out), pytrace=False)
