# Copyright (c) 2026 Kenneth Stott
# Canary: 0c5d1f7a-93be-4e62-b8a4-7f21d6e09c35
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each column of a table answers from the column its table stores (REQ-039), where one column's
stored name is, by the SQL naming convention, the name another is stored or published under: as SQL
(a star, a named column, a filter), GraphQL, Cypher and SPARQL read it, on DuckDB and PostgreSQL."""

# Requirements: REQ-039, REQ-040, REQ-263, REQ-301

from __future__ import annotations

import contextlib
import functools

import duckdb
import psycopg
import pytest
import sqlglot
from sqlglot import exp

from provisa.compiler import stage2
from provisa.compiler.context import build_context
from provisa.compiler.introspect import ColumnMetadata
from provisa.compiler.naming import apply_sql_name
from provisa.compiler.parser import parse_query
from provisa.compiler.rls import HIDDEN, PLAIN, MemberReads, RLSContext, as_rule
from provisa.compiler.schema_gen import SchemaInput, generate_schema
from provisa.compiler.sql_gen import compile_query
from provisa.compiler.sql_rewrite import lowered_to_physical
from provisa.compiler.sql_validator import validate_sql
from provisa.compiler.view_expand import VIEW_MARK
from provisa.core.domain_policy import STORED_NAMES
from provisa.cypher.parser import parse_cypher
from provisa.fakes import digest, duckdb_functions
from provisa.gql.label_map import CypherLabelMap
from provisa.gql.translator import cypher_to_sql
from provisa.security.masking import MaskingRule, MaskType
from provisa.sparql_query.compiler import compile_sparql
from provisa.sparql_query.vocabulary import (
    Grounding,
    build_vocabulary,
    column_iri,
    column_types_of,
)
from provisa.transpiler import transpile as T
from tests.embedded_pg import PASSWORD, ROLE
from tests.unit.test_sparql_open_pattern_rights import public_url  # noqa: F401

pytestmark = pytest.mark.unit

_TABLE = 3
_BASE = "https://example.test"
_ROLE = {
    "id": "analyst",
    "capabilities": ["query_development", "full_results", "ignore_relationships"],
    "domain_access": ["*"],
}
#: Each model: the two columns of ``person`` beside ``id``, as stored, and the aliases they have.
_MODELS = {
    "two aliases": (("town", "photoUrls"), {"town": "photo_urls", "photoUrls": "pics"}),
    "one alias": (("town", "photoUrls"), {"town": "photo_urls"}),
    "swapped": (("town", "photoUrls"), {"town": "photo_urls", "photoUrls": "town"}),
    "both stored": (("photo_urls", "photoUrls"), {}),
    "both stored, turned": (("photoUrls", "photo_urls"), {}),
    "both stored, one alias": (("photo_urls", "photoUrls"), {"photo_urls": "mine"}),
    "camel case with an alias": (("town", "photoUrls"), {"photoUrls": "pics"}),
    "apart": (("town", "photoUrls"), {}),
}
#: What the role is served: which of the two columns it is not served, and which is masked.
_RIGHTS = {
    "full": ((), ()),
    "first hidden": ((0,), ()),
    "second hidden": ((1,), ()),
    "first masked": ((), (0,)),
    "second masked": ((), (1,)),
}


class _Person:
    """``s.person`` as a role is served it under one model and one set of rights."""

    def __init__(self, columns, aliases, hidden=(), masked=(), source_type=None, rule=None):
        self.columns = ("id", *columns)
        self.hidden = {columns[i] for i in hidden}
        self.masked = {columns[i] for i in masked}
        self.tables = [
            {
                "id": _TABLE,
                "source_id": "pg",
                "domain_id": "d",
                "schema_name": "s",
                "table_name": "person",
                "write_ops": [],
                "write_returns_rows": False,
                "write_refused_forms": [],
                "enable_aggregates": True,
                "columns": [
                    {
                        "column_name": c,
                        "visible_to": ["owner" if c in self.hidden else "analyst"],
                        "is_primary_key": c == "id",
                        **({"alias": aliases[c]} if c in aliases else {}),
                    }
                    for c in self.columns
                ],
            }
        ]
        si = SchemaInput(
            tables=self.tables,
            relationships=[],
            column_types={
                _TABLE: [
                    ColumnMetadata(
                        column_name=c,
                        data_type="integer" if c == "id" else "varchar",
                        is_nullable=True,
                    )
                    for c in self.columns
                ]
            },
            naming_rules=[],
            role=_ROLE,
            domains=[{"id": "d", "description": "D"}],
            source_types={"pg": source_type or "postgresql"},
        )
        self.schema = generate_schema(si)
        self.ctx = build_context(si)
        rules = {} if rule is None else {_TABLE: as_rule(rule)}
        self.gov = stage2.build_governance_context(
            "analyst", RLSContext(rules=rules), {}, self.ctx, self.tables, _ROLE, []
        )
        for c in self.masked:
            self.gov.masking_rules[(_TABLE, c)] = (
                MaskingRule(mask_type=MaskType.constant, value="MASK"),
                "varchar",
            )

    @property
    def published(self):
        """The name each served column but the key is published under, by its stored name."""
        return {
            c: name
            for (_, c), name in self.ctx.physical_to_sql.items()
            if c in self.columns and c != "id"
        }

    @property
    def fields(self):
        """The GraphQL field each served column but the key is read by. Two columns stored as
        ``photo_urls`` and ``photoUrls`` share one field: each is then given with the values the
        role reads of either."""
        fields = {c: self.ctx.physical_to_gql[(_TABLE, c)] for c in self.published}
        return {
            name: {self.value(c) for c, other in fields.items() if other == name}
            for name in fields.values()
        }

    @property
    def properties(self):
        """The column each property but the key is read from, which Cypher and SPARQL name."""
        (node,) = self.graph.nodes.values()
        stored = {name: c for c, name in self.published.items()}
        return {name: stored[read] for name, read in node.properties.items() if name != "id"}

    def value(self, column):
        return "MASK" if column in self.masked else f"raw-{column}"

    def lowered(self, tree):
        governed = sqlglot.parse_one(stage2.apply_governance(tree, self.gov), read="postgres")
        return lowered_to_physical(governed, self.ctx)

    def sql(self, said):
        return self.lowered(sqlglot.parse_one(said, read="postgres"))

    def graphql(self, query):
        (compiled,) = compile_query(parse_query(self.schema, query, ctx=self.ctx), self.ctx)
        tree = sqlglot.parse_one(compiled.sql, read="postgres")
        return self.lowered(
            tree.transform(
                lambda n: (
                    exp.convert(compiled.params[int(n.name) - 1])
                    if isinstance(n, exp.Parameter)
                    else n
                )
            )
        )

    @functools.cached_property
    def graph(self):
        return CypherLabelMap.from_schema(self.ctx, ["*"], all_tables=self.tables)

    def of_graph(self, statement):
        """The statement, or None where it is refused (a filter on a masked column)."""
        text = cypher_to_sql(statement, self.graph, {})[0].sql(dialect="postgres")
        tree = sqlglot.parse_one(text, read="postgres")
        if validate_sql(tree, self.ctx, self.gov, _ROLE, self.tables):
            return None
        return self.lowered(tree)

    def cypher(self, query):
        return self.of_graph(parse_cypher(query))

    def sparql(self, query):
        vocab = build_vocabulary(
            self.graph, _BASE, column_types_of(self.graph, self.ctx), Grounding()
        )
        return self.of_graph(compile_sparql(query, vocab, self.graph).ast)


#: The functions a fake is computed by, where the server has no plpython3u: any number each value
#: alone gives.
_FAKING = (
    "CREATE FUNCTION provisa_digest(fp text, value text) RETURNS bigint "
    "LANGUAGE sql AS $$ SELECT abs(hashtext(value))::bigint $$; "
    "CREATE FUNCTION provisa_seed(digest bigint, def bigint) RETURNS bigint "
    "LANGUAGE sql AS $$ SELECT abs(hashint8(digest + def))::bigint $$"
)


def _ddl(columns):
    held = ", ".join(f'"{c}" VARCHAR' for c in columns)
    values = ", ".join(f"'raw-{c}'" for c in columns)
    return f"CREATE SCHEMA s; CREATE TABLE s.person(id INT, {held}); INSERT INTO s.person VALUES (1, {values})"


@contextlib.contextmanager
def _duckdb(_request, columns, more=""):
    con = duckdb.connect()
    duckdb_functions.register(con)
    con.execute("ATTACH ':memory:' AS pg; USE pg")
    con.execute(f"{_ddl(columns)}; {more}")
    yield lambda tree: con.execute(T.written(T.duckdb_lowered(tree, generated=True), "duckdb"))
    con.close()


@contextlib.contextmanager
def _postgres(request, columns, more=""):
    server = request.getfixturevalue("embedded_postgres")
    at = f"host=127.0.0.1 port={server.port} user={ROLE} password={PASSWORD} dbname=postgres"
    with psycopg.connect(at) as con:  # rolled back: nothing is kept
        con.execute(_FAKING)  # pyright: ignore[reportArgumentType]
        con.execute(f"{_ddl(columns)}; {more}")  # pyright: ignore[reportArgumentType]
        yield lambda tree: con.execute(tree.sql(dialect="postgres"))
        con.rollback()


@pytest.fixture(params=[_duckdb, _postgres], ids=["duckdb", "postgres"])
def engine(request):
    return functools.partial(request.param, request)


_EACH_MODEL = pytest.mark.parametrize("model", _MODELS)
_EACH_RIGHTS = pytest.mark.parametrize("rights", _RIGHTS)


def _served(model, rights, **more):
    columns, aliases = _MODELS[model]
    hidden, masked = _RIGHTS[rights]
    return _Person(columns, aliases, hidden, masked, **more)


def _answers(run, tree):
    return run(tree).fetchall()


@_EACH_RIGHTS
@_EACH_MODEL
@pytest.mark.parametrize("in_a_view", [False, True], ids=["statement", "view body"])
def test_sql_reads_each_column_by_its_published_name(engine, model, rights, in_a_view):
    person = _served(model, rights)
    assert len(person.published) == 2 - len(person.hidden)

    def said(sql):
        return person.sql(f'SELECT * FROM ({sql}) AS "{VIEW_MARK}v"' if in_a_view else sql)

    with engine(person.columns[1:]) as run:
        if not (in_a_view and person.hidden):  # a view that shows a hidden column is refused
            found = run(said("SELECT * FROM s.person"))
            names = [d[0] for d in found.description]
            assert dict(zip(names, found.fetchone(), strict=True)) == {
                "id": 1,
                **{name: person.value(c) for c, name in person.published.items()},
            }
        for column, name in person.published.items():
            value = person.value(column)
            assert _answers(run, said(f'SELECT p."{name}" AS a FROM s.person p')) == [(value,)]
            assert _answers(run, said(f'SELECT "{name}" AS a FROM s.person')) == [(value,)]
            where = f"SELECT p.id FROM s.person p WHERE p.\"{name}\" = '{value}'"
            assert _answers(run, said(where)) == [(1,)]


@_EACH_RIGHTS
@_EACH_MODEL
def test_graphql_reads_each_column_by_its_field(engine, model, rights):
    person = _served(model, rights)
    with engine(person.columns[1:]) as run:
        for name, values in person.fields.items():
            ((value,),) = _answers(run, person.graphql(f"{{ person {{ {name} }} }}"))
            assert value in values
            where = f'{{ person(where: {{{name}: {{eq: "{value}"}}}}) {{ id }} }}'
            assert _answers(run, person.graphql(where)) == [(1,)]


@_EACH_RIGHTS
@_EACH_MODEL
def test_cypher_reads_each_column_by_its_property(engine, model, rights):
    person = _served(model, rights)
    with engine(person.columns[1:]) as run:
        whole = person.cypher("MATCH (p:Person) RETURN p")
        found = str(_answers(run, whole))
        assert not any(f"raw-{c}'" in found for c in (*person.hidden, *person.masked))
        for name, column in person.properties.items():
            value = person.value(column)
            assert value in found
            tree = person.cypher(f"MATCH (p:Person) RETURN p.`{name}` AS a")
            assert _answers(run, tree) == [(value,)]
            tree = person.cypher(f"MATCH (p:Person) WHERE p.`{name}` = '{value}' RETURN p.id")
            assert (tree is None) == (column in person.masked)
            if tree is not None:
                assert _answers(run, tree) == [(1,)]


@_EACH_RIGHTS
@_EACH_MODEL
@pytest.mark.usefixtures("public_url")
def test_sparql_reads_each_column_by_its_predicate(engine, model, rights):
    person = _served(model, rights)
    with engine(person.columns[1:]) as run:
        for name, column in person.properties.items():
            predicate = f"<{column_iri(_BASE, 'd', 'person', name)}>"
            tree = person.sparql(f"SELECT ?x WHERE {{ ?p {predicate} ?x }}")
            assert (tree is None) == (column in person.masked)
            if tree is not None:
                assert f"raw-{column}" in str(_answers(run, tree))


# --- the levels a table is read through -----------------------------------------------------------------

_LEVELS = [m for m in _MODELS if m != "both stored, turned"]


def _by_members(person):
    """The role reads the table as two members do: one is not served the first column."""
    first = person.columns[1]
    person.gov.rls_rules = {_TABLE: as_rule("id = 1 OR id = 2")}
    person.gov.member_reads = {
        _TABLE: MemberReads(
            flags=(as_rule("id = 1"), as_rule("id = 2")),
            columns={
                name: ((PLAIN, None, kind), (HIDDEN if name == first else PLAIN, None, kind))
                for name, kind in person.gov.all_columns[_TABLE]
            },
        )
    }


def _faked(person):
    """The first column is read as a fake."""
    person.gov.masking_rules[(_TABLE, person.columns[1])] = (
        MaskingRule(MaskType.fake, fake="categories((one, two))"),
        "varchar",
    )
    stage2._bind_fakes(person.gov)


def _kept(person):
    """The table has a change log, which holds a row of its own."""
    person.gov.kept = {_TABLE: (("s", "person_log"), ["id"])}


def _log(columns):
    held = ", ".join(f'"{c}" VARCHAR' for c in columns)
    values = ", ".join(f"'log-{c}'" for c in columns)
    return (
        f"CREATE TABLE s.person_log(__seq BIGINT, __op VARCHAR, id INT, {held}); "
        f"INSERT INTO s.person_log VALUES (1, 'upsert', 2, {values})"
    )


@pytest.mark.parametrize("level", [_by_members, _kept, _faked])
@pytest.mark.parametrize("model", _LEVELS)
def test_each_level_a_table_is_read_through_reads_the_stored_columns(
    engine, model, level, monkeypatch
):
    monkeypatch.setattr(digest, "_key", b"k" * 32)
    person = _served(model, "full")
    level(person)
    first, second = person.columns[1:]
    a, b = person.published[first], person.published[second]
    said = f'SELECT p."{a}" AS a, p."{b}" AS b, p.* FROM s.person p ORDER BY p.id'
    with engine(person.columns[1:], _log(person.columns[1:])) as run:
        answers = _answers(run, person.sql(said))
        assert [row[:2] for row in answers] == [(row[3], row[4]) for row in answers]
        assert answers[0][1] == f"raw-{second}"
        if level is _faked:
            assert answers[0][0] in ("one", "two")
        else:
            assert answers[0][0] == f"raw-{first}"
        if level is _kept:
            assert answers[1][:2] == (f"log-{first}", f"log-{second}")


@pytest.mark.parametrize("level", [None, _kept], ids=["table", "change log"])
@pytest.mark.parametrize("model", _LEVELS)
def test_a_row_rule_reads_the_column_stored_under_the_name_it_writes(engine, model, level):
    for i in (0, 1):
        column = _MODELS[model][0][i]
        for value, expected in ((f"raw-{column}", [(1,)]), ("other", [])):
            person = _served(model, "full", rule=f"\"{column}\" = '{value}'")
            if level is not None:
                level(person)
            with engine(person.columns[1:], _log(person.columns[1:])) as run:
                assert _answers(run, person.sql("SELECT p.id FROM s.person p")) == expected


@pytest.mark.parametrize("rights", ["second masked", "second hidden"])
@pytest.mark.parametrize("model", _LEVELS)
def test_an_approved_join_reads_the_stored_key(engine, model, rights):
    """The key is masked, or not served, and the other column has one value in both rows: the join
    is on the stored keys, whatever other column is stored under the name the key goes by."""
    person = _served(model, rights)
    first, second = person.columns[1:]
    person.gov.join_keys = {(_TABLE, _TABLE, second, second)}
    name = _served(model, "full").published[second]
    more = f"INSERT INTO s.person VALUES (2, 'raw-{first}', 'other')"
    shown = f', a."{name}"' if second in person.masked else ""
    said = (
        f'SELECT a.id, b.id{shown} FROM s.person a JOIN s.person b ON a."{name}" = b."{name}" '
        "ORDER BY 1"
    )
    masked = ("MASK",) if shown else ()
    with engine(person.columns[1:], more) as run:
        assert _answers(run, person.sql(said)) == [(1, 1, *masked), (2, 2, *masked)]


def _writing(model, rights):
    """:func:`_served`, by a role that may also write every column."""
    person = _served(model, rights)
    _may_write(person)
    return person


def _may_write(person):
    gov = person.gov
    operations = ("insert", "update", "delete")
    gov.can_write = True
    gov.pk_columns = {_TABLE: ["id"]}
    gov.write_ops = {_TABLE: frozenset(operations)}
    gov.write_returns_rows = {_TABLE: True}
    gov.write_refused_forms = {_TABLE: frozenset()}
    gov.write_grants = {
        _TABLE: {
            operation: {
                "operation": operation,
                "role": "analyst",
                "columns": list(person.columns),
                "filter": None,
                "check": None,
                "presets": {},
            }
            for operation in operations
        }
    }


@pytest.mark.parametrize("named", ["as published", "as stored"])
@_EACH_MODEL
def test_a_write_writes_and_reads_the_column_it_names(engine, model, named):
    """By the name each is published under; a statement a surface built, by the stored one."""
    person = _writing(model, "full")
    with engine(person.columns[1:]) as run:
        for column, published in person.published.items():
            stored = named == "as stored"
            name = column if stored else published

            def said(sql):
                tree = sqlglot.parse_one(sql, read="postgres")
                if stored:
                    tree.meta[STORED_NAMES] = True
                return person.lowered(tree)

            row = "SELECT * FROM s.person WHERE id = 1"
            before = dict(zip(person.columns, run(sqlglot.parse_one(row)).fetchone(), strict=True))
            update = (
                f"UPDATE s.person SET \"{name}\" = 'set' WHERE \"{name}\" = 'raw-{column}' "
                f'RETURNING "{name}" AS a'
            )
            assert _answers(run, said(update)) == [("set",)]
            after = dict(zip(person.columns, run(sqlglot.parse_one(row)).fetchone(), strict=True))
            assert after == {**before, column: "set"}


@pytest.mark.parametrize("rights", ["full", "first masked", "second hidden"])
@pytest.mark.parametrize("model", _LEVELS)
def test_a_write_returns_each_column_by_its_published_name(engine, model, rights):
    person = _writing(model, rights)
    with engine(person.columns[1:]) as run:
        found = run(person.sql("DELETE FROM s.person WHERE id = 1 RETURNING *"))
        names = [d[0] for d in found.description]
        assert dict(zip(names, found.fetchone(), strict=True)) == {
            "id": 1,
            **{name: person.value(c) for c, name in person.published.items()},
        }


@pytest.mark.parametrize("rights", _RIGHTS)
@pytest.mark.parametrize("model", ["camel case with an alias", "apart"])
def test_an_api_table_is_read_as_it_was_materialized(engine, model, rights):
    """REQ-301: what an API returned is held under the SQL convention's names."""
    person = _served(model, rights, source_type="openapi")
    held = [apply_sql_name(c) for c in person.columns[1:]]
    with engine(held) as run:
        found = run(person.sql("SELECT * FROM s.person"))
        names = [d[0] for d in found.description]
        assert dict(zip(names, found.fetchone(), strict=True)) == {
            "id": 1,
            **{
                name: "MASK" if c in person.masked else f"raw-{apply_sql_name(c)}"
                for c, name in person.published.items()
            },
        }


