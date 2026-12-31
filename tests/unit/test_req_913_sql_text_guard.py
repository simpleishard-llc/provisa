# Copyright (c) 2026 Kenneth Stott
# Canary: 7e2a9c15-4d83-4b0f-a6e1-92c58d3f70b4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-913 guard: no SQL text manipulation in the query pipeline beyond the named allowed steps.

REQ-913 (amended 2026-12-02): SQL in the pipeline is built and changed as SQLGlot expressions. A
text step is allowed only as a named step (``template``, ``writer``, ``walk-test``,
``client-utility``, ``client-statement``, ``admin-rule``) carrying ``# REQ-913: <step> <why>`` on its
line or in the comment block directly above its statement.

The scanner (``req_913_scan.py``, whose docstring documents the SQL-ness heuristics) finds every
other site. Today's sites are listed in ``req_913_sql_text_ratchet.json``, one row per
``[path, scope, kind, count, follow-up job]``. The list only shrinks:

- a site not on the list, or more of a kind in a scope than listed, fails (make it an AST step, or,
  if it is an allowed step, give it the comment);
- a listed site that is gone, or fewer than listed, fails too: lower or remove its row in the same
  change that removed the site.
"""

# Requirements: REQ-913

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from tests.unit import req_913_scan as scan

ROOT = Path(__file__).resolve().parents[2]
RATCHET = Path(__file__).with_name("req_913_sql_text_ratchet.json")
FIXTURE = Path(__file__).with_name("req_913_fixtures") / "pipeline_stage.py"

# The follow-up jobs that remove the listed sites (rows of the lead's job queue).
FOLLOW_UP_JOBS = {
    "ast-one-expression",
    "ast-table-rename",
    "ast-view-expand",
    "ast-graphql-compiler",
    "ast-transpile-chain",
    "ast-forms-templates",
    "ast-text-decisions",
    "ast-pipeline-builders",
    "ast-913-comments",
    # The connector packages (docs/arch/connector-read-tree.md).
    "ast913-codesource-columns-fold",
    "ast913-codesource-columns-stage",
    "ast913-codesource-mutations-parse",
    "ast913-codesource-resolver-called",
    "ast913-codehost-pgcatalog",
    "ast913-codehost-residual-configure",
    "ast913-jdbc-qmark",
    "ast913-materialization-join-keys",
    "ast913-materialization-fed-arguments",
    "ast-vector-trees",
}
KINDS = {
    "regex-edit",
    "regex-read",
    "str-replace",
    "fstring",
    "format",
    "concat",
    "reparse",
    "parse-text",
    "rendered-read",
}

Key = tuple[str, str, str]


def _load_ratchet() -> list[list]:
    return json.loads(RATCHET.read_text(encoding="utf-8"))


def _ratchet_counts(rows: list[list]) -> dict[Key, int]:
    return {(path, scope, kind): count for path, scope, kind, count, _job in rows}


@pytest.fixture(scope="module")
def found() -> Counter[Key]:
    return scan.scan_tree(ROOT)


def test_no_sql_text_step_outside_the_ratchet_list(found):
    new, _ = scan.compare(found, _ratchet_counts(_load_ratchet()))
    assert not new, (
        "SQL text manipulation in a pipeline module that is neither a named allowed step nor on "
        "the REQ-913 ratchet list. Build or change the SQL as SQLGlot expressions; if the site "
        "is an allowed step, mark it '# REQ-913: <step> <why>' (steps: "
        f"{', '.join(scan.ALLOWED_STEPS)}).\n" + "\n".join(new)
    )


def test_the_ratchet_list_only_shrinks(found):
    _, stale = scan.compare(found, _ratchet_counts(_load_ratchet()))
    assert not stale, (
        "Listed REQ-913 sites that are gone or fewer: lower or remove their rows in "
        f"{RATCHET.name}.\n" + "\n".join(stale)
    )


def test_every_ratchet_row_names_its_follow_up_job():
    rows = _load_ratchet()
    keys = [(path, scope, kind) for path, scope, kind, _count, _job in rows]
    assert len(keys) == len(set(keys)), "a ratchet key is listed twice"
    bad = [
        row
        for row in rows
        if len(row) != 5
        or row[2] not in KINDS
        or row[4] not in FOLLOW_UP_JOBS
        or not isinstance(row[3], int)
        or row[3] < 1
    ]
    assert not bad, f"malformed ratchet rows: {bad[:10]}"


def test_scanned_modules_are_the_pipeline_packages():
    files = scan.pipeline_files(ROOT)
    rels = {p.relative_to(ROOT).as_posix() for p in files}
    for pkg in scan.PIPELINE_PACKAGES:
        assert any(r == pkg or r.startswith(pkg + "/") for r in rels), (
            f"{pkg} has no module scanned"
        )
    assert not any(r.startswith(scan.EXCLUDED_PREFIXES) for r in rels)


# -- the scanner on a synthetic module --------------------------------------------------------


@pytest.fixture(scope="module")
def fixture_sites() -> list[scan.Site]:
    rel = "provisa/compiler/synthetic_stage.py"
    return scan.scan_source(rel, FIXTURE.read_text(encoding="utf-8"))


def test_each_kind_of_text_step_is_found(fixture_sites):
    by_scope = {(s.scope, s.kind) for s in fixture_sites}
    assert by_scope == {
        ("regex_edit", "regex-edit"),
        ("compiled_regex_edit", "regex-edit"),
        ("regex_read", "regex-read"),
        ("str_replace", "str-replace"),
        ("fstring", "fstring"),
        ("form_call", "fstring"),
        ("concat", "concat"),
        ("format_call", "format"),
        ("reparse", "reparse"),
        ("parse_text", "parse-text"),
        ("rendered_read", "rendered-read"),
        ("tainted_regex", "regex-read"),
        ("unnamed_comment", "parse-text"),
        ("grid_record_sql", "fstring"),
    }


def test_allowed_steps_and_non_sql_string_work_are_not_flagged(fixture_sites):
    scopes = {s.scope for s in fixture_sites}
    for quiet in (
        "client_statement",
        "walk_test",
        "message",
        "prose",
        "identifier",
        "tree_replace",
        "grid_message",
        "docstring",
        "<module>",
    ):
        assert quiet not in scopes, quiet


def test_a_new_violation_fails_the_guard(found, fixture_sites):
    """A synthetic site in a pipeline module, not on the list, is reported as new."""
    with_new = Counter(found)
    for site in fixture_sites:
        with_new[site.key] += 1
    new, stale = scan.compare(with_new, _ratchet_counts(_load_ratchet()))
    assert len(new) == len({s.key for s in fixture_sites})
    assert all("synthetic_stage.py" in line for line in new)
    assert not stale


def test_a_removed_listed_site_fails_the_guard(found, fixture_sites):
    """A row whose site no longer exists is reported stale, so its fixer must remove it.

    The listed sites are built here from the synthetic module, so the proof holds whatever the
    live ratchet lists (it is empty once every site is removed)."""
    with_listed = Counter(found)
    for site in fixture_sites:
        with_listed[site.key] += 1
    ratchet = _ratchet_counts(_load_ratchet())
    for key in {s.key for s in fixture_sites}:
        ratchet[key] = with_listed[key]
    gone: Key = ("provisa/compiler/removed_stage.py", "build", "fstring")
    ratchet[gone] = 1
    fewer = min(s.key for s in fixture_sites)
    ratchet[fewer] = with_listed[fewer] + 1  # one fewer than listed
    new, stale = scan.compare(with_listed, ratchet)
    assert not new
    assert sorted(stale) == sorted(
        [
            f"{gone[0]} {gone[1]} {gone[2]}: 0 found, 1 listed",
            f"{fewer[0]} {fewer[1]} {fewer[2]}: {with_listed[fewer]} found, "
            f"{with_listed[fewer] + 1} listed",
        ]
    )


def test_every_non_sql_scope_names_its_language_and_why():
    for entry in scan.NON_SQL:
        assert entry.language in {"SPARQL", "Cypher", "Mermaid", "XPath", "pgwire", "JSON"}, entry
        assert len(entry.why.split()) >= 5, entry
        assert entry.kinds is None or entry.kinds <= KINDS, entry


def test_every_non_sql_scope_still_holds_its_text():
    """An exclusion that leaves no site unflagged is stale: remove it with the text it covered."""
    counts = scan.non_sql_counts(ROOT)
    stale = [e for i, e in enumerate(scan.NON_SQL) if counts[i] == 0]
    assert not stale, stale


# wrapped (the SPARQL text narrowed_query and a live SPARQL read send) is given no SQL, so the
# kind narrowing is shown on a stage of the same shape: an SQL statement parsed beside the SPARQL
# text stays flagged.
_KIND_STAGE = """
def wrapped(query_template, sql, table, columns):
    tree = sqlglot.parse_one(sql, read="postgres")
    return f"SELECT * WHERE {{ {tree} }}"
