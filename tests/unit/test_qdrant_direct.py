# Copyright (c) 2026 Kenneth Stott
# Canary: 3825e728-b69d-48f5-afeb-b1545069a1be
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A single-source statement on a Qdrant source, run in Qdrant (REQ-2000): what is expressible
there and what is the engine's, each read and write lowered to Qdrant's API, and SQL's answer
kept. Reads and writes run against qdrant-client's in-process Qdrant, so a filter's meaning is
Qdrant's own."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
import sqlglot
from qdrant_client import QdrantClient, models

from provisa.core.statement_warnings import collecting
from provisa.federation.mail_write import WriteRefused
from provisa.qdrant.direct import NotExpressible, QdrantDriver, _columns, analyse, condition
from provisa.qdrant.fetch import QdrantConnection
from provisa.transpiler.bind_style import TREE
from tests.bound_statements import authored, bound, handed


def _qdrant(sql: str, values: list):
    """``sql`` written for the Qdrant driver's tree binding, as the DIRECT terminal writes it."""
    return bound(sql, values, style=TREE, dialect="qdrant")


def _tree(sql: str):
    """The governed statement as the route check reads it: a tree (REQ-913)."""
    return sqlglot.parse_one(sql, read="postgres")


def _unbound(sql: str):
    """``sql`` with no values, written for the Qdrant driver as the DIRECT terminal writes it."""
    return _qdrant(sql, [])


_TABLE = {
    "id": 9,
    "source_id": "vec",
    "schema_name": "default",
    "table_name": "docs",
    "query_template": None,
    "columns": [
        {
            "column_name": "id",
            "data_type": "bigint",
            "embedding": False,
            "path": "@id",
            "native_filter_type": None,
        },
        {
            "column_name": "title",
            "data_type": "text",
            "embedding": False,
            "path": None,
            "native_filter_type": None,
        },
        {
            "column_name": "lang",
            "data_type": "text",
            "embedding": False,
            "path": None,
            "native_filter_type": None,
        },
        {
            "column_name": "pages",
            "data_type": "integer",
            "embedding": False,
            "path": "meta.pages",
            "native_filter_type": None,
        },
        {
            "column_name": "score",
            "data_type": "double",
            "embedding": False,
            "path": None,
            "native_filter_type": None,
        },
        {
            "column_name": "body_vec",
            "data_type": "json",
            "path": "@vector.text",
            "native_filter_type": None,
            "embedding": True,
            "embedding_model": "stub",
        },
    ],
}

_COSINE = lambda using: "Cosine"  # noqa: E731


def _plan(sql: str, distance=_COSINE):
    return analyse(sqlglot.parse_one(sql, read="postgres"), _TABLE, distance)


_SIM = "cosine_similarity(\"body_vec\", '[1,0]', 'stub', 2)"


@pytest.mark.parametrize(
    ("sql", "kind"),
    [
        ('SELECT "id", "title" FROM "default"."docs" WHERE "lang" = \'en\' LIMIT 5', "scroll"),
        ('SELECT "id" FROM "default"."docs"', "scroll"),
        ('SELECT "title" FROM "default"."docs" WHERE "id" IN (1, 2)', "retrieve"),
        ('SELECT "title" FROM "default"."docs" WHERE "id" = $1', "retrieve"),
        (f'SELECT "id", {_SIM} AS s FROM "default"."docs" ORDER BY {_SIM} DESC LIMIT 3', "query"),
        (
            f'SELECT "id" FROM "default"."docs" WHERE "pages" >= 2 AND NOT "lang" IS NULL '
            f"ORDER BY {_SIM} DESC LIMIT 3",
            "query",
        ),
    ],
)
def test_a_statement_qdrant_states_exactly_is_one_api_call(sql, kind):
    assert _plan(sql).kind == kind


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ('SELECT "lang", COUNT(*) FROM "default"."docs" GROUP BY "lang"', "GROUP BY"),
        ('SELECT COUNT(*) FROM "default"."docs"', "aggregates"),
        ('SELECT DISTINCT "lang" FROM "default"."docs"', "DISTINCT"),
        ('SELECT "id" FROM "default"."docs" d JOIN "s"."t" t ON t."id" = d."id"', "joins"),
        ('SELECT "id" FROM "default"."docs" LIMIT 5 OFFSET 5', "OFFSET"),
        ('SELECT "id" FROM "default"."docs" ORDER BY "title"', "most similar first"),
        ('SELECT "id" FROM "default"."docs" WHERE "title" LIKE \'a%\'', "no Qdrant filter form"),
        ('SELECT "id" FROM "default"."docs" WHERE "pages" = "id"', "not a value"),
        ('SELECT \'***\' AS "title" FROM "default"."docs"', "computed"),
        (
            'SELECT CASE WHEN TRUE THEN NULL ELSE "title" END AS "title" FROM "default"."docs"',
            "computed",
        ),
        (f'SELECT "id" FROM "default"."docs" ORDER BY {_SIM} DESC', "LIMIT"),
        ('SELECT "id" FROM "default"."docs" WHERE "lang" = NULL', "NULL"),
        ('SELECT "id" FROM "default"."docs" WHERE "title" > \'a\'', "no Qdrant range"),
    ],
)
def test_what_qdrant_does_not_state_exactly_is_named(sql, reason):
    with pytest.raises(NotExpressible, match=reason):
        _plan(sql)


