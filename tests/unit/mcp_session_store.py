# Copyright (c) 2026 Kenneth Stott
# Canary: d161d42e-4b01-4cf6-add4-ba38943ddf74
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A platform state store for unit tests that serve MCP over HTTP: its sessions are kept there."""

from __future__ import annotations

import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from provisa.core.database import Database, create_engine_from_url
from provisa.core.schema_admin import mcp_sessions


def session_db(directory: Path) -> Database:
    """A store in ``directory``, holding no session. A store already there is opened as it is."""
    engine = create_engine_from_url(
        f"sqlite:///{directory / 'platform_state.db'}", pool_size=5, max_overflow=0
    )
    mcp_sessions.create(engine, checkfirst=True)
    return Database(engine, name="platform-state", holds="platform_state")


@contextmanager
def keeping_sessions(state: Any) -> Iterator[None]:
    """``state`` with a store of its own for as long as its server runs."""
    with tempfile.TemporaryDirectory() as directory:
        state.platform_state_db = session_db(Path(directory))
        try:
            yield
        finally:
            state.platform_state_db.engine.dispose()
