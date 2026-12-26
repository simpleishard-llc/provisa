# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 5b0c9d0e-6c52-4d0b-9a63-0f6f2f4d7c11
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The columns a MERGE names, by where each stands (REQ-039).

A WHEN writes the columns its UPDATE assigns and its INSERT lists; every other column in it is
read: the source's, or one of the target's the role is served as it is. ON and RETURNING read the
target's served columns, masked, as every write's RETURNING does. Each statement runs on PostgreSQL
and on DuckDB, over tables that differ in the columns the role does not read alone: what it does is
the same over both."""

# Requirements: REQ-039

from __future__ import annotations

from typing import Any

import duckdb
import pytest
import sqlglot
from sqlglot import exp

from provisa.compiler.rls import RuleMap, read_rule
from provisa.compiler.stage2 import GovernanceContext
from provisa.compiler.write_admission import WriteNotAdmitted
from provisa.security.masking import MaskingRule, MaskType
from tests.governed_pg import Refused, governed_database
from tests.sql_text import apply_governance

_COLUMNS = {
    1: [("id", "integer"), ("name", "varchar"), ("ssn", "varchar"), ("region", "varchar")],
    2: [("id", "integer"), ("code", "varchar"), ("pin", "varchar"), ("region", "varchar")],
}
_NAMES = {1: ("sales", "customer"), 2: ("hr", "badge")}
_MASKED = MaskingRule(MaskType.constant, value="M")
_DIGITS = MaskingRule(MaskType.regex, pattern="[0-9]", replace="X")


def _rows(private: str) -> dict[str, list[dict[str, Any]]]:
    """Both tables, their ``name``, ``ssn`` and ``pin`` ending in ``private``'s letters."""
    return {
        "sales.customer": [
            {"id": i, "name": f"s{p}", "ssn": f"x{p}", "region": "w"}
            for i, p in enumerate(private, 1)
        ],
        "hr.badge": [
            {"id": i + 1, "code": f"b{i + 1}", "pin": f"p{p}", "region": "e"}
            for i, p in enumerate(private, 1)
        ],
    }


_TABLES = _rows("123")
_OTHER = _rows("987")


def _gov(
    *,
    hidden: bool = True,
    mask: MaskingRule = _MASKED,
    rules: dict[int, str] | None = None,
    dialect: str | None = None,
) -> GovernanceContext:
    """A role that may write customers. ``name`` is masked; ``ssn`` and ``pin`` are not served,
    or with ``hidden=False`` are served masked, no column of either table being withheld.
    ``dialect``: the one both tables' source speaks."""
    gov = GovernanceContext(role_id="writer")
    gov.can_write = True
    gov.full_names = dict(_NAMES)
    for tid, (schema, table) in _NAMES.items():
        gov.table_map[f"{schema}.{table}"] = gov.table_map[table] = tid
        gov.all_columns[tid] = list(_COLUMNS[tid])
        gov.pk_columns[tid] = ["id"]
    private = {1: "ssn", 2: "pin"}
    gov.visible_columns = {
        tid: frozenset(c for c, _ in _COLUMNS[tid] if c != column) if hidden else None
        for tid, column in private.items()
    }
    if dialect is not None:
        gov.dialects = dict.fromkeys(_NAMES, dialect)
    gov.masking_rules = {(1, "name"): (mask, "varchar")}
    if not hidden:
        gov.masking_rules |= {(t, c): (_MASKED, "varchar") for t, c in private.items()}
    gov.rls_rules = RuleMap({t: read_rule(r) for t, r in (rules or {}).items()})
    gov.write_grants[1] = {
        op: {
            "role": "writer",
            "operation": op,
            "columns": [c for c, _ in _COLUMNS[1]] if op != "delete" else [],
            "rows": None,
            "check": None,
            "presets": [],
        }
        for op in ("insert", "update", "delete")
    }
    gov.write_ops[1] = frozenset({"insert", "update", "delete"})
    gov.write_returns_rows[1] = True
    gov.write_refused_forms[1] = frozenset()
    return gov


class _Duck:
    """:class:`tests.governed_pg.GovernedPG`'s ``written``, on DuckDB."""

    def written(self, governed: str, tables: dict[str, list[dict[str, Any]]]):
        from types import SimpleNamespace

        from provisa.transpiler.transpile import transpile

        with duckdb.connect() as con:
            for name, rows in tables.items():
                con.execute(f"CREATE SCHEMA IF NOT EXISTS {name.split('.')[0]}")
                types = {int: "BIGINT", str: "VARCHAR", dict: "STRUCT(v VARCHAR)"}
                kinds = ", ".join(f"{c} {types[type(v)]}" for c, v in rows[0].items())
                con.execute(f"CREATE TABLE {name} ({kinds})")
                con.executemany(
                    f"INSERT INTO {name} VALUES ({', '.join('?' * len(rows[0]))})",
                    [list(r.values()) for r in rows],
                )
            try:
                returned = con.execute(transpile(governed, "duckdb", generated=False)).fetchall()
            except duckdb.Error as exc:
                raise Refused(str(exc)) from exc
            after = {n: sorted(con.execute(f"FROM {n}").fetchall(), key=repr) for n in tables}
            return SimpleNamespace(returned=returned, after=after)


@pytest.fixture(scope="module")
def pg(embedded_postgres):
    import psycopg

    database = governed_database(embedded_postgres, "test_merge_target_columns")
    with psycopg.connect(database.dsn, autocommit=True) as conn:
        conn.execute("CREATE SCHEMA fn")
        conn.execute(
            "CREATE FUNCTION fn.up(text) RETURNS text LANGUAGE sql IMMUTABLE AS 'SELECT upper($1)'"
        )
    return database


@pytest.fixture(params=["postgres", "duckdb"])
def engine(request):
    return request.getfixturevalue("pg") if request.param == "postgres" else _Duck()


def _dialect(engine) -> str:
    return "duckdb" if isinstance(engine, _Duck) else "postgres"


def _after(engine, sql: str, gov: GovernanceContext, tables=_TABLES) -> list[tuple]:
    """The customers after ``sql``, governed by ``gov``."""
    return engine.written(apply_governance(sql, gov), tables).after["sales.customer"]


