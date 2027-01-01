# Copyright (c) 2026 Kenneth Stott
# Canary: c61279d4-b0e3-41f6-830d-78325dd90635
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A view applying a column transform (REQ-2131) in the one semantic statement: its outputs exist
only in its stored table, landed by its build. So, as a bitemporal view, it keeps its reference
through governance for every read (its own rules apply to it as the registered table it is), the
V-rules judge its definition for the reader, and at optimization it is answered from its stored
table -- whether or not its build is fresh. Its stored table put in before governance was refused
V006, a relation no reader names.

Amended 2026-11-16: the view is built once and stored, never recomputed per reader. The reader's
row rules on its inputs filter the stored rows, over the input columns the build keeps; an output
computed from a column masked for the reader is masked as that column is; a reader whose rules
narrow nothing reads the stored rows as they are; no transform is called on a read.

Amended 2026-11-16: a view calling a code command (REQ-2249) is read under the same rule; the
kept columns a read filters over are those its stored table holds as built, so a row rule changed
since the build is refused by name until the build that follows the change has published, and
that change builds the view again."""

# Requirements: REQ-2131, REQ-2249
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
import sqlglot
from sqlglot import exp

from tests.helpers import RendersTrees
from provisa.compiler.sql_gen import CompilationContext, TableMeta
from provisa.compiler.stage2 import GovernanceContext
from provisa.mv.models import MVDefinition, MVStatus
from provisa.mv.registry import MVRegistry
from tests.sql_text import semantic_statement
from tests.sql_text import unnarrowed_view_bodies

pytestmark = pytest.mark.unit

STORED = '"mat_store"."org_default_mv_cache"."mv_clean_suppliers"'
READ = f"SELECT * FROM {STORED}"
DEFINITION = "SELECT id, clean_address(raw_address) FROM fx.suppliers"
STATEMENT = "SELECT id, city FROM clean_suppliers WHERE city = 'Springfield 3'"


CLEAN_ADDRESS = {
    "name": "clean_address",
    "arguments": [{"name": "raw_address"}],
    "output_columns": [
        {"name": "street", "type": "text"},
        {"name": "city", "type": "text"},
        {"name": "country", "type": "text"},
    ],
}


class _Store(RendersTrees):
    """The engine a stored view's table is read through: it answers a probe of the stored table
    with the columns it was built with, and counts the probes."""

    dialect = "duckdb"  # the SQL dialect it reads, as every engine terminal names it

    def __init__(self, columns: list[str] | None) -> None:
        self.columns = columns
        self.probes: list[str] = []

    async def execute_engine(self, statement, *, authorization):
        sql = self.ran(statement)
        assert authorization.expected_sql == sql  # REQ-2302: pinned to the one statement
        self.probes.append(sql)
        if self.columns is None:
            raise RuntimeError("no such table")
        return SimpleNamespace(column_names=list(self.columns))


#: Each column a view below gives, as its registered table (id 2) has it.
_OUTPUTS = ["id", "street", "city", "country"]


def _state(
    status: MVStatus,
    rules: dict | None = None,
    definition: str = DEFINITION,
    stored: list[str] | None = None,
) -> SimpleNamespace:
    """The stored view, built (``stored`` its kept input columns; by default those the
    ``rules`` name, as a build under them keeps)."""
    registry = MVRegistry()
    registry.register(
        MVDefinition(
            id="view-fx.clean_suppliers",
            source_tables=[],
            target_catalog="mat_store",
            target_schema="org_default_mv_cache",
            target_table="mv_clean_suppliers",
            sql=definition,
            semantic_sql=definition,
            status=status,
            view_schema="fx",
            view_table="clean_suppliers",
        )
    )
    state = SimpleNamespace(
        mv_registry=registry,
        source_catalogs={},  # the default org: its views lowered under __derived__
        stored_view_reads={"fx.clean_suppliers"},
        view_context=CompilationContext(),  # each definition is read by the names it is written in
        view_sql_map={"fx.clean_suppliers": READ},
        column_transforms={"clean_address": CLEAN_ADDRESS},
        role_build_inputs={
            "withdrawn_tables": [],  # no table is out of service
            # Every role's row rules, as stored: what the build keeps the inputs of.
            "rls_rules": [
                {"role_id": "east_reader", "table_id": table_id, "filter_expr": rule}
                for table_id, rule in (rules or {}).items()
            ],
            "tables": [
                {"id": 1, "source_id": "fx", "domain_id": "fx"},
                {"id": 2, "source_id": "fx", "domain_id": "fx"},
                {"id": 4, "source_id": "fx", "domain_id": "fx"},
            ],
        },
        tracked_functions={"rank_suppliers": RANK_SUPPLIERS},
        relationships=[],
        entity_held_inputs=[],
        entity_held_whole=frozenset(),
    )
    if stored is None:
        from provisa.mv.transform_view_rules import kept_inputs, roles_rules, rule_input

        kept = kept_inputs(definition, _gov().table_map, roles_rules(state))
        stored = [rule_input(alias, column) for alias, _, column in kept]
    state.federation_engine = _Store([*_OUTPUTS, *stored])
    return state


#: A code command (REQ-2249) a view may call: it ranks the suppliers it is given.
RANK_SUPPLIERS = {
    "name": "rank_suppliers",
    "impl_kind": "code_command",
    "kind": "query",
    "arguments": [{"name": "suppliers", "arg_kind": "table_ref"}],
    "output_columns": [
        {"name": "supplier_id", "type": "integer"},
        {"name": "score", "type": "double"},
    ],
}


def _gov() -> GovernanceContext:
    gov = GovernanceContext()
    gov.table_map = {
        "fx.suppliers": 1,
        "suppliers": 1,
        "fx.clean_suppliers": 2,
        "clean_suppliers": 2,
    }
    return gov


def _model() -> CompilationContext:
    """The model those names are of."""
    ctx = CompilationContext()
    ctx.tables = {
        name: TableMeta(
            table_id=table_id,
            field_name=name,
            type_name=name.title(),
            source_id="fx",
            catalog_name="fx",
            schema_name="fx",
            table_name=name,
            domain_id="fx",
        )
        for table_id, name in ((1, "suppliers"), (2, "clean_suppliers"))
    }
    return ctx


def _relations(sql: str) -> set[str]:
    return {
        ".".join(p for p in (t.catalog, t.db, t.name) if p)
        for t in sqlglot.parse_one(sql, read="postgres").find_all(exp.Table)
    }


@pytest.mark.parametrize("status", [MVStatus.FRESH, MVStatus.STALE])
def test_a_transform_view_keeps_its_reference_through_governance(status):
    governed, validated = semantic_statement(
        STATEMENT, {"fx.clean_suppliers": READ}, _state(status), _gov()
    )
    # Governance judges the view as the registered table it is, its own rules on top.
    assert governed == STATEMENT
    # The V-rules judge what the view reads -- its definition -- never its stored table.
    assert _relations(validated) == {"fx.suppliers"}


@pytest.mark.parametrize("status", [MVStatus.FRESH, MVStatus.STALE])
def test_a_transform_view_is_answered_from_its_stored_table(status):
    bodies = unnarrowed_view_bodies(STATEMENT, {"fx.clean_suppliers": READ}, _state(status))
    assert bodies == {"fx.clean_suppliers": READ}


# --- REQ-2131 (amended 2026-11-16): the stored rows read under the reader's rules ----------------

HELD = '"clean_suppliers"."__rule_input_suppliers__region"'


def _east():
    from provisa.compiler.rls import read_rule

    return read_rule("region = 'east'")


def _answered(statement: str, state: SimpleNamespace, gov: GovernanceContext) -> str:
    """The statement as it runs for the reader: governed, read under the reader's rules on the
    transform view, then each view it still references put in at optimization."""
    from tests.sql_text import expand_view_refs
    from tests.sql_text import read_stored_views

    governed, _ = semantic_statement(statement, {"fx.clean_suppliers": READ}, state, gov)
    governed = asyncio.run(read_stored_views(governed, state, gov))
    bodies = unnarrowed_view_bodies(governed, {"fx.clean_suppliers": READ}, state)
    return expand_view_refs(governed, bodies)


def _reader(*, row_rule: bool = False, masked: tuple[str, ...] = ()) -> GovernanceContext:
    from provisa.security.masking import MaskingRule, MaskType

    gov = _gov()
    gov.all_columns = {
        1: [("id", "integer"), ("raw_address", "varchar"), ("region", "varchar")],
        2: [("id", "integer"), ("street", "text"), ("city", "text"), ("country", "text")],
    }
    if row_rule:
        gov.rls_rules = {1: _east()}
    for column in masked:
        gov.masking_rules[(1, column)] = (MaskingRule(MaskType.constant, value="***"), "varchar")
    return gov


def _items(sql: str) -> dict[str, str]:
    """The reader's read of the stored rows: its projection, by output name."""

    def reads_stored(select: exp.Select) -> bool:
        inner = select.args["from_"].this
        return (
            isinstance(inner, exp.Subquery)
            and isinstance(inner.this, exp.Select)
            and inner.this.args["from_"].this.name == "mv_clean_suppliers"
        )

    tree = sqlglot.parse_one(sql, read="postgres")
    (read,) = [s for s in tree.find_all(exp.Select) if s.args.get("from_") and reads_stored(s)]
    return {e.alias_or_name: e.this.sql(dialect="postgres") for e in read.expressions}


