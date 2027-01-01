# Copyright (c) 2026 Kenneth Stott
# Canary: 639975d5-8ae7-4bb0-8246-ecf97850d83d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""deploy-cloud.sh's preflight compares every org schema's control-plane columns with the types
provisa/core/schema.sql gives them, and names each mismatch with the views on it, read-only.

On 2026-12-18 the 518 patch deploy found model_names.table_id still INTEGER (schema.sql: BIGINT) in
an org schema with six views on it, after it had rebuilt and pushed everything. The query runs here
on this session's own Postgres (tests/embedded_pg.py): a control plane laid out by the product's own
code from schema.sql reports nothing, and an org schema left with an old type reports the column
and every view on it, a view on a view included."""

# Requirements: REQ-2006

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest

from scripts.deploy_schema_types import (
    CHECK_PREFIX,
    MISMATCH_PREFIX,
    Check,
    check_query,
    expected_columns,
    laid_out_checks,
    mismatch_query,
    psql_script,
    read_checks,
    StartFixes,
    start_fixes,
)

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_SCHEMA_SQL = (_REPO / "provisa" / "core" / "schema.sql").read_text()

_SMALL = """
CREATE TABLE IF NOT EXISTS model_names (
    object_id TEXT NOT NULL,
    table_id  BIGINT,
    old       TEXT
);
ALTER TABLE model_names ADD COLUMN IF NOT EXISTS table_id INTEGER;
ALTER TABLE model_names ADD COLUMN IF NOT EXISTS prime_term TEXT;
ALTER TABLE model_names DROP COLUMN IF EXISTS old;
DO $$ BEGIN
    ALTER TABLE model_names ADD COLUMN IF NOT EXISTS tenant_id UUID;
