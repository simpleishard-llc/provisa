# Copyright (c) 2026 Kenneth Stott
# Canary: b596c3c1-9835-42c2-b0df-97da5f5c5823
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Probe, to be removed: how openGauss writes what its values' forms read."""

import os
import time
import psycopg2
import pytest

pytestmark = [pytest.mark.integration, pytest.mark.requires_opengauss]
_SQL = r"""
select version()
show sql_compatibility
show behavior_compat_options
show timezone
show intervalstyle
show datestyle
show bytea_output
select 0.01::numeric::text, (-0.5)::numeric::text, 0.1::float8::text, 0.1::float4::text, json_build_object('a',0.01::numeric,'b',0.1::float8)::text
select set_config('behavior_compat_options', case when current_setting('behavior_compat_options') is null or current_setting('behavior_compat_options') = '' then 'display_leading_zero' else current_setting('behavior_compat_options') || ',display_leading_zero' end, false)
show behavior_compat_options
select 0.01::numeric::text, (-0.5)::numeric::text, 0.1::float8::text, 0.1::float4::text, json_build_object('a',0.01::numeric,'b',0.1::float8,'c',-0.5::numeric,'d','NaN'::float8,'e',1e300::float8, 'f', 0.1::float4, 'g', 1e-9::numeric(38,10))::text
create table if not exists pd (id int, a date, b pg_catalog.date, c "date", js jsonb, j json, t text)
select attname, atttypid::regtype::text, atttypmod from pg_attribute where attrelid='pd'::regclass and attnum>0
insert into pd values (1,'2024-01-02','2024-01-02','2024-01-02','[1.10]','[1.10]','')
insert into pd values (2,'infinity','infinity','infinity','{}','{}','x')
insert into pd values (3,'0044-03-15 BC','0044-03-15 BC','0044-03-15 BC','{}','{}','x')
select id, a::text, b::text, c::text, t is null from pd order by id
select b from pd where id=1
select json_build_object('b', b, 'a', a)::text from pd order by id
select json_build_object('js', js::text::json)::text from pd
select json_build_object('js', js::json)::text from pd
select json_build_object('js', js)::text from pd
select to_json(js)::text from pd
select row_to_json(x)::text from (select js from pd) x
select json_agg(js)::text from pd
select '2024-01-02 10:00:00'::date, '2024-01-02 10:00:00'::pg_catalog.date, cast('2024-01-02' as pg_catalog.date) = date '2024-01-02'
select count(*) from pd where b = '2024-01-02'::date
select count(*) from pd where b = '2024-01-02'
select count(*) from pd where b >= cast('2024-01-01' as timestamp)
select regexp_replace('a b c d', ' ', 'T')
select regexp_replace('2024-01-02 03:04:05.5 BC', '^([^ ]+) ', '\1T')
select regexp_replace('2024-01-02T03:04:05+00 BC', '([+-][0-9][0-9])( BC)?$', '\1:00\2'), regexp_replace('2024-01-02T03:04:05+00', '([+-][0-9][0-9])( BC)?$', '\1:00\2')
select '0044-03-15 01:02:03.5 BC'::timestamp::text, 'infinity'::timestamptz::text, '-infinity'::timestamp::text
select json_build_object('a', 'infinity'::timestamptz, 'b','-infinity'::timestamp, 'c', now())::text
select interval '1 year 2 mons 3 days 04:05:06.5', interval '-1 years -1 mons 00:00:10'
select '1.10'::money, '-0.05'::money, '-0.05'::money::numeric, '24:00:00'::time::text, '10:20:30+00'::timetz::text
select json_build_object('a', '1.10'::money::numeric)::text
select min(b), max(b) from pd where id = 1
select date_trunc('month', b) from pd where id=1
select extract(year from b) from pd where id=1
select b + 1, b - b, b + interval '1 day' from pd where id=1
"""


def test_probe():
    deadline = time.monotonic() + 300
    while True:
        try:
            con = psycopg2.connect(
                host="localhost",
                port=int(os.environ["OPENGAUSS_PORT"]),
                dbname="postgres",
                user="gaussdb",
                password="Provisa_2026!",
            )
            break
        except psycopg2.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(3)
    con.autocommit = True
    cur = con.cursor()
    said = []
    for s in _SQL.strip().splitlines():
        try:
            cur.execute(s)
            said.append(
                f"{s}\n   => {cur.fetchall() if cur.description else 'ok'} {[d[1] for d in cur.description or []]}"
            )
        except Exception as e:
            said.append(f"{s}\n   !! {type(e).__name__} {str(e)[:200]}")
    raise AssertionError("\n".join(said))
