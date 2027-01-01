# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 9d1f4e62-3b7a-4c0e-8f25-6a1d0c7b9e43
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``old`` and ``new`` in a write's RETURNING (REQ-039, REQ-2204).

PostgreSQL 18 answers ``RETURNING old.c, new.c``: the row before the write and after it. Both are
the target's rows, governed as the target is: a column the role is not served is refused, a
masked one is its mask, a faked one is refused, and the rows are those the write may touch. An
engine that has no such form refuses them by name. A table or alias really named ``old`` or
``new`` keeps its own meaning, and outside RETURNING neither name is a row."""

# Requirements: REQ-039, REQ-2204

from __future__ import annotations

from typing import Any

import pytest
import sqlglot
from sqlglot import exp

from provisa.compiler.name_binding import NameNotBound
from provisa.security.masking import MaskingRule, MaskType
from tests.governed_pg import governed_database
from tests.sql_text import apply_governance
from tests.unit.test_merge_target_columns import _TABLES, _Duck, _gov

_DIGITS = MaskingRule(MaskType.regex, pattern="[0-9]", replace="X")
_FAKED = MaskingRule(MaskType.fake, fake="name")

#: Each kind of role the target is governed for.
_ROLES = {
    "not served": lambda **kw: _gov(**kw),
    "masked": lambda **kw: _gov(hidden=False, **kw),
    "regex masked": lambda **kw: _gov(mask=_DIGITS, **kw),
    "faked": lambda **kw: _gov(mask=_FAKED, **kw),
    "row rule": lambda **kw: _gov(rules={1: "region <> 'nope'"}, **kw),
}

#: Each spelling of the two rows: unquoted, any letter case is the one name.
_ROWS = ["old", "new", "OLD", "New"]

_ON = "MERGE INTO sales.customer AS t USING hr.badge AS b ON t.id = b.id "
#: Each write, read in place (its expressions read only its target) and in steps (they read more).
_WRITES = {
    "update": "UPDATE sales.customer AS t SET region = 'z' WHERE t.id = 2",
    "update from": (
        "UPDATE sales.customer AS t SET region = 'z' FROM hr.badge AS b WHERE t.id = b.id"
    ),
    "delete": "DELETE FROM sales.customer AS t WHERE t.id = 2",
    "delete using": "DELETE FROM sales.customer AS t USING hr.badge AS b WHERE t.id = b.id",
    "insert": "INSERT INTO sales.customer AS t (id, region) VALUES (9, 'q')",
    "upsert": (
        "INSERT INTO sales.customer AS t (id, region) VALUES (2, 'q') "
        "ON CONFLICT (id) DO UPDATE SET region = excluded.region"
    ),
    "merge": f"{_ON}WHEN MATCHED THEN UPDATE SET region = 'z'",
}


def _governed(sql: str, gov: Any) -> exp.Expr:
    return sqlglot.parse_one(apply_governance(sql, gov), read="postgres")


def _rows_read(tree: exp.Expr) -> dict[str, set[str]]:
    """The columns ``tree`` reads of ``old`` and ``new``, by row."""
    read: dict[str, set[str]] = {"old": set(), "new": set()}
    for col in tree.find_all(exp.Column):
        said = col.args.get("table")
        if not isinstance(said, exp.Identifier):
            continue
        row = said.name if said.quoted else said.name.lower()
        if row in read:
            read[row].add(col.name)
    return read


def _refused(sql: str, gov: Any) -> str | None:
    """Why ``sql`` is refused, by the kind of refusal; None where it is governed."""
    try:
        apply_governance(sql, gov)
    except PermissionError as refused:
        return type(refused).__name__
    return None


@pytest.mark.parametrize("role", list(_ROLES))
@pytest.mark.parametrize("write", list(_WRITES))
def test_old_and_new_are_returned_on_postgres(write, role):
    """Each is the target's row, before and after: its served, unmasked column is read as it is.
    A write the role may not make with ``RETURNING t.region`` it may not make with these."""
    sql = f"{_WRITES[write]} RETURNING old.region, new.region, old.id AS was"
    refused = _refused(f"{_WRITES[write]} RETURNING t.region", _ROLES[role](dialect="postgres"))
    if refused is not None:
        assert _refused(sql, _ROLES[role](dialect="postgres")) == refused
        return
    tree = _governed(sql, _ROLES[role](dialect="postgres"))
    read = _rows_read(tree)
    assert read["old"] >= {"region", "id"} and "region" in read["new"], tree.sql("postgres")


@pytest.mark.parametrize("write", list(_WRITES))
@pytest.mark.parametrize("row", _ROWS)
@pytest.mark.parametrize(
    "returned", ["{r}.ssn", "upper({r}.ssn)", "{r}.ssn AS s", "(SELECT {r}.ssn)", "{r}.secret"]
)
def test_old_and_new_refuse_a_column_the_role_is_not_served(write, row, returned):
    with pytest.raises(PermissionError, match="V003"):
        apply_governance(
            f"{_WRITES[write]} RETURNING {returned.format(r=row)}", _gov(dialect="postgres")
        )


@pytest.mark.parametrize("write", list(_WRITES))
@pytest.mark.parametrize("row", _ROWS)
@pytest.mark.parametrize("returned", ["{r}.name", "{r}.*", "upper({r}.name)", "(SELECT {r}.name)"])
def test_old_and_new_refuse_a_faked_column(write, row, returned):
    with pytest.raises(PermissionError, match="V006"):
        apply_governance(
            f"{_WRITES[write]} RETURNING {returned.format(r=row)}",
            _gov(mask=_FAKED, dialect="postgres"),
        )


@pytest.mark.parametrize("write", list(_WRITES))
@pytest.mark.parametrize("row", _ROWS)
@pytest.mark.parametrize("returned", ["{r}.name", "{r}.*", "upper({r}.name)", "(SELECT {r}.name)"])
def test_old_and_new_read_a_masked_column_as_its_mask(write, row, returned):
    """A constant mask leaves nothing of the column; a regex mask reads it only through the mask.
    A column served masked (``ssn`` with no column list) is read only as its mask too."""
    sql = f"{_WRITES[write]} RETURNING {returned.format(r=row)}"
    constant = _governed(sql, _gov(hidden=False, dialect="postgres"))
    assert not _rows_read(constant)[row.lower()] & {"name", "ssn"}, constant.sql("postgres")
    regex = _governed(sql, _gov(mask=_DIGITS, dialect="postgres"))
    for col in regex.find_all(exp.Column):
        if col.table.lower() == row.lower() and col.name == "name":
            masks = [a for a in _ancestors(col) if isinstance(a, exp.Anonymous)]
            assert any(m.name.upper() == "PROVISA_REGEX_REPLACE" for m in masks), regex.sql()
    assert "name" in _rows_read(regex)[row.lower()], regex.sql("postgres")


def _ancestors(node: exp.Expr) -> list[exp.Expr]:
    above = []
    while node.parent is not None:
        node = node.parent
        above.append(node)
    return above


@pytest.mark.parametrize("write", list(_WRITES))
@pytest.mark.parametrize("row", _ROWS)
def test_a_star_of_old_or_new_is_the_served_columns_of_that_row(write, row):
    tree = _governed(f"{_WRITES[write]} RETURNING {row}.*", _gov(dialect="postgres"))
    assert _rows_read(tree)[row.lower()] == {"id", "region"}, tree.sql("postgres")


@pytest.mark.parametrize("write", list(_WRITES))
def test_the_rows_old_returns_are_those_the_role_may_write(write):
    """The row rule bounds the rows written, and so the rows returned, before and after: a write
    the rule lets through holds it; one it cannot be applied to is refused, as without old."""
    gov = _ROLES["row rule"]
    sql = f"{_WRITES[write]} RETURNING old.region"
    refused = _refused(f"{_WRITES[write]} RETURNING t.region", gov(dialect="postgres"))
    if refused is not None:
        assert _refused(sql, gov(dialect="postgres")) == refused
        return
    tree = _governed(sql, gov(dialect="postgres"))
    assert _rows_read(tree)["old"] == {"region"}
    # An INSERT's rows are judged by their values at admission; it has no row before it.
    assert write == "insert" or "'nope'" in tree.sql("postgres"), tree.sql("postgres")


@pytest.mark.parametrize("dialect", ["duckdb", None])
@pytest.mark.parametrize("write", list(_WRITES))
@pytest.mark.parametrize("returned", ["old.region", "new.region", "old.*", "upper(new.id)"])
def test_an_engine_with_no_such_form_refuses_old_and_new_by_name(write, returned, dialect):
    with pytest.raises(PermissionError, match=r"V006\].*\bold\b.*\bnew\b"):
        apply_governance(f"{_WRITES[write]} RETURNING {returned}", _gov(dialect=dialect))


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE sales.customer AS t SET region = old.region WHERE t.id = 2 RETURNING t.id",
        "UPDATE sales.customer AS t SET region = 'z' WHERE old.id = 2 RETURNING t.id",
        "DELETE FROM sales.customer AS t WHERE new.id = 2 RETURNING t.id",
        f"{_ON}AND old.id = 2 WHEN MATCHED THEN UPDATE SET region = 'z' RETURNING t.id",
        f"{_ON}WHEN MATCHED THEN UPDATE SET region = new.region RETURNING t.id",
        (
            "INSERT INTO sales.customer AS t (id, region) VALUES (2, 'q') "
            "ON CONFLICT (id) DO UPDATE SET region = old.region RETURNING t.id"
        ),
        (
            "INSERT INTO sales.customer AS t (id, region) VALUES (2, 'q') "
            "ON CONFLICT (id) DO UPDATE SET region = 'z' RETURNING excluded.region"
        ),
    ],
    ids=["set", "where", "delete where", "merge on", "merge set", "conflict set", "excluded"],
)
def test_old_and_new_are_no_rows_outside_returning(sql):
    with pytest.raises((NameNotBound, PermissionError), match="V00[36]"):
        apply_governance(sql, _gov(dialect="postgres"))


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    return governed_database(embedded_postgres, "test_returning_old_new")


@pytest.fixture(params=["postgres", "duckdb"])
def engine(request):
    return request.getfixturevalue("pg") if request.param == "postgres" else _Duck()


def _dialect(engine: Any) -> str:
    return "duckdb" if isinstance(engine, _Duck) else "postgres"


@pytest.mark.parametrize("name", ["old", "new", "OLD"])
def test_a_target_aliased_old_or_new_is_that_target(engine, name):
    """On every engine, the alias names the target, as it did before PostgreSQL 18."""
    governed = apply_governance(
        f"UPDATE sales.customer AS {name} SET region = 'z' WHERE {name}.id = 2 "
        f"RETURNING {name}.id, {name}.region",
        _gov(dialect=_dialect(engine)),
    )
    assert engine.written(governed, _TABLES).returned == [(2, "z")]


@pytest.mark.parametrize("name", ["old", "new"])
def test_a_target_aliased_old_or_new_is_governed_as_the_target(name):
    with pytest.raises(PermissionError, match="V003"):
        apply_governance(
            f"UPDATE sales.customer AS {name} SET region = 'z' RETURNING {name}.ssn",
            _gov(dialect="postgres"),
        )


@pytest.mark.parametrize("name", ["old", "new"])
def test_a_source_named_old_or_new_is_that_source(pg, name):
    governed = apply_governance(
        f"UPDATE sales.customer AS t SET region = 'z' FROM hr.badge AS {name} "
        f"WHERE t.id = {name}.id RETURNING t.id, {name}.code",
        _gov(dialect="postgres"),
    )
    assert sorted(pg.written(governed, _TABLES).returned) == [(2, "b2"), (3, "b3")]


def test_a_quoted_alias_in_another_case_leaves_old_the_row_before():
    """``"OLD"`` is not ``old``: unquoted, ``OLD`` folds to the row before the write."""
    tree = _governed(
        'UPDATE sales.customer AS "OLD" SET region = \'z\' WHERE "OLD".id = 2 RETURNING OLD.region',
        _gov(dialect="postgres"),
    )
    assert _rows_read(tree)["old"] == {"region"}, tree.sql("postgres")


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE bank.customer SET name = 'a' RETURNING old.name, new.id",
        "UPDATE bank.customer SET name = 'a' RETURNING (SELECT old.name)",
        "DELETE FROM bank.customer RETURNING old.*",
        "INSERT INTO bank.customer (id) VALUES (3) RETURNING new.id, old.id",
        "WITH w AS (UPDATE bank.customer SET name = 'a' RETURNING old.name AS was) SELECT was FROM w",
    ],
)
def test_the_validator_lets_old_and_new_through_to_governance_in_returning(sql):
    from tests.unit.test_v003_stopgap import _codes

    assert _codes(sql) == []


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE bank.customer SET name = old.name RETURNING id",
        "UPDATE bank.customer SET name = (SELECT old.name) RETURNING id",
        "DELETE FROM bank.customer WHERE (SELECT new.id) = 1",
        "SELECT old.name FROM bank.customer",
    ],
)
def test_the_validator_refuses_old_and_new_outside_returning(sql):
    from tests.unit.test_v003_stopgap import _codes

    assert set(_codes(sql)) & {"V003", "V006"}


@pytest.mark.parametrize(
    "write",
    [
        "UPDATE sales.customer AS t SET name = 'q' WHERE t.id = 2",
        "DELETE FROM sales.customer AS t WHERE t.id = 2",
        "UPDATE sales.customer AS t SET name = 'q' WHERE t.id = (SELECT 2)",
    ],
    ids=["update", "delete", "update in steps"],
)
def test_old_holds_the_read_rule_where_the_grant_states_its_own_rows(write):
    """A grant's rows of its own do not widen what the role reads: the rows before the write
    are those of its read rule too."""
    from provisa.compiler.rls import read_rule

    gov = _gov(rules={1: "region = 'w'"}, dialect="postgres")
    for op in ("update", "delete"):
        gov.write_grants[1][op]["rows"] = read_rule("id > 0")
    tree = _governed(f"{write} RETURNING old.*", gov)
    held = tree.sql("postgres")
    assert "'w'" in held and "> 0" in held and _rows_read(tree)["old"] == {"id", "region"}, held


def test_no_whole_row_of_the_target_is_read_beside_old_or_new():
    """Read in steps, the rows written carry old and new under governance's names."""
    with pytest.raises(PermissionError, match=r"V006\].*whole row 't'"):
        apply_governance(
            "UPDATE sales.customer AS t SET region = 'z' WHERE t.id = 2 "
            "RETURNING CAST(t AS text), old.region, (SELECT 1)",
            _gov(dialect="postgres"),
        )