EXCEPTION WHEN duplicate_column THEN NULL;
END $$;
CREATE TABLE IF NOT EXISTS gone (id SERIAL PRIMARY KEY);
DROP TABLE IF EXISTS gone;
"""


def test_the_expected_types_follow_schema_sql_in_statement_order():
    assert expected_columns(_SMALL) == {
        "model_names": {
            "object_id": "text",
            # The CREATE's type: ADD COLUMN IF NOT EXISTS leaves a column it finds as it is.
            "table_id": "bigint",
            "prime_term": "text",
            "tenant_id": "uuid",
        }
    }


def test_every_type_schema_sql_uses_has_its_format_type_name():
    tables = expected_columns(_SCHEMA_SQL)
    assert tables["model_names"]["table_id"] == "bigint"
    # Added inside DO blocks only.
    assert tables["catalog_bindings"]["tenant_id"] == "uuid"
    assert tables["tag_assignments"]["term_id"] == "integer"
    # Dropped by a later statement.
    assert "origin" not in tables["entity_text_edges"]
    assert "entity_relationship_edges" not in tables


def test_a_type_the_check_cannot_name_is_refused_by_name():
    with pytest.raises(SystemExit, match=r"t\.c: type MONEY"):
        expected_columns("CREATE TABLE t (c MONEY);")


_A_CHECK = Check(
    "org", "model_names", "model_names_old_check", "CHECK ((old <> ''::text))", ("old",)
)


def test_the_script_runs_read_only():
    script = psql_script(_SMALL, [_A_CHECK])
    assert "BEGIN TRANSACTION READ ONLY;" in script
    assert script.rstrip().endswith("COMMIT;")
    query = mismatch_query(_SMALL)
    for verb in ("ALTER ", "DROP ", "CREATE ", "INSERT ", "UPDATE ", "DELETE "):
        assert verb not in query.upper(), verb
    # The check query writes nothing either: its statements are text it returns, in format().
    checks = check_query([_A_CHECK], StartFixes(frozenset(), frozenset()))
    statements = re.sub(r"format\('(?:[^']|'')*'(?:\s*'(?:[^']|'')*')*", "", checks)
    for verb in ("ALTER ", "DROP ", "CREATE ", "INSERT ", "UPDATE ", "DELETE "):
        assert verb not in statements.upper(), verb


def test_the_command_line_prints_the_script_without_parser_noise(tmp_path):
    done = subprocess.run(
        [
            sys.executable,
            str(_REPO / "scripts" / "deploy_schema_types.py"),
            "sql",
            str(_REPO / "provisa" / "core" / "schema.sql"),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stderr == ""
    assert done.stdout.startswith("\\set QUIET on\n")


def _mismatches(dsn: str, query: str) -> list[str]:
    with psycopg.connect(dsn) as conn:
        conn.read_only = True
        return [row[0] for row in conn.execute(query).fetchall()]


def test_a_control_plane_laid_out_from_schema_sql_reports_nothing(control_plane):
    dsn = control_plane.pg.dsn(control_plane.name)
    assert _mismatches(dsn, mismatch_query(_SCHEMA_SQL)) == []


def test_an_old_type_is_named_with_every_view_on_it(control_plane):
    dsn = control_plane.pg.dsn(control_plane.name)
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("CREATE SCHEMA org_old")
        conn.execute(
            "CREATE TABLE org_old.model_names (object_id TEXT NOT NULL, table_id INTEGER,"
            " prime_term TEXT, tenant_id UUID)"
        )
        conn.execute("CREATE VIEW org_old.named AS SELECT table_id FROM org_old.model_names")
        conn.execute("CREATE VIEW org_old.named_again AS SELECT table_id FROM org_old.named")
        # Reads another column only: it does not hold table_id's type.
        conn.execute("CREATE VIEW org_old.objects AS SELECT object_id FROM org_old.model_names")
        # Not an org schema: the check reads org schemas only.
        conn.execute("CREATE SCHEMA elsewhere")
        conn.execute("CREATE TABLE elsewhere.model_names (table_id INTEGER)")
    assert _mismatches(dsn, mismatch_query(_SMALL)) == [
        f"{MISMATCH_PREFIX}org_old.model_names.table_id is integer, schema.sql says bigint;"
        " views on it: org_old.named, org_old.named_again"
    ]


# ---- CHECK constraints (521: reference_citations_citer_kind_check without 'term') ----


def _layout_checks(dsn: str) -> list[Check]:
    """The checks of a control plane laid out by the product's own code: what laid_out_checks reads
    from its throwaway layout."""
    with psycopg.connect(dsn) as conn:
        return [*read_checks(conn, "public", "public"), *read_checks(conn, "org_default", "org")]


def _check_rows(dsn: str, expected: list[Check]) -> list[str]:
    """The check query's rows on ``dsn``, against ``expected``: the checks read before the test
    changed anything."""
    return _mismatches(dsn, check_query(expected, start_fixes(_SCHEMA_SQL)))


def _run(dsn: str, *statements: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        for statement in statements:
            conn.execute(statement)  # type: ignore[arg-type]


def _statement(row: str) -> str:
    return row.split("to bring it to schema.sql: ", 1)[1]


def test_the_throwaway_layout_has_the_checks_of_a_control_plane_laid_out_from_schema_sql(
    control_plane,
):
    dsn = control_plane.pg.dsn(control_plane.name)
    laid_out = laid_out_checks(_SCHEMA_SQL)
    assert sorted(laid_out, key=repr) == sorted(_layout_checks(dsn), key=repr)
    names = {(c.scope, c.table, c.name) for c in laid_out}
    assert ("org", "reference_citations", "reference_citations_citer_kind_check") in names
    assert ("public", "orgs", "orgs_tier_check") in names


def test_a_control_plane_laid_out_from_schema_sql_has_every_check(control_plane):
    dsn = control_plane.pg.dsn(control_plane.name)
    assert _check_rows(dsn, _layout_checks(dsn)) == []


def test_an_older_check_is_named_with_the_statement_that_brings_it_to_schema_sql(control_plane):
    dsn = control_plane.pg.dsn(control_plane.name)
    expected = _layout_checks(dsn)
    _run(
        dsn,
        "ALTER TABLE org_default.reference_citations"
        " DROP CONSTRAINT reference_citations_citer_kind_check",
        "ALTER TABLE org_default.reference_citations ADD CONSTRAINT"
        " reference_citations_citer_kind_check"
        " CHECK (citer_kind IN ('tag', 'tag_assignment', 'dq_check'))",
    )
    rows = _check_rows(dsn, expected)
    assert len(rows) == 1, rows
    assert rows[0].startswith(
        f"{CHECK_PREFIX}org_default.reference_citations: reference_citations_citer_kind_check is"
        " CHECK ((citer_kind = ANY (ARRAY['tag'::text, 'tag_assignment'::text, 'dq_check'::text])))"
    ), rows
    assert _statement(rows[0]) == (
        "ALTER TABLE org_default.reference_citations"
        " DROP CONSTRAINT reference_citations_citer_kind_check,"
        " ADD CONSTRAINT reference_citations_citer_kind_check"
        " CHECK ((citer_kind = ANY (ARRAY['tag'::text, 'tag_assignment'::text, 'dq_check'::text,"
        " 'term'::text])));"
    )
    _run(dsn, _statement(rows[0]))
    assert _check_rows(dsn, expected) == []


def test_a_missing_check_and_one_schema_sql_has_not_are_named_in_public_and_org_schemas(
    control_plane,
):
    dsn = control_plane.pg.dsn(control_plane.name)
    expected = _layout_checks(dsn)
    _run(
        dsn,
        "ALTER TABLE public.orgs DROP CONSTRAINT orgs_tier_check",
        "ALTER TABLE org_default.reference_citations ADD CONSTRAINT old_rule"
        " CHECK (cite_key <> '')",
    )
    rows = _check_rows(dsn, expected)
    assert [_statement(row) for row in rows] == [
        "ALTER TABLE org_default.reference_citations DROP CONSTRAINT old_rule;",
        "ALTER TABLE public.orgs ADD CONSTRAINT orgs_tier_check CHECK (((tier IS NULL) OR"
        " (tier = ANY (ARRAY['free'::text, 'standard'::text, 'premium'::text]))));",
    ], rows
    _run(dsn, *(_statement(row) for row in rows))
    assert _check_rows(dsn, expected) == []


def test_what_the_start_puts_right_itself_is_not_named(control_plane):
    dsn = control_plane.pg.dsn(control_plane.name)
    expected = _layout_checks(dsn)
    assert "relationships_cardinality_check" in start_fixes(_SCHEMA_SQL).redone
    _run(
        dsn,
        # schema.sql drops and adds it again at every start.
        "ALTER TABLE org_default.relationships DROP CONSTRAINT relationships_cardinality_check",
        "ALTER TABLE org_default.relationships ADD CONSTRAINT relationships_cardinality_check"
        " CHECK (cardinality IN ('many-to-one', 'one-to-many'))",
        # A column the table does not have yet comes with its check at the start.
        "ALTER TABLE public.orgs DROP COLUMN tier CASCADE",
        # schema.sql adds it when it is missing (DO ... ADD CONSTRAINT ... duplicate_object).
        "ALTER TABLE org_default.tags DROP CONSTRAINT tags_param_policy_check",
    )
    assert _check_rows(dsn, expected) == []


def test_a_check_the_start_adds_only_when_missing_is_named_when_it_differs(control_plane):
    dsn = control_plane.pg.dsn(control_plane.name)
    expected = _layout_checks(dsn)
    fixes = start_fixes(_SCHEMA_SQL)
    assert "tags_param_policy_check" in fixes.added
    assert "tags_param_policy_check" not in fixes.redone
    _run(
        dsn,
        "ALTER TABLE org_default.tags DROP CONSTRAINT tags_param_policy_check",
        "ALTER TABLE org_default.tags ADD CONSTRAINT tags_param_policy_check"
        " CHECK (param_policy IN ('none'))",
    )
    rows = _check_rows(dsn, expected)
    assert [_statement(row) for row in rows] == [
        "ALTER TABLE org_default.tags DROP CONSTRAINT tags_param_policy_check,"
        " ADD CONSTRAINT tags_param_policy_check"
        " CHECK ((param_policy = ANY (ARRAY['none'::text, 'required'::text])));"
    ], rows