def _seen(engine, sql: str, gov: GovernanceContext, tables) -> Any:
    """What the role learns of ``tables`` by ``sql``: that it is refused, or each customer's id
    and region after it, which it reads, and the rows it returned."""
    try:
        done = engine.written(apply_governance(sql, gov), tables)
    except (PermissionError, Refused):
        return "refused"
    kept = sorted(((r[0], r[3]) for r in done.after["sales.customer"]), key=repr)
    returned = [] if "RETURNING" not in sql else sorted(done.returned, key=repr)
    return kept, returned


_ON = "MERGE INTO sales.customer AS t USING hr.badge AS b ON t.id = b.id "
_BARE = "MERGE INTO sales.customer USING hr.badge AS b ON customer.id = b.id "
_SETS = "THEN UPDATE SET region = 'z'"

#: A condition over a private column of the target, in each spelling of the column and each place.
_CONDITIONS = {
    "equal": "{c} = '{v}'",
    "reversed": "'{v}' = {c}",
    "in parentheses": "({c} = '{v}') IS TRUE",
    "with another": "b.id > 0 AND {c} = '{v}'",
    "in a case": "CASE WHEN {c} = '{v}' THEN TRUE ELSE FALSE END",
    "greater": "{c} > '{v}'",
    "listed": "{c} IN ('{v}')",
    "in a query": "EXISTS (SELECT 1 FROM hr.badge AS x WHERE {c} = '{v}')",
}
_PRIVATE = {"ssn": "x2", "name": "s2"}
#: A column the role may not read there, or a qualifier that names no relation of the statement.
_NOT_READ = r"V003|V006\] .* names no relation of the statement"


@pytest.mark.parametrize("hidden", [True, False], ids=["not served", "masked"])
@pytest.mark.parametrize("column", list(_PRIVATE))
@pytest.mark.parametrize("condition", list(_CONDITIONS.values()), ids=list(_CONDITIONS))
@pytest.mark.parametrize("spelled", ["t.{}", "T.{}", '"T".{}', "{}"])
def test_a_when_condition_reads_the_source_and_constants(
    engine, spelled, condition, column, hidden
):
    said = condition.format(c=spelled.format(column), v=_PRIVATE[column])
    sql = f"{_ON}WHEN MATCHED AND {said} {_SETS}"
    with pytest.raises(PermissionError, match=_NOT_READ):
        apply_governance(sql, _gov(hidden=hidden))
    assert _seen(engine, sql, _gov(hidden=hidden), _TABLES) == "refused"


_WHENS = {
    "matched delete": "WHEN MATCHED AND {c} = '{v}' THEN DELETE",
    "not matched": "WHEN NOT MATCHED AND {q}.{n} = '{v}' THEN INSERT (id) VALUES (b.id)",
    "by source": "WHEN NOT MATCHED BY SOURCE AND {c} = '{v}' THEN DELETE",
    "set value": "WHEN MATCHED THEN UPDATE SET region = {c}",
    "set comparison": "WHEN MATCHED THEN UPDATE SET region = CAST(({c} = '{v}') AS text)",
    "set list": "WHEN MATCHED THEN UPDATE SET (region) = ROW({c})",
    "insert value": "WHEN NOT MATCHED THEN INSERT (id, region) VALUES (b.id, {q}.{n})",
    "insert comparison": (
        "WHEN NOT MATCHED THEN INSERT (id, region) VALUES (b.id, CAST(({q}.{n} = '{v}') AS text))"
    ),
    "matched insert": "WHEN MATCHED THEN INSERT (id, region) VALUES (9, {c})",
    "by source insert": "WHEN NOT MATCHED BY SOURCE THEN INSERT (id, region) VALUES (9, {c})",
}


@pytest.mark.parametrize("hidden", [True, False], ids=["not served", "masked"])
@pytest.mark.parametrize("column", list(_PRIVATE))
@pytest.mark.parametrize("when", list(_WHENS.values()), ids=list(_WHENS))
@pytest.mark.parametrize("head,q", [(_ON, "t"), (_BARE, "customer"), (_BARE, "CUSTOMER")])
@pytest.mark.parametrize("bare", [False, True], ids=["qualified", "bare"])
def test_every_when_reads_the_source_and_constants(head, q, bare, when, column, hidden):
    c = column if bare else f"{q}.{column}"
    sql = head + when.format(c=c, q=q, n=column, v=_PRIVATE[column])
    with pytest.raises(PermissionError, match=_NOT_READ):
        apply_governance(sql, _gov(hidden=hidden))


