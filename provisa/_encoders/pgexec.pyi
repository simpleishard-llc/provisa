# Copyright (c) 2026 Kenneth Stott
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

# REQ-2404: provisa._encoders.pgexec (rust/ops/pgexec), the PostgreSQL execute.

from collections.abc import Sequence
from typing import Generic, TypeVar, final

from psycopg.pq.abc import PGconn, PGresult

_Held = TypeVar("_Held")

@final
class Facts:
    """What the driver read of a connection when it first lent it."""

    def __new__(
        cls, pool: str, *, raw_readable: bool, zone: str | None, prepares: bool
    ) -> Facts: ...

@final
class Stop:
    """Ends one statement from another thread."""

    def __new__(cls) -> Stop: ...
    def cancel(self) -> None:
        """Ask the server to end the statement this was given to. Returns at once."""

@final
class Session:
    """One connection of psycopg's, for as long as it is open. ``prepared_max``: the most
    statements it keeps prepared. ``wipe``: what is sent as each borrower gives the connection
    back, to undo all it may have left there; the next run takes its results first."""

    def __new__(
        cls, pgconn: PGconn, facts: Facts, prepared_max: int, wipe: str | None = None
    ) -> Session: ...
    @property
    def discarded(self) -> bool:
        """Whether the connection must be closed rather than lent again."""

    def settle(self) -> None:
        """Wait for the wipe sent as the connection was last given back, before it goes to
        psycopg's pool, which closes a connection the server still answers."""

    def run(
        self,
        pgconn: PGconn,
        stop: Stop,
        statement: bytes,
        values: Sequence[bytes | bytearray | memoryview | None] | None,
        types: Sequence[int],
        formats: Sequence[int] | None,
        zone: str | None = None,
    ) -> PGresult:
        """Run ``statement`` (``$n`` placeholders) and give its first result. The values are as
        psycopg's transformer dumps them. With ``zone`` it runs in a transaction of its own that
        holds the session's TimeZone. A refusal is psycopg's own exception. ``stop`` ends it."""

    def read(
        self,
        pgconn: PGconn,
        stop: Stop,
        statement: bytes,
        values: Sequence[bytes | bytearray | memoryview | None] | None,
        types: Sequence[int],
        formats: Sequence[int] | None,
        rows: int,
    ) -> Reading:
        """As ``run``, its rows given at most ``rows`` at a time, as they arrive."""

@final
class Reading:
    """A statement whose rows are taken as they arrive. Dropped before its end, it leaves its
    session discarded."""

    @property
    def ended(self) -> bool:
        """Whether the statement has ended: its session may run another."""

    def next(self) -> PGresult:
        """The next rows. The last has none, and says the statement has ended. A refusal is
        psycopg's own exception, and the end too."""

    def abandon(self) -> None:
        """End the statement, whose other rows nobody reads. ``Session.discarded`` says whether its
        connection is lost with it."""

@final
class Lender(Generic[_Held]):
    """The one place a source's connections are lent, for a psycopg pool of ``min_size`` to
    ``max_size`` connections."""

    def __new__(cls, min_size: int, max_size: int) -> Lender[_Held]: ...
    def lend(self, timeout: float) -> _Held | None:
        """A connection no one uses, the last given back of those whose wipe has been answered,
        waiting at most ``timeout`` seconds in arrival order; None when the caller may take one from
        psycopg's pool. ``returned`` ends that right."""

    def give_back(self, held: _Held, session: Session, keep: bool, expires_in: float) -> bool:
        """Take a connection back. ``keep``: it is open and in no transaction. True when the caller
        is to give it to psycopg's pool, and then call ``returned``."""

    def returned(self) -> None:
        """A connection is back in psycopg's pool, or none was got from it."""

    def surplus(self, max_idle: float) -> list[_Held]:
        """The connections past the smallest size that no one has used for ``max_idle`` seconds,
        for psycopg's pool. ``returned`` follows each."""

    def above_min(self) -> bool:
        """Whether it holds more connections than the smallest size."""

    def close(self) -> list[_Held]:
        """Lend nothing more. The idle connections, for psycopg's pool."""