@pytest.mark.parametrize("status", [MVStatus.FRESH, MVStatus.STALE])
def test_a_row_rule_on_an_input_that_is_no_output_column_filters_the_stored_rows(status):
    """region is no column of the view; the reader's rule on it filters the stored rows over the
    input value the build kept."""
    answered = _answered(STATEMENT, _state(status, {1: _east()}), _reader(row_rule=True))
    assert _relations(answered) == {"mat_store.org_default_mv_cache.mv_clean_suppliers"}
    assert f"WHERE {HELD} = 'east'" in answered
    assert "clean_address" not in answered  # no transform is called on a read


@pytest.mark.parametrize("status", [MVStatus.FRESH, MVStatus.STALE])
def test_a_masked_input_masks_the_outputs_derived_from_it_and_no_other(status):
    answered = _answered(STATEMENT, _state(status), _reader(masked=("raw_address",)))
    items = _items(answered)
    assert {items[c] for c in ("street", "city", "country")} == {"'***'"}
    assert items["id"] == '"clean_suppliers"."id"'
    assert "__rule_input" not in answered  # no row rule: nothing filters the stored rows
    assert "clean_address" not in answered


@pytest.mark.parametrize("status", [MVStatus.FRESH, MVStatus.STALE])
def test_a_mask_on_a_plain_input_masks_its_own_output_only(status):
    items = _items(_answered(STATEMENT, _state(status), _reader(masked=("id",))))
    assert items["id"] == "CAST(NULL AS INT)"  # typed NULL (REQ-2131)
    assert {items[c] for c in ("street", "city", "country")} == {
        f'"clean_suppliers"."{c}"' for c in ("street", "city", "country")
    }


@pytest.mark.parametrize("status", [MVStatus.FRESH, MVStatus.STALE])
def test_a_reader_whose_rules_narrow_nothing_reads_the_stored_rows_as_they_are(status):
    """Another role's rule makes the build keep region; this reader has none, so it reads the
    stored rows as they are."""
    answered = _answered(STATEMENT, _state(status, {1: _east()}), _reader())
    # Each output as stored, unfiltered; the view's own columns only, never the kept region.
    assert _items(answered) == {c: f'"clean_suppliers"."{c}"' for c in _OUTPUTS}
    assert "__rule_input" not in answered
    assert answered.endswith("WHERE city = 'Springfield 3'")


