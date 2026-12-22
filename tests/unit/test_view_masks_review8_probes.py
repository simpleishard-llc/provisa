# Copyright (c) 2026 Kenneth Stott
# Canary: 8c1f4e27-5b39-4d6a-9e02-7a3d51c8b964
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review 8 of fix/view-masks-follow-lineage (e21993b7b6): probes of whether a masked, hidden or
row-ruled column reaches an output of a stored view unmasked (REQ-2131, REQ-2249).

Each probe asserts the safe behaviour. The fixture is review 3's: emp(1){id, name, ssn, salary,
region}, dept(3){id, emp_id, label}, the stored view fx.v(2)."""

# Requirements: REQ-2131, REQ-2249

from __future__ import annotations

import pytest
import sqlglot
from sqlglot import exp

from tests.unit.test_view_masks_review3_probes import _EMP, _gov, _lineage, _read, _state
from tests.unit.test_mv_register_guard import fake_state  # noqa: F401, F811  (a fixture)
from tests.unit.test_view_masks_review5_fixes import _reads

pytestmark = pytest.mark.unit

_VIEW = [("id", "integer"), ("ssn", "varchar")]
_ROLE = {"id": "r", "capabilities": [], "domain_access": ["*"]}


def _all_visible_but_ssn(view_columns: list[tuple[str, str]]):
    """A reader who sees every column of every table but emp.ssn, with no mask and no rule."""
    gov = _gov(view_columns)
    gov.visible_columns = {t: frozenset(c for c, _ in gov.all_columns[t]) for t in (1, 2, 3)}
    gov.visible_columns[1] = frozenset(c for c, _ in _EMP if c != "ssn")
    return gov


def _codes(body: str, statement: str, gov) -> list[str]:
    """The V-rules' codes for ``statement`` over fx.v expanded to ``body``, as semantic_trees
    expands a view for the statement it validates (marked)."""
    from provisa.compiler.sql_gen import CompilationContext
    from provisa.compiler.sql_validator import validate_sql
    from provisa.compiler.view_expand import expanded_statement

    tree = sqlglot.parse_one(statement, read="postgres")
    marked = expanded_statement(tree, {"fx.v": body}, mark=True, views=["fx.v"])
    assert marked is not None
    return [v.code for v in validate_sql(marked, CompilationContext(), gov, _ROLE, [])]


# --- 1: a base table's hidden column reached through a star -----------------------------------------

_STARS = {
    "star": ("SELECT * FROM fx.emp", list(_EMP)),
    "qualified star": ("SELECT e.* FROM fx.emp e", list(_EMP)),
    "star in a derived table": ("SELECT s.ssn FROM (SELECT * FROM fx.emp) s", [("ssn", "varchar")]),
    "star in a CTE": ("WITH s AS (SELECT * FROM fx.emp) SELECT s.ssn FROM s", [("ssn", "varchar")]),
    "whole row of a derived star": (
        "SELECT row_to_json(s)::text AS ssn FROM (SELECT * FROM fx.emp) s",
        [("ssn", "varchar")],
    ),
}


@pytest.mark.parametrize("masked_elsewhere", [False, True])
@pytest.mark.parametrize("history", [False, True])
@pytest.mark.parametrize("form", list(_STARS))
def test_a_column_hidden_on_a_base_table_read_through_a_star_is_withheld_as_null(
    form, history, masked_elsewhere
):
    """REQ-2131 (amended 2026-12-22, maintainer): a star in a stored view's body reads, for each
    reader, only the columns that reader may see, so the V-rules raise nothing for a reader who
    cannot see ssn (asserted first). The build, run as the administrator, stored ssn in clear; a
    view output computed from it is withheld from that reader as CAST(NULL AS its type), plain
    and bitemporal views alike, whether or not a mask elsewhere narrows the read."""
    from provisa.mv.transform_view_rules import reader_rows
    from provisa.security.masking import MaskingRule, MaskType, null_of

    body, view_columns = _STARS[form]
    gov = _all_visible_but_ssn(view_columns)
    if masked_elsewhere:
        gov.masking_rules[(1, "salary")] = (MaskingRule(MaskType.constant, value="0"), "integer")
    names = ", ".join(c for c, _ in view_columns)
    assert "V003" not in _codes(body, f"SELECT {names} FROM fx.v", gov)
    read = reader_rows(
        "fx.v",
        2,
        exp.to_table("fx.v"),
        body,
        gov,
        _state(),
        {},
        {},
        frozenset(),
        history=history,
    )
    items = {e.alias_or_name: e.this.sql(dialect="postgres") for e in read.expressions}
    assert items["ssn"] == null_of("varchar").sql(dialect="postgres")
    if "id" in items:
        # A column the reader sees, read through the same star, is served as stored.
        assert items["id"] == '"v"."id"'


# --- 2: a type sqlglot builds as its own that PostgreSQL has none of --------------------------------


@pytest.mark.parametrize("type_name", ["hstore", "geometry", "geography", "vector"])
def test_a_cast_to_a_type_postgresql_lacks_is_an_unknown_call_whatever_sqlglot_builds(type_name):
    """``_engine_syntax`` judges only a USERDEFINED DataType. sqlglot builds these names as a type
    of its own (DType.HSTORE, GEOMETRY, ...) and writes them back by that name, which pg_type
    (pgcatalog_core.types.OIDS_BY_NAME) does not hold: in the engine each is a user's or an
    extension's type, whose cast may be a SQL function reading any table."""
    assert _reads(f"SELECT d.id, d.label::{type_name} AS ssn FROM dept d")[1] != []


