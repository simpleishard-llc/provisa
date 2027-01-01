# Copyright (c) 2026 Kenneth Stott
# Canary: 3b9e1f47-6c2d-4a85-9e07-d4a1c6b8f253
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review probes of fix/entity-values-keep-rules (REQ-2281, amended 2026-12-14, WHO SEES AN
ENTITY'S VALUES): a hub or values row is shown to a role only where it reads the column the row
came from whole; a row whose source cannot be told is withheld. A red probe marks a suspected
defect."""

# Requirements: REQ-2281

from __future__ import annotations

import duckdb
import sqlglot

from provisa.api.admin.entities_router import _exclusion_row
from provisa.entities.governance import held_inputs, with_held_masks, with_held_rules
from provisa.entities.served import HUB, VALUES
from provisa.security.masking import mask_expression

_HUB = 9301
_VALUES = 9302
_CUSTOMERS = 7
_ACCOUNTS = 8
_IDS = {(HUB, "party"): _HUB, (VALUES, "party"): _VALUES}

_NAME = {"entity": "party", "table_id": _CUSTOMERS, "domain_id": "crm", "table_name": "customers",
         "column_name": "name", "role": "name", "lookup": None}  # fmt: skip
_EMAIL = {"entity": "party", "table_id": _ACCOUNTS, "domain_id": "billing",
          "table_name": "accounts", "column_name": "email", "role": "identifier",
          "lookup": None}  # fmt: skip


def _entity() -> dict:
    return {"name": "party", "alias_lists": [], "value_sources": []}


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


def _tables(email_readers: tuple[str, ...] = ("a", "b")) -> list[dict]:
    return [
        _table(_CUSTOMERS, "crm", "customers", "name", ["a", "b"]),
        _table(_ACCOUNTS, "billing", "accounts", "email", list(email_readers)),
    ]


def _roles(*ids: str) -> list[dict]:
    return [{"id": i, "domain_access": ["*"]} for i in ids]


def _rule(rules: list[dict], role: str, table_id: int) -> str | None:
    found = [r for r in rules if r["role_id"] == role and r["table_id"] == table_id]
    assert len(found) <= 1, found
    return found[0]["filter_expr"].sql(dialect="postgres") if found else None


def _read(rule: str | None, columns: str, rows: str, source: str) -> list[tuple]:
    """The rows a reader is given of a table holding ``rows`` under ``rule``."""
    db = duckdb.connect()
    db.execute(f"CREATE TABLE t ({columns})")
    db.execute(f"INSERT INTO t VALUES {rows}")
    where = "" if rule is None else " WHERE " + sqlglot.transpile(rule, "postgres", "duckdb")[0]
    return sorted(db.execute(f"SELECT {source} FROM t{where}").fetchall())


def _hub_read(rule: str | None) -> list[tuple]:
    return _read(
        rule,
        "hub_key TEXT, display_name TEXT, display_source TEXT",
        "('h1', 'acme', 'customers.name'), ('h2', NULL, NULL), "
        "('h3', 'stranger', 'elsewhere.name'), ('h4', 'pat', 'text:found')",
        "hub_key",
    )


def _names_read(inputs, tables: list[dict], role: str, table_id: int) -> list[tuple]:
    """Each hub row's key and name as ``role`` is served them: its rows are read under its rule,
    and its names through its masks (REQ-2281, amended 2026-12-23)."""
    rule = _rule(with_held_rules([], tables, inputs, _roles(role), {}), role, table_id)
    masks = with_held_masks([], tables, inputs, _roles(role), {}).get((table_id, role), {})
    name = sqlglot.exp.column("display_name")
    if masks:
        name = mask_expression(masks["display_name"][0], name, "varchar")
    return _read(
        rule,
        "hub_key TEXT, display_name TEXT, display_source TEXT",
        "('h1', 'acme', 'customers.name'), ('h2', NULL, NULL), "
        "('h3', 'stranger', 'elsewhere.name'), ('h4', 'pat', 'text:found')",
        f"hub_key, {name.sql(dialect='duckdb')}",
    )


def _values_read(rule: str | None) -> list[tuple]:
    return _read(
        rule,
        "hub_key TEXT, role TEXT, value TEXT, source_ref TEXT",
        "('h1', 'name', 'acme', 'customers.name'), "
        "('h2', 'identifier', 'a@x.com', 'accounts.email'), "
        "('h3', 'name', 'stranger', 'elsewhere.name'), ('h2', 'broader', 'h9', NULL)",
        "value",
    )


# --- suspected defects -------------------------------------------------------------------------


def test_probe_found_names_of_a_text_entity_with_no_scanned_text_are_withheld():
    # The names found in text of an entity of them alone persist (text_entity_names) after every
    # scanned column is untagged; its hub still holds them (display_source 'text:found'). With no
    # text recorded their source cannot be told, so no role reads it whole -- yet no rule is given.
    ids = {(HUB, "person"): 9401, (VALUES, "person"): 9402}
    person = {"name": "person", "alias_lists": [], "value_sources": []}
    inputs = held_inputs([person], [], ids, _tables(), {})
    # Amended 2026-12-23: the rows are served, without their names.
    assert _names_read(inputs, _tables(), "a", 9401) == [
        ("h1", None), ("h2", None), ("h3", None), ("h4", None),
    ]  # fmt: skip


def test_probe_a_row_of_a_source_the_rules_do_not_know_is_withheld_from_a_whole_reader():
    # A role reading every source the last schema build knew of whole is given no rule at all, so
    # a row naming any other source (one recorded by a build after that schema build, a row of a
    # build before sources were recorded) is shown to it, though its source cannot be told.
    rules = with_held_rules(
        [], _tables(), held_inputs([_entity()], [_NAME, _EMAIL], _IDS, _tables(), {}),
        _roles("a"), {},
    )  # fmt: skip
    assert ("stranger",) not in _values_read(_rule(rules, "a", _VALUES))
    assert ("h3",) not in _hub_read(_rule(rules, "a", _HUB))


def test_probe_a_role_reading_no_source_is_served_every_hub_row_and_no_name():
    # Role b is served no column the entity reads (accounts.email only). Amended 2026-12-23: a hub
    # row is not withheld from it: its key stays, so joins and counts work, and its name does not.
    tables = _tables(email_readers=("a",))
    inputs = held_inputs([_entity()], [_EMAIL], _IDS, tables, {})
    assert _names_read(inputs, tables, "b", _HUB) == [
        ("h1", None), ("h2", None), ("h3", None), ("h4", None),
    ]  # fmt: skip


def test_probe_a_broader_row_of_a_withheld_hub_row_is_withheld():
    # The values row mapping h2 to its broader entity's hub row is held whatever its source, so a
    # role withheld h2's every value still reads h2's key and its broader hub key.
    tables = _tables(email_readers=("a",))
    inputs = held_inputs([_entity()], [_EMAIL], _IDS, tables, {})
    rules = with_held_rules([], tables, inputs, _roles("b"), {})
    assert ("h9",) not in _values_read(_rule(rules, "b", _VALUES))


# --- confirmations -----------------------------------------------------------------------------


def test_probe_a_role_not_served_a_source_reads_none_of_its_values():
    tables = _tables(email_readers=("a",))
    inputs = held_inputs([_entity()], [_NAME, _EMAIL], _IDS, tables, {})
    rules = with_held_rules([], tables, inputs, _roles("a", "b"), {})
    assert ("a@x.com",) not in _values_read(_rule(rules, "b", _VALUES))
    assert ("acme",) in _values_read(_rule(rules, "b", _VALUES))


class _Reads:
    def __init__(self, whole: bool) -> None:
        self.whole = whole
        self.asked: list[tuple] = []

    def named(self, domain_id: str, table_name: str, named: list[str]) -> bool:
        self.asked.append((domain_id, table_name, tuple(named)))
        return self.whole


def _exclusion(**extra) -> dict:
    return {
        "id": 1, "hub_key": "h1", "reason": "duplicate", "excluded_by": "s", "reversed": False,
        "reversal_reason": None, "domain_id": "billing", "table_name": "accounts",
        "column_name": "email", "raw_value": "a@x.com", **extra,
    }  # fmt: skip


def test_probe_an_excluded_links_raw_value_needs_its_column_read_whole():
    reads = _Reads(whole=False)
    row = _exclusion_row(_exclusion(), None, reads)
    assert row["hidden"] is True and "raw_value" not in row
    assert reads.asked == [("billing", "accounts", ("email",))]
    shown = _exclusion_row(_exclusion(), None, _Reads(whole=True))
    assert shown["raw_value"] == "a@x.com"
    # A domain the caller does not reach is never asked of, and names nothing.
    unreached = _Reads(whole=True)
    assert _exclusion_row(_exclusion(), frozenset({"crm"}), unreached)["hidden"] is True
    assert unreached.asked == []
