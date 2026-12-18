# Copyright (c) 2026 Kenneth Stott
# Canary: 7a55ef6d-a787-4de9-9ca8-da191d719158
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.
"""The queries of the engine comparison (REQ-2396, PostgreSQL as the engine against Trino): the 22
TPC-H queries and a moderate-analytics set.

Each TPC-H query is the TPC-H specification's text with its validation substitution parameters, in
PostgreSQL's dialect (the dialect Provisa's SQL front ends read), with one change: query 15's view
is a common table expression, since a client of Provisa creates no view. Every table is written
``{s}name``: Provisa reads it as ``tpch.name`` (the domain ``tpch``), the reference DuckDB as
``name``.

The moderate-analytics set (``MODERATE``, numbered from 101) is the typical BI work the requirement
names as moderate: filtered aggregates over a month or a quarter, top-N lists and small joins of
the dimension tables, each over the same tables and each joining across the two sources. Every
top-N list orders on a key after its measure, so its rows are one answer.

The tables are split across two PostgreSQL databases (REQ-2396, amended 2026-12-15: two live
PostgreSQL sources), so most joins cross them:

* sales: ``customer``, ``orders``, ``nation``, ``region``;
* supply: ``lineitem``, ``part``, ``partsupp``, ``supplier``.

A query whose tables are all in one source is still sent and timed; the tables say which queries
cross sources, and the findings rest on those.
"""

# Requirements: REQ-2396

from __future__ import annotations

import re

SALES, SUPPLY = "sales", "supply"
SOURCES = (SALES, SUPPLY)

PLACEMENT: dict[str, str] = {
    "customer": SALES,
    "orders": SALES,
    "nation": SALES,
    "region": SALES,
    "lineitem": SUPPLY,
    "part": SUPPLY,
    "partsupp": SUPPLY,
    "supplier": SUPPLY,
}

TPCH, MODERATE_SET = "tpch", "moderate"

