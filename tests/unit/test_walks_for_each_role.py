# Copyright (c) 2026 Kenneth Stott
# Canary: cce31918-8da4-4075-8f01-b1d3a7ffa2ca
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A walk of a variable number of relationships answers every path of the graph, once, for a role
that sees all of it, one that sees part of its rows, and one that reads its keys masked (REQ-345,
REQ-348, REQ-603). A masked key joins a walk as it joins one hop, by its real value, and is shown
masked. Statements go through the compiled pipeline's own stage and run on PostgreSQL and DuckDB;
what they answer is held to a search of the same rows."""

# Requirements: REQ-345, REQ-348, REQ-603, REQ-039

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterator
from typing import Any, NamedTuple

import pytest
from sqlglot import exp

from provisa.api.rest.cypher_plan import CypherTranslation
from provisa.compiler import join_guard, walk_checks
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.rls import RLSContext, as_rule
from provisa.compiler.schema_gen import SchemaInput
from provisa.compiler.sql_rewrite import make_semantic_sql
from provisa.compiler.sql_selection import MOST_TAKEN
from provisa.compiler.sql_validator import GovernanceRefused
from tests.governed_pg import governed_database
from tests.unit.test_cypher_relationship_compared_directly import (
    _constant,
    _in_one_database,
    _on_duckdb,
    _translated_in,
    governed_in,  # noqa: F401  # a fixture
)

PEOPLE, PETS, CARS = 1, 2, 3
_COLUMNS = {
    PEOPLE: ("people", ["id", "name", "pet_id", "car_id", "boss_id"]),
    PETS: ("pets", ["id", "name"]),
    CARS: ("cars", ["id", "name"]),
}
#: Bo is his own boss.
_ROWS = {
    PEOPLE: [(1, "Ann", 1, 1, 2), (2, "Bo", 2, 1, 2), (3, "Cy", 1, 2, 1)],
    PETS: [(1, "Rex"), (2, "Mia")],
    CARS: [(1, "Vw"), (2, "Kia")],
}
_HELD = {
    f"public.{name}": [dict(zip(columns, row)) for row in _ROWS[table]]
    for table, (name, columns) in _COLUMNS.items()
}
_ROW_RULES = {PEOPLE: "name <> 'Cy'", PETS: "name <> 'Mia'"}
_KEYS_MASKED = {
    (table, "admin"): {
        column: (_constant(None if column == "id" else 0), "integer")
        for column in columns
        if column != "name"
    }
    for table, (_, columns) in _COLUMNS.items()
}
_ROLES = ["full", "part of the rows", "keys masked"]


class Model(NamedTuple):
    #: The foreign keys of people: (its type, its column, the table it names).
    links: tuple[tuple[str, str, int], ...]
    #: Tables with no primary key registered.
    keyless: frozenset[int] = frozenset()


_APART = Model((("OWNS", "pet_id", PETS), ("DRIVES", "car_id", CARS), ("BOSS", "boss_id", PEOPLE)))
#: One relationship type from people to pets and to cars, whose keys are the same numbers.
_ONE_NAME = Model((("HAS", "pet_id", PETS), ("HAS", "car_id", CARS)))
_NO_CYCLE = Model((("OWNS", "pet_id", PETS), ("DRIVES", "car_id", CARS)))


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_walks_for_each_role")


@pytest.fixture(autouse=True)
def _org(bind_org):
    bind_org("org-a")


def _tables(model: Model, columns: dict[int, tuple[str, list[str]]]) -> list[dict]:
    return [
        {
            "id": table,
            "source_id": "pg",
            "domain_id": "shop",
            "schema_name": "public",
            "table_name": name,
            "columns": [
                {
                    "column_name": c,
                    "visible_to": ["admin"],
                    "is_primary_key": c == "id" and table not in model.keyless,
                }
                for c in held
            ],
            "write_ops": [],
            "write_returns_rows": False,
            "write_refused_forms": [],
        }
        for table, (name, held) in columns.items()
    ]


@pytest.fixture
def governed(governed_in):  # noqa: F811  # the fixture imported
    """The statement of ``query`` over ``model``, governed for ``role``."""

    async def _govern(
        query: str, model: Model, role: str, columns=None, views=None, *, unheld=False
    ):
        columns = columns or _COLUMNS
        tables = _tables(model, columns)
        context = build_context(
            SchemaInput(
                tables=tables,
                relationships=[
                    {
                        "id": n,
                        "source_table_id": PEOPLE,
                        "target_table_id": target,
                        "source_column": column,
                        "target_column": "id",
                        "cardinality": "many-to-one",
                        "alias": kind,
                        "graphql_alias": f"link{n}",
                    }
                    for n, (kind, column, target) in enumerate(model.links, 1)
                ],
                column_types={
                    table: [
                        ColumnMetadata(
                            column_name=c,
                            data_type="varchar" if c == "name" else "integer",
                            is_nullable=True,
                        )
                        for c in held
                    ]
                    for table, (_, held) in columns.items()
                },
                naming_rules=[],
                role={"id": "admin", "capabilities": ["query_development"], "domain_access": ["*"]},
                domains=[{"id": "shop", "description": "Shop"}],
            )
        )
        rules = _ROW_RULES if role == "part of the rows" else {}
        return await governed_in(
            _translated_in(context, tables, query),
            context,
            tables,
            rls=RLSContext(rules={table: as_rule(rule) for table, rule in rules.items()}),
            masks=_KEYS_MASKED if role == "keys masked" else {},
            views=views,
            unheld=unheld,
        )

    return _govern


def _shown(value: Any) -> Any:
    """``value`` with each relationship as its type and each node as its name."""
    if isinstance(value, str) and value[:1] in ("[", "{"):
        value = json.loads(value)
    if isinstance(value, (list, tuple)):
        return [_shown(item) for item in value]
    if isinstance(value, dict):
        return value["type"] if "startNode" in value else value["properties"]["name"]
    return value


def _answers(pg, ran) -> tuple[Counter, Counter]:
    """What the statement answers on PostgreSQL and on DuckDB, without the column that says
    whether a walk went on past what was searched, which says it did not."""
    names = [item.alias_or_name for item in ran.governed_tree.selects]
    statement = _in_one_database(ran)
    found = []
    for rows in (pg.answer(statement, _HELD), _on_duckdb(statement, _HELD)):
        kept: Counter = Counter()
        for row in rows:
            assert not any(v for n, v in zip(names, row) if n == "__cut")
            kept[repr([_shown(v) for n, v in zip(names, row) if n != "__cut"])] += 1
        found.append(kept)
    return found[0], found[1]


#: A node, and a relationship: the table and key of a node, and the type, column, and two nodes.
_Node = tuple[int, int]
_Edge = tuple[str, str, _Node, _Node]


def _names(role: str) -> dict[_Node, str]:
    out = {(t, row[0]): row[1] for t, rows in _ROWS.items() for row in rows}
    hidden = ("Cy", "Mia") if role == "part of the rows" else ()
    return {node: name for node, name in out.items() if name not in hidden}


def _trails(
    model: Model, role: str, start: int, end: int | None, least: int, most: int, either_way: bool
) -> Iterator[tuple[list[str], list[str]]]:
    """Each path from a node of ``start`` to one of ``end`` that takes no relationship twice, as
    the names of its nodes and the types of its relationships."""
    names = _names(role)
    for nodes, taken in _paths(model, role, start, end, least, most, either_way):
        yield [names[n] for n in nodes], [edge[0] for edge in taken]


def _paths(
    model: Model, role: str, start: int, end: int | None, least: int, most: int, either_way: bool
) -> Iterator[tuple[list[_Node], list[_Edge]]]:
    """Those paths (:func:`_trails`) as their nodes and their relationships."""
    names = _names(role)
    edges: list[_Edge] = []
    for row in _HELD["public.people"]:
        for kind, column, table in model.links:
            ends = ((PEOPLE, row["id"]), (table, row[column]))
            if all(node in names for node in ends):
                edges.append((kind, column, *ends))

    def onward(at: _Node, nodes: list[_Node], taken: list[_Edge]):
        if len(taken) >= least and end in (None, at[0]):
            yield nodes, taken
        for edge in edges if len(taken) < most else ():
            _, _, source, target = edge
            if edge in taken:
                continue
            if source == at:
                yield from onward(target, [*nodes, target], [*taken, edge])
            elif either_way and target == at:
                yield from onward(source, [*nodes, source], [*taken, edge])

    for node in names:
        if node[0] == start:
            yield from onward(node, [node], [])


_BOTH = "RETURN z.name AS z, g.name AS g"
_READ = f"{_BOTH}, size(r) AS n, r"


async def _holds(
    governed, pg, query: str, model: Model, role: str, expected: list[list], **asked: Any
) -> None:
    ran = await governed(query, model, role, **asked)
    rows = Counter(repr(row) for row in expected)
    on_postgres, on_duckdb = _answers(pg, ran)
    assert on_postgres == rows
    assert on_duckdb == rows


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize("hops", [(1, 2), (2, 3)])
async def test_the_relationships_of_a_walk_between_two_labels_are_those_it_took(
    governed, pg, role, hops
):
    least, most = hops
    trails = list(_trails(_APART, role, PEOPLE, PETS, least, most, True))
    assert trails
    walk = f"MATCH (z:People)-[r*{least}..{most}]-(g:Pets)"
    await _holds(
        governed,
        pg,
        f"{walk} {_READ}",
        _APART,
        role,
        [[nodes[0], nodes[-1], len(taken), taken] for nodes, taken in trails],
    )
    await _holds(
        governed,
        pg,
        f"{walk} WHERE size(r) = {most} RETURN z.name AS z, [x IN r | type(x)] AS t",
        _APART,
        role,
        [[nodes[0], taken] for nodes, taken in trails if len(taken) == most],
    )


@pytest.mark.parametrize("role", _ROLES)
async def test_the_relationships_of_a_walk_over_one_type_are_those_it_took(governed, pg, role):
    model = Model((("BOSS", "boss_id", PEOPLE),))
    await _holds(
        governed,
        pg,
        f"MATCH (z:People)-[r:BOSS*1..3]->(g:People) {_READ}",
        model,
        role,
        [
            [nodes[0], nodes[-1], len(taken), taken]
            for nodes, taken in _trails(model, role, PEOPLE, PEOPLE, 1, 3, False)
        ],
    )


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize("start", ["Pets", "Cars"])
async def test_two_relationships_of_one_name_are_two(governed, pg, role, start):
    """Rex, pet 1, and the Vw, car 1, are each Ann's by HAS: one is not the other's way back."""
    here, there = (PETS, CARS) if start == "Pets" else (CARS, PETS)
    end = "Cars" if start == "Pets" else "Pets"
    trails = list(_trails(_ONE_NAME, role, here, there, 1, 2, True))
    assert ["Rex", "Ann", "Vw"] in [
        nodes if start == "Pets" else nodes[::-1] for nodes, _ in trails
    ]
    for asked, columns in ((_BOTH, 2), ("RETURN [n IN nodes(p) | n.name] AS n", 1)):
        await _holds(
            governed,
            pg,
            f"MATCH p = (z:{start})-[:HAS*1..2]-(g:{end}) {asked}",
            _ONE_NAME,
            role,
            [[nodes[0], nodes[-1]] if columns == 2 else [nodes] for nodes, _ in trails],
        )


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize("most", [1, 3, 5])
@pytest.mark.parametrize("start", [None, "Ann", "Bo"])
async def test_the_distinct_ends_of_a_walk_are_those_the_role_reaches(
    governed, pg, role, most, start
):
    """Read by their keys alone (written_walk.walk_by_keys), past no person the role does not see."""
    trails = _trails(_APART, role, PEOPLE, PEOPLE, 1, most, False)
    ends = {(n[0], n[-1]) for n, _ in trails if start in (None, n[0])}
    assert ends
    where = "" if start is None else f" WHERE z.name = '{start}'"
    walk = f"MATCH (z:People)-[:BOSS*1..{most}]->(g:People){where}"
    await _holds(
        governed,
        pg,
        f"{walk} RETURN DISTINCT z.name AS z, g.name AS g",
        _APART,
        role,
        [list(e) for e in ends],
    )


async def test_a_key_read_masked_gives_no_walk_its_end(governed):
    """Neither of its ends: the role may not filter by it, however the walk is read."""
    model = Model((("BOSS", "boss_id", PEOPLE),))
    for end in ("", " {id: 2}"):
        query = f"MATCH (z:People {{id: 1}})-[:BOSS*1..3]->(g:People{end}) RETURN DISTINCT g.name"
        with pytest.raises(GovernanceRefused, match="Column z.id is masked"):
            await governed(query, model, "keys masked")


@pytest.mark.parametrize("role", ["full", "part of the rows"])
async def test_a_walk_between_two_keys_is_counted_as_the_role_sees_it(governed, pg, role):
    """And its distinct ends from one key."""
    model = Model((("BOSS", "boss_id", PEOPLE),))
    names = {row[1]: row[0] for row in _ROWS[PEOPLE]}
    trails = Counter((n[0], n[-1]) for n, _ in _trails(model, role, PEOPLE, PEOPLE, 1, 3, False))
    assert trails
    for z, a in names.items():
        query = f"MATCH (z:People {{id: {a}}})-[:BOSS*1..3]->(g:People) RETURN DISTINCT g.name AS g"
        await _holds(governed, pg, query, model, role, [[g] for s, g in trails if s == z])
        for g, b in names.items():
            for asked, held in (
                ("count(*)", trails[z, g]),
                ("count(DISTINCT g.id)", (z, g) in trails),
            ):
                query = f"MATCH (z:People {{id: {a}}})-[:BOSS*1..3]->(g:People {{id: {b}}})"
                await _holds(
                    governed, pg, f"{query} RETURN {asked} AS n", model, role, [[int(held)]]
                )


_WALKS: dict[str, tuple[int, int | None, int, int, bool]] = {
    "(z:People)-[*1..2]-(g:Pets)": (PEOPLE, PETS, 1, 2, True),
    "(z:People)-[*1..2]->(g:Pets)": (PEOPLE, PETS, 1, 2, False),
    "(z:People)-[:OWNS*1..2]-(g:Pets)": (PEOPLE, PETS, 1, 1, False),
    "(z:Pets)-[*2..3]-(g:Pets)": (PETS, PETS, 2, 3, True),
    "(z:People)-[*0..2]-(g:People)": (PEOPLE, PEOPLE, 0, 2, True),
    "(z:People)-[*1..2]->(g)": (PEOPLE, None, 1, 2, False),
    "(z:Pets)-[*1..2]-(g)": (PETS, None, 1, 2, True),
}


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize("walk", _WALKS)
async def test_a_walk_joins_on_the_key_the_role_reads_masked(governed, pg, role, walk):
    """And shows it masked, wherever the statement reads it."""
    trails = list(_trails(_APART, role, *_WALKS[walk]))
    # Rex leads to Mia by way of Ann's boss, and Mia is no row of the role that reads part of them.
    assert trails or (role == "part of the rows" and "Pets)-[*2" in walk)
    ends = [[nodes[0], nodes[-1]] for nodes, _ in trails]
    await _holds(governed, pg, f"MATCH {walk} {_BOTH}", _APART, role, ends)
    if role == "keys masked":
        await _holds(
            governed,
            pg,
            f"MATCH {walk} {_BOTH}, z.id AS i, g.id AS j",
            _APART,
            role,
            [[*end, None, None] for end in ends],
        )


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize("walk", ["(z:People)-[*1..2]-(g:Pets)", "(z:People)-[*0..2]-(g:People)"])
async def test_a_walk_taken_from_its_narrower_end_joins_on_the_masked_key(governed, pg, role, walk):
    """The walk starts from the end the statement names, and is joined to its start by the key."""
    name = "Rex" if "Pets" in walk else "Bo"
    trails = [(n, t) for n, t in _trails(_APART, role, *_WALKS[walk]) if n[-1] == name]
    assert trails
    await _holds(
        governed,
        pg,
        f"MATCH p = {walk} WHERE g.name = '{name}' RETURN z.name AS z, [n IN nodes(p) | n.name] AS n",
        _APART,
        role,
        [[nodes[0], nodes] for nodes, _ in trails],
    )


#: A walk, and the pattern beside it from the walk's start ``z`` or its end ``g``: each a pattern
#: as it is written and as _paths reads it.
_BESIDE = {
    "a hop read as a join": ("z", "(z)-[:BOSS]->(c:People)", (PEOPLE, PEOPLE, 1, 1, False)),
    "a hop of any type": ("z", "(z)-[]->(c:People)", (PEOPLE, PEOPLE, 1, 1, False)),
    "a hop to any node": ("z", "(z)-[]->(c)", (PEOPLE, None, 1, 1, False)),
    "another walk": ("z", "(z)-[*1..2]-(c:Pets)", (PEOPLE, PETS, 1, 2, True)),
    "a walk to any node": ("z", "(z)-[*1..2]->(c)", (PEOPLE, None, 1, 2, False)),
    "a walk of one route": ("z", "(z)-[:OWNS*1..1]->(c:Pets)", (PEOPLE, PETS, 1, 1, False)),
    "a hop from its end": ("g", "(g)<-[:OWNS]-(c:People)", (PETS, PEOPLE, 1, 1, True)),
}


@pytest.mark.parametrize("walk", ["(z:People)-[*1..2]-(g:Pets)", "(z:People)-[*1..2]->(g)"])
@pytest.mark.parametrize(
    ("beside", "role"),
    # A hop to any node from a node already held finds no row by a masked key, walk or none.
    [
        (beside, role)
        for beside in _BESIDE
        for role in _ROLES
        if (beside, role) != ("a hop to any node", "keys masked")
    ],
)
async def test_a_walk_and_a_pattern_beside_it_take_no_relationship_twice(
    governed, pg, role, walk, beside
):
    """Told apart by their keys, which the role may read masked and the statement never shows."""
    at, other, read_as = _BESIDE[beside]
    if at == "g" and "(g:Pets)" not in walk:
        other, read_as = "(z)<-[:BOSS]-(c:People)", (PEOPLE, PEOPLE, 1, 1, True)
        at = "z"
    names = _names(role)
    kinds = {"OWNS", "BOSS"} if "OWNS" in other or "BOSS" in other else {"OWNS", "BOSS", "DRIVES"}
    kinds = {k for k in kinds if ":" + k in other} or kinds
    expected = []
    dropped = 0
    for nodes, taken in _paths(_APART, role, *_WALKS[walk]):
        for more, also in _paths(_APART, role, *read_as):
            if (
                more[0] != (nodes[0] if at == "z" else nodes[-1])
                or not {e[0] for e in also} <= kinds
            ):
                continue
            if "<-" in other and also[0][3] != more[0]:
                continue
            if any(edge in taken for edge in also):
                dropped += 1
                continue
            expected.append([names[nodes[0]], names[nodes[-1]], names[more[-1]]])
    # Ann's boss Bo leads on to Mia alone, whom the role that reads part of the rows does not see.
    assert dropped or role == "part of the rows"
    asked = "RETURN z.name AS z, g.name AS g, c.name AS c"
    await _holds(governed, pg, f"MATCH {walk}, {other} {asked}", _APART, role, expected)


@pytest.mark.parametrize("reused", [True, False], ids=["reused", "only kept"])
async def test_a_kept_translation_is_admitted_after_others_checks_took_its_places(
    governed, monkeypatch, reused
):
    """A kept translation is governed again and not translated again, however many checks other
    statements recorded since."""

    translate = _translated_in

    def translated(context, tables, query):
        kept = CypherTranslation(
            semantic=make_semantic_sql(translate(context, tables, query), context),
            ordered_params=(),
            param_names=(),
            graph_vars={},
            left_out=(),
        )
        walk_checks.recall(tuple(f"another statement's {n}" for n in range(walk_checks._KEPT)))
        if reused:
            kept.statement([])
        return kept.semantic

    monkeypatch.setitem(globals(), "_translated_in", translated)
    query = "MATCH (z:People)-[*1..2]-(g:Pets), (z)-[*1..2]-(c:Pets) RETURN g.name, c.name"
    if reused:
        await governed(query, _APART, "full")
        return
    with pytest.raises(GovernanceRefused):
        await governed(query, _APART, "full")


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize("arrow", ["-", "->"])
async def test_a_walk_with_no_bound_over_one_type_joins_on_the_masked_key(
    governed, pg, role, arrow
):
    model = Model((("BOSS", "boss_id", PEOPLE),))
    await _holds(
        governed,
        pg,
        f"MATCH (z:People)-[:BOSS*]{arrow}(g:People) {_BOTH}",
        model,
        role,
        [
            [nodes[0], nodes[-1]]
            for nodes, _ in _trails(model, role, PEOPLE, PEOPLE, 1, 9, arrow == "-")
        ],
    )


#: Keys no other value of the rows is.
_TOLD = {
    "public.people": [
        {"id": 9001, "name": "Ann", "pet_id": 9101, "car_id": 9201, "boss_id": 9002},
        {"id": 9002, "name": "Bo", "pet_id": 9102, "car_id": 9201, "boss_id": 9002},
    ],
    "public.pets": [{"id": 9101, "name": "Rex"}, {"id": 9102, "name": "Mia"}],
    "public.cars": [{"id": 9201, "name": "Vw"}],
}


@pytest.mark.parametrize(
    ("walk", "keyless"),
    [
        ("(z:People)-[r*1..2]-(g:Pets)", frozenset()),
        ("(z:People)-[r*1..2]-(g:Pets)", frozenset({PETS})),
        ("(z:People)-[r:BOSS*1..3]->(g:People)", frozenset()),
        ("(z:People)-[r:BOSS*]->(g:People)", frozenset()),
        ("(z:People)-[r*1..2]->(g)", frozenset()),
    ],
)
async def test_a_node_and_a_relationship_of_a_walk_show_no_masked_key(governed, pg, walk, keyless):
    """In none of the places their values name it: a node's id and properties, a relationship's
    identity, start and end."""
    model = _APART._replace(keyless=keyless)
    for returned in ("p", "r", "nodes(p) AS n", "relationships(p) AS n", "z, g"):
        query = f"MATCH p = {walk} RETURN {returned}"
        shown = {}
        for role in ("full", "keys masked"):
            statement = _in_one_database(await governed(query, model, role))
            shown[role] = [
                [str(row) for row in rows]
                for rows in (pg.answer(statement, _TOLD), _on_duckdb(statement, _TOLD))
            ]
        for full, masked in zip(shown["full"], shown["keys masked"]):
            assert len(full) == len(masked) > 0
            assert all(re.search(r"9[012]0\d", row) for row in full)
            assert not [row for row in masked if re.search(r"9[012]0\d", row)]


_CARRIED = ["__s0", "__k0", "__hops", "__trail", "__on_id", "__on_pet_id"]


@pytest.mark.parametrize("keyless", [frozenset(), frozenset({PETS})])
@pytest.mark.parametrize("walk", ["(z:People)-[*1..2]->(g)", "(z:People)-[*1..2]-(g:Pets)"])
@pytest.mark.parametrize("column", _CARRIED)
async def test_no_statement_reads_the_key_a_walk_is_joined_by(governed, pg, column, walk, keyless):
    """The columns that carry it are the compiler's: a node has no property of their name, and
    each path is answered all the same."""
    model = _APART._replace(keyless=keyless)
    end, either_way = (PETS, True) if "g:Pets" in walk else (None, False)
    paths = len(list(_trails(model, "keys masked", PEOPLE, end, 1, 2, either_way)))
    try:
        ran = await governed(f"MATCH {walk} RETURN g.`{column}` AS k", model, "keys masked")
    except (GovernanceRefused, ValueError):
        return
    for rows in (pg.answer(_in_one_database(ran), _HELD), _on_duckdb(_in_one_database(ran), _HELD)):
        assert [row[0] for row in rows] == [None] * paths


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize(
    ("other", "read_as"),
    [
        ("(z)-[:BOSS]->(c:People)", (PEOPLE, PEOPLE, 1, 1, False)),
        ("(z)-[:OWNS]-(c:Pets)", (PEOPLE, PETS, 1, 1, True)),
        ("(z)-[:BOSS|OWNS*1..2]-(c:People)", (PEOPLE, PEOPLE, 1, 2, True)),
    ],
    ids=["a hop", "a hop either way", "a walk"],
)
@pytest.mark.parametrize("optional", [False, True], ids=["match", "optional match"])
@pytest.mark.parametrize("walk_first", [True, False], ids=["walk first", "walk last"])
async def test_a_walk_is_apart_from_a_pattern_taken_either_way_or_not_at_all(
    governed, pg, role, other, read_as, optional, walk_first
):
    names = _names(role)
    expected = []
    for start in (node for node in names if node[0] == PEOPLE):
        found = [
            [names[start], names[nodes[-1]], names[more[-1]]]
            for nodes, taken in _paths(_APART, role, PEOPLE, PETS, 1, 2, True)
            for more, also in _paths(_APART, role, *read_as)
            if start == nodes[0] == more[0]
            and all(edge[0] in other for edge in also)
            and not any(edge in taken for edge in also)
        ]
        expected += found or ([[names[start], None, None]] if optional else [])
    walk = "(z)-[*1..2]-(g:Pets)"
    first, last = (walk, other) if walk_first else (other, walk)
    match = f"MATCH (z:People) {'OPTIONAL ' if optional else ''}MATCH {first}, {last}"
    asked = "RETURN z.name AS z, g.name AS g, c.name AS c"
    await _holds(governed, pg, f"{match} {asked}", _APART, role, expected)


@pytest.mark.parametrize("role", _ROLES)
async def test_the_walk_from_a_keyless_start_that_has_no_route_answers_nothing(governed, pg, role):
    """Pets registers no key, so the walk starts from its other end, where BOSS leads to people
    alone."""
    model = _APART._replace(keyless=frozenset({PETS}))
    for bounds in ("0..3", "1..3"):
        walk = f"(g:Pets)-[:DRIVES|BOSS*{bounds}]-(z:Cars)"
        await _holds(governed, pg, f"MATCH {walk} {_BOTH}", model, role, [])


@pytest.mark.parametrize("role", ["full", "part of the rows"])
async def test_a_walk_whose_type_leaves_no_node_of_its_start_is_the_start_alone(governed, pg, role):
    """Pets registers no key, and DRIVES is of people and cars. With a greatest number the walk is
    refused by name, as every one from a keyless start to an end of any type is. Not held here to
    the role that reads the key masked, which gets no row: the end is told to be the start by its
    masked id, and the guard relates no row to itself by a key its table does not register."""
    model = _APART._replace(keyless=frozenset({PETS}))
    pets = [name for (table, _), name in _names(role).items() if table == PETS]
    walk = "(z:Pets)-[:DRIVES*0..]-(g)"
    await _holds(governed, pg, f"MATCH {walk} {_BOTH}", model, role, [[p, p] for p in pets])
    with pytest.raises(GovernanceRefused):
        await governed(f"MATCH (z:Pets)-[:DRIVES*0..2]-(g) {_BOTH}", model, role)


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize("most", [1, 2, 3])
async def test_a_walk_from_a_keyless_start_takes_its_last_hop(governed, pg, role, most):
    """The relationships within reach of its start are not those within reach of the end it is
    walked from."""
    model = _APART._replace(keyless=frozenset({PEOPLE}))
    model = model._replace(links=model.links[:2])
    await _holds(
        governed,
        pg,
        f"MATCH (z:People)-[*1..{most}]-(g:Pets) {_BOTH}",
        model,
        role,
        [[nodes[0], nodes[-1]] for nodes, _ in _trails(model, role, PEOPLE, PETS, 1, most, True)],
    )


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize(
    "walk", ["[*1..2]-(g:Pets)", "[:BOSS*1..2]-(g:People)", "[:BOSS*]-(g:People)"]
)
async def test_a_relationship_of_a_node_to_itself_is_taken_once(governed, pg, role, walk):
    """Bo is his own boss: that relationship, taken either way, is one."""
    model = _APART if "Pets" in walk else Model((("BOSS", "boss_id", PEOPLE),))
    most = 2 if ".." in walk else 9
    end = PETS if "Pets" in walk else PEOPLE
    trails = list(_trails(model, role, PEOPLE, end, 1, most, True))
    await _holds(
        governed,
        pg,
        f"MATCH (z:People)-{walk} {_BOTH}",
        model,
        role,
        [[nodes[0], nodes[-1]] for nodes, _ in trails],
    )


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize(
    ("model", "walk"),
    [
        (_NO_CYCLE, "(z:Pets)-[*]-(g:Cars)"),
        (_ONE_NAME, "(z:Pets)-[*]-(g:Cars)"),
        (_NO_CYCLE, "(z:People)-[*]->(g)"),
        (_APART, "(z:People)-[*2..]->(g:Pets)"),
    ],
)
async def test_a_walk_with_no_bound_answers_every_path_its_rows_hold(
    governed, pg, role, model, walk
):
    start, end = (PETS, CARS) if "z:Pets" in walk else (PEOPLE, PETS if "g:Pets" in walk else None)
    least = 2 if "2.." in walk else 1
    trails = list(_trails(model, role, start, end, least, 99, "->" not in walk))
    # Two hops lead to a pet by way of Bo alone, whose pet the role with part of the rows lacks.
    assert trails or (role == "part of the rows" and least == 2)
    await _holds(
        governed,
        pg,
        f"MATCH {walk} {_BOTH}",
        model,
        role,
        [[nodes[0], nodes[-1]] for nodes, _ in trails],
    )


#: Bosses in a chain longer than the hops a walk is written out for.
_CHAIN = [(n, f"p{n}", 1, 1, n + 1) for n in range(1, 40)]


@pytest.mark.parametrize(
    ("people", "walk"),
    [
        (_CHAIN, "(z:People)-[*]->(g:Pets)"),
        # Taken either way, the three people's nine relationships lead on for longer than is written.
        (_ROWS[PEOPLE], "(z:People)-[*]-(g:Pets)"),
    ],
)
async def test_a_walk_with_no_bound_that_goes_on_past_what_is_written_says_so(
    governed, pg, people, walk
):
    """Never an answer that leaves some of the paths out."""
    held = {**_HELD, "public.people": [dict(zip(_COLUMNS[PEOPLE][1], row)) for row in people]}
    ran = await governed(f"MATCH {walk} {_BOTH}", _APART, "full")
    names = [item.alias_or_name for item in ran.governed_tree.selects]
    statement = _in_one_database(ran)
    for rows in (pg.answer(statement, held), _on_duckdb(statement, held)):
        assert any(dict(zip(names, row))["__cut"] for row in rows)


@pytest.mark.parametrize("role", _ROLES)
async def test_the_relationships_of_an_optional_walk_that_has_no_route_are_null(governed, pg, role):
    people = [name for (t, _), name in _names(role).items() if t == PEOPLE]
    await _holds(
        governed,
        pg,
        "MATCH (z:People) OPTIONAL MATCH (z)-[r:OWNS*2..2]->(g:People) "
        "RETURN z.name AS z, r IS NULL AS n, size(r) AS s",
        _APART,
        role,
        [[name, True, None] for name in people],
    )


@pytest.mark.parametrize("role", _ROLES)
async def test_the_relationships_of_an_optional_walk_are_null_only_where_it_found_none(
    governed, pg, role
):
    """A key the role reads masked, null for every row, is no sign that nothing matched."""
    found = {nodes[0] for nodes, _ in _trails(_NO_CYCLE, role, PEOPLE, PETS, 1, 1, False)}
    people = [name for (table, _), name in _names(role).items() if table == PEOPLE]
    for name in ("r", "p"):
        await _holds(
            governed,
            pg,
            "MATCH (z:People) OPTIONAL MATCH p = (z)-[r:OWNS*1..1]->(g:Pets) "
            f"RETURN z.name AS z, {name} IS NULL AS n",
            _NO_CYCLE,
            role,
            [[person, person not in found] for person in people],
        )


async def test_a_walk_over_more_relationships_than_are_written_out_is_refused_soon(
    governed, monkeypatch
):
    """What refuses it is judged on a few of its hops, whatever their number: reading all 300 took
    the guard many times what the most that are written out do, and ran past Python's recursion
    limit."""
    links = 300
    columns = {**_COLUMNS, PEOPLE: ("people", ["id", "name", *(f"r{n}" for n in range(links))])}
    model = Model(tuple((f"R{n}", f"r{n}", PETS) for n in range(links)))
    read: list[int] = []
    judge = join_guard._unrelated_tables

    def judged(tree, *rules):
        read.append(sum(1 for _ in tree.find_all(exp.Select)))
        return judge(tree, *rules)

    monkeypatch.setattr(join_guard, "_unrelated_tables", judged)
    with pytest.raises(GovernanceRefused) as refused:
        await governed(f"MATCH (z:People)-[*1..2]-(g:Pets) {_BOTH}", model, "full", columns)
    said = refused.value.violations[0]
    assert said.code == "V002"
    assert f"at most {MOST_TAKEN} relationships" in said.message
    assert read
    assert max(read) < 3 * join_guard._JUDGED_FIRST


#: OWNS alone leads from people to pets, by one foreign key: each path to a pet is its one hop.
_ONE_LINK = Model((("OWNS", "pet_id", PETS),))
#: Two foreign keys from people to pets, each a relationship of its own.
_TWO_LINKS = Model((("OWNS", "pet_id", PETS), ("WALKS", "car_id", PETS)))


def _or_none(
    model: Model, role: str, start: int, end: int, most: int, start_held=lambda _: True
) -> list[list]:
    """Each node of ``start`` with the end of each of its walks to ``end``, or with null where it
    has none or ``start_held`` does not hold of its name."""
    trails = [nodes for nodes, _ in _trails(model, role, start, end, 1, most, True)]
    rows = [[nodes[0], nodes[-1]] for nodes in trails if start_held(nodes[0])]
    found = {name for name, _ in rows}
    names = [name for (table, _), name in _names(role).items() if table == start]
    return rows + [[name, None] for name in names if name not in found]


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize(
    ("condition", "held"),
    [
        ("z.name = 'Ann'", lambda name: name == "Ann"),
        ("z.name IN ['Ann', 'Bo']", lambda name: name in ("Ann", "Bo")),
        ("z.name IS NOT NULL", lambda _: True),
        ("NOT z.name = 'Ann'", lambda name: name != "Ann"),
    ],
)
@pytest.mark.parametrize(
    ("model", "walk", "most"),
    [
        (_ONE_LINK, "[:OWNS*1..2]", 1),
        (_ONE_LINK, "[:OWNS*1..1]", 1),
        (_ONE_LINK, "[:OWNS*]", 1),
        (_APART, "[*1..2]", 2),  # one written out hop by hop
    ],
)
async def test_an_optional_walk_with_a_condition_on_its_start(
    governed, pg, role, model, walk, most, condition, held
):
    """The condition is on the start's row, which the walk's end is no pairing of (V002)."""
    expected = _or_none(model, role, PEOPLE, PETS, most, held)
    for path in ("", "p = "):
        query = (
            f"MATCH (z:People) OPTIONAL MATCH {path}(z)-{walk}-(g:Pets) WHERE {condition} {_BOTH}"
        )
        await _holds(governed, pg, query, model, role, expected)


@pytest.mark.parametrize("role", _ROLES)
async def test_an_optional_walk_with_a_condition_on_each_end(governed, pg, role):
    rows = [["Ann", "Rex"], ["Bo", None], ["Cy", None]]
    await _holds(
        governed,
        pg,
        "MATCH (z:People) OPTIONAL MATCH (z)-[:OWNS*1..2]-(g:Pets) "
        f"WHERE z.name = 'Ann' AND g.name = 'Rex' {_BOTH}",
        _ONE_LINK,
        role,
        [row for row in rows if row[0] in _names(role).values()],
    )


@pytest.mark.parametrize("role", ["full", "part of the rows"])
@pytest.mark.parametrize("bounds", ["*1..2", "*1..1", "*"])
@pytest.mark.parametrize("walk", ["(z:People)-[:OWNS{}]-(g:Pets)", "(z:Pets)-[:OWNS{}]-(g:People)"])
async def test_a_walk_in_a_call_is_answered(governed, pg, role, bounds, walk):
    """DuckDB fails on this walk's relations inside a CALL's body. Not held here to the role that
    reads the start's key masked, which is refused by name (V005): the CALL's own condition ties
    the walk to the start it was given by that key."""
    start, end = (PEOPLE, PETS) if "z:People" in walk else (PETS, PEOPLE)
    label = "People" if start == PEOPLE else "Pets"
    body = walk.format(bounds).replace(f"(z:{label})", "(z)")
    await _holds(
        governed,
        pg,
        f"MATCH (z:{label}) CALL {{ WITH z MATCH {body} RETURN g.name AS x }} "
        "RETURN z.name AS a, x",
        _ONE_LINK,
        role,
        [[nodes[0], nodes[-1]] for nodes, _ in _trails(_ONE_LINK, role, start, end, 1, 2, True)],
    )


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize(
    ("model", "bounds"),
    [
        (_ONE_LINK, "*1..1"),
        (_ONE_LINK, "*1..2"),
        (_ONE_LINK, "*"),
        (_TWO_LINKS, "*1..1"),
        (_TWO_LINKS, "*1..2"),
    ],
)
async def test_a_walk_from_a_keyless_start_whose_routes_are_every_path(
    governed, pg, role, bounds, model
):
    """The start is read once, joined along each route, so no key of it is compared."""
    model = model._replace(keyless=frozenset({PEOPLE}))
    walk = f"(z)-[{bounds}]-(g:Pets)"
    found = _or_none(model, role, PEOPLE, PETS, 2)
    await _holds(
        governed, pg, f"MATCH (z:People) OPTIONAL MATCH {walk} {_BOTH}", model, role, found
    )
    await _holds(
        governed,
        pg,
        f"MATCH (z:People) MATCH {walk} {_BOTH}",
        model,
        role,
        [row for row in found if row[1] is not None],
    )


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize("bounds", ["*1..2", "*2.."])
async def test_a_walk_from_a_keyless_start_that_reaches_no_end_is_null(governed, pg, role, bounds):
    """BOSS is of people alone, whatever keys the tables register."""
    model = _APART._replace(keyless=frozenset({PEOPLE, PETS}))
    people = [name for (table, _), name in _names(role).items() if table == PEOPLE]
    walk = f"(z)-[:BOSS{bounds}]-(g:Pets)"
    await _holds(
        governed,
        pg,
        f"MATCH (z:People) OPTIONAL MATCH {walk} {_BOTH}",
        model,
        role,
        [[name, None] for name in people],
    )


#: A table no relationship reaches, beside the three of the model.
_WITH_SALARIES = {**_COLUMNS, 4: ("salaries", ["id", "person", "amount"])}
#: What each people row's salary row reads as, were it a walk that took no relationship.
_SALARY_TRAIL = (
    "(SELECT s.amount, '|People>People:BOSS:' || CAST(s.person AS VARCHAR) || '>1||"
    "People>People:BOSS:' || CAST(s.person AS VARCHAR) || '>2|' AS trail "
    "FROM public.salaries AS s) AS t"
)
_PET_CHECKED = (
    "NOT EXISTS (SELECT 1 FROM public.pets AS _nxt WHERE _nxt.id = {of}.pet_id AND {check})"
)
_SAME_PERSON = (
    "EXISTS (SELECT 1 FROM public.people AS mid WHERE mid.id = _cur.id AND " + _PET_CHECKED + ")"
)
_NAMES = "(SELECT STRING_AGG(_cur.name, ',') FROM public.people AS _cur WHERE {where})"
#: Statements that hold people to unrelated salaries by a walk's own check alone, the check in a
#: subquery a registered key ties to people.
_BY_THE_CHECK_ALONE = {
    "beside it": f"SELECT t.amount, _cur.name FROM public.people AS _cur, {_SALARY_TRAIL} "
    f"WHERE {_PET_CHECKED.format(of='_cur', check='{check}')}",
    "one level": f"SELECT t.amount, {_NAMES.format(where=_PET_CHECKED.format(of='_cur', check='{check}'))} "
    f"AS who FROM {_SALARY_TRAIL}",
    "two levels, tied to the outer": "SELECT t.amount, "
    f"{_NAMES.format(where=_SAME_PERSON.format(of='_cur', check='{check}'))} AS who "
    f"FROM {_SALARY_TRAIL}",
    "two levels, tied to the inner": "SELECT t.amount, "
    f"{_NAMES.format(where=_SAME_PERSON.format(of='mid', check='{check}'))} AS who "
    f"FROM {_SALARY_TRAIL}",
    "a lateral": f"SELECT t.amount, w.name FROM {_SALARY_TRAIL}, LATERAL (SELECT _cur.name "
    f"FROM public.people AS _cur WHERE {_PET_CHECKED.format(of='_cur', check='{check}')}) AS w",
}


@pytest.fixture
def after_a_walk(governed):
    """The one recorded check ``chosen`` picks once ``query`` has been governed."""

    async def _recorded(query: str, chosen, views=None) -> str:
        walk_checks._RECORDED.clear()
        await governed(query, _APART, "full", columns=_WITH_SALARIES, views=views)
        return next(check for check in walk_checks._RECORDED if chosen(check))

    return _recorded


@pytest.mark.parametrize("as_view", [False, True])
@pytest.mark.parametrize("shape", list(_BY_THE_CHECK_ALONE))
async def test_a_walks_check_stands_in_for_no_relationship_between_the_tables_it_reads(
    after_a_walk, shape, as_view
):
    from provisa.pgwire._pipeline import govern_statement

    views: dict[str, str] = {}
    check = await after_a_walk(
        "MATCH (z:People)-[:BOSS*1..2]->(g:People) RETURN z.name, g.name",
        lambda c: "_cur" in c and "_nxt" in c and " t.trail" in c,
        views,
    )
    text = _BY_THE_CHECK_ALONE[shape].format(check=check)
    if as_view:
        views["public.leak"] = text
        text = "SELECT * FROM public.leak"
    with pytest.raises(GovernanceRefused, match="combined with no condition relating them"):
        await govern_statement(text, "admin")


#: People beside their pets by the registered key, and by a walk's check as well.
_PEOPLE_AND_PETS = (
    "FROM (SELECT id, pet_id, name, id AS \"__hops\", '|' || name || '|' AS \"__trail\" "
    "FROM public.people) AS {few} JOIN (SELECT id, name, '|' || name || '|' AS \"__trail\" "
    "FROM public.pets) AS {many} ON {few}.pet_id = {many}.id AND ({check})"
)
_BY_A_NUMBER = {
    "one level": "SELECT {few}.name, {many}.name AS pet " + _PEOPLE_AND_PETS,
    "two levels": "SELECT p.name FROM public.people AS p WHERE EXISTS (SELECT 1 "
    + _PEOPLE_AND_PETS
    + " WHERE {few}.id = p.id)",
}


@pytest.mark.parametrize("as_view", [False, True])
@pytest.mark.parametrize("shape", list(_BY_A_NUMBER))
async def test_a_walks_check_with_another_number_is_refused_once_the_check_is_kept(
    after_a_walk, shape, as_view
):
    from provisa.pgwire._pipeline import govern_statement

    views: dict[str, str] = {}
    check = await after_a_walk(
        "MATCH (z:People)-[*1..2]-(g:Pets), (z)-[*1..2]-(c:Pets) RETURN g.name, c.name",
        lambda c: " OR " in c and '"__hops" < 1 ' in c,
        views,
    )
    (few,) = re.findall(r'(\w+)\."__hops" < 1 ', check)
    (many,) = set(re.findall(r'(\w+)\."__trail"', check)) - {few}

    def reading(view: str, said: str) -> str:
        text = _BY_A_NUMBER[shape].format(few=few, many=many, check=said)
        if as_view:
            views[f"public.{view}"] = text
            return f"SELECT v.name FROM public.{view} AS v"
        return text

    as_recorded = reading("recorded", check)
    another = reading("another", check.replace("< 1 ", "< 99 "))
    await govern_statement(as_recorded, "admin")
    with pytest.raises(GovernanceRefused, match="something other than an equality"):
        await govern_statement(another, "admin")


#: Patterns that share no node with what is before them: one hop, and walks.
_UNRELATED: dict[str, tuple[int, int | None, int, int, bool]] = {
    "(z:People)-[:BOSS]->(g:People)": (PEOPLE, PEOPLE, 1, 1, False),
    "(z:People)-[:BOSS*1..2]->(g:People)": (PEOPLE, PEOPLE, 1, 2, False),
    "(z:People)-[:OWNS*1..1]->(g:Pets)": (PEOPLE, PETS, 1, 1, False),
    **{walk: _WALKS[walk] for walk in ("(z:People)-[*1..2]-(g:Pets)", "(z:People)-[*1..2]->(g)")},
}
_THREE = "RETURN c.name AS c, z.name AS z, g.name AS g"


def _cars(role: str) -> list[str]:
    return [name for (table, _), name in _names(role).items() if table == CARS]


@pytest.mark.parametrize("role", _ROLES)
@pytest.mark.parametrize("between", ["MATCH", "OPTIONAL MATCH"])
@pytest.mark.parametrize("walk", _UNRELATED)
async def test_a_walk_beside_rows_it_shares_no_node_with(governed, pg, role, between, walk):
    """Every car the role sees beside every walk it sees, for a role that may relate tables
    outside the registered relationships; one held to them is refused it, as one hop is."""
    trails = list(_trails(_APART, role, *_UNRELATED[walk]))
    assert trails
    query = f"MATCH (c:Cars) {between} {walk} {_THREE}"
    beside = [[c, nodes[0], nodes[-1]] for c in _cars(role) for nodes, _ in trails]
    await _holds(governed, pg, query, _APART, role, beside, unheld=True)
    with pytest.raises(GovernanceRefused) as refused:
        await governed(query, _APART, role)
    assert {v.code for v in refused.value.violations} == {"V002"}


@pytest.mark.parametrize("role", _ROLES)
async def test_a_walk_an_optional_match_keeps_beside_no_row(governed, pg, role):
    """Where its WHERE keeps no walk beside a car, the car is beside none."""
    walk = "(z:People)-[:BOSS*1..2]->(g:People)"
    to_bo = [n for n, _ in _trails(_APART, role, *_UNRELATED[walk]) if n[-1] == "Bo"]
    assert to_bo
    await _holds(
        governed,
        pg,
        f"MATCH (c:Cars) OPTIONAL MATCH {walk} WHERE g.name = 'Bo' AND c.name = 'Vw' {_THREE}",
        _APART,
        role,
        [["Vw", n[0], "Bo"] for n in to_bo] + [[c, None, None] for c in _cars(role) if c != "Vw"],
        unheld=True,
    )