def test_a_similarity_over_a_vector_not_scored_by_cosine_is_the_engines():
    with pytest.raises(NotExpressible, match="scored by Dot, not cosine"):
        _plan(
            f'SELECT "id" FROM "default"."docs" ORDER BY {_SIM} DESC LIMIT 3',
            distance=lambda using: "Dot",
        )


def test_a_search_table_is_never_run_directly():
    with pytest.raises(NotExpressible, match="search table"):
        analyse(
            sqlglot.parse_one('SELECT "id" FROM "default"."docs"', read="postgres"),
            {**_TABLE, "query_template": "{}"},
            _COSINE,
        )


def _where(sql: str):
    tree = sqlglot.parse_one(f'SELECT "id" FROM "default"."docs" WHERE {sql}', read="postgres")
    return condition(tree.args["where"].this, _columns(_TABLE))


def test_a_value_unequal_is_one_the_point_holds():
    """SQL's ``<>`` is false for a row with no value: so is Qdrant's filter, by excluding it."""
    assert _where("\"lang\" <> 'en'") == {
        "must_not": [{"key": "lang", "match": {"value": "en"}}, {"is_empty": {"key": "lang"}}]
    }


def test_ranges_ids_and_nulls_have_their_qdrant_forms():
    assert _where('"pages" > 3') == {"key": "meta.pages", "range": {"gt": 3}}
    assert _where('3 < "pages"') == {"key": "meta.pages", "range": {"gt": 3}}
    assert _where('"id" = 4') == {"has_id": [4]}
    assert _where('"lang" IS NULL') == {"must": [{"is_empty": {"key": "lang"}}]}
    assert _where("\"lang\" IN ('en', 'de')") == {"key": "lang", "match": {"any": ["en", "de"]}}
    assert _where("TRUE") is None


# -- reads and writes against Qdrant ------------------------------------------------------------


@pytest.fixture
def qdrant(monkeypatch):
    """An in-process Qdrant holding ``docs`` (a cosine vector ``text``), the driver over it, and
    the collection's registered table."""
    from provisa.api import app as app_mod

    client = QdrantClient(":memory:")
    client.create_collection(
        "docs",
        vectors_config={"text": models.VectorParams(size=2, distance=models.Distance.COSINE)},
    )
    client.upsert(
        "docs",
        points=[
            models.PointStruct(
                id=1,
                vector={"text": [1, 0]},
                payload={"title": "a", "lang": "en", "meta": {"pages": 2}},
            ),
            models.PointStruct(
                id=2,
                vector={"text": [0.9, 0.1]},
                payload={"title": "b", "lang": "de", "meta": {"pages": 5}},
            ),
            models.PointStruct(
                id=3, vector={"text": [0, 1]}, payload={"title": "c", "meta": {"pages": 9}}
            ),
        ],
    )
    monkeypatch.setattr(QdrantConnection, "client", lambda self: client)
    monkeypatch.setattr(app_mod.state, "tables", [_TABLE], raising=False)
    driver = QdrantDriver()
    driver.bind_source("vec")
    driver._conn = QdrantConnection(url="http://q", api_key=None)
    return driver, client


async def test_a_value_unequal_skips_points_that_hold_none(qdrant):
    driver, _ = qdrant
    result = await driver.execute(
        _unbound('SELECT "id" FROM "default"."docs" WHERE "lang" <> \'en\'')
    )
    assert result.rows == [(2,)]  # point 3 holds no lang: SQL's <> is not true for it


