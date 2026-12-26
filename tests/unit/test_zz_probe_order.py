# Copyright (c) 2026 SimpleIsHard LLC
# Canary: e2f43bc8-f7da-49c2-9a31-6d82f5576db4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""WIP probe, removed before landing: the two tests of run 51877414008 in one worker, in its order."""

import subprocess
import sys


def test_the_two_in_the_order_of_the_red_run():
    ran = subprocess.run(
        [
            sys.executable, "-m", "pytest", "--no-cov", "-q", "-p", "no:xdist", "-p", "no:randomly",
            "tests/unit/test_entity_tables_register.py::"
            "test_it_serves_what_it_serves_with_every_part_reading_the_model",
            "tests/unit/test_history_view_rights.py::"
            "test_an_approval_hooks_filter_is_not_held_by_a_grouped_history",
        ],
        capture_output=True, text=True,
    )  # fmt: skip
    assert ran.returncode == 0, ran.stdout[-3000:]