@pytest.mark.parametrize("returned", ["OLD.region", "OLD.*"])
def test_a_source_quoted_in_another_case_leaves_old_the_row_before(returned):
    """``"OLD"`` names the source; unquoted, ``OLD`` folds to the target's row before the write."""
    tree = _governed(
        "UPDATE sales.customer AS t SET region = 'z' FROM hr.badge AS \"OLD\" "
        f'WHERE t.id = "OLD".id RETURNING {returned}',
        _gov(dialect="postgres"),
    )
    update = tree.find(exp.Update)
    assert update is not None and "code" not in update.args["returning"].sql(), tree.sql()
    assert "region" in _rows_read(update)["old"], tree.sql()


def test_a_column_of_old_read_in_steps_is_named_as_postgresql_names_it():
    tree = _governed(
        "UPDATE sales.customer AS t SET region = 'z' WHERE t.id = 2 "
        "RETURNING old.REGION, (SELECT 1)",
        _gov(dialect="postgres"),
    )
    assert tree.selects[0].alias == "region", tree.sql("postgres")


#: Each write whose RETURNING reads a relation of a query in it, so is written in steps.
_STEPPED = {
    "update": "UPDATE sales.customer AS t SET region = 'z' WHERE t.id IN (1, 2, 3)",
    "delete": "DELETE FROM sales.customer AS t WHERE t.id IN (1, 2, 3)",
    "upsert": (
        "INSERT INTO sales.customer AS t (id, region) VALUES (2, 'q') "
        "ON CONFLICT (id) DO UPDATE SET region = excluded.region"
    ),
    "merge": f"{_ON}WHEN MATCHED THEN UPDATE SET region = 'z'",
}
#: A relation named ``old`` or ``new`` in another letter case, quoted, and the row it is not.
_ALIKE = [('"OLD"', "old"), ('"NEW"', "new"), ('"Old"', "old"), ('"nEW"', "new")]


