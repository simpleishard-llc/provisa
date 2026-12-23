# Copyright (c) 2026 Kenneth Stott
# Canary: 7d2c4e91-5a3b-4f86-b1e0-c9a6f2d8e574
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review 2 probes of fix/entity-values-keep-rules (REQ-2281, amended 2026-12-14, WHO SEES AN
ENTITY'S VALUES), beside review 1's (test_entity_values_keep_rules_review_probes.py). A red probe
marks a suspected defect."""

# Requirements: REQ-2281

from __future__ import annotations

import duckdb
import pytest
import sqlglot

import provisa.api.app as appmod
from provisa.entities.governance import held_inputs, held_whole, with_held_rules
from provisa.entities.served import HUB, VALUES
from tests.unit.test_entities_router import plane  # noqa: F401

_HUB = 9501
_VALUES = 9502
_IDS = {(HUB, "party"): _HUB, (VALUES, "party"): _VALUES}


def _table(tid: int, domain: str, name: str, column: str, readers: list[str]) -> dict:
    return {
        "id": tid,
        "domain_id": domain,
        "table_name": name,
        "columns": [
            {"column_name": "id", "visible_to": ["a", "b"]},
            {"column_name": column, "visible_to": readers},
        ],
    }


def _roles(*ids: str) -> list[dict]:
    return [{"id": i, "domain_access": ["*"]} for i in ids]


def _grounding(tid: int, domain: str, table: str, column: str, role: str = "name") -> dict:
    return {"entity": "party", "table_id": tid, "domain_id": domain, "table_name": table,
            "column_name": column, "role": role, "lookup": None}  # fmt: skip


def _rule(rules: list[dict], role: str, table_id: int) -> str | None:
    found = [r for r in rules if r["role_id"] == role and r["table_id"] == table_id]
    assert len(found) <= 1, found
    return found[0]["filter_expr"].sql(dialect="postgres") if found else None


def _values_read(rule: str | None) -> list[tuple]:
    db = duckdb.connect()
    db.execute("CREATE TABLE t (hub_key TEXT, role TEXT, value TEXT, source_ref TEXT)")
    db.execute(
        "INSERT INTO t VALUES ('h1', 'name', 'acme', 'customers.name'), "
        "('h5', 'name', 'orphan', NULL)"
    )
    where = "" if rule is None else " WHERE " + sqlglot.transpile(rule, "postgres", "duckdb")[0]
    return sorted(db.execute(f"SELECT value FROM t{where}").fetchall())


# --- suspected defects -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_probe_a_text_scanned_then_untagged_before_any_build_still_judges_its_names(
    plane,  # noqa: F811
    monkeypatch,
):
    # A scan records the names it finds (found.record_proposals, via EngineTextSource.settle);
    # only a build of the text entity records the texts scanned (store.record_value_sources ->
    # found.record_found_sources), and a name left for review triggers no build. With column C
    # (customers.email) untagged before any build, the names found in C are judged by D
    # (accounts.email) alone: a steward reading D whole but not C is shown them and their
    # examples (entity_text_router.list_found_values, the alias review).
    from types import SimpleNamespace

    from provisa.entities.text import found
    from provisa.entities.text.ner import Proposal

    _term_id, ids = plane
    c = SimpleNamespace(table_id=ids["customers"], column_name="email")
    d = SimpleNamespace(table_id=ids["accounts"], column_name="email")
    scanned = [c, d]

    async def load_targets(_conn):
        return scanned

    monkeypatch.setattr("provisa.entities.text.scope.load_targets", load_targets)
    async with appmod.state.model_db.acquire() as conn:
        # The scan of C finds a name, left for a steward's review.
        await found.record_proposals(
            conn,
            [Proposal("text_person", "Ada Lovelace", 0.9, "review", (0, 12))],
            {("text_person", "Ada Lovelace"): "ada lovelace"},
        )
        scanned = [d]  # C is untagged; no build of text_person has run
        texts = await found.found_texts(conn)
        # The name approved and built only now: its hub and values rows (display_source and
        # source_ref 'text:found') are judged by the texts this build records, D alone.
        from provisa.entities import store

        await store.record_value_sources(conn, "text_person", ())
        held = {r["name"]: r for r in await found.builtin_held_rows(conn)}["text_person"]
    assert (ids["customers"], "email") in texts
    assert {"ref": "text:found", "table_id": ids["customers"], "column_name": "email"} in held[
        "value_sources"
    ]


# --- confirmations -----------------------------------------------------------------------------


def test_probe_a_values_row_naming_no_source_is_withheld_from_a_whole_reader():
    tables = [_table(7, "crm", "customers", "name", ["a"])]
    entity = {"name": "party", "alias_lists": [], "value_sources": []}
    inputs = held_inputs(
        [entity], [_grounding(7, "crm", "customers", "name")], [], [], _IDS, tables, {}
    )
    rules = with_held_rules([], tables, inputs, _roles("a"), {})
    assert _values_read(_rule(rules, "a", _VALUES)) == [("acme",)]


def test_probe_a_ref_two_same_named_tables_may_be_needs_both_read_whole():
    # A source_ref names no domain: "customers.name" of crm and of billing are each a column it
    # may be, so a role reading only one of them whole is shown none of its rows.
    tables = [
        _table(7, "crm", "customers", "name", ["a", "b"]),
        _table(17, "billing", "customers", "name", ["a"]),
    ]
    entity = {"name": "party", "alias_lists": [], "value_sources": []}
    declared = [
        _grounding(7, "crm", "customers", "name"),
        _grounding(17, "billing", "customers", "name"),
    ]
    inputs = held_inputs([entity], declared, [], [], _IDS, tables, {})
    rules = with_held_rules([], tables, inputs, _roles("a", "b"), {})
    assert _values_read(_rule(rules, "b", _VALUES)) == []
    assert _values_read(_rule(rules, "a", _VALUES)) == [("acme",)]


def test_probe_a_recorded_source_of_no_known_column_keeps_every_role_from_held_whole():
    # A source a build's rows named that no column is known for is read whole by no role, so no
    # role's read of the hub counts as whole (KeptReads.hub_names shows no hub name).
    tables = [_table(7, "crm", "customers", "name", ["a"])]
    entity = {
        "name": "party",
        "alias_lists": [],
        "value_sources": [{"ref": "gone.name", "table_id": None, "column_name": None}],
    }
    inputs = held_inputs(
        [entity], [_grounding(7, "crm", "customers", "name")], [], [], _IDS, tables, {}
    )
    assert held_whole([], tables, inputs, _roles("a"), {}) == frozenset()
    known = {"name": "party", "alias_lists": [], "value_sources": []}
    whole = held_inputs(
        [known], [_grounding(7, "crm", "customers", "name")], [], [], _IDS, tables, {}
    )
    assert held_whole([], tables, whole, _roles("a"), {}) == {("a", _HUB), ("a", _VALUES)}
