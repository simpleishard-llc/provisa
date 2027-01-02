# Copyright (c) 2026 Kenneth Stott
# Canary: 0d9b1c52-7e0a-4b8e-a6b5-3f9f6f0c2d71
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A hop that names no type, from or to a node the statement already holds, answers a role that
reads the keys masked what it answers one that reads them plain, and what the hop answers where it
names its type; and shows no key (REQ-345, REQ-603, REQ-039). Statements go through the compiled
pipeline's own stage and run on PostgreSQL and DuckDB."""

# Requirements: REQ-345, REQ-603, REQ-039

from __future__ import annotations

import re
from collections import Counter

import duckdb
import pytest

from provisa.compiler.sql_validator import GovernanceRefused
from provisa.gql.translator_types import CypherTranslateError
from tests.governed_pg import Refused, governed_database
from tests.unit.test_cypher_relationship_compared_directly import (
    _in_one_database,
    _on_duckdb,
    governed_in,  # noqa: F401  # a fixture
)
from tests.unit.test_walks_for_each_role import (
    _APART,
    _TOLD,
    _answers,
    _holds,
    _paths,
    _names,
    PEOPLE,
    governed,  # noqa: F401  # a fixture
)


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_hops_from_a_held_masked_node")


@pytest.fixture(autouse=True)
def _org(bind_org):
    bind_org("org-a")


_ZC = "RETURN z.name AS z, c.name AS c"
_ZBC = "RETURN z.name AS z, b.name AS b, c.name AS c"
#: Each way a statement holds a node a hop of no type goes from, or to.
_HELD_BY = {
    "its own match": f"MATCH (z:People) MATCH (z)-[]->(c) {_ZC}",
    "its own match, either way": f"MATCH (z:People) MATCH (z)-[]-(c) {_ZC}",
    "its own match, backward": f"MATCH (z:Pets) MATCH (z)<-[]-(c) {_ZC}",
    "a hop": f"MATCH (z:People)-[:BOSS]->(b:People)-[]->(c) {_ZBC}",
    "a hop of the same match": f"MATCH (z:People)-[:BOSS]->(b:People), (z)-[]->(c) {_ZBC}",
    "no label": f"MATCH (z) MATCH (z)-[]->(c) {_ZC}",
    "no label, in a with": f"MATCH (z) WITH z MATCH (z)-[]->(c) {_ZC}",
    "an optional match": f"MATCH (z:People) OPTIONAL MATCH (z)-[]->(c) {_ZC}",
    "an optional match of no label": f"MATCH (z) OPTIONAL MATCH (z)-[]->(c) {_ZC}",
    "an optional match of no label, in a with": (
        f"MATCH (z) WITH z OPTIONAL MATCH (z)-[]->(c) {_ZC}"
    ),
    "both ends": f"MATCH (z:People), (c:Pets) MATCH (z)-[]->(c) {_ZC}",
    "a loop": "MATCH (z:People) MATCH (z)-[]->(z) RETURN z.name AS z",
    "a loop of no label": "MATCH (z)-[]->(z) RETURN z.name AS z",
    "a relationship held": f"MATCH (z:People)-[r:OWNS]->(b:Pets) MATCH (z)-[r]->(c) {_ZBC}",
    "a relationship held, of a label": (
        f"MATCH (z:People)-[r:OWNS]->(b:Pets) MATCH (z)-[r]->(c:Pets) {_ZBC}"
    ),
    "a walk": f"MATCH (z:People)-[*1..2]->(b:Pets) MATCH (z)-[]->(c) {_ZBC}",
    "a walk of the same match": f"MATCH (z:People)-[*1..2]->(b:Pets), (z)-[]->(c) {_ZBC}",
    "a walk to any node": f"MATCH (z:People)-[*1..2]->(b) MATCH (b)-[]->(c) {_ZBC}",
}


@pytest.mark.parametrize("query", _HELD_BY.values(), ids=_HELD_BY)
async def test_a_masked_key_hides_no_row(governed, pg, query):  # noqa: F811  # the fixture imported
    plain = _answers(pg, await governed(query, _APART, "full"))
    masked = _answers(pg, await governed(query, _APART, "keys masked"))
    assert plain[0] and plain[0] == plain[1]
    assert masked == plain