def _split_by_key(engine: Any, governed: str, key: tuple[str, ...] = ("id",)) -> list[tuple]:
    """The answer of ``governed`` written in two steps by the target's key (keyed_writes.split
    with ``id``, the route of a source refusing a write led by WITH), on ``engine``. ``key``: the
    key it is split by; none splits it with no key (the route of a write reading another
    source)."""
    from provisa.pgwire.keyed_writes import answer, split, writes

    two = split(sqlglot.parse_one(governed, read="postgres"), list(key) or None)
    if isinstance(engine, _Duck):
        return _two_steps_on_duckdb(two)
    import psycopg

    from tests.governed_pg import _create, _physical

    with psycopg.connect(engine.dsn) as conn:
        try:
            _create(conn, _TABLES)
            conn.execute("CREATE UNIQUE INDEX ON sales.customer (id)")

            def run(statement: Any, values: list | None) -> list[tuple]:
                cur = conn.execute(_physical(statement, None, values))
                return cur.fetchall() if cur.description else []

            keys = run(two.read, None) if two.read is not None else None
            out = [r for s, v in writes(two, keys) for r in run(s, v if keys is not None else None)]
            return answer(two, out, None, keys)[1]
        finally:
            conn.rollback()


def _two_steps_on_duckdb(two: Any) -> list[tuple]:
    import duckdb

    from provisa.pgwire.keyed_writes import answer, writes
    from provisa.transpiler.transpile import transpile

    con = duckdb.connect()

    def run(statement: Any, values: list | None) -> list[tuple]:
        tree = statement.copy()
        for node in list(tree.find_all(exp.Parameter, exp.Placeholder)):
            assert values is not None
            node.replace(exp.convert(values[int(node.name) - 1]))
        return con.execute(transpile(tree, "duckdb", generated=False)).fetchall()

    try:
        for name, rows in _TABLES.items():
            con.execute(f"CREATE SCHEMA IF NOT EXISTS {name.split('.')[0]}")
            kinds = ", ".join(f"{c} {'BIGINT' if c == 'id' else 'VARCHAR'}" for c in rows[0])
            con.execute(f"CREATE TABLE {name} ({kinds})")
            con.executemany(
                f"INSERT INTO {name} VALUES ({', '.join('?' * len(rows[0]))})",
                [list(r.values()) for r in rows],
            )
        con.execute("CREATE UNIQUE INDEX customer_id ON sales.customer (id)")
        keys = run(two.read, None) if two.read is not None else None
        out = [r for s, v in writes(two, keys) for r in run(s, v if keys is not None else None)]
        return answer(two, out, None, keys)[1]
    finally:
        con.close()


