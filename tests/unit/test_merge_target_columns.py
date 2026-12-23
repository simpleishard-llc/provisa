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
read, and is the source's. ON and RETURNING read the target's served columns, masked. Each
statement runs on PostgreSQL and on DuckDB, over tables that differ in the columns the role does
not read alone: what it does is the same over both."""

# Requirements: REQ-039

from __future__ import annotations

from typing import Any

import duckdb
import pytest
import sqlglot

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
) -> GovernanceContext:
    """A role that may write customers. ``name`` is masked; ``ssn`` and ``pin`` are not served,
    or with ``hidden=False`` are served masked, no column of either table being withheld."""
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
                kinds = ", ".join(
                    f"{c} {'BIGINT' if isinstance(v, int) else 'VARCHAR'}"
                    for c, v in rows[0].items()
                )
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
    return governed_database(embedded_postgres, "test_merge_target_columns")


@pytest.fixture(params=["postgres", "duckdb"])
def engine(request):
    return request.getfixturevalue("pg") if request.param == "postgres" else _Duck()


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


@pytest.mark.parametrize("hidden", [True, False], ids=["not served", "masked"])
@pytest.mark.parametrize("column", list(_PRIVATE))
@pytest.mark.parametrize("condition", list(_CONDITIONS.values()), ids=list(_CONDITIONS))
@pytest.mark.parametrize("spelled", ["t.{}", "T.{}", '"T".{}', "{}"])
def test_a_when_condition_reads_the_source_and_constants(
    engine, spelled, condition, column, hidden
):
    said = condition.format(c=spelled.format(column), v=_PRIVATE[column])
    sql = f"{_ON}WHEN MATCHED AND {said} {_SETS}"
    with pytest.raises(PermissionError, match="V003"):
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
    with pytest.raises(PermissionError, match="V003"):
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


def test_a_by_source_merge_reads_the_targets_table_name_as_the_target():
    """Carried in one statement, its ON reads the target under that name too."""
    sql = (
        "MERGE INTO sales.customer AS t USING (SELECT 2 AS id, 'q' AS ssn) AS customer "
        "ON t.id = customer.id AND customer.ssn = 'x2' WHEN NOT MATCHED BY SOURCE THEN DELETE"
    )
    with pytest.raises(PermissionError, match="V003"):
        apply_governance(sql, _gov())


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


@pytest.mark.parametrize("version", ["old", "OLD", "new"])
def test_returning_reads_the_old_and_new_rows_as_the_targets(version):
    head = f"{_ON}WHEN MATCHED {_SETS} RETURNING "
    [read, served] = (
        sqlglot.parse_one(
            apply_governance(f"{head}{version}.name, {version}.id", _gov()), read="postgres"
        )
        .args["returning"]
        .expressions
    )
    assert (read.alias, read.this.sql()) == ("name", "'M'")
    assert served.sql() == f"{version}.id"
    with pytest.raises(PermissionError, match="V003"):
        apply_governance(f"{head}{version}.ssn", _gov())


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
    with pytest.raises(PermissionError, match="V003"):
        apply_governance(head + merge.format(target), _gov())


def test_a_masked_column_is_read_masked_by_whichever_name_reads_it():
    gov = _gov(hidden=False)
    gov.all_columns[1].append(("photoUrls", "varchar"))
    gov.masking_rules[(1, "photoUrls")] = (_MASKED, "varchar")
    for operation in ("insert", "update"):
        gov.write_grants[1][operation]["columns"].append("photoUrls")
    for name in ("photo_urls", "photourls", '"photo_urls"'):
        for sql in (
            f"{_ON}AND t.{name} = 'p' WHEN MATCHED {_SETS}",
            f"{_ON}WHEN MATCHED {_SETS} RETURNING t.{name}",
            f"{_ON}WHEN MATCHED {_SETS} RETURNING {name}",
        ):
            with pytest.raises(PermissionError, match="V003"):
                apply_governance(sql, gov)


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
