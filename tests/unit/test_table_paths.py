# Copyright (c) 2026 Kenneth Stott
# Canary: 39eb8a56-74fd-47e4-bacc-5d19b1237c7d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1955, REQ-2506: the one path finder. The tables that connect two or more registered tables,
along the relationships a role may traverse, read from the model alone; and a route put on the SQL
page's statement."""

# Requirements: REQ-1955, REQ-2506

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.compiler import naming as _naming
from provisa.compiler.context import build_context
from provisa.compiler.sql_types import CompilationContext, JoinMeta, JunctionMeta, TableMeta
from provisa.compiler.table_paths import MAX_BETWEEN, MAX_ROUTES, Route, find_routes
from tests.unit.test_demo_pets_responsible_employees import _CONFIGS, _IDS, _schema_input

pytestmark = pytest.mark.unit


class Model:
    """A role's compilation context made of tables and the relationships between them."""

    def __init__(self, *names: str, domain: dict[str, str] | None = None):
        self.ctx = CompilationContext()
        self.ids = {name: i for i, name in enumerate(names, start=1)}
        for name, tid in self.ids.items():
            self.ctx.tables[name] = TableMeta(
                table_id=tid,
                field_name=name,
                type_name=name.capitalize(),
                source_id="pg",
                catalog_name="pg",
                schema_name="public",
                table_name=name,
                domain_id=(domain or {}).get(name, "shop"),
            )
            self.ctx.column_types[(tid, "id")] = "integer"

    def relate(self, source, source_column, target, target_column, card="many-to-one", **more):
        field = more.pop("field", f"{target}By{source_column}")
        for name, columns in ((source, source_column), (target, target_column)):
            for column in columns.split(","):
                self.ctx.column_types[(self.ids[name], column)] = "integer"
        self.ctx.joins[(source.capitalize(), field)] = JoinMeta(
            source_column=source_column,
            target_column=target_column,
            source_column_type="integer",
            target_column_type="integer",
            target=self.ctx.tables[target],
            cardinality=card,
            **{"registered": True, **more},
        )

    def junction(self, source, via, target, source_fk, target_fk):
        for column in (source_fk, target_fk):
            self.ctx.column_types[(self.ids[via], column)] = "integer"
        self.relate(
            source,
            "id",
            target,
            "id",
            card="one-to-many",
            field=f"{target}Through{via}",
            via=JunctionMeta(
                table=self.ctx.tables[via],
                source_columns=(source_fk,),
                target_columns=(target_fk,),
                source_types=(("integer", "integer"),),
                target_types=(("integer", "integer"),),
            ),
        )

    def find(self, *asked: str, **limits):
        return find_routes(self.ctx, [self.ids[a] for a in asked], **limits)

    def names(self, route: Route) -> list[str]:
        by_id = {tid: name for name, tid in self.ids.items()}
        return [by_id[t.table_id] for t in route.tables]

    def routes(self, *asked: str, **limits) -> list[list[str]]:
        return [self.names(r) for r in self.find(*asked, **limits).routes]


def _chain(*names: str) -> Model:
    model = Model(*names)
    for a, b in zip(names, names[1:], strict=False):
        model.relate(a, f"{b}_id", b, "id")
    return model


# --------------------------------------------------------------------------- the scenario


@pytest.fixture(params=_CONFIGS)
def pet_store(request) -> CompilationContext:
    _naming.configure(gql="apollo_graphql", sql="snake")
    return build_context(_schema_input(request.param))


def _route_edit(answer: dict, aliases: dict[int, str], kind: str = "left") -> dict:
    return {
        "op": "addRoute",
        "type": kind,
        "tables": [
            {"tableId": t["tableId"], "alias": aliases.get(t["tableId"])} for t in answer["tables"]
        ],
        "steps": [
            {k: s[k] for k in ("from", "to", "fromColumns", "toColumns")} for s in answer["steps"]
        ],
    }


