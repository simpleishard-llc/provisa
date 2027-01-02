# Copyright (c) 2026 Kenneth Stott
# Canary: 88618316-8c5e-4979-a4bc-5a73ab5bcb6d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2191: a JDBC source's connection saves each statement as it ends. JPype's DB-API turns
autocommit off as it wraps a connection; ``connect`` turns it back on, and a driver with no
transactions, which refuses to have it turned off, still connects."""

# Requirements: REQ-2191

from __future__ import annotations

from types import SimpleNamespace

import pytest

from provisa.jdbc_source import jdbc


class SQLFeatureNotSupportedException(Exception):
    """java.sql's, as JPype raises it: its Java class is asked for by name."""

    def getClass(self):
        return SimpleNamespace(getSimpleName=lambda: type(self).__name__)


class _JavaConnection:
    """A java.sql.Connection, which JDBC opens under autocommit."""

    def __init__(self, *, transacts: bool) -> None:
        self.transacts = transacts
        self.on = True

    def setAutoCommit(self, on: bool) -> None:
        if not self.transacts:
            raise SQLFeatureNotSupportedException("no transactions")
        self.on = on

    def getAutoCommit(self) -> bool:
        return self.on

    def getMetaData(self):
        return SimpleNamespace(supportsBatchUpdates=lambda: True)

    def isClosed(self) -> bool:
        return False

    def close(self) -> None:
        pass


@pytest.mark.parametrize("transacts", [True, False])
def test_the_connection_is_handed_over_under_autocommit(monkeypatch, transacts):
    java = _JavaConnection(transacts=transacts)
    driver = SimpleNamespace(connect=lambda _url, _props: java)
    made = SimpleNamespace(
        getDeclaredConstructor=lambda: SimpleNamespace(newInstance=lambda: driver)
    )
    classes = {
        "java.lang.Class": SimpleNamespace(forName=lambda _name, _init, _loader: made),
        "java.util.Properties": dict,
    }
    monkeypatch.setattr(jdbc, "refuse_where_not_allowed", lambda: None)
    monkeypatch.setattr(jdbc, "_loader", lambda _jar: None)
    monkeypatch.setattr(jdbc, "_jvm", lambda: SimpleNamespace(JClass=classes.__getitem__))

    conn = jdbc.connect("jdbc:any:db", "any.jar", "any.Driver", "", "")

    assert conn.autocommit is True
