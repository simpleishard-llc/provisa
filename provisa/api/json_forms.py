# Copyright (c) 2026 Kenneth Stott
# Canary: 1eecf37d-8299-4da2-a845-c610974e3cfb
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A change of a JSON form setting, put in force here (REQ-2171, JSON FORM SETTINGS).

A role's compiled context says which form its answers take, and its GraphQL schema, proto and
OpenAPI document declare it, so all of them are built again under the new value: each role's
surface is replaced by one not built yet, which its next request builds. The schema version then
moves, so no plan kept under the old value is used, and last the model epoch, so no read the Rust
path keeps is. A kept response holds the form it was written in, in its key
(``json_encoders.plan_tuples``), and is never given for the other."""

# Requirements: REQ-2171

from __future__ import annotations

from typing import Any

from provisa.core import model_epochs, settings_registry
from provisa.core.settings_catalog_responses import EXACT_DECIMALS, exact_decimals


def renew_stale_surfaces(runtime: Any) -> bool:
    """Replace each of ``runtime``'s role surfaces built under another value than the one in
    force, or not built yet, by an unbuilt one; whether any was. Those of the model a build makes
    meanwhile too, and first: read before the model in force, it is there, or is that model."""
    from provisa.api.role_surface import renew_surfaces

    exact = exact_decimals()
    models = [m for m in (runtime.next_model, runtime.served_model) if m is not None]
    renewed = [
        renew_surfaces(
            model, lambda built: built.context is None or built.context.exact_decimals == exact
        )
        for model in models
    ]
    return any(renewed)


def _put_in_force(_exact: bool) -> None:
    from provisa.api.app import next_schema_version, state

    renewed = [renew_stale_surfaces(runtime) for runtime in state.org_registry.every_runtime()]
    if any(renewed):
        next_schema_version()
        model_epochs.moved()


settings_registry.on_change((EXACT_DECIMALS,), _put_in_force)