"""


def test_sql_in_a_non_sql_scope_is_still_found():
    """A NON_SQL entry narrowed by kind leaves the SQL in its scope flagged."""
    sites = scan.scan_source("provisa/sparql/pushdown.py", _KIND_STAGE)
    assert [(s.scope, s.kind) for s in sites] == [("wrapped", "parse-text")]


# The live _merge_part builds its INSERT ... RETURNING as a SQLGlot tree, so the target narrowing
# is shown on a stage of the same shape: the Cypher RETURN items assigned to ``returned`` are not
# flagged, an SQL text in the same scope is.
_TARGET_STAGE = """
async def _merge_part(items, insert, needed):
    returned = ", ".join(f"{v}.{p} AS key{i}" for i, (v, p) in enumerate(items))
    sql = f"{insert} RETURNING {needed}"
    return returned, sql
"""


def test_sql_beside_a_non_sql_target_is_still_found():
    """A NON_SQL entry narrowed by target leaves an SQL text assigned to another name flagged."""
    narrowed = scan.scan_source("provisa/cypher/merge_writer.py", _TARGET_STAGE)
    unscoped = scan.scan_source("provisa/compiler/synthetic_stage.py", _TARGET_STAGE)
    assert [(s.scope, s.kind, s.line) for s in narrowed] == [("_merge_part", "fstring", 4)]
    assert [(s.scope, s.kind, s.line) for s in unscoped] == [
        ("_merge_part", "fstring", 3),
        ("_merge_part", "fstring", 4),
    ]


@pytest.mark.parametrize(
    ("comment", "step"),
    [
        ("# REQ-913: client-utility, SET is read by SQLGlot only as a command", "client-utility"),
        ("# REQ-913: template parsed once with holes for argument nodes", "template"),
        ("# REQ-913: admin-rule: the row rule an administrator wrote", "admin-rule"),
        ("# REQ-913: the one text step a row rule takes", None),  # names no step
        ("# REQ-913: walk-test", None),  # no why
        ("# REQ-913 template, no colon after the id", None),
    ],
)
def test_the_marker_names_an_allowed_step_and_a_why(comment, step):
    assert scan.marker_step(comment) == step


_TYPE_SPELLING_STAGE = """\
def _decimal(precision, scale):
    return f"decimal({min(precision, _MAX_PRECISION)},{scale})"