def test_rows_and_masks_hold_together():
    answered = _answered(
        STATEMENT,
        _state(MVStatus.FRESH, {1: _east()}),
        _reader(row_rule=True, masked=("raw_address",)),
    )
    assert f"WHERE {HELD} = 'east'" in answered
    assert _items(answered)["city"] == "'***'"


def test_the_build_keeps_the_inputs_every_roles_row_rules_read():
    from provisa.compiler.rls import read_rule
    from provisa.mv.transform_view_rules import kept_inputs, roles_rules, with_rule_inputs

    state = _state(MVStatus.FRESH, {1: _east()})
    state.role_build_inputs["rls_rules"].append(
        {
            "role_id": "west_reader",
            "table_id": 1,
            "filter_expr": read_rule(
                "id > current_setting('provisa.min_id') AND region IN (SELECT r FROM allowed)"
            ),
        }
    )
    kept = kept_inputs(DEFINITION, _gov().table_map, roles_rules(state))
    # A column of a subquery in a rule is the subquery's, not the input's.
    assert kept == [("suppliers", 1, "id"), ("suppliers", 1, "region")]
    built = with_rule_inputs(DEFINITION, kept, lambda _table_id, column: column)
    assert built == (
        'SELECT id, clean_address(raw_address), "suppliers"."id" AS "__rule_input_suppliers__id", '
        '"suppliers"."region" AS "__rule_input_suppliers__region" FROM fx.suppliers'
    )


def test_the_build_keeps_the_inputs_a_domain_rule_on_an_input_reads():
    """A meta-role's rule on a table folds in a member's domain rule (security.meta_role), so
    the build keeps the columns a domain rule on an input's domain reads."""
    from provisa.compiler.rls import read_rule
    from provisa.mv.transform_view_rules import kept_inputs, roles_rules

    state = _state(MVStatus.FRESH)
    state.role_build_inputs["rls_rules"].append(
        {"role_id": "fx_member", "domain_id": "fx", "filter_expr": read_rule("raw_address <> ''")}
    )
    kept = kept_inputs(DEFINITION, _gov().table_map, roles_rules(state))
    assert kept == [("suppliers", 1, "raw_address")]


def test_a_session_variable_in_the_readers_rule_is_cast_to_the_kept_columns_type():
    from provisa.compiler.rls import read_rule

    rule = read_rule("id = current_setting('provisa.supplier_id')")
    gov = _reader()
    gov.rls_rules = {1: rule}
    answered = _answered(STATEMENT, _state(MVStatus.FRESH, {1: rule}), gov)
    assert (
        'WHERE "clean_suppliers"."__rule_input_suppliers__id" = '
        "CAST(CURRENT_SETTING('provisa.supplier_id') AS INT)"
    ) in answered


def test_a_build_folding_its_inputs_together_keeps_none_and_a_row_rule_reader_is_refused():
    """Grouped rows carry no input row's values, so a reader's row rule cannot filter them: it is
    refused naming the view, never served the stored rows."""
    grouped = "SELECT clean_address(raw_address) FROM fx.suppliers GROUP BY raw_address"
    from provisa.mv.transform_view_rules import kept_inputs, roles_rules

    state = _state(MVStatus.FRESH, {1: _east()}, definition=grouped)
    assert kept_inputs(grouped, _gov().table_map, roles_rules(state)) == []
    with pytest.raises(PermissionError, match="fx.suppliers"):
        _answered(STATEMENT, state, _reader(row_rule=True))


def _held(definition: str) -> str:
    """The view of ``definition`` over a table whose rows are held to their sources, as an entity's
    hub is (REQ-2281, amended 2026-12-14), read by a role shown one of them."""
    from provisa.compiler.rls import read_rule

    rule = read_rule("(region IS NULL) OR (region IN ('crm.name'))")
    gov = _reader()
    gov.rls_rules = {1: rule}
    return _answered(STATEMENT, _state(MVStatus.FRESH, {1: rule}, definition=definition), gov)


def test_a_view_over_rows_held_to_their_sources_shows_a_reader_those_it_is_shown():
    assert '"clean_suppliers"."__rule_input_suppliers__region" IN (\'crm.name\')' in _held(
        DEFINITION
    )


def test_a_grouped_view_over_rows_held_to_their_sources_is_refused():
    with pytest.raises(PermissionError, match="fx.suppliers"):
        _held("SELECT clean_address(raw_address) FROM fx.suppliers GROUP BY raw_address")


def test_a_row_rule_on_a_table_read_inside_a_derived_table_is_refused():
    nested = "SELECT s.id, clean_address(s.raw_address) FROM (SELECT * FROM fx.suppliers) AS s"
    state = _state(MVStatus.FRESH, {1: _east()}, definition=nested)
    with pytest.raises(PermissionError, match="cannot filter view 'clean_suppliers'"):
        _answered(STATEMENT, state, _reader(row_rule=True))


def test_a_derived_table_over_a_masked_input_is_refused_and_its_plain_twin_masked():
    """REQ-2131 (amended 2026-12-24): a reader a mask narrows reads a plain definition only."""
    nested = "SELECT s.id, clean_address(s.raw) FROM (SELECT id, raw_address AS raw FROM fx.suppliers) AS s"
    state = _state(MVStatus.FRESH, definition=nested)
    with pytest.raises(PermissionError, match="V003.*'fx.suppliers'.*'clean_suppliers'.*nested"):
        _answered(STATEMENT, state, _reader(masked=("raw_address",)))
    assert _items(_answered(STATEMENT, state, _reader())) == {
        c: f'"clean_suppliers"."{c}"' for c in _OUTPUTS
    }
    plain = "SELECT s.id, clean_address(s.raw_address) FROM fx.suppliers AS s"
    state = _state(MVStatus.FRESH, definition=plain)
    items = _items(_answered(STATEMENT, state, _reader(masked=("raw_address",))))
    assert items["city"] == "'***'" and items["id"] == '"clean_suppliers"."id"'