def test_a_type_is_judged_by_the_name_it_is_written_back_with():
    """REQ-2131 (amended 2026-12-22): every type is judged by the name it is written back with for
    PostgreSQL. sqlglot reads ``blob`` as VARBINARY and writes it back as BYTEA, PostgreSQL's own,
    which the build runs (governed_build.view_build_sql builds from the tree); PostgreSQL's grammar
    names (``int``, ``double precision``) and pg_type's are PostgreSQL's."""
    definition = "SELECT d.id, d.label::blob AS ssn FROM dept d"
    assert "BYTEA" in sqlglot.parse_one(definition, read="postgres").sql(dialect="postgres")
    for type_name in ("blob", "int", "double precision", "numeric(3, 2)", "int[]", "interval day"):
        assert _reads(f"SELECT d.id, d.label::{type_name} AS ssn FROM dept d")[1] == []


def test_every_type_sqlglot_writes_back_that_postgresql_lacks_is_an_unknown_call():
    """Swept over every type sqlglot builds: a cast to one whose name, as written back for
    PostgreSQL, neither pg_type nor PostgreSQL's grammar has is an unknown call (fail closed)."""
    from provisa.mv.transform_view_rules import _GRAMMAR_TYPES, _engine_syntax, _type_written
    from provisa.pgcatalog_core.types import OIDS_BY_NAME

    for dtype in exp.DType:
        if dtype in (exp.DType.ARRAY, exp.DType.USERDEFINED):
            continue
        node = exp.DataType(this=dtype)
        known = _type_written(node) in OIDS_BY_NAME or _type_written(node) in _GRAMMAR_TYPES
        assert _engine_syntax(node) is not known, dtype


# --- green: decision (a), the V-rules' cover, and row choice ---------------------------------------


def test_every_name_sqlglot_parses_that_postgresql_lacks_is_an_unknown_call():
    """Swept over sqlglot's PostgreSQL FUNCTIONS and FUNCTION_PARSERS: a call of each name
    pg_proc lacks is named in ``calls`` (decision a), whatever node sqlglot builds for it."""
    from sqlglot.dialects.postgres import Postgres

    from provisa.mv.transform_view_rules import _postgres_functions

    every = _postgres_functions()[1]
    missed = []
    for name in sorted({*Postgres.Parser.FUNCTIONS, *Postgres.Parser.FUNCTION_PARSERS}):
        if name.lower() in every:
            continue
        for arguments in ("d.label", "d.label, d.label", "d.label, d.label, d.label"):
            definition = f"SELECT d.id, {name}({arguments}) AS ssn FROM dept d"
            try:
                sqlglot.parse_one(definition, read="postgres")
            except (sqlglot.errors.ParseError, IndexError):
                continue
            if _reads(definition) == ([], []):
                missed.append(name)
            break
    assert missed == []


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT d.id, d.label AS ssn FROM dept d WHERE read_ssn(d.emp_id) = 'x'",
        "SELECT d.id, d.label AS ssn FROM dept d ORDER BY read_ssn(d.emp_id) LIMIT 1",
        "SELECT d.id, myagg(d.label) AS ssn FROM dept d GROUP BY d.id",
        'SELECT d.id, "UPPER"(d.label) AS ssn FROM dept d',
    ],
)
def test_an_unknown_call_anywhere_is_refused_when_the_read_narrows(definition):
    from provisa.mv.transform_view_rules import ViewRelationUntraced

    with pytest.raises(ViewRelationUntraced, match=r"\[V003\]"):
        _read(definition, _VIEW, ("ssn",))