async def test_a_filtered_similarity_search_reads_the_nearest_matching_points(qdrant):
    driver, _ = qdrant
    with collecting() as said:
        result = await driver.execute(
            _unbound(
                f'SELECT "id", "pages", {_SIM} AS s FROM "default"."docs" WHERE "pages" >= 3 '
                f"ORDER BY {_SIM} DESC LIMIT 1"
            ),
        )
    assert [r[:2] for r in result.rows] == [(2, 5)]  # point 1 is nearer but has 2 pages
    assert result.rows[0][2] == pytest.approx(0.9938, abs=1e-3)
    assert [w.code for w in said] == ["statement.approximate_index"]


async def test_a_key_read_is_one_retrieve(qdrant):
    driver, _ = qdrant
    result = await driver.execute(
        _qdrant('SELECT "title" FROM "default"."docs" WHERE "id" = $1', [3])
    )
    assert result.rows == [("c",)]


async def test_an_insert_writes_new_points_and_refuses_an_id_held(qdrant):
    driver, client = qdrant
    model = type("M", (), {"id": "stub", "dimensions": 2})()
    with patch("provisa.qdrant.table.registered_model", AsyncMock(return_value=model)):
        done = await driver.execute(
            _qdrant(
                'INSERT INTO "default"."docs" ("id", "title", "body_vec") VALUES ($1, $2, $3)',
                [7, "g", "[0.5, 0.5]"],
            )
        )
        assert done.rowcount == 1
        assert client.retrieve("docs", ids=[7], with_vectors=True)[0].vector == {
            "text": pytest.approx([0.7071, 0.7071], abs=1e-3)
        }
        with pytest.raises(WriteRefused, match=r"already holds point\(s\) \[1\]"):
            await driver.execute(
                _unbound('INSERT INTO "default"."docs" ("id", "title") VALUES (1, \'x\')')
            )


async def test_an_insert_that_gives_an_id_twice_is_refused(qdrant):
    """REQ-586: a bulk load writes many rows to a statement, and Qdrant would keep one point of
    the two, the other lost in silence."""
    driver, client = qdrant
    with pytest.raises(WriteRefused, match=r"gives point\(s\) \[7\] more than once"):
        await driver.execute(
            _unbound('INSERT INTO "default"."docs" ("id", "title") VALUES (7, \'x\'), (7, \'y\')')
        )
    assert client.retrieve("docs", ids=[7]) == []


async def test_a_text_written_to_a_vector_is_embedded_by_the_columns_model(qdrant):
    driver, client = qdrant
    model = type("M", (), {"id": "stub", "dimensions": 2})()
    with (
        patch("provisa.qdrant.table.registered_model", AsyncMock(return_value=model)),
        patch(
            "provisa.vector.query.vectorize_text", AsyncMock(return_value=[0.0, 1.0])
        ) as embedded,
    ):
        await driver.execute(
            _unbound(
                'INSERT INTO "default"."docs" ("id", "body_vec") VALUES (8, \'refund policy\')'
            )
        )
    embedded.assert_awaited_once()
    assert client.retrieve("docs", ids=[8], with_vectors=True)[0].vector == {
        "text": pytest.approx([0.0, 1.0])
    }


async def test_an_upsert_replaces_the_columns_it_sets_and_keeps_the_rest(qdrant):
    driver, client = qdrant
    await driver.execute(
        _unbound(
            'INSERT INTO "default"."docs" ("id", "title") VALUES (1, \'renamed\'), (9, \'new\') '
            'ON CONFLICT ("id") DO UPDATE SET "title" = EXCLUDED."title"'
        ),
    )
    kept = client.retrieve("docs", ids=[1])[0].payload
    assert kept == {"title": "renamed", "lang": "en", "meta": {"pages": 2}}
    assert client.retrieve("docs", ids=[9])[0].payload == {"title": "new"}


@pytest.mark.parametrize(
    ("clause", "reason"),
    [
        ('ON CONFLICT ("id") DO NOTHING', "DO UPDATE SET only"),
        ('ON CONFLICT ("title") DO UPDATE SET "title" = EXCLUDED."title"', "DO UPDATE SET only"),
        ('ON CONFLICT ("id") DO UPDATE SET "title" = \'x\'', "EXCLUDED"),
    ],
)
async def test_another_conflict_clause_is_refused_by_name(qdrant, clause, reason):
    driver, _ = qdrant
    with pytest.raises(WriteRefused, match=reason):
        await driver.execute(
            _unbound(f'INSERT INTO "default"."docs" ("id", "title") VALUES (1, \'x\') {clause}')
        )


