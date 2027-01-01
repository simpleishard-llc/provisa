# Copyright (c) 2026 Kenneth Stott
# Canary: 7d1c5e42-90ab-4c37-8f16-2b6ad3e8c905
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which column a name reads beside a select item that may be several columns (REQ-039). DuckDB
gives ``unlist(s) AS c`` a column for each field of ``s`` and none called ``c``, so ``c`` is read of
the query around it. Each case runs on DuckDB or PostgreSQL, a client's own through the pipeline
every SQL client shares."""

# Requirements: REQ-039, REQ-603, REQ-2131

from __future__ import annotations

import duckdb
import pytest
import sqlglot

import provisa.api.app as app_mod
from provisa.compiler import stage2
from provisa.compiler.name_binding import bind_written_columns
from provisa.compiler.relation_columns import model_columns
from provisa.compiler.rls import RLSContext
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.compiler.sql_types import JoinMeta
from provisa.compiler.view_expand import VIEW_MARK
from provisa.pgwire import _pipeline
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler import transpile as T
from tests.unit.test_cte_shadows_table import _col, _meta, _routed, _table
from tests.unit.test_governance_by_construction import _gov as _writer
from tests.unit.test_governed_sql_engine_internals import _state
from tests.unit.test_view_names_bound_once import (  # noqa: F401
    _gov,
    on_duckdb,
    on_postgres,
    rows,
)

pytestmark = pytest.mark.unit

#: Items DuckDB gives a column for each field of, whatever their alias.
_SEVERAL = (
    "unlist(struct_pack(k := 1))",
    "UNLIST(struct_pack(k := 1))",
    '"unlist"(struct_pack(k := 1))',
    "main.unlist(struct_pack(k := 1))",
    "main.unnest(struct_pack(k := 1))",
    "system.main.unnest(struct_pack(k := 1))",
    "pg_catalog.unnest(struct_pack(k := 1))",
    "unnest(struct_pack(k := 1))",
)
#: Items of one column, each the text ``own``.
_ONE = (
    "'own'",
    "lower('OWN')",
    "CAST('own' AS text)",
    "'ow' || 'n'",
    "CASE WHEN 1 < 2 THEN 'own' ELSE 'x' END",
    "coalesce(NULL, 'own')",
    "max('own')",
    "(SELECT 'own')",
    "substring('owner' FROM 1 FOR 3)",
)

# --- a client's statement, through the pipeline ----------------------------------------------------


@pytest.fixture(params=["ssn", "pay"], ids=["hidden key", "masked key"])
def keyed(request, monkeypatch):
    """``s.people`` joined to ``s.acct`` by a relationship on a column the role reads hidden
    (``ssn``) or masked (``pay``); its name."""
    _joined_by(request.param, monkeypatch)
    return request.param


@pytest.fixture
def masked(monkeypatch):
    """:func:`keyed` by the masked column, to a role hidden none: no rule on a name no table has
    (V003) refuses a statement before what it reads is found."""
    _joined_by("pay", monkeypatch, hidden=())
    return "pay"


def _joined_by(key: str, monkeypatch, hidden: tuple[str, ...] = ("ssn", "held_by")) -> None:
    def text(name: str):
        return _col(name, "varchar", "owner") if name in hidden else _col(name, "varchar")

    st = _state(["*"])
    acct = _meta(2, "acct", "acct")
    ctx = st.contexts["analyst"]
    ctx.tables = {"people": _meta(1, "people", "people"), "acct": acct}
    ctx.joins = {
        ("People", "acct"): JoinMeta(
            source_column=key,
            target_column="held_by",
            source_column_type="varchar",
            target_column_type="varchar",
            target=acct,
            cardinality="many-to-one",
            registered=True,
        )
    }
    st.tables = [
        _table(1, "people", [_col("id"), text("pay"), text("ssn")]),
        _table(2, "acct", [_col("id"), text("held_by")]),
    ]
    mask = MaskingRule(mask_type=MaskType.constant, value="***")
    st.masking_rules = {
        (1, "analyst"): {c: (mask, "varchar") for c in ("pay", "ssn") if c not in hidden}
    }
    st.rls_contexts = {"analyst": RLSContext(rules={})}
    st.roles["analyst"]["capabilities"] = ["full_results"]
    monkeypatch.setattr(app_mod, "state", st, raising=False)


async def _answers(sql: str) -> list[list[tuple]]:
    """The rows of ``sql`` on DuckDB, as the engine's route and the direct route send it."""
    governed = await _pipeline.govern_statement(sql, "analyst")
    sent = [await _routed(sql), lowered_to_physical(governed.tree.copy(), governed.ctx)]
    con = duckdb.connect()
    con.execute("ATTACH ':memory:' AS pg")
    for schema in ("pg.s", "s"):
        con.execute(f"CREATE SCHEMA {schema}")
        con.execute(f"CREATE TABLE {schema}.people(id INT, pay VARCHAR, ssn VARCHAR)")
        con.execute(f"INSERT INTO {schema}.people VALUES (1, 'real-pay', 'real-ssn')")
        con.execute(f"CREATE TABLE {schema}.acct(id INT, held_by VARCHAR)")
        con.execute(f"INSERT INTO {schema}.acct VALUES (7, 'real-pay'), (8, 'real-ssn')")
    return [
        con.execute(T.written(T.duckdb_lowered(tree, generated=False), "duckdb")).fetchall()
        for tree in sent
    ]


