# Copyright (c) 2026 SimpleIsHard LLC
# Canary: fef371c8-8317-4594-9644-3e0b315c429d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Probe, removed before landing."""

import json
import time

import pytest
import sqlalchemy as sa

from tests.unit.test_http_graphql_adapter import _set, _write, postgres  # noqa: F401
from tests.unit.test_http_sql_adapter import _kinds_locked, server  # noqa: F401
from tests.unit.test_http_graphql_adapter import _connect, _send

_D = "UPDATE registered_tables SET description = {} WHERE table_name = 'kinds'"


def _settled(boot):
    with _connect(boot) as sock:
        return json.loads(_send(sock, "GET", "/test/settled", b"", {}).body)


@pytest.mark.parametrize("turn", range(4))
def test_probe(server, turn):  # noqa: F811
    said = []
    for n in range(8):
        gap = [0, 0.5, 1, 2, 3, 4, 6, 10][(n + turn) % 8]
        _write(server, _D.format(f"'before {turn} {n}'"))
        time.sleep(gap)
        _set(server, limits__request_timeout=2)
        engine = sa.create_engine(server.url, isolation_level="AUTOCOMMIT")
        with _kinds_locked(server) as waiting, engine.connect() as conn:
            mark = len(server.log_text())
            start = time.monotonic()
            _write(server, _D.format(f"'after {turn} {n}'"))
            seen, last = [], None
            while time.monotonic() - start < 60:
                now = tuple(len(w) for w in waiting())
                if now != last:
                    seen.append((round(time.monotonic() - start, 2), now))
                    last = now
                if now[1] and time.monotonic() - start > 6:
                    break
                time.sleep(0.05)
            took = [t for t, now in seen if now[1]]
            said.append((gap, seen))
            if not took or took[0] > 8:
                rows = conn.execute(
                    sa.text(
                        "SELECT pid, usename, state, wait_event_type, wait_event, now() - query_start,"
                        " left(query, 300) FROM pg_stat_activity WHERE datname = current_database()"
                    )
                ).all()
                print("PROBE LATE", gap, seen, *rows, sep="\n  ")
                print("PROBE LOG", server.log_text()[mark:][-9000:])
        engine.dispose()
        _set(server, limits__request_timeout=None)
    print("PROBE SAID", *said, _settled(server), sep="\n  ")
    lines = server.log_text().splitlines()
    print(
        "PROBE BUILDS", *[x[:400] for x in lines if "rebuild" in x or "pass" in x][-12:], sep="\n  "
    )
    raise AssertionError("probe")