_READS = {
    "on masked": _ON[:-1].replace("b.id", "b.id AND t.name = 's2'") + f" WHEN MATCHED {_SETS}",
    "on masked reversed": f"{_ON}AND 's2' = t.name WHEN MATCHED {_SETS}",
    "on another case": f"{_ON}AND T.name = 's2' WHEN MATCHED {_SETS}",
    "on another case quoted": f"{_ON}AND \"T\".name = 's2' WHEN MATCHED {_SETS}",
    "on table name": f"{_BARE}AND CUSTOMER.name = 's2' WHEN MATCHED {_SETS}",
    "on column in another case": f"{_ON}AND t.NAME = 's2' WHEN MATCHED {_SETS}",
    "on not served": f"{_ON}AND t.ssn = 'x2' WHEN MATCHED {_SETS}",
    "on whole row": f"{_ON}AND CAST(ROW(t.*) AS text) LIKE '%2%' WHEN MATCHED {_SETS}",
    "on row function": f"{_ON}AND CAST(t.row_to_json AS text) LIKE '%s2%' WHEN MATCHED {_SETS}",
    "on dotted call": f"{_ON}AND t.name.upper() = 'S2' WHEN MATCHED {_SETS}",
    "on bare dotted call": f"{_ON}AND ssn.upper() = 'X2' WHEN MATCHED {_SETS}",
    "on columns": f"{_ON}AND COLUMNS('ssn') = 'x2' WHEN MATCHED {_SETS}",
    "when dotted call": f"{_ON}WHEN MATCHED AND ssn.upper() = 'X2' {_SETS}",
    "when dotted call of the target": f"{_ON}WHEN MATCHED AND t.name.upper() = 'S2' {_SETS}",
    "when call of a call": f"{_ON}WHEN MATCHED AND upper(ssn).lower() = 'x2' {_SETS}",
    "when dotted call in a query": (
        f"{_ON}WHEN MATCHED AND EXISTS (SELECT 1 FROM hr.badge AS x WHERE ssn.upper() = 'X2') "
        f"{_SETS}"
    ),
    "set dotted call": f"{_ON}WHEN MATCHED THEN UPDATE SET region = ssn.upper()",
    "insert dotted call": (
        f"{_ON}WHEN NOT MATCHED BY SOURCE THEN INSERT (id, region) VALUES (9, ssn.upper())"
    ),
    "insert bare": f"{_ON}WHEN NOT MATCHED THEN INSERT (id, region) VALUES (b.id, ssn)",
    "returning dotted call": f"{_ON}WHEN MATCHED {_SETS} RETURNING ssn.upper()",
    "returning call of a call": f"{_ON}WHEN MATCHED {_SETS} RETURNING upper(ssn).lower()",
    "returning columns": f"{_ON}WHEN MATCHED {_SETS} RETURNING COLUMNS('ssn')",
    "returning star in a call": f"{_ON}WHEN MATCHED {_SETS} RETURNING to_json(*)",
    "on source": f"{_ON}AND b.pin = 'p2' WHEN MATCHED {_SETS}",
    "when source": f"{_ON}WHEN MATCHED AND b.pin = 'p2' {_SETS}",
    "set source": f"{_ON}WHEN MATCHED THEN UPDATE SET region = b.pin",
    "returning masked": f"{_ON}WHEN MATCHED {_SETS} RETURNING t.name",
    "returning not served": f"{_ON}WHEN MATCHED {_SETS} RETURNING t.ssn",
    "returning another case": f"{_ON}WHEN MATCHED {_SETS} RETURNING T.name",
    "returning another case not served": f"{_ON}WHEN MATCHED {_SETS} RETURNING T.ssn",
    "returning table name": f"{_BARE}WHEN MATCHED {_SETS} RETURNING CUSTOMER.name",
    "returning column in another case": f"{_ON}WHEN MATCHED {_SETS} RETURNING NAME, T.NAME",
    "returning comparison": f"{_ON}WHEN MATCHED {_SETS} RETURNING T.name = 's2'",
    "returning whole row": f"{_ON}WHEN MATCHED {_SETS} RETURNING CAST(t AS text)",
    "returning row": f"{_ON}WHEN MATCHED {_SETS} RETURNING ROW(t.*)",
    "returning old": f"{_ON}WHEN MATCHED {_SETS} RETURNING old.name",
    "returning star": f"{_ON}WHEN MATCHED {_SETS} RETURNING *",
}


@pytest.mark.parametrize("hidden", [True, False], ids=["not served", "masked"])
@pytest.mark.parametrize("sql", list(_READS.values()), ids=list(_READS))
def test_a_merge_does_the_same_whatever_the_role_does_not_read_holds(engine, sql, hidden):
    gov = lambda: _gov(hidden=hidden)  # noqa: E731
    assert _seen(engine, sql, gov(), _TABLES) == _seen(engine, sql, gov(), _OTHER)


def test_on_reads_a_masked_column_as_its_mask(engine):
    sql = f"{_ON}AND t.name = '{{}}' WHEN MATCHED {_SETS}"
    changed = [(1, "s1", "x1", "w"), (2, "s2", "x2", "z"), (3, "s3", "x3", "z")]
    assert _after(engine, sql.format("M"), _gov()) == changed
    assert _after(engine, sql.format("s2"), _gov()) == [
        tuple(r.values()) for r in _TABLES["sales.customer"]
    ]
    assert _after(engine, sql.format("sX"), _gov(mask=_DIGITS)) == changed


@pytest.mark.parametrize("carried", [False, True], ids=["as written", "carried in one statement"])
def test_a_by_source_merge_reads_a_source_by_its_name(pg, carried):
    """A source that goes by the aliased target's table name is what that name reads, on DuckDB,
    which has the clause, and carried to PostgreSQL 16, which has not."""
    from provisa.pgwire._pipeline import _carry_by_source

    def left(ssn: str) -> list[int]:
        sql = (
            "MERGE INTO sales.customer AS t USING (SELECT 2 AS id, 'q' AS ssn) AS customer "
            f"ON t.id = customer.id AND customer.ssn = '{ssn}' "
            "WHEN NOT MATCHED BY SOURCE THEN DELETE"
        )
        governed = apply_governance(sql, _gov(dialect="postgres" if carried else "duckdb"))
        if carried:
            statement = _carry_by_source(sqlglot.parse_one(governed, read="postgres"))
            governed = statement.sql(dialect="postgres")
        done = (pg if carried else _Duck()).written(governed, _TABLES)
        return [r[0] for r in done.after["sales.customer"]]

    # A table of the same name in another schema is not the target either.
    merge = (
        "MERGE INTO sales.customer AS t USING hr.customer ON t.id = hr.customer.id AND "
        "hr.customer.region = 'e' WHEN NOT MATCHED BY SOURCE THEN DELETE"
    )
    statement = sqlglot.parse_one(merge, read="postgres")
    on = _carry_by_source(statement).args["using"].find(exp.Join).args["on"]
    assert {c.sql() for c in on.find_all(exp.Column) if c.args.get("db")} == {
        "hr.customer.id",
        "hr.customer.region",
    }

    assert left("q") == [2]
    assert left("x2") == []  # the target's own value, which that name does not read


def test_a_merge_states_its_join_in_on():
    sql = f"MERGE INTO sales.customer AS t USING hr.badge AS b USING (id) WHEN MATCHED {_SETS}"
    with pytest.raises(PermissionError, match="V006"):
        apply_governance(sql, _gov())


def test_on_and_returning_refuse_a_faked_column():
    fake = MaskingRule(MaskType.fake, fake="name")
    for sql in (
        f"{_ON}AND t.name = 's2' WHEN MATCHED {_SETS}",
        f"{_ON}WHEN MATCHED {_SETS} RETURNING t.name",
    ):
        with pytest.raises(PermissionError, match="V006"):
            apply_governance(sql, _gov(mask=fake))