_TYPED = [
    ("MATCH (z:People) MATCH (z)-[:OWNS]->(c:Pets)", "OWNS"),
    ("MATCH (z:People) MATCH (z)-[:DRIVES]->(c:Cars)", "DRIVES"),
    ("MATCH (z:People) MATCH (z)-[:BOSS]->(c:People)", "BOSS"),
]


@pytest.mark.parametrize("role", ["full", "part of the rows", "keys masked"])
async def test_the_hop_answers_what_its_types_do(governed, pg, role):  # noqa: F811
    typed: Counter = Counter()
    for match, _ in _TYPED:
        typed += _answers(pg, await governed(f"{match} {_ZC}", _APART, role))[0]
    names = _names(role)
    hops = [
        [names[nodes[0]], names[nodes[1]]]
        for nodes, _ in _paths(_APART, role, PEOPLE, None, 1, 1, False)
    ]
    assert typed == Counter(repr(row) for row in hops)
    await _holds(governed, pg, f"MATCH (z:People) MATCH (z)-[]->(c) {_ZC}", _APART, role, hops)


_KEY = re.compile(r"9[012]0\d")
_RETURNED = {
    "the node held": "z",
    "the node reached": "c",
    "the relationship": "r",
    "the path": "p",
    "its nodes": "nodes(p) AS n",
}


@pytest.mark.parametrize("returned", _RETURNED.values(), ids=_RETURNED)
@pytest.mark.parametrize(
    "held",
    [
        "MATCH (z:People) MATCH p = (z)-[r]->(c)",
        "MATCH (z) MATCH p = (z)-[r]->(c)",
        "MATCH (z) WITH z MATCH p = (z)-[r]->(c)",
        "MATCH (:People)-[:BOSS]->(z:People) MATCH p = (z)-[r]->(c)",
    ],
    ids=["a label", "no label", "no label, in a with", "a hop's end"],
)
async def test_the_answer_shows_no_masked_key(governed, pg, held, returned):  # noqa: F811
    shown = {}
    for role in ("full", "keys masked"):
        statement = _in_one_database(await governed(f"{held} RETURN {returned}", _APART, role))
        shown[role] = [
            [str(row) for row in rows]
            for rows in (pg.answer(statement, _TOLD), _on_duckdb(statement, _TOLD))
        ]
    for full, masked in zip(shown["full"], shown["keys masked"]):
        assert len(full) == len(masked) > 0
        assert all(_KEY.search(row) for row in full)
        assert not [row for row in masked if _KEY.search(row)]


@pytest.mark.parametrize("role", ["full", "keys masked"])
async def test_the_keys_of_the_hops_ends_are_masked(governed, pg, role):  # noqa: F811
    query = "MATCH (z:People) MATCH (z)-[]->(c) RETURN z.id AS i, c.id AS j"
    statement = _in_one_database(await governed(query, _APART, role))
    for rows in (pg.answer(statement, _TOLD), _on_duckdb(statement, _TOLD)):
        assert len(rows) == 6
        assert all((v is None) == (role == "keys masked") for row in rows for v in row)


_NO_LABEL = {
    "a match": "MATCH (z) MATCH (z)-[]->(c)",
    "an optional match": "MATCH (z) OPTIONAL MATCH (z)-[]->(c)",
    "a with": "MATCH (z) WITH z MATCH (z)-[]->(c)",
    "a with after": "MATCH (z) MATCH (z)-[]->(c) WITH z, c",
    "a label": "MATCH (z:People) MATCH (z)-[]->(c)",
}
#: Each way a statement may read a property of ``z``, or keep the rows one is a key in.
_READS_OF = [
    "RETURN z.`{}` AS k",
    "RETURN z['{}'] AS k",
    "RETURN (z).`{}` AS k",
    "RETURN (z)['{}'] AS k",
    "RETURN z {{.`{}`}} AS k",
    "RETURN properties(z)['{}'] AS k",
    "RETURN properties(z).`{}` AS k",
    "RETURN max(z['{}']) AS k",
    "RETURN z.name AS n ORDER BY z['{}'] = 9001",
    "WITH z AS y RETURN y['{}'] AS k",
    "WITH z, '{}' AS n RETURN z[n] AS k",
    "WITH collect(z) AS l RETURN [x IN l | x['{}']] AS k",
    "WITH c, z['{}'] AS k RETURN k",
    "CALL {{ WITH z RETURN z['{}'] AS k }} RETURN k",
    "RETURN [(z)-[]->(d) | z['{}']] AS k",
    "WHERE z['{}'] = 9001 RETURN 'held ' + 9001 AS k",
    "WHERE (z)['{}'] = 9001 RETURN 'held ' + 9001 AS k",
    "WHERE EXISTS {{ MATCH (z)-[]->(d) WHERE z['{}'] = 9001 }} RETURN 'held ' + 9001 AS k",
    "WHERE EXISTS {{ MATCH (z)-[]->(d) WHERE z.`{}` = 9001 }} RETURN 'held ' + 9001 AS k",
]


