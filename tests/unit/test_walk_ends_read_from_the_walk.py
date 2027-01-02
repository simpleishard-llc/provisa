# Copyright (c) 2027 Kenneth Stott
# Canary: 6a0c4e1b-58d7-4f3e-9b26-d17f0a83c5e2
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The two ends of a walk, read for their keys alone, are read from the walk (REQ-345, REQ-603):
only where a foreign key its source enforces says each end is there, and the role reads every row
of its table, its key as it is stored and nothing else of it.

Each statement is planned for its role as a client's is, over people and whom they know, and its
text is run on PostgreSQL and on DuckDB beside the one sent where nothing is known of the tables."""

# Requirements: REQ-345, REQ-348, REQ-603, REQ-039, REQ-2404

from __future__ import annotations

import sys
import uuid
from collections import Counter
from unittest.mock import AsyncMock

import duckdb
import psycopg
import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.params import entry_statement
from provisa.compiler.rls import RLSContext, as_rule
from provisa.compiler.schema_gen import SchemaInput
from provisa.compiler.sql_validator import GovernanceRefused
from provisa.core.source_indexes import Reference, SourceIndexes, TableValues
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler.key_only_nodes import without_key_only_nodes
from provisa.transpiler.router import Route
from tests.unit.test_cypher_relationship_compared_directly import _translated_in
from tests.unit.test_key_only_node_unread import _known, _plan_of, _sent_text, _state

pytestmark = pytest.mark.unit

PEOPLE, KNOWS = 1, 2
_COLUMNS = {PEOPLE: ("people", ["id", "name"]), KNOWS: ("knows", ["src_id", "dst_id"])}
#: A two-way pair, a cycle of three, a loop, a link there twice, and a person nobody knows.
_LINKS = [(1, 2), (2, 1), (2, 3), (3, 1), (3, 3), (3, 4), (4, 5), (5, 6), (1, 2), (7, 1)]
_NAMES = {n: f"p{n}" for n in range(1, 9)}

_TABLES_DDL = (
    "CREATE TABLE public.people (id int PRIMARY KEY, name text);"
    "CREATE TABLE public.knows (src_id int{0}, dst_id int{0});"
)
_ROWS_DDL = (
    f"INSERT INTO public.people VALUES {', '.join(f'({n}, {name!r})' for n, name in _NAMES.items())};"
    f"INSERT INTO public.knows VALUES {', '.join(map(str, _LINKS))};"
)
_KEYS_DDL = (
    "ALTER TABLE public.knows ADD CONSTRAINT src FOREIGN KEY (src_id) REFERENCES public.people;"
    "ALTER TABLE public.knows ADD CONSTRAINT dst FOREIGN KEY (dst_id) REFERENCES public.people;"
)


@pytest.fixture
def source(embedded_postgres):
    name = f"walk_ends_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(embedded_postgres.dsn(), autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name}")  # pyright: ignore[reportArgumentType]
        with psycopg.connect(embedded_postgres.dsn(), dbname=name, autocommit=True) as con:
            con.execute(_TABLES_DDL.format(" NOT NULL") + _ROWS_DDL + _KEYS_DDL)  # pyright: ignore[reportArgumentType]
            yield con
        admin.execute(f"DROP DATABASE {name} WITH (FORCE)")  # pyright: ignore[reportArgumentType]


@pytest.fixture(autouse=True)
def _org(bind_org):
    bind_org("org-a")


def _tables(hidden: str | None = None) -> list[dict]:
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
                    "visible_to": ["ruled"] if f"{name}.{c}" == hidden else ["admin", "ruled"],
                    "is_primary_key": c == "id",
                }
                for c in columns
            ],
            "write_ops": [],
            "write_returns_rows": False,
            "write_refused_forms": [],
        }
        for table, (name, columns) in _COLUMNS.items()
    ]


def _context(tables: list[dict]):
    return build_context(
        SchemaInput(
            tables=tables,
            relationships=[
                {
                    "id": 1,
                    "source_table_id": PEOPLE,
                    "target_table_id": PEOPLE,
                    "source_column": "id",
                    "target_column": "id",
                    "cardinality": "many-to-many",
                    "alias": "KNOWS",
                    "graphql_alias": "knows",
                    "via_table_id": KNOWS,
                    "via_source_column": "src_id",
                    "via_target_column": "dst_id",
                    "via_label_source": "fixed",
                }
            ],
            column_types={
                table: [
                    ColumnMetadata(
                        column_name=c,
                        data_type="varchar" if c == "name" else "integer",
                        is_nullable=True,
                    )
                    for c in columns
                ]
                for table, (_, columns) in _COLUMNS.items()
            },
            naming_rules=[],
            role={"id": "admin", "capabilities": ["query_development"], "domain_access": ["*"]},
            domains=[{"id": "shop", "description": "Shop"}],
        )
    )


def _texts(
    monkeypatch, source, query: str, *, hidden=None, of_role=True, **governance
) -> tuple[str, str]:
    """``query`` as its source is sent it for admin with nothing known of the tables, and with what
    the source says of them."""
    import provisa.api.app as app_mod

    tables = _tables(hidden)
    context = _context(tables if of_role else _tables())
    state = _state(("f",), **governance)
    state.tables = tables
    state.contexts = dict.fromkeys(state.contexts, context)
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    statement = entry_statement(_translated_in(context, tables, query), [])
    texts = []
    for turn, known in enumerate(({}, _known(source)), 1):
        state.source_indexes = SourceIndexes(values={"pg": known}, turns={"pg": turn})
        plan = _plan_of(state, "admin", statement)
        assert plan.route is Route.DIRECT, plan.route_reason
        assert PEOPLE in plan.table_ids  # what the role read, whichever tables the source reads
        texts.append(_sent_text(plan))
    return texts[0], texts[1]


def _looked_up(text: str) -> int:
    """How many times the statement looks people up beside the walk, not within it."""
    tree = sqlglot.parse_one(text, read="postgres")
    (with_,) = tree.find_all(exp.With)
    within = {id(t) for t in with_.find_all(exp.Table)}
    return sum(t.name == "people" and id(t) not in within for t in tree.find_all(exp.Table))


def _on_postgres(source, text: str) -> Counter:
    return Counter(map(repr, source.execute(text).fetchall()))


def _on_duckdb(source, text: str) -> Counter:
    """What ``text`` answers of the same rows on DuckDB."""
    with duckdb.connect() as con:
        con.execute("CREATE SCHEMA IF NOT EXISTS public")
        for table, types in (("people", "id INT, name TEXT"), ("knows", "src_id INT, dst_id INT")):
            con.execute(f"CREATE TABLE public.{table} ({types})")
            con.executemany(
                f"INSERT INTO public.{table} VALUES (?, ?)",
                source.execute(f"SELECT * FROM public.{table}").fetchall(),
            )
        return Counter(
            map(repr, con.execute(sqlglot.transpile(text, "postgres", "duckdb")[0]).fetchall())
        )


def _same_rows(source, every: str, sent: str) -> Counter:
    answer = _on_postgres(source, every)
    assert _on_postgres(source, sent) == answer, sent
    assert _on_duckdb(source, every) == answer
    assert _on_duckdb(source, sent) == answer
    return answer


def _plan_reads(source, text: str) -> set[str]:
    """The tables PostgreSQL's plan for ``text`` reads."""
    ((plan,),) = source.execute(f"EXPLAIN (FORMAT JSON) {text}").fetchall()
    found, left = set(), [plan[0]["Plan"]]
    while left:
        node = left.pop()
        found |= {node["Relation Name"]} if "Relation Name" in node else set()
        left += node.get("Plans", [])
    return found