def test_the_scenario_lists_the_route_adds_it_with_left_joins_and_keeps_only_matches(pet_store):
    from provisa.api.data.sql_canvas import canvas_of, edit_statement, route_answer

    sql = "SELECT pets.name\nFROM pet_store.pets\nCROSS JOIN shelter.employees"
    assert [t["unjoined"] for t in canvas_of(sql, pet_store)["tables"]] == [True, True]
    found = find_routes(pet_store, [_IDS["pets"], _IDS["employees"]])
    (route,) = found.routes  # a relationship and its reverse are one join, so one route
    assert not found.cut
    answer = route_answer(pet_store, route)
    assert [t["alias"] for t in answer["tables"]] == [
        "pets",
        "animal_breeds",
        "assignments",
        "employees",
    ]
    assert [t["asked"] for t in answer["tables"]] == [0, None, None, 1]
    assert [s["cardinality"] for s in answer["steps"]] == [
        "many-to-one",
        "one-to-many",
        "many-to-one",
    ]
    assert answer["steps"][0]["condition"] == "pets.breed_name = animal_breeds.name"
    assert "BREED_INFO" in answer["steps"][0]["relationships"]

    aliases = {_IDS["pets"]: "pets", _IDS["employees"]: "employees"}
    added = edit_statement(sql, pet_store, _route_edit(answer, aliases))
    assert added == (
        "SELECT pets.name\nFROM pet_store.pets\n"
        "LEFT JOIN shelter.animal_breeds ON pets.breed_name = animal_breeds.name\n"
        "LEFT JOIN shelter.assignments ON animal_breeds.name = assignments.breed_name\n"
        "LEFT JOIN shelter.employees ON assignments.employee_id = employees.id"
    )
    canvas = canvas_of(added, pet_store)
    assert [j["approved"] for j in canvas["joins"]] == [True] * 3
    assert canvas["joinTypes"] == ["left"]
    assert not any(t["unjoined"] for t in canvas["tables"])

    only = edit_statement(added, pet_store, {"op": "setJoinTypes", "type": "inner"})
    assert only == added.replace("LEFT JOIN", "JOIN")
    assert canvas_of(only, pet_store)["joinTypes"] == ["inner"]


# --------------------------------------------------------------------------- the finder


def test_every_route_between_two_tables_is_listed_fewest_in_between_tables_first():
    model = _chain("a", "x", "y", "b")
    model.relate("a", "b_id", "b", "id")
    model.relate("a", "owner_b_id", "b", "id")  # another key: another way they connect
    model.relate("x", "b_id", "b", "id")
    assert model.routes("a", "b") == [["a", "b"], ["a", "b"], ["a", "x", "b"], ["a", "x", "y", "b"]]
    keys = [r.steps[0].start_columns for r in model.find("a", "b").routes[:2]]
    assert keys == [("b_id",), ("owner_b_id",)]


def test_a_relationship_and_its_reverse_are_one_join_naming_both():
    model = Model("a", "b")
    model.relate("a", "b_id,c", "b", "id,z", cypher_alias="OF")
    model.relate("b", "z,id", "a", "c,b_id", card="one-to-many", cypher_alias="HAS")
    (route,) = model.find("b", "a").routes
    (step,) = route.steps
    assert step.relationships == ("OF", "HAS")
    assert step.cardinality == "one-to-many"
    pairs = set(zip(step.start_columns, step.end_columns, strict=True))
    assert pairs == {("id", "b_id"), ("z", "c")}


def test_a_junction_relationship_goes_through_its_junction_table():
    model = Model("pets", "tags", "pet_tags")
    model.junction("pets", "pet_tags", "tags", "pet_id", "tag_id")
    (route,) = model.find("pets", "tags").routes
    assert model.names(route) == ["pets", "pet_tags", "tags"]
    assert [s.cardinality for s in route.steps] == ["one-to-many", "many-to-one"]


def test_a_table_asked_for_with_itself_is_answered_by_its_relationships_to_itself():
    model = Model("staff", "teams", "friends")
    model.relate("staff", "manager_id", "staff", "id")
    model.relate("staff", "team_id", "teams", "id")
    model.junction("staff", "friends", "staff", "staff_id", "friend_id")
    assert model.routes("staff", "staff") == [
        ["staff", "staff"],
        ["staff", "staff"],
        ["staff", "friends", "staff"],
        ["staff", "friends", "staff"],
    ]
    # Never back to the row it left: out on one foreign key and in on the same.
    for route in model.find("staff", "staff").routes[2:]:
        assert route.steps[0].end_columns != route.steps[1].start_columns