@pytest.mark.parametrize(
    "body, code",
    [
        # Attribute notation calls read_ssn(d): no column of dept is named so.
        ("SELECT d.id, d.read_ssn AS ssn FROM fx.dept d", "V003"),
        ("SELECT d.id, (d).read_ssn AS ssn FROM fx.dept d", "V003"),
        # PostgreSQL's own functions that run SQL given as text.
        (
            "SELECT d.id, query_to_xml('select ssn from fx.emp', true, false, '')::text AS ssn "
            "FROM fx.dept d",
            "V006",
        ),
        (
            "SELECT t.ndoc AS id, t.word AS ssn FROM "
            "ts_stat('select to_tsvector(ssn) from fx.emp') AS t(word text, ndoc int, nentry int)",
            "V007",
        ),
    ],
)
def test_what_the_lineage_does_not_count_the_v_rules_refuse_for_every_reader(body, code):
    """The lineage counts neither attribute notation nor a built-in that runs SQL text, and a
    reader masked only on emp is served each as stored (table_reads finds only dept). The V-rules
    refuse each for every reader, the one who sees everything included."""
    gov = _gov(_VIEW)
    gov.visible_columns = {t: frozenset(c for c, _ in gov.all_columns[t]) for t in (1, 2, 3)}
    assert code in _codes(body, "SELECT id, ssn FROM fx.v", gov)


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT region, count(*) AS n FROM emp GROUP BY ROLLUP (region, ssn)",
        "SELECT region, count(*) AS n FROM emp GROUP BY CUBE (region, ssn)",
        "SELECT region, count(*) AS n FROM emp GROUP BY GROUPING SETS ((region, ssn))",
        "SELECT region, count(*) AS n FROM emp GROUP BY region, ROLLUP (ssn)",
    ],
)
def test_a_grouping_set_chooses_the_rows_of_every_output(definition):
    assert (1, "ssn") in _lineage(definition)["n"]
    assert (1, "ssn") in _lineage(definition)["region"]


def test_a_masked_column_read_through_a_star_is_masked():
    assert _read("SELECT * FROM emp", list(_EMP), ("ssn",))["ssn"] == "'***'"


def test_xmltable_is_refused_by_name_when_a_rule_narrows_the_table_it_reads():
    from provisa.compiler.rls import read_rule
    from provisa.mv.transform_view_rules import reader_rows

    gov = _gov(_VIEW)
    gov.rls_rules = {3: read_rule("label = 'x'")}
    definition = (
        "SELECT x.id, x.ssn FROM dept d, "
        "XMLTABLE('/a' PASSING d.label::xml COLUMNS id int PATH 'i', ssn text PATH 's') AS x"
    )
    with pytest.raises(PermissionError, match=r"\[V003\]"):
        reader_rows("fx.v", 2, exp.to_table("fx.v"), definition, gov, _state(), {}, {}, frozenset())


# --- 3: a call the build engine cannot express --------------------------------------------------------


def test_a_call_the_build_engine_cannot_express_is_refused_when_the_view_is_defined(fake_state):  # noqa: F811
    """REQ-2131 (amended 2026-12-22, THE NATIVE SQL IS ALWAYS CORRECTLY EXPRESSED): a call with no
    native form on the build engine and no polyfill row for its signature (REQ-2236) is refused
    when the view is defined, naming the call; the view is not registered."""
    import asyncio

    from provisa.api.admin import schema_common

    with pytest.raises(ValueError, match="nosuchfn"):
        asyncio.run(
            schema_common._sync_view_mv(
                "unexpressed",
                "SELECT region, nosuchfn(amt) AS x FROM o",
                300,
                schema_name="views",
                withdrawn=False,
                region=None,
                bitemporal_columns=[],
            )
        )
    assert fake_state.registered == []