@pytest.mark.parametrize("column", ["ssn", "name"], ids=["not served", "masked"])
@pytest.mark.parametrize(("alias", "row"), _ALIKE)
@pytest.mark.parametrize("write", list(_STEPPED))
def test_a_relation_of_old_or_new_in_another_case_round_returning_is_refused_in_steps(
    engine, write, alias, row, column
):
    """On PostgreSQL ``old.c`` under a relation quoted ``"OLD"`` is the target's row before the
    write, which an engine comparing names without letter case reads as that relation's: refused
    by name (V006), nothing written. On DuckDB, which has no such row, the governed write leaves
    the query in the list over the rows it returns; written in steps that list is the write's
    RETURNING, where its qualifier names no relation as PostgreSQL reads it: refused (V003),
    nothing written."""
    sql = (
        f"{_STEPPED[write]} RETURNING (SELECT {row}.{column} FROM "
        f"(SELECT 'q' AS {column}) AS {alias})"
    )
    gov = _gov(dialect=_dialect(engine))
    if _dialect(engine) == "postgres":
        with pytest.raises(PermissionError, match=r"V006\].*another relation"):
            _split_by_key(engine, apply_governance(sql, gov))
        return
    with pytest.raises(PermissionError, match=rf"V003\].*'{row}\.{column}' names no relation"):
        _split_by_key(engine, apply_governance(sql, gov))