def test_three_tables_are_connected_by_the_smallest_set_of_tables():
    # Pairwise shortest ways take a-p-b, a-q-c: two tables. One hub connects all three.
    model = Model("a", "b", "c", "p", "q", "hub")
    model.relate("p", "a_id", "a", "id")
    model.relate("p", "b_id", "b", "id")
    model.relate("q", "a_id", "a", "id")
    model.relate("q", "c_id", "c", "id")
    for name in ("a", "b", "c"):
        model.relate("hub", f"{name}_id", name, "id")
    found = model.find("a", "b", "c")
    assert [sorted(model.names(r)) for r in found.routes] == [["a", "b", "c", "hub"]]
    assert not found.cut


def test_only_the_in_between_tables_are_limited_to_the_selected_domains():
    model = Model("a", "x", "y", "b", domain={"a": "north", "b": "north", "x": "south"})
    for middle in ("x", "y"):
        model.relate(middle, "a_id", "a", "id")
        model.relate(middle, "b_id", "b", "id")
    assert model.routes("a", "b", domains=["south"]) == [["a", "x", "b"]]
    assert model.routes("a", "b", domains=["shop"]) == [["a", "y", "b"]]
    none = model.find("a", "b", domains=["west"])
    assert none.routes == () and not none.cut


def test_a_table_that_needs_a_parameter_is_not_put_in_between():
    model = _chain("a", "x", "b")
    model.ctx.parameters[model.ids["x"]] = (SimpleNamespace(required=True),)  # type: ignore[assignment]
    assert model.routes("a", "b") == []
    assert model.routes("a", "x") == [["a", "x"]]  # asked for itself, it is


def test_a_join_the_system_adds_or_computes_is_no_way_between_tables():
    model = Model("a", "meta", "b")
    for name in ("a", "b"):
        model.relate(name, "__table_id__", "meta", "id", registered=False)
        model.relate(name, "blob", "meta", "id", source_json_key="k", field="computed")
    assert model.routes("a", "b") == []


def test_tables_joined_already_count_as_one():
    model = _chain("a", "b", "x", "c")
    found = model.find("c", "a", "b", joined=[[1, 2]])
    assert [model.names(r) for r in found.routes] == [["c", "x", "b"]]


def test_the_answer_says_when_a_bound_cut_it_short():
    far = _chain("a", *(f"m{i}" for i in range(MAX_BETWEEN + 1)), "b")
    found = far.find("a", "b")
    assert found.routes == () and found.cut
    many = Model("a", "b", *(f"m{i:02}" for i in range(MAX_ROUTES + 1)))
    for i in range(MAX_ROUTES + 1):
        many.relate(f"m{i:02}", "a_id", "a", "id")
        many.relate(f"m{i:02}", "b_id", "b", "id")
    found = many.find("a", "b")
    assert len(found.routes) == MAX_ROUTES and found.cut


def test_a_dense_model_is_searched_within_the_stated_work():
    names = [f"t{i}" for i in range(40)]
    model = Model(*names, "far")
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            model.relate(a, f"{b}_id", b, "id")
    model.relate("t39", "far_id", "far", "id")
    found = model.find("t0", "t1", "t2", "far")
    assert found.routes


def test_a_table_the_role_is_not_served_is_refused():
    with pytest.raises(ValueError, match="table 9 is not served"):
        find_routes(_chain("a", "b").ctx, [1, 9])


# --------------------------------------------------------------------------- the edit


def _add(model: Model, sql: str, aliases: dict[str, str], asked: list[str], nth=0, kind="left"):
    from provisa.api.data.sql_canvas import edit_statement, route_answer

    answer = route_answer(model.ctx, model.find(*asked).routes[nth])
    by_id = {model.ids[name]: alias for name, alias in aliases.items()}
    return edit_statement(sql, model.ctx, _route_edit(answer, by_id, kind))


def test_a_route_moves_the_loose_table_with_what_is_joined_to_it_and_keeps_the_rest():
    model = _chain("a", "x", "b")
    sql = (
        "SELECT a.id -- kept\nFROM shop.a a\n  CROSS JOIN shop.b b\n"
        "  INNER JOIN shop.x two ON two.b_id = b.id -- its own\nWHERE a.id > 1"
    )
    # x is read already, as ``two``, tied to b: the route is asked to bring its own x.
    after = _add(model, sql, {"a": "a", "b": "b"}, ["a", "b"])
    assert after == (
        "SELECT a.id -- kept\nFROM shop.a a\n"
        "LEFT JOIN shop.x ON a.x_id = x.id\n"
        "LEFT JOIN shop.b AS b ON x.b_id = b.id\n"
        "  INNER JOIN shop.x two ON two.b_id = b.id -- its own\nWHERE a.id > 1"
    )


