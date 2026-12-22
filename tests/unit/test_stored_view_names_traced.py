# Copyright (c) 2026 Kenneth Stott
# Canary: 5d0e2b7c-8a41-4f93-b6e5-2c19d7a4f860
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A stored view's output is traced to the columns it is computed from by the names its
definition reads them by, as a direct read resolves a name (``stage2.column_named``): in any
letter case, through an alias in another case, a CTE, an alias column list on a CTE, a subquery
or a table, a LATERAL item, a whole-row reference, a union, a star, an expression, a window and a
view below. So each mask, hidden column and row rule on what it is computed from holds on it. An
output whose source cannot be traced is refused by name, never read as stored."""

# Requirements: REQ-2131, REQ-2249

from __future__ import annotations

import pytest

from provisa.mv.models import MVStatus
from tests.unit.asked_as import _a_person_asks  # noqa: F401
from tests.unit.test_approval_hook_holds import (  # noqa: F401
    _PATHS,
    _no_rebuild,
    commanded,
    pipeline,
    two,
)
from tests.unit.test_transform_view_read import (
    _answered,
    _items,
    _over_a_view,
    _read_over,
    _reader,
    _state,
    _east,
)
from tests.unit.test_view_definition_names import _define

pytestmark = pytest.mark.unit

_STATEMENT = "SELECT id, city FROM clean_suppliers"
_MASKED = "'***'"
_STORED_ID = '"clean_suppliers"."id"'

#: Each form of a definition of ``clean_suppliers(id, street, city, country)`` over
#: ``fx.suppliers(id, raw_address, region)``: ``id`` from the input's ``id``, the rest from its
#: ``raw_address``.
_FORMS = {
    "plain": "SELECT id, clean_address(raw_address) FROM fx.suppliers",
    "columns in upper case": "SELECT ID, clean_address(RAW_ADDRESS) FROM fx.suppliers",
    "an output alias in upper case": (
        "SELECT id AS ID, clean_address(raw_address) FROM fx.suppliers"
    ),
    "a table alias in another case": (
        "SELECT S.id, clean_address(S.raw_address) FROM fx.suppliers AS s"
    ),
    "a CTE named in another case": (
        "WITH C AS (SELECT id, raw_address FROM fx.suppliers) "
        "SELECT id, clean_address(raw_address) FROM c"
    ),
    "a CTE column cased other than its use": (
        "WITH c AS (SELECT id AS Ident, raw_address AS Raw FROM fx.suppliers) "
        "SELECT IDENT AS id, clean_address(raw) FROM c"
    ),
    "a CTE column list": (
        "WITH c(i, r) AS (SELECT id, raw_address FROM fx.suppliers) "
        "SELECT i AS id, clean_address(r) FROM c"
    ),
    "a subquery column list": (
        "SELECT s.i AS id, clean_address(s.r) "
        "FROM (SELECT id, raw_address FROM fx.suppliers) AS s(i, r)"
    ),
    "a table column list": "SELECT s.i AS id, clean_address(s.r) FROM fx.suppliers AS s(i, r)",
    "a LATERAL output": (
        "SELECT s.id, clean_address(l.r) FROM fx.suppliers AS s "
        "CROSS JOIN LATERAL (SELECT s.raw_address AS r) AS l"
    ),
    "a whole-row reference": ("SELECT s.id, clean_address(CAST(s AS TEXT)) FROM fx.suppliers AS s"),
    "a whole row as a star": (
        "SELECT s.id, clean_address(row_to_json(s.*)::text) FROM fx.suppliers AS s"
    ),
    "a correlated subquery": (
        "SELECT S.ID, clean_address((SELECT x.raw_address FROM fx.suppliers AS x "
        "WHERE x.id = S.ID)) FROM fx.suppliers AS S"
    ),
    "a union": (
        "SELECT 0 AS id, clean_address('') FROM fx.suppliers "
        "UNION ALL SELECT ID, clean_address(RAW_ADDRESS) FROM fx.suppliers"
    ),
    "a star over a derived table": (
        "SELECT * FROM (SELECT ID, clean_address(RAW_ADDRESS) FROM fx.suppliers) AS s"
    ),
    "a qualified star": (
        "SELECT S.* FROM (SELECT ID, clean_address(RAW_ADDRESS) FROM fx.suppliers) AS s"
    ),
    "an expression": "SELECT ID + 0 AS id, clean_address(UPPER(RAW_ADDRESS)) FROM fx.suppliers",
    "a window": (
        "SELECT max(ID) OVER (PARTITION BY REGION) AS id, clean_address(RAW_ADDRESS) "
        "FROM fx.suppliers"
    ),
    "a VALUES list": (
        "SELECT s.id, clean_address(v.a) FROM fx.suppliers AS s "
        "CROSS JOIN LATERAL (VALUES (s.RAW_ADDRESS)) AS v(a)"
    ),
}


@pytest.mark.parametrize("form", list(_FORMS))
def test_a_mask_holds_on_each_output_computed_from_the_masked_column(form):
    gov = _reader(masked=("raw_address", "id"))
    items = _items(_answered(_STATEMENT, _state(MVStatus.FRESH, definition=_FORMS[form]), gov))
    assert {items[c] for c in ("street", "city", "country")} == {_MASKED}
    assert items["id"] != _STORED_ID


@pytest.mark.parametrize("form", list(_FORMS))
def test_a_reader_with_no_mask_reads_each_form_as_stored(form):
    items = _items(
        _answered(_STATEMENT, _state(MVStatus.FRESH, definition=_FORMS[form]), _reader())
    )
    assert items == {c: f'"clean_suppliers"."{c}"' for c in ("id", "street", "city", "country")}


@pytest.mark.parametrize(
    "definition, untraced",
    [
        ("SELECT id, clean_address(nowhere) FROM fx.suppliers", "nowhere"),
        ("SELECT id, clean_address(s.raw_address) FROM fx.suppliers AS t", "s.raw_address"),
        (
            "SELECT o.id, clean_address(o.raw_address) FROM fx.offices AS o",
            "'o'",
        ),
    ],
)
def test_an_output_whose_source_cannot_be_traced_is_refused_by_name(definition, untraced):
    """Refused for a reader with a mask; a reader whose rules narrow nothing reads the stored
    rows as they are (REQ-2131)."""
    state = _state(MVStatus.FRESH, definition=definition)
    with pytest.raises(PermissionError, match=f"V003.*{untraced}.*cannot be traced"):
        _answered(_STATEMENT, state, _reader(masked=("raw_address",)))
    assert _items(_answered(_STATEMENT, state, _reader()))["city"] == '"clean_suppliers"."city"'


def test_a_stored_column_no_output_is_is_refused_by_name():
    """The view's registered ``country`` is no output of this definition."""
    state = _state(MVStatus.FRESH, definition="SELECT id, raw_address AS street FROM fx.suppliers")
    with pytest.raises(PermissionError, match="V003.*'city'.*cannot be traced"):
        _answered(_STATEMENT, state, _reader(masked=("region",)))
    assert _items(_answered(_STATEMENT, state, _reader()))["city"] == '"clean_suppliers"."city"'


