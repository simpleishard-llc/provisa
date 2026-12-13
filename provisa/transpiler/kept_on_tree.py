# Copyright (c) 2026 Kenneth Stott
# Canary: 066f80a7-eca3-4708-8c13-ccd355a86033
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What is worked out once for a kept statement, held on its tree (REQ-913, REQ-2403).

A statement is kept as its tree and never changed after it is kept, so its tables' names, its
written text and a view's shape are each worked out once for it. They are held in the root node's
``meta`` and leave with the tree. A tree on sqlglot's compiled build (mypyc) takes no weak
reference, so nothing outside it can be keyed by its life (REQ-2242)."""

# Requirements: REQ-913, REQ-2242, REQ-2403

from __future__ import annotations

from typing import Any, cast

from sqlglot import exp

_META = "provisa.kept"


class _Kept(dict[Any, Any]):
    """What is held on one tree: never on its copy, which a stage may change."""

    def __deepcopy__(self, memo: dict[int, Any]) -> _Kept:
        return _Kept()


def kept_on(tree: exp.Expr) -> dict[Any, Any]:
    """What is held on ``tree``, a kept statement's root; empty on a copy of it."""
    kept = tree.meta_get(_META)
    if kept is None:
        # The node's whole ``meta`` is replaced, never added to: another request's thread may be
        # copying the tree, and a dict that grows while it is copied raises. Two threads here at
        # once each work their answer out, and one is kept.
        kept = _Kept()
        tree._meta = {**(tree._meta or {}), _META: kept}
    return cast("dict[Any, Any]", kept)