async def test_an_update_and_a_delete_act_on_the_points_their_filter_selects(qdrant):
    driver, client = qdrant
    updated = await driver.execute(
        _unbound('UPDATE "default"."docs" SET "lang" = \'fr\' WHERE "pages" >= 5')
    )
    assert updated.rowcount == 2
    assert {p.id: p.payload.get("lang") for p in client.scroll("docs")[0]} == {
        1: "en",
        2: "fr",
        3: "fr",
    }
    deleted = await driver.execute(
        _qdrant('DELETE FROM "default"."docs" WHERE "lang" = $1', ["fr"])
    )
    assert deleted.rowcount == 2
    assert [p.id for p in client.scroll("docs")[0]] == [1]


async def test_a_write_whose_condition_has_no_filter_form_is_refused(qdrant):
    driver, _ = qdrant
    with pytest.raises(WriteRefused, match="does not translate"):
        await driver.execute(_unbound('DELETE FROM "default"."docs" WHERE "title" LIKE \'a%\''))


async def test_the_route_check_names_why_a_read_is_the_engines(qdrant):
    driver, _ = qdrant
    assert await driver.reason(_tree('SELECT "id" FROM "default"."docs" LIMIT 2'), _TABLE) is None
    said = await driver.reason(_tree('SELECT COUNT(*) FROM "default"."docs"'), _TABLE)
    assert said == "the statement aggregates"


def test_a_qdrant_read_is_planned_by_its_proxy_and_qdrant_runs_its_similarity():
    import inspect

    from provisa.pgwire import _pipeline
    from provisa.transpiler.dialect_capabilities import CAPABILITIES, SIMILARITY

    assert "proxy.plan(" in inspect.getsource(_pipeline._proxy_plan)
    assert SIMILARITY in CAPABILITIES["qdrant"]


# --- a statement the engine answers: the collection's part, read live (REQ-2000) ---


def _part(sql: str) -> str:
    import sqlglot

    from provisa.federation.live_only import cut

    return cut(sqlglot.parse_one(sql, read="postgres"), _TABLE).tree.sql(dialect="postgres")


_COLUMNS = '"id", "title", "lang", "pages", "score", "body_vec"'


def test_a_join_reads_the_rows_its_conditions_on_the_collection_alone_select():
    sql = (
        'SELECT d."title", o."n" FROM "default"."docs" AS d JOIN "pg"."orders" AS o '
        'ON o."doc_id" = d."id" AND d."pages" >= 2 WHERE d."lang" = \'en\' AND o."n" > 1'
    )
    assert _part(sql) == (f'SELECT {_COLUMNS} FROM "docs" WHERE "lang" = \'en\' AND "pages" >= 2')


def test_a_masked_read_of_the_collection_alone_keeps_its_conditions():
    sql = (
        'SELECT CASE WHEN FALSE THEN "title" ELSE NULL END AS "title" FROM "default"."docs" '
        'WHERE "lang" = \'en\' AND "id" IN (1, 2)'
    )
    assert _part(sql) == f'SELECT {_COLUMNS} FROM "docs" WHERE "lang" = \'en\' AND "id" IN (1, 2)'


def test_a_top_k_read_alone_in_its_select_is_the_parts_top_k():
    sql = (
        f'SELECT x."id", o."n" FROM (SELECT d."id", {_SIM} AS s FROM "default"."docs" AS d '
        f'WHERE d."pages" >= 3 ORDER BY {_SIM} DESC LIMIT 1) AS x JOIN "pg"."orders" AS o '
        'ON o."doc_id" = x."id"'
    )
    assert _part(sql) == (
        f'SELECT {_COLUMNS} FROM "docs" WHERE "pages" >= 3 '
        f"ORDER BY {_SIM.replace('cosine_similarity', 'COSINE_SIMILARITY')} DESC LIMIT 1"
    )


def test_a_join_ordering_by_similarity_has_no_top_k_of_the_collection():
    sql = (
        f'SELECT d."id" FROM "default"."docs" AS d JOIN "pg"."orders" AS o ON o."doc_id" = d."id" '
        f"ORDER BY {_SIM} DESC LIMIT 1"
    )
    from provisa.federation.live_only import LiveReadRefused

    with pytest.raises(LiveReadRefused, match="no condition, key or top-k"):
        _part(sql)