def test_a_stored_column_kept_in_its_authors_letter_case_is_its_output():
    """An engine that keeps an unquoted name's case registers ``AS ID`` as ``ID``."""
    gov = _reader(masked=("id",))
    gov.all_columns[2] = [("ID", "integer"), *gov.all_columns[2][1:]]
    definition = "SELECT id AS ID, clean_address(raw_address) FROM fx.suppliers"
    answered = _answered(_STATEMENT, _state(MVStatus.FRESH, definition=definition), gov)
    assert "CAST(NULL AS INT)" in answered


def test_outputs_told_apart_only_by_letter_case_are_refused():
    gov = _reader(masked=("region",))
    gov.all_columns[2] = [("Id", "integer"), *gov.all_columns[2][1:]]
    definition = (
        'SELECT id AS "ID", raw_address AS "iD", clean_address(raw_address) FROM fx.suppliers'
    )
    with pytest.raises(PermissionError, match="V003.*'id'.*letter case"):
        _answered(_STATEMENT, _state(MVStatus.FRESH, definition=definition), gov)


# --- a view below -----------------------------------------------------------------------------------

_BELOW = {
    "columns in upper case": (
        "SELECT S.ID, clean_address(S.RAW_ADDRESS) FROM "
        "(SELECT ID, RAW_ADDRESS FROM fx.local_suppliers) AS S"
    ),
    "a column list": ("SELECT s.i AS id, clean_address(s.r) FROM fx.local_suppliers AS s(i, r)"),
    "a CTE in another case": (
        "WITH L AS (SELECT * FROM fx.local_suppliers) SELECT id, clean_address(raw_address) FROM l"
    ),
}


