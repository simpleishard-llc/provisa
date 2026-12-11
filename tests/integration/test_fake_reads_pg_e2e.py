# Copyright (c) 2026 Kenneth Stott
# Canary: a796c712-7075-4976-a490-63e3b8854768
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Faked reads on the pg engine (REQ-1494): PostgreSQL's fake functions are PL/Python calling the
same Python as the embedded DuckDB engine, so the digest and every fake method agree with it; a
governed statement's faked projection runs there; the key, read from the key directory by its
fingerprint, never reaches the server's log."""

from __future__ import annotations

import datetime as dt
import hashlib
import secrets
import subprocess
import time
import uuid
from pathlib import Path

import psycopg2
import pytest

from provisa.compiler import stage2
from provisa.compiler.stage2 import GovernanceContext
from tests.sql_text import apply_governance
from provisa.fakes import digest as digest_mod
from provisa.fakes.digest import digest, fingerprint
from provisa.fakes.duckdb_functions import fake_method
from provisa.fakes.methods import UNSUPPORTED, method_names
from provisa.fakes.pg_functions import FUNCTIONS_SQL
from provisa.security.masking import MaskingRule, MaskType
from provisa.transpiler.transpile import transpile

pytestmark = [pytest.mark.integration]

_ROOT = Path(__file__).resolve().parents[2]
_IMAGE = "provisa-pg-plpython-test:16"  # tagged further by its requirements


def _docker(*args: str) -> str:
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=True).stdout


@pytest.fixture(scope="module")
def key(tmp_path_factory):
    value = secrets.token_bytes(32)
    directory = tmp_path_factory.mktemp("fake-keys", numbered=True)
    (directory / f"{fingerprint(value)}.key").write_text(value.hex())
    directory.chmod(0o755)
    return value, directory