@pytest.mark.parametrize("column", ["__key0", "__KEY0", "__all_rels_1_s__key0"])
@pytest.mark.parametrize("read", _READS_OF)
@pytest.mark.parametrize("match", _NO_LABEL.values(), ids=_NO_LABEL)
async def test_no_statement_reads_the_key_the_hop_is_joined_by(
    governed,  # noqa: F811
    pg,
    match,
    read,
    column,
):
    """The column that carries it is the compiler's: however a property of its name is read, it is
    refused, or null of every node."""
    try:
        ran = await governed(f"{match} {read.format(column)}", _APART, "keys masked")
    except (CypherTranslateError, GovernanceRefused, ValueError, NotImplementedError):
        return
    statement = _in_one_database(ran)
    for answer, refused in ((pg.answer, Refused), (_on_duckdb, duckdb.Error)):
        try:
            rows = answer(statement, _TOLD)
        except refused:
            continue
        assert not [row for row in rows if _KEY.search(str(row))], statement


@pytest.mark.parametrize("read", ["z.name", "z['name']"])
async def test_a_property_is_read_by_its_name_however_it_is_written(governed, pg, read):  # noqa: F811
    for match in ("MATCH (z) MATCH (z)-[]->(c)", "MATCH (z) WITH z MATCH (z)-[]->(c)"):
        statement = _in_one_database(
            await governed(f"{match} RETURN {read} AS n", _APART, "keys masked")
        )
        for rows in (pg.answer(statement, _TOLD), _on_duckdb(statement, _TOLD)):
            assert Counter(row[0] for row in rows) == {"Ann": 3, "Bo": 3}


async def test_the_node_reached_has_no_property_of_that_name(governed, pg):  # noqa: F811
    query = "MATCH (z:People) MATCH (z)-[]->(c) RETURN c.`__key0` AS k, z.`__key0` AS l"
    statement = _in_one_database(await governed(query, _APART, "keys masked"))
    for rows in (pg.answer(statement, _TOLD), _on_duckdb(statement, _TOLD)):
        assert [tuple(row) for row in rows] == [(None, None)] * 6