def _reached(start: int, most: int, links=None, back: bool = False) -> set[int]:
    links = _LINKS if links is None else links
    steps = [(b, a) for a, b in links] if back else links
    at, found = {start}, set()
    for _ in range(most):
        at = {b for a, b in steps if a in at}
        found |= at
    return found


_FROM = "MATCH (a:People)-[:KNOWS*1..{}]->(b:People) WHERE a.id = {} RETURN {}"
_TO = "MATCH (a:People)-[:KNOWS*1..{}]->(b:People) WHERE b.id = {} RETURN {}"


@pytest.mark.parametrize("most", [1, 2, 3, 4])
@pytest.mark.parametrize("given", [1, 3, 7, 8, 99])
@pytest.mark.parametrize("back", [False, True])
def test_both_ends_are_read_from_the_walk(source, monkeypatch, most, given, back):
    pattern, end = (_TO, "a.id") if back else (_FROM, "b.id")
    reached = _reached(given, most, back=back)
    for asked, rows in (
        (f"count(DISTINCT {end}) AS n", [(len(reached),)]),
        (f"DISTINCT {end} AS id", [(n,) for n in reached]),
        (f"DISTINCT a.id AS x, b.id AS y, {end} AS z ORDER BY z", None),
    ):
        every, sent = _texts(monkeypatch, source, pattern.format(most, given, asked))
        assert _looked_up(every) == 2
        assert "people" not in sent
        assert _plan_reads(source, sent) <= {"knows"}
        answer = _same_rows(source, every, sent)
        assert rows is None or answer == Counter(map(repr, rows))