@pytest.mark.parametrize(
    "sql",
    [
        'SELECT d."id", o."n" FROM "default"."docs" AS d JOIN "pg"."orders" AS o '
        'ON o."doc_id" = d."id"',
        # A condition over a parameter is the engine's: it binds it.
        'SELECT d."id" FROM "default"."docs" AS d JOIN "pg"."orders" AS o ON o."doc_id" = d."id" '
        'WHERE d."lang" = $1',
        # The padded side of an outer join: a WHERE condition on it is the engine's.
        'SELECT o."n" FROM "pg"."orders" AS o LEFT JOIN "default"."docs" AS d '
        'ON o."doc_id" = d."id" WHERE d."lang" = \'en\'',
    ],
)
def test_a_part_that_would_read_the_whole_collection_is_refused_by_name(sql):
    from provisa.federation.live_only import LiveReadRefused

    with pytest.raises(LiveReadRefused, match="'docs' is read live from its source: .* whole"):
        _part(sql)


def test_the_padded_side_of_an_outer_join_reads_its_join_conditions():
    sql = (
        'SELECT o."n" FROM "pg"."orders" AS o LEFT JOIN "default"."docs" AS d '
        'ON o."doc_id" = d."id" AND d."lang" = \'en\''
    )
    assert _part(sql) == f'SELECT {_COLUMNS} FROM "docs" WHERE "lang" = \'en\''


# --- the same parts through the governed relation stage 2 puts in the collection's place (REQ-039) ---

_SERVED = ("id", "title", "lang", "pages", "score", "body_vec")
_SCORED = '"d"."score" > 0'
_ENGLISH = '"d"."lang" = \'en\''


def _governed(alias: str = "d", rule: str = "", **values: str) -> str:
    """The governed relation of ``docs`` under ``alias``: each served column under its name, or
    the value ``values`` gives it (a mask, or a published name's column), the row rule applied."""
    projections = ", ".join(
        f'{values.get(c, f'"{alias}"."{c}"')} AS "{c}"' for c in _SERVED if values.get(c) != ""
    )
    where = f" WHERE {rule}" if rule else ""
    return f'(SELECT {projections} FROM "default"."docs" AS "{alias}"{where}) AS "{alias}"'


def test_a_governed_read_keeps_the_statements_condition_and_key():
    sql = f'SELECT d."title" FROM {_governed()} WHERE d."lang" = \'en\' AND d."id" IN (1, 2)'
    assert _part(sql) == f'SELECT {_COLUMNS} FROM "docs" WHERE "lang" = \'en\' AND "id" IN (1, 2)'


def test_a_governed_top_k_read_alone_in_its_select_is_the_parts_top_k():
    sql = (
        f'SELECT x."id", o."n" FROM (SELECT d."id", {_SIM} AS s FROM {_governed()} '
        f'WHERE d."pages" >= 3 ORDER BY {_SIM} DESC LIMIT 1) AS x JOIN "pg"."orders" AS o '
        'ON o."doc_id" = x."id"'
    )
    assert _part(sql) == (
        f'SELECT {_COLUMNS} FROM "docs" WHERE "pages" >= 3 '
        f"ORDER BY {_SIM.replace('cosine_similarity', 'COSINE_SIMILARITY')} DESC LIMIT 1"
    )


def test_a_governed_top_k_with_no_condition_is_the_parts_top_k():
    sql = f'SELECT "id" FROM {_governed()} ORDER BY {_SIM} DESC LIMIT 3'
    assert _part(sql) == (
        f'SELECT {_COLUMNS} FROM "docs" '
        f"ORDER BY {_SIM.replace('cosine_similarity', 'COSINE_SIMILARITY')} DESC LIMIT 3"
    )


def test_a_governed_join_keeps_its_on_and_where_conditions_and_the_row_rule():
    sql = (
        f'SELECT d."title", o."n" FROM {_governed(rule=_SCORED)} '
        'JOIN "pg"."orders" AS o ON o."doc_id" = d."id" AND d."pages" >= 2 '
        'WHERE d."lang" = \'en\' AND o."n" > 1'
    )
    assert _part(sql) == (
        f'SELECT {_COLUMNS} FROM "docs" WHERE "lang" = \'en\' AND "pages" >= 2 AND "score" > 0'
    )


def test_a_governed_row_rule_alone_bounds_the_part():
    sql = f'SELECT d."id" FROM {_governed(rule=_ENGLISH)}'
    assert _part(sql) == f'SELECT {_COLUMNS} FROM "docs" WHERE "lang" = \'en\''


def test_a_condition_on_a_published_name_reads_the_column_it_serves():
    sql = f'SELECT d."id" FROM {_governed(title='"d"."lang"')} WHERE d."title" = \'en\''
    assert _part(sql) == f'SELECT {_COLUMNS} FROM "docs" WHERE "lang" = \'en\''


