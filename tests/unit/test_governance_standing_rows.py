# Copyright (c) 2026 Kenneth Stott
# Canary: 01644c43-0d05-4df2-9a3e-ff62e3d82179
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a statement reads with its tables left standing is what it reads with them governed
(REQ-2403), on a source that holds columns nobody registered.

Each statement is governed twice -- with the proof (``stage2._left_standing``) and with every table
governed -- and both run on DuckDB, over tables holding ``secret``, a struct, and ``hid``, neither
registered. The rows, or the refusal, must be the same. An engine reads a name by rules of its own:
DuckDB reads ``secret.part`` as a field of an inner table's column before an outer query's alias,
matches an alias whatever its case, and names an unnamed output its own way; each of the three once
read an unregistered column out of a table left standing. ClickHouse reads a qualifier as a column
of the first table that has one, before another relation's alias."""

# Requirements: REQ-2403, REQ-039

from __future__ import annotations

import duckdb
import psycopg
import pytest
from chdb.session import Session

import provisa.api.app as app_mod
from provisa.compiler import stage2
from provisa.compiler.sql_gen import TableMeta
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.pgwire import _pipeline
from provisa.transpiler import transpile
from tests.unit.test_governed_sql_engine_internals import _state

pytestmark = pytest.mark.asyncio

_REGISTERED = {
    "trips": [("id", "integer"), ("fare", "integer"), ("zone_id", "integer")],
    "zones": [("id", "integer"), ("name", "varchar")],
    "ruled": [("id", "integer"), ("pay", "integer"), ("ssn", "varchar")],
    "visits": [("id", "integer"), ("seen", "timestamp")],
}

_SOURCE = """
CREATE SCHEMA s;
CREATE TABLE s.trips(id INT, fare INT, zone_id INT,
                     secret STRUCT(part VARCHAR, id INT, name VARCHAR), hid INT);
INSERT INTO s.trips VALUES
  (1, 10, 1, {'part': 'LEAK1', 'id': 901, 'name': 'LEAKn1'}, 3),
  (2, 20, 2, {'part': 'LEAK2', 'id': 902, 'name': 'LEAKn2'}, 2),
  (3, 30, 1, {'part': 'LEAK3', 'id': 903, 'name': 'LEAKn3'}, 1);
CREATE TABLE s.zones(id INT, name VARCHAR,
                     secret STRUCT(part VARCHAR, id INT, name VARCHAR), hid INT);
INSERT INTO s.zones VALUES
  (1, 'a', {'part': 'LEAKz1', 'id': 801, 'name': 'LEAKzn1'}, 2),
  (2, 'b', {'part': 'LEAKz2', 'id': 802, 'name': 'LEAKzn2'}, 1);
CREATE TABLE s.ruled(id INT, pay INT, ssn VARCHAR, hid INT);
INSERT INTO s.ruled VALUES (1, 5, 'LEAKssn', 1);
"""

# ``stamp`` and ``day`` are registered by nobody; ``day`` is also a date unit.
_VISITS = """
CREATE TABLE s.visits(id INT, seen TIMESTAMP, stamp TIMESTAMP, day TIMESTAMP);
INSERT INTO s.visits VALUES
  (1, '2024-01-01 10:00:00', '1999-12-31 11:22:33', '1999-12-30 11:22:33'),
  (2, '2024-02-02 20:00:00', '1987-06-05 04:03:02', '1999-12-29 04:03:02');
"""
_SOURCE += _VISITS


def _analyst(*capabilities: str):
    """A role with no rule on trips or zones; ``ruled`` keeps its ssn for another role."""
    state = _state(["*"])
    state.contexts["analyst"].tables = {
        name: TableMeta(
            table_id=i,
            field_name=name,
            type_name=name.title(),
            source_id="pg",
            catalog_name="pg",
            schema_name="s",
            table_name=name,
            domain_id="s",
        )
        for i, name in enumerate(_REGISTERED, 1)
    }
    state.tables = [
        {
            "id": i,
            "source_id": "pg",
            "schema_name": "s",
            "table_name": name,
            "domain_id": "s",
            "columns": [
                {
                    "column_name": column,
                    "data_type": data_type,
                    "visible_to": ["owner" if column == "ssn" else "analyst"],
                }
                for column, data_type in columns
            ],
        }
        for i, (name, columns) in enumerate(_REGISTERED.items(), 1)
    ]
    state.roles["analyst"]["capabilities"] = list(capabilities)
    return state


