# Copyright (c) 2026 Kenneth Stott
# Canary: 64d9b1e3-5e8d-4e0b-a538-01e711641f99
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``main:app`` on the listener its launch names (tests/python_listener.py)."""

from tests.python_listener import as_launched

as_launched()

from main import app  # noqa: E402, F401 -- made once the listener is settled
