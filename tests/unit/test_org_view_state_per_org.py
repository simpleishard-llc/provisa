# Copyright (c) 2026 Kenneth Stott
# Canary: 2eb132cb-81cb-4ba5-bed3-e00efc384693
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Each org's views and table settings are its own (REQ-1266).

Two orgs may each have a view of the same name, and each numbers its own tables. What one org's
build records -- a view's SQL for inline expansion, a bitemporal view's read, a table's response
cache TTL -- is what that org's reads use, whichever org was built last."""

# Requirements: REQ-1266, REQ-135, REQ-1163

from __future__ import annotations

import pytest
from sqlglot import exp

from provisa.api.org_runtime import OrgRuntime
from provisa.compiler.view_expand import expand_view_refs
from provisa.core.request_context import reset_current_org, set_current_org
from provisa.mv.view_read import lowered_view_catalog

pytestmark = pytest.mark.unbound


@pytest.fixture
def state(monkeypatch):
    from provisa.api.app import AppState

    state = AppState()
    state.org_id = "root"
    for org in ("acme", "globex"):
        state.org_registry.set(org, OrgRuntime(org_id=org))
    monkeypatch.setattr("provisa.api.app.state", state)
    return state


def _in(org: str, fn):
    token = set_current_org(org)
    try:
        return fn()
    finally:
        reset_current_org(token)


def _build_views(state, org: str) -> None:
    """What an org's build records for its view ``summary`` (app_rebuild)."""

    def build():
        # Its views are lowered under its own derived catalog (REQ-1266).
        state.source_catalogs["__derived__"] = f"org_{org}____derived__"
        state.view_sql_map["sales.summary"] = f'SELECT * FROM "{org}_db"."public"."orders"'
        state.bitemporal_view_reads["sales.summary"] = (
            exp.table_("mv_summary", db=f"org_{org}_mv_cache", catalog="mat", quoted=True),
            None,
        )

    _in(org, build)


def test_a_view_is_expanded_from_its_own_orgs_definition(state):
    _build_views(state, "acme")
    _build_views(state, "globex")

    def read(org: str) -> str:
        sql = f'SELECT * FROM "org_{org}____derived__"."sales"."summary"'
        return expand_view_refs(sql, state.view_sql_map, view_catalog=lowered_view_catalog(state))

    acme = _in("acme", lambda: read("acme"))
    globex = _in("globex", lambda: read("globex"))
    assert '"acme_db"' in acme and '"globex_db"' not in acme
    assert '"globex_db"' in globex and '"acme_db"' not in globex


def test_a_view_another_org_built_is_not_expanded(state):
    _build_views(state, "globex")
    assert _in("acme", lambda: dict(state.view_sql_map)) == {}


def test_a_bitemporal_view_read_is_its_own_orgs(state):
    _build_views(state, "acme")
    _build_views(state, "globex")
    acme = _in("acme", lambda: state.bitemporal_view_reads["sales.summary"][0])
    assert acme.sql(dialect="postgres") == '"mat"."org_acme_mv_cache"."mv_summary"'


def test_a_tables_cache_ttl_is_its_own_orgs(state):
    """Table ids are numbered per org: table 7 of one org is not table 7 of another."""
    _in("acme", lambda: setattr(state, "table_cache", {7: 60}))
    _in("globex", lambda: setattr(state, "table_cache", {7: None}))
    assert _in("acme", lambda: state.table_cache.get(7)) == 60
    assert _in("globex", lambda: state.table_cache.get(7)) is None