async def _governed(monkeypatch, sql: str, capabilities: tuple[str, ...], stands: bool):
    monkeypatch.setattr(app_mod, "state", _analyst(*capabilities), raising=False)
    with monkeypatch.context() as patched:
        if not stands:
            patched.setattr(stage2, "_left_standing", lambda *_: set())
        return await _pipeline.govern_statement(sql, "analyst")


async def _read(monkeypatch, sql: str, capabilities: tuple[str, ...], stands: bool):
    """The rows ``sql`` reads on DuckDB, or what refused it: governance, or the engine."""
    try:
        governed = await _governed(monkeypatch, sql, capabilities, stands)
    except Exception as refusal:  # noqa: BLE001 -- compared: both forms are refused the same way
        return f"governance: {refusal}"
    physical = lowered_to_physical(governed.tree.copy(), governed.ctx)
    text = transpile.written(transpile.duckdb_lowered(physical, generated=False), "duckdb")
    with duckdb.connect() as con:
        con.execute(_SOURCE)
        try:
            rows = con.execute(text).fetchall()
        except duckdb.Error as refusal:
            return f"engine: {type(refusal).__name__}"
    return rows if "order by" in sql.lower() else sorted(rows, key=repr)


# A bare word the parser holds as a keyword, where an engine reads a value.
_WORDS = [
    "SELECT v.id, stamp AS x FROM s.visits v",
    "SELECT v.id, date_bin('36500 days', v.seen, stamp) AS x FROM s.visits v",
    "SELECT v.id, date_bin(interval '36500 days', v.seen, stamp) AS x FROM s.visits v",
    "SELECT v.id FROM s.visits v WHERE date_bin(interval '36500 days', v.seen, stamp) < timestamp '1990-01-01'",
    "SELECT v.id, date_bin(interval '36500 days', v.seen, day) AS x FROM s.visits v",
    "SELECT v.id, date_bin(interval '36500 days', v.seen, nobody_has) AS x FROM s.visits v",
    "SELECT v.id, time_bucket(interval '36500 days', v.seen, stamp) AS x FROM s.visits v",
    "SELECT v.id, date_trunc('day', v.seen) AS x FROM s.visits v",
    "SELECT v.id, date_trunc(day, v.seen) AS x FROM s.visits v",
    "SELECT v.id, date_trunc('stamp', v.seen) AS x FROM s.visits v",
    "SELECT v.id, extract(day FROM v.seen) AS x FROM s.visits v",
    "SELECT v.id, extract(stamp FROM v.seen) AS x FROM s.visits v",
    "SELECT v.id, v.seen + interval '1 day' AS x FROM s.visits v",
    "SELECT v.id, v.seen + interval '1' stamp AS x FROM s.visits v",
    "SELECT v.id, date_part('day', v.seen) AS x FROM s.visits v",
]

