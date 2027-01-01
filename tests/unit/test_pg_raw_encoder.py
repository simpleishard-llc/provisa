# Copyright (c) 2026 Kenneth Stott
# Canary: 5a0e4e6a-6f28-4e70-b917-80e581b5b2a7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A direct PostgreSQL read reaches the encoder as libpq holds it (REQ-2194): the driver hands
the encoder psycopg's PGresult, never Python rows, and the answer is byte for byte the one the
rows psycopg loads (with the driver's own loaders) gave. A row consumer still gets those rows."""

# Requirements: REQ-2194, REQ-2403

from __future__ import annotations

import json
import uuid

import psycopg
import pytest

from provisa._encoders import pgexec
from provisa._encoders.packstream import Read  # pyright: ignore[reportMissingModuleSource]
from provisa.bolt import messages as msg
from provisa.compiler.sql_types import ColumnRef
from provisa.executor import json_encoders as je
from provisa.executor.drivers import postgresql as pgd
from provisa.gql.assembler import to_serializable
from tests.unit.packstream import oracle

_COLUMNS = (
    "b bool, i2 int2, i4 int4, i8 int8, o oid, f4 float4, f8 float8, n numeric, t text, "
    "v varchar(20), ch char(5), nm name, j json, jb jsonb, u uuid, d date, ts timestamp, "
    "tz timestamptz"
)

# Ordinary values and every edge the driver's loaders special-case: NULLs, the float and numeric
# NaN and infinities, negative zero, the infinite and BC dates and timestamps, a year past 9999,
# an offset with seconds, a big numeric, escapes and non-ASCII text.
_ROWS = """
 (true, 1, -2, 9223372036854775807, 4000000000, 1.1, 1.000000000000001, 17.70,
  'héllo "q"' || chr(10), 'v', 'ab', 'nm', '{"a":1}', '{"b": [1,2]}',
  'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11', '2024-02-29', '2024-01-01 00:03:10.5',
  '2024-07-01 12:00:00+00'),
 (false, -32768, 0, -1, 0, 'NaN', 'Infinity', 'NaN', '', '', '', '', 'null', 'null', NULL,
  'infinity', '-infinity', 'infinity'),
 (NULL, NULL, NULL, NULL, NULL, '-Infinity', -0.0, -0.00, NULL, NULL, NULL, NULL, NULL, NULL,
  NULL, '0044-03-15 BC', '10000-01-01 00:00:00', '1850-01-01 00:00:00-04:56:02'),
 (true, 0, 0, 0, 0, 1e30, 1e-300, 123456789012345678901234567890.123456789, 'x', 'y', 'z', 'w',
  '[1]', '{}', 'A0EEBC99-9C0B-4EF8-BB6D-6BB9BD380A11', '1970-01-01',
  '1969-12-31 23:59:59.999999', '2024-03-10 02:30:00'),
 (true, 0, 0, 0, 0, 0, 0, 'Infinity', 'x', 'y', 'z', 'w', '[1]', '{}', NULL, '2000-01-01',
  '2000-01-01 00:00:00', '-infinity')
"""


@pytest.fixture
def conn(embedded_postgres):
    con = psycopg.connect(embedded_postgres.dsn(), autocommit=True)
    pgd._configure(con)
    table = f"pgraw_{uuid.uuid4().hex[:8]}"
    con.execute(f"CREATE TABLE {table} ({_COLUMNS})")
    con.execute(f"INSERT INTO {table} VALUES {_ROWS}")
    yield con, table
    con.execute(f"DROP TABLE {table}")
    con.close()


def _held(con: psycopg.Connection) -> pgd._Held:
    """``con`` as the driver holds one it lends."""
    facts = pgexec.Facts("test", raw_readable=True, zone=None, prepares=True)
    return pgd._Held(pgexec.Lender(1, 1), con, pgexec.Session(con.pgconn, facts, 100), {})


def _columns(cur: psycopg.Cursor) -> list[ColumnRef]:
    names = [d.name for d in cur.description or []]
    return [ColumnRef(alias=None, column=n, field_name=n, nested_in=None) for n in names]


@pytest.mark.parametrize("zone", ["UTC", "America/New_York", "+05:30"])
def test_the_libpq_read_answers_as_the_rows_did(conn, zone):
    con, table = conn
    con.execute(f"SET TimeZone = '{zone}'")
    cur = con.cursor()
    cur.execute(f"SELECT * FROM {table}")
    raw = pgd._raw_rows(con, cur.pgresult)
    assert raw is not None, "every column of the table is a type the libpq reader reads"
    types = pgd.PostgreSQLDriver()._type_names(
        _held(con), [d.type_code for d in cur.description or []]
    )
    encoders = je._encoders()
    from_rows = encoders.RowBatches([list(raw)], [None if t is None else str(t) for t in types])
    from_libpq = je.result_batches(_Result([raw]))
    assert type(from_libpq).__name__ == "PgBatches"
    columns = _columns(cur)
    assert je.graphql_field(from_libpq, columns).body == je.graphql_field(from_rows, columns).body


@pytest.mark.parametrize("zone", ["UTC", "America/New_York", "+05:30"])
def test_the_libpq_read_writes_a_date_as_postgresqls_json(conn, zone):
    """A date, timestamp and timestamptz of any year, whatever the session's zone, is what
    PostgreSQL's own JSON writes of it in a UTC session (REQ-1908, REQ-2171)."""
    con, table = conn
    con.execute("SET TimeZone = 'UTC'")
    cur = con.cursor()
    cur.execute(f"SELECT json_build_object('d', d, 'ts', ts, 'tz', tz) FROM {table}")
    expected = [json.loads(row[0]) for row in cur.fetchall()]
    con.execute(f"SET TimeZone = '{zone}'")
    cur.execute(f"SELECT d, ts, tz FROM {table}")
    raw = pgd._raw_rows(con, cur.pgresult)
    assert raw is not None
    body = je.graphql_field(je.result_batches(_Result([raw])), _columns(cur)).body
    assert json.loads(body) == expected


@pytest.mark.parametrize("zone", ["UTC", "America/New_York", "+05:30"])
@pytest.mark.parametrize("at", range(5))
def test_a_bolt_record_of_a_libpq_read_is_the_row_s(conn, zone, at):
    """A RECORD written from libpq's buffer is the one of the row psycopg reads there, a timestamptz
    in the session's zone by its name, one of a year Python's calendar has not as its text."""
    con, table = conn
    con.execute(f"SET TimeZone = '{zone}'")
    cur = con.cursor()
    names = "b, i2, i4, i8, f4, f8, n, t, v, ch, u, d, ts, tz"
    cur.execute(f"SELECT {names} FROM {table} ORDER BY ctid LIMIT 1 OFFSET {at}")
    raw = pgd._raw_rows(con, cur.pgresult)
    assert raw is not None
    read = Read(je.result_batches(_Result([raw])), [(n, "value") for n in names.split(", ")])
    records = read.records({}, {}, (5, 4))
    assert records is not None
    message = oracle.pack_message(msg.RECORD, to_serializable(list(raw[0]), keep_values=True))
    assert records[0] == len(message).to_bytes(2, "big") + message + b"\x00\x00"


def test_a_time_with_a_zone_is_a_bolt_time_and_text_in_json(conn):
    con, _table = conn
    cur = con.cursor()
    cur.execute(
        "SELECT '01:00:00.50+02'::timetz t, ARRAY['23:59:59-05:30:15'::timetz, NULL] l, "
        "'24:00:00+02'::timetz e"
    )
    raw = pgd._raw_rows(con, cur.pgresult)
    assert raw is not None
    read = Read(je.result_batches(_Result([raw])), [(n, "value") for n in "tle"])
    records = read.records({}, {}, (5, 4))
    assert records is not None
    message = oracle.pack_message(msg.RECORD, list(raw[0]))
    assert records[0] == len(message).to_bytes(2, "big") + message + b"\x00\x00"
    body = je.graphql_field(je.result_batches(_Result([raw])), _columns(cur)).body
    assert json.loads(body) == [
        {"t": "01:00:00.5+02:00", "l": ["23:59:59-05:30:15", None], "e": "24:00:00+02"}
    ]


def test_the_encoder_makes_no_python_row(conn):
    """The batch is handed over undecoded: nothing loads its rows on the way to the encoder."""
    con, table = conn
    cur = con.cursor()
    cur.execute(f"SELECT i4, n, t FROM {table}")
    raw = pgd._raw_rows(con, cur.pgresult)
    assert raw is not None
    je.graphql_field(je.result_batches(_Result([raw])), _columns(cur))
    assert raw._rows is None


def test_a_row_consumer_still_reads_rows(conn):
    con, table = conn
    cur = con.cursor()
    cur.execute(f"SELECT i4, t FROM {table} ORDER BY i4 NULLS LAST, t LIMIT 2")
    raw = pgd._raw_rows(con, cur.pgresult)
    assert raw is not None
    assert len(raw) == 2
    assert list(raw) == [(-2, 'héllo "q"\n'), (0, "")]
    assert raw[0] == (-2, 'héllo "q"\n')


# Every other column type: the driver's loaders' edge cases (interval fields neither Python type
# keeps, money's range, 24:00, offsets with seconds, IPv4-mapped and compressed IPv6), psycopg's
# text reads (ranges, enums, a type with no loader) and arrays of each, quoted, nested and bounded.
_MORE = [
    "SELECT interval '1 year 2 mons 3 days 04:05:06.5' a, interval '-1 days +02:00:00' b, "
    "interval '3 days' c, interval '26:01:00' d, interval '-00:00:00.000001' e, "
    "interval '999999999 days' f, interval '-178000000 years' g, interval '1 mon -1 days' h, "
    "interval '00:00:00' i, interval '-1 days -00:00:01' j, interval '01:02:03.123456' k, NULL::interval l",
    "SELECT 12.34::money a, (-1234.56)::money b, 0::money c, '92233720368547758.07'::money d, "
    "'-92233720368547758.08'::money e, 0.01::money f",
    "SELECT time '24:00:00' a, time '13:01:02.25' b, time '00:00:00' c, timetz '12:00:01.5+05:30' d, "
    "timetz '24:00:00+05' e, timetz '00:00:00+05:30:15' f, timetz '23:59:59.999999-12' g, "
    "timetz '10:00:00+00' h",
    "SELECT '\\x00ff'::bytea a, ''::bytea b, decode('5c22270a', 'hex') c, inet '1.2.3.4' d, "
    "inet '10.0.0.1/8' e, inet '::1' f, inet '::ffff:1.2.3.4' g, inet '2001:db8::1/64' h, inet '::' i, "
    "inet '1::' j, inet '0:0:1::' k, cidr '10.0.0.0/8' l, cidr '1.2.3.4/32' m, cidr '::/0' n, "
    "cidr '2001:db8::/32' o, inet '1.2.3.4/32' p",
    "SELECT ARRAY[1, NULL, 3]::int4[] a, ARRAY['a b', '\"q\"', NULL, 'NULL', '', 'x,y', '{}', "
    "'back\\\\slash', 'é']::text[] b, ARRAY[[1.5, 2], [3, 'NaN']]::numeric[] c, "
    "ARRAY[1.5, -0.0, 'Infinity']::float4[] d, ARRAY[date '2020-01-01', 'infinity', '0044-03-15 BC']::date[] e, "
    "ARRAY['{\"a\": 1}']::json[] f, ARRAY[interval '1 day', interval '1 mon']::interval[] g, "
    "ARRAY['\\x01'::bytea, '\\x5c22'::bytea] h,ARRAY['a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11']::uuid[] i, "
    "ARRAY[true, false, NULL] j, ARRAY[timestamptz '2024-07-01 12:00:00+00', 'infinity'] k, "
    "ARRAY[cidr '1.2.3.4/32', cidr '10.0.0.0/8', cidr '::1/128'] l, ARRAY[inet '1.2.3.4', inet '::1/64'] m, "
    "ARRAY[1.5::money] n, ARRAY[time '24:00:00', time '01:02:03'] o, ARRAY[timetz '01:02:03+05:30'] p, "
    "'{}'::int4[] q, '[0:1]={7,8}'::int4[] r, ARRAY[int4range(1, 5), 'empty'] s, "
    "ARRAY[timestamp '2024-01-01 00:00:00.5'] t",
    "SELECT int4range(1, 5) a, tstzrange('2024-01-01', NULL) b, 'ok'::{enum} c, ARRAY['ok', 'sad']::{enum}[] d, "
    "macaddr '08:00:2b:01:02:03' e, B'101' f, point(1, 2) g, 'a'::\"char\" h, 5::{domain} i, "
    "'{{1,2},{3,4}}'::int8[] j",
]


@pytest.fixture
def types(conn):
    con, table = conn
    enum, domain = f"{table}_e", f"{table}_d"
    con.execute(f"CREATE TYPE {enum} AS ENUM ('ok', 'sad')")
    con.execute(f"CREATE DOMAIN {domain} AS int4 CHECK (VALUE > 0)")
    yield con, enum, domain
    con.execute(f"DROP DOMAIN {domain}")
    con.execute(f"DROP TYPE {enum}")


@pytest.mark.parametrize("query", _MORE)
@pytest.mark.parametrize(
    "setting",
    ["SET TimeZone = 'UTC'", "SET TimeZone = 'America/New_York'", "SET bytea_output = 'escape'"],
)
def test_every_other_type_answers_as_the_rows_did(types, query, setting):
    con, enum, domain = types
    con.execute(setting)
    cur = con.cursor()
    cur.execute(query.replace("{enum}", enum).replace("{domain}", domain))
    raw = pgd._raw_rows(con, cur.pgresult)
    assert raw is not None, "every column is one the libpq reader reads"
    types_ = pgd.PostgreSQLDriver()._type_names(
        _held(con), [d.type_code for d in cur.description or []]
    )
    encoders = je._encoders()
    from_rows = encoders.RowBatches([list(raw)], [None if t is None else str(t) for t in types_])
    from_libpq = je.result_batches(_Result([raw]))
    columns = _columns(cur)
    assert je.graphql_field(from_libpq, columns).body == je.graphql_field(from_rows, columns).body


@pytest.mark.parametrize("output", ["hex", "escape"])
def test_an_empty_bytea_in_an_array_is_empty(conn, output):
    """An empty bytea array element is no bytes under either bytea_output, in the encoder's answer
    and in the rows (psycopg/psycopg#1555)."""
    con, _ = conn
    con.execute(f"SET bytea_output = '{output}'")
    cur = con.cursor()
    cur.execute("SELECT ARRAY['\\x01'::bytea, ''::bytea] AS h")
    raw = pgd._raw_rows(con, cur.pgresult)
    assert raw is not None
    body = je.graphql_field(je.result_batches(_Result([raw])), _columns(cur)).body
    assert body == rb'[{"h":["\\x01","\\x"]}]'
    assert list(raw) == [([b"\x01", b""],)]


def test_the_reader_takes_psycopgs_libpq_beside_psycopg2s():
    """psycopg2 (other readers use it) loads a libpq of its own; the reader takes psycopg's, not
    whichever is loaded. A process of its own: the reader is prepared once per process."""
    import subprocess
    import sys

    script = (
        "import psycopg2, psycopg\n"
        "from provisa.executor.drivers import postgresql as pgd\n"
        "pgd._prepare_raw_reader()\n"
        "print(pgd._psycopg_libpq())\n"
    )
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert "psycopg_binary" in done.stdout


def test_a_loader_the_reader_does_not_mirror_keeps_the_rows(conn):
    """A connection that reads a type with a loader of its own keeps psycopg's rows for it."""
    from psycopg.types.numeric import FloatLoader

    con, _ = conn
    con.adapters.register_loader("int4", FloatLoader)
    cur = con.cursor()
    cur.execute("SELECT 1::int4 AS i")
    assert pgd._raw_rows(con, cur.pgresult) is None


@pytest.mark.parametrize(
    ("setting", "query"),
    [
        ("SET IntervalStyle = 'iso_8601'", "SELECT interval '1 day' AS i"),
        ("SET DateStyle = 'SQL, DMY'", "SELECT date '2020-01-02' AS d"),
    ],
)
def test_a_text_the_reader_does_not_read_keeps_the_rows(conn, setting, query):
    """A session whose dates or intervals PostgreSQL writes in another style keeps the rows."""
    con, _ = conn
    con.execute(setting)
    cur = con.cursor()
    cur.execute(query)
    assert pgd._raw_rows(con, cur.pgresult) is None


def test_the_libpq_read_releases_the_gil(embedded_postgres):
    """REQ-2403: reading the cells from libpq's buffer and encoding them runs with the GIL released,
    so another Python thread keeps running through the whole call. A GIL held through any part of
    it (the read was once done while the argument was taken, with the GIL) stops that thread for
    that part: the longest pause it sees is then a fifth of the call or more."""
    import sys
    import threading
    import time

    con = psycopg.connect(embedded_postgres.dsn(), autocommit=True)
    pgd._configure(con)
    cur = con.cursor()
    cur.execute(
        "SELECT g::int8 AS a, (g % 97)::int4 AS b, (g / 7.0)::numeric(12,2) AS c, "
        "md5(g::text) AS d, (g * 1.5)::float8 AS e FROM generate_series(1, 200000) g"
    )
    raw = pgd._raw_rows(con, cur.pgresult)
    assert raw is not None
    batches = je.result_batches(_Result([raw]))
    plan = je.plan_tuples(_columns(cur))
    encoders = je._encoders()
    encoders.graphql.encode_field(batches, plan, None)  # warm

    ticks: list[float] = []
    stop = threading.Event()

    def count() -> None:
        while not stop.is_set():
            ticks.append(time.perf_counter())

    old = sys.getswitchinterval()
    sys.setswitchinterval(0.001)
    ratios = []
    try:
        t = threading.Thread(target=count)
        t.start()
        for _ in range(5):
            time.sleep(0.01)
            start = time.perf_counter()
            encoders.graphql.encode_field(batches, plan, None)
            end = time.perf_counter()
            inside = [x for x in ticks if start <= x <= end]
            points = [start, *inside, end]
            gap = max(b - a for a, b in zip(points, points[1:]))
            ratios.append(gap / (end - start))
        stop.set()
        t.join()
    finally:
        sys.setswitchinterval(old)
        con.close()
    assert min(ratios) < 0.1, ratios


# box[]: PostgreSQL separates the elements with ``;`` (pg_type.typdelim), and a box's own text holds
# commas that are never quoted.
_BOXES = [
    ("ARRAY[box '((1,1),(0,0))', box '((3,3),(2,2))']", b'["(1,1),(0,0)","(3,3),(2,2)"]'),
    ("ARRAY[box '((1,1),(0,0))']", b'["(1,1),(0,0)"]'),
    (
        "ARRAY[[box '((1,1),(0,0))', NULL], [box '((3,3),(2,2))', box '((5,5),(4.5,4))']]",
        b'[["(1,1),(0,0)",null],["(3,3),(2,2)","(5,5),(4.5,4)"]]',
    ),
    ("ARRAY[NULL, box '((1,1),(0,0))', NULL]", b'[null,"(1,1),(0,0)",null]'),
    ("ARRAY[NULL, NULL]::box[]", b"[null,null]"),
    ("'{}'::box[]", b"[]"),
    ("NULL::box[]", b"null"),
    (
        "'[0:1]={(1,1),(0,0);(3,3),(2,2)}'::box[]",
        b'["(1,1),(0,0)","(3,3),(2,2)"]',
    ),
]


@pytest.mark.parametrize(("value", "expected"), _BOXES)
def test_a_box_array_is_split_between_its_boxes(conn, value, expected):
    """A box array reads as its boxes, as the rows do; a comma-separated array beside it and a
    box column keep their own reading."""
    con, _ = conn
    cur = con.cursor()
    cur.execute(f"SELECT {value} AS b, ARRAY['x;y', 'z'] AS t, box '((1,1),(0,0))' AS one")
    raw = pgd._raw_rows(con, cur.pgresult)
    assert raw is not None
    types_ = pgd.PostgreSQLDriver()._type_names(
        _held(con), [d.type_code for d in cur.description or []]
    )
    from_rows = je._encoders().RowBatches(
        [list(raw)], [None if t is None else str(t) for t in types_]
    )
    columns = _columns(cur)
    body = je.graphql_field(je.result_batches(_Result([raw])), columns).body
    assert body == b'[{"b":' + expected + b',"t":["x;y","z"],"one":"(1,1),(0,0)"}]'
    assert body == je.graphql_field(from_rows, columns).body


def test_every_array_type_is_split_at_its_own_delimiter(conn):
    """Every array type PostgreSQL has that the libpq reader takes: two NULLs joined by the
    element type's pg_type.typdelim read as two elements, and box is the only one whose
    delimiter is not a comma."""
    con, _ = conn
    rows = con.execute(
        "SELECT a.oid, e.typname, e.typdelim::text, a.oid::regtype::text FROM pg_type e "
        "JOIN pg_type a ON a.oid = e.typarray "
        "WHERE e.typnamespace = 'pg_catalog'::regnamespace AND e.typtype <> 'c' ORDER BY a.oid"
    ).fetchall()
    assert [name for _, name, delimiter, _ in rows if delimiter != ","] == ["box"]
    read = [r for r in rows if (pgd._column_kind(con.adapters, r[0]) or 0) < 0]
    assert {"box", "int4", "text", "point", "polygon"} <= {name for _, name, _, _ in read}
    for _, name, delimiter, array_type in read:
        cur = con.cursor()
        cur.execute(f"SELECT '{{NULL{delimiter}NULL}}'::{array_type} AS a")
        raw = pgd._raw_rows(con, cur.pgresult)
        assert raw is not None, name
        body = je.graphql_field(je.result_batches(_Result([raw])), _columns(cur)).body
        assert body == b'[{"a":[null,null]}]', name


class _Result:
    """The ResultStream surface result_batches reads: a row result's batches."""

    column_types = None

    def __init__(self, batches: list) -> None:
        self._batches = batches

    def batches(self):
        yield from self._batches
