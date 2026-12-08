# Copyright (c) 2026 Kenneth Stott
# Canary: 56aba434-eb10-418f-a24e-5d1945bb04c1
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Whether a MotherDuck database is a share, which cannot be a source (REQ-1998). Kept in core,
importing nothing, so the Source model refuses it when saved without reaching the reader."""

# Requirements: REQ-1998
from __future__ import annotations

#: The path prefix of a MotherDuck share's database name (``md:_share/<share>/<id>``).
SHARE_PREFIX = "_share/"


def share_refusal(source_id: str, database: str) -> str | None:
    """Why the MotherDuck ``database`` of source ``source_id`` cannot be a source, or None.

    REQ-1998: a share (``_share/...``, with or without ``md:``) cannot land through MotherDuck's
    Postgres endpoint -- the connection opens the source's database alone (``attach_mode=single``),
    which refuses a share -- so a source pointed at one is refused by name."""
    name = database.removeprefix("md:")
    if not name.startswith(SHARE_PREFIX):
        return None
    return (
        f"Source {source_id!r}: MotherDuck database {database!r} is a share; a MotherDuck source "
        "lands through MotherDuck's Postgres endpoint, which opens one database alone "
        "(attach_mode=single) and refuses a share. Name a database of the account instead"
    )
