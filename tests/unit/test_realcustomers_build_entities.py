# Copyright (c) 2026 Kenneth Stott
# Canary: b2719fc2-2584-44e7-b273-bb886b0bee02
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The realcustomers demo's entities, each the entity block of its term in config.yaml (REQ-2281
amended 2026-12-03), declare only groundings the server confirms (REQ-2281 amended 2026-12-02):
every role is one of name, identifier and attribute with the key space and rule it needs, no integer
key column of a table in config.yaml is grounded, and no integer column is a name. The setup client
(demo/named/realcustomers/build_entities.py) builds each entity config.yaml declares."""

# Requirements: REQ-2281, REQ-2371

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from provisa.core.models import EntityBlockConfig
from provisa.entities.groundings import check_role

_DEMO = Path(__file__).resolve().parents[2] / "demo" / "named" / "realcustomers"
_INTEGER = {"integer", "int", "bigint", "smallint"}


def _config() -> dict:
    return yaml.safe_load((_DEMO / "config.yaml").read_text())


def _client(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    monkeypatch.setenv("PROVISA_URL", "http://unused.invalid")
    spec = importlib.util.spec_from_file_location(
        "realcustomers_build_entities", _DEMO / "build_entities.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _columns() -> dict[tuple[str, str], dict]:
    """Each column of config.yaml's tables, by its table's virtual name (as a grounding names it)."""
    return {
        (t.get("alias") or t["table"], c["name"]): c
        for t in _config()["tables"]
        for c in t["columns"]
    }


def _entities() -> dict[str, list[dict]]:
    """Each entity config.yaml declares (its term's entity block), with its groundings."""
    return {
        t["name"]: EntityBlockConfig.model_validate(t["entity"]).model_dump()["groundings"]
        for t in _config()["glossary_terms"]
        if t.get("entity") is not None
    }


def _groundings() -> list[tuple[str, dict]]:
    return [(e, g) for e, gs in _entities().items() for g in gs]


def test_the_demo_declares_the_customer_and_document_entities():
    assert set(_entities()) == {"customer", "document"}


def test_the_setup_client_builds_each_declared_entity(monkeypatch):
    assert _client(monkeypatch).entities() == list(_entities())


def test_every_role_is_one_the_server_confirms():
    for entity, g in _groundings():
        check_role(g["role"], g.get("key_space"), g.get("survivorship"))


def test_no_integer_key_column_is_grounded():
    columns = _columns()
    for entity, g in _groundings():
        column = columns[(g["table"], g["column"])]
        assert not (column["data_type"] in _INTEGER and column.get("is_primary_key")), (entity, g)


def test_no_integer_column_is_a_name():
    columns = _columns()
    for entity, g in _groundings():
        column = columns[(g["table"], g["column"])]
        assert not (column["data_type"] in _INTEGER and g["role"] == "name"), (entity, g)


def test_each_entity_has_a_text_name():
    columns = _columns()
    for entity, gs in _entities().items():
        assert any(
            g["role"] == "name" and columns[(g["table"], g["column"])]["data_type"] == "varchar"
            for g in gs
        ), entity