def test_a_rebuild_reads_the_view_with_its_kept_inputs():
    """The build's statement is the definition with the kept inputs: governed_build hands the one
    pipeline that, as the region's administrator."""
    from provisa.mv.governed_build import _with_kept_inputs

    state = _state(MVStatus.FRESH, {1: _east()})
    mv = state.mv_registry.get("view-fx.clean_suppliers")
    state.view_context = _model()
    built = _with_kept_inputs(state, mv, DEFINITION)
    assert built.endswith(
        '"suppliers"."region" AS "__rule_input_suppliers__region" FROM fx.suppliers'
    )


# --- REQ-2249: a view calling a code command is read under the same rule ---------------------------

RANKED = (
    "SELECT s.id, r.score FROM rank_suppliers('fx.suppliers') AS r "
    "JOIN fx.suppliers AS s ON s.id = r.supplier_id"
)
RANKED_STATEMENT = "SELECT id, score FROM clean_suppliers"


def _ranked_reader(*, row_rule: bool = False, masked: tuple[str, ...] = ()) -> GovernanceContext:
    gov = _reader(row_rule=row_rule, masked=masked)
    gov.all_columns[2] = [("id", "integer"), ("score", "double")]
    return gov


def test_a_code_command_view_read_by_a_restricted_role_gets_only_its_rows_masked():
    """The reader's row rule on the input the view joins filters the stored rows over the kept
    column; the command's output is computed from every column of the table it is given, so a
    mask on any of them masks it. id is joined equal to the command's supplier_id, so it holds
    that output's value and is masked with it."""
    state = _state(MVStatus.FRESH, {1: _east()}, definition=RANKED)
    state.relationships = [SUPPLIER_TO_VIEW]
    answered = _answered(
        RANKED_STATEMENT, state, _ranked_reader(row_rule=True, masked=("raw_address",))
    )
    assert f"{HELD.replace('suppliers__', 's__')} = 'east'" in answered
    assert (
        'EXISTS(SELECT 1 FROM fx.suppliers AS __rule_1 WHERE "__rule_1"."id" = '
        '"clean_suppliers"."id" AND "__rule_1"."region" = \'east\')'
    ) in answered
    items = _items(answered)
    # a double output keeps its type: NULL, never '***'
    assert items["score"] == "CAST(NULL AS DOUBLE PRECISION)"
    assert items["id"] == "CAST(NULL AS INT)"
    assert "rank_suppliers" not in answered  # no command is called on a read


def test_a_row_rule_on_a_table_a_code_command_is_given_beside_its_direct_read_is_refused():
    """The reader's row rule filters the joined input's rows, not the table the command is given:
    its output is computed over every supplier, those the rule removes too. With no relationship
    from the view to filter the command's rows through, the read is refused (REQ-2131, amended
    2026-11-16: a row rule on an input with no relationship from the view is refused by name)."""
    state = _state(MVStatus.FRESH, {1: _east()}, definition=RANKED)
    with pytest.raises(PermissionError, match="V003.*fx.suppliers"):
        _answered(RANKED_STATEMENT, state, _ranked_reader(row_rule=True))


def test_the_build_of_a_code_command_view_keeps_its_joined_inputs_rule_columns():
    from provisa.mv.governed_build import _with_kept_inputs

    state = _state(MVStatus.FRESH, {1: _east()}, definition=RANKED)
    mv = state.mv_registry.get("view-fx.clean_suppliers")
    state.view_context = _model()
    built = _with_kept_inputs(state, mv, RANKED)
    assert '"s"."region" AS "__rule_input_s__region"' in built


def test_a_row_rule_on_a_table_only_a_code_command_is_given_is_refused():
    """The command's rows carry no row of the table it is given: a reader's row rule on it
    cannot filter them, so the read is refused naming the table, never served unfiltered."""
    called_only = "SELECT r.supplier_id AS id, r.score FROM rank_suppliers('fx.suppliers') AS r"
    state = _state(MVStatus.FRESH, {1: _east()}, definition=called_only)
    with pytest.raises(PermissionError, match="fx.suppliers"):
        _answered(RANKED_STATEMENT, state, _ranked_reader(row_rule=True))


def test_a_mask_on_a_table_a_code_command_is_given_masks_its_outputs():
    called_only = "SELECT r.supplier_id AS id, r.score FROM rank_suppliers('fx.suppliers') AS r"
    state = _state(MVStatus.FRESH, definition=called_only)
    items = _items(_answered(RANKED_STATEMENT, state, _ranked_reader(masked=("region",))))
    assert items == {"id": "CAST(NULL AS INT)", "score": "CAST(NULL AS DOUBLE PRECISION)"}


# --- REQ-2131 (amended 2026-11-16): a rule change builds the view again --------------------------

RAW_RULE = "raw_address LIKE '%springfield 3,%'"


def _changed(state: SimpleNamespace) -> GovernanceContext:
    """east_reader's rule changed to one on raw_address, a column the stored rows do not keep."""
    from provisa.compiler.rls import read_rule

    state.role_build_inputs = {
        **state.role_build_inputs,
        "rls_rules": [
            {"role_id": "east_reader", "table_id": 1, "filter_expr": read_rule(RAW_RULE)}
        ],
    }
    gov = _reader()
    gov.rls_rules = {1: read_rule(RAW_RULE)}
    return gov


def test_a_rule_on_a_column_the_stored_rows_do_not_keep_is_refused_until_the_rebuild():
    from provisa.mv.transform_view_rules import ViewAwaitsRuleRebuild

    state = _state(MVStatus.FRESH, {1: _east()})  # built keeping region
    gov = _changed(state)
    with pytest.raises(ViewAwaitsRuleRebuild) as refused:
        _answered(STATEMENT, state, gov)
    assert refused.value.code == "data.view_awaits_rule_rebuild"
    assert refused.value.params == {"view": "clean_suppliers"}

    # The build that follows the change publishes, keeping raw_address.
    state.federation_engine.columns = [*_OUTPUTS, "__rule_input_suppliers__raw_address"]
    state.mv_registry.mark_refreshed(
        "view-fx.clean_suppliers",
        70,
        built=state.mv_registry.get("view-fx.clean_suppliers").definition,
    )
    answered = _answered(STATEMENT, state, gov)
    assert (
        'WHERE "clean_suppliers"."__rule_input_suppliers__raw_address" LIKE \'%springfield 3,%\''
        in answered
    )