@pytest.mark.parametrize(
    "sql",
    [
        f'SELECT d."id", o."n" FROM {_governed()} JOIN "pg"."orders" AS o ON o."doc_id" = d."id"',
        f'SELECT d."id" FROM {_governed()}',
        f'SELECT d."id" FROM {_governed()} WHERE d."lang" = $1',
        f'SELECT o."n" FROM "pg"."orders" AS o LEFT JOIN {_governed()} '
        'ON o."doc_id" = d."id" WHERE d."lang" = \'en\'',
        # A condition on a masked value is not a condition on the column's.
        f'SELECT d."id" FROM {_governed(lang="CASE WHEN FALSE THEN 1 ELSE NULL END")} '
        "WHERE d.\"lang\" = 'en'",
        # Nor is an ordering by a masked vector a top-k of the collection.
        f'SELECT d."id" FROM {_governed(body_vec="NULL")} ORDER BY {_SIM} DESC LIMIT 3',
    ],
)
def test_a_governed_part_that_would_read_the_whole_collection_is_refused_by_name(sql):
    from provisa.federation.live_only import LiveReadRefused

    with pytest.raises(LiveReadRefused, match="'docs' is read live from its source: .* whole"):
        _part(sql)


def test_the_padded_side_of_a_governed_outer_join_reads_its_join_conditions():
    sql = (
        f'SELECT o."n" FROM "pg"."orders" AS o LEFT JOIN {_governed()} '
        'ON o."doc_id" = d."id" AND d."lang" = \'en\''
    )
    assert _part(sql) == f'SELECT {_COLUMNS} FROM "docs" WHERE "lang" = \'en\''


def _state(driver):
    from types import SimpleNamespace

    return SimpleNamespace(
        source_pools=handed(SimpleNamespace(get=lambda source_id: driver)),
        federation_engine=SimpleNamespace(dialect="duckdb"),
    )


async def test_a_part_is_read_live_as_rows_for_the_engine(qdrant):
    from provisa.federation.live_only import cut, read

    driver, _ = qdrant
    with collecting() as said:
        answer = await read(
            _state(driver),
            cut(
                sqlglot.parse_one(
                    f'SELECT d."id" FROM (SELECT d."id" FROM "default"."docs" AS d '
                    f'WHERE d."pages" >= 3 ORDER BY {_SIM} DESC LIMIT 1) AS d',
                    read="postgres",
                ),
                _TABLE,
            ),
        )
    assert [(r["id"], r["title"], r["pages"]) for r in answer.rows] == [(2, "b", 5)]
    assert [n for n, _t in answer.columns] == [
        "id",
        "title",
        "lang",
        "pages",
        "score",
        "body_vec",
    ]
    assert [w.code for w in said] == ["statement.approximate_index"]


async def test_a_part_qdrant_cannot_state_is_refused_naming_the_table(qdrant):
    from provisa.federation.live_only import LiveReadRefused, cut, read

    driver, _ = qdrant
    part = cut(
        sqlglot.parse_one(
            'SELECT d."id" FROM "default"."docs" AS d JOIN "pg"."orders" AS o '
            'ON o."doc_id" = d."id" WHERE d."title" LIKE \'a%\'',
            read="postgres",
        ),
        _TABLE,
    )
    with pytest.raises(LiveReadRefused, match="'docs' is read live .*no Qdrant filter form"):
        await read(_state(driver), part)


def test_the_engine_route_reads_live_only_tables_live():
    import inspect

    from provisa.pgwire import _pipeline

    assert "_read_live_parts(" in inspect.getsource(_pipeline._optimize_and_route)


async def test_an_insert_in_its_physical_form_reads_the_aliased_targets_columns(qdrant):
    # the physical rewrite aliases the target; sqlglot then keeps the column list on the alias
    driver, client = qdrant
    done = await driver.execute(
        _qdrant('INSERT INTO "default"."docs" AS "docs" ("id", "title") VALUES ($1, $2)', [8, "h"])
    )
    assert done.rowcount == 1
    assert client.retrieve("docs", ids=[8])[0].payload == {"title": "h"}
    with pytest.raises(WriteRefused, match="names its columns"):
        await driver.execute(_unbound('INSERT INTO "default"."docs" VALUES (9, \'i\')'))


