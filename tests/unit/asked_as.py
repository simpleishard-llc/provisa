# Copyright (c) 2026 Kenneth Stott
# Canary: f434c267-8625-4e7c-ae29-a19fdb638b5a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A signed-in person around every test of a module that asks the approval hook (REQ-203): it is
never asked for a read that names nobody."""

from __future__ import annotations

import pytest

from provisa.audit.context import audit_identity_scope

PERSON = "dana@x"


@pytest.fixture(autouse=True)
def _a_person_asks():
    with audit_identity_scope(PERSON, "http"):
        yield