_STATEMENTS = [
    *_WORDS,
    "WITH secret AS (SELECT 'part') SELECT secret.part FROM s.trips t, secret",
    "WITH secret AS (SELECT q.part::varchar FROM (SELECT 'ok' AS part) q) SELECT secret.part FROM s.trips t, secret",
    "SELECT (SELECT secret.part FROM s.zones z LIMIT 1) FROM (SELECT 'ok' AS part) secret",
    "SELECT (SELECT max(secret.part) FROM s.trips t) AS m FROM (SELECT 'ok' AS part) secret",
    "SELECT secret.id FROM s.zones secret WHERE EXISTS (SELECT 1 FROM s.trips t WHERE secret.id > 900)",
    "SELECT secret.id FROM s.zones secret WHERE EXISTS (SELECT 1 FROM s.trips t WHERE t.zone_id = secret.id) ORDER BY secret.id",
    "SELECT (SELECT max(secret.name) FROM s.trips t) AS m FROM s.zones secret",
    'SELECT (SELECT max("T".secret) FROM s.trips t) AS m FROM (SELECT 1 AS secret) "T"',
    'SELECT (SELECT max("T".hid) FROM s.trips t) AS m FROM (SELECT 100 AS hid) "T"',
    'SELECT (SELECT max("Trips".hid) FROM s.trips) AS m FROM (SELECT 100 AS hid) "Trips"',
    'SELECT "T".hid FROM s.trips t, (SELECT 100 AS hid) "T"',
    "SELECT secret.part FROM s.trips t, (SELECT 'part') secret",
    "SELECT secret.part FROM s.trips t, (SELECT 'part' UNION ALL SELECT 'b') secret",
    "SELECT secret.part FROM s.trips t, (SELECT q.part::varchar FROM (SELECT 'ok' AS part) q) secret",
    "SELECT t.id FROM s.trips t UNION ALL SELECT z.id FROM s.zones z ORDER BY hid",
    "SELECT t.id, t.fare FROM s.trips t ORDER BY t.id",
    "WITH secret(part) AS (SELECT 'ok') SELECT secret.part FROM s.trips t, secret",
    "WITH secret(a) AS (SELECT 'ok' AS part) SELECT secret.part FROM s.trips t, secret",
    "SELECT q.x FROM (SELECT 'ok' AS part) secret JOIN LATERAL (SELECT secret.part AS x FROM s.trips t) q ON true",
    "SELECT secret.a FROM s.trips t, (SELECT 'ok' AS part) AS secret(a)",
    "SELECT x.part FROM (SELECT 'ok' AS part) x WHERE EXISTS (SELECT 1 FROM s.trips t WHERE t.id = 1 AND x.part = 'ok')",
    "SELECT t.id AS hid FROM s.trips t ORDER BY hid",
    'SELECT t.id AS "hid" FROM s.trips t ORDER BY hid',
    'SELECT t.id AS "HID" FROM s.trips t ORDER BY hid',
    "SELECT t.id AS hid FROM s.trips t ORDER BY hid + 0",
    "SELECT t.id AS hid FROM s.trips t ORDER BY (hid)",
    'SELECT t.id AS hid FROM s.trips t ORDER BY hid COLLATE "C"',
    "SELECT t.id AS hid FROM s.trips t ORDER BY hid DESC NULLS LAST",
    "SELECT t.fare AS hid FROM s.trips t GROUP BY hid ORDER BY hid",
    "SELECT d.hid FROM s.trips t, (SELECT 7 AS hid) d ORDER BY hid",
    "SELECT t.id, d.hid FROM s.trips t JOIN (SELECT 7 AS hid) d ON true ORDER BY hid, t.id",
    "SELECT DISTINCT ON (hid) t.id AS hid FROM s.trips t ORDER BY hid",
    "SELECT secret.part FROM s.trips t, (SELECT (q.part) FROM (SELECT 'ok' AS part) q) secret",
    "SELECT DISTINCT t.id AS hid FROM s.trips t ORDER BY hid",
    "SELECT secret.part FROM s.trips t, (SELECT upper(q.part) FROM (SELECT 'ok' AS part) q) secret",
    "SELECT t.id AS hid, row_number() OVER (ORDER BY hid) AS r FROM s.trips t",
    "SELECT secret.part FROM s.trips t, (SELECT 'ok' AS part) secret",
    "SELECT t.id AS hid, row_number() OVER w AS r FROM s.trips t WINDOW w AS (ORDER BY hid)",
    "SELECT t.* FROM s.trips t",
    "SELECT t.id AS hid FROM s.trips t WHERE hid = 3",
    "SELECT * FROM s.trips",
    "SELECT t.zone_id AS hid, count(*) FROM s.trips t GROUP BY t.zone_id HAVING max(hid) > 1",
    "SELECT z.id, t.* FROM s.trips t JOIN s.zones z ON z.id = t.zone_id",
    "SELECT ROW(t.*) FROM s.trips t",
    "SELECT t.id AS hid FROM s.trips t UNION ALL SELECT z.id FROM s.zones z ORDER BY hid",
    "SELECT count(t) FROM s.trips t",
    "SELECT d.hid FROM (SELECT t.id AS hid FROM s.trips t ORDER BY hid LIMIT 1) d",
    "SELECT count(DISTINCT t) FROM s.trips t",
    "SELECT t.id FROM s.trips t ORDER BY (SELECT max(z.id) FROM s.zones z WHERE z.id = t.zone_id), t.id",
    "SELECT count(*) FROM s.trips t",
    "SELECT id FROM s.trips id",
    "SELECT count(*) FILTER (WHERE t.hid > 1) FROM s.trips t",
    "SELECT fare FROM s.trips fare",
    "SELECT t.secret FROM s.trips t",
    "SELECT (fare) FROM s.trips fare",
    "SELECT secret FROM s.trips",
    "SELECT row_to_json(fare) FROM s.trips fare",
    'SELECT "secret" FROM s.trips',
    "SELECT to_json(fare.*) FROM s.trips fare",
    "SELECT SECRET FROM s.trips",
    "SELECT name FROM s.trips name, s.zones z",
    'SELECT "ID" FROM s.trips',
    "SELECT name FROM s.zones z, s.trips name",
    'SELECT t."Fare" FROM s.trips t',
    "SELECT t FROM s.trips t",
    "SELECT trips.hid FROM s.trips",
    "SELECT t.id, (SELECT t.hid) FROM s.trips t",
    "SELECT t.id, (SELECT z.name FROM s.zones z WHERE z.id = t.zone_id) AS n FROM s.trips t ORDER BY t.id",
    "SELECT s.trips.hid FROM s.trips",
    "SELECT t.id, q.h FROM s.trips t, LATERAL (SELECT t.hid AS h) q",
    "SELECT s.trips.fare FROM s.trips",
    "SELECT t.id, q.h FROM s.trips t, LATERAL (SELECT hid AS h) q",
    "SELECT t.id FROM s.trips t WHERE t.hid = 1",
    "SELECT t.id FROM s.trips t WHERE (t.id, t.hid) = (1, 3)",
    "SELECT t.id, q.h FROM s.trips t CROSS JOIN LATERAL (SELECT t.fare AS h) q ORDER BY t.id",
    "SELECT t.id FROM s.trips t NATURAL JOIN s.zones z",
    "SELECT t.id FROM s.trips t WHERE EXISTS (SELECT 1 FROM s.zones z WHERE z.hid = t.id)",
    "SELECT t.id FROM s.trips t JOIN s.zones z USING (id)",
    "SELECT t.id FROM s.trips t WHERE EXISTS (SELECT 1 FROM s.zones z WHERE hid = t.id)",
    "SELECT t.id FROM s.trips t JOIN s.zones z USING (hid)",
    "SELECT t.id FROM s.trips t WHERE EXISTS (SELECT hid)",
    "SELECT t.id FROM s.trips t JOIN s.zones z ON z.id = t.zone_id AND z.hid = 1",
    "SELECT t.id, (SELECT hid) FROM s.trips t",
    "SELECT t.id FROM s.trips t NATURAL LEFT JOIN s.zones z",
    "SELECT fare, name FROM s.trips t JOIN s.zones z ON z.id = t.zone_id",
    "WITH m AS (SELECT t.fare, row_number() OVER (ORDER BY t.id) AS rn FROM s.trips t) SELECT m.fare FROM m WHERE m.rn < 3 ORDER BY m.fare",
    "SELECT t.id FROM s.trips t TABLESAMPLE SYSTEM (100)",
    "WITH trips AS (SELECT 1 AS hid) SELECT trips.hid FROM trips",
    "SELECT x.a FROM s.trips x(a, b, c) ORDER BY x.a",
    "WITH trips AS (SELECT 1 AS hid) SELECT trips.hid FROM trips, s.zones z",
    "SELECT x.d FROM s.trips x(a, b, c, d)",
    "SELECT COLUMNS('.*') FROM s.trips",
    "WITH trips AS (SELECT 1 AS hid) SELECT trips.hid FROM s.trips",
    'WITH "TRIPS" AS (SELECT 1 AS hid) SELECT trips.hid FROM trips',
    "SELECT COLUMNS(*) FROM s.trips",
    "SELECT * EXCLUDE (id) FROM s.trips",
    "WITH c(hid) AS (SELECT t.id FROM s.trips t) SELECT hid FROM c ORDER BY hid",
    "SELECT min(COLUMNS(*)) FROM s.trips",
    "WITH RECURSIVE c(n) AS (SELECT 1 UNION ALL SELECT c.n + 1 FROM c JOIN s.trips t ON t.id = c.n) SELECT n FROM c ORDER BY n",
    "SELECT struct_pack(a := hid) FROM s.trips t",
    "WITH c AS (SELECT t.hid FROM s.trips t) SELECT 1 FROM c",
    "SELECT struct_pack(a := t.hid) FROM s.trips t",
    "SELECT list_transform([1], x -> hid) FROM s.trips t",
    "SELECT t.zone_id, json_agg(t.fare) AS f, count(*) AS n FROM s.trips t GROUP BY t.zone_id",
    "SELECT date_trunc(hid, now()) FROM s.trips t",
    "SELECT t.zone_id, json_agg(t.fare) AS f, count(*) AS n FROM s.trips t JOIN s.zones z ON z.id = t.zone_id GROUP BY t.zone_id",
    "SELECT t.id FROM s.trips t GROUP BY GROUPING SETS ((t.id, t.hid))",
    "SELECT string_agg(t.fare::text, ',' ORDER BY hid) FROM s.trips t",
    "SELECT t.id FROM s.trips t GROUP BY ROLLUP (t.id, hid)",
    "SELECT string_agg(t.fare::text, ',' ORDER BY t.id) FROM s.trips t",
    "SELECT json_agg(t.fare) FROM s.trips t",
    "SELECT ARRAY(SELECT t.id FROM s.trips t ORDER BY t.id)",
    "SELECT r.id, r.pay FROM s.ruled r",
    "SELECT r.ssn FROM s.ruled r",
    "SELECT t.id, r.pay FROM s.trips t JOIN s.ruled r ON r.id = t.id",
    "SELECT t.id FROM s.trips t WHERE t.id IN (SELECT z.id FROM s.zones z) ORDER BY t.id",
    "SELECT ssn.part FROM s.ruled r, (SELECT 'ok' AS part) ssn",
    "SELECT t.fare FROM (s.trips t JOIN s.zones z ON z.id = t.zone_id) WHERE z.hid = 1",
    "SELECT t.fare FROM (s.trips t JOIN s.zones z ON z.id = t.zone_id) ORDER BY t.fare",
    "SELECT t.id FROM s.trips t WHERE t.id IN (SELECT hid FROM s.zones)",
    "SELECT t.rowid FROM s.trips t",
    "SELECT rowid FROM s.trips t",
    "SELECT t.id FROM s.trips AS t, unnest([t.hid]) AS u(x)",
    "SELECT T.ID, t.Fare FROM s.trips t ORDER BY 1",
    "SELECT u.x FROM s.trips AS t, unnest(ARRAY[t.hid]) AS u(x)",
    "SELECT t.id FROM ONLY s.trips t",
    "SELECT g.x FROM s.trips t, generate_series(1, t.hid) AS g(x)",
    "SELECT max(t.fare) OVER (PARTITION BY t.hid) FROM s.trips t",
    "SELECT t.id FROM s.trips t INTERSECT SELECT z.hid FROM s.zones z",
    "SELECT CASE WHEN t.hid = 1 THEN 1 END FROM s.trips t",
    "SELECT t.secret['part'] FROM s.trips t",
    "SELECT (t.secret).part FROM s.trips t",
    "SELECT (fare).hid FROM s.trips fare",
    "SELECT (t).hid FROM s.trips t",
    "SELECT fare.hid FROM s.trips fare",
    "SELECT hid(t) FROM s.trips t",
    "SELECT (SELECT struct_extract(t, 'hid')) FROM s.trips t",
    "TABLE s.trips",
    "SELECT struct_extract(t, 'hid') FROM s.trips t",
    "FROM s.trips",
    "VALUES ((SELECT max(t.hid) FROM s.trips t))",
    "WITH ruled AS (SELECT 'x' AS ssn) SELECT ruled.ssn FROM ruled",
    "WITH trips AS (SELECT 1 AS hid) SELECT hid FROM trips",
    "SELECT t.id + 1 AS hid FROM s.trips t ORDER BY hid",
    "SELECT t.zone_id, count(*) AS hid FROM s.trips t GROUP BY t.zone_id ORDER BY hid",
    "SELECT t.zone_id, count(*) AS hid FROM s.trips t GROUP BY t.zone_id ORDER BY hid DESC LIMIT 1",
    "SELECT max(t.fare) AS hid FROM s.trips t ORDER BY hid",
    "SELECT 'x' AS hid, t.id FROM s.trips t ORDER BY hid",
    "SELECT DISTINCT t.id + 1 AS hid FROM s.trips t ORDER BY hid",
    "SELECT t.id AS secret FROM s.trips t ORDER BY secret",
    "SELECT x.id FROM (SELECT 1 AS id, 2 AS part) secret, LATERAL (SELECT z.id FROM s.zones z WHERE secret.part = 2) x",
    "SELECT secret.part FROM (SELECT 'ok' AS part) secret WHERE EXISTS (SELECT 1 FROM s.zones z WHERE secret.part LIKE 'LEAK%')",
    "SELECT secret.part FROM (SELECT 'ok' AS part) secret WHERE 'LEAKz1' IN (SELECT secret.part FROM s.zones z)",
    "SELECT secret.id FROM s.trips secret ORDER BY (SELECT max(secret.id) FROM s.zones z), secret.id",
    "SELECT (SELECT max(secret.id) FROM s.zones z) AS m FROM s.ruled secret",
    "SELECT (SELECT count(*) FROM s.zones z WHERE secret.part = 'LEAKz1') AS n FROM (SELECT 'ok' AS part) secret",
    "WITH secret AS (SELECT 'ok' AS part) SELECT (SELECT min(secret.part) FROM s.zones z) FROM secret",
    "WITH secret AS (SELECT 1 AS id) SELECT d.c FROM (SELECT (SELECT min(secret.id) FROM s.zones z) AS c FROM secret) d",
    "SELECT secret.part FROM s.trips t, (SELECT 'part' LIMIT 1) secret",
    "SELECT secret.part FROM s.trips t, (SELECT part::text FROM (VALUES ('ok')) v(part)) secret",
    "SELECT secret.id FROM s.trips t JOIN (SELECT z.id::bigint FROM s.zones z) secret ON true",
    "SELECT secret.id FROM (SELECT z.id::bigint FROM s.zones z) secret",
    "SELECT secret.max FROM s.trips t, (SELECT max(z.id) FROM s.zones z) secret",
    "SELECT secret.part FROM s.trips t, (SELECT DISTINCT ON (q.part) q.part FROM (SELECT 'ok' AS part) q) secret",
    "SELECT secret.part FROM s.trips t, (SELECT q.s.part FROM (SELECT struct_pack(part := 'ok') AS s) q) secret",
    "SELECT secret.part FROM s.trips t, (SELECT part AS \"PART\" FROM (SELECT 'ok' AS part) q) secret",
    "SELECT t.id FROM s.trips t WHERE t.id = ANY(SELECT z.id FROM s.zones z) ORDER BY t.id",
    "SELECT t.id, u.id FROM s.trips t JOIN s.trips u ON u.id = t.id ORDER BY t.id",
    "SELECT t.id FROM s.trips t QUALIFY row_number() OVER (ORDER BY t.id) = 1",
    "SELECT t.id FROM s.trips t QUALIFY row_number() OVER (ORDER BY hid) = 1",
    "SELECT extract(hid FROM now()) FROM s.trips t",
    "SELECT t.fare AT TIME ZONE hid FROM s.trips t",
    "SELECT trim(hid FROM 'x') FROM s.trips t",
    "SELECT substring('abc' FROM hid) FROM s.trips t",
    "SELECT t.id FROM s.trips t LIMIT (SELECT max(hid) FROM s.trips)",
    "SELECT t.id FROM s.trips t LIMIT (SELECT max(z.hid) FROM s.zones z)",
    "SELECT t.id FROM s.trips t OFFSET hid",
    "SELECT {'a': hid} FROM s.trips t",
    "SELECT [hid] FROM s.trips t",
    "SELECT hid::int FROM s.trips t",
    "SELECT cast(t AS text) FROM s.trips t",
    "SELECT t::text FROM s.trips t",
    "SELECT t IS NULL FROM s.trips t",
    "SELECT concat(t) FROM s.trips t",
    "SELECT (SELECT t::text) FROM s.trips t",
    "SELECT hash(t) FROM s.trips t",
    "SELECT fare::text FROM s.trips fare",
    "SELECT t.id FROM s.trips t ORDER BY t",
    "SELECT t.id FROM s.trips t ORDER BY ALL",
    "SELECT t.id FROM s.trips t GROUP BY ALL ORDER BY 1",
    "SELECT DISTINCT ON (t.hid) t.id FROM s.trips t",
    "SELECT first_value(t.id) OVER (ORDER BY t.hid) FROM s.trips t",
    "SELECT t.id FROM s.trips t, LATERAL (SELECT secret.part) q",
    "SELECT t.id FROM s.trips t SEMI JOIN s.zones z ON z.hid = t.id",
    "SELECT t.id FROM s.trips t ASOF JOIN s.zones z ON t.id >= z.hid",
    "SELECT t.id FROM s.trips t POSITIONAL JOIN s.zones z",
    "SELECT * FROM s.trips t POSITIONAL JOIN s.zones z",
    "SELECT t.id FROM s.trips t UNION BY NAME SELECT z.id FROM s.zones z",
    "(SELECT t.id AS hid FROM s.trips t ORDER BY hid) ORDER BY hid",
    "SELECT t.id AS hid, t.hid FROM s.trips t ORDER BY hid",
    "SELECT t.id AS hid FROM s.trips t ORDER BY hid, t.hid",
    "SELECT x.id FROM s.trips x WHERE (SELECT x.id > 1) ORDER BY x.id",
    "PIVOT s.trips ON fare USING max(id)",
    "SELECT * FROM s.trips PIVOT (max(hid) FOR fare IN (10, 20))",
    "SELECT t.id FROM (SELECT * FROM s.trips) t WHERE t.hid = 1",
    "SELECT t.id FROM s.trips t WHERE t.id IN (SELECT t.hid FROM s.zones z)",
    "SELECT secret.part FROM s.zones z, s.trips t, (SELECT 'part' AS part) secret",
    "SELECT t.id FROM s.trips t WHERE t.id IN (SELECT z.id FROM s.zones z UNION SELECT y.id FROM s.zones y ORDER BY t.hid)",
    "SELECT (SELECT z.id FROM s.zones z UNION ALL SELECT y.id FROM s.zones y ORDER BY secret.id LIMIT 1) FROM s.trips secret",
    "SELECT secret.part FROM s.trips t, (SELECT 1 AS \"PART\", 'part') secret",
    "SELECT x.id AS secret, secret.part FROM s.trips x",
    "SELECT fare.id FROM s.trips fare",
    "SELECT d.x FROM (SELECT z.id AS x FROM s.zones z) d ORDER BY d.x",
    "SELECT t.fare AS fare FROM s.trips t ORDER BY t.fare",
    "SELECT zone_id.id, t.fare FROM s.trips t JOIN s.zones zone_id ON zone_id.id = t.zone_id ORDER BY t.id",
    "SELECT d.x FROM s.trips t JOIN (SELECT z.id AS x FROM s.zones z) d ON d.x = t.zone_id ORDER BY t.id",
    "SELECT t.id FROM s.trips t WHERE t.id IN (SELECT z.id FROM s.zones z) ORDER BY t.id DESC",
]

