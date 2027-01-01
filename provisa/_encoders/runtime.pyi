# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2445: provisa._encoders.runtime (rust/ops/runtime), the module's threads: one shared pool and
# one background thread for recorded work, each started on its first job, and a serving thread for
# each long-lived loop (the compiled listener's).

def threads() -> int:
    """How many threads provisa._encoders has started in this process (none until one has work). A
    serving thread is counted until it ends."""

def recorders() -> list[str]:
    """The names of the recorders registered with the background thread, in order."""
