# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 712245b0-0753-41f5-830e-c84749e4108f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""An environment cloned from PROD while PROD's rebuild publishes takes one model of it.
Role ``filtered``: its mask is replaced by a row filter."""

from __future__ import annotations

from provisa.core.request_context import reset_current_env, set_current_env
from tests.unit.test_rebuild_governs_whole import _governed, _store_and_build, state  # noqa: F401


async def test_a_clone_taken_across_a_publish_is_one_model(state, monkeypatch) -> None:  # noqa: F811
    from provisa.api import app as app_module
    from provisa.api import app_loaders
    from provisa.api.org_runtime import OrgRuntime
    from provisa.api.role_surface import role_surface

    prod = state._active_runtime()
    await _store_and_build(state, changed=False)
    before = prod.served_model
    text_before = _governed(state, "filtered", role_surface(state, "filtered"))
    await _store_and_build(state, changed=True)
    after = prod.served_model
    text_after = _governed(state, "filtered", role_surface(state, "filtered"))
    prod.served_model = before

    env = OrgRuntime(org_id="default", env="sbx")
    env.model_db, env.tenant_db = prod.model_db, prod.tenant_db
    state.org_registry.set("default_env_sbx", env)
    real = app_loaders._install_cloned_surfaces

    def _then_prod_publishes(runtime, surfaces):
        real(runtime, surfaces)
        prod.served_model = after  # PROD's rebuild, on another thread, publishes here

    monkeypatch.setattr(app_loaders, "_install_cloned_surfaces", _then_prod_publishes)
    token = set_current_env("sbx")
    try:
        await app_module._install_cloned_env_schema(prod)
        assert state._active_runtime() is env
        got = _governed(state, "filtered", role_surface(state, "filtered"))
    finally:
        reset_current_env(token)
    assert got in (text_before, text_after)