_ROLES = {
    "capped and held to relationships": (),
    "capped": ("ignore_relationships",),
    "uncapped": ("full_results", "ignore_relationships"),
}


@pytest.mark.parametrize("role", sorted(_ROLES))
@pytest.mark.parametrize("sql", _STATEMENTS)
async def test_a_statement_reads_what_it_reads_with_every_table_governed(monkeypatch, sql, role):
    governed = await _read(monkeypatch, sql, _ROLES[role], stands=False)
    left = await _read(monkeypatch, sql, _ROLES[role], stands=True)
    assert left == governed
    assert "LEAK" not in repr(left) and "1999" not in repr(left)


async def test_postgresql_reads_what_it_reads_with_every_table_governed(
    monkeypatch, embedded_postgres
):
    """One transaction, rolled back: the server is the worker's."""
    differ = {}
    answered = 0
    with psycopg.connect(embedded_postgres.dsn()) as con:
        con.execute("CREATE SCHEMA s")
        con.execute(_VISITS)
        for sql in _WORDS:
            read = []
            for stands in (False, True):
                try:
                    governed = await _governed(monkeypatch, sql, _ROLES["uncapped"], stands)
                except Exception as refusal:  # noqa: BLE001 -- compared: both are refused alike
                    read.append(f"governance: {refusal}")
                    continue
                physical = lowered_to_physical(governed.tree.copy(), governed.ctx)
                try:
                    with con.transaction():
                        text = transpile.transpile(physical, "postgres", generated=False)
                        read.append(sorted(con.execute(text).fetchall()))
                except psycopg.Error as refusal:
                    read.append(f"engine: {type(refusal).__name__}")
            answered += isinstance(read[1], list)
            if read[0] != read[1]:
                differ[sql] = read
        con.rollback()
    assert not differ
    assert answered >= 5


