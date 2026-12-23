# Copyright (c) 2026 Kenneth Stott
# Canary: e71c5a08-9d36-4f2b-8b47-0a6d2f93c1e5
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""``main:app`` with an audit queue of a few records, so a test of a full one (REQ-2410) sends
tens of statements and not the 15,000 the shipped queue and batch hold. It says what its compiled
adapter answered (kept_reads_main's own routes)."""

import functools

from provisa.audit import writer
from tests.python_listener import as_launched

CAPACITY = 5
BATCH = 5

writer.AuditWriter = functools.partial(  # pyright: ignore[reportAttributeAccessIssue]
    writer.AuditWriter, capacity=CAPACITY, batch_size=BATCH
)

as_launched()

from tests.kept_reads_main import app  # noqa: E402, F401 -- made once the listener is settled