def test_the_ends_of_a_walk_read_hop_by_hop(source, monkeypatch):
    """Each hop gives the next the key it reached, a foreign key's, and the start's own."""
    every, sent = _texts(monkeypatch, source, _FROM.format(6, 1, "count(DISTINCT b.id) AS n"))
    # The start is read where the walk starts, of the people themselves.
    assert (_looked_up(every), _looked_up(sent)) == (2, 1)
    assert _same_rows(source, every, sent) == Counter([repr((len(_reached(1, 6)),))])


def test_the_paths_between_two_people_given(source, monkeypatch):
    query = _FROM.format(3, 1, "count(b.id) AS n").replace(" RETURN", " AND b.id = 3 RETURN")
    every, sent = _texts(monkeypatch, source, query)
    assert (_looked_up(every), _looked_up(sent)) == (2, 0)
    _same_rows(source, every, sent)


def test_an_optional_walk_keeps_who_has_none(source, monkeypatch):
    query = (
        "MATCH (a:People) OPTIONAL MATCH (a)-[:KNOWS*1..2]->(b:People) "
        "RETURN a.id AS a, count(DISTINCT b.id) AS n"
    )
    every, sent = _texts(monkeypatch, source, query)
    answer = _same_rows(source, every, sent)
    assert answer == Counter(repr((n, len(_reached(n, 2)))) for n in _NAMES)
    assert _looked_up(sent) >= 1  # people eight knows nobody


# --- What keeps the lookup --------------------------------------------------------------------------


@pytest.mark.parametrize("rule", ["name <> 'p3'", "id <> 3", "TRUE"])
@pytest.mark.parametrize("back", [False, True])
def test_a_row_filter_keeps_both_lookups(source, monkeypatch, rule, back):
    pattern, end = (_TO, "a.id") if back else (_FROM, "b.id")
    rls = RLSContext(rules={PEOPLE: as_rule(rule)})
    every, sent = _texts(
        monkeypatch, source, pattern.format(3, 1, f"DISTINCT {end} AS id"), rls=rls
    )
    assert _looked_up(sent) == 2
    links = [link for link in _LINKS if rule == "TRUE" or 3 not in link]
    assert _same_rows(source, every, sent) == Counter(
        repr((n,)) for n in _reached(1, 3, links, back)
    )


def _mask(table: int, column: str) -> dict:
    rule = MaskingRule(mask_type=MaskType.constant, value=None)
    return {(table, "admin"): {column: (rule, "integer")}}


def test_a_mask_on_the_key_keeps_the_lookup_that_gives_it(source, monkeypatch):
    query = "MATCH (a:People)-[:KNOWS*1..3]->(b:People) WHERE a.name = 'p1' RETURN DISTINCT b.id"
    every, sent = _texts(monkeypatch, source, query, masks=_mask(PEOPLE, "id"))
    assert _looked_up(sent) == 2
    assert _same_rows(source, every, sent) == Counter([repr((None,))])


@pytest.mark.parametrize("column", ["src_id", "dst_id"])
def test_a_mask_on_the_links_hides_no_key_the_role_reads_of_people(source, monkeypatch, column):
    query = _FROM.format(3, 1, "DISTINCT b.id AS id")
    every, sent = _texts(monkeypatch, source, query, masks=_mask(KNOWS, column))
    assert _same_rows(source, every, sent) == Counter(repr((n,)) for n in _reached(1, 3))