QUERIES: dict[int, str] = {
    1: """
select l_returnflag, l_linestatus, sum(l_quantity) as sum_qty,
       sum(l_extendedprice) as sum_base_price,
       sum(l_extendedprice * (1 - l_discount)) as sum_disc_price,
       sum(l_extendedprice * (1 - l_discount) * (1 + l_tax)) as sum_charge,
       avg(l_quantity) as avg_qty, avg(l_extendedprice) as avg_price,
       avg(l_discount) as avg_disc, count(*) as count_order
from {s}lineitem
where l_shipdate <= date '1998-12-01' - interval '90' day
group by l_returnflag, l_linestatus
order by l_returnflag, l_linestatus
""",
    2: """
select s_acctbal, s_name, n_name, p_partkey, p_mfgr, s_address, s_phone, s_comment
from {s}part, {s}supplier, {s}partsupp, {s}nation, {s}region
where p_partkey = ps_partkey and s_suppkey = ps_suppkey and p_size = 15
  and p_type like '%BRASS' and s_nationkey = n_nationkey and n_regionkey = r_regionkey
  and r_name = 'EUROPE'
  and ps_supplycost = (
    select min(ps_supplycost)
    from {s}partsupp, {s}supplier, {s}nation, {s}region
    where p_partkey = ps_partkey and s_suppkey = ps_suppkey and s_nationkey = n_nationkey
      and n_regionkey = r_regionkey and r_name = 'EUROPE')
order by s_acctbal desc, n_name, s_name, p_partkey
limit 100
""",
    3: """
select l_orderkey, sum(l_extendedprice * (1 - l_discount)) as revenue, o_orderdate,
       o_shippriority
from {s}customer, {s}orders, {s}lineitem
where c_mktsegment = 'BUILDING' and c_custkey = o_custkey and l_orderkey = o_orderkey
  and o_orderdate < date '1995-03-15' and l_shipdate > date '1995-03-15'
group by l_orderkey, o_orderdate, o_shippriority
order by revenue desc, o_orderdate
limit 10
""",
    4: """
select o_orderpriority, count(*) as order_count
from {s}orders
where o_orderdate >= date '1993-07-01' and o_orderdate < date '1993-07-01' + interval '3' month
  and exists (
    select * from {s}lineitem where l_orderkey = o_orderkey and l_commitdate < l_receiptdate)
group by o_orderpriority
order by o_orderpriority
""",
    5: """
select n_name, sum(l_extendedprice * (1 - l_discount)) as revenue
from {s}customer, {s}orders, {s}lineitem, {s}supplier, {s}nation, {s}region
where c_custkey = o_custkey and l_orderkey = o_orderkey and l_suppkey = s_suppkey
  and c_nationkey = s_nationkey and s_nationkey = n_nationkey and n_regionkey = r_regionkey
  and r_name = 'ASIA' and o_orderdate >= date '1994-01-01'
  and o_orderdate < date '1994-01-01' + interval '1' year
group by n_name
order by revenue desc
""",
    6: """
select sum(l_extendedprice * l_discount) as revenue
from {s}lineitem
where l_shipdate >= date '1994-01-01' and l_shipdate < date '1994-01-01' + interval '1' year
  and l_discount between 0.06 - 0.01 and 0.06 + 0.01 and l_quantity < 24
""",
    7: """
select supp_nation, cust_nation, l_year, sum(volume) as revenue
from (
  select n1.n_name as supp_nation, n2.n_name as cust_nation,
         extract(year from l_shipdate) as l_year,
         l_extendedprice * (1 - l_discount) as volume
  from {s}supplier, {s}lineitem, {s}orders, {s}customer, {s}nation n1, {s}nation n2
  where s_suppkey = l_suppkey and o_orderkey = l_orderkey and c_custkey = o_custkey
    and s_nationkey = n1.n_nationkey and c_nationkey = n2.n_nationkey
    and ((n1.n_name = 'FRANCE' and n2.n_name = 'GERMANY')
      or (n1.n_name = 'GERMANY' and n2.n_name = 'FRANCE'))
    and l_shipdate between date '1995-01-01' and date '1996-12-31'
) as shipping
group by supp_nation, cust_nation, l_year
order by supp_nation, cust_nation, l_year
""",
    8: """
select o_year, sum(case when nation = 'BRAZIL' then volume else 0 end) / sum(volume) as mkt_share
from (
  select extract(year from o_orderdate) as o_year,
         l_extendedprice * (1 - l_discount) as volume, n2.n_name as nation
  from {s}part, {s}supplier, {s}lineitem, {s}orders, {s}customer, {s}nation n1, {s}nation n2,
       {s}region
  where p_partkey = l_partkey and s_suppkey = l_suppkey and l_orderkey = o_orderkey
    and o_custkey = c_custkey and c_nationkey = n1.n_nationkey
    and n1.n_regionkey = r_regionkey and r_name = 'AMERICA' and s_nationkey = n2.n_nationkey
    and o_orderdate between date '1995-01-01' and date '1996-12-31'
    and p_type = 'ECONOMY ANODIZED STEEL'
) as all_nations
group by o_year
order by o_year
""",
    9: """
select nation, o_year, sum(amount) as sum_profit
from (
  select n_name as nation, extract(year from o_orderdate) as o_year,
         l_extendedprice * (1 - l_discount) - ps_supplycost * l_quantity as amount
  from {s}part, {s}supplier, {s}lineitem, {s}partsupp, {s}orders, {s}nation
  where s_suppkey = l_suppkey and ps_suppkey = l_suppkey and ps_partkey = l_partkey
    and p_partkey = l_partkey and o_orderkey = l_orderkey and s_nationkey = n_nationkey
    and p_name like '%green%'
) as profit
group by nation, o_year
order by nation, o_year desc
""",
    10: """
select c_custkey, c_name, sum(l_extendedprice * (1 - l_discount)) as revenue, c_acctbal,
       n_name, c_address, c_phone, c_comment
from {s}customer, {s}orders, {s}lineitem, {s}nation
where c_custkey = o_custkey and l_orderkey = o_orderkey and o_orderdate >= date '1993-10-01'
  and o_orderdate < date '1993-10-01' + interval '3' month and l_returnflag = 'R'
  and c_nationkey = n_nationkey
group by c_custkey, c_name, c_acctbal, c_phone, n_name, c_address, c_comment
order by revenue desc
limit 20
""",
    11: """
select ps_partkey, sum(ps_supplycost * ps_availqty) as value
from {s}partsupp, {s}supplier, {s}nation
where ps_suppkey = s_suppkey and s_nationkey = n_nationkey and n_name = 'GERMANY'
group by ps_partkey
having sum(ps_supplycost * ps_availqty) > (
  select sum(ps_supplycost * ps_availqty) * {fraction}
  from {s}partsupp, {s}supplier, {s}nation
  where ps_suppkey = s_suppkey and s_nationkey = n_nationkey and n_name = 'GERMANY')
order by value desc
""",
    12: """
select l_shipmode,
       sum(case when o_orderpriority = '1-URGENT' or o_orderpriority = '2-HIGH'
           then 1 else 0 end) as high_line_count,
       sum(case when o_orderpriority <> '1-URGENT' and o_orderpriority <> '2-HIGH'
           then 1 else 0 end) as low_line_count
from {s}orders, {s}lineitem
where o_orderkey = l_orderkey and l_shipmode in ('MAIL', 'SHIP')
  and l_commitdate < l_receiptdate and l_shipdate < l_commitdate
  and l_receiptdate >= date '1994-01-01' and l_receiptdate < date '1994-01-01' + interval '1' year
group by l_shipmode
order by l_shipmode
""",
    13: """
select c_count, count(*) as custdist
from (
  select c_custkey, count(o_orderkey) as c_count
  from {s}customer left outer join {s}orders
    on c_custkey = o_custkey and o_comment not like '%special%requests%'
  group by c_custkey
) as c_orders
group by c_count
order by custdist desc, c_count desc
""",
    14: """
select 100.00 * sum(case when p_type like 'PROMO%' then l_extendedprice * (1 - l_discount)
                    else 0 end) / sum(l_extendedprice * (1 - l_discount)) as promo_revenue
from {s}lineitem, {s}part
where l_partkey = p_partkey and l_shipdate >= date '1995-09-01'
  and l_shipdate < date '1995-09-01' + interval '1' month
""",
    15: """
with revenue0 as (
  select l_suppkey as supplier_no, sum(l_extendedprice * (1 - l_discount)) as total_revenue
  from {s}lineitem
  where l_shipdate >= date '1996-01-01' and l_shipdate < date '1996-01-01' + interval '3' month
  group by l_suppkey
)
select s_suppkey, s_name, s_address, s_phone, total_revenue
from {s}supplier, revenue0
where s_suppkey = supplier_no and total_revenue = (select max(total_revenue) from revenue0)
order by s_suppkey
""",
    16: """
select p_brand, p_type, p_size, count(distinct ps_suppkey) as supplier_cnt
from {s}partsupp, {s}part
where p_partkey = ps_partkey and p_brand <> 'Brand#45' and p_type not like 'MEDIUM POLISHED%'
  and p_size in (49, 14, 23, 45, 19, 3, 36, 9)
  and ps_suppkey not in (
    select s_suppkey from {s}supplier where s_comment like '%Customer%Complaints%')
group by p_brand, p_type, p_size
order by supplier_cnt desc, p_brand, p_type, p_size
""",
    17: """
select sum(l_extendedprice) / 7.0 as avg_yearly
from {s}lineitem, {s}part
where p_partkey = l_partkey and p_brand = 'Brand#23' and p_container = 'MED BOX'
  and l_quantity < (select 0.2 * avg(l_quantity) from {s}lineitem where l_partkey = p_partkey)
""",
    18: """
select c_name, c_custkey, o_orderkey, o_orderdate, o_totalprice, sum(l_quantity) as sum_qty
from {s}customer, {s}orders, {s}lineitem
where o_orderkey in (
    select l_orderkey from {s}lineitem group by l_orderkey having sum(l_quantity) > 300)
  and c_custkey = o_custkey and o_orderkey = l_orderkey
group by c_name, c_custkey, o_orderkey, o_orderdate, o_totalprice
order by o_totalprice desc, o_orderdate
limit 100
""",
    19: """
select sum(l_extendedprice * (1 - l_discount)) as revenue
from {s}lineitem, {s}part
where (p_partkey = l_partkey and p_brand = 'Brand#12'
       and p_container in ('SM CASE', 'SM BOX', 'SM PACK', 'SM PKG')
       and l_quantity >= 1 and l_quantity <= 1 + 10 and p_size between 1 and 5
       and l_shipmode in ('AIR', 'AIR REG') and l_shipinstruct = 'DELIVER IN PERSON')
   or (p_partkey = l_partkey and p_brand = 'Brand#23'
       and p_container in ('MED BAG', 'MED BOX', 'MED PKG', 'MED PACK')
       and l_quantity >= 10 and l_quantity <= 10 + 10 and p_size between 1 and 10
       and l_shipmode in ('AIR', 'AIR REG') and l_shipinstruct = 'DELIVER IN PERSON')
   or (p_partkey = l_partkey and p_brand = 'Brand#34'
       and p_container in ('LG CASE', 'LG BOX', 'LG PACK', 'LG PKG')
       and l_quantity >= 20 and l_quantity <= 20 + 10 and p_size between 1 and 15
       and l_shipmode in ('AIR', 'AIR REG') and l_shipinstruct = 'DELIVER IN PERSON')
""",
    20: """
select s_name, s_address
from {s}supplier, {s}nation
where s_suppkey in (
    select ps_suppkey from {s}partsupp
    where ps_partkey in (select p_partkey from {s}part where p_name like 'forest%')
      and ps_availqty > (
        select 0.5 * sum(l_quantity) from {s}lineitem
        where l_partkey = ps_partkey and l_suppkey = ps_suppkey
          and l_shipdate >= date '1994-01-01'
          and l_shipdate < date '1994-01-01' + interval '1' year))
  and s_nationkey = n_nationkey and n_name = 'CANADA'
order by s_name
""",
    21: """
select s_name, count(*) as numwait
from {s}supplier, {s}lineitem l1, {s}orders, {s}nation
where s_suppkey = l1.l_suppkey and o_orderkey = l1.l_orderkey and o_orderstatus = 'F'
  and l1.l_receiptdate > l1.l_commitdate
  and exists (
    select * from {s}lineitem l2
    where l2.l_orderkey = l1.l_orderkey and l2.l_suppkey <> l1.l_suppkey)
  and not exists (
    select * from {s}lineitem l3
    where l3.l_orderkey = l1.l_orderkey and l3.l_suppkey <> l1.l_suppkey
      and l3.l_receiptdate > l3.l_commitdate)
  and s_nationkey = n_nationkey and n_name = 'SAUDI ARABIA'
group by s_name
order by numwait desc, s_name
limit 100
""",
    22: """
select cntrycode, count(*) as numcust, sum(c_acctbal) as totacctbal
from (
  select substring(c_phone from 1 for 2) as cntrycode, c_acctbal
  from {s}customer
  where substring(c_phone from 1 for 2) in ('13', '31', '23', '29', '30', '18', '17')
    and c_acctbal > (
      select avg(c_acctbal) from {s}customer
      where c_acctbal > 0.00
        and substring(c_phone from 1 for 2) in ('13', '31', '23', '29', '30', '18', '17'))
    and not exists (select * from {s}orders where o_custkey = c_custkey)
) as custsale
group by cntrycode
order by cntrycode
""",
}

