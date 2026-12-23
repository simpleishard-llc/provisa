# Copyright (c) 2026 Kenneth Stott
# Canary: 4ef367d9-6f06-4017-b8e5-ad91f7c59a5b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review 9's fixes beyond its probes (tests/unit/test_view_masks_review9_probes.py): ordinary
PostgreSQL saves, by the reviewer's sweep, whether its columns' types are known or not; a call
of one of PostgreSQL's names is judged by its signature (REQ-2131, amended 2026-12-22, A USER
OVERLOAD IS MATCHED BY ITS SIGNATURE); a function read as a relation is held to the same at
save; a metric reference is expanded as the load expands it (REQ-1318); every refusal of the
lowering is a refusal of the save; and the save runs the build engine's real lowering."""

# Requirements: REQ-2131, REQ-2236, REQ-1318, REQ-2249

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.mv.transform_view_rules import unexpressed_calls
from tests.unit.test_mv_register_guard import fake_state  # noqa: F401  (a fixture)
from tests.unit.test_view_masks_review5_fixes import _reads

pytestmark = pytest.mark.unit

#: The columns of table o and p the sweep's expressions read, as the save types them.
_TYPED = {
    "o": {"amt": "integer", "region": "varchar(20)", "d": "date", "j": "jsonb", "id": "bigint"},
    "p": {"amt": "numeric(10,2)", "region": "text", "id": "integer"},
}

#: Review 9's sweep of ordinary expressions (its s4.py), each read as ``SELECT <it> AS x FROM o``.
_EXPRESSIONS = [
    "count(DISTINCT amt)",
    "date_trunc('day', d)",
    "coalesce(amt,0)",
    "nullif(amt,0)",
    "greatest(amt,1)",
    "extract(year from d)",
    "d::date",
    "CASE WHEN amt>0 THEN 1 END",
    "string_agg(region, ',')",
    "percentile_cont(0.5) WITHIN GROUP (ORDER BY amt)",
    "json_agg(region)",
    "jsonb_build_object('a', amt)",
    "row_number() over (order by amt)",
    "now()",
    "current_date",
    "current_timestamp",
    "localtimestamp",
    "interval '1 day'",
    "d + interval '1 day'",
    "region ILIKE 'a%'",
    "region SIMILAR TO 'a%'",
    "substring(region from 1 for 2)",
    "position('a' in region)",
    "trim(both from region)",
    "overlay(region placing 'x' from 1 for 1)",
    "array_agg(amt)",
    "unnest(ARRAY[1,2])",
    "to_char(d,'YYYY')",
    "lower(region)",
    "round(amt::numeric, 2)",
    "amt IS DISTINCT FROM 1",
    "cast(amt as text)",
    "left(region,2)",
    "concat_ws('-',region,region)",
    "md5(region)",
    "split_part(region,'-',1)",
    "date_part('year', d)",
    "age(d)",
    "make_date(2020,1,1)",
    "bool_or(amt>0)",
    "every(amt>0)",
    "stddev(amt)",
    "corr(amt,amt)",
    "mode() WITHIN GROUP (ORDER BY amt)",
    "count(*) FILTER (WHERE amt>0)",
    "j->>'a'",
    "j #>> '{a}'",
    "j @> '{}'::jsonb",
    "ARRAY[1,2]",
    "amt = ANY(ARRAY[1])",
    "amt BETWEEN 1 AND 2",
    "region LIKE ANY (ARRAY['a'])",
    "EXISTS (SELECT 1)",
    "amt IN (SELECT 1)",
    "abs(amt)",
    "ceil(amt)",
    "floor(amt)",
    "power(amt,2)",
    "sqrt(amt)",
    "mod(amt,2)",
    "amt % 2",
    "length(region)",
    "char_length(region)",
    "replace(region,'a','b')",
    "upper(region)",
    "initcap(region)",
    "lpad(region,3,'0')",
    "rpad(region,3)",
    "reverse(region)",
    "strpos(region,'a')",
    "starts_with(region,'a')",
    "regexp_replace(region,'a','b')",
    "regexp_match(region,'a')",
    "to_date('2020','YYYY')",
    "to_timestamp(1)",
    "to_number('1','9')",
    "date '2020-01-01'",
    "timestamp '2020-01-01'",
    "d AT TIME ZONE 'UTC'",
    "current_user",
    "session_user",
    "gen_random_uuid()",
    "random()",
    "lag(amt) over (order by amt)",
    "first_value(amt) over (order by amt)",
    "ntile(4) over ()",
    "percent_rank() over (order by amt)",
    "sum(amt) over (partition by region)",
    "avg(amt)",
    "min(amt)",
    "max(amt)",
    "array_length(ARRAY[1],1)",
    "cardinality(ARRAY[1])",
    "jsonb_array_elements(j)",
    "json_extract_path_text(j,'a')",
    "to_jsonb(region)",
    "row_to_json(o)",
    "x'1F'",
    "E'a\\\\nb'",
    "'a' ",
    "",
    " region",
    "NOT (amt>0)",
    "amt::float8",
    "amt::double precision",
    "width_bucket(amt,0,10,5)",
    "trunc(amt)",
    "sign(amt)",
    "log(amt)",
    "ln(amt)",
    "exp(amt)",
    "pi()",
    "degrees(amt)",
    "btrim(region)",
    "ltrim(region)",
    "rtrim(region)",
    "chr(65)",
    "ascii(region)",
    "encode(region::bytea,'hex')",
    "decode('00','hex')",
    "isfinite(d)",
    "justify_days(interval '1 day')",
    "date_bin('1 hour', d, d)",
    "generate_series(1,2)",
    "nextval('s')",
]