async def test_a_search_table_is_the_engines_without_asking_qdrant(qdrant):
    # a search table's name is no collection: asking Qdrant for its vectors answers 404
    driver, client = qdrant
    search = {**_TABLE, "table_name": "docs_search", "query_template": "{}"}
    asked: list[str] = []
    real = driver.distance_of
    driver.distance_of = lambda collection: asked.append(collection) or real(collection)
    said = await driver.reason(_tree('SELECT "id" FROM "default"."docs_search"'), search)
    assert said == "a search table is read under its arguments"
    assert asked == []


# --- a governed read alone on the collection is still Qdrant's (REQ-039, REQ-2000) ---


def test_a_governed_read_of_the_collection_is_one_qdrant_scroll_its_row_rule_the_filter():
    plan = _plan(f'SELECT d."id", d."title" FROM {_governed(rule=_ENGLISH)} WHERE d."pages" >= 2')
    assert plan.kind == "scroll"
    assert [o.name for o in plan.outputs] == ["id", "title"]
    assert plan.filter == {
        "must": [
            {"key": "lang", "match": {"value": "en"}},
            {"key": "meta.pages", "range": {"gte": 2}},
        ]
    }


def test_a_governed_similarity_search_is_one_qdrant_query_its_row_rule_the_filter():
    plan = _plan(
        f'SELECT "id", {_SIM} AS s FROM {_governed(rule=_ENGLISH)} ORDER BY {_SIM} DESC LIMIT 3'
    )
    assert plan.kind == "query"
    assert plan.limit == 3
    assert plan.filter == {"key": "lang", "match": {"value": "en"}}


def test_a_governed_read_of_every_served_column_reads_them_in_qdrant():
    plan = _plan(f"SELECT * FROM {_governed(rule=_ENGLISH)}")
    assert plan.kind == "scroll"
    assert [o.name for o in plan.outputs] == list(_SERVED)


_MASK = "'***'"


def test_a_governed_read_of_a_masked_column_is_still_the_engines():
    with pytest.raises(NotExpressible, match="computed"):
        _plan(f'SELECT d."title" FROM {_governed(rule=_ENGLISH, title=_MASK)}')


def test_a_governed_read_naming_a_hidden_column_is_still_the_engines():
    with pytest.raises(NotExpressible, match="subquery"):
        _plan(f'SELECT d."score" FROM {_governed(score="")}')


async def test_a_governed_read_runs_in_qdrant_and_returns_the_rows_its_row_rule_admits(qdrant):
    driver, _ = qdrant
    sql = f'SELECT d."id", d."title" FROM {_governed(rule=_ENGLISH)} WHERE d."pages" >= 1'
    assert await driver.reason(_tree(sql), _TABLE) is None
    result = await driver.execute(_unbound(sql))
    assert result.column_names == ["id", "title"]
    assert result.rows == [(1, "a")]


async def test_execute_reads_the_statements_tree_and_parses_nothing(qdrant, monkeypatch):
    # REQ-913 (connector-read-tree, option 1): the Qdrant driver takes the TREE bind style and
    # reads statement.tree; its text is for the trace alone.
    import sqlglot.parser

    driver, client = qdrant
    read = _qdrant('SELECT "title" FROM "default"."docs" WHERE "id" = $1', [3])
    written = _qdrant('UPDATE "default"."docs" SET "lang" = $1 WHERE "id" = $2', ["fr", 3])

    def refused(*_args, **_kwargs):
        raise AssertionError("the Qdrant driver parsed its statement")

    monkeypatch.setattr(sqlglot, "parse_one", refused)
    monkeypatch.setattr(sqlglot, "parse", refused)
    monkeypatch.setattr(sqlglot.parser.Parser, "parse", refused)
    assert (await driver.execute(read)).rows == [("c",)]
    assert (await driver.execute(written)).rowcount == 1
    assert client.retrieve("docs", ids=[3])[0].payload["lang"] == "fr"


async def test_a_statement_with_no_tree_is_refused_by_the_qdrant_driver(qdrant):
    driver, _ = qdrant
    with pytest.raises(TypeError, match="no binding was sent to a tree driver"):
        await driver.execute(authored('SELECT "id" FROM "default"."docs"'))


async def test_a_live_read_leaves_its_parts_tree_unchanged(qdrant):
    from provisa.federation.live_only import cut, read

    driver, _ = qdrant
    part = cut(
        sqlglot.parse_one(
            'SELECT d."id" FROM (SELECT d."id" FROM "default"."docs" AS d '
            'WHERE d."pages" >= 3) AS d',
            read="postgres",
        ),
        _TABLE,
    )
    before = part.tree.copy()
    answer = await read(_state(driver), part)
    assert sorted(r["id"] for r in answer.rows) == [2, 3]
    assert part.tree == before


