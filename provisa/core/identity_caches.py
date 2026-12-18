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
(``OrgRuntime.let_go``), and a rebuild the replaced model's (``OrgRuntime.publish_model``).

A statement still running on the replaced model asks for its list after that forget: its audit row
is named on the writer's thread once it ends. What is worked out for it then is answered and not
kept (:func:`keep`), or the list stayed until the cache filled, one table list a rebuild at most."""

# Requirements: REQ-2149

from __future__ import annotations

import threading
from typing import Any, TypeVar

_caches: list[dict[int, Any]] = []

#: The ids of the objects forgotten, the latest last, so a late :func:`keep` keeps none of them. An
#: id is taken off when its object is put in force again (:func:`serving`), and an id of an object
#: freed since may be another's: what is worked out from that one is answered and not kept, which
#: costs only its working out again. Bounded, as each id of it is of an object that was in force.
_RETIRED_HELD = 1024
_retired: dict[int, None] = {}
# A keep and a forget of the same object, on two threads, are one before the other.
_lock = threading.Lock()

_V = TypeVar("_V")


def registered(cache: dict[int, _V]) -> dict[int, _V]:
    """``cache``, whose keys are the ``id`` of what each entry was worked out from, told of every
    object forgotten here."""
    _caches.append(cache)
    return cache


def keep(cache: dict[int, _V], made_from: object, value: _V) -> None:
    """Hold ``value``, worked out from ``made_from``, in the registered ``cache``, unless
    ``made_from`` was forgotten: a statement of a replaced model works it out after the forget."""
    with _lock:
        if id(made_from) not in _retired:
            cache[id(made_from)] = value


def forget(*made_from: object) -> None:
    """Drop what every registered cache holds of these objects, and keep none of it from now on."""
    with _lock:
        for one in made_from:
            _retired.pop(id(one), None)
            _retired[id(one)] = None
            for cache in _caches:
                cache.pop(id(one), None)
        while len(_retired) > _RETIRED_HELD:
            del _retired[next(iter(_retired))]


def serving(*now: object) -> None:
    """These objects are in force: what is worked out from them is kept again."""
    with _lock:
        for one in now:
            _retired.pop(id(one), None)