MODERATE: dict[int, str] = {
    # a filtered aggregate: one month's revenue by order priority
    101: """
select o_orderpriority, count(*) as line_count,
       sum(l_extendedprice * (1 - l_discount)) as revenue
from {s}orders, {s}lineitem
where l_orderkey = o_orderkey
  and o_orderdate >= date '1995-06-01' and o_orderdate < date '1995-07-01'
group by o_orderpriority
order by o_orderpriority
""",
    # top-N: a quarter's ten best customers
    102: """
select c_custkey, c_name, sum(l_extendedprice * (1 - l_discount)) as revenue
from {s}customer, {s}orders, {s}lineitem
where c_custkey = o_custkey and l_orderkey = o_orderkey
  and o_orderdate >= date '1996-01-01' and o_orderdate < date '1996-04-01'
group by c_custkey, c_name
order by revenue desc, c_custkey
limit 10
""",
    # a small join: suppliers and their balances by region
    103: """
select r_name, count(*) as suppliers, sum(s_acctbal) as balance
from {s}supplier, {s}nation, {s}region
where s_nationkey = n_nationkey and n_regionkey = r_regionkey
group by r_name
order by r_name
""",
    # top-N: the parts most shipped to one nation in one month
    104: """
select p_partkey, p_name, sum(l_quantity) as quantity
from {s}lineitem, {s}part, {s}orders, {s}customer, {s}nation
where l_partkey = p_partkey and l_orderkey = o_orderkey and o_custkey = c_custkey
  and c_nationkey = n_nationkey and n_name = 'GERMANY'
  and l_shipdate >= date '1997-03-01' and l_shipdate < date '1997-04-01'
group by p_partkey, p_name
order by quantity desc, p_partkey
limit 10
""",
    # a filtered aggregate: one market segment's revenue a day over one week
    105: """
select o_orderdate, count(distinct o_orderkey) as order_count,
       sum(l_extendedprice * (1 - l_discount)) as revenue
from {s}customer, {s}orders, {s}lineitem
where c_custkey = o_custkey and l_orderkey = o_orderkey and c_mktsegment = 'AUTOMOBILE'
  and o_orderdate >= date '1994-09-05' and o_orderdate < date '1994-09-12'
group by o_orderdate
order by o_orderdate
""",
    # a small join, top-N: Europe's twenty suppliers with the highest balances
    106: """
select s_suppkey, s_name, n_name, s_acctbal
from {s}supplier, {s}nation, {s}region
where s_nationkey = n_nationkey and n_regionkey = r_regionkey and r_name = 'EUROPE'
order by s_acctbal desc, s_suppkey
limit 20
""",
    # a filtered aggregate: the customers a ship mode served in one month
    107: """
select l_shipmode, count(distinct o_custkey) as customers
from {s}lineitem, {s}orders
where l_orderkey = o_orderkey
  and l_shipdate >= date '1995-11-01' and l_shipdate < date '1995-12-01'
group by l_shipmode
order by l_shipmode
""",
    # a filtered aggregate: a quarter's average line price by region
    108: """
select r_name, avg(l_extendedprice) as avg_price, count(*) as line_count
from {s}lineitem, {s}orders, {s}customer, {s}nation, {s}region
where l_orderkey = o_orderkey and o_custkey = c_custkey and c_nationkey = n_nationkey
  and n_regionkey = r_regionkey
  and o_orderdate >= date '1993-04-01' and o_orderdate < date '1993-07-01'
group by r_name
order by r_name
""",
    # top-N: one week's most valuable orders with a line received late
    109: """
select o_orderkey, o_totalprice, count(*) as late_lines
from {s}orders, {s}lineitem
where l_orderkey = o_orderkey and l_receiptdate > l_commitdate
  and o_orderdate >= date '1996-08-05' and o_orderdate < date '1996-08-12'
group by o_orderkey, o_totalprice
order by o_totalprice desc, o_orderkey
limit 25
""",
    # a filtered aggregate: one brand's stock value by the supplier's nation
    110: """
select n_name, count(*) as offers, sum(ps_supplycost * ps_availqty) as stock_value
from {s}partsupp, {s}part, {s}supplier, {s}nation
where ps_partkey = p_partkey and ps_suppkey = s_suppkey and s_nationkey = n_nationkey
  and p_brand = 'Brand#23'
group by n_name
order by n_name
""",
}