@pytest.mark.parametrize("column", ["id", "name", "ssn"])
@pytest.mark.parametrize("version", ["old", "OLD", "new"])
def test_returning_reads_old_and_new_as_the_target_on_postgres_alone(version, column):
    """``old`` and ``new`` are the target's rows before the MERGE and after it, which PostgreSQL
    18 returns, governed as the target is (tests/unit/test_returning_old_new.py); an engine that
    has no such form refuses them by name."""
    sql = f"{_ON}WHEN MATCHED {_SETS} RETURNING {version}.{column}"
    with pytest.raises(PermissionError, match=r"V006\] RETURNING old and new"):
        apply_governance(sql, _gov(dialect="duckdb"))
    if column == "ssn":
        with pytest.raises(PermissionError, match="V003"):
            apply_governance(sql, _gov(dialect="postgres"))
        return
    governed = apply_governance(sql, _gov(dialect="postgres"))
    returning = sqlglot.parse_one(governed, read="postgres").args["returning"]
    assert ("'M'" in returning.sql()) == (column == "name"), governed


@pytest.mark.parametrize("source", ["b", "ssn"])
@pytest.mark.parametrize(
    "merge",
    [
        "AND {}ssn.v = 'x2' WHEN MATCHED THEN DELETE",
        "WHEN MATCHED AND {}ssn.v = 'x2' THEN DELETE",
        "WHEN MATCHED THEN UPDATE SET region = {}ssn.v",
        "WHEN MATCHED THEN UPDATE SET region = 'z' RETURNING {}ssn.v",
    ],
)
@pytest.mark.parametrize("target", ["", "t."])
def test_a_field_of_a_column_is_read_as_the_column(target, merge, source):
    """Whatever the source is called: a name is a relation's, or it is the column's."""
    head = f"MERGE INTO sales.customer AS t USING hr.badge AS {source} ON t.id = {source}.id "
    with pytest.raises(PermissionError, match=_NOT_READ):
        apply_governance(head + merge.format(target), _gov())


@pytest.mark.parametrize("name", ["photo_urls", '"photo_urls"', '"photoUrls"'])
def test_a_masked_column_is_read_masked_by_whichever_name_reads_it(name):
    gov = _gov(hidden=False, dialect="duckdb")
    gov.all_columns[1].append(("photoUrls", "varchar"))
    gov.masking_rules[(1, "photoUrls")] = (_MASKED, "varchar")
    for operation in ("insert", "update"):
        gov.write_grants[1][operation]["columns"].append("photoUrls")
    rows = [{**r, "photoUrls": "p"} for r in _TABLES["sales.customer"]]
    tables = {**_TABLES, "sales.customer": rows}
    unchanged = [(r["id"], r["region"]) for r in rows]

    def regions(value: str) -> list[tuple]:
        sql = f"{_ON}AND t.{name} = '{value}' WHEN MATCHED {_SETS}"
        after = _Duck().written(apply_governance(sql, gov), tables).after["sales.customer"]
        return [(r[0], r[3]) for r in after]

    assert regions("p") == unchanged
    assert regions("M") != unchanged
    for read in (f"t.{name}", name):
        sql = f"{_ON}WHEN MATCHED {_SETS} RETURNING {read}"
        returned = _Duck().written(apply_governance(sql, gov), tables).returned
        assert set(returned) == {("M",)}
    with pytest.raises(PermissionError, match="V003"):
        apply_governance(f"{_ON}WHEN MATCHED {_SETS} RETURNING t.photourls", gov)  # no such name


def test_a_row_rule_of_the_target_refuses_the_merge():
    with pytest.raises(WriteNotAdmitted):
        apply_governance(f"{_ON}WHEN MATCHED {_SETS}", _gov(rules={1: "id < 3"}))


_MERGES = {
    # An ordinary upsert: the columns it assigns and lists are the target's.
    "upsert": (
        f"{_ON}WHEN MATCHED THEN UPDATE SET region = b.region, name = b.code "
        "WHEN NOT MATCHED THEN INSERT (id, name, ssn, region) VALUES (b.id, b.code, 'n', b.region)",
        [(1, "s1", "x1", "w"), (2, "b2", "x2", "e"), (3, "b3", "x3", "e"), (4, "b4", "n", "e")],
    ),
    "another case": (
        "MERGE INTO sales.customer AS T USING hr.badge AS B ON T.ID = B.ID "
        "WHEN MATCHED AND B.ID > 2 THEN UPDATE SET REGION = B.REGION",
        [(1, "s1", "x1", "w"), (2, "s2", "x2", "w"), (3, "s3", "x3", "e")],
    ),
    "source condition": (
        f"{_ON}WHEN MATCHED AND b.code = 'b2' THEN DELETE",
        [(1, "s1", "x1", "w"), (3, "s3", "x3", "w")],
    ),
    "source in a query": (
        f"{_ON}WHEN MATCHED AND EXISTS (SELECT 1 FROM hr.badge AS x JOIN hr.badge AS y USING (id) "
        "WHERE x.id = b.id AND x.code = 'b2') THEN DELETE",
        [(1, "s1", "x1", "w"), (3, "s3", "x3", "w")],
    ),
    # No row of the target matched: an unqualified name is the source's.
    "bare source names": (
        f"{_ON}WHEN NOT MATCHED AND code = 'b4' THEN INSERT (id, name, region) "
        "VALUES (id, upper(code), region)",
        [(1, "s1", "x1", "w"), (2, "s2", "x2", "w"), (3, "s3", "x3", "w"), (4, "B4", None, "e")],
    ),
    # The source goes by the target table's name, the target by its alias.
    "source named as the target's table": (
        "MERGE INTO sales.customer AS t USING (SELECT 2 AS id, 's2' AS name, 'q' AS region) "
        "AS customer ON t.id = customer.id AND customer.name = 's2' "
        "WHEN MATCHED AND customer.name = 's2' THEN UPDATE SET region = customer.region",
        [(1, "s1", "x1", "w"), (2, "s2", "x2", "q"), (3, "s3", "x3", "w")],
    ),
}