def test_a_reader_the_change_does_not_touch_keeps_reading_and_nothing_is_probed():
    state = _state(MVStatus.FRESH, {1: _east()})
    _changed(state)
    answered = _answered(STATEMENT, state, _reader())
    # It reads the stored rows unfiltered, the view's own columns only.
    assert _items(answered) == {c: f'"clean_suppliers"."{c}"' for c in _OUTPUTS}
    assert "__rule_input" not in answered
    assert state.federation_engine.probes == []


def test_a_reader_whose_rule_the_stored_rows_keep_keeps_reading_after_another_rule_changed():
    from provisa.compiler.rls import read_rule

    state = _state(MVStatus.FRESH, {1: _east()})  # built keeping region
    state.role_build_inputs = {
        **state.role_build_inputs,
        "rls_rules": [
            *state.role_build_inputs["rls_rules"],
            {"role_id": "west_reader", "table_id": 1, "filter_expr": read_rule(RAW_RULE)},
        ],
    }
    answered = _answered(STATEMENT, state, _reader(row_rule=True))
    assert f"WHERE {HELD} = 'east'" in answered


def test_a_view_not_built_yet_refuses_a_row_rule_reader_by_name():
    from provisa.mv.transform_view_rules import ViewAwaitsRuleRebuild

    state = _state(MVStatus.STALE, {1: _east()})
    state.federation_engine.columns = None
    with pytest.raises(ViewAwaitsRuleRebuild):
        _answered(STATEMENT, state, _reader(row_rule=True))


def test_a_rule_change_builds_each_stored_view_whose_kept_inputs_it_changed(monkeypatch):
    from provisa.mv import transform_view_rules

    state = _state(MVStatus.FRESH, {1: _east()})
    state.model_db = state.tenant_db = None
    state.view_context = _model()
    started: list[str] = []

    def spawn(coro, *, name):
        coro.close()
        started.append(name)

    monkeypatch.setattr("provisa.core.connection_loop.spawn_background", spawn)
    # Built under the rules in force: nothing to build again.
    assert asyncio.run(transform_view_rules.rebuild_for_rules(state)) == []
    _changed(state)
    assert asyncio.run(transform_view_rules.rebuild_for_rules(state)) == ["view-fx.clean_suppliers"]
    assert started == ["rule-change build of view-fx.clean_suppliers"]
    # Published: the stored table keeps what the rules now name.
    state.federation_engine.columns = [*_OUTPUTS, "__rule_input_suppliers__raw_address"]
    state.mv_registry.mark_refreshed(
        "view-fx.clean_suppliers",
        70,
        built=state.mv_registry.get("view-fx.clean_suppliers").definition,
    )
    assert asyncio.run(transform_view_rules.rebuild_for_rules(state)) == []


def test_a_hubs_values_view_is_not_built_again_for_the_names_its_hub_withholds(monkeypatch):
    """REQ-2281, REQ-2282: an entity's values view reads its hub, and a hub's rows are served
    without the names of a source the reader does not read. No reader's rule on the hub is carried
    to the values view, which is read under its own, and its build writes its declared columns
    alone. Judged as a stored view that keeps rule columns, it was built again after every model
    build: a demo template's was refreshing as an open read its record, and the visitor was
    answered 500 (opioids: entity_values__county, Docker Image run 51394797013)."""
    from provisa.entities.governance import NAMED_BY, HeldInput
    from provisa.mv import transform_view_rules

    state = _state(MVStatus.FRESH, definition="SELECT id FROM fx.suppliers", stored=[])
    state.model_db = state.tenant_db = None
    state.view_context = _model()
    state.entity_held_inputs = [HeldInput(1, NAMED_BY, "display_source IS NULL", ())]
    started: list[str] = []

    def spawn(coro, *, name):
        coro.close()
        started.append(name)

    monkeypatch.setattr("provisa.core.connection_loop.spawn_background", spawn)
    # A stored view no domain owns, over the same hub, keeps the names' source: built again.
    assert asyncio.run(transform_view_rules.rebuild_for_rules(state)) == ["view-fx.clean_suppliers"]
    started.clear()
    state.owned_view_reads = {"fx.clean_suppliers"}
    assert asyncio.run(transform_view_rules.rebuild_for_rules(state)) == []
    assert started == []


# --- REQ-2131 (amended b0823d303a): a bridge is filtered through its relationship to each input ---

CALLED_ONLY = "SELECT r.supplier_id AS id, r.score FROM rank_suppliers('fx.suppliers') AS r"

#: suppliers.id to the view's id: the relationship a code resolver's set registers.
SUPPLIER_TO_VIEW = {
    "source_table_id": 1,
    "target_table_id": 2,
    "source_column": "id",
    "target_column": "id",
    "via_table_id": None,
    "target_function_name": None,
}


def test_a_code_command_views_rows_are_filtered_through_its_relationship_to_the_input():
    """The rows the command's call returns carry no supplier's values, but the view's id is
    suppliers.id by a registered relationship: the reader's rule on suppliers holds through it."""
    state = _state(MVStatus.FRESH, {1: _east()}, definition=CALLED_ONLY)
    state.relationships = [SUPPLIER_TO_VIEW]
    answered = _answered(RANKED_STATEMENT, state, _ranked_reader(row_rule=True))
    assert (
        'WHERE EXISTS(SELECT 1 FROM fx.suppliers AS __rule_1 WHERE "__rule_1"."id" = '
        '"clean_suppliers"."id" AND "__rule_1"."region" = \'east\')'
    ) in answered
    assert "rank_suppliers" not in answered
    assert state.federation_engine.probes == []  # no kept column is read