#: Review 9's sweep of ordinary statements (its s5.py).
_STATEMENTS = [
    "SELECT region FROM o WHERE amt IS NULL",
    "SELECT region FROM o WHERE amt IN (1,2)",
    "SELECT ARRAY(SELECT 1) AS a FROM o",
    "SELECT ROW(1,2) AS r FROM o",
    "SELECT region::text[] AS r FROM o",
    "SELECT region FROM o WHERE (amt > 0) IS TRUE",
    'SELECT region COLLATE "C" AS r FROM o',
    "SELECT region, GROUPING(region) AS g FROM o GROUP BY ROLLUP(region)",
    "SELECT current_date - 1 AS d FROM o",
    "SELECT EXTRACT(epoch FROM d) AS e FROM o",
    "SELECT region FROM o ORDER BY region NULLS LAST",
    "SELECT DISTINCT ON (region) region FROM o ORDER BY region",
    "SELECT region FROM o WHERE region !~ 'a'",
    "SELECT region FROM o WHERE NOT EXISTS (SELECT 1 FROM o o2 WHERE o2.region = o.region)",
    "WITH t AS (SELECT region FROM o) SELECT region FROM t",
    "SELECT o.region, p.amt FROM o JOIN p ON o.id = p.id",
    "SELECT region, sum(amt) AS s FROM o GROUP BY region HAVING sum(amt) > 0",
    "SELECT region FROM o UNION ALL SELECT region FROM p",
    "SELECT (amt)::numeric(10,2) AS n FROM o",
    "SELECT amt::bigint AS n FROM o",
    "SELECT d::timestamptz AS n FROM o",
    "SELECT region FROM o LIMIT 10 OFFSET 2",
    "SELECT TRUE AS t, NULL::int AS n FROM o",
    "SELECT xmlelement(name a, region) AS x FROM o",
    "SELECT json_build_array(region) AS x FROM o",
    "SELECT region FROM o WHERE d BETWEEN SYMMETRIC d AND d",
    "SELECT region FROM o WHERE amt > ALL (SELECT 1)",
    "SELECT d::date - d::date AS days FROM o",
    "SELECT amt / NULLIF(amt, 0) AS r FROM o",
    "SELECT format('%s', region) AS r FROM o",
    "SELECT jsonb_path_query_first(j, '$.a') AS r FROM o",
    "SELECT ts_rank(to_tsvector(region), to_tsquery('a')) AS r FROM o",
    "SELECT region FROM o WHERE to_tsvector(region) @@ to_tsquery('a')",
    "SELECT array_to_string(ARRAY[region], ',') AS r FROM o",
    "SELECT (ARRAY[1,2])[1] AS r FROM o",
    "SELECT j['a'] AS r FROM o",
    "SELECT amt::money AS r FROM o",
    "SELECT 1 AS r FROM o WHERE region IS NOT DISTINCT FROM 'a'",
    "SELECT CAST(region AS varchar(10)) AS r FROM o",
    "SELECT region FROM o FETCH FIRST 3 ROWS ONLY",
    "SELECT o.* FROM o",
    "SELECT * FROM o NATURAL JOIN p",
    "SELECT * FROM o, LATERAL (SELECT amt) s",
    "SELECT * FROM generate_series(1,3) g",
    "SELECT * FROM unnest(ARRAY[1,2]) AS u(x)",
    "SELECT region FROM o WHERE region LIKE 'a%' ESCAPE '!'",
]


