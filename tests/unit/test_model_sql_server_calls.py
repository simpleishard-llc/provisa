# Copyright (c) 2026 Kenneth Stott
# Canary: b0d6ea84-6f68-45ac-b501-53adf7a936e9
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""SQL saved in the model -- a view's body, a row rule -- is judged for the engine when it is saved
(REQ-001): one that calls a function of the engine's that reads or acts on it is not saved. And
which of a source's functions of one name a command registers (REQ-870)."""

# Requirements: REQ-001, REQ-870, REQ-1676

from __future__ import annotations

from types import SimpleNamespace

import pytest
import sqlglot

from provisa.compiler.rls_validate import (
    RuleNaming,
    validate_action_rls_predicate,
    validate_rls_predicate,
)
from provisa.compiler.source_names import Signature
from provisa.executor.called_function import registered
from provisa.pgwire.call_rights import model_calls_refused

_ORDERS = {
    "id": 1,
    "source_id": "s",
    "domain_id": "sales",
    "schema_name": "public",
    "table_name": "orders",
    "alias": None,
    "columns": [
        {"column_name": "id", "data_type": "integer"},
        {"column_name": "region", "data_type": "varchar"},
    ],
}
_INPUTS = {
    "naming_rules": [],
    "domain_prefix": False,
    "domains": [],
    "columns_outside_relation": frozenset(),
}


def _state(dialect: str) -> SimpleNamespace:
    return SimpleNamespace(
        federation_engine=SimpleNamespace(dialect=dialect),
        tracked_functions={},
        tracked_webhooks={},
    )


def _calls(dialect: str):
    return lambda tree, types: model_calls_refused(tree, types, _state(dialect))


_RULES = {
    "clickhouse": ["region = \"file\"('/etc/passwd')", "region = hostName()", "region = user()"],
    "duckdb": ["region = getvariable('x')", "write_log(region) IS NULL"],
    "postgres": ["setseed(0.5) IS NULL", "region = current_setting('data_directory')"],
}


@pytest.mark.parametrize(("engine", "rule"), [(e, r) for e, rules in _RULES.items() for r in rules])
def test_a_rule_that_calls_the_engines_own_is_not_saved(engine, rule):
    naming = RuleNaming.of(_INPUTS, {"s": {"type": "postgresql"}}, _calls(engine))
    said = validate_rls_predicate(rule, [_ORDERS], [_ORDERS], naming=naming)
    assert said is not None and "reads or acts on its server" in said, said
    assert validate_action_rls_predicate(rule, _ORDERS, None, _calls(engine)) is not None


def test_a_rule_is_judged_by_the_sources_it_reads():
    rule = "region = hostName()"
    for source, refused in (("clickhouse", True), ("postgresql", False)):
        naming = RuleNaming.of(_INPUTS, {"s": {"type": source}}, _calls("duckdb"))
        said = validate_rls_predicate(rule, [_ORDERS], [_ORDERS], naming=naming)
        assert (said is not None) is refused, said


@pytest.mark.parametrize("engine", list(_RULES))
def test_a_rule_that_calls_none_is_saved(engine):
    naming = RuleNaming.of(_INPUTS, {"s": {"type": "postgresql"}}, _calls(engine))
    for rule in ("lower(region) = 'x'", "region = current_setting('provisa.region')"):
        assert validate_rls_predicate(rule, [_ORDERS], [_ORDERS], naming=naming) is None


_INT, _BIG, _TEXT = (Signature(("i",), (t,)) for t in ("integer", "bigint", "text"))


@pytest.mark.parametrize(
    ("functions", "declared", "found"),
    [
        ([_INT, _TEXT], "Int", _INT),
        ([_INT, _TEXT], "String", _TEXT),
        ([_INT, _BIG], "bigint", _BIG),
        ([_INT, _BIG], "Int", None),
        ([_TEXT], "Int", _TEXT),
        ([_INT, Signature(("i", "j"), ("integer", "integer"))], "Int", _INT),
        ([_TEXT, Signature(("i",), (None,))], "Int", None),
        ([], "Int", None),
    ],
)
def test_a_command_is_the_function_its_arguments_were_registered_of(functions, declared, found):
    assert registered(functions, [{"name": "i", "type": declared}]) is found


@pytest.mark.parametrize(("source", "refused"), [("clickhouse", True), ("postgres", False)])
async def test_a_views_body_is_judged_by_the_source_it_reads(monkeypatch, source, refused):
    """The caller names the view alone, and the engine has no such function."""
    from provisa.compiler.sql_validator import GovernanceRefused
    from provisa.pgwire import call_rights

    async def _denied(*_args):
        return None

    monkeypatch.setattr("provisa.audit.pipeline.write_denial", _denied)
    monkeypatch.setattr("provisa.compiler.stage2.read_table_ids", lambda tree, gov_ctx: [2])
    governed = sqlglot.parse_one(
        "SELECT v.h FROM (SELECT hostName() AS h FROM s.events) v", read="postgres"
    )
    judged = call_rights.refuse_model_calls(
        governed, "", "analyst", _state("duckdb"), SimpleNamespace(dialects={2: source}), (1,)
    )
    if refused:
        with pytest.raises(GovernanceRefused, match="V007"):
            await judged
    else:
        await judged