def test_a_table_read_again_beside_the_command_it_is_given_to_is_refused():
    """The relationship filters the rows the command's call returns, not a second read of the
    table it is given: that read's rows are every supplier's, and the view is refused."""
    definition = (
        "SELECT r.supplier_id AS id, r.score FROM rank_suppliers('fx.suppliers') AS r "
        "JOIN (SELECT * FROM fx.suppliers) AS p ON p.id <> r.supplier_id"
    )
    state = _state(MVStatus.FRESH, {1: _east()}, definition=definition)
    state.relationships = [SUPPLIER_TO_VIEW]
    with pytest.raises(PermissionError, match="V003.*fx.suppliers"):
        _answered(RANKED_STATEMENT, state, _ranked_reader(row_rule=True))


def test_a_table_given_to_two_calls_of_a_command_is_refused():
    """The relationship ties the rows of one call to the view's key: the other call's rows are
    every supplier's, and the view is refused."""
    definition = (
        "SELECT r.supplier_id AS id, q.score FROM rank_suppliers('fx.suppliers') AS r "
        "JOIN rank_suppliers('fx.suppliers') AS q ON q.supplier_id <> r.supplier_id"
    )
    state = _state(MVStatus.FRESH, {1: _east()}, definition=definition)
    state.relationships = [SUPPLIER_TO_VIEW]
    with pytest.raises(PermissionError, match="V003.*fx.suppliers"):
        _answered(RANKED_STATEMENT, state, _ranked_reader(row_rule=True))


def test_a_key_output_is_masked_only_by_a_mask_on_its_key_column():
    """id is the view's key to suppliers.id, and the command's own name for it: a mask on another
    suppliers column masks score, which the command computed from the whole table, and leaves id
    in clear. Stored under another name than the command's, it is masked as score is."""
    state = _state(MVStatus.FRESH, definition=CALLED_ONLY)
    state.relationships = [SUPPLIER_TO_VIEW]
    items = _items(_answered(RANKED_STATEMENT, state, _ranked_reader(masked=("region",))))
    assert items == {"id": "CAST(NULL AS INT)", "score": "CAST(NULL AS DOUBLE PRECISION)"}
    named = "SELECT r.id, r.score FROM rank_suppliers('fx.suppliers') AS r"
    state = _state(MVStatus.FRESH, definition=named)
    state.relationships = [SUPPLIER_TO_VIEW]
    outputs = [{"name": "id", "type": "integer"}, {"name": "score", "type": "double"}]
    state.tracked_functions = {"rank_suppliers": {**RANK_SUPPLIERS, "output_columns": outputs}}
    items = _items(_answered(RANKED_STATEMENT, state, _ranked_reader(masked=("region",))))
    assert items == {"id": '"clean_suppliers"."id"', "score": "CAST(NULL AS DOUBLE PRECISION)"}
    items = _items(_answered(RANKED_STATEMENT, state, _ranked_reader(masked=("id",))))
    assert items == {"id": "CAST(NULL AS INT)", "score": "CAST(NULL AS DOUBLE PRECISION)"}


def test_a_key_output_is_masked_as_what_is_read_beside_the_command():
    """An output computed from the key and what the definition reads beside it is no key: a mask
    on that holds, and one on any column the command was given."""
    definition = (
        "SELECT coalesce(r.supplier_id, length(s.region)) AS id, r.score "
        "FROM rank_suppliers('fx.suppliers') AS r JOIN fx.suppliers AS s ON s.id = r.supplier_id"
    )
    state = _state(MVStatus.FRESH, definition=definition)
    state.relationships = [SUPPLIER_TO_VIEW]
    for column in ("region", "raw_address"):
        items = _items(_answered(RANKED_STATEMENT, state, _ranked_reader(masked=(column,))))
        assert items["id"] == "CAST(NULL AS INT)"


#: suppliers to suppliers through the view, keyed on the view's id at each end: a code resolver
#: set's one relationship (REQ-2249, its two plain relationships not saved, REQ-1586).
SUPPLIERS_THROUGH_VIEW = {
    **SUPPLIER_TO_VIEW,
    "target_table_id": 1,
    "via_table_id": 2,
    "via_source_column": "id",
    "via_target_column": "id",
}


def test_a_code_command_views_rows_are_filtered_through_a_junction_through_it():
    """A junction through the view joins each of its ends to the view on that end's key and the
    junction's column for it: the reader's rule on suppliers holds through it."""
    state = _state(MVStatus.FRESH, {1: _east()}, definition=CALLED_ONLY)
    state.relationships = [SUPPLIERS_THROUGH_VIEW]
    answered = _answered(RANKED_STATEMENT, state, _ranked_reader(row_rule=True))
    assert (
        'WHERE EXISTS(SELECT 1 FROM fx.suppliers AS __rule_1 WHERE "__rule_1"."id" = '
        '"clean_suppliers"."id" AND "__rule_1"."region" = \'east\')'
    ) in answered


def test_a_junction_through_another_table_is_no_relationship_to_filter_by():
    state = _state(MVStatus.FRESH, {1: _east()}, definition=CALLED_ONLY)
    state.relationships = [{**SUPPLIERS_THROUGH_VIEW, "via_table_id": 99}]
    with pytest.raises(PermissionError, match="fx.suppliers"):
        _answered(RANKED_STATEMENT, state, _ranked_reader(row_rule=True))


def test_a_junction_through_the_view_on_a_composite_key_is_no_relationship_to_filter_by():
    state = _state(MVStatus.FRESH, {1: _east()}, definition=CALLED_ONLY)
    composite = {"source_column": "id,region", "via_source_column": "id,score"}
    state.relationships = [{**SUPPLIERS_THROUGH_VIEW, **composite, "target_table_id": 3}]
    with pytest.raises(PermissionError, match="fx.suppliers"):
        _answered(RANKED_STATEMENT, state, _ranked_reader(row_rule=True))


