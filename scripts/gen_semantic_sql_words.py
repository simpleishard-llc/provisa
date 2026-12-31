# Copyright (c) 2026 Kenneth Stott
# Canary: 65802823-f7fc-47b0-88b9-a0cd89840c59
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Write the words of semantic SQL for the UI's SQL editors, which highlight and offer them.

The parser is what says them, not a list of PostgreSQL's words:

- a keyword is a word of a statement below that the parser reads, that is served
  (``compiler.served_statements``), and that the tree still holds when it is written again. A word
  the parser reads as a name and drops (QUALIFY) is therefore no keyword;
- a function is one PostgreSQL has whose call the parser reads as a call of it, and that a governed
  statement may make (``transpiler.server_functions``). What implements an operator, a type's input
  and output or an index is left out, by the types and the description PostgreSQL's catalog gives
  it, and so are the functions it names ``pg_`` and ``txid_``, of its own administration;
- a type is one of PostgreSQL's that a cast to it reads as that type.

tests/unit/test_semantic_sql_words.py fails when the file and the parser disagree.

    PYTHONPATH=. .venv/bin/python3 scripts/gen_semantic_sql_words.py
"""

# Requirements: REQ-264, REQ-778, REQ-2474

from __future__ import annotations

import json
import re
from pathlib import Path

import sqlglot
import sqlglot.expressions as exp
from sqlglot.errors import SqlglotError

import provisa.transpiler.semantic_dialect  # noqa: F401 -- the dialect a statement is read in
from provisa.compiler.served_statements import refuse_unserved
from provisa.pgcatalog_core.pg17 import TYPES
from provisa.pgcatalog_core.pg17_procs import DESCRIPTIONS, PROCS
from provisa.transpiler.server_functions import refused_in_a_governed_statement

OUT = Path(__file__).resolve().parents[1] / "provisa-ui/src/generated/semanticSqlWords.json"

#: Statements that between them use every keyword offered. Each name in them is quoted, so a bare
#: word is the grammar's.
STATEMENTS = (
    'SELECT DISTINCT "a" AS "x" FROM "t" WHERE "a" IS NOT NULL AND NOT "b" OR "c" '
    'ORDER BY "a" NULLS FIRST LIMIT 1 OFFSET 2',
    'SELECT DISTINCT ON ("a") "a" FROM "t" ORDER BY "a" DESC NULLS LAST',
    'SELECT "a" FROM "t" ORDER BY "a" FETCH FIRST 5 ROWS WITH TIES',
    'SELECT "a" FROM "t" FETCH FIRST 5 ROWS ONLY',
    'SELECT "a" FROM "t" INNER JOIN "u" ON "t"."a" = "u"."a" LEFT OUTER JOIN "v" USING ("a") '
    'RIGHT JOIN "w" ON TRUE FULL JOIN "x" ON FALSE CROSS JOIN "y"',
    'SELECT "a" FROM "t" NATURAL JOIN "u"',
    'SELECT "a" FROM "t" CROSS JOIN LATERAL (SELECT 1) AS "s"',
    'SELECT GROUPING("a") FROM "t" GROUP BY ROLLUP ("a") HAVING COUNT(*) > 1',
    'SELECT "a" FROM "t" GROUP BY CUBE ("a", "b")',
    'SELECT "a" FROM "t" GROUP BY GROUPING SETS (("a"), ())',
    "SELECT 1 UNION ALL SELECT 2",
    "SELECT 1 INTERSECT SELECT 2",
    "SELECT 1 EXCEPT SELECT 2",
    'WITH RECURSIVE "r" AS (SELECT 1 AS "n" UNION SELECT "n" + 1 FROM "r") SELECT * FROM "r"',
    'WITH "r" AS MATERIALIZED (SELECT 1) SELECT * FROM "r"',
    'SELECT CASE WHEN "a" = 1 THEN 2 ELSE 3 END FROM "t"',
    'SELECT "a" FROM "t" WHERE "a" IN (1, 2) AND "b" BETWEEN 1 AND 2 AND "c" LIKE \'x\' '
    "ESCAPE '!' AND \"d\" ILIKE 'y' AND \"e\" SIMILAR TO 'z'",
    'SELECT "a" FROM "t" WHERE EXISTS(SELECT 1) AND "a" = ANY ("b") AND "a" = ALL ("b") '
    'AND "a" IS DISTINCT FROM "b"',
    'SELECT SUM("a") FILTER (WHERE "b") OVER (PARTITION BY "c" ORDER BY "d" '
    'ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) FROM "t"',
    'SELECT SUM("a") OVER "w" FROM "t" WINDOW "w" AS (ORDER BY "d" '
    "RANGE BETWEEN 1 PRECEDING AND 1 FOLLOWING EXCLUDE CURRENT ROW)",
    'SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY "a") FROM "t"',
    'SELECT CAST("a" AS TEXT), TRY_CAST("a" AS TEXT), EXTRACT(YEAR FROM "a"), '
    '"a" AT TIME ZONE \'UTC\', INTERVAL \'1 day\', "a" COLLATE "C", ARRAY[1] FROM "t"',
    'SELECT COALESCE("a", "b"), NULLIF("a", "b"), GREATEST("a", "b"), LEAST("a", "b") FROM "t"',
    "SELECT TRIM(BOTH 'x' FROM \"a\"), TRIM(LEADING 'x' FROM \"a\"), "
    'TRIM(TRAILING \'x\' FROM "a") FROM "t"',
    'SELECT * FROM (SELECT "k", "v" FROM "t") AS "s" PIVOT (MAX("v") FOR "k" IN ("a", "b")) AS "p"',
    'SELECT * FROM "t" UNPIVOT ("v" FOR "k" IN ("a", "b")) AS "u"',
    'SELECT * FROM "t" TABLESAMPLE BERNOULLI (10)',
    'SELECT * FROM "t" TABLESAMPLE SYSTEM (10) REPEATABLE (1)',
    'SELECT * FROM GENERATE_SERIES(1, 2) WITH ORDINALITY AS "g"',
    "SELECT CURRENT_DATE, CURRENT_TIME, CURRENT_TIMESTAMP, LOCALTIME, LOCALTIMESTAMP",
    "VALUES (1, 2)",
    'INSERT INTO "t" ("a") VALUES (DEFAULT) ON CONFLICT ("a") DO UPDATE SET "a" = "excluded"."a" '
    'RETURNING "a"',
    'INSERT INTO "t" ("a") SELECT 1 ON CONFLICT DO NOTHING',
    'UPDATE "t" SET "a" = 1 FROM "u" WHERE "t"."a" = "u"."a"',
    'DELETE FROM "t" USING "u" WHERE "t"."a" = "u"."a"',
    'MERGE INTO "t" USING "u" ON "t"."a" = "u"."a" WHEN MATCHED THEN UPDATE SET "a" = 1 '
    'WHEN NOT MATCHED THEN INSERT ("a") VALUES (1)',
    'TRUNCATE TABLE "t"',
)
#: The word a sort goes by when none is written, which the tree does not write again.
LEFT_UNSAID = frozenset({"asc"})
#: The standard's names of the types PostgreSQL's catalog lists under its own (int4, varchar).
STANDARD_TYPES = ("bigint", "boolean", "decimal", "integer", "real", "smallint")
#: How PostgreSQL's catalog names or describes a function that is not for a statement to call.
_INTERNAL = re.compile(
    r"implementation of |^I/O|^input |^output |transition function|transfn|combine function"
    r"|final function|serial function|deserial|less-equal-greater|^hash|larger of two"
    r"|smaller of two|sort support|equal image|^GIN |^GiST|^SP-GiST|^BRIN|btree|selectivity"
    r"|^convert an? \w+ range|^increment$|^decrement$|^(?:open|close) path$|\btid\b| and oid$|^internal|typmod|handler|support|window RANGE|^adjust .* precision"
    r"|subdiff|typanalyze|validat|trigger|referential integrity|\bACL|^numeric_|^int8",
    re.IGNORECASE,
)
#: Its own administration's functions, by the prefix PostgreSQL gives them. pg_typeof is a query's.
_ADMINISTRATION = ("pg_", "txid_", "has_", "RI_")
#: starts_with is told by its operator, ^@, which few write.
_FOR_QUERIES = frozenset({"pg_typeof", "starts_with"})
#: Functions that are first the words of a join.
_JOINS = frozenset({"left", "right"})
_PG_PROC_OID = 1255
#: Types no value of a statement has: a function of one is the server's own.
_NOT_A_VALUE = frozenset({"cstring", "internal", "trigger", "event_trigger", "aclitem", "_aclitem"})
_QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'")


class NotSemanticSql(ValueError):
    """A statement above that the server does not read, does not serve or does not keep."""


def _bare_words(sql: str) -> set[str]:
    return {w.lower() for w in re.findall(r"[A-Za-z_]+", _QUOTED.sub("", sql))}


def words_of(statement: str) -> set[str]:
    """The grammar's words in ``statement``: read, served, and kept in the tree."""
    tree = sqlglot.parse_one(statement, read="postgres")
    refuse_unserved(tree)
    said = _bare_words(statement)
    lost = said - _bare_words(tree.sql(dialect="postgres"))
    if lost:
        raise NotSemanticSql(f"the tree does not hold {sorted(lost)} of: {statement}")
    return said


