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
(``json_encoders.plan_tuples``), and is never given for the other.

A runtime being built for the first time is not among the ones a change finds: it carries the number
of the change its surfaces follow, and takes a later one as it is registered
(:func:`renew_if_changed`)."""

# Requirements: REQ-2171

from __future__ import annotations

import itertools
from typing import Any

from provisa.core import model_epochs, settings_registry
from provisa.core.settings_catalog_responses import EXACT_DECIMALS, exact_decimals


_NUMBERS = itertools.count(1)
_change = 0


def change_in_force() -> int:
    """The number of the last change put in force here; 0 before any."""
    return _change


def renew_stale_surfaces(runtime: Any) -> bool:
    """Replace each of ``runtime``'s role surfaces built under another value than the one in
    force, or not built yet, by an unbuilt one; whether any was. Those of each model a build makes
    meanwhile too."""
    from provisa.api.role_surface import renew_surfaces

    change = _change  # read before the value: a change made from here on is another one
    exact = exact_decimals()
    renewed = [
        renew_surfaces(
            model, lambda built: built.context is None or built.context.exact_decimals == exact
        )
        for model in runtime.every_model()
    ]
    runtime.json_form_change = change
    return any(renewed)


def renew_if_changed(runtime: Any) -> None:
    """Renew ``runtime``'s surfaces if a change was put in force since the one they follow."""
    if runtime.json_form_change != _change:
        renew_stale_surfaces(runtime)


def _put_in_force(_exact: bool) -> None:
    from provisa.api.app import next_schema_version, state

    global _change
    # Before the runtimes are listed: one registered too late to be among them sees the number.
    _change = next(_NUMBERS)
    renewed = [renew_stale_surfaces(runtime) for runtime in state.org_registry.every_runtime()]
    if any(renewed):
        next_schema_version()
        model_epochs.moved()


settings_registry.on_change((EXACT_DECIMALS,), _put_in_force)