# --- a build lands its transformed rows in a table of its own shape -------------------------------


def test_a_build_of_another_shape_lands_beside_the_last_never_into_it(monkeypatch):
    """The landing creates a table only where none is, and the last build's stays until its drop:
    a rule that keeps another input changes the build's columns, so its rows go to a table of
    their own (a fixed name failed the rebuild: the old table lacked the new kept column)."""
    import contextlib

    from provisa.api_source import engine_cache
    from provisa.mv import governed_build

    landed: list[tuple[str, list]] = []

    class _Engine:
        dialect = "duckdb"

        @contextlib.contextmanager
        def isolated_sync(self):
            yield None

        async def land_source_table(self, *, schema, table, columns, rows):
            del schema, rows
            landed.append((table, columns))

    async def _execute(_plan):
        return SimpleNamespace(column_names=["id"], rows=[(1,)])

    shapes = iter([[("id", "integer")], [("id", "integer"), ("__rule_input_s__id", "integer")]])

    async def _typed(_mv, _plan, _dialect):
        return next(shapes)

    monkeypatch.setattr("provisa.pgwire._pipeline._execute_plan", _execute)
    monkeypatch.setattr(governed_build, "_typed_columns", _typed)
    monkeypatch.setattr(engine_cache, "resolved_cache_catalog", lambda _e: "mat_store")
    monkeypatch.setattr(engine_cache, "org_cache_schema", lambda _s: "org_default_api_cache")
    monkeypatch.setattr(engine_cache, "ensure_cache_schema", lambda _c, _l: None)
    monkeypatch.setattr(engine_cache, "schedule_drop", lambda *_a: None)
    mv = _state(MVStatus.FRESH).mv_registry.get("view-fx.clean_suppliers")
    for _ in range(2):
        asyncio.run(governed_build._transformed_rows_sql(SimpleNamespace(), mv, None, _Engine()))
    (first, _), (second, _) = landed
    assert first.startswith("mv_columns_") and first != second


# --- REQ-2131 (amended 2026-11-16): one stored build, each reader under its own rules -------------
#
# The build is landed once, governed as the organisation's administrator (mv/governed_build.py),
# so its stored rows hold every supplier, every address in clear and the input column each role's
# row rule reads. These run each reader's statement against those stored rows in DuckDB: what a
# reader gets is its own rules' answer, never the build's.

_SUPPLIERS = [
    (1, "1 Main St", "Springfield", "US", "east"),
    (2, "2 Elm St", "Shelbyville", "US", "west"),
    (3, "3 Oak St", "Ogdenville", "US", "east"),
]


def _run(statement: str, state: SimpleNamespace, gov: GovernanceContext) -> list[tuple]:
    """The reader's statement, as it runs for them, over the build's stored rows."""
    import duckdb

    answered = _answered(statement, state, gov)
    con = duckdb.connect()
    try:
        con.execute("ATTACH ':memory:' AS mat_store")
        con.execute("CREATE SCHEMA mat_store.org_default_mv_cache")
        con.execute(
            "CREATE TABLE mat_store.org_default_mv_cache.mv_clean_suppliers (id INTEGER, "
            "street VARCHAR, city VARCHAR, country VARCHAR, "
            "__rule_input_suppliers__region VARCHAR)"
        )
        con.executemany(
            "INSERT INTO mat_store.org_default_mv_cache.mv_clean_suppliers VALUES (?, ?, ?, ?, ?)",
            _SUPPLIERS,
        )
        cursor = con.execute(answered)
        names = [d[0] for d in cursor.description]
        assert names == ["id", "street", "city", "country"]  # the kept input is no reader's
        return sorted(cursor.fetchall())
    finally:
        con.close()


_EVERY = "SELECT * FROM clean_suppliers"


def test_two_readers_of_one_stored_build_each_get_their_own_rules_answer():
    state = _state(MVStatus.FRESH, {1: _east()})
    every = [row[:4] for row in _SUPPLIERS]
    # The administrator reads the stored rows as they are.
    assert _run(_EVERY, state, _reader()) == every
    # east_reader's row rule on region, no column of the view, keeps only the east suppliers.
    assert _run(_EVERY, state, _reader(row_rule=True)) == [every[0], every[2]]
    # masked_reader sees raw_address masked: every output computed from it is masked, id is not.
    assert _run(_EVERY, state, _reader(masked=("raw_address",))) == [
        (i, "***", "***", "***") for i, *_ in every
    ]
    # Both rules on one reader: filtered and masked.
    assert _run(_EVERY, state, _reader(row_rule=True, masked=("raw_address",))) == [
        (1, "***", "***", "***"),
        (3, "***", "***", "***"),
    ]


def test_a_reader_naming_the_kept_input_column_is_refused():
    """The column a row rule reads is kept beside the outputs for Provisa's own filter; it is no
    column of the view, so no reader -- unrestricted or not -- may name it."""
    state = _state(MVStatus.FRESH, {1: _east()})
    for gov in (_reader(), _reader(row_rule=True)):
        with pytest.raises(Exception, match="__rule_input_suppliers__region"):
            _answered(
                'SELECT id, "__rule_input_suppliers__region" FROM clean_suppliers', state, gov
            )


# --- a stored view over another view: that view's own rules hold on its rows ---------------------

_OVER = "fx.local_suppliers"


def _over_a_view(definition: str) -> tuple[SimpleNamespace, GovernanceContext, dict[str, str]]:
    """The stored view reading the view ``local_suppliers`` (table 3), itself over suppliers."""
    state = _state(MVStatus.FRESH, definition=definition)
    state.view_sql_map = {
        "fx.clean_suppliers": READ,
        _OVER: "SELECT id, raw_address, region FROM fx.suppliers",
    }
    state.role_build_inputs["tables"].append({"id": 3, "source_id": "fx", "domain_id": "fx"})
    gov = _reader()
    gov.table_map.update({_OVER: 3, "local_suppliers": 3})
    gov.all_columns[3] = [("id", "integer"), ("raw_address", "varchar"), ("region", "varchar")]
    return state, gov, state.view_sql_map