@pytest.mark.parametrize("form", list(_BELOW))
def test_a_mask_on_the_view_below_holds_through_each_form(form):
    from provisa.security.masking import MaskingRule, MaskType

    state, gov, views = _over_a_view(_BELOW[form])
    gov.masking_rules[(3, "raw_address")] = (MaskingRule(MaskType.constant, value="***"), "varchar")
    items = _items(_read_over(state, gov, views))
    assert items["city"] == _MASKED and items["id"] == _STORED_ID


def test_a_mask_on_the_view_below_holds_on_an_output_under_its_published_name():
    """The view below gives raw_address as ``addr``, the name its table publishes it under."""
    from provisa.security.masking import MaskingRule, MaskType

    state, gov, views = _over_a_view(
        "SELECT S.id, clean_address(S.addr) FROM fx.local_suppliers AS S"
    )
    views["fx.local_suppliers"] = "SELECT id, raw_address AS addr, region FROM fx.suppliers"
    gov.published = {3: {"addr": "raw_address"}}
    gov.published_name = {(3, "raw_address"): "addr"}
    gov.masking_rules[(3, "raw_address")] = (MaskingRule(MaskType.constant, value="***"), "varchar")
    items = _items(_read_over(state, gov, views))
    assert items["city"] == _MASKED and items["id"] == _STORED_ID


@pytest.mark.parametrize("form", list(_BELOW))
def test_a_column_the_view_below_hides_is_refused_through_each_form(form):
    state, gov, views = _over_a_view(_BELOW[form])
    gov.visible_columns[3] = frozenset({"id", "region"})
    with pytest.raises(PermissionError, match="V003.*raw_address"):
        _read_over(state, gov, views)


# --- row rules --------------------------------------------------------------------------------------


def test_a_row_rule_reads_an_input_by_the_name_its_alias_folds_to():
    """``AS S`` is read as ``s``: the build keeps the rule's column under that name, and the
    reader's rule filters over it."""
    from provisa.mv.transform_view_rules import kept_inputs, roles_rules, with_rule_inputs
    from tests.unit.test_transform_view_read import _gov

    definition = "SELECT S.id, clean_address(S.raw_address) FROM fx.suppliers AS S"
    state = _state(MVStatus.FRESH, {1: _east()}, definition=definition)
    kept = kept_inputs(definition, _gov().table_map, roles_rules(state))
    assert kept == [("s", 1, "region")]
    assert with_rule_inputs(definition, kept).endswith(
        '"s"."region" AS "__rule_input_s__region" FROM fx.suppliers AS S'
    )
    answered = _answered(_STATEMENT, state, _reader(row_rule=True))
    assert 'WHERE "clean_suppliers"."__rule_input_s__region" = \'east\'' in answered


def test_a_row_rule_on_an_input_read_through_a_column_list_is_refused():
    """Its columns are read by other names: the stored rows keep none of them."""
    definition = "SELECT s.i AS id, clean_address(s.r) FROM fx.suppliers AS s(i, r, reg)"
    state = _state(MVStatus.FRESH, {1: _east()}, definition=definition)
    with pytest.raises(PermissionError, match="cannot filter view 'clean_suppliers'"):
        _answered(_STATEMENT, state, _reader(row_rule=True))


