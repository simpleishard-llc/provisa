# Copyright (c) 2026 Kenneth Stott
# Canary: 60aaba8c-b5d9-4ef9-9b95-a3c3fb540659
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Flight SQL sessions: the options a client sets (REQ-2175), per session.

Flight names a session by the ``arrow_flight_session_id`` cookie the server sets; a client that
keeps cookies presents it on every call. The server sets it on an action that presents none, and
holds nothing for it until the session sets an option. A session is bound to the caller who
began it -- their identity and org -- and a cookie presented by any other caller is refused. It is
bound as well to the environment that served it (REQ-1596): presented by its caller while served
another, it ends, as a pgwire connection ends (:class:`~provisa.auth.standing.EnvironmentEnded`),
and the client's next handshake begins a new one. The store is held in this worker, bounded, and a
session ends when its client closes it (CloseSession, sent as the connection closes) or when newer
sessions push it out. A session the store no longer holds is served the defaults, as a
reconnecting pgwire client is.
"""

# Requirements: REQ-2175, REQ-1596

from __future__ import annotations

import secrets
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field

from provisa.compiler.temp_tables import TempSession

#: The cookie Flight names a session by.
COOKIE = "arrow_flight_session_id"

#: The sessions one worker holds at once; the oldest is forgotten beyond it.
SESSION_LIMIT = 4096


def new_session_id() -> str:
    """A session id no caller can guess."""
    return secrets.token_urlsafe(24)


#: Who began a session and where: their identity, org and the environment that served them.
Owner = tuple[str | None, str | None, str | None]


class ForeignSession(PermissionError):
    """A session cookie presented by a caller other than the one who began the session."""

    def __init__(self) -> None:
        super().__init__("the session was begun by another caller")


@dataclass
class Session:
    """One Flight session: who began it, the options it set, and its temporary tables (REQ-615),
    which end with it."""

    owner: Owner
    options: dict[str, str] = field(default_factory=dict)
    temp: TempSession = field(default_factory=TempSession)


class SessionStore:
    """The sessions of one worker, oldest first, at most ``limit``. ``ended`` is told of each
    session that ends -- closed, or pushed out by newer ones -- outside the store's lock."""

    def __init__(
        self, limit: int = SESSION_LIMIT, ended: Callable[[Session], None] | None = None
    ) -> None:
        self._limit = limit
        self._ended = ended
        self._sessions: OrderedDict[str, Session] = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._sessions)

    def ids(self) -> list[str]:
        return list(self._sessions)

    def _held(self, session_id: str | None, owner: Owner) -> tuple[Session | None, Session | None]:
        """``session_id``'s session as ``owner`` holds it, and the session its presenting has
        ended: begun by the same caller in another environment, it is forgotten here and ended by
        the caller of this, outside the lock."""
        session = self._sessions.get(session_id) if session_id else None
        if session is None:
            return None, None
        if session.owner[:2] != owner[:2]:
            raise ForeignSession()
        if session.owner != owner:
            del self._sessions[session_id]  # type: ignore[arg-type]  # held: not None
            return None, session
        self._sessions.move_to_end(session_id)  # type: ignore[arg-type]  # held: not None
        return session, None

    def _ended_elsewhere(self, ended: Session, owner: Owner) -> None:
        """End ``ended``, presented while served ``owner``'s environment, and refuse the call."""
        from provisa.auth.standing import EnvironmentEnded

        self._end([ended])
        raise EnvironmentEnded(
            f"the Flight session was served environment {ended.owner[2]!r} and has ended: this "
            f"call is served {owner[2]!r}; begin a new session"
        )

    def _end(self, sessions: list[Session]) -> None:
        if self._ended is not None:
            for session in sessions:
                self._ended(session)

    def held(self, session_id: str | None, owner: Owner) -> Session | None:
        """``session_id``'s session, or None when the store holds no such session."""
        with self._lock:
            session, ended = self._held(session_id, owner)
        if ended is not None:
            self._ended_elsewhere(ended, owner)
        return session

    def begin(self, session_id: str, owner: Owner) -> Session:
        """``session_id``'s session, begun as ``owner``'s when the store holds no such session."""
        evicted: list[Session] = []
        with self._lock:
            session, ended = self._held(session_id, owner)
            if session is None and ended is None:
                session = self._sessions[session_id] = Session(owner)
                while len(self._sessions) > self._limit:
                    evicted.append(self._sessions.popitem(last=False)[1])
        self._end(evicted)
        if ended is not None:
            self._ended_elsewhere(ended, owner)
        assert session is not None  # begun, or held
        return session

    def options(self, session_id: str | None, owner: Owner) -> dict[str, str] | None:
        """The options of ``session_id``, or None when the store holds no such session."""
        session = self.held(session_id, owner)
        return None if session is None else dict(session.options)

    def update(self, session_id: str, owner: Owner, options: dict[str, str]) -> None:
        """Set ``options`` on ``session_id``, beginning it as ``owner``'s when the store holds no
        such session."""
        self.begin(session_id, owner).options.update(options)

    def close(self, session_id: str | None, owner: Owner) -> bool:
        """End ``session_id``; whether the store held it."""
        with self._lock:
            session, ended = self._held(session_id, owner)
            if session is not None:
                del self._sessions[session_id]  # type: ignore[arg-type]  # held: not None
        if ended is not None:
            self._ended_elsewhere(ended, owner)
        if session is None:
            return False
        self._end([session])
        return True