def test_a_masked_key_is_still_no_filter(source, monkeypatch):
    query = _FROM.format(3, 1, "DISTINCT b.id AS id")
    with pytest.raises(GovernanceRefused, match="Column a.id is masked"):
        _texts(monkeypatch, source, query, masks=_mask(PEOPLE, "id"))


@pytest.mark.parametrize("asked", ["count(DISTINCT b.id) AS n", "DISTINCT b.id AS id"])
def test_a_hidden_key_is_refused(source, monkeypatch, asked):
    """Before its source is asked, whatever that says of its tables: it is not read from the walk."""
    query = _FROM.format(3, 1, asked)
    with pytest.raises(GovernanceRefused, match="Column b.id is not visible to this role"):
        _texts(monkeypatch, source, query, hidden="people.id", of_role=False)


@pytest.mark.parametrize(
    ("asked", "answer"),
    [
        ("DISTINCT b.id AS id", None),
        ("count(DISTINCT b.id) AS n", 0),
        ("count(DISTINCT b) AS n", 4),
    ],
)
def test_a_walk_goes_by_the_key_the_roles_own_model_has_not(source, monkeypatch, asked, answer):
    """The role's own model holds no such column: a property it names so is null (REQ-394), and the
    walk reaches the people it reaches for any role."""
    query = f"MATCH (a:People)-[:KNOWS*1..3]->(b:People) WHERE a.name = 'p1' RETURN {asked}"
    every, sent = _texts(monkeypatch, source, query, hidden="people.id", of_role=True)
    assert _same_rows(source, every, sent) == Counter([repr((answer,))])
    assert len(_reached(1, 3)) == 4


def test_a_walk_joined_by_a_hidden_key_keeps_its_lookups(source, monkeypatch):
    query = "MATCH (a:People)-[:KNOWS*1..3]->(b:People) WHERE a.name = 'p1' RETURN DISTINCT b.name"
    every, sent = _texts(monkeypatch, source, query, hidden="people.id", of_role=False)
    assert _looked_up(sent) == 2
    assert _same_rows(source, every, sent) == Counter(repr((f"p{n}",)) for n in _reached(1, 3))


_NO_KEY = "ALTER TABLE public.knows DROP CONSTRAINT {};"
_ORPHANS = "INSERT INTO public.knows VALUES (2, 77), (78, 1);"


@pytest.mark.parametrize(
    ("ddl", "kept"),
    [
        (_NO_KEY.format("src") + _NO_KEY.format("dst") + _ORPHANS, 2),
        (_NO_KEY.format("dst") + "INSERT INTO public.knows VALUES (2, 77);", 1),
        (_NO_KEY.format("src") + "INSERT INTO public.knows VALUES (78, 1);", 1),
    ],
    ids=["neither end", "not the far one", "not the near one"],
)
@pytest.mark.parametrize("back", [False, True])
def test_no_foreign_key_keeps_the_lookup(source, monkeypatch, ddl, kept, back):
    source.execute(ddl)
    pattern, end = (_TO, "a.id") if back else (_FROM, "b.id")
    every, sent = _texts(monkeypatch, source, pattern.format(3, 1, f"DISTINCT {end} AS id"))
    assert _looked_up(sent) == kept
    answer = _same_rows(source, every, sent)
    assert answer == Counter(repr((n,)) for n in _reached(1, 3, back=back))  # no orphan


def test_a_key_that_may_be_null_keeps_the_lookup(source, monkeypatch):
    source.execute(
        "ALTER TABLE public.knows ALTER dst_id DROP NOT NULL;"
        "INSERT INTO public.knows VALUES (1, NULL), (2, NULL)"
    )
    every, sent = _texts(monkeypatch, source, _FROM.format(3, 1, "DISTINCT b.id AS id"))
    assert _looked_up(sent) == 1  # the start's key is never null
    assert _same_rows(source, every, sent) == Counter(repr((n,)) for n in _reached(1, 3))


@pytest.mark.parametrize(
    "asked",
    ["DISTINCT b.id AS id, b.name AS name", "count(DISTINCT b.name) AS n"],
)
def test_a_second_property_keeps_the_lookup(source, monkeypatch, asked):
    every, sent = _texts(monkeypatch, source, _FROM.format(3, 1, asked))
    assert _looked_up(sent) == 1  # of the start, its key alone is read
    _same_rows(source, every, sent)


# --- The statement itself ---------------------------------------------------------------------------