async def test_a_live_part_is_judged_and_read_from_its_tree_parsing_nothing(qdrant, monkeypatch):
    """REQ-913: a live part's route check and its read take the part's tree; neither parses."""
    import sqlglot.parser

    from provisa.federation.live_only import cut, read

    driver, _ = qdrant
    part = cut(
        sqlglot.parse_one(
            'SELECT d."id" FROM (SELECT d."id" FROM "default"."docs" AS d '
            'WHERE d."pages" >= 3) AS d',
            read="postgres",
        ),
        _TABLE,
    )
    kept = part.tree.copy()

    def refused(*_args, **_kwargs):
        raise AssertionError("a live part was parsed")

    monkeypatch.setattr(sqlglot, "parse_one", refused)
    monkeypatch.setattr(sqlglot, "parse", refused)
    monkeypatch.setattr(sqlglot.parser.Parser, "parse", refused)
    assert await driver.reason(part.tree, _TABLE) is None
    answer = await read(_state(driver), part)
    assert sorted(r["id"] for r in answer.rows) == [2, 3]
    assert part.tree == kept


async def test_the_route_check_leaves_the_callers_tree_unchanged(qdrant):
    driver, _ = qdrant
    tree = _tree(f'SELECT d."id", d."title" FROM {_governed(rule=_ENGLISH)} WHERE d."pages" >= 1')
    kept = tree.copy()
    assert await driver.reason(tree, _TABLE) is None
    assert tree == kept


# -- a write's time limit (REQ-1882, REQ-1905) ----------------------------------------------------


class _Recording:
    """The in-process client, each call's ``timeout`` recorded by the name of the call."""

    def __init__(self, client: QdrantClient) -> None:
        self._client = client
        self.limits: dict[str, set] = {}

    def __getattr__(self, name: str):
        held = getattr(self._client, name)

        def call(*args, **kw):
            self.limits.setdefault(name, set()).add(kw.get("timeout"))
            return held(*args, **kw)

        return call


async def test_every_call_of_a_qdrant_write_carries_what_is_left_of_the_request(
    qdrant, monkeypatch
):
    """Qdrant's API has no cancel (``statement_cancel.NO_CANCEL``): each call of a write carries
    the request's time limit, as each of a read does, or it waits on past the request's end."""
    from provisa.core import request_deadline

    driver, client = qdrant
    seen = _Recording(client)
    monkeypatch.setattr(QdrantConnection, "client", lambda self: seen)
    model = type("M", (), {"id": "stub", "dimensions": 2})()
    with (
        patch("provisa.qdrant.table.registered_model", AsyncMock(return_value=model)),
        request_deadline.within(60),
    ):
        for sql in [
            'INSERT INTO "default"."docs" ("id", "title", "body_vec") VALUES (7, \'g\', \'[0.5, 0.5]\')',
            'INSERT INTO "default"."docs" ("id", "title", "body_vec") VALUES (1, \'r\', \'[1, 1]\') '
            'ON CONFLICT ("id") DO UPDATE SET "title" = EXCLUDED."title", '
            '"body_vec" = EXCLUDED."body_vec"',
            'UPDATE "default"."docs" SET "lang" = \'fr\', "body_vec" = \'[0, 1]\' '
            'WHERE "pages" >= 5',
            'DELETE FROM "default"."docs" WHERE "lang" = \'fr\'',
        ]:
            await driver.execute(_unbound(sql))
    calls = {"retrieve", "upsert", "set_payload", "update_vectors", "count", "scroll", "delete"}
    assert set(seen.limits) == calls
    assert seen.limits == {name: {5} for name in calls}


async def test_a_qdrant_write_not_applied_within_its_limit_is_an_error(qdrant, monkeypatch):
    """Qdrant answers a write it accepted and did not apply within the call's time limit as
    ``wait_timeout``, and applies it later: the statement fails, and says so, never reports the
    points as written."""
    driver, client = qdrant

    class Late(_Recording):
        def __getattr__(self, name: str):
            if name != "delete":
                return super().__getattr__(name)
            return lambda **kw: models.UpdateResult(
                operation_id=1, status=models.UpdateStatus.WAIT_TIMEOUT
            )

    monkeypatch.setattr(QdrantConnection, "client", lambda self: Late(client))
    with pytest.raises(TimeoutError, match="applies it after"):
        await driver.execute(_unbound('DELETE FROM "default"."docs" WHERE "lang" = \'en\''))