def _spelled(params):
    return f"timestamp({params[0]})"


def _column(data_type, is_list):
    return {"data_type": f"array({data_type})" if is_list else data_type}
"""

_TYPE_SHAPED_SQL_STAGE = """\
def _cast(col, precision, scale):
    return f"CAST({col} AS decimal({precision},{scale}))"


def _array_of(inner_sql):
    return f"array({inner_sql})"


def _array_value(col):
    return f"array({col})"


def _trunc(col):
    return f"date_trunc({col})"


def _tainted(data_type):
    data_type = f"SELECT {data_type}"
    return f"array({data_type})"
"""


def test_a_data_type_spelling_is_not_sql_text():
    """An f-string that spells only a data-type name with its parameters (``decimal(p,s)``,
    ``timestamp(p)``, ``array(t)``) is a model type name, not an SQL statement."""
    assert scan.scan_source("provisa/compiler/synthetic_stage.py", _TYPE_SPELLING_STAGE) == []


def test_sql_built_like_a_type_spelling_is_still_found():
    """A statement around a type spelling, a type-named call over SQL text or a value, and a
    function call that is not a type name stay flagged."""
    sites = scan.scan_source("provisa/compiler/synthetic_stage.py", _TYPE_SHAPED_SQL_STAGE)
    assert [(s.scope, s.kind) for s in sites] == [
        ("_cast", "fstring"),
        ("_array_of", "fstring"),
        ("_array_value", "fstring"),
        ("_trunc", "fstring"),
        ("_tainted", "fstring"),
        ("_tainted", "fstring"),
    ]