_JOINED = "FROM s.people c JOIN s.acct a ON c.{key} = a.held_by"
_READS = {
    "cast": "SELECT (SELECT CAST(c AS text) FROM (SELECT {item} AS c) z LIMIT 1) AS x " + _JOINED,
    "bare": "SELECT (SELECT c FROM (SELECT {item} AS c) z LIMIT 1) AS x " + _JOINED,
    "json": "SELECT (SELECT to_json(c) FROM (SELECT {item} AS c) z LIMIT 1) AS x " + _JOINED,
    "a CTE": (
        "WITH z AS (SELECT {item} AS c) "
        "SELECT (SELECT CAST(c AS text) FROM z LIMIT 1) AS x " + _JOINED
    ),
    "a branch of a UNION": (
        "SELECT (SELECT CAST(c AS text) FROM (SELECT {item} AS c UNION ALL SELECT 2) z LIMIT 1) "
        "AS x " + _JOINED
    ),
    "LATERAL": (
        "SELECT z.x "
        + _JOINED
        + " CROSS JOIN LATERAL (SELECT CAST(c AS text) AS x FROM (SELECT {item} AS c) q) z"
    ),
    "a condition": (
        "SELECT a.id "
        + _JOINED
        + " WHERE EXISTS (SELECT 1 FROM (SELECT {item} AS c) z WHERE CAST(c AS text) LIKE '%real%')"
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("item", _SEVERAL)
@pytest.mark.parametrize("read", _READS)
async def test_a_row_is_not_read_by_the_name_of_an_item_of_several_columns(keyed, read, item):
    with pytest.raises(duckdb.BinderException):
        await _answers(_READS[read].format(item=item, key=keyed))


@pytest.mark.asyncio
@pytest.mark.parametrize("item", ["unnest(ARRAY['own'])", "pg_catalog.unnest(ARRAY['own'])"])
async def test_such_an_item_of_one_column_is_read_by_its_name(keyed, item):
    for read in ("cast", "bare", "a CTE", "LATERAL"):
        for found in await _answers(_READS[read].format(item=item, key=keyed)):
            assert found == [("own",)], read


@pytest.mark.asyncio
@pytest.mark.parametrize("item", _SEVERAL)
async def test_a_row_beside_such_an_item_is_its_served_columns(keyed, item):
    said = (
        f"SELECT CAST(c AS text) AS x FROM (SELECT {item} AS c) z CROSS JOIN s.people c "
        f"JOIN s.acct a ON c.{keyed} = a.held_by"
    )
    for ((found,),) in await _answers(said):
        assert "'id': 1" in found and "real" not in found


@pytest.mark.asyncio
async def test_a_relation_whose_name_may_be_read_otherwise_is_read_by_another(keyed):
    said = "SELECT (SELECT CAST(c AS text) FROM (SELECT unnest(ARRAY['own']) AS c) a) AS x "
    for found in await _answers(said + _JOINED.format(key=keyed)):
        assert found == [("own",)]


@pytest.mark.asyncio
@pytest.mark.parametrize("item", [*_ONE, "pg_catalog.lower('OWN')"])
async def test_an_item_of_one_column_is_read_by_its_name(keyed, item):
    for read in ("cast", "bare", "a CTE", "LATERAL"):
        for found in await _answers(_READS[read].format(item=item, key=keyed)):
            assert found == [("own",)], read
    for found in await _answers(_READS["a condition"].format(item=item, key=keyed)):
        assert found == []


# --- a view's body, and a column published under another name ----------------------------------------


def _title_hidden() -> stage2.GovernanceContext:
    gov = _gov()
    gov.published, gov.published_name = {}, {}
    gov.visible_columns = {1: None, 2: frozenset({"id", "region", "addr"})}
    return gov


def _governed(sql: str, gov: stage2.GovernanceContext) -> str:
    return stage2.apply_governance(sqlglot.parse_one(sql, read="postgres"), gov)


def test_a_row_read_by_no_item_s_name_is_its_served_columns(on_duckdb):  # noqa: F811
    con = on_duckdb.__closure__[0].cell_contents
    con.execute("UPDATE s.emp SET label = 'D-title'")
    gov = _title_hidden()
    gov.join_keys = {(2, 1, "title", "label"), (1, 2, "label", "title")}
    said = (
        "SELECT (SELECT CAST(x AS text) FROM (SELECT unlist(struct_pack(k := 1)) AS d) q) AS a "
        "FROM s.dept x JOIN s.emp e ON x.title = e.label"
    )
    ((found,),) = on_duckdb(_governed(said, gov))
    assert "D-region" in found and "D-title" not in found


@pytest.mark.parametrize("item", _SEVERAL)
def test_a_view_body_reads_no_hidden_column_by_the_name_of_an_item_of_several(on_duckdb, item):  # noqa: F811
    body = f"SELECT (SELECT title FROM (SELECT {item} AS title) q) AS a FROM s.dept x"
    governed = _governed(f'SELECT * FROM ({body}) AS "{VIEW_MARK}v"', _title_hidden())
    with pytest.raises(duckdb.BinderException):
        on_duckdb(governed)


@pytest.mark.parametrize("item", _SEVERAL)
def test_a_view_body_reads_no_field_of_a_hidden_column_by_such_a_name(on_duckdb, item):  # noqa: F811
    gov = _title_hidden()
    gov.visible_columns = {1: None, 2: frozenset({"id", "region"})}
    body = f"SELECT (SELECT addr.city FROM (SELECT {item} AS addr) q) AS a FROM s.dept x"
    said = f'SELECT * FROM ({body}) AS "{VIEW_MARK}v"'
    with pytest.raises((PermissionError, duckdb.BinderException)):
        on_duckdb(_governed(said, gov))


@pytest.mark.parametrize("item", _SEVERAL)
def test_a_hidden_column_is_not_read_past_a_nearer_relation_of_its_table_s_alias(on_duckdb, item):  # noqa: F811
    body = f"SELECT (SELECT x.title FROM (SELECT {item} AS title) x) AS a FROM s.dept x"
    governed = _governed(f'SELECT * FROM ({body}) AS "{VIEW_MARK}v"', _title_hidden())
    with pytest.raises(duckdb.BinderException, match="title"):
        on_duckdb(governed)


#: ``dept.title`` is published as ``region`` and ``emp.label`` under its own name.
_NAMED = {
    "published otherwise": "SELECT (SELECT title FROM (SELECT {item} AS title) q) AS a FROM s.dept x",
    "through a star": (
        "SELECT (SELECT title FROM (SELECT * FROM (SELECT {item} AS title) y) q) AS a FROM s.dept x"
    ),
    "beside it": "SELECT title AS a FROM (SELECT {item} AS title) q JOIN s.dept x ON x.id = 1",
}


@pytest.mark.parametrize("item", ["unnest(ARRAY['own'])", "pg_catalog.unnest(ARRAY['own'])"])
@pytest.mark.parametrize("read", _NAMED)
def test_an_array_s_unnest_is_told_by_its_name(rows, read, item):  # noqa: F811
    said = _NAMED[read].format(item=item)
    assert rows(_governed(said, _gov())) == [("own",)]
    assert rows(_governed(said.replace("SELECT title", "SELECT q.title"), _gov())) == [("own",)]


@pytest.mark.parametrize("item", ["unnest(ARRAY['own'])", *_ONE])
def test_a_column_list_leaves_no_item_its_alias(rows, item):  # noqa: F811
    said = f"SELECT (SELECT title FROM (SELECT {item} AS title) q(y)) AS a FROM s.dept x"
    assert rows(_governed(said, _gov())) == rows(_governed("SELECT title AS a FROM s.dept", _gov()))


@pytest.mark.parametrize("item", ["unnest(ARRAY['own'])", "pg_catalog.unnest(ARRAY['own'])", *_ONE])
def test_a_name_written_as_it_is_read_is_the_nearer_item_s(rows, item):  # noqa: F811
    said = f"SELECT (SELECT label FROM (SELECT {item} AS label) q) AS a FROM s.emp x"
    assert rows(_governed(said, _gov())) == [("own",)]


@pytest.mark.parametrize("item", _ONE)
@pytest.mark.parametrize("read", _NAMED)
def test_an_item_of_one_column_is_told_by_its_name(rows, read, item):  # noqa: F811
    assert rows(_governed(_NAMED[read].format(item=item), _gov())) == [("own",)]


@pytest.mark.parametrize("read", _NAMED)
def test_a_function_not_known_is_told_by_its_name(on_duckdb, read):  # noqa: F811
    con = on_duckdb.__closure__[0].cell_contents
    con.execute("CREATE OR REPLACE MACRO not_known(i) AS 'own'")
    said = _NAMED[read].format(item="not_known(1)")
    assert on_duckdb(_governed(said, _gov())) == [("own",)]


@pytest.mark.parametrize("item", ["unnest(ARRAY[id])", "not_known(id)", "lower(pay)"])
def test_a_write_reads_a_field_by_the_name_of_such_an_item(item):
    said = f"UPDATE s.acct SET id = u.k FROM (SELECT {item} AS u FROM s.people) AS q"
    tree = sqlglot.parse_one(said, read="postgres")
    bind_written_columns(tree, lambda _table: None)
    assert "id = u.k" in tree.sql("postgres")


# --- a MERGE, whose target is read as it is stored --------------------------------------------------

_MERGE = "MERGE INTO bank.customer c USING (SELECT 1 AS id) s ON c.id = s.id WHEN MATCHED "
_MERGES = {
    "sets": _MERGE + "THEN UPDATE SET name = (SELECT ssn FROM (SELECT {item} AS ssn) z)",
    "chooses": _MERGE
    + "AND EXISTS (SELECT 1 FROM (SELECT {item} AS ssn) z WHERE ssn = 'real-ssn') "
    "THEN UPDATE SET name = 'q'",
}


def _merging(served: bool) -> stage2.GovernanceContext:
    gov = _writer(writes=True)
    gov.rls_rules = {}
    if served:
        gov.visible_columns = {1: None, 2: None}
        mask = MaskingRule(mask_type=MaskType.constant, value="***")
        gov.masking_rules = {(1, "ssn"): (mask, "varchar")}
    for grant in gov.write_grants[1].values():
        grant["columns"] = ["id", "name", "ssn", "email"]
    return gov


@pytest.mark.parametrize("served", [False, True], ids=["hidden", "masked"])
@pytest.mark.parametrize("item", _SEVERAL)
@pytest.mark.parametrize("does", _MERGES)
def test_a_merge_reads_no_column_of_its_target_by_such_a_name(does, item, served):
    with pytest.raises((PermissionError, duckdb.BinderException)):
        _written(_MERGES[does].format(item=item), _merging(served))


@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
@pytest.mark.parametrize("item", _SEVERAL)
@pytest.mark.parametrize(
    "read", ["CAST(c AS text) FROM (SELECT {i} AS c) z", "c.ssn FROM (SELECT {i} AS ssn) c"]
)
def test_nor_its_row_or_a_nearer_relation_s_name(dialect, item, read):
    gov = _merging(True)
    gov.dialects = {**gov.dialects, 1: dialect}
    value = "(SELECT " + read.format(i=item) + ")"
    with pytest.raises((PermissionError, duckdb.BinderException)):
        _written(_MERGE + f"THEN UPDATE SET name = {value}", gov)


_WRITES = {
    "a MERGE's source": "MERGE INTO bank.customer c USING (SELECT 1 AS id, {item} AS v) s "
    "ON c.id = s.id WHEN MATCHED THEN UPDATE SET name = {of}v "
    "WHEN NOT MATCHED THEN INSERT (id, name) VALUES (s.id, s.v)",
    "beside a bare name of its target": "MERGE INTO bank.customer c USING (SELECT 1 AS id, "
    "{item} AS v) s ON c.id = s.id WHEN MATCHED AND email = 'a@x' THEN UPDATE SET name = {of}v",
    "a query of a MERGE": _MERGE
    + "THEN UPDATE SET name = (SELECT {of}v FROM (SELECT {item} AS v) s)",
    "an UPDATE": "UPDATE bank.customer c SET name = {of}v FROM (SELECT 1 AS id, {item} AS v) s "
    "WHERE c.id = s.id",
}


@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
@pytest.mark.parametrize("item", ["unnest(ARRAY['own'])", "not_known('own')", "lower('OWN')"])
@pytest.mark.parametrize("of", ["s.", ""])
@pytest.mark.parametrize("write", _WRITES)
def test_a_write_reads_such_an_item_of_one_column(dialect, item, of, write):
    said = _WRITES[write].replace("(SELECT {item} AS v) s)", "(SELECT {item} AS v) q)")
    of = "q." if of and "(SELECT {of}v" in said else of
    gov = _merging(False)
    gov.dialects = {**gov.dialects, 1: dialect}
    assert _written(said.format(item=item, of=of), gov) == [("own",)]


_FROM_ACCT = (
    "MERGE INTO bank.customer c USING {source} ON c.id = s.id WHEN MATCHED THEN UPDATE SET name = "
)
_READING_A_TABLE = {
    "the alias it has inside": _FROM_ACCT.format(
        source="(SELECT s.id, {item} AS v FROM bank.acct s) s"
    )
    + "s.v",
    "another inside": _FROM_ACCT.format(source="(SELECT a.id, {item} AS v FROM bank.acct a) s")
    + "s.v",
    "unqualified": _FROM_ACCT.format(source="(SELECT s.id, {item} AS v FROM bank.acct s) s") + "v",
    "named by a list": _FROM_ACCT.format(source="(SELECT 1, {item} AS v) s(id, w)") + "s.w",
    "an UPDATE": "UPDATE bank.customer c SET name = s.v FROM "
    "(SELECT s.id, {item} AS v FROM bank.acct s) s WHERE c.id = s.id",
    "returned": "UPDATE bank.customer c SET email = 'e' FROM "
    "(SELECT a.id, {item} AS v FROM bank.acct a) q WHERE c.id = q.id RETURNING q.v",
    "returned unqualified": "UPDATE bank.customer c SET email = 'e' FROM "
    "(SELECT a.id, {item} AS v FROM bank.acct a) q WHERE c.id = q.id RETURNING v",
    "returned of a query": "UPDATE bank.customer c SET email = 'e' FROM (SELECT 1 AS id, {item} "
    "AS v) q WHERE c.id = q.id RETURNING (SELECT v FROM (SELECT {item} AS v) z)",
}


@pytest.mark.parametrize("dialect", ["duckdb", "postgres"])
@pytest.mark.parametrize("item", ["unnest(ARRAY['own'])", "not_known('own')", "lower('OWN')"])
@pytest.mark.parametrize("write", _READING_A_TABLE)
def test_a_write_reads_such_an_item_beside_a_table_s_columns(dialect, item, write):
    gov = _merging(False)
    gov.dialects = {**gov.dialects, 1: dialect, 2: dialect}
    assert _written(_READING_A_TABLE[write].format(item=item), gov) == [("own",)]


_NAMES = "SELECT name FROM bank.customer"


def _written(said: str, gov: stage2.GovernanceContext) -> list[tuple]:
    """The names ``bank.customer`` holds once DuckDB has run the write ``said``, governed; what it
    returns, where it has a RETURNING."""
    con = duckdb.connect()
    con.execute("CREATE SCHEMA bank")
    con.execute("CREATE TABLE bank.customer(id INT PRIMARY KEY, name TEXT, ssn TEXT, email TEXT)")
    con.execute("INSERT INTO bank.customer VALUES (1, 'ann', 'real-ssn', 'a@x')")
    con.execute("CREATE TABLE bank.acct(id INT PRIMARY KEY, cust_ssn TEXT, bal INT)")
    con.execute("INSERT INTO bank.acct VALUES (1, 'real-ssn', 5)")
    con.execute("CREATE MACRO not_known(x) AS x")
    tree = sqlglot.parse_one(said, read="postgres")
    bind_written_columns(tree, model_columns(gov))
    answer = con.execute(
        sqlglot.transpile(stage2.apply_governance(tree, gov), read="postgres", write="duckdb")[0]
    ).fetchall()
    return answer if " RETURNING " in said else con.execute(_NAMES).fetchall()


@pytest.mark.parametrize("served", [False, True], ids=["hidden", "masked"])
@pytest.mark.parametrize("item", ["lower('OWN')", "coalesce(NULL, 'own')"])
def test_a_merge_reads_an_item_of_one_column(item, served):
    for does, name in (("chooses", "ann"), ("sets", "own")):
        assert _written(_MERGES[does].format(item=item), _merging(served)) == [(name,)]
