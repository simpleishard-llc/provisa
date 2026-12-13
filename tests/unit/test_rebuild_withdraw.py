# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 36d64d7f-2f0f-414c-b614-4f2929d8bb22
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A source taken out while the model before is still in force opens no hidden column."""

from __future__ import annotations

from tests.unit.test_rebuild_overtaken import SQL, _ask, _build, state  # noqa: F401


async def test_a_hidden_column_stays_hidden_when_its_source_goes_mid_build(state) -> None:  # noqa: F811
    await _build(state, changed=False)
    await _build(state, changed=True)
    for role in ("hidden", "masked", "filtered"):
        await _ask(role)
    state._active_runtime().withdraw_sources({"crm"})
    after = await _ask("hidden"), await _ask("masked"), await _ask("filtered")
    assert after[0].startswith("refused")
    assert "MASKED" in after[1] or after[1].startswith("refused")
    assert "= 7" in after[2] or after[2].startswith("refused")