@pytest.mark.parametrize("expression", _EXPRESSIONS)
def test_an_ordinary_expression_saves_untyped(expression):
    assert unexpressed_calls(f"SELECT {expression} AS x FROM o", {}, {}) == []


@pytest.mark.parametrize(
    "expression", [e for e in _EXPRESSIONS if not e.startswith("json_extract_path_text")]
)
def test_an_ordinary_expression_saves_typed(expression):
    """With o's columns typed, each call still resolves to an overload of pg_catalog."""
    assert unexpressed_calls(f"SELECT {expression} AS x FROM o", {}, {}, _TYPED) == []


@pytest.mark.parametrize("statement", _STATEMENTS)
def test_an_ordinary_statement_saves(statement):
    assert unexpressed_calls(statement, {}, {}) == []
    assert unexpressed_calls(statement, {}, {}, _TYPED) == []


# --- a call of one of PostgreSQL's names, by its signature --------------------------------------


@pytest.mark.parametrize(
    "expression",
    [
        "concat(region, amt, d)",  # VARIADIC "any"
        "concat_ws('-', region)",
        "format('%s %s', region, amt)",
        "count(*)",
        "count(DISTINCT amt)",
        "string_agg(region, ',' ORDER BY amt)",
        "array_agg(amt ORDER BY region)",
        "jsonb_path_query_first(j, '$.a')",  # its last two arguments have defaults
        "jsonb_extract_path_text(j, 'a', 'b')",  # VARIADIC text[]
        "jsonb_extract_path_text(j, VARIADIC ARRAY['a'])",
        "make_interval(days => 1)",
        "row_number() OVER (ORDER BY amt)",
        "percentile_disc(0.5) WITHIN GROUP (ORDER BY amt)",
        "rank(1) WITHIN GROUP (ORDER BY amt)",
        "round(amt, 2)",  # integer to numeric
        "left(region, 2)",
        "substring(region FROM 1 FOR 2)",
        "substring(region, 1, 2)",
        "position('a' IN region)",
        "extract(year FROM d)",
        "to_char(d, 'YYYY')",  # date to timestamp
        "upper(region::text)",
        "pg_catalog.initcap(region)",
        "length(region || amt::text)",
        "octet_length(1::int2::text)",
    ],
)
def test_a_call_pg_catalog_has_an_overload_of_saves(expression):
    assert unexpressed_calls(f"SELECT {expression} AS x FROM o", {}, {}, _TYPED) == []