@pytest.mark.parametrize("alias", ["old", '"old"', "OLD"])
@pytest.mark.parametrize("write", list(_STEPPED))
def test_a_relation_round_returning_named_old_as_postgresql_folds_it_is_that_relation(write, alias):
    """A relation PostgreSQL reads by ``old`` answers ``old.ssn`` itself: not the target's row,
    whose ``ssn`` the role is not served."""
    governed = apply_governance(
        f"{_STEPPED[write]} RETURNING (SELECT old.ssn FROM (SELECT 'q' AS ssn) AS {alias})",
        _gov(dialect="postgres"),
    )
    assert "'q' AS ssn" in governed, governed


_U = "UPDATE sales.customer AS t SET region = 'z' WHERE t.id IN (1, 2, 3)"
#: A list over the rows a write returns naming a relation nothing in its scope shows: in the
#: write's RETURNING PostgreSQL 18 reads the qualifier as ``old``/``new`` or the target's alias.
_UNSHOWN = {
    "old beside a later item": (
        "SELECT (SELECT s.x FROM (SELECT old.{c} AS x) AS s, (SELECT 'q' AS {c}) AS old) FROM w"
    ),
    "old in an earlier join": (
        "SELECT (SELECT 1 FROM (SELECT 'q' AS {c}) AS a JOIN (SELECT 'q' AS {c}) AS b "
        "ON old.{c} = 'x1' JOIN (SELECT 'q' AS {c}) AS old ON true) FROM w"
    ),
    "the target's alias": (
        "SELECT (SELECT x FROM (SELECT t.{c} AS x) AS s, (SELECT 'q' AS {c}) AS t) FROM w"
    ),
    "a CTE never read": "SELECT (SELECT old.{c}) FROM w",
}