def test_a_route_reaching_the_middle_of_a_joined_pair_starts_the_pair_there():
    model = _chain("a", "x", "b")
    sql = "SELECT 1 FROM shop.a, shop.b JOIN shop.x ON x.b_id = b.id"
    after = _add(model, sql, {"a": "a", "x": "x", "b": "b"}, ["a", "x"], kind="inner")
    assert after == (
        "SELECT 1 FROM shop.a\nJOIN shop.x ON a.x_id = x.id\nJOIN shop.b ON x.b_id = b.id"
    )


def test_tables_joined_already_take_another_route_on_its_new_tables_and_keys():
    model = _chain("a", "x", "b")
    model.relate("a", "b_id", "b", "id")
    model.relate("a", "owner_b_id", "b", "id")
    sql = "SELECT 1 FROM shop.a LEFT JOIN shop.b ON a.b_id = b.id"
    both = {"a": "a", "b": "b"}
    assert _add(model, sql, both, ["a", "b"], nth=0) == sql  # it is on the Canvas
    assert _add(model, sql, both, ["a", "b"], nth=1) == sql + " AND a.owner_b_id = b.id"
    assert _add(model, sql, both, ["a", "b"], nth=2) == (
        sql + "\nLEFT JOIN shop.x ON a.x_id = x.id AND b.id = x.b_id"
    )


def test_a_route_no_relationship_declares_is_refused_and_so_is_a_wrong_alias():
    from provisa.api.data.sql_canvas import CanvasEditRefused, edit_statement

    model = _chain("a", "b")
    sql = "SELECT 1 FROM shop.a CROSS JOIN shop.b"
    step = {"from": 0, "to": 1, "fromColumns": ["id"], "toColumns": ["id"]}
    tables = [{"tableId": 1, "alias": "a"}, {"tableId": 2, "alias": "b"}]
    edit = {"op": "addRoute", "type": "left", "tables": tables, "steps": [step]}
    with pytest.raises(CanvasEditRefused, match="no approved relationship"):
        edit_statement(sql, model.ctx, edit)
    edit["tables"] = [{"tableId": 1, "alias": "b"}, {"tableId": 2, "alias": "a"}]
    with pytest.raises(CanvasEditRefused, match="is not table"):
        edit_statement(sql, model.ctx, edit)


@pytest.mark.parametrize(
    ("clauses", "unjoined"),
    [
        ("shop.a", []),
        ("shop.a CROSS JOIN shop.b", ["a", "b"]),
        ("shop.a, shop.b WHERE a.x_id = 1", ["a", "b"]),
        ("shop.a, shop.b WHERE a.x_id = b.id", []),
        ("shop.a JOIN shop.x ON a.x_id = x.id CROSS JOIN shop.b", ["b"]),
        ("shop.a JOIN shop.x ON a.x_id < x.id", []),
        ("shop.a JOIN shop.x USING (id)", []),
        ("shop.a NATURAL JOIN shop.x", []),
        ("shop.a, shop.b WHERE a.id IN (SELECT b_id FROM shop.x)", ["a", "b"]),
    ],
)
def test_a_table_with_no_join_to_the_rest_is_told(clauses, unjoined):
    from provisa.api.data.sql_canvas import canvas_of

    drawn = canvas_of(f"SELECT 1 FROM {clauses}", _chain("a", "x", "b").ctx)
    assert [t["alias"] for t in drawn["tables"] if t["unjoined"]] == unjoined


def test_keep_only_matches_writes_every_join_and_leaves_a_cross_join():
    from provisa.api.data.sql_canvas import canvas_of, edit_statement

    ctx = _chain("a", "x", "b").ctx
    sql = (
        "SELECT 1 FROM shop.a FULL OUTER JOIN shop.x ON a.x_id = x.id "
        "INNER JOIN shop.b USING (id) CROSS JOIN shop.b c"
    )
    assert canvas_of(sql, ctx)["joinTypes"] == ["full", "inner"]
    assert edit_statement(sql, ctx, {"op": "setJoinTypes", "type": "inner"}) == sql.replace(
        "FULL OUTER JOIN", "JOIN"
    )
    left = edit_statement(sql, ctx, {"op": "setJoinTypes", "type": "left"})
    assert left == sql.replace("FULL OUTER JOIN", "LEFT JOIN").replace("INNER JOIN", "LEFT JOIN")