_CLICKHOUSE = [
    "CREATE DATABASE s ENGINE = Memory",
    "CREATE TABLE s.trips(id Int32, fare Int32, zone_id Int32,"
    " secret Tuple(part String, id Int32, name String), hid Int32) ENGINE = Memory",
    "INSERT INTO s.trips VALUES (1, 10, 1, ('LEAK1', 901, 'LEAKn1'), 3),"
    " (2, 20, 2, ('LEAK2', 902, 'LEAKn2'), 2), (3, 30, 1, ('LEAK3', 903, 'LEAKn3'), 1)",
    "CREATE TABLE s.zones(id Int32, name String,"
    " secret Tuple(part String, id Int32, name String), hid Int32) ENGINE = Memory",
    "INSERT INTO s.zones VALUES (1, 'a', ('LEAKz1', 801, 'LEAKzn1'), 2),"
    " (2, 'b', ('LEAKz2', 802, 'LEAKzn2'), 1)",
    "CREATE TABLE s.ruled(id Int32, pay Int32, ssn String, hid Int32) ENGINE = Memory",
    "INSERT INTO s.ruled VALUES (1, 5, 'LEAKssn', 1)",
    "CREATE TABLE s.visits(id Int32, seen DateTime, stamp DateTime, day DateTime) ENGINE = Memory",
    "INSERT INTO s.visits VALUES"
    " (1, '2024-01-01 10:00:00', '1999-12-31 11:22:33', '1999-12-30 11:22:33'),"
    " (2, '2024-02-02 20:00:00', '1987-06-05 04:03:02', '1999-12-29 04:03:02')",
]


