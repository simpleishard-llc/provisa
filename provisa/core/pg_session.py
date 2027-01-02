# Copyright (c) 2027 Kenneth Stott
# Canary: a6d9a605-77d1-4686-88fd-daf0108b31e4
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What puts a pooled PostgreSQL session back to its first state between two readers of it."""

# Requirements: REQ-1895, REQ-2404

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence

log = logging.getLogger(__name__)

# REQ-913: writer, constant session statements; SQLGlot writes no UNLISTEN or DISCARD.
_UNLOCK = "SELECT pg_advisory_unlock_all()"
#: The seed of random(), which DISCARD ALL leaves: a new one of the server's own strong randomness.
#: One drawn from random() would follow from the seed it replaces.
_RESEED = (
    "SELECT pg_catalog.setseed(pg_catalog.hashtextextended(pg_catalog.gen_random_uuid()::text, 0) "
    "/ 9223372036854775808.0::float8)"
)
#: What undoes all a statement can leave on its session, sent together in one round trip. DISCARD ALL
#: without its DEALLOCATE ALL and DISCARD PLANS: the statements kept prepared on the connection and
#: their plans are why it is kept. RESET ROLE after SET SESSION AUTHORIZATION DEFAULT: in
#: PostgreSQL 16.4 and 16.2 that one leaves a login with no role, and RESET ALL does not bring back the
#: one it opens with (ALTER ROLE ... SET role, or a startup option).
UNDO = (
    "CLOSE ALL",
    "SET SESSION AUTHORIZATION DEFAULT",
    "RESET ROLE",
    "RESET ALL",
    "UNLISTEN *",
    _UNLOCK,
    "DISCARD TEMP",
    "DISCARD SEQUENCES",
    _RESEED,
)
#: Those that call functions a login may be denied, by what stays on the session without them.
_MAY_BE_DENIED = {_UNLOCK: "advisory locks", _RESEED: "the seed of random()"}
#: SQLSTATEs of a server that has no such function, feature or statement.
_HAS_NOT = frozenset({"42883", "0A000", "42601"})
_DENIED = "42501"


def taken_by[E: Exception](
    server: str,
    undo: Sequence[str],
    send: Callable[[str], object],
    error: type[E],
    sqlstate: Callable[[E], str | None],
) -> tuple[str, ...]:
    """The statements of ``undo`` that ``server`` takes, each sent once, alone: sent together, one it
    refuses would have them all refused. ``send`` raises the driver's ``error``, whose SQLSTATE is
    ``sqlstate``'s.

    REQ-2404: left out are one the server has not (CockroachDB has no seed of random() to set), and a
    lock's or the seed's where the login may not call its function. What such a one would undo stays
    for the session's next reader (a server before 13 has a seed and no gen_random_uuid() to end it
    with), so one warning names it. Any other refusal is raised."""
    taken: list[str] = []
    stays: list[str] = []
    for statement in undo:
        try:
            send(statement)
        except error as refused:
            state = sqlstate(refused)
            if state not in _HAS_NOT and not (state == _DENIED and statement in _MAY_BE_DENIED):
                raise
            what = _MAY_BE_DENIED[statement] if statement in _MAY_BE_DENIED else statement
            stays.append(f"{what} ({str(refused).strip().splitlines()[0]})")
        else:
            taken.append(statement)
    if stays:
        log.warning("%s: not undone between two reads of a session: %s", server, "; ".join(stays))
    return tuple(taken)
