# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 527ece50-4018-4faa-8616-60deee5800cf
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2259, REQ-2281 (amended 2026-12-04): the navbar Domains filter as the Context pages' and
Context Health's reads apply it.

The selection arrives as repeated ``domains=`` parameters (the no-domain domain's id is the empty
string, so a comma-joined value would lose it); an absent parameter is no narrowing, and the UI
sends none when every domain is checked. The selection is a view preference: it is applied on top
of what the caller may read and never widens it.
"""

# Requirements: REQ-2259, REQ-2281

from __future__ import annotations

from collections.abc import Iterable

from provisa.core.glossary import readable_term


def selection(domains: list[str] | None) -> frozenset[str] | None:
    """The selected domains, or None when the request asks for no narrowing."""
    return None if domains is None else frozenset(domains)


def in_view(selected: frozenset[str] | None, domains: Iterable[str]) -> bool:
    """Whether an item of ``domains`` is shown under ``selected``: always with no narrowing; an
    item of no domain (unscoped) or the whole org's (``*``) under every selection; otherwise when
    any of its domains is selected, so a pair spanning two domains counts when either is."""
    return readable_term(selected, frozenset(domains))