#: Two columns whose stored names are one by the SQL convention, each published under an alias.
_ALIKE = {
    "in order": (("photo_urls", "photoUrls"), {"photoUrls": "pics", "photo_urls": "mine"}),
    "turned": (("photoUrls", "photo_urls"), {"photoUrls": "pics", "photo_urls": "mine"}),
    "one crossed": (("photoUrls", "photo_urls"), {"photo_urls": "mine", "photoUrls": "photourls"}),
}


@pytest.mark.parametrize("masked", [(), (0,), (1,)], ids=["none", "first", "second"])
@pytest.mark.parametrize("model", _ALIKE)
@pytest.mark.parametrize("in_a_view", [False, True], ids=["statement", "view body"])
def test_a_stored_name_reads_its_own_column(engine, model, masked, in_a_view):
    person = _Person(*_ALIKE[model], masked=masked)
    with engine(person.columns[1:]) as run:
        for column in person.columns[1:]:
            for said in (f'p."{column}"', f'"{column}"'):
                sql = f"SELECT {said} AS a FROM s.person p"
                if in_a_view:
                    sql = f'SELECT a FROM ({sql}) AS "{VIEW_MARK}v"'
                assert _answers(run, person.sql(sql)) == [(person.value(column),)]


@pytest.mark.parametrize("model", _ALIKE)
def test_a_stored_name_writes_its_own_column(engine, model):
    person = _Person(*_ALIKE[model])
    _may_write(person)
    person.gov.role_wrote = True
    with engine(person.columns[1:]) as run:
        for column in person.columns[1:]:
            row = "SELECT * FROM s.person WHERE id = 1"
            before = dict(zip(person.columns, run(sqlglot.parse_one(row)).fetchone(), strict=True))
            update = (
                f"UPDATE s.person SET \"{column}\" = 'set' WHERE \"{column}\" = 'raw-{column}' "
                f'RETURNING "{column}" AS a'
            )
            assert _answers(run, person.sql(update)) == [("set",)]
            after = dict(zip(person.columns, run(sqlglot.parse_one(row)).fetchone(), strict=True))
            assert after == {**before, column: "set"}


def test_a_stored_name_writes_the_column_the_role_is_served(engine):
    """Another, which the role is not served, goes by that name by the SQL convention."""
    person = _Person(("homeTown", "home_town"), {"home_town": "pics"}, hidden=(0,))
    _may_write(person)
    person.gov.role_wrote = True
    with engine(person.columns[1:]) as run:
        run(person.sql("UPDATE s.person SET \"home_town\" = 'set' WHERE id = 1"))
        row = run(sqlglot.parse_one("SELECT * FROM s.person")).fetchone()
        assert row == (1, "raw-homeTown", "set")


@pytest.mark.parametrize("model", _ALIKE)
def test_the_approval_hooks_filter_names_its_own_column(model):
    from provisa.compiler.approval_filter import _registered, _rule_name

    person = _Person(*_ALIKE[model])
    for column in person.columns:
        assert _registered(person.gov, _TABLE, column) == column
        assert _rule_name(person.gov, _TABLE, column) == column