_P = '(SELECT _s."id" AS "id" FROM "public"."people" AS _s) AS "b"'
_K = '(SELECT _s."src_id" AS "src_id", _s."dst_id" AS "dst_id" FROM "public"."knows" AS _s) AS "{}"'
_ONE = f'SELECT "k"."src_id" AS "s", "k"."dst_id" AS "e" FROM {_K.format("k")}'
_TWO = (
    f'SELECT "k"."src_id" AS "s", "l"."dst_id" AS "e" FROM {_K.format("k")}'
    f' JOIN {_K.format("l")} ON "k"."dst_id" = "l"."src_id"'
)
_READ = f'SELECT "b"."id" FROM "w" AS "t" JOIN {_P} ON "t"."e" = "b"."id"'


@pytest.mark.parametrize(
    ("sql", "left"),
    [
        (f'WITH "w" AS ({_ONE} UNION {_TWO}) {_READ}', 0),
        (f'WITH "w" AS ({_ONE} UNION ALL {_TWO} WHERE "k"."src_id" > 1) {_READ}', 0),
        # Through a CTE before it, by another name there; and the one of two a query reads.
        (f'WITH "v" AS ({_ONE}), "w" AS (SELECT "v"."e" AS "s", "v"."e" FROM "v") {_READ}', 0),
        (f'WITH "w" AS (SELECT 1 AS "e") SELECT * FROM (WITH "w" AS ({_ONE}) {_READ}) AS q', 0),
        # A union's columns are its first arm's, by their place.
        (
            f'WITH "w" AS ({_ONE} UNION SELECT "k"."dst_id" AS "e", "k"."src_id" AS "s"'
            f" FROM {_K.format('k')}) {_READ}",
            0,
        ),
        # An arm that gives no foreign key's value there.
        (f'WITH "w" AS ({_ONE} UNION SELECT 1, 99) {_READ}', 1),
        (f'WITH "w" AS (SELECT 1 AS "s", 99 AS "e" UNION {_ONE}) {_READ}', 1),
        (f'WITH "w" AS (SELECT "k"."dst_id" + 7 AS "e" FROM {_K.format("k")}) {_READ}', 1),
        (f'WITH "w" AS (SELECT max("k"."dst_id") AS "e" FROM {_K.format("k")}) {_READ}', 1),
        # One whose row may hold none.
        (
            f'WITH "w" AS (SELECT "k"."dst_id" AS "e" FROM {_P}'
            f' LEFT JOIN {_K.format("k")} ON "b"."id" = "k"."src_id") {_READ}',
            2,
        ),
        (
            f'WITH "w" AS (SELECT "k"."dst_id" AS "e" FROM {_K.format("k")}'
            f' GROUP BY ROLLUP ("k"."dst_id")) {_READ}',
            1,
        ),
        # Another statement of sets, or one this does not read.
        (f'WITH "w" AS ({_ONE} EXCEPT {_TWO}) {_READ}', 1),
        (f'WITH "w" AS ({_ONE} INTERSECT {_TWO}) {_READ}', 1),
        (f'WITH "w" ("e", "s") AS ({_ONE}) {_READ}', 1),
        (f'WITH "w" AS (SELECT * FROM {_K.format("k")}) {_READ.replace('"e"', '"dst_id"')}', 1),
        (
            f'WITH RECURSIVE "w" AS ({_ONE} UNION SELECT "w"."s", "w"."e" + 1 FROM "w"'
            f' WHERE "w"."e" < 12) {_READ}',
            1,
        ),
        # Another CTE of the name, nearer.
        (f'WITH "w" AS ({_ONE}) SELECT * FROM (WITH "w" AS (SELECT 99 AS "e") {_READ}) AS q', 1),
        # A CTE of its own name within it reads the one before.
        (
            f'WITH "w" AS (SELECT 99 AS "e") SELECT * FROM'
            f' (WITH "w" AS (SELECT "w"."e" FROM "w") {_READ}) AS q',
            1,
        ),
    ],
)  # fmt: skip
def test_a_walk_gives_a_key_where_each_of_its_arms_does(source, sql, left):
    tree = sqlglot.parse_one(sql, read="postgres")
    sent = without_key_only_nodes(tree.copy(), _known(source))
    assert sum(t.name == "people" for t in sent.find_all(exp.Table)) == left, sent.sql()
    assert _on_postgres(source, sent.sql("postgres")) == _on_postgres(source, sql)