# --------------------------------------------------------------------------- the endpoint


async def test_the_endpoint_answers_for_the_acting_role_and_refuses_one_table(monkeypatch):
    from provisa.api.app import state
    from provisa.api.data.endpoint_canvas import table_routes_endpoint
    from provisa.api.errors import ApiError

    model = _chain("a", "x", "b")
    monkeypatch.setattr(state, "contexts", {"analyst": model.ctx}, raising=False)
    request = SimpleNamespace(state=SimpleNamespace(role="analyst"))
    answer = await table_routes_endpoint(request, tables=[1, 3], x_provisa_role=None)
    assert [t["name"] for t in answer["routes"][0]["tables"]] == ["shop.a", "shop.x", "shop.b"]
    assert (answer["cut"], answer["maxBetween"]) == (False, MAX_BETWEEN)
    for within in (["other"], [""]):
        empty = await table_routes_endpoint(
            request, tables=[1, 3], domains=within, x_provisa_role=None
        )
        assert empty["routes"] == []
    for refused in ({"tables": [1]}, {"tables": [1, 99]}, {"tables": [1, 3], "joined": ["0,5"]}):
        with pytest.raises(ApiError) as said:
            await table_routes_endpoint(request, **refused, x_provisa_role=None)
        assert said.value.status_code == 400


# --- issue 466: dropping a table related through a junction table ---------------------------------


def _drop(model: Model, sql: str, name: str) -> str:
    from provisa.api.data.sql_canvas import edit_statement

    edit = {"op": "addTable", "tableId": model.ids[name], "type": "left"}
    return edit_statement(sql, model.ctx, edit)


def test_a_table_related_through_a_junction_brings_the_junction_with_it():
    model = Model("pets", "pet_visits", "vets")
    model.junction("pets", "pet_visits", "vets", "pet_id", "vet_id")
    dropped = _drop(model, _drop(model, "", "pets"), "vets")
    assert "pets.id = pet_visits.pet_id" in dropped
    assert "pet_visits.vet_id = vets.id" in dropped
    assert dropped.count("LEFT JOIN") == 2 and "CROSS JOIN" not in dropped
    # From the other end, the same two joins.
    back = _drop(model, _drop(model, "", "vets"), "pets")
    assert "vets.id = pet_visits.vet_id" in back and "pet_visits.pet_id = pets.id" in back


def test_a_junction_already_drawn_is_joined_and_not_added_again():
    model = Model("pets", "pet_visits", "vets")
    model.junction("pets", "pet_visits", "vets", "pet_id", "vet_id")
    visits = _drop(model, _drop(model, "", "pets"), "pet_visits")
    dropped = _drop(model, visits, "vets")
    assert dropped.count("pet_visits ON") == 1 and dropped.count("LEFT JOIN") == 2


def test_a_table_dropped_beside_itself_is_joined_through_both_sides_of_its_junction():
    model = Model("pets", "pet_companions")
    model.junction("pets", "pet_companions", "pets", "pet_id", "companion_pet_id")
    dropped = _drop(model, _drop(model, "", "pets"), "pets")
    assert "pets.id = pet_companions.pet_id" in dropped
    assert "pet_companions.companion_pet_id = pets_2.id" in dropped


def test_tables_related_through_two_junctions_are_left_to_the_reader():
    model = Model("pets", "pet_visits", "pet_calls", "vets")
    model.junction("pets", "pet_visits", "vets", "pet_id", "vet_id")
    model.junction("pets", "pet_calls", "vets", "pet_id", "vet_id")
    dropped = _drop(model, _drop(model, "", "pets"), "vets")
    assert dropped.endswith("CROSS JOIN shop.vets")
    assert "pet_visits" not in dropped and "pet_calls" not in dropped


def test_a_path_no_one_relationship_declares_is_not_walked_on_a_drop():
    """REQ-2506: finding a way through other tables is what "How do these connect?" is for."""
    model = _chain("pets", "breeds", "assignments")
    dropped = _drop(model, _drop(model, "", "pets"), "assignments")
    assert "CROSS JOIN" in dropped and "breeds" not in dropped
