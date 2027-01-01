# ruff: noqa
# pyright: basic
import collections, threading, time
import psycopg, pytest
from provisa.bolt import messages as msg
from tests.unit.test_bolt_answer import Client
from tests.unit.test_bolt_kept_reads import (
    _MANY,
    _database,
    _keep,
    _made_kept,
    _whole,
    server,
    postgres,
    Records,
)


@pytest.fixture(scope="module", params=["engine"])
def on(request):
    return request.param


def test_probe(server, postgres, on):
    seen = {}
    over = threading.Event()

    def watch():
        with psycopg.connect(postgres.dsn(_database(on)), autocommit=True) as conn:
            while not over.is_set():
                now = time.monotonic()
                for r in conn.execute(
                    "SELECT pid, backend_type, application_name, state, query_start::text, wait_event, left(query, 300) "
                    "FROM pg_stat_activity WHERE datname = current_database() "
                    "AND state <> 'idle' AND query LIKE '%many%' AND pid <> pg_backend_pid()"
                ).fetchall():
                    k = (r[0], r[4], r[1], r[2], r[3], r[6])
                    a = seen.setdefault(k, [now, now, 0, set()])
                    a[1] = now
                    a[2] += 1
                    a[3].add(r[5])

    t = threading.Thread(target=watch)
    t.start()
    began = time.monotonic()
    turns = 0
    asserted = []
    left = []
    while time.monotonic() - began < 200:
        for keep in (False, True):
            with Client(server, "org_admin", (5, 4)) as client:
                _made_kept(server, client, _MANY)
                _keep(server, keep)
                records = Records(server)
                client.said(msg.BEGIN, {})
                client.said(msg.RUN, _MANY, {}, {})
                client.said(msg.PULL, {"n": 10})
                client.said(msg.ROLLBACK)
                with psycopg.connect(postgres.dsn(_database(on)), autocommit=True) as conn:
                    left += [
                        (keep, *r)
                        for r in conn.execute(
                            "SELECT backend_type, state, wait_event, left(query, 200) FROM pg_stat_activity WHERE datname = current_database() AND state <> 'idle' AND query LIKE '%many%' AND pid <> pg_backend_pid()"
                        ).fetchall()
                    ]
            records.take(1)
            _keep(server, True)
            with Client(server, "org_admin", (5, 4)) as client:
                for _ in range(2):
                    _whole(client, _MANY, {})
            _keep(server, False)
            records.take(2)
        with psycopg.connect(postgres.dsn(_database(on)), autocommit=True) as conn:
            asserted += conn.execute(
                "SELECT backend_type, state, wait_event, left(query, 200) FROM pg_stat_activity WHERE datname = current_database() AND state <> 'idle' AND query LIKE '%many%' AND pid <> pg_backend_pid()"
            ).fetchall()
        turns += 1
    over.set()
    t.join()
    by = collections.defaultdict(list)
    for k, a in seen.items():
        by[k[2:]].append((round((a[1] - a[0]) * 1000, 1), a[2], sorted(map(str, a[3]))))
    out = []

    def print(*a):
        out.append(" ".join(map(str, a)))

    print("TURNS", turns, "AT THE ASSERTION", asserted)
    print("RIGHT AFTER ROLLBACK", len(left), collections.Counter(left).most_common(5))
    for k, v in by.items():
        print("SEEN", k, "times", len(v), "longest ms", sorted(v, key=lambda x: -x[0])[:3])
    with psycopg.connect(postgres.dsn(_database(on)), autocommit=True) as conn:
        print(
            "VACUUMED",
            conn.execute(
                "SELECT schemaname, relname, autovacuum_count, autoanalyze_count, last_autoanalyze::text, last_autovacuum::text FROM pg_stat_all_tables WHERE relname LIKE '%many%'"
            ).fetchall(),
        )
    pytest.fail("\n".join(out))