def test_a_mask_by_a_column_beside_it_reads_it_by_the_name_it_folds_to():
    from tests.unit.test_transform_view_read import _masked_where_east

    definition = "SELECT ID, clean_address(RAW_ADDRESS), REGION AS Area FROM fx.suppliers AS S"
    gov = _masked_where_east()
    gov.all_columns[2] = [*gov.all_columns[2], ("area", "varchar")]
    items = _items(_answered(_STATEMENT, _state(MVStatus.FRESH, definition=definition), gov))
    assert '"clean_suppliers"."area"' in items["city"]


# --- one name, two tables -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT id FROM customers",
        "SELECT id FROM CUSTOMERS",
        "SELECT * FROM rank_it('customers') AS r",
    ],
)
def test_a_name_two_tables_have_but_for_letter_case_is_refused(sql):
    from provisa.mv.view_inputs import InputUnresolved
    from tests.unit.test_view_definition_names import _model, _named

    ctx = _model((1, "pg", "public", "Customers"), (2, "pg", "public", "customers"))
    with pytest.raises(InputUnresolved, match="more than one table"):
        _named(sql, ctx)


def test_a_name_one_table_has_twice_is_that_table():
    import dataclasses

    from tests.unit.test_view_definition_names import _model, _named

    ctx = _model((1, "pg", "public", "customers"))
    meta = ctx.tables["public_customers"]
    ctx.tables["public_customers"] = dataclasses.replace(meta, original_table_name="customers")
    assert _named("SELECT id FROM customers", ctx).startswith(
        'SELECT id FROM "pg"."public"."customers"'
    )


# --- on the raw and compiled paths ------------------------------------------------------------------

#: Each form of ``sales.v(id)`` over ``sales.orders(id, region, note)``: ``id`` from ``note``.
_PATH_FORMS = {
    "a column in upper case": "SELECT NOTE AS id FROM orders",
    "an output alias in upper case": "SELECT note AS ID FROM orders",
    "a CTE named in another case": "WITH C AS (SELECT note FROM orders) SELECT note AS id FROM c",
    "a CTE column cased other than its use": (
        "WITH c AS (SELECT note AS Note FROM orders) SELECT NOTE AS id FROM c"
    ),
    "a CTE column list": "WITH c(x) AS (SELECT note FROM orders) SELECT x AS id FROM c",
    "a subquery column list": "SELECT s.x AS id FROM (SELECT note FROM orders) AS s(x)",
    "a table column list": "SELECT o.n AS id FROM orders AS o(i, r, n)",
    "a LATERAL output": (
        "SELECT l.n AS id FROM orders AS o CROSS JOIN LATERAL (SELECT o.note AS n) AS l"
    ),
    "a whole-row reference": "SELECT CAST(o AS TEXT) AS id FROM orders AS o",
}


class _Read(Exception):
    """The governed statement as the stored view is read into it: what the path routes on."""


@pytest.mark.asyncio
@pytest.mark.parametrize("path", list(_PATHS))
@pytest.mark.parametrize("form", list(_PATH_FORMS))
async def test_a_mask_holds_on_a_stored_view_on_each_path(
    commanded,  # noqa: F811
    monkeypatch,
    path,
    form,
):
    from provisa.mv import view_read
    from provisa.security.masking import MaskingRule, MaskType

    p = commanded("orders")
    _define(p, _PATH_FORMS[form])
    p.state.masking_rules = {
        (1, "analyst"): {"note": (MaskingRule(MaskType.constant, value="***"), "varchar")}
    }
    real = view_read.read_stored_view_tree

    async def read(tree, state, gov):
        assert await real(tree, state, gov)
        raise _Read(tree.sql(dialect="postgres"))

    monkeypatch.setattr(view_read, "read_stored_view_tree", read)
    with pytest.raises(_Read) as read_as:
        await _PATHS[path](p, "SELECT id FROM sales.v")
    # note's constant mask, typed as the view's integer column (REQ-2131): never the stored id.
    assert 'CAST(NULL AS INT) AS "id" FROM sales.v' in str(read_as.value), read_as.value


# --- set-returning functions ------------------------------------------------------------------------

