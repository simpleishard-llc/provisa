# Copyright (c) 2026 Kenneth Stott
# Canary: c47e2b19-8a3d-4f61-9e05-7b2d4a6c1f38
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2429: the Canvas and the SQL never disagree. The server reads the statement into what the
Canvas draws, and a Canvas edit changes only the FROM/JOIN clauses and the select list, every
other character of the statement as written."""

# Requirements: REQ-2429

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.compiler.sql_gen import CompilationContext, JoinMeta, TableMeta

pytestmark = pytest.mark.unit

SCENARIO = (
    "SELECT i.status, p.price FROM pet_store.inquiries i "
    "JOIN pet_store.pets p ON p.id = i.pet_id WHERE p.price > 1000"
)


def _meta(table_id: int, name: str) -> TableMeta:
    return TableMeta(
        table_id=table_id,
        field_name=name,
        type_name="".join(p.capitalize() for p in name.split("_")),
        source_id="pg",
        catalog_name="pg",
        schema_name="public",
        table_name=name,
        domain_id="pet_store",
    )


def _ctx() -> CompilationContext:
    pets, inquiries, owners, visits, order = (
        _meta(1, "pets"),
        _meta(2, "inquiries"),
        _meta(3, "owners"),
        _meta(4, "visits"),
        _meta(5, "order"),
    )
    ctx = CompilationContext()
    ctx.tables = {
        "pets": pets,
        "inquiries": inquiries,
        "owners": owners,
        "visits": visits,
        "order": order,
    }
    ctx.joins = {
        ("Inquiries", "pet"): JoinMeta(
            source_column="pet_id",
            target_column="id",
            source_column_type="integer",
            target_column_type="integer",
            target=pets,
            cardinality="many-to-one",
        ),
        # A composite key: a visit is of a pet in a clinic, joined on both.
        ("Visits", "pet"): JoinMeta(
            source_column="pet_id,clinic_id",
            target_column="id,clinic_id",
            source_column_type="integer",
            target_column_type="integer",
            target=pets,
            cardinality="many-to-one",
        ),
        # A table whose name is a keyword.
        ("Order", "pet"): JoinMeta(
            source_column="pet_id",
            target_column="id",
            source_column_type="integer",
            target_column_type="integer",
            target=pets,
            cardinality="many-to-one",
        ),
    }
    # A column published under another name, and one whose registered name has capitals.
    ctx.physical_to_sql = {(3, "name"): "owner_name", (1, "BirthDate"): "BirthDate"}
    ctx.column_types = {
        (1, "id"): "integer",
        (1, "price"): "numeric",
        (1, "breed_name"): "text",
        (1, "clinic_id"): "integer",
        (2, "id"): "integer",
        (2, "pet_id"): "integer",
        (2, "status"): "text",
        (3, "id"): "integer",
        (3, "name"): "text",
        (4, "pet_id"): "integer",
        (4, "clinic_id"): "integer",
        (1, "birthdate"): "date",
        (5, "id"): "integer",
        (5, "pet_id"): "integer",
    }
    return ctx


def _canvas(sql: str) -> dict:
    from provisa.api.data.sql_canvas import canvas_of

    return canvas_of(sql, _ctx())


def _edit(statement: str, /, **edit) -> str:
    from provisa.api.data.sql_canvas import edit_statement

    return edit_statement(statement, _ctx(), edit)


def _only_inserted(before: str, after: str, inserted: str) -> None:
    """``after`` is ``before`` with ``inserted`` written at one point and nothing else changed."""
    assert after.count(inserted) == before.count(inserted) + 1, after
    at = next(
        i
        for i in range(len(before) + 1)
        if after[:i] + after[i + len(inserted) :] == before
        and after[i : i + len(inserted)] == inserted
    )
    assert after == before[:at] + inserted + before[at:], after


# --------------------------------------------------------------------------- the scenario


def test_the_scenario_draws_the_tables_the_approved_join_the_ticked_columns_and_lists_where():
    canvas = _canvas(SCENARIO)
    assert canvas["error"] is None
    assert canvas["tables"] == [
        {"alias": "i", "tableId": 2, "group": 0, "unjoined": False},
        {"alias": "p", "tableId": 1, "group": 0, "unjoined": False},
    ]
    assert canvas["joins"] == [
        {
            "fromAlias": "p",
            "fromColumn": "id",
            "toAlias": "i",
            "toColumn": "pet_id",
            "approved": True,
            "joined": "p",
            "type": "inner",
        }
    ]
    assert canvas["columns"] == [
        {"alias": "i", "column": "status"},
        {"alias": "p", "column": "price"},
    ]
    assert {"kind": "where", "sql": "WHERE p.price > 1000"} in canvas["also"]
    assert canvas["editable"] is True


def test_ticking_breed_name_adds_it_to_the_select_list_and_leaves_where_unchanged():
    after = _edit(SCENARIO, op="toggleColumn", alias="p", column="breed_name")
    assert after == (
        "SELECT i.status, p.price, p.breed_name FROM pet_store.inquiries i "
        "JOIN pet_store.pets p ON p.id = i.pet_id WHERE p.price > 1000"
    )
    assert _canvas(after)["columns"][-1] == {"alias": "p", "column": "breed_name"}


# --------------------------------------------------------------------------- reading


def test_a_join_no_relationship_approves_is_drawn_marked_not_approved():
    canvas = _canvas(
        "SELECT i.status FROM pet_store.inquiries i JOIN pet_store.pets p ON p.price = i.pet_id"
    )
    assert canvas["joins"][0]["approved"] is False


def test_a_composite_key_is_approved_only_joined_on_all_of_it():
    whole = _canvas(
        "SELECT v.pet_id FROM pet_store.visits v JOIN pet_store.pets p "
        "ON p.id = v.pet_id AND p.clinic_id = v.clinic_id"
    )
    assert [j["approved"] for j in whole["joins"]] == [True, True]
    half = _canvas(
        "SELECT v.pet_id FROM pet_store.visits v JOIN pet_store.pets p ON p.id = v.pet_id"
    )
    assert [j["approved"] for j in half["joins"]] == [False]


def test_a_self_join_draws_each_alias_as_its_own_table():
    canvas = _canvas(
        "SELECT a.price, b.price FROM pet_store.pets a JOIN pet_store.pets b ON a.id = b.id"
    )
    assert canvas["tables"] == [
        {"alias": "a", "tableId": 1, "group": 0, "unjoined": False},
        {"alias": "b", "tableId": 1, "group": 0, "unjoined": False},
    ]
    assert canvas["columns"] == [
        {"alias": "a", "column": "price"},
        {"alias": "b", "column": "price"},
    ]


def test_what_the_canvas_cannot_draw_is_listed_as_also_in_the_sql():
    sql = (
        "WITH recent AS (SELECT * FROM pet_store.inquiries) "
        "SELECT p.price, upper(p.breed_name) || r.status AS b, count(*) AS n "
        "FROM pet_store.pets p JOIN recent r ON r.pet_id = p.id "
        "WHERE p.price > 1 GROUP BY p.price HAVING count(*) > 1 ORDER BY p.price LIMIT 5"
    )
    kinds = [a["kind"] for a in _canvas(sql)["also"]]
    for kind in ("cte", "relation", "select", "where", "group", "having", "order", "limit"):
        assert kind in kinds, kind
    assert kinds.count("select") == 2


RENAMED = (
    'SELECT "p"."id" AS "pet_id", "p"."breed_name" AS "breed", i.status, "i"."id" AS "inquiry_id" '
    'FROM "pet_store"."inquiries" AS "i" '
    'JOIN "pet_store"."pets" AS "p" ON "p"."id" = "i"."pet_id" AND "i"."status" IS NULL'
)


def test_a_renamed_column_is_ticked_on_its_own_row_with_the_name_it_is_selected_as():
    canvas = _canvas(RENAMED)
    assert canvas["expressions"] == []
    assert {(c["alias"], c["column"]) for c in canvas["columns"]} == {
        ("p", "id"),
        ("p", "breed_name"),
        ("i", "id"),
        ("i", "status"),
    }
    assert canvas["renamed"] == [
        {"alias": "p", "column": "id", "names": ["pet_id"]},
        {"alias": "p", "column": "breed_name", "names": ["breed"]},
        {"alias": "i", "column": "id", "names": ["inquiry_id"]},
    ]
    assert canvas["also"] == [{"kind": "on", "sql": '"i"."status" IS NULL'}]


@pytest.mark.parametrize(
    ("items", "names"),
    [
        ("p.id AS a, p.id AS b", ["a", "b"]),
        ("p.id, p.id AS pet_id", ["id", "pet_id"]),
        ("*, p.id AS pet_id", ["id", "pet_id"]),
        ("p.id AS id", None),
        ("upper(p.breed_name) AS id", None),
    ],
)
def test_every_name_a_column_is_selected_as_is_told_once(items, names):
    canvas = _canvas(f"SELECT {items} FROM pet_store.pets p")
    told = [] if names is None else [{"alias": "p", "column": "id", "names": names}]
    assert canvas["renamed"] == told


def test_a_column_published_under_another_name_is_not_renamed_by_it():
    assert _canvas("SELECT o.owner_name FROM pet_store.owners o")["renamed"] == []
    [told] = _canvas("SELECT o.owner_name AS who FROM pet_store.owners o")["renamed"]
    assert told == {"alias": "o", "column": "name", "names": ["who"]}


def test_unticking_a_column_takes_it_out_under_every_name():
    only = "SELECT p.price, p.id, p.id AS pet_id, p.id AS b FROM pet_store.pets p"
    gone = _edit(only, op="toggleColumn", alias="p", column="id")
    assert gone == "SELECT p.price FROM pet_store.pets p"
    renamed = "SELECT p.id AS x FROM pet_store.pets p"
    assert _edit(renamed, op="toggleColumn", alias="p", column="id") == (
        "SELECT * FROM pet_store.pets p"
    )


def test_an_expression_with_no_name_or_unqualified_columns_is_a_row_too():
    canvas = _canvas(
        "SELECT upper(breed_name), row_number() OVER (ORDER BY p.price) AS n, count(p.*) AS held "
        "FROM pet_store.pets p JOIN pet_store.inquiries i ON p.id = i.pet_id"
    )
    assert [(e["alias"], e["name"], e["reads"]) for e in canvas["expressions"]] == [
        ("p", None, "UPPER(breed_name)"),
        ("p", "n", "ROW_NUMBER() OVER (ORDER BY p.price)"),
        ("p", "held", "COUNT(p.*)"),
    ]
    assert canvas["also"] == []


@pytest.mark.parametrize(
    "item",
    [
        "count(*) AS n",
        "1 AS one",
        "p.price + i.id AS both",
        "id AS either",
        "p.nothing AS unknown",
        "(SELECT max(v.pet_id) FROM pet_store.visits v WHERE v.pet_id = p.id) AS last",
    ],
)
def test_an_expression_no_one_table_owns_stays_listed(item):
    canvas = _canvas(
        f"SELECT {item} FROM pet_store.pets p JOIN pet_store.inquiries i ON p.id = i.pet_id"
    )
    assert canvas["expressions"] == []
    assert [a["kind"] for a in canvas["also"]] == ["select"]


def test_unticking_expressions_removes_each_from_the_select_list_alone():
    before = (
        "SELECT p.id, upper(p.breed_name) AS loud, p.price > 5 AS dear, p.price "
        "FROM pet_store.pets p"
    )
    first, second = _canvas(before)["expressions"]
    # Both told of the statement as drawn, the second made on what the first left.
    one = _edit(before, op="removeExpression", alias="p", sql=first["sql"])
    two = _edit(one, op="removeExpression", alias="p", sql=second["sql"])
    assert one == before.replace("upper(p.breed_name) AS loud, ", "")
    assert two == one.replace("p.price > 5 AS dear, ", "")


def test_unticking_the_only_expression_leaves_star_and_one_of_two_alike_the_other():
    only = "SELECT p.price + 1 AS x FROM pet_store.pets p"
    gone = _edit(only, op="removeExpression", alias="p", sql="p.price + 1 AS x")
    assert gone == "SELECT * FROM pet_store.pets p"
    twice = "SELECT p.price + 1 AS x, p.price + 1 AS x FROM pet_store.pets p"
    assert _edit(twice, op="removeExpression", alias="p", sql="p.price + 1 AS x") == only


def test_an_expression_no_longer_in_the_statement_is_refused():
    from provisa.api.data.sql_canvas import CanvasEditRefused

    with pytest.raises(CanvasEditRefused):
        _edit(SCENARIO, op="removeExpression", alias="p", sql="p.id AS x")


def test_removing_a_table_takes_its_expressions_with_it():
    after = _edit(
        "SELECT i.status, upper(breed_name) AS b, p.id AS x FROM pet_store.inquiries i "
        "JOIN pet_store.pets p ON p.id = i.pet_id",
        op="removeTable",
        alias="p",
    )
    assert after == "SELECT i.status FROM pet_store.inquiries i"


def test_a_union_is_drawn_read_only_with_its_other_branch_listed():
    canvas = _canvas(
        "SELECT p.price FROM pet_store.pets p UNION SELECT i.id FROM pet_store.inquiries i"
    )
    assert canvas["editable"] is False
    assert canvas["tables"] == [{"alias": "p", "tableId": 1, "group": 0, "unjoined": False}]
    assert [a["kind"] for a in canvas["also"]] == ["union"]


def test_a_metric_query_is_drawn_as_its_metric_with_its_dimensions():
    canvas = _canvas(
        "SELECT customers.region, value\nFROM metrics.revenue\nGROUP BY customers.region"
    )
    assert canvas["metric"] == {"name": "revenue", "dimensions": ["customers.region"]}
    assert canvas["tables"] == []


def test_a_statement_that_does_not_parse_answers_the_parser_position():
    canvas = _canvas("SELECT p.price\nFROM pet_store.pets p WHERE")
    assert canvas["error"] is not None
    assert canvas["error"]["line"] == 2
    assert isinstance(canvas["error"]["col"], int)
    assert canvas["tables"] == []
    unterminated = _canvas("SELECT 'abc FROM pet_store.pets")
    assert unterminated["error"]["message"]


def test_an_edit_of_a_statement_that_does_not_parse_is_refused():
    from provisa.api.data.sql_canvas import CanvasEditRefused

    with pytest.raises(CanvasEditRefused):
        _edit("SELECT FROM WHERE", op="toggleColumn", alias="p", column="price")


# --------------------------------------------------------------------------- editing


@pytest.mark.parametrize(
    "before",
    [
        # comments outside the changed clauses, odd formatting
        "-- top comment\nSELECT   i.status   /* a */\n  FROM pet_store.inquiries i   -- tail\n"
        "WHERE i.status <> 'x'  ORDER BY 1",
        # a CTE and a window function
        "WITH w AS (SELECT 1 AS one FROM pet_store.pets)\nSELECT i.status, "
        "row_number() OVER (PARTITION BY i.status ORDER BY i.id) AS rn\n"
        "FROM pet_store.inquiries i\nWHERE EXISTS (SELECT 1 FROM w)",
        # IS DISTINCT FROM in the select list
        "SELECT i.status IS DISTINCT FROM 'open' AS changed FROM pet_store.inquiries i",
        # non-ASCII text before the edit point
        "SELECT 'héllo — wörld' AS greeting, i.status FROM pet_store.inquiries i WHERE i.status = 'ñ'",
    ],
)
def test_ticking_a_column_inserts_it_and_changes_nothing_else(before):
    after = _edit(before, op="toggleColumn", alias="i", column="pet_id")
    _only_inserted(before, after, ", i.pet_id")
    assert after.replace(", i.pet_id", "", 1) == before


def test_unticking_a_column_removes_only_it_and_the_last_untick_leaves_star():
    two = "SELECT i.status, i.id\nFROM pet_store.inquiries i -- c\nWHERE i.id > 1"
    one = _edit(two, op="toggleColumn", alias="i", column="status")
    assert one == "SELECT i.id\nFROM pet_store.inquiries i -- c\nWHERE i.id > 1"
    none = _edit(one, op="toggleColumn", alias="i", column="id")
    assert none == "SELECT *\nFROM pet_store.inquiries i -- c\nWHERE i.id > 1"
    # ``*`` selects them all, so each is ticked again, and unticking one leaves the rest.
    assert _ticked(none) == {"i": ["id", "pet_id", "status"]}
    but = _edit(none, op="toggleColumn", alias="i", column="status")
    assert but == "SELECT i.id, i.pet_id\nFROM pet_store.inquiries i -- c\nWHERE i.id > 1"


# -- A STAR SELECTS EVERY COLUMN (REQ-2429, https://github.com/simpleishard-llc/provisa/issues/453)

_JOINED = "FROM pet_store.inquiries i JOIN pet_store.pets p ON p.id = i.pet_id LIMIT 25"
_INQUIRY = ["id", "pet_id", "status"]
_PET = ["BirthDate", "breed_name", "clinic_id", "id", "price"]


def _ticked(sql: str) -> dict[str, list[str]]:
    """The columns the Canvas ticks on each card, sorted."""
    out: dict[str, list[str]] = {}
    for c in _canvas(sql)["columns"]:
        out.setdefault(c["alias"], []).append(c["column"])
    return {alias: sorted(columns) for alias, columns in out.items()}


def test_a_star_ticks_every_column_of_the_tables_it_covers():
    assert _ticked(f"SELECT * {_JOINED}") == {"i": _INQUIRY, "p": _PET}
    assert _ticked(f"SELECT p.* {_JOINED}") == {"p": _PET}
    assert _ticked(f"SELECT i.status, P.* {_JOINED}") == {"i": ["status"], "p": _PET}


def test_a_column_out_of_a_star_leaves_every_other_selected():
    after = _edit(f"SELECT * {_JOINED}", op="toggleColumn", alias="i", column="status")
    assert after == f"SELECT i.id, i.pet_id, p.* {_JOINED}"
    assert _ticked(after) == {"i": ["id", "pet_id"], "p": _PET}
    after = _edit(f"SELECT i.*, p.price {_JOINED}", op="toggleColumn", alias="i", column="id")
    assert after == f"SELECT i.pet_id, i.status, p.price {_JOINED}"


def test_a_column_selected_by_name_and_by_a_star_goes_from_both():
    sql = f"SELECT i.status, i.* {_JOINED}"
    after = _edit(sql, op="toggleColumn", alias="i", column="status")
    assert after == f"SELECT i.id, i.pet_id {_JOINED}"


def test_a_column_of_a_table_no_star_covers_is_added_beside_it():
    after = _edit(f"SELECT i.* {_JOINED}", op="toggleColumn", alias="p", column="price")
    assert after == f"SELECT i.*, p.price {_JOINED}"


def test_a_star_over_a_subquery_keeps_its_columns():
    sql = "SELECT * FROM (SELECT 1 AS n) q CROSS JOIN pet_store.owners o"
    after = _edit(sql, op="toggleColumn", alias="o", column="id")
    assert after == "SELECT q.*, o.owner_name FROM (SELECT 1 AS n) q CROSS JOIN pet_store.owners o"


def test_a_removed_table_takes_its_star_with_it_however_its_name_is_written():
    sql = "SELECT i.status, P.* FROM pet_store.inquiries i JOIN pet_store.pets p ON p.id = i.pet_id"
    after = _edit(sql, op="removeTable", alias="p")
    assert after == "SELECT i.status FROM pet_store.inquiries i"


def test_every_column_of_one_table_out_leaves_the_others():
    sql = f"SELECT * {_JOINED}"
    for column in _INQUIRY:
        sql = _edit(sql, op="toggleColumn", alias="i", column=column)
    assert sql == f"SELECT p.* {_JOINED}"


def test_adding_a_table_joins_it_on_its_approved_relationship_after_the_last_join():
    before = "SELECT i.status FROM pet_store.inquiries i -- trailing\nWHERE i.id > 1"
    after = _edit(before, op="addTable", tableId=1, type="left")
    _only_inserted(before, after, "\nLEFT JOIN pet_store.pets ON i.pet_id = pets.id")
    assert _canvas(after)["joins"][0]["approved"] is True


def test_adding_a_table_no_relationship_reaches_writes_a_cross_join():
    before = "SELECT i.status FROM pet_store.inquiries i"
    after = _edit(before, op="addTable", tableId=3, type="left")
    assert after == before + "\nCROSS JOIN pet_store.owners"


def test_adding_a_table_to_an_empty_statement_writes_a_select():
    assert _edit("", op="addTable", tableId=2, type="left") == "SELECT *\nFROM pet_store.inquiries"


def test_adding_a_table_already_read_gives_it_a_fresh_alias():
    after = _edit("SELECT pets.price FROM pet_store.pets", op="addTable", tableId=1, type="left")
    assert "pet_store.pets AS pets_2" in after


def test_removing_a_join_line_leaves_a_cross_join_and_drawing_it_joins_again():
    crossed = _edit(
        SCENARIO, op="removeJoin", fromAlias="p", fromColumn="id", toAlias="i", toColumn="pet_id"
    )
    assert "CROSS JOIN pet_store.pets AS p" in crossed
    assert crossed.endswith("WHERE p.price > 1000")
    for kind, words in (("inner", "JOIN"), ("left", "LEFT JOIN")):
        joined = _edit(
            crossed,
            op="addJoin",
            fromAlias="p",
            fromColumn="id",
            toAlias="i",
            toColumn="pet_id",
            type=kind,
        )
        (join,), (first,) = _canvas(joined)["joins"], _canvas(SCENARIO)["joins"]
        assert join == {**first, "type": kind}
        assert f"inquiries i {words} pet_store.pets AS p ON p.id = i.pet_id" in joined
        assert joined.endswith("WHERE p.price > 1000")


JOINED = (
    "SELECT i.status, p.price FROM pet_store.inquiries i "
    "{} pet_store.pets p ON p.id = i.pet_id /* kept */ WHERE p.price > 1000"
)


@pytest.mark.parametrize(
    ("written", "kind"),
    [
        ("JOIN", "inner"),
        ("INNER JOIN", "inner"),
        ("LEFT JOIN", "left"),
        ("left outer join", "left"),
        ("RIGHT JOIN", "right"),
        ("FULL OUTER JOIN", "full"),
    ],
)
def test_a_join_is_drawn_with_its_type_and_the_table_it_joins(written, kind):
    (join,) = _canvas(JOINED.format(written))["joins"]
    assert (join["type"], join["joined"]) == (kind, "p")


@pytest.mark.parametrize("before", ["JOIN", "INNER JOIN", "LEFT OUTER JOIN", "RIGHT JOIN"])
@pytest.mark.parametrize(
    ("kind", "written"),
    [("inner", "JOIN"), ("left", "LEFT JOIN"), ("right", "RIGHT JOIN"), ("full", "FULL JOIN")],
)
def test_choosing_a_join_type_rewrites_only_the_join_s_own_words(before, kind, written):
    sql = JOINED.format(before)
    after = _edit(sql, op="setJoinType", alias="p", type=kind)
    if _canvas(sql)["joins"][0]["type"] == kind:
        assert after == sql  # the type it already has: as the reader wrote it
    else:
        assert after == JOINED.format(written)
    assert _canvas(after)["joins"][0]["type"] == kind


def test_choosing_a_join_type_changes_that_join_alone():
    sql = (
        "SELECT * FROM pet_store.inquiries i JOIN pet_store.pets p ON p.id = i.pet_id\n"
        "JOIN pet_store.visits v ON v.pet_id = p.id AND v.clinic_id = p.clinic_id"
    )
    after = _edit(sql, op="setJoinType", alias="v", type="left")
    assert after == sql.replace("\nJOIN", "\nLEFT JOIN")
    # Both lines of a composite key are the one join, and say so.
    assert [(j["joined"], j["type"]) for j in _canvas(after)["joins"]] == [
        ("p", "inner"),
        ("v", "left"),
        ("v", "left"),
    ]


@pytest.mark.parametrize(
    ("sql", "alias", "kind"),
    [
        (JOINED.format("JOIN"), "i", "left"),  # the FROM table: nothing joins it
        (JOINED.format("JOIN"), "p", "sideways"),
        ("SELECT * FROM pet_store.inquiries i CROSS JOIN pet_store.pets p", "p", "left"),
        ("SELECT * FROM pet_store.inquiries i, pet_store.pets p", "p", "left"),
        ("SELECT * FROM pet_store.inquiries i JOIN pet_store.pets p USING (id)", "p", "left"),
    ],
)
def test_a_join_type_the_statement_cannot_take_is_refused(sql, alias, kind):
    from provisa.api.data.sql_canvas import CanvasEditRefused

    with pytest.raises(CanvasEditRefused):
        _edit(sql, op="setJoinType", alias=alias, type=kind)


def test_drawing_a_second_join_line_ands_it_to_the_condition():
    before = "SELECT v.pet_id FROM pet_store.visits v LEFT JOIN pet_store.pets p ON p.id = v.pet_id WHERE 1 = 1"
    after = _edit(
        before,
        op="addJoin",
        type="left",
        fromAlias="p",
        fromColumn="clinic_id",
        toAlias="v",
        toColumn="clinic_id",
    )
    _only_inserted(before, after, " AND p.clinic_id = v.clinic_id")
    assert [j["approved"] for j in _canvas(after)["joins"]] == [True, True]


def test_removing_a_joined_table_drops_its_join_and_its_columns_and_keeps_where():
    after = _edit(SCENARIO, op="removeTable", alias="p")
    assert after == "SELECT i.status FROM pet_store.inquiries i WHERE p.price > 1000"


def test_removing_the_from_table_promotes_the_next():
    after = _edit(SCENARIO, op="removeTable", alias="i")
    assert after == "SELECT p.price FROM pet_store.pets AS p WHERE p.price > 1000"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM pet_store.pets",
        "SELECT p.price FROM pet_store.pets p WHERE p.price > 1000 ORDER BY p.price;",
        "-- the dear ones\nSELECT p.price FROM pet_store.pets p -- all\n;\n",
    ],
)
def test_removing_the_last_table_blanks_the_sql(sql):
    after = _edit(sql, op="removeTable", alias=_canvas(sql)["tables"][0]["alias"])
    assert after == ""
    drawn = _canvas(after)
    assert (drawn["tables"], drawn["also"], drawn["error"]) == ([], [], None)
    # And the Canvas starts again from there.
    assert _edit(after, op="addTable", tableId=1, type="left").endswith("FROM pet_store.pets")


def test_removing_the_last_table_of_a_batch_s_first_statement_keeps_the_others():
    after = _edit("SELECT * FROM pet_store.pets;\nSELECT 1", op="removeTable", alias="pets")
    assert after == "SELECT 1"


def test_a_union_is_not_edited_on_the_canvas():
    from provisa.api.data.sql_canvas import CanvasEditRefused

    with pytest.raises(CanvasEditRefused):
        _edit(
            "SELECT p.price FROM pet_store.pets p UNION SELECT i.id FROM pet_store.inquiries i",
            op="toggleColumn",
            alias="p",
            column="id",
        )


def test_a_batch_edits_its_first_statement_only():
    before = "SELECT i.status FROM pet_store.inquiries i;\nSELECT 2;"
    after = _edit(before, op="toggleColumn", alias="i", column="id")
    assert after == "SELECT i.status, i.id FROM pet_store.inquiries i;\nSELECT 2;"
    assert [a["kind"] for a in _canvas(before)["also"]] == ["statements"]


# --------------------------------------------------------------------------- names and shapes


def test_a_column_published_under_another_name_is_drawn_and_written_by_the_right_name():
    sql = "SELECT o.owner_name FROM pet_store.owners o"
    assert _canvas(sql)["columns"] == [{"alias": "o", "column": "name"}]
    both = _edit(sql, op="toggleColumn", alias="o", column="id")
    assert both == "SELECT o.owner_name, o.id FROM pet_store.owners o"
    unticked = _edit(both, op="toggleColumn", alias="o", column="name")
    assert unticked == "SELECT o.id FROM pet_store.owners o"
    assert _edit(unticked, op="toggleColumn", alias="o", column="name") == (
        "SELECT o.id, o.owner_name FROM pet_store.owners o"
    )
    assert (
        _edit("SELECT * FROM pet_store.owners o", op="toggleColumn", alias="o", column="id") == sql
    )


def test_a_column_named_with_capitals_is_written_quoted_and_read_back():
    after = _edit(
        "SELECT p.price FROM pet_store.pets p", op="toggleColumn", alias="p", column="BirthDate"
    )
    assert after == 'SELECT p.price, p."BirthDate" FROM pet_store.pets p'
    assert _canvas(after)["columns"][-1] == {"alias": "p", "column": "BirthDate"}


def test_a_table_named_by_a_keyword_is_written_quoted():
    after = _edit("SELECT p.price FROM pet_store.pets p", op="addTable", tableId=5, type="left")
    assert (
        after
        == 'SELECT p.price FROM pet_store.pets p\nLEFT JOIN pet_store."order" ON p.id = "order".pet_id'
    )
    assert _canvas(after)["joins"][0]["approved"] is True


def test_a_bare_join_to_a_subquery_is_located_and_listed():
    sql = (
        "SELECT i.status FROM pet_store.inquiries i "
        "JOIN (SELECT id FROM pet_store.pets) s ON s.id = i.pet_id WHERE i.id > 1"
    )
    assert [a["kind"] for a in _canvas(sql)["also"]][:1] == ["relation"]
    after = _edit(sql, op="toggleColumn", alias="i", column="id")
    _only_inserted(sql, after, ", i.id")


def test_a_join_drawn_onto_an_or_condition_keeps_the_condition_whole():
    before = (
        "SELECT v.pet_id FROM pet_store.visits v JOIN pet_store.pets p "
        "ON p.id = v.pet_id OR p.id = 0 WHERE 1 = 1"
    )
    after = _edit(
        before,
        op="addJoin",
        type="left",
        fromAlias="p",
        fromColumn="clinic_id",
        toAlias="v",
        toColumn="clinic_id",
    )
    assert after == (
        "SELECT v.pet_id FROM pet_store.visits v JOIN pet_store.pets p "
        "ON (p.id = v.pet_id OR p.id = 0) AND p.clinic_id = v.clinic_id WHERE 1 = 1"
    )


def test_a_parse_error_names_the_token_as_written_not_the_parser_s_object():
    message = _canvas("SELECT a FROM")["error"]["message"]
    assert "<Token" not in message
    assert "end of the statement" in message


# --------------------------------------------------------------------------- metrics (REQ-1322)


def test_choosing_a_dimension_edits_the_select_list_and_group_by_and_keeps_the_rest():
    before = "SELECT value FROM metrics.revenue WHERE region <> 'x' -- kept\nORDER BY 1 LIMIT 5"
    one = _edit(before, op="toggleDimension", dimension="customers.region")
    assert one == (
        "SELECT customers.region, value FROM metrics.revenue WHERE region <> 'x'"
        "\nGROUP BY customers.region -- kept\nORDER BY 1 LIMIT 5"
    )
    assert _canvas(one)["metric"] == {"name": "revenue", "dimensions": ["customers.region"]}
    assert [a["kind"] for a in _canvas(one)["also"]] == ["where", "order", "limit"]
    two = _edit(one, op="toggleDimension", dimension="ship_date.dim_date.year")
    assert two == (
        "SELECT customers.region, ship_date.dim_date.year, value FROM metrics.revenue "
        "WHERE region <> 'x'\nGROUP BY customers.region, ship_date.dim_date.year -- kept"
        "\nORDER BY 1 LIMIT 5"
    )
    back = _edit(
        _edit(two, op="toggleDimension", dimension="ship_date.dim_date.year"),
        op="toggleDimension",
        dimension="customers.region",
    )
    assert back == before


def test_a_metric_query_without_a_bare_value_takes_a_dimension_last():
    before = "SELECT value AS revenue FROM metrics.revenue"
    assert _canvas(before)["metric"]["dimensions"] == []
    assert [a["kind"] for a in _canvas(before)["also"]] == ["select"]
    after = _edit(before, op="toggleDimension", dimension="customers.region")
    assert after == (
        "SELECT value AS revenue, customers.region FROM metrics.revenue\nGROUP BY customers.region"
    )


def test_a_metric_query_lists_what_its_card_does_not_draw():
    sql = (
        "WITH x AS (SELECT 1) SELECT customers.region AS r, value, upper(customers.name) "
        "FROM metrics.revenue GROUP BY 1, 3"
    )
    drawn = _canvas(sql)
    assert drawn["metric"]["dimensions"] == []
    assert [a["kind"] for a in drawn["also"]] == ["cte", "select", "select", "group"]


def test_a_metric_grouped_by_more_than_its_dimensions_is_not_edited_on_its_card():
    from provisa.api.data.sql_canvas import CanvasEditRefused

    sql = "SELECT customers.region, value FROM metrics.revenue GROUP BY 1"
    assert "group" in [a["kind"] for a in _canvas(sql)["also"]]
    with pytest.raises(CanvasEditRefused):
        _edit(sql, op="toggleDimension", dimension="customers.region")


def test_a_quoted_dimension_is_named_as_its_card_names_it():
    sql = 'SELECT customers."Region", value FROM metrics.revenue GROUP BY customers."Region"'
    assert _canvas(sql)["metric"]["dimensions"] == ["customers.Region"]
    assert (
        _edit(sql, op="toggleDimension", dimension="customers.Region")
        == "SELECT value FROM metrics.revenue"
    )


def test_a_table_is_not_dropped_onto_a_metric_query():
    from provisa.api.data.sql_canvas import CanvasEditRefused

    with pytest.raises(CanvasEditRefused):
        _edit("SELECT value FROM metrics.revenue", op="addTable", tableId=1, type="left")


def test_a_table_joined_on_a_renamed_key_is_written_by_the_published_name():
    from provisa.api.data.sql_canvas import canvas_of, edit_statement

    ctx = _ctx()
    ctx.physical_to_sql = {**ctx.physical_to_sql, (4, "pet_id"): "animal_id"}
    after = edit_statement(
        "SELECT p.price FROM pet_store.pets p",
        ctx,
        {"op": "addTable", "tableId": 4, "type": "left"},
    )
    assert after == (
        "SELECT p.price FROM pet_store.pets p\n"
        "LEFT JOIN pet_store.visits ON p.id = visits.animal_id AND p.clinic_id = visits.clinic_id"
    )
    assert [j["approved"] for j in canvas_of(after, ctx)["joins"]] == [True, True]


def test_removing_the_metric_removes_its_statement_alone():
    assert (
        _edit("SELECT value FROM metrics.revenue;\nSELECT 2;", op="removeStatement") == "SELECT 2;"
    )


# --------------------------------------------------------------------------- endpoints


async def test_the_endpoints_read_and_edit_for_the_acting_role(monkeypatch):
    from provisa.api.app import state
    from provisa.api.data.endpoint_canvas import (
        CanvasEditRequest,
        CanvasRequest,
        sql_canvas_edit_endpoint,
        sql_canvas_endpoint,
    )

    monkeypatch.setattr(state, "contexts", {"analyst": _ctx()}, raising=False)
    request = SimpleNamespace(state=SimpleNamespace(role="analyst"))
    drawn = await sql_canvas_endpoint(request, CanvasRequest(sql=SCENARIO), None)
    assert drawn["tables"][1] == {"alias": "p", "tableId": 1, "group": 0, "unjoined": False}
    edited = await sql_canvas_edit_endpoint(
        request,
        CanvasEditRequest(
            sql=SCENARIO, edit={"op": "toggleColumn", "alias": "p", "column": "breed_name"}
        ),
        None,
    )
    assert "p.breed_name FROM" in edited["sql"]
    assert edited["canvas"]["columns"][-1] == {"alias": "p", "column": "breed_name"}


async def test_an_edit_the_statement_cannot_take_is_refused_with_its_reason(monkeypatch):
    from provisa.api.app import state
    from provisa.api.data.endpoint_canvas import CanvasEditRequest, sql_canvas_edit_endpoint
    from provisa.api.errors import ApiError

    monkeypatch.setattr(state, "contexts", {"analyst": _ctx()}, raising=False)
    request = SimpleNamespace(state=SimpleNamespace(role="analyst"))
    with pytest.raises(ApiError) as refused:
        await sql_canvas_edit_endpoint(
            request,
            CanvasEditRequest(
                sql="SELECT i.status FROM pet_store.inquiries i",
                edit={"op": "setJoinType", "alias": "i", "type": "left"},
            ),
            None,
        )
    assert refused.value.status_code == 400