@pytest.mark.parametrize("sql,after", list(_MERGES.values()), ids=list(_MERGES))
def test_a_merge_of_what_the_role_reads_writes_its_rows(engine, sql, after):
    assert _after(engine, sql, _gov()) == after


def test_a_function_named_in_full_reads_its_arguments(pg):
    sql = f"{_ON}WHEN MATCHED AND pg_catalog.upper(b.code) = 'B2' THEN DELETE"
    assert _after(pg, sql, _gov()) == [(1, "s1", "x1", "w"), (3, "s3", "x3", "w")]


def test_a_dotted_call_reads_a_column_of_the_source():
    sql = f"{_ON}WHEN MATCHED AND b.code.upper() = 'B2' THEN DELETE"
    assert _after(_Duck(), sql, _gov()) == [(1, "s1", "x1", "w"), (3, "s3", "x3", "w")]


def test_returning_reads_the_targets_served_columns_masked():
    """On DuckDB: the embedded PostgreSQL is 16, whose MERGE has no RETURNING."""
    sql = f"{_ON}WHEN MATCHED {_SETS} RETURNING T.ID, t.name, NAME AS n, T.region = 'z'"
    done = _Duck().written(apply_governance(sql, _gov()), _TABLES)
    assert sorted(done.returned) == [(2, "M", "M", True), (3, "M", "M", True)]


def test_a_merge_reads_its_sources_rows_by_the_roles_rule(engine):
    gov = _gov(rules={2: "code <> 'b2'"})
    assert _after(engine, f"{_ON}WHEN MATCHED {_SETS}", gov) == [
        (1, "s1", "x1", "w"),
        (2, "s2", "x2", "w"),
        (3, "s3", "x3", "z"),
    ]


@pytest.mark.parametrize("column", ["ssn", "name"])
def test_a_conflict_update_and_an_update_read_a_comparison_as_any_value(engine, column):
    """An assignment is told by its place in ON CONFLICT DO UPDATE and UPDATE alike."""
    value = f"CAST((t.{column} = '{_PRIVATE[column]}') AS text)"
    insert = "INSERT INTO sales.customer AS t (id, region) VALUES (2, 'q') ON CONFLICT (id) DO "
    for sql in (
        f"{insert}UPDATE SET region = {value}",
        f"{insert}UPDATE SET region = 'z' WHERE t.{column} = '{_PRIVATE[column]}'",
    ):
        with pytest.raises(PermissionError, match="V003"):
            apply_governance(sql, _gov())
    sql = f"UPDATE sales.customer AS t SET region = {value}"
    assert _seen(engine, sql, _gov(), _TABLES) == _seen(engine, sql, _gov(), _OTHER)


_WRITES = {
    "update": "UPDATE sales.customer AS t SET region = 'z' WHERE t.id = 2",
    "update from": (
        "UPDATE sales.customer AS t SET region = b.code FROM hr.badge AS b WHERE t.id = b.id"
    ),
    "delete": "DELETE FROM sales.customer AS t WHERE t.id = 2",
    "insert": "INSERT INTO sales.customer AS t (id, region) VALUES (9, 'q')",
    "upsert": (
        "INSERT INTO sales.customer AS t (id, region) VALUES (2, 'q') "
        "ON CONFLICT (id) DO UPDATE SET region = excluded.region"
    ),
    "merge": f"{_ON}WHEN MATCHED {_SETS}",
}
_FAKED = MaskingRule(MaskType.fake, fake="name")
_NAMED = ["name", "t.name", "T.NAME", "customer.name", "upper(name)", "name.upper()"]
_WHOLE = ["*", "t.*", "to_json(t)", "CAST(t AS text)", "ROW(t.*)", "COLUMNS('name')", "to_json(*)"]


@pytest.mark.parametrize("hidden", [True, False], ids=["column list", "no column list"])
@pytest.mark.parametrize("write", list(_WRITES.values()), ids=list(_WRITES))
@pytest.mark.parametrize(
    "read",
    [
        *_NAMED,
        *_WHOLE,
        "(SELECT t.name)",
        "(SELECT name)",
        "(SELECT max(x.id) FROM hr.badge AS x WHERE x.code = t.name)",
    ],
)
def test_no_write_returns_a_faked_column(write, read, hidden):
    """Its value is computed where it is served: the row's own is not the role's to read."""
    with pytest.raises(PermissionError, match=f"V006|{_NOT_READ}"):
        apply_governance(f"{write} RETURNING {read}", _gov(mask=_FAKED, hidden=hidden))


_RETURNED = {"update": [(2, "z")], "delete": [(2, "w")], "insert": [(9, "q")]}


@pytest.mark.parametrize("write", list(_RETURNED))
def test_a_write_returns_the_other_columns_of_a_table_with_a_faked_one(engine, write):
    governed = apply_governance(
        f"{_WRITES[write]} RETURNING id, region", _gov(mask=_FAKED, dialect=_dialect(engine))
    )
    assert engine.written(governed, _TABLES).returned == _RETURNED[write]


@pytest.mark.parametrize("write", list(_RETURNED))
def test_a_query_in_returning_reads_the_other_columns_of_a_table_with_a_faked_one(pg, write):
    """On PostgreSQL: DuckDB takes no write in a WITH, which this form is read through."""
    governed = apply_governance(
        f"{_WRITES[write]} RETURNING t.id, (SELECT t.region)",
        _gov(mask=_FAKED, dialect="postgres"),
    )
    assert pg.written(governed, _TABLES).returned == _RETURNED[write]