def _read_over(state: SimpleNamespace, gov: GovernanceContext, views: dict[str, str]) -> str:
    from tests.sql_text import expand_view_refs
    from tests.sql_text import read_stored_views

    governed, _ = semantic_statement("SELECT id, city FROM clean_suppliers", views, state, gov)
    governed = asyncio.run(read_stored_views(governed, state, gov))
    return expand_view_refs(governed, unnarrowed_view_bodies(governed, views, state))


_FOLDED = (
    "SELECT s.id, clean_address(s.raw_address) FROM "
    "(SELECT id, raw_address FROM fx.local_suppliers) AS s"
)


def test_a_row_rule_on_the_view_below_is_never_left_out():
    state, gov, views = _over_a_view(_FOLDED)
    gov.rls_rules = {3: _east()}
    with pytest.raises(PermissionError, match="fx.local_suppliers"):
        _read_over(state, gov, views)


_OVER_PLAIN = "SELECT s.id, clean_address(s.raw_address) FROM fx.local_suppliers AS s"


def test_a_mask_on_the_view_below_masks_what_is_computed_from_it():
    from provisa.security.masking import MaskingRule, MaskType

    state, gov, views = _over_a_view(_OVER_PLAIN)
    gov.masking_rules[(3, "raw_address")] = (MaskingRule(MaskType.constant, value="***"), "varchar")
    items = _items(_read_over(state, gov, views))
    assert "'***'" in items["city"] and "'***'" not in items["id"]
    state, _, views = _over_a_view(_FOLDED)
    with pytest.raises(PermissionError, match="V003.*fx.local_suppliers.*nested"):
        _read_over(state, gov, views)


def test_a_column_the_view_below_hides_is_refused():
    state, gov, views = _over_a_view(_OVER_PLAIN)
    gov.visible_columns[3] = frozenset({"id", "region"})
    with pytest.raises(PermissionError, match="V003.*raw_address"):
        _read_over(state, gov, views)


def test_a_reader_with_no_rules_reads_the_rows_as_stored():
    state, gov, views = _over_a_view(_FOLDED)
    items = _items(_read_over(state, gov, views))
    assert items == {c: f'"clean_suppliers"."{c}"' for c in _OUTPUTS}


# --- a mask chosen by the column beside the masked one ---------------------------------------------


def _masked_where_east() -> GovernanceContext:
    """A reader who reads ``raw_address`` masked in the rows whose ``region`` is east."""
    from provisa.security.masking import MaskingRule, MaskType

    gov = _reader()
    hidden = MaskingRule(MaskType.constant, value="***")
    by_region = MaskingRule(
        MaskType.by_source, source_column="region", by_source=(("east", hidden),)
    )
    gov.masking_rules[(1, "raw_address")] = (by_region, "varchar")
    # What the definitions below read beside it: a supplier's name, and its offices' table.
    gov.all_columns[1].append(("name", "varchar"))
    gov.table_map.update({"fx.offices": 4, "offices": 4})
    gov.all_columns[4] = [("supplier_id", "integer"), ("region", "varchar")]
    return gov


def _run_stored(definition: str, columns: str, rows: list[tuple]) -> list[tuple]:
    """Every row of the view as that reader reads it, over ``rows`` as its build stored them."""
    import duckdb

    state = _state(MVStatus.FRESH, definition=definition)
    answered = _answered(_EVERY, state, _masked_where_east())
    with duckdb.connect() as con:
        con.execute("ATTACH ':memory:' AS mat_store")
        con.execute("CREATE SCHEMA mat_store.org_default_mv_cache")
        table = "mat_store.org_default_mv_cache.mv_clean_suppliers"
        con.execute(f"CREATE TABLE {table} ({columns})")
        con.executemany(f"INSERT INTO {table} VALUES ({', '.join('?' * len(rows[0]))})", rows)
        return sorted(con.execute(answered).fetchall())


_FOUR = "id INTEGER, street VARCHAR, city VARCHAR, country VARCHAR"
_TWO_ROWS = [(1, "Elm", "Rome", "IT"), (2, "Oak", "Oslo", "NO")]


@pytest.mark.parametrize(
    ("definition", "more", "rows"),
    [
        # The stored rows hold no such column.
        (DEFINITION, "", _TWO_ROWS),
        # They hold one of its name that is something else: every row reads unmasked by it.
        (
            "SELECT id, clean_address(raw_address), lower(name) AS region FROM fx.suppliers",
            ", region VARCHAR",
            [(*row, "acme") for row in _TWO_ROWS],
        ),
        (
            "SELECT s.id, clean_address(s.raw_address), o.region FROM fx.suppliers s "
            "JOIN fx.offices o ON o.supplier_id = s.id",
            ", region VARCHAR",
            [(*row, "west") for row in _TWO_ROWS],
        ),
    ],
    ids=["not held", "computed under its name", "another table's"],
)
def test_a_mask_by_a_column_the_stored_rows_lack_is_refused_by_name(definition, more, rows):
    with pytest.raises(PermissionError, match="masked by column 'region' beside it"):
        _run_stored(definition, _FOUR + more, rows)


@pytest.mark.parametrize("name", ["region", "area"])
def test_a_mask_by_a_column_the_stored_rows_hold_reads_it_there(name):
    item = "region" if name == "region" else f"region AS {name}"
    read = _run_stored(
        f"SELECT id, clean_address(raw_address), {item} FROM fx.suppliers",
        f"{_FOUR}, {name} VARCHAR",
        [(*_TWO_ROWS[0], "east"), (*_TWO_ROWS[1], "west")],
    )
    assert read == [(1, "***", "***", "***"), _TWO_ROWS[1]]  # as registered: four columns