def test_a_key_of_two_columns_is_of_one_relation():
    """Halves of it, each from a row of its own, name no row together."""
    rooms, stays = ("public", "rooms"), ("public", "stays")
    known = {
        stays: TableValues(
            {}, {}, references=(Reference(rooms, (("at_site", "site"), ("at_no", "no"))),)
        )
    }
    read = '(SELECT _s."at_site" AS "at_site", _s."at_no" AS "at_no" FROM public.stays AS _s) AS {}'
    room = '(SELECT _s."site" AS "site", _s."no" AS "no" FROM public.rooms AS _s) AS "r"'
    for of, left in (("k", 0), ("l", 1)):
        sql = (
            f'WITH "w" AS (SELECT "k"."at_site" AS "x", "{of}"."at_no" AS "y"'
            f" FROM {read.format('k')} CROSS JOIN {read.format('l')})"
            f' SELECT "r"."no" FROM "w" JOIN {room} ON "w"."x" = "r"."site" AND "w"."y" = "r"."no"'
        )
        sent = without_key_only_nodes(sqlglot.parse_one(sql, read="postgres"), known)
        assert sum(t.name == "rooms" for t in sent.find_all(exp.Table)) == left, sent.sql()


@pytest.mark.parametrize("form", ["arms", "chain"])
def test_a_statement_of_very_many_parts_is_read(form):
    """No part of it is followed within another: it is not refused for its length."""
    person = Reference(("public", "people"), (("dst_id", "id"),))
    known = {("public", "knows"): TableValues({}, {}, references=(person,))}
    tree = sqlglot.parse_one(f'WITH "w" AS ({_ONE}) {_READ}', read="postgres")
    (cte,) = tree.find_all(exp.CTE)
    if form == "arms":
        whole = cte.this
        for _ in range(1200):
            whole = exp.Union(this=whole, expression=cte.this.copy(), distinct=False)
        cte.set("this", whole)
    else:
        chain = [cte.this.sql("postgres")]
        chain += [f'SELECT "c{n}"."e" FROM "c{n}"' for n in range(600)]
        made = ", ".join(f'"c{n}" AS ({one})' for n, one in enumerate(chain))
        last = _READ.replace('"w" AS "t"', f'"c{len(chain) - 1}" AS "t"')
        tree = sqlglot.parse_one(f"WITH {made} {last}", read="postgres")
    # At Python's own limit, which cypher.expr_parser raises for the process that imports it.
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(1000)
    try:
        sent = without_key_only_nodes(tree, known)
    finally:
        sys.setrecursionlimit(limit)
    assert not [t for t in sent.find_all(exp.Table) if t.name == "people"]


@pytest.mark.parametrize("first", ["a", "a.id"])
def test_a_count_of_nodes_and_one_of_their_masked_key_keep_their_own_plans(
    source, monkeypatch, first
):
    """REQ-394, REQ-2403: count(a) tells people apart by the key as it is stored, count(a.id) reads
    it as the role may; both are one text, which the plans are kept under."""
    import provisa.api.app as app_mod

    tables = _tables()
    context = _context(tables)
    state = _state(("f",), masks=_mask(PEOPLE, "id"))
    state.tables = tables
    state.contexts = dict.fromkeys(state.contexts, context)
    state.source_indexes = SourceIndexes(values={"pg": {}}, turns={"pg": 1})
    monkeypatch.setattr(app_mod, "state", state, raising=False)
    monkeypatch.setattr("provisa.audit.pipeline.write_audit", AsyncMock(return_value=None))
    asked = {
        counted: entry_statement(
            _translated_in(
                context,
                tables,
                f"MATCH (a:People) RETURN count({counted}) AS n",
                {PEOPLE: frozenset({"id"})},
            ),
            [],
        )
        for counted in ("a", "a.id")
    }
    assert asked["a"].text == asked["a.id"].text
    answers = {}
    for counted in (first, *({"a", "a.id"} - {first})):
        text = _sent_text(_plan_of(state, "admin", asked[counted]))
        ((answers[counted],),) = source.execute(text).fetchall()
    assert answers == {"a": len(_NAMES), "a.id": 0}