_WALKS = {
    "to any node": "MATCH (z:People)-[*1..2]->(g)",
    "to a label": "MATCH (z:People)-[*1..2]->(g:Pets)",
    "to a label, either way": "MATCH (z:People)-[*1..2]-(g:Pets)",
    "of one type": "MATCH (z:People)-[:BOSS*1..2]->(g:People)",
    "of no bound": "MATCH (z:People)-[:BOSS*]->(g:People)",
    "of a path": "MATCH p = (z:People)-[*1..2]->(g)",
    "of a relationship read": "MATCH (z:People)-[r*1..2]->(g) WITH z, g, r",
    "from any node": "MATCH (z)-[*1..2]->(g:Pets)",
    "between any nodes": "MATCH (z)-[*1..2]->(g)",
    "an optional one": "MATCH (z:People) OPTIONAL MATCH (z)-[*1..2]->(g) WITH z, g",
    "in a with": "MATCH (z:People)-[*1..2]->(g) WITH z, g",
}
#: Each way a statement may read a property of an end of a walk, or keep the rows one is a key in.
_READS_OF_AN_END = [
    "RETURN {v}.`{k}` AS k",
    "RETURN {v}['{k}'] AS k",
    "RETURN ({v}).`{k}` AS k",
    "RETURN (({v})).`{k}` AS k",
    "RETURN ({v})['{k}'] AS k",
    "RETURN {v} {{.`{k}`}} AS k",
    "RETURN properties({v}).`{k}` AS k",
    "RETURN properties(({v})).`{k}` AS k",
    "RETURN (properties({v})).`{k}` AS k",
    "RETURN max(({v}).`{k}`) AS k",
    "RETURN collect(({v}).`{k}`) AS k",
    "RETURN toString(({v}).`{k}`) AS k",
    "RETURN coalesce({v}, {v}).`{k}` AS k",
    "RETURN head([{v}]).`{k}` AS k",
    "RETURN head(collect({v})).`{k}` AS k",
    "RETURN [{v}][0].`{k}` AS k",
    "RETURN (CASE WHEN true THEN {v} END).`{k}` AS k",
    "RETURN {{a: {v}}}.a.`{k}` AS k",
    "RETURN {v}.name.`{k}` AS k",
    "RETURN ({v}.name).`{k}` AS k",
    "RETURN {v}.name AS n ORDER BY ({v}).`{k}` = 9001",
    "WITH {v} AS y RETURN (y).`{k}` AS k",
    "WITH {v}, '{k}' AS n RETURN ({v})[n] AS k",
    "WITH ({v}).`{k}` AS k RETURN k",
    "WITH ({v}) AS y RETURN y.`{k}` AS k",
    "WITH collect({v}) AS l RETURN [x IN l | (x).`{k}`] AS k",
    "UNWIND [({v}).`{k}`] AS k RETURN k",
    "CALL {{ WITH {v} RETURN ({v}).`{k}` AS k }} RETURN k",
    "WHERE ({v}).`{k}` > 9000 RETURN 'held ' + 9001 AS k",
    "WHERE ({v}).`{k}` IS NOT NULL RETURN 'held ' + 9001 AS k",
    "WHERE EXISTS {{ MATCH ({v})-[]->(d) WHERE ({v}).`{k}` > 9000 }} RETURN 'held ' + 9001 AS k",
    "RETURN {v}.`{k}` AS a, coalesce({v}, {v}).`{k}_` AS k",
    "RETURN ({v}).`{k}` AS a, ({v}).`{k}_` AS k",
]
_WALKED_BY = [
    "__s0",
    "__k0",
    "__S0",
    "__K0",
    "__trail",
    "__TRAIL",
    "__on_id",
    "__on_pet_id",
    "__key0",
]


#: Every read of two walks, and the plain ones of every walk.
_READ_OF_WALKS = [
    (walk, read)
    for name, walk in _WALKS.items()
    for read in _READS_OF_AN_END
    if name in ("to any node", "to a label") or read in _READS_OF_AN_END[2:5]
]


@pytest.mark.parametrize(
    "keyless", [frozenset(), frozenset({2})], ids=["keys", "a table of no key"]
)
@pytest.mark.parametrize("end", ["z", "g"])
@pytest.mark.parametrize(("walk", "read"), _READ_OF_WALKS)
async def test_no_statement_reads_the_key_a_walk_is_joined_by(
    governed,  # noqa: F811
    pg,
    walk,
    read,
    end,
    keyless,
):
    """The columns a walk carries are the compiler's: however a property of one's name is read of
    either end, it is refused, or null of every node."""
    shown = {}
    for column in _WALKED_BY:
        query = f"{walk} {read.format(v=end, k=column)}"
        try:
            ran = await governed(query, _APART._replace(keyless=keyless), "keys masked")
        except (CypherTranslateError, GovernanceRefused, ValueError, NotImplementedError):
            continue
        statement = _in_one_database(ran)
        for answer, refused in ((pg.answer, Refused), (_on_duckdb, duckdb.Error)):
            try:
                rows = answer(statement, _TOLD)
            except refused:
                continue
            held = [row for row in rows if _KEY.search(str(row))]
            if held:
                shown[query, answer.__name__] = held[0]
    assert not shown