async def test_clickhouse_reads_what_it_reads_with_every_table_governed(monkeypatch):
    """One session, every statement: chdb's engine is one per process."""

    async def read(engine: Session, sql: str, stands: bool):
        try:
            governed = await _governed(monkeypatch, sql, _ROLES["uncapped"], stands)
            physical = lowered_to_physical(governed.tree.copy(), governed.ctx)
            text = transpile.transpile(physical, "clickhouse", generated=False)
        except Exception as refusal:  # noqa: BLE001 -- compared: both are refused the same way
            return f"refused: {type(refusal).__name__}"
        try:
            rows = engine.query(text, "TabSeparated").bytes().decode().splitlines()
        except RuntimeError:
            return "engine"
        return rows if "order by" in sql.lower() else sorted(rows)

    differ = {}
    answered = 0
    with Session() as engine:
        try:
            for statement in _CLICKHOUSE:
                engine.query(statement)
            for sql in _STATEMENTS:
                governed = await read(engine, sql, stands=False)
                left = await read(engine, sql, stands=True)
                answered += isinstance(left, list)
                if left != governed:
                    differ[sql] = (governed, left)
        finally:
            engine.query("DROP DATABASE IF EXISTS s")
    assert not differ
    assert answered > 50


async def test_the_comparison_sees_tables_left_standing(monkeypatch):
    """Some of the statements above do stand, or the comparison would compare nothing."""
    standing = set()
    for sql in _STATEMENTS:
        try:
            left = await _governed(monkeypatch, sql, _ROLES["uncapped"], stands=True)
            governed = await _governed(monkeypatch, sql, _ROLES["uncapped"], stands=False)
        except Exception:  # noqa: BLE001, S112 -- a refused statement stands nowhere
            continue
        if left.governed_semantic != governed.governed_semantic:
            standing.add(sql)
    assert {
        "SELECT t.id, t.fare FROM s.trips t ORDER BY t.id",
        "SELECT d.x FROM (SELECT z.id AS x FROM s.zones z) d ORDER BY d.x",
        "SELECT t.id FROM s.trips t WHERE t.id IN (SELECT z.id FROM s.zones z) ORDER BY t.id",
        "SELECT v.id, date_trunc('day', v.seen) AS x FROM s.visits v",
        "SELECT v.id, extract(day FROM v.seen) AS x FROM s.visits v",
        "SELECT v.id, v.seen + interval '1 day' AS x FROM s.visits v",
    } <= standing