@pytest.mark.parametrize(
    "expression, named",
    [
        ("upper(amt)", "upper"),  # no implicit cast of an integer to text
        ("initcap(amt::bigint)", "initcap"),
        ("left(region, 2.5)", "left"),  # numeric is not cast to integer implicitly
        ("json_extract_path_text(j, 'a')", "json_extract_path_text"),  # j is jsonb, not json
        ("length(region, region, region)", "length"),
        ("now(1)", "now"),
        ("concat_ws('-')", "concat_ws"),  # a variadic parameter takes at least one argument
        ("lower(VARIADIC ARRAY[region])", "lower"),
        ("pg_catalog.upper(d)", "upper"),
        ("upper(upper(amt))", "upper"),
    ],
)
def test_a_call_pg_catalog_has_no_overload_of_is_refused(expression, named):
    """Each resolves to no function of pg_catalog: on the build engine, to a user's function of
    that name, which may read any table."""
    assert named in unexpressed_calls(f"SELECT {expression} AS x FROM o", {}, {}, _TYPED)


def test_a_column_of_a_type_the_save_is_not_given_fits_any_overload():
    assert unexpressed_calls("SELECT upper(q.amt) AS x FROM o, q", {}, {}, _TYPED) == []


def test_a_column_is_typed_by_the_select_reading_it():
    """o.amt is an integer; the subquery's amt is p's numeric, which round(numeric, int) takes,
    and the outer one o's, which upper refuses."""
    inner = "SELECT (SELECT round(amt, 2) FROM p) AS r FROM o"
    assert unexpressed_calls(inner, {}, {}, _TYPED) == []
    outer = "SELECT (SELECT 1 FROM p) AS r, upper(amt) AS u FROM o"
    assert unexpressed_calls(outer, {}, {}, _TYPED) == ["upper"]


def test_at_read_a_call_is_judged_by_its_signature():
    """The read types the call's arguments by the registered columns (review 3's dept: emp_id
    an integer, label a varchar)."""
    assert _reads("SELECT d.id, upper(d.label) AS u FROM dept d") == ([], [])
    assert _reads("SELECT d.id, upper(d.emp_id) AS u FROM dept d")[1] == ["upper"]


# --- a polyfill by its own name only -------------------------------------------------------------


def test_at_read_a_schema_qualified_call_named_like_a_polyfill_is_unknown():
    definition = "SELECT d.id, fx.person_name(d.label, d.label, d.label, d.label) AS n FROM dept d"
    assert _reads(definition)[1] == ["person_name"]


def test_at_read_a_polyfill_by_its_own_name_is_known():
    definition = "SELECT d.id, person_name(d.label, d.label, d.label, d.label) AS n FROM dept d"
    assert _reads(definition) == ([], [])


# --- a function read as a relation ---------------------------------------------------------------


@pytest.mark.parametrize(
    "definition, named",
    [
        ("SELECT t.x FROM read_emp() AS t(x int)", "read_emp"),
        ("SELECT t.x FROM fx.generate_series(1, 2) AS t(x)", "generate_series"),
        ("SELECT t.x FROM o, LATERAL read_emp(o.id) AS t(x int)", "read_emp"),
        ("SELECT t.x FROM generate_series(region, 2) AS t(x) , o", "generate_series"),
    ],
)
def test_a_function_read_as_a_relation_is_refused_when_the_view_is_defined(definition, named):
    """REQ-2131: as a call in a value is, a function read in FROM is judged when the view is
    defined; only a code command (REQ-2249) or one of pg_catalog's is read there."""
    assert named in unexpressed_calls(definition, {}, {}, _TYPED)


@pytest.mark.parametrize(
    "definition",
    [
        "SELECT g FROM generate_series(1, 3) AS g",
        "SELECT u.x FROM unnest(ARRAY[1, 2]) AS u(x)",
        "SELECT t.ssn FROM get_emp_ssn('o') AS t",
        "SELECT o.region, e.key FROM o, LATERAL jsonb_each(o.j) AS e",
    ],
)
def test_a_relation_of_pg_catalog_or_a_command_saves(definition):
    commands = {"get_emp_ssn": {"name": "get_emp_ssn"}}
    assert unexpressed_calls(definition, {}, commands, _TYPED) == []


# --- a metric reference is expanded as the load expands it ---------------------------------------