#: Each form of ``clean_suppliers`` whose addresses are read from a set-returning function over
#: ``raw_address``, by a name ``fx.suppliers`` also has a column of: PostgreSQL binds it to the
#: function's column, nearest first.
_FUNCTION_FORMS = {
    "json_each_text's value": (
        "SELECT s.id, clean_address((SELECT value FROM json_each_text(s.raw_address::json) "
        "LIMIT 1)) FROM fx.suppliers AS s"
    ),
    "a column list shorter than its columns": (
        "SELECT s.id, clean_address((SELECT value FROM json_each_text(s.raw_address::json) "
        "AS j(k) LIMIT 1)) FROM fx.suppliers AS s"
    ),
    "json_each_text's key": (
        "SELECT s.id, clean_address((SELECT key FROM json_each_text(s.raw_address::json) "
        "LIMIT 1)) FROM fx.suppliers AS s"
    ),
    "an unaliased unnest": (
        "SELECT s.id, clean_address((SELECT unnest FROM unnest(string_to_array(s.raw_address, "
        "',')) LIMIT 1)) FROM fx.suppliers AS s"
    ),
    "an unaliased generate_series": (
        "SELECT s.id, clean_address((SELECT generate_series::text FROM "
        "generate_series(1, length(s.raw_address)) LIMIT 1)) FROM fx.suppliers AS s"
    ),
    "a LATERAL derived table": (
        "SELECT s.id, clean_address(x.v) FROM fx.suppliers AS s "
        "CROSS JOIN LATERAL (SELECT value AS v FROM json_each_text(s.raw_address::json)) AS x"
    ),
    "a column definition list": (
        "SELECT s.id, clean_address((SELECT value FROM "
        "json_to_record(s.raw_address::json) AS r(value text))) FROM fx.suppliers AS s"
    ),
    "a VALUES column past its column list": (
        "SELECT s.id, clean_address((SELECT column2 FROM (VALUES (1, s.raw_address)) AS v(a))) "
        "FROM fx.suppliers AS s"
    ),
}


def _with_outer_names(gov):
    """``fx.suppliers`` with a column of each name a set-returning function gives its column."""
    names = ("value", "key", "unnest", "generate_series", "column2")
    gov.all_columns[1] = [*gov.all_columns[1], *((n, "varchar") for n in names)]
    return gov


@pytest.mark.parametrize("form", list(_FUNCTION_FORMS))
def test_a_set_returning_functions_column_is_read_before_an_outer_one(form):
    """Read in a LATERAL item, json_each_text's row count for each supplier is computed from its
    raw_address: it chose the stored rows, so id is masked with it as well. Read in a subquery
    of the select list, the function chooses no row of the view, and id stays in clear."""
    gov = _with_outer_names(_reader(masked=("raw_address",)))
    state = _state(MVStatus.FRESH, definition=_FUNCTION_FORMS[form])
    items = _items(_answered(_STATEMENT, state, gov))
    assert {items[c] for c in ("street", "city", "country")} == {_MASKED}
    chosen = form == "a LATERAL derived table"
    assert (items["id"] == _STORED_ID) is not chosen


@pytest.mark.parametrize(
    "relation, named",
    [
        ("my_rows(s.raw_address)", "my_rows"),
        ("unnest(string_to_array(s.raw_address, ','), ARRAY[1])", "unnest"),
        ("ROWS FROM (unnest(string_to_array(s.raw_address, ','))) AS r(value)", "ROWS FROM"),
        ("unnest(string_to_array(s.raw_address, ',')) WITH ORDINALITY AS u(value, n)", "unnest"),
        ("generate_series(1, 2) WITH ORDINALITY AS g(value, n)", "generate_series"),
    ],
)
def test_a_function_whose_columns_are_unknown_is_refused_by_name(relation, named):
    gov = _with_outer_names(_reader(masked=("raw_address",)))
    definition = (
        f"SELECT s.id, clean_address((SELECT value FROM {relation} LIMIT 1)) FROM fx.suppliers AS s"
    )
    state = _state(MVStatus.FRESH, definition=definition)
    with pytest.raises(PermissionError, match=f"V003.*{named}"):
        _answered(_STATEMENT, state, gov)


