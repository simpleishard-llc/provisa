# Copyright (c) 2026 Kenneth Stott
# Canary: bb5f6cec-e74f-48e3-971e-93a5e04cb288
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A configuration's view or materialized view of a form no lowering writes out as it reads is
refused where the configuration is loaded, naming it (REQ-039): a ``materialized_views:`` entry
when it is registered, so no schema build ever lowers it, and a ``views:`` entry or a ``tables:``
entry's ``view_sql`` before anything of the configuration is stored."""

# Requirements: REQ-039

from __future__ import annotations

import types

import pytest

from provisa.api import app_loaders
from provisa.core.config_loader import parse_config_dict
from provisa.core.models import DERIVED_SOURCE_ID
from provisa.mv.registry import MVRegistry

#: Each form no lowering writes out as it reads, and the words its refusal names it by.
_REFUSED = {
    "a join on a joined item": (
        "SELECT a.id FROM s.zones a JOIN s.x b JOIN s.trips c ON b.id = c.id ON a.id = b.id",
        "holds the join 'JOIN s.trips AS c ON b.id = c.id' written on it",
    ),
    "a group on the right of a join": (
        "SELECT a.id FROM s.zones a JOIN (s.x b JOIN s.trips c ON b.id = c.id) ON a.id = b.id",
        "is a parenthesised FROM item",
    ),
    "a group under an alias": (
        "SELECT g.id FROM (s.zones a JOIN s.x b ON a.id = b.id) g",
        "is a parenthesised FROM item",
    ),
    "a PIVOT": (
        "SELECT * FROM s.zones PIVOT (SUM(id) FOR name IN ('a', 'b'))",
        "carries a PIVOT or UNPIVOT",
    ),
}

_PLAIN = "SELECT a.id FROM s.zones a JOIN s.x b ON a.id = b.id"


class _Engine:
    engine = types.SimpleNamespace(catalog_qualified=True)

    def materialize_store_target(self, org_id):  # noqa: ARG002
        return "mat_store", "mv_cache"


def _load(monkeypatch, raw_config: dict) -> MVRegistry:
    registry = MVRegistry()
    st = types.SimpleNamespace(
        mv_registry=registry, federation_engine=_Engine(), org_id="root", active_org_id="root"
    )
    monkeypatch.setattr("provisa.api.app.state", st, raising=False)
    app_loaders._load_mv_and_views_config(raw_config)
    return registry


def _mv(mv_id: str, sql: str) -> dict:
    return {"id": mv_id, "sql": sql, "target_table": mv_id}


@pytest.mark.parametrize("form", list(_REFUSED))
def test_a_materialized_view_of_the_form_is_refused_at_load_naming_it(monkeypatch, form):
    sql, said = _REFUSED[form]
    raw = {"tables": [], "materialized_views": [_mv("plain", _PLAIN), _mv("cfg", sql)]}
    with pytest.raises(ValueError) as refused:
        _load(monkeypatch, raw)
    message = str(refused.value)
    assert message.startswith("[V006] materialized view 'cfg': ") and said in message, message


def test_a_materialized_view_of_a_lowered_form_is_registered_and_lowers(monkeypatch):
    from provisa.api.app_rebuild import compile_registry_mvs_to_physical
    from provisa.compiler.sql_gen import CompilationContext

    registry = _load(monkeypatch, {"tables": [], "materialized_views": [_mv("plain", _PLAIN)]})
    compile_registry_mvs_to_physical(registry, CompilationContext(), ())
    mv = registry.get("plain")
    assert mv is not None and mv.sql is not None and '"s"."x"' in mv.sql


_COLUMNS = [{"name": "id", "visible_to": ["admin"]}]


def _config(*, views: list[dict] = (), tables: list[dict] = ()):  # type: ignore[assignment]
    return parse_config_dict(
        {
            "sources": [],
            "domains": [{"id": "default"}],
            "roles": [],
            "views": list(views),
            "tables": list(tables),
        }
    )


def _view(view_id: str, sql: str) -> dict:
    return {"id": view_id, "domain_id": "default", "sql": sql, "columns": _COLUMNS}


def _view_table(name: str, sql: str) -> dict:
    return {
        "source_id": DERIVED_SOURCE_ID,
        "domain_id": "default",
        "schema": "views",
        "table": name,
        "view_sql": sql,
        "columns": _COLUMNS,
    }


@pytest.mark.parametrize("form", list(_REFUSED))
def test_a_views_block_view_of_the_form_is_refused_naming_it(form):
    sql, said = _REFUSED[form]
    config = _config(views=[_view("plain", _PLAIN), _view("nested", sql)])
    with pytest.raises(ValueError) as refused:
        app_loaders.refuse_unlowered_config_views(config)
    message = str(refused.value)
    assert message.startswith("[V006] view 'view_nested': ") and said in message, message


@pytest.mark.parametrize("form", list(_REFUSED))
def test_a_tables_entry_view_of_the_form_is_refused_naming_it(form):
    sql, said = _REFUSED[form]
    config = _config(tables=[_view_table("plain", _PLAIN), _view_table("nested", sql)])
    with pytest.raises(ValueError) as refused:
        app_loaders.refuse_unlowered_config_views(config)
    message = str(refused.value)
    assert message.startswith("[V006] view 'nested': ") and said in message, message


def test_config_views_of_lowered_forms_pass():
    config = _config(views=[_view("plain", _PLAIN)], tables=[_view_table("t", _PLAIN)])
    app_loaders.refuse_unlowered_config_views(config)


async def test_an_applied_configuration_with_a_view_of_the_form_stores_nothing(monkeypatch):
    """The admin apply refuses it before the store is written."""
    import provisa.api.app as appmod
    from provisa.core import config_loader

    sql, said = _REFUSED["a join on a joined item"]
    stored: list[object] = []

    async def _apply_config(config, *_args, **_kwargs):
        stored.append(config)

    monkeypatch.setattr(config_loader, "apply_config", _apply_config)
    monkeypatch.setattr(appmod.state, "model_db", object(), raising=False)
    with pytest.raises(ValueError, match=r"\[V006\] view 'nested': .*" + "written on it"):
        await app_loaders.apply_configuration(
            _config(tables=[_view_table("nested", sql)]), applied_by="admin"
        )
    assert said and stored == []
