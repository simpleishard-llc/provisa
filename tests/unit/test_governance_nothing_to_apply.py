# Copyright (c) 2026 Kenneth Stott
# Canary: ca6af2d5-d799-4015-b295-e6ea88a0aa55
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A table a role has nothing to apply to is left as it stands (REQ-2403).

Every registered table a statement read was replaced by the role's governed relation, whether or
not a rule changed anything in it. For a role with no rule on the table that is the table again,
and it cost a new SQL statement 5.1 ms: the relation, and every later stage's copies, walks and
writes of it.

The property kept: every rule that applies is applied. Each rule, alone, keeps the governed
relation here; so does a table with no decision; and so does any read that could take in a column
the source holds and nobody registered, which only the governed relation keeps out of reach."""

# Requirements: REQ-2403, REQ-039

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest
import sqlglot
import sqlglot.expressions as exp

from provisa.compiler.governed_relation import read_through
from provisa.compiler.rls import HIDDEN, PLAIN, MemberReads
from provisa.compiler.sql_types import CompilationContext, TableMeta
from provisa.compiler.stage2 import (
    GovernanceContext,
    _converted_on_read,
    _nothing_to_apply,
    governed_tree,
)
from provisa.security.masking import MaskingRule, MaskType

_TRIPS, _ZONES = 1, 2


def _gov(**kwargs) -> GovernanceContext:
    """A role served every column of both tables, with no rule on either."""
    held: dict = dict(
        table_map={"s.trips": _TRIPS, "s.zones": _ZONES},
        all_columns={
            _TRIPS: [("id", "integer"), ("fare", "integer"), ("zone_id", "integer")],
            _ZONES: [("id", "integer"), ("name", "varchar")],
        },
        visible_columns={_TRIPS: None, _ZONES: None},
    )
    held.update(kwargs)
    return GovernanceContext(**held)


def _governed(sql: str, gov: GovernanceContext | None = None) -> exp.Expr:
    return governed_tree(sqlglot.parse_one(sql, read="postgres"), gov or _gov())


def _relations(tree: exp.Expr) -> set[str]:
    """The tables ``tree`` reads through a governed relation."""
    return {r.table.name for s in tree.find_all(exp.Subquery) if (r := read_through(s))}


# -- left as it stands ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT fare FROM s.trips",
        "SELECT t.fare FROM s.trips t WHERE t.zone_id = 3 ORDER BY t.id LIMIT 10",
        "SELECT z.name, t.fare FROM s.zones z JOIN s.trips t ON t.zone_id = z.id",
        "SELECT t.fare, count(*) AS n FROM s.trips t GROUP BY t.fare ORDER BY n DESC",
        "WITH m AS (SELECT t.fare, row_number() OVER (ORDER BY t.id) AS rn FROM s.trips t) "
        "SELECT m.fare FROM m WHERE m.rn < 3",
        "SELECT fare FROM s.trips UNION ALL SELECT id FROM s.zones",
    ],
)
def test_a_table_with_nothing_to_apply_stays_in_the_statement(sql):
    """The count that fails without the fix: no governed relation, and no node but the aliases."""
    governed = _governed(sql)
    assert not _relations(governed)
    assert not list(governed.find_all(exp.Subquery))
    aliases = 2 * sum(1 for _ in governed.find_all(exp.Table))
    asked = sqlglot.parse_one(sql, read="postgres")
    assert sum(1 for _ in governed.walk()) <= sum(1 for _ in asked.walk()) + aliases


def test_its_columns_are_named_as_the_governed_relation_named_them():
    """Quoted: an engine folding a bare name to upper case would read another column."""
    governed = _governed("SELECT T.FARE FROM s.trips t WHERE t.Zone_Id = 3")
    assert governed.sql(dialect="postgres") == (
        'SELECT T."fare" FROM s.trips AS t WHERE t."zone_id" = 3'
    )


def test_nothing_of_the_decision_is_left_on_the_statement():
    governed = _governed("SELECT t.fare FROM s.trips t")
    assert all(not t.meta for t in governed.find_all(exp.Table))


def test_the_row_cap_still_binds():
    governed = _governed("SELECT t.fare FROM s.trips t", _gov(limit_ceiling=5))
    assert governed.args["limit"].expression.name == "5"
    capped = _governed("SELECT t.fare FROM s.trips t", _gov(table_ceilings={_TRIPS: 7}))
    assert capped.args["limit"].expression.name == "7"


# -- each rule keeps the governed relation ----------------------------------------------------


def _mask() -> tuple:
    return MaskingRule(mask_type=MaskType.constant, value=None), "integer"


def _members(other: str) -> MemberReads:
    """One member reads fare on its own rows; the other, on the rows ``other`` admits, does too
    where that is every row, and is not served it elsewhere."""
    plain, hidden = (PLAIN, None, "integer"), (HIDDEN, None, "integer")
    every = other == "TRUE"
    return MemberReads(
        flags=("zone_id = 3", other),
        columns={
            "id": (plain, plain),
            "fare": (hidden, plain) if every else (plain, hidden),
            "zone_id": (plain, plain),
        },
    )


_RULES = {
    "row rule": {"rls_rules": {_TRIPS: "zone_id = 3"}},
    "mask": {"masking_rules": {(_TRIPS, "fare"): _mask()}},
    "hidden column": {"visible_columns": {_TRIPS: frozenset({"id", "zone_id"}), _ZONES: None}},
    "published under another name": {"published_name": {(_TRIPS, "fare"): "price"}},
    "column whose published spelling is another": {
        "all_columns": {
            _TRIPS: [("id", "integer"), ("zone_id", "integer"), ("fareAmt", "integer")],
            _ZONES: [("id", "integer"), ("name", "varchar")],
        }
    },
    "computed column": {"computed_columns": {_TRIPS: [("twice", exp.column("fare"))]}},
    "stored path": {"stored_paths": {_TRIPS: {"fare": ("id", ["fare"])}}},
    "converted on read": {"converted_reads": frozenset({_TRIPS})},
    "no column grants stated": {"visible_columns": {_ZONES: None}},
    "a person's mask": {"entitlement_mask": SimpleNamespace(full=False)},
    "kept mutations": {"kept": {_TRIPS: (("log", "trips"), ["id"])}},
    "a column the members read differently": {"member_reads": {_TRIPS: _members("zone_id = 4")}},
}


@pytest.mark.parametrize("rule", sorted(_RULES))
def test_each_rule_alone_keeps_the_table_governed(rule):
    assert _nothing_to_apply(_TRIPS, _gov())
    gov = _gov(**_RULES[rule])
    assert not _nothing_to_apply(_TRIPS, gov)
    tree = _governed("SELECT t.id FROM s.trips t", gov)
    assert list(tree.find_all(exp.Subquery))


def test_a_fake_keeps_the_table_governed():
    gov = _gov()
    gov.fake_columns = {_TRIPS: {"fare": object()}}
    assert not _nothing_to_apply(_TRIPS, gov)


def test_members_who_read_every_row_alike_leave_the_table_standing():
    """REQ-1620: a member reading every row plainly settles the column for every row, so the
    member projection would be the table again, as it is for that member alone."""
    gov = _gov(member_reads={_TRIPS: _members("TRUE")})
    assert _nothing_to_apply(_TRIPS, gov)
    assert not _relations(_governed("SELECT t.fare FROM s.trips t", gov))


def test_a_table_with_no_columns_stated_is_no_decision():
    assert not _nothing_to_apply(_TRIPS, _gov(all_columns={}))


def test_every_rule_field_of_the_context_is_weighed_or_named_here():
    """A field added to the context is a rule until someone says it is none: this fails on one."""
    weighed = {
        "all_columns",
        "visible_columns",
        "entitlement_mask",
        "converted_reads",
        "rls_rules",
        "fake_columns",
        "member_reads",
        "kept",
        "computed_columns",
        "stored_paths",
        "masking_rules",
        "published_name",
    }
    not_of_the_relation = {
        # applied to the statement, outside the governed relation
        "limit_ceiling",
        "table_ceilings",
        "row_limit",
        "list_limit",
        "sample_size",
        "embedding_columns",
        "embedding_dims",
        "public_tables",
        "join_keys",
        "meta_scope",
        # a statement naming one keeps every relation (_left_standing)
        "parameter_columns",
        # what a write may do, judged at admission
        "can_write",
        "write_grants",
        "write_rules",
        "write_ops",
        "write_limits",
        "write_returns_rows",
        "write_refused_forms",
        "admitted_write",
        "pk_columns",
        # names, and the key the fakes above are computed under
        "role_id",
        "table_map",
        "published",
        "fake_fingerprint",
    }
    fields = {f.name for f in dataclasses.fields(GovernanceContext)}
    assert fields == weighed | not_of_the_relation


@pytest.mark.parametrize("role_id", ["org_admin", "superuser", "", "analyst"])
def test_the_role_s_name_decides_nothing(role_id):
    ruled = _gov(role_id=role_id, rls_rules={_TRIPS: "zone_id = 3"})
    assert _relations(_governed("SELECT t.id FROM s.trips t", ruled)) == {"trips"}
    assert not _relations(_governed("SELECT t.id FROM s.trips t", _gov(role_id=role_id)))


def test_a_ruled_table_beside_a_free_one_is_still_governed():
    gov = _gov(rls_rules={_ZONES: "name <> 'x'"}, masking_rules={(_ZONES, "name"): _mask()})
    governed = _governed(
        "SELECT z.name, t.fare FROM s.zones z JOIN s.trips t ON t.zone_id = z.id", gov
    )
    assert _relations(governed) == {"zones"}
    [relation] = governed.find_all(exp.Subquery)
    assert relation.this.args["where"] is not None
    assert "NULL" in relation.sql(dialect="postgres")


def test_a_hidden_column_is_refused_as_before():
    gov = _gov(visible_columns={_TRIPS: frozenset({"id"}), _ZONES: None})
    with pytest.raises(PermissionError, match="V003"):
        _governed("SELECT t.fare FROM s.trips t", gov)


# -- a read that could reach an unregistered column keeps the governed relation ---------------


@pytest.mark.parametrize(
    "sql",
    [
        # every column, unnamed
        "SELECT * FROM s.trips",
        "SELECT t.* FROM s.trips t",
        "SELECT t FROM s.trips t",
        "SELECT row_to_json(t) FROM s.trips t",
        "SELECT (t).secret FROM s.trips t",
        "SELECT count(t.*) FROM s.trips t",
        "SELECT COLUMNS('sec.*') FROM s.trips",
        # a name nobody registered, in each clause
        "SELECT secret FROM s.trips",
        "SELECT t.secret FROM s.trips t",
        "SELECT t.ctid FROM s.trips t",
        "SELECT t.id FROM s.trips t WHERE t.secret = 1",
        "SELECT t.id FROM s.trips t ORDER BY t.secret",
        "SELECT count(*) FILTER (WHERE secret) FROM s.trips",
        'SELECT "FARE" FROM s.trips',
        # an output of that name: read as the input column, but as a whole ORDER BY key
        "SELECT fare + 1 AS secret FROM s.trips GROUP BY secret",
        "SELECT fare + 1 AS secret FROM s.trips ORDER BY secret + 1",
        "SELECT rank() OVER (ORDER BY secret) AS secret FROM s.trips",
        # a field of it, or a call on it, as DuckDB reads each
        "SELECT secret.part FROM s.trips",
        "SELECT secret.part FROM s.trips, (SELECT 1 AS x) AS secret",
        "SELECT t.secret.part FROM s.trips t",
        "SELECT secret.upper() FROM s.trips",
        # written as other than a name and an alias
        "SELECT a FROM s.trips t(a, b, c)",
        "SELECT t.fare FROM s.trips t TABLESAMPLE SYSTEM (10)",
    ],
)
def test_a_read_that_could_take_in_an_unregistered_column_is_governed(sql):
    governed = _governed(sql)
    assert "trips" in _relations(governed), governed.sql(dialect="postgres")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT z.name FROM s.zones z NATURAL JOIN s.trips t",
        "SELECT z.name FROM s.zones z JOIN s.trips t USING (secret)",
        # either query's table may supply the name
        "SELECT (SELECT secret FROM s.zones z LIMIT 1) FROM s.trips t",
        "SELECT t.id FROM s.trips t WHERE EXISTS (SELECT 1 FROM s.zones z WHERE fare = 1)",
        # an alias elsewhere in the statement, which this SELECT cannot see
        "SELECT secret.part FROM s.trips t WHERE EXISTS (SELECT 1 FROM s.zones secret)",
        "SELECT d.p FROM s.zones secret, (SELECT secret.id AS p FROM s.trips t) d",
        "WITH d AS (SELECT secret.id AS p FROM s.trips t) SELECT d.p FROM d, s.zones secret",
    ],
)
def test_a_name_no_relation_in_scope_is_known_to_have_keeps_trips_governed(sql):
    governed = _governed(sql)
    assert "trips" in _relations(governed), governed.sql(dialect="postgres")


@pytest.mark.parametrize("aggregate", ["json_agg(t.fare)", "array_agg(t.fare)"])
def test_a_table_whose_rows_the_row_cap_numbers_is_governed(aggregate):
    """The cap reads a list's source by a star beside each row's number (REQ-005), which over the
    table itself would take in every column its source holds."""
    governed = _governed(
        f"SELECT t.zone_id, {aggregate} AS fares FROM s.trips t GROUP BY t.zone_id",
        _gov(limit_ceiling=5),
    )
    assert list(governed.find_all(exp.Star))
    assert _relations(governed) == {"trips"}, governed.sql(dialect="postgres")


def test_a_table_a_nested_query_names_is_governed_and_the_nested_one_is_not():
    """The passes that lower a column find its table in the SELECT that names it."""
    governed = _governed(
        "SELECT t.fare FROM s.trips t WHERE EXISTS (SELECT 1 FROM s.zones z WHERE z.id = t.zone_id)"
    )
    assert _relations(governed) == {"trips"}


def test_a_statement_naming_a_parameter_keeps_every_relation():
    """Its binding reads the rows that feed the parameter through them (nf_extractor)."""
    gov = _gov(parameter_columns={_ZONES: [("_nf_word", "varchar")]})
    sql = "SELECT z.name FROM s.zones z WHERE z._nf_word IN (SELECT t.id FROM s.trips t)"
    assert _relations(_governed(sql, gov)) == {"trips", "zones"}


# -- what a read converts ---------------------------------------------------------------------


def _ctx(**kwargs) -> CompilationContext:
    ctx = CompilationContext()
    ctx.tables = {
        "trips": TableMeta(
            table_id=_TRIPS,
            field_name="trips",
            type_name="Trips",
            source_id="pg",
            catalog_name="pg",
            schema_name="S",
            table_name="Trips",
            domain_id="s",
        )
    }
    for name, value in kwargs.items():
        setattr(ctx, name, value)
    return ctx


@pytest.mark.parametrize(
    "kind", ["epoch_columns", "subtype_columns", "read_columns", "nested_columns"]
)
def test_a_column_the_lowered_read_converts_is_recorded_for_its_table(kind):
    assert _converted_on_read(_ctx(), []) == frozenset()
    ctx = _ctx(**{kind: {("s", "trips"): {"id": "x"}}})
    assert _converted_on_read(ctx, []) == {_TRIPS}


@pytest.mark.parametrize(
    "column",
    [
        {"column_name": "tier", "data_type": "varchar", "path": "profile.tier"},
        {"column_name": "kind", "data_type": "LowCardinality(String)"},
    ],
)
def test_a_column_at_a_path_or_dictionary_encoded_is_recorded_for_its_table(column):
    tables = [{"id": _TRIPS, "columns": [column]}, {"id": _ZONES, "columns": []}]
    assert _converted_on_read(_ctx(), tables) == {_TRIPS}