def _with_secret(tables: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    """``tables``, each customer with a column ``secret`` the model does not know."""
    kept = dict(tables)
    kept["sales.customer"] = [
        {**row, "secret": {"v": row["ssn"]}} for row in tables["sales.customer"]
    ]
    return kept


@pytest.mark.parametrize("hidden", [True, False], ids=["column list", "no column list"])
@pytest.mark.parametrize("write", list(_WRITES.values()), ids=list(_WRITES))
@pytest.mark.parametrize(
    "read", ["secret", "SECRET", "t.secret", "secret.v", "CAST(secret AS text)", "to_json(secret)"]
)
def test_no_write_returns_a_column_the_model_does_not_know(engine, write, read, hidden):
    gov = lambda: _gov(hidden=hidden, dialect=_dialect(engine))  # noqa: E731
    sql = f"{write} RETURNING {read}"
    if " FROM hr.badge" not in write or read != "t.secret":
        # Those rows are read as the role reads them: the engine finds no such column in them.
        with pytest.raises(PermissionError, match=_NOT_READ):
            apply_governance(sql, gov())
    assert _seen(engine, sql, gov(), _with_secret(_TABLES)) == "refused"


def test_an_update_from_returns_the_row_as_the_role_reads_it(engine):
    sql = f"{_WRITES['update from']} AND t.id = 2 RETURNING CAST(t AS text)"
    [[row]] = engine.written(
        apply_governance(sql, _gov(dialect=_dialect(engine))), _with_secret(_TABLES)
    ).returned
    assert "M" in row and "s2" not in row and "x2" not in row


_NAMED_SECRET = "MERGE INTO sales.customer AS t USING {} AS secret ON t.id = secret.id "
_SOURCES = {
    "table": "hr.badge",
    "query": "(SELECT 2 AS id, 'q' AS w)",
    "joined": "(SELECT x.id, y.code FROM hr.badge AS x JOIN hr.badge AS y ON x.id = y.id)",
}


@pytest.mark.parametrize("hidden", [True, False], ids=["column list", "no column list"])
@pytest.mark.parametrize("source", list(_SOURCES.values()), ids=list(_SOURCES))
@pytest.mark.parametrize(
    "merge",
    [
        "AND secret.v = 'x2' WHEN MATCHED THEN DELETE",
        "WHEN MATCHED AND secret.v = 'x2' THEN DELETE",
        "WHEN MATCHED THEN UPDATE SET region = secret.v",
        "WHEN MATCHED THEN UPDATE SET region = (SELECT max(secret.v) FROM hr.badge AS secret)",
        "WHEN MATCHED THEN UPDATE SET region = 'z' RETURNING secret.v",
    ],
)
def test_a_sources_alias_is_not_a_column_of_the_target(engine, merge, source, hidden):
    sql = _NAMED_SECRET.format(source) + merge
    gov = lambda: _gov(hidden=hidden, dialect=_dialect(engine))  # noqa: E731
    assert _seen(engine, sql, gov(), _with_secret(_TABLES)) == "refused"


def test_a_sources_column_is_read_under_an_alias_the_target_has_a_column_by(engine):
    sql = (
        _NAMED_SECRET.format("(SELECT 2 AS id, 'q' AS v)")
        + "AND secret.v = 'q' WHEN MATCHED AND secret.v = 'q' THEN UPDATE SET region = secret.v"
    )
    after = _after(engine, sql, _gov(dialect=_dialect(engine)), _with_secret(_TABLES))
    assert [r[3] for r in after] == ["w", "q", "w"]


#: A MERGE that reads what the role is served, and each customer's region after it, by engine
#: where they differ; None: refused, as DuckDB may read the name as a column's.
_ANSWERED: dict[str, tuple[str, list[str] | None, list[str] | None]] = {
    "bare source column": ("WHEN MATCHED THEN UPDATE SET region = code", *[["w", "b2", "b3"]] * 2),
    "bare source column in a condition": (
        f"WHEN MATCHED AND 'b2' = code {_SETS}",
        *[["w", "z", "w"]] * 2,
    ),
    "bare column of a query": (
        "WHEN MATCHED THEN UPDATE SET region = (SELECT max(code) FROM hr.badge)",
        *[["w", "b4", "b4"]] * 2,
    ),
    "bare column of a query's condition": (
        f"WHEN MATCHED AND b.id IN (SELECT id FROM hr.badge WHERE code = 'b2') {_SETS}",
        *[["w", "z", "w"]] * 2,
    ),
    "output a query orders by": (
        "WHEN MATCHED THEN UPDATE SET region = "
        "(SELECT x.code AS c FROM hr.badge AS x ORDER BY c LIMIT 1)",
        *[["w", "b2", "b2"]] * 2,
    ),
    "relation of an outer query": (
        "WHEN MATCHED THEN UPDATE SET region = (SELECT max(x.code) FROM hr.badge AS x "
        "WHERE EXISTS (SELECT 1 FROM hr.badge AS y WHERE y.id = x.id AND x.id = b.id))",
        *[["w", "b2", "b3"]] * 2,
    ),
    "relation named as the target": (
        f"WHEN MATCHED AND EXISTS (SELECT 1 FROM hr.badge AS t WHERE t.code = 'b9') {_SETS}",
        *[["w", "w", "w"]] * 2,
    ),
    "named window": (
        "WHEN MATCHED THEN UPDATE SET region = (SELECT max(q.c) FROM (SELECT "
        "first_value(x.code) OVER win AS c FROM hr.badge AS x WINDOW win AS (ORDER BY x.id)) AS q)",
        *[["w", "b2", "b2"]] * 2,
    ),
    "target column in a condition": (
        f"WHEN MATCHED AND t.region = 'w' AND b.id = 2 {_SETS}",
        *[["w", "z", "w"]] * 2,
    ),
    "target column in a value": (
        "WHEN MATCHED THEN UPDATE SET region = T.region || b.code",
        *[["w", "wb2", "wb3"]] * 2,
    ),
    "comparison of target columns": (
        "WHEN MATCHED THEN UPDATE SET region = CASE WHEN t.id = 2 THEN 'q' ELSE t.region END",
        *[["w", "q", "w"]] * 2,
    ),
    "relation joined for its rows alone": (
        "WHEN MATCHED THEN UPDATE SET region = (SELECT code FROM hr.badge AS x "
        "SEMI JOIN (SELECT 3 AS id, 'b3' AS ssn) AS y ON x.id = y.id AND ssn = x.code)",
        *[["w", "b3", "b3"]] * 2,
    ),
    "relation joined after one joined for its rows": (
        "WHEN MATCHED THEN UPDATE SET region = (SELECT max(q.v) FROM hr.badge AS x "
        "ANTI JOIN (SELECT 2 AS id) AS y ON x.id = y.id "
        "JOIN (SELECT 3 AS id, 'q' AS v) AS q ON q.id = x.id)",
        *[["w", "q", "q"]] * 2,
    ),
    "target beside a relation joined for its rows": (
        "WHEN MATCHED THEN UPDATE SET region = (SELECT t.region FROM hr.badge AS x "
        "SEMI JOIN (SELECT 2 AS id, 'q' AS region) AS y ON x.id = y.id)",
        *[["w", "w", "w"]] * 2,
    ),
    "source's row in a derived table": (
        "WHEN MATCHED THEN UPDATE SET region = (SELECT z.code FROM (SELECT b.*) AS z)",
        *[["w", "b2", "b3"]] * 2,
    ),
    "source's row in a derived table of a condition": (
        "WHEN MATCHED AND EXISTS (SELECT 1 FROM (SELECT b.*) AS z WHERE z.code = 'b2') "
        "THEN UPDATE SET region = 'z'",
        *[["w", "z", "w"]] * 2,
    ),
    "source's row in a query": (
        "WHEN MATCHED THEN UPDATE SET region = "
        "(SELECT max(x.code) FROM hr.badge AS x WHERE EXISTS (SELECT b.*))",
        *[["w", "b4", "b4"]] * 2,
    ),
    "lambda": (
        f"WHEN MATCHED AND len(list_filter([b.id], x -> x > 2)) = 1 {_SETS}",
        None,
        ["w", "w", "z"],
    ),
    "function of a schema": (
        f"WHEN MATCHED AND fn.up(b.code) = 'B2' {_SETS}",
        ["w", "z", "w"],
        None,
    ),
    "function of a schema in ON": (
        f"AND fn.up(b.code) = 'B2' WHEN MATCHED {_SETS}",
        ["w", "z", "w"],
        None,
    ),
    "function of a schema in a value": (
        "WHEN MATCHED THEN UPDATE SET region = fn.up(b.code)",
        ["w", "B2", "B3"],
        None,
    ),
}


@pytest.mark.parametrize("hidden", [True, False], ids=["column list", "no column list"])
@pytest.mark.parametrize("merge,on_pg,on_duck", list(_ANSWERED.values()), ids=list(_ANSWERED))
def test_a_merge_reads_what_the_role_is_served(engine, merge, on_pg, on_duck, hidden):
    dialect = _dialect(engine)
    expected = on_pg if dialect == "postgres" else on_duck
    gov = _gov(hidden=hidden, dialect=dialect)
    if expected is None:
        with pytest.raises(PermissionError, match="V003"):
            apply_governance(_ON + merge, gov)
        return
    assert [r[3] for r in _after(engine, _ON + merge, gov, _with_secret(_TABLES))] == expected


_FOR_ROWS = "(SELECT 2 AS id, 'a' AS ssn, 'a' AS name, 'a' AS v)"
#: A value read beside a relation a join takes for its rows alone, which gives no column past the
#: join's own ON. Each names a column of that relation's.
_BESIDE = {
    "bare": "SELECT {c} FROM hr.badge AS x {join} {rows} AS y ON x.id = y.id LIMIT 1",
    "in a star": "SELECT {c} FROM (SELECT * FROM hr.badge AS x {join} {rows} AS y ON x.id = y.id) "
    "AS z LIMIT 1",
    "in a condition": "SELECT max(x.code) FROM hr.badge AS x {join} {rows} AS y ON x.id = y.id "
    "WHERE {c} LIKE '%2%'",
    "in a later join": "SELECT max(x.code) FROM hr.badge AS x {join} {rows} AS y ON x.id = y.id "
    "JOIN (SELECT 'x2' AS q) AS w ON {c} = w.q",
    "in a later query": "SELECT max(w.q) FROM hr.badge AS x {join} {rows} AS y ON x.id = y.id "
    "CROSS JOIN LATERAL (SELECT {c} AS q) AS w",
    "in parentheses": "SELECT max({c}) FROM (hr.badge AS x {join} {rows} AS y ON x.id = y.id)",
    "in a CTE": "WITH z AS (SELECT * FROM hr.badge AS x {join} {rows} AS y ON x.id = y.id) "
    "SELECT max({c}) FROM z",
    "named as the target": "SELECT max(t.{c}) FROM hr.badge AS x {join} {rows} AS t ON x.id = t.id",
    "named as a column": "SELECT max(secret.v) FROM hr.badge AS x {join} {rows} AS secret "
    "ON x.id = secret.id",
}


@pytest.mark.parametrize("hidden", [True, False], ids=["column list", "no column list"])
@pytest.mark.parametrize("column", ["ssn", "name"])
@pytest.mark.parametrize("join", ["SEMI JOIN", "ANTI JOIN", "LEFT SEMI JOIN"])
@pytest.mark.parametrize("beside", list(_BESIDE.values()), ids=list(_BESIDE))
@pytest.mark.parametrize(
    "merge",
    [
        "WHEN MATCHED THEN UPDATE SET region = ({})",
        f"WHEN MATCHED AND EXISTS ({{}}) {_SETS}",
    ],
    ids=["value", "condition"],
)
def test_a_relation_joined_for_its_rows_gives_no_column(
    engine, merge, beside, join, column, hidden
):
    sql = _ON + merge.format(beside.format(c=column, join=join, rows=_FOR_ROWS))
    gov = _gov(hidden=hidden, dialect=_dialect(engine))
    with pytest.raises(PermissionError, match="V003"):
        apply_governance(sql, gov)


@pytest.mark.parametrize("read", ["z.pin", "pin", "z.ssn"])
def test_a_sources_row_gives_only_what_the_role_is_served(read):
    sql = f"{_ON}WHEN MATCHED THEN UPDATE SET region = (SELECT {read} FROM (SELECT b.*) AS z)"
    with pytest.raises(PermissionError, match="V003"):
        apply_governance(sql, _gov(dialect="duckdb"))


@pytest.mark.parametrize("hidden", [True, False], ids=["column list", "no column list"])
@pytest.mark.parametrize("read", ["z.ssn", "ssn", "z.name", "z.secret", "count(*)"])
def test_the_targets_row_is_read_by_no_star(engine, read, hidden):
    sql = (
        f"{_ON}WHEN MATCHED THEN UPDATE SET region = "
        f"(SELECT CAST({read} AS text) FROM (SELECT t.*) AS z)"
    )
    with pytest.raises(PermissionError, match="V003"):
        apply_governance(sql, _gov(hidden=hidden, dialect=_dialect(engine)))


@pytest.mark.parametrize("hidden", [True, False], ids=["column list", "no column list"])
@pytest.mark.parametrize(
    "merge",
    [
        "AND len(list_filter([1], t -> t.ssn = 'x2')) = 1 WHEN MATCHED THEN DELETE",
        "WHEN MATCHED AND len(list_filter([1], T -> t.name = 's2')) = 1 THEN DELETE",
        "WHEN MATCHED THEN UPDATE SET region = list_transform([1], t -> t.ssn)[1]",
        "WHEN MATCHED THEN UPDATE SET region = 'z' RETURNING list_transform([1], t -> t.ssn)",
    ],
)
def test_a_lambdas_parameter_does_not_hide_the_target(merge, hidden):
    """DuckDB reads ``t.ssn`` as the relation's column, though ``t`` is the parameter too."""
    gov = lambda: _gov(hidden=hidden, dialect="duckdb")  # noqa: E731
    with pytest.raises(PermissionError, match="V003"):
        apply_governance(_ON + merge, gov())
    assert _seen(_Duck(), _ON + merge, gov(), _TABLES) == "refused"


def test_a_schemas_function_is_refused_where_nothing_names_the_dialect():
    """Nor does calling one hide what it is called with."""
    call = f"{_ON}WHEN MATCHED AND fn.up({{}}) = 'B2' THEN DELETE"
    with pytest.raises(PermissionError, match="V003"):
        apply_governance(call.format("b.code"), _gov())
    with pytest.raises(PermissionError, match="V003"):
        apply_governance(call.format("t.ssn"), _gov(dialect="postgres"))


@pytest.mark.parametrize("column", ["name", "t.name"])
@pytest.mark.parametrize(
    "merge", ["WHEN MATCHED AND {} = 's2' THEN DELETE", "WHEN MATCHED THEN UPDATE SET region = {}"]
)
def test_a_when_reads_no_faked_column(merge, column):
    with pytest.raises(PermissionError, match="V006"):
        apply_governance(_ON + merge.format(column), _gov(mask=_FAKED))


@pytest.mark.parametrize("hidden", [True, False], ids=["column list", "no column list"])
def test_a_whens_where_is_its_condition(engine, hidden):
    gov = lambda: _gov(hidden=hidden, dialect=_dialect(engine))  # noqa: E731
    update = f"{_ON}WHEN MATCHED {{}}THEN UPDATE SET region = 'z' WHERE {{}}"
    for sql, regions in (
        (update.format("", "b.code = 'b2'"), ["w", "z", "w"]),
        (update.format("AND b.id > 2 ", "b.code = 'b2' OR b.code = 'b3'"), ["w", "w", "z"]),
        (update.format("", "t.id = 3"), ["w", "w", "z"]),
        (
            f"{_ON}WHEN NOT MATCHED THEN INSERT (id, region) VALUES (b.id, 'n') WHERE b.id = 2",
            ["w", "w", "w"],
        ),
        (
            f"{_ON}WHEN NOT MATCHED THEN INSERT (id, region) VALUES (b.id, 'n') WHERE b.id = 4 "
            "WHEN MATCHED THEN DELETE",
            ["w", "n"],
        ),
    ):
        assert [r[3] for r in _after(engine, sql, gov())] == regions
    with pytest.raises(PermissionError, match="V003"):
        apply_governance(update.format("", "t.ssn = 'x2'"), gov())


def test_a_whens_where_is_refused_where_a_later_when_would_take_its_row():
    sql = f"{_ON}WHEN MATCHED THEN UPDATE SET region = 'z' WHERE b.id = 2 WHEN MATCHED THEN DELETE"
    with pytest.raises(PermissionError, match=r"V006\] a MERGE's UPDATE or INSERT may not hold"):
        apply_governance(sql, _gov())


@pytest.mark.parametrize(
    "merge,written",
    [
        ("THEN UPDATE SET region = code", ["b2", "b3"]),
        (
            "THEN UPDATE SET region = CASE WHEN t.id = 2 THEN 'q' ELSE t.region END",
            ["q", "w"],
        ),
        ("THEN UPDATE SET region = 'z' WHERE b.code = 'b2'", ["z"]),
        ("AND b.id > 2 THEN UPDATE SET region = b.code WHERE t.region = 'w'", ["b3"]),
    ],
)
def test_a_merge_kept_in_a_change_log_keeps_the_same_rows(merge, written):
    """A Reversible environment reads the rows the admitted MERGE would write (REQ-1942)."""
    from provisa.pgwire.kept_mutations import _merge_steps

    gov = _gov(dialect="duckdb")
    apply_governance(f"{_ON}WHEN MATCHED {merge}", gov)
    assert gov.admitted_write is not None
    [(read, op, given)] = _merge_steps(gov.admitted_write, [c for c, _ in _COLUMNS[1]], ["id"])
    assert op == "upsert"
    asked = apply_governance(read.sql(dialect="postgres"), _gov(hidden=False, dialect="duckdb"))
    rows = _Duck().written(asked, _with_secret(_TABLES)).returned
    assert sorted(dict(zip(given, row, strict=True))["region"] for row in rows) == written


def test_a_context_names_the_dialect_of_each_tables_source():
    from provisa.compiler.rls import RLSContext
    from provisa.compiler.sql_gen import CompilationContext
    from provisa.compiler.stage2 import build_governance_context

    tables = [
        {"id": i, "source_id": source, "columns": [], "schema_name": "s", "table_name": f"t{i}"}
        for i, source in enumerate(("pg", "duck", "gone"), 1)
    ]
    gov = build_governance_context(
        "writer",
        RLSContext.empty(),
        {},
        CompilationContext(),
        tables,
        role={"id": "writer", "capabilities": [], "domain_access": ["*"]},
        source_types={"pg": "postgresql", "duck": "duckdb"},
    )
    assert gov.dialects == {1: "postgres", 2: "duckdb"}
