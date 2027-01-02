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

# REQ-913: writer, constant session statements; SQLGlot writes no UNLISTEN or DISCARD.
#: What a statement can leave on its session, undone in one round trip. DISCARD ALL without its
#: DEALLOCATE ALL and DISCARD PLANS: the statements kept prepared on the connection and their plans
#: are why it is kept.
UNDO = (
    "CLOSE ALL; SET SESSION AUTHORIZATION DEFAULT; RESET ALL; UNLISTEN *; "
    "SELECT pg_advisory_unlock_all(); DISCARD TEMP; DISCARD SEQUENCES"
)
#: The seed of random(), which DISCARD ALL leaves: a new one of the server's own strong randomness.
#: One drawn from random() would follow from the seed it replaces.
RESEED = (
    "SELECT pg_catalog.setseed(pg_catalog.hashtextextended(pg_catalog.gen_random_uuid()::text, 0) "
    "/ 9223372036854775808.0::float8)"
)
#: The first version (server_version_num) with gen_random_uuid() in its core.
RESEEDS_FROM = 130_000