#: Every query of the comparison, TPC-H's and the moderate set's.
ALL: dict[int, str] = {**QUERIES, **MODERATE}

_TABLE = re.compile(r"\{s\}([a-z]+)")


def fraction(scale: float) -> str:
    """Query 11's FRACTION: 0.0001 divided by the scale factor (TPC-H 2.4.11.3)."""
    return f"{0.0001 / scale:.10f}".rstrip("0")


def text(number: int, schema: str, scale: float) -> str:
    """Query ``number`` with its tables in ``schema`` (``""`` for none) at scale factor ``scale``."""
    prefix = f"{schema}." if schema else ""
    return ALL[number].replace("{s}", prefix).replace("{fraction}", fraction(scale)).strip()


def query_set(number: int) -> str:
    """Which set a query is of: TPC-H's or the moderate-analytics set."""
    return MODERATE_SET if number in MODERATE else TPCH


def label(number: int) -> str:
    return f"M{number}" if number in MODERATE else f"Q{number}"


def tables_of(number: int) -> frozenset[str]:
    return frozenset(_TABLE.findall(ALL[number]))


def sources_of(number: int) -> frozenset[str]:
    return frozenset(PLACEMENT[t] for t in tables_of(number))


def crosses_sources(number: int) -> bool:
    return len(sources_of(number)) > 1