def test_a_registered_metric_saves_and_its_expression_is_judged(fake_state):  # noqa: F811
    from provisa.api.admin import schema_common
    from provisa.core.models import Metric

    fake_state.metrics = {
        "total": Metric(name="total", expression="SUM(o.amt)"),
        "odd": Metric(name="odd", expression="SUM(nosuchfn(o.amt))"),
    }
    schema_common.check_view_calls(
        "ok", "SELECT region, metric('total') AS t FROM o GROUP BY region"
    )
    with pytest.raises(ValueError, match="nosuchfn"):
        schema_common.check_view_calls(
            "odd", "SELECT region, metric('odd') AS t FROM o GROUP BY region"
        )


def test_a_metric_name_is_matched_as_the_load_matches_it(fake_state):  # noqa: F811
    """The load's expansion (config_loader._expand_view_metrics) finds a metric by its name as
    written: the save refuses what it would refuse."""
    from provisa.api.admin import schema_common
    from provisa.core.models import Metric

    fake_state.metrics = {"total": Metric(name="total", expression="SUM(o.amt)")}
    with pytest.raises(ValueError, match="TOTAL"):
        schema_common.check_view_calls("case", "SELECT metric('TOTAL') AS t FROM o")


# --- every refusal of the lowering is a refusal of the save --------------------------------------


def _refusals() -> list[BaseException]:
    import sqlglot.errors

    from provisa.transpiler import are_re2, pg_type_literals, to_char
    from provisa.transpiler.polyfill import notation

    return [
        sqlglot.errors.ParseError("unreadable"),
        notation.Refused(notation.Refusal("0A000", "a value of the call has no form")),
        to_char.ElementRefused("an element"),
        pg_type_literals.Refused("22P02", "a literal of no form"),
        are_re2.NoForm("a pattern of no form"),
    ]


@pytest.mark.parametrize("refusal", range(5))
def test_a_refusal_of_the_lowering_is_a_value_error_naming_the_view(fake_state, refusal):  # noqa: F811
    """_table_ops catches ValueError alone: each refusal the lowering raises is one."""
    from provisa.api.admin import schema_common

    raised = _refusals()[refusal]

    def lower(_tree, *, generated):  # noqa: ARG001
        raise raised

    fake_state.federation_engine = SimpleNamespace(physical_tree=lower)
    with pytest.raises(ValueError, match="'refused'") as caught:
        schema_common.check_view_calls("refused", "SELECT region FROM o")
    assert caught.value.__cause__ is raised


def test_a_call_sqlglot_cannot_read_is_a_refusal_naming_it(fake_state):  # noqa: F811
    from provisa.api.admin import schema_common

    with pytest.raises(ValueError, match="upper"):
        schema_common.check_view_calls("arity", "SELECT upper(region, region) AS u FROM o")


# --- the build engine's real lowering ------------------------------------------------------------


def _runtime(engine: str):  # noqa: ANN202
    from provisa.federation.engine import build_engine
    from provisa.federation.runtime import EngineRuntime

    state = SimpleNamespace(view_sql_map={}, replica_routes=None, schema_build_cache={"tables": []})
    return EngineRuntime(build_engine(engine), state)


@pytest.mark.parametrize("engine", ["duckdb", "pg"])
def test_the_save_lowers_through_the_engines_own_physical_tree(fake_state, engine):  # noqa: F811
    """INFO 8: CASE, GROUPING and a polyfill save through EngineRuntime.physical_tree itself."""
    from provisa.api.admin import schema_common

    fake_state.federation_engine = _runtime(engine)
    schema_common.check_view_calls(
        "real",
        "SELECT region, CASE WHEN amt > 0 THEN 1 END AS x, person_name(a, b, c, d) AS n, "
        "GROUPING(region) AS g FROM o GROUP BY ROLLUP (region)",
    )


def test_the_real_lowering_refuses_what_its_dialect_has_no_form_of(fake_state):  # noqa: F811
    from provisa.api.admin import schema_common

    fake_state.federation_engine = _runtime("duckdb")
    with pytest.raises(ValueError, match="to_tsvector"):
        schema_common.check_view_calls("ts", "SELECT to_tsvector(region) AS t FROM o")