def test_a_lateral_function_with_ordinality_is_refused_by_name():
    definition = (
        "SELECT s.id, clean_address(u.value) FROM fx.suppliers AS s CROSS JOIN LATERAL "
        "unnest(string_to_array(s.raw_address, ',')) WITH ORDINALITY AS u(value, n)"
    )
    state = _state(MVStatus.FRESH, definition=definition)
    with pytest.raises(PermissionError, match="V003.*unnest.*ORDINALITY"):
        _answered(_STATEMENT, state, _reader(masked=("region",)))
    assert _items(_answered(_STATEMENT, state, _reader()))["city"] == '"clean_suppliers"."city"'


# --- values a predicate carries ---------------------------------------------------------------------

#: Each form whose addresses are a value a predicate holds equal to, or chooses by,
#: ``raw_address``.
_PREDICATE_FORMS = {
    "a join on the masked column": (
        "SELECT s.id, clean_address(d.value) FROM fx.suppliers AS s "
        "JOIN fx.suppliers AS d ON d.value = s.raw_address"
    ),
    "a correlated subquery's filter": (
        "SELECT s.id, clean_address((SELECT d.value FROM fx.suppliers AS d "
        "WHERE d.value = s.raw_address LIMIT 1)) FROM fx.suppliers AS s"
    ),
    "a join USING a column equal to it": (
        "SELECT s.id, clean_address(s.value) FROM fx.suppliers AS s "
        "JOIN (SELECT raw_address AS value FROM fx.suppliers) AS d USING (value)"
    ),
    "a chain of equalities": (
        "SELECT s.id, clean_address(e.value) FROM fx.suppliers AS s "
        "JOIN fx.suppliers AS d ON d.key = s.raw_address JOIN fx.suppliers AS e ON e.value = d.key"
    ),
    "a scalar subquery it is equal to": (
        "SELECT s.id, clean_address(d.value) FROM fx.suppliers AS s "
        "JOIN fx.suppliers AS d ON d.value = (SELECT x.raw_address FROM fx.suppliers AS x "
        "WHERE x.id = s.id)"
    ),
    "an IN subquery": (
        "SELECT s.id, clean_address(d.value) FROM fx.suppliers AS s "
        "JOIN fx.suppliers AS d ON d.value IN (SELECT x.raw_address FROM fx.suppliers AS x)"
    ),
    "an IN list": (
        "SELECT s.id, clean_address(d.value) FROM fx.suppliers AS s "
        "JOIN fx.suppliers AS d ON d.value IN (s.raw_address)"
    ),
}


@pytest.mark.parametrize("form", list(_PREDICATE_FORMS))
def test_an_output_a_predicate_holds_equal_to_a_masked_column_is_masked(form):
    """A join's condition on the masked column chose the stored rows, so id, beside the
    addresses, is masked with it as well; a filter inside a subquery of the select list chooses
    no row of the view, and id stays in clear."""
    gov = _with_outer_names(_reader(masked=("raw_address",)))
    state = _state(MVStatus.FRESH, definition=_PREDICATE_FORMS[form])
    items = _items(_answered(_STATEMENT, state, gov))
    assert {items[c] for c in ("street", "city", "country")} == {_MASKED}
    chosen = form != "a correlated subquery's filter"
    assert (items["id"] == _STORED_ID) is not chosen


def _lineage(definition, gov):
    from provisa.mv.transform_view_rules import output_lineage
    from tests.unit.test_transform_view_read import CLEAN_ADDRESS

    return dict(
        output_lineage("clean_suppliers", definition, gov, {}, {"clean_address": CLEAN_ADDRESS}, {})
    )


def test_an_exists_is_computed_from_the_columns_its_filter_reads():
    gov = _reader()
    found = _lineage(
        "SELECT EXISTS(SELECT 1 FROM fx.suppliers AS x WHERE x.raw_address = 'a') AS e", gov
    )
    assert found == {"e": frozenset({(1, "raw_address")})}