def _is_called(name: str, arguments: int) -> bool:
    """Whether the parser reads ``name`` before up to ``arguments`` arguments as a call. MOD is
    held as its operator; a comparison's word (LIKE) is the grammar's."""
    for count in range(arguments, -1, -1):
        given = ", ".join("1" * count)
        try:
            said = sqlglot.parse_one(f"SELECT {name}({given})", read="postgres").expressions[0]
        except SqlglotError:
            continue
        said = said.unnest()
        if isinstance(said, (exp.Func, exp.Binary)) and not isinstance(said, exp.Like):
            return True
    return False


def _is_internal(name: str, description: str) -> bool:
    return bool(
        name.startswith(_ADMINISTRATION) or _INTERNAL.search(name) or _INTERNAL.search(description)
    )


def functions() -> set[str]:
    """PostgreSQL's functions a governed statement may call, but those a type's own name calls
    (``date(x)``), which are listed as types."""
    described = {
        oid: text for oid, classoid, objsubid, text in DESCRIPTIONS if classoid == _PG_PROC_OID
    }
    hidden = {str(oid) for oid, t in TYPES.items() if t[1] in _NOT_A_VALUE}
    return {
        p[1]
        for p in PROCS
        if p[0] in described
        and hidden.isdisjoint((str(p[17]), *p[18].split()))
        and (p[1] in _FOR_QUERIES or not _is_internal(p[1], described[p[0]]))
        and p[1] not in _JOINS
        and refused_in_a_governed_statement(p[1], True) is None
        and _is_called(p[1], p[15])
    }


def _is_type(name: str) -> bool:
    try:
        cast = sqlglot.parse_one(f"SELECT CAST(NULL AS {name})", read="postgres").find(exp.Cast)
    except SqlglotError:
        return False
    return cast is not None and cast.to.this != exp.DataType.Type.USERDEFINED


def types() -> set[str]:
    """PostgreSQL's base types, by its names and the standard's."""
    base = {
        t[1]
        for t in TYPES.values()
        if t[0] == "pg_catalog" and re.fullmatch(r"[a-z]\w*", t[1]) and t[1] not in _NOT_A_VALUE
    }
    return {n for n in (*base, *STANDARD_TYPES) if _is_type(n)}


def render() -> str:
    typed = types()
    named = functions() - typed
    grammar = set().union(*(words_of(s) for s in STATEMENTS)) | LEFT_UNSAID
    document = {
        "keywords": sorted(grammar - named - typed),
        "functions": sorted(named),
        "types": sorted(typed),
    }
    return json.dumps(document, indent=2) + "\n"


if __name__ == "__main__":
    OUT.write_text(render(), encoding="utf-8")
    print(f"wrote {OUT}")