def _build_image(context: Path) -> str:
    """The image, with provisa's runtime dependencies at uv.lock's versions, tagged by them."""
    requirements = subprocess.run(
        [
            "uv", "export", "--frozen", "--no-dev", "--no-hashes", "--no-header",
            "--no-emit-workspace", "--no-emit-package", "pgserver",
            "--no-emit-package", "provisa-notebook",
        ],
        cwd=_ROOT, capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    (context / "requirements.txt").write_text(requirements)
    tag = f"{_IMAGE}-{hashlib.sha256(requirements.encode()).hexdigest()[:12]}"
    _docker(
        "build",
        "-q",
        "-t",
        tag,
        "-f",
        str(_ROOT / "docker/pg-plpython-test.Dockerfile"),
        str(context),
    )
    return tag


@pytest.fixture(scope="module")
def pg(key, tmp_path_factory):
    image = _build_image(tmp_path_factory.mktemp("pg-plpython-image"))
    name = f"provisa-pg-plpython-{uuid.uuid4().hex[:8]}"
    _docker(
        "run", "-d", "--rm", "--name", name, "-p", "127.0.0.1::5432",
        "-e", "POSTGRES_PASSWORD=provisa",
        "-e", "PROVISA_FAKE_KEY_DIR=/keys",
        "-e", "PYTHONPATH=/provisa",
        "-v", f"{_ROOT}:/provisa:ro",
        "-v", f"{key[1]}:/keys:ro",
        image,
    )  # fmt: skip
    try:
        port = int(_docker("port", name, "5432/tcp").strip().rsplit(":", 1)[1])
        dsn = f"postgresql://postgres:provisa@127.0.0.1:{port}/postgres"
        deadline = time.time() + 60
        while True:
            try:
                con = psycopg2.connect(dsn)
                break
            except psycopg2.OperationalError:
                if time.time() > deadline:
                    raise
                time.sleep(1)
        con.autocommit = True
        cur = con.cursor()
        cur.execute("CREATE EXTENSION IF NOT EXISTS plpython3u")
        cur.execute(FUNCTIONS_SQL)
        yield con, name
        con.close()
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def _one(con, sql: str, params=()):
    cur = con.cursor()
    cur.execute(sql, params)
    return cur.fetchone()[0]


def test_postgres_computes_the_published_digest(pg, key):
    con, _ = pg
    value, _dir = key
    fp = fingerprint(value)
    assert _one(con, "SELECT provisa_digest(%s, %s)", (fp, "ann@example.com")) == digest(
        value, "ann@example.com"
    )
    with pytest.raises(psycopg2.Error, match="holds no fake key 0123456789abcdef"):
        _one(con, "SELECT provisa_digest('0123456789abcdef', 'x')")


def test_every_method_computes_as_the_embedded_engine_does(pg):
    con, _ = pg
    declarable = [m for m in method_names() if m not in UNSUPPORTED]
    cur = con.cursor()
    for seed in (1, 987654321):
        cur.execute(
            "SELECT m, provisa_fake_method(m, '{}', %s, 5) FROM unnest(%s::text[]) AS t(m)",
            (seed, declarable),
        )
        for method, value in cur.fetchall():
            assert value == fake_method(method, "{}", seed, 5), method


def test_every_method_is_a_function_of_the_digest_alone_on_postgres(pg):
    """REQ-1494 (determinism): the same digest gives the same value at two reads a second apart."""
    con, _ = pg
    declarable = [m for m in method_names() if m not in UNSUPPORTED]
    sql = (
        "SELECT m, d, provisa_fake_method(m, '{}', d, 5) FROM unnest(%s::text[]) AS t(m) "
        "CROSS JOIN unnest(ARRAY[1, -7, 4611686018427387904]::bigint[]) AS s(d)"
    )
    cur = con.cursor()
    cur.execute(sql, (declarable,))
    first = {(m, d): v for m, d, v in cur.fetchall()}
    time.sleep(1.1)  # the clock moves past a second: a method reading it would differ
    cur.execute(sql, (declarable,))
    second = {(m, d): v for m, d, v in cur.fetchall()}
    assert len(first) == 3 * len(declarable)
    assert {k for k in first if first[k] != second[k]} == set()


def test_postgres_s_seed_is_the_published_mix(pg):
    from provisa.fakes.digest import seed

    con, _ = pg
    for d, h in [
        (0, 0),
        (-1, 1),
        (5975387752016995628, 4780743034503023799),
        (-(2**63), 2**63 - 1),
    ]:
        assert _one(
            con, "SELECT provisa_seed(CAST(%s AS bigint), CAST(%s AS bigint))", (d, h)
        ) == seed(d, h)


def test_postgres_computes_every_stable_fake_as_the_portable_definition_does(pg):
    """REQ-1494, A STABLE FAKE: byte-identical to provisa.fakes.portable for 1000 digests."""
    from provisa.fakes.digest import definition_hash
    from provisa.fakes.methods import STABLE_METHODS
    from provisa.fakes.portable import stable_fake

    con, _ = pg
    seeds = [d * 7919 * 104729 for d in range(-500, 500)] + [-(2**63), 2**63 - 1]
    cur = con.cursor()
    hashes = {m: definition_hash(m, {}, 1, "varchar") for m in STABLE_METHODS}
    names = sorted(hashes)
    cur.execute(
        "SELECT m, d, provisa_stable_fake(m, 1, d, h) "
        "FROM unnest(%s::text[], %s::bigint[]) AS t(m, h) "
        "CROSS JOIN unnest(%s::bigint[]) AS s(d)",
        (names, [hashes[m] for m in names], seeds),
    )
    got = {(m, d): v for m, d, v in cur.fetchall()}
    assert len(got) == len(STABLE_METHODS) * len(seeds)
    differ = [k for k, v in got.items() if v != stable_fake(k[0], 1, k[1], hashes[k[0]])]
    assert differ == [], differ[:5]


def test_a_governed_faked_read_runs_on_postgres(pg, key, monkeypatch):
    con, _ = pg
    value, _dir = key
    monkeypatch.setattr(digest_mod, "_key", value)
    cur = con.cursor()
    cur.execute("DROP TABLE IF EXISTS people")
    cur.execute("CREATE TABLE people (id int, email text, joined timestamp, renewed timestamp)")
    cur.execute(
        "INSERT INTO people SELECT i, 'p' || (i % 40) || '@real.example', '2020-01-01', "
        "'2020-01-02' FROM generate_series(1, 60) AS i"
    )
    gov = GovernanceContext(role_id="analyst")
    gov.table_map = {"public.people": 1}
    gov.all_columns = {
        1: [
            ("id", "integer"),
            ("email", "varchar"),
            ("joined", "timestamp"),
            ("renewed", "timestamp"),
        ]
    }
    gov.visible_columns = {1: None}
    for name, decl, dtype in [
        ("email", "email()", "varchar"),
        ("joined", "uniform(min='2024-01-01', max='2024-06-30')", "timestamp"),
        ("renewed", "after(joined, 10 to 20 days)", "timestamp"),
    ]:
        gov.masking_rules[(1, name)] = (MaskingRule(MaskType.fake, fake=decl), dtype)
    stage2._bind_fakes(gov)
    governed = apply_governance("SELECT id, email, joined, renewed FROM public.people", gov)
    # The pg engine's physical transpile (PgBackend.transpile_physical).
    cur.execute(transpile(governed, "postgres", generated=False, json_build_object=True))
    rows = cur.fetchall()
    by_id = {r[0]: r[1] for r in rows}
    assert not set(by_id.values()) & {f"p{i}@real.example" for i in range(40)}
    assert by_id[1] == by_id[41] and len(set(by_id.values())) == 40
    for _id, _email, joined, renewed in rows:
        assert dt.datetime(2024, 1, 1) <= joined <= dt.datetime(2024, 6, 30)
        assert dt.timedelta(days=10) <= renewed - joined <= dt.timedelta(days=20)


def test_the_key_never_reaches_the_server_log(pg, key):
    _, name = pg
    log = subprocess.run(["docker", "logs", name], capture_output=True, text=True).stderr
    assert log, "the server's log was not read"
    assert key[0].hex() not in log and key[0].hex().upper() not in log


def test_postgres_digests_spaced_and_reordered_json_as_the_minified_text(pg, key):
    """REQ-2279: text, json and jsonb, spaced or reordered, digest as the canonical text."""
    con, _ = pg
    value, _dir = key
    fp = fingerprint(value)
    minified = '{"age":30,"email":"ann@example.com","tags":["a","b"]}'
    stored = (
        minified,
        '{ "age" : 30 ,\n  "email" : "ann@example.com", "tags" : [ "a", "b" ] }',
        '{"tags": ["a", "b"], "email": "ann@example.com", "age": 3.0e1}',
    )
    for text in stored:
        for type_ in ("text", "json", "jsonb"):
            sql = f"SELECT provisa_json_text(%s::{type_}), provisa_digest(%s, provisa_json_text(%s::{type_}))"
            cur = con.cursor()
            cur.execute(sql, (text, fp, text))
            assert cur.fetchone() == (minified, digest(value, minified)), (type_, text)
    assert _one(con, "SELECT provisa_json_text(NULL::jsonb)") is None