def test_a_join_equality_chooses_the_rows_of_every_output():
    """The join kept the rows whose raw_address matched a value: each output tells which."""
    gov = _with_outer_names(_reader())
    found = _lineage(
        "SELECT s.value AS sv, d.value AS dv FROM fx.suppliers AS s "
        "JOIN fx.suppliers AS d ON d.value = s.raw_address",
        gov,
    )
    assert found["sv"] == {(1, "value"), (1, "raw_address")}
    assert found["dv"] == {(1, "value"), (1, "raw_address")}


def test_a_row_rule_on_a_table_read_again_in_a_subquery_is_refused():
    """The subquery's row is any row of the table, not the stored row's: the rule cannot hold."""
    definition = (
        "SELECT s.id, clean_address((SELECT d.raw_address FROM fx.suppliers AS d "
        "WHERE d.id = s.id + 1)) FROM fx.suppliers AS s"
    )
    state = _state(MVStatus.FRESH, {1: _east()}, definition=definition)
    with pytest.raises(PermissionError, match="cannot filter view 'clean_suppliers'"):
        _answered(_STATEMENT, state, _reader(row_rule=True))


def test_a_row_rule_holds_on_each_read_of_a_joined_table():
    definition = _PREDICATE_FORMS["a join on the masked column"]
    state = _state(MVStatus.FRESH, {1: _east()}, definition=definition)
    answered = _answered(_STATEMENT, state, _with_outer_names(_reader(row_rule=True)))
    assert '"clean_suppliers"."__rule_input_s__region" = \'east\'' in answered
    assert '"clean_suppliers"."__rule_input_d__region" = \'east\'' in answered


# --- output names and unsupported relations ---------------------------------------------------------


@pytest.mark.parametrize(
    "item, name",
    [
        ("upper(s.region)", "upper"),
        ("coalesce(s.region, '')", "coalesce"),
        ("CASE WHEN s.id > 0 THEN s.region END", "case"),
        ("s.raw_address::json ->> 'a'", "?column?"),
        ("s.region::text", "region"),
        ("'a'::text", "text"),
        ("EXISTS(SELECT 1 FROM fx.suppliers AS x WHERE x.id = s.id)", "exists"),
        ("(SELECT x.region FROM fx.suppliers AS x LIMIT 1)", "region"),
        ("greatest(s.id, 1)", "greatest"),
        ("my_function(s.region)", "my_function"),
        ("s.id + 1", "?column?"),
    ],
)
def test_a_computed_output_is_named_as_postgresql_names_it(item, name):
    found = _lineage(f"SELECT {item} FROM fx.suppliers AS s", _reader())
    assert list(found) == [name]


def test_a_computed_output_is_read_under_its_name():
    gov = _reader(masked=("region",))
    gov.all_columns[2] = [*gov.all_columns[2], ("upper", "text")]
    definition = "SELECT id, clean_address(raw_address), upper(region) FROM fx.suppliers"
    items = _items(_answered(_STATEMENT, _state(MVStatus.FRESH, definition=definition), gov))
    assert items["upper"] == _MASKED and items["city"] == '"clean_suppliers"."city"'


@pytest.mark.parametrize(
    "definition, named",
    [
        (
            "SELECT s.a AS id, clean_address(s.b) FROM fx.suppliers AS s(a, b, c, d)",
            "s",
        ),
        (
            "SELECT j.id, clean_address(j.raw_address) FROM "
            "(fx.suppliers AS a JOIN fx.suppliers AS b USING (id)) AS j",
            "a parenthesized join",
        ),
        (
            "SELECT a.id, clean_address(b.raw_address) FROM (fx.suppliers AS a CROSS JOIN "
            "fx.suppliers AS b)",
            "a parenthesized join",
        ),
    ],
)
def test_an_unsupported_relation_is_refused_by_name(definition, named):
    state = _state(MVStatus.FRESH, definition=definition)
    with pytest.raises(PermissionError, match=f"V003.*{named}"):
        _answered(_STATEMENT, state, _reader(masked=("region",)))
    assert _items(_answered(_STATEMENT, state, _reader()))["city"] == '"clean_suppliers"."city"'