# --- what an argument's type is read from ---------------------------------------------------------

_DEPT_TYPED = {"dept": {"id": "integer", "emp_id": "integer", "label": "varchar", "h": "hstore"}}


@pytest.mark.parametrize(
    "definition",
    [
        # An operator over an integer column is an integer.
        "SELECT d.id, initcap(d.emp_id + 1) AS ssn FROM dept d",
        # A call of pg_catalog's returns its overload's type: abs(int4) is an int4.
        "SELECT d.id, initcap(abs(d.emp_id)) AS ssn FROM dept d",
        # A derived table's output is typed by what its query computes.
        "SELECT x.id, initcap(x.e) AS ssn FROM (SELECT d.id, d.emp_id AS e FROM dept d) AS x",
        # ... and a CTE's.
        "WITH c AS (SELECT id, emp_id FROM dept) SELECT c.id, initcap(c.emp_id) AS ssn FROM c",
        # A scalar subquery is its one output's type.
        "SELECT d.id, initcap((SELECT max(e.emp_id) FROM dept e)) AS ssn FROM dept d",
        # A type pg_catalog does not hold is taken only by a parameter that takes any value.
        "SELECT d.id, upper(d.h) AS ssn FROM dept d",
    ],
)
def test_an_argument_is_typed_by_what_computes_it(definition):
    """REQ-2131 (amended 2026-12-22): each resolves to no overload of pg_catalog, so to a user's
    function of that name: refused when the view is defined, and unknown at read."""
    from provisa.mv.transform_view_rules import ViewRelationUntraced

    from tests.unit.test_view_masks_review3_probes import _read

    assert unexpressed_calls(definition, {}, {}, _DEPT_TYPED) != []
    if "d.h)" not in definition:  # review 3's dept holds no hstore column
        assert _reads(definition)[1] != []
        with pytest.raises(ViewRelationUntraced, match=r"\[V003\]"):
            _read(definition, [("id", "integer"), ("ssn", "varchar")], ("ssn",))


def test_a_cte_named_like_a_table_is_typed_as_the_cte():
    definition = (
        "WITH dept AS (SELECT label AS emp_id FROM fx.dept) "
        "SELECT initcap(dept.emp_id) AS ssn FROM dept"
    )
    assert unexpressed_calls(definition, {}, {}, _DEPT_TYPED) == []


def test_a_column_read_by_its_published_name_is_typed():
    """The read's column types hold each column by its published name too."""
    from provisa.mv.transform_view_rules import column_types

    from tests.unit.test_view_masks_review3_probes import _gov

    gov = _gov([("id", "integer"), ("ssn", "varchar")])
    gov.published = {3: {"empid": "emp_id"}}
    typed = column_types(gov)
    assert typed["dept"]["empid"] == "integer"
    assert unexpressed_calls("SELECT initcap(d.empid) AS s FROM dept d", {}, {}, typed) != []


def test_the_save_types_a_call_by_the_registered_columns(fake_state):  # noqa: F811
    """check_view_calls types each argument by state.tables' columns, in the shape the schema
    build reads them (stage2.build_governance_context)."""
    from provisa.api.admin import schema_common

    fake_state.tables = [
        {
            "id": 1,
            "source_id": "s",
            "schema_name": "public",
            "domain_id": "sales",
            "table_name": "o",
            "columns": [
                {"column_name": "amt", "data_type": "integer"},
                {"column_name": "region", "data_type": "varchar"},
            ],
        }
    ]
    schema_common.check_view_calls("typed", "SELECT initcap(o.region) AS r FROM sales.o")
    with pytest.raises(ValueError, match="initcap"):
        schema_common.check_view_calls("typed", "SELECT initcap(o.amt) AS r FROM sales.o")
    with pytest.raises(ValueError, match="initcap"):
        schema_common.check_view_calls("typed", "SELECT initcap(amt) AS r FROM o")
