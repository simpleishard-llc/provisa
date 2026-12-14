# Copyright (c) 2026 Kenneth Stott
# Canary: 9c6dc659-b000-4a83-b496-cd2297673de8
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Caches of what was worked out from one of a model's own lists or maps, by that object's identity.

A model change replaces the list, never edits it, so its identity is the version such a cache
answers for; the cache holds the list itself, so the identity is not used again while it answers.
That kept a deleted org's whole table list, and what was made of it, until as many later models had
passed through as the cache has room for (REQ-2149). A runtime served no more forgets its own
(``OrgRuntime.let_go``)."""

# Requirements: REQ-2149

from __future__ import annotations

from typing import Any, TypeVar

_caches: list[dict[int, Any]] = []

_V = TypeVar("_V")


def registered(cache: dict[int, _V]) -> dict[int, _V]:
    """``cache``, whose keys are the ``id`` of what each entry was worked out from, told of every
    object forgotten here."""
    _caches.append(cache)
    return cache


def forget(*made_from: object) -> None:
    """Drop what every registered cache holds of these objects, and the objects."""
    for cache in _caches:
        for one in made_from:
            cache.pop(id(one), None)
