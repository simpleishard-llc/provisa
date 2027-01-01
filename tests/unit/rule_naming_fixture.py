# Copyright (c) 2026 Kenneth Stott
# Canary: 4e8b1c63-2f7a-4d95-a0c8-6b3e9d17f254
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The field naming of an org with no naming rules, no domain prefix and no source convention,
for tests that validate a row rule (compiler.rls_validate.RuleNaming, REQ-1366)."""

# Requirements: REQ-1366

from __future__ import annotations

from provisa.compiler.rls_validate import RuleNaming

PLAIN_NAMING = RuleNaming(
    naming_rules=[],
    domain_prefix=False,
    domain_aliases={},
    source_conventions={},
    columns_outside_relation=frozenset(),
)
