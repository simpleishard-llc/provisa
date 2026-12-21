# Copyright (c) 2026 Kenneth Stott
# Canary: 3802d194-5eba-40f8-a93a-d8faf7131d78
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What each engine catalog of an environment's sources was made of, where the engine cannot say
(REQ-1914).

A Trino catalog is every worker's, outlives the process that made it, and its properties cannot be
read back. So the environment's control plane records, for each, the ``model`` stamp the source
rows it was made from are no older than, and the mark of the connection it was made of
(``engine_attaches``). A worker that makes a catalog does so in the catalog's turn
(``source_watch.one_at_a_time``), and makes none from rows older than the ones it was last made
from: a slower worker never points it back. A worker that meets one made from rows older than a
change it knows of makes it again, before the model naming the change is in force on it
(``model_reload``): the change reaches the engine whether or not the worker that saved it lives to
make it."""

# Requirements: REQ-1914

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import delete, insert, select, update

from provisa.core.schema_org import engine_attaches

if TYPE_CHECKING:
    from provisa.core.database import Database


@dataclass(frozen=True)
class Made:
    """What a catalog was last made of: rows no older than the ``model`` stamp ``made_at``, of the
    connection ``mark`` names (``attach_connection.catalog_mark``)."""

    made_at: int
    mark: str


class AttachRecord:
    """The record of one environment's catalogs, in the control plane its model is read from."""

    def __init__(self, db: "Database") -> None:
        self._db = db

    @contextmanager
    def turn(self, catalog: str) -> Iterator[None]:
        """The catalog's turn: no other worker of this control plane makes or reads its record to
        make it meanwhile. The key the workers of an engine with no lock of its own take turns on
        the same catalog by (``attach_connection.one_at_a_time``)."""
        from provisa.core.source_watch import one_at_a_time

        with one_at_a_time(self._db, f"provisa.attach/{catalog}"):
            yield

    def held(self, catalog: str) -> Made | None:
        """What ``catalog`` was last made of; None for one no worker has recorded."""
        from provisa.core.source_watch import connected

        with connected(self._db) as conn:
            row = conn.execute(
                select(engine_attaches.c.made_at, engine_attaches.c.mark).where(
                    engine_attaches.c.catalog == catalog
                )
            ).first()
        return None if row is None else Made(int(row.made_at), row.mark)

    def made(self, catalog: str, source_id: str, made: Made) -> None:
        """Record that ``catalog`` of ``source_id`` was made as ``made`` says. Asked in its turn."""
        from provisa.core.source_watch import connected

        values = {"source_id": source_id, "made_at": made.made_at, "mark": made.mark}
        with connected(self._db) as conn:
            changed = conn.execute(
                update(engine_attaches).where(engine_attaches.c.catalog == catalog).values(**values)
            )
            if changed.rowcount == 0:
                conn.execute(insert(engine_attaches).values(catalog=catalog, **values))
            conn.commit()

    def forget(self, catalog: str) -> None:
        """``catalog`` is gone from the engine. Asked in its turn."""
        from provisa.core.source_watch import connected

        with connected(self._db) as conn:
            conn.execute(delete(engine_attaches).where(engine_attaches.c.catalog == catalog))
            conn.commit()
