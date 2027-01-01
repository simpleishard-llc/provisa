# Copyright (c) 2026 Kenneth Stott
# Canary: 8d3c5a10-2f74-4e9b-b6a1-73c0e4d9f258
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A read the deployment cannot answer now, refused by name.

Some reads are refused not because the caller may not make them, and not because the statement
is wrong, but because of the state the deployment is in: a table is kept in a region that cannot
be reached (REQ-1922), or the replica a read needs could not be built (REQ-1661). The statement
is good and the server has not failed; an operator has something to fix, and the refusal says
what and on which table.

Every such refusal is a :class:`ReadRefused`. The pipeline raises it where the read is planned or
run; a surface lets it through like any other refusal, and each transport answers the family in
one place: HTTP 503 with the refusal's ``code`` and ``params``, gRPC ``UNAVAILABLE``, and the
message itself on the transports that carry only a message. A new member needs no surface to
learn of it.
"""

from __future__ import annotations


class ReadRefused(RuntimeError):
    """A read refused because of the deployment's state. ``code`` is the stable identifier of
    the refusal and ``params`` what it is about (the table, and what is wrong with it)."""

    code: str = "query.read_refused"
    #: What HTTP answers: the statement is good and may be sent again, unless a refusal says
    #: that the statement is what has to change (400).
    status: int = 503
    params: dict[str, str]


class SourceUnavailable(ReadRefused):
    """A source failed a read of it. The caller is told which source; what it answered, and
    where it is, are the operator's, logged where the read failed."""

    code = "data.source_unavailable"

    def __init__(self, source: str) -> None:
        super().__init__(f"The source {source} could not answer. Try again shortly.")
        self.params = {"source": source}


class FreshnessUnknown(ReadRefused):
    """The command that answers for a table's freshness failed, answered late or answered outside
    its contract (REQ-858). Whether the table is fresh is then not known: a read that waits on its
    freshness is refused with the command's error, and nothing is rebuilt for it."""

    code = "query.freshness_unknown"

    def __init__(self, table: str, reason: str) -> None:
        self.reason = reason
        self.params = {"table": table, "reason": reason}
        super().__init__(f"whether {table} is fresh is not known: {reason}")