@pytest.mark.parametrize("role", ["full", "keys masked"])
@pytest.mark.parametrize("end", ["z", "g"])
@pytest.mark.parametrize("walk", [w for name, w in _WALKS.items() if name != "between any nodes"])
async def test_a_property_of_a_bracketed_end_is_the_ends(governed, pg, walk, end, role):  # noqa: F811
    """(z).k is z.k, whether the node has a label or none."""
    for name in ("name", "id"):
        shown = []
        for read in (f"{end}.{name}", f"({end}).{name}", f"(({end})).{name}"):
            statement = _in_one_database(await governed(f"{walk} RETURN {read} AS k", _APART, role))
            shown.append(
                [
                    Counter(row[0] for row in rows)
                    for rows in (pg.answer(statement, _TOLD), _on_duckdb(statement, _TOLD))
                ]
            )
        assert shown[0][0] and shown[0] == shown[1] == shown[2]
        assert shown[0][0] == shown[0][1]
        if name == "id":
            assert (set(shown[0][0]) == {None}) == (role == "keys masked")


#: Each way a statement reads an end in brackets, and the same read without them.
_BRACKETED = [
    ("RETURN ({v}) AS k", "RETURN {v} AS k"),
    ("RETURN DISTINCT ({v}) AS k", "RETURN DISTINCT {v} AS k"),
    ("RETURN [({v})] AS k", "RETURN [{v}] AS k"),
    ("RETURN {{a: ({v})}} AS k", "RETURN {{a: {v}}} AS k"),
    ("RETURN collect(({v})) AS k", "RETURN collect({v}) AS k"),
    ("RETURN properties(({v})) AS k", "RETURN properties({v}) AS k"),
    ("RETURN properties(({v})).id AS k", "RETURN properties({v}).id AS k"),
    ("RETURN ({v})['id'] AS k", "RETURN {v}['id'] AS k"),
    ("RETURN ({v})['name'] AS k", "RETURN {v}['name'] AS k"),
    ("RETURN ({v}) {{.id, .name}} AS k", "RETURN {v} {{.id, .name}} AS k"),
    ("WITH ({v}) AS y RETURN y AS k", "WITH {v} AS y RETURN y AS k"),
    ("WITH ({v}) AS y RETURN y.id AS k", "WITH {v} AS y RETURN y.id AS k"),
    ("WITH ({v}) AS y WITH y AS x RETURN x AS k", "WITH {v} AS y WITH y AS x RETURN x AS k"),
    ("WITH {v}, 'id' AS n RETURN ({v})[n] AS k", "WITH {v}, 'id' AS n RETURN {v}[n] AS k"),
    ("UNWIND [({v})] AS y RETURN y AS k", "UNWIND [{v}] AS y RETURN y AS k"),
]


@pytest.mark.parametrize(
    "keyless", [frozenset(), frozenset({2})], ids=["keys", "a table of no key"]
)
@pytest.mark.parametrize("end", ["z", "g"])
@pytest.mark.parametrize(("bracketed", "plain"), _BRACKETED)
@pytest.mark.parametrize(
    "walk", [_WALKS[n] for n in ("to any node", "to a label", "from any node", "an optional one")]
)
async def test_an_end_in_brackets_is_the_end(governed, pg, walk, bracketed, plain, end, keyless):  # noqa: F811
    """Each read of it answers what the read without brackets does, or is refused as that is; and
    shows a role that reads the keys masked none of them."""

    async def answered(read: str, role: str) -> list[Counter | None]:
        query = f"{walk} {read.format(v=end)}"
        try:
            ran = await governed(query, _APART._replace(keyless=keyless), role)
        except (CypherTranslateError, GovernanceRefused, ValueError, NotImplementedError):
            return [None, None]
        out: list[Counter | None] = []
        for answer, refused in ((pg.answer, Refused), (_on_duckdb, duckdb.Error)):
            try:
                rows = answer(_in_one_database(ran), _TOLD)
                # collect() gives its items in no order.
                shown = [sorted(map(str, r[0])) if isinstance(r[0], list) else r for r in rows]
                out.append(Counter(map(str, shown)))
            except refused:
                out.append(None)
        return out

    full, masked = await answered(bracketed, "full"), await answered(bracketed, "keys masked")
    if not (keyless or bracketed.startswith(("UNWIND", "RETURN DISTINCT"))):
        assert None not in [*full, *masked]
    assert full == await answered(plain, "full")
    assert masked == await answered(plain, "keys masked")
    assert not [row for rows in masked if rows for row in rows if _KEY.search(row)]