@pytest.mark.parametrize("key", [(), ("id",)], ids=["no key", "by key"])
@pytest.mark.parametrize(
    ("column", "role"),
    [("ssn", "not served"), ("name", "regex masked")],
    ids=["not served", "masked"],
)
@pytest.mark.parametrize("read", list(_UNSHOWN))
def test_a_relation_nothing_shows_over_the_rows_written_is_refused_in_steps(
    read, column, role, key
):
    """Written in steps, the list over the rows the write returns is that write's RETURNING; a
    qualifier no relation answers there is PostgreSQL 18's row before or after the write, or its
    target, so refused (V003): not an unserved column, nor one unmasked."""
    from provisa.pgwire.keyed_writes import split

    lead = f"WITH w AS ({_U} RETURNING t.id)"
    if read == "a CTE never read":
        lead = f"WITH w AS ({_U} RETURNING t.id), old AS (SELECT 'q' AS {column})"
    governed = apply_governance(
        f"{lead} {_UNSHOWN[read].format(c=column)}", _ROLES[role](dialect="postgres")
    )
    with pytest.raises(PermissionError, match=r"V003\]"):
        split(sqlglot.parse_one(governed, read="postgres"), list(key) or None)


@pytest.mark.parametrize("key", [(), ("id",)], ids=["no key", "by key"])
@pytest.mark.parametrize(
    "returned",
    ["upper(old.name)", "old.name || new.name", "old.name = 'sa2'", "length(old.name)"],
)
def test_an_unnamed_item_of_the_rows_written_keeps_the_name_postgresql_gives_it(returned, key):
    """``SELECT *`` over a write returning an expression with no name, written in steps: the
    write returns it unnamed, as the statement in one step does, never ``AS ""``."""
    from provisa.pgwire.keyed_writes import split

    gov = _ROLES["regex masked"](dialect="postgres")
    tree = sqlglot.parse_one(
        apply_governance(f"WITH q AS ({_U} RETURNING {returned}) SELECT * FROM q", gov),
        read="postgres",
    )
    one = tree.find(exp.Returning)
    assert one is not None
    two = split(tree, list(key) or None)
    returning = two.write.args["returning"]
    assert [e.sql("postgres") for e in returning.expressions] == [
        e.sql("postgres") for e in one.expressions
    ], two.write.sql("postgres")


@pytest.mark.parametrize("key", [(), ("id",)], ids=["no key", "by key"])
@pytest.mark.parametrize(
    ("column", "role"),
    [("ssn", "not served"), ("name", "regex masked")],
    ids=["not served", "masked"],
)
def test_a_column_named_by_its_schema_over_the_rows_written_is_refused_in_steps(
    pg, column, role, key
):
    """``sales.customer.c`` names no relation aliased ``customer``: in the write's RETURNING,
    written in steps, PostgreSQL reads it as the unaliased target's column. Refused (V003), not
    an unserved column, nor one unmasked."""
    governed = apply_governance(
        "WITH w AS (UPDATE sales.customer SET region = 'z' WHERE id IN (1, 2, 3) RETURNING id) "
        f"SELECT (SELECT sales.customer.{column} FROM (SELECT 'q' AS {column}) AS customer) "
        "FROM w",
        _ROLES[role](dialect="postgres"),
    )
    with pytest.raises(PermissionError, match=r"V003\]"):
        _split_by_key(pg, governed, key)
