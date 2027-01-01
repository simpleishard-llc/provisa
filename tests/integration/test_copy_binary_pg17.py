# Copyright (c) 2026 Kenneth Stott
# Canary: d3b85f19-7a24-4ec6-9b70-e81c4f0a6d52
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""PostgreSQL 17's own ``COPY ... TO STDOUT (FORMAT binary)`` of every type pgwire writes, against
the encoder's (REQ-2498): postgres:17.11 starts here, answers each statement of copy_corpus, and
each CopyData message is held to the encoder's and to the recording the unit tests replay
(pg17_copy_answers.py). A difference writes the whole recording under results/, which CI uploads."""

# Requirements: REQ-2498

from __future__ import annotations

import os
import subprocess
import time
import uuid
from pathlib import Path
from pprint import pformat

import psycopg
import pyarrow as pa
import pytest

from tests.unit.pgwire_encoder.copy_corpus import COPIES, SESSION, Copy, encoded

pytestmark = [pytest.mark.integration]

_IMAGE = "postgres:17.11"
_READY_S = 120


def recording(answers: dict[str, list[str]]) -> str:
    """The text of pg17_copy_answers.py."""
    return f'''# Copyright (c) 2026 Kenneth Stott
# Canary: 60e2a9d4-b1f7-4358-8c0e-4fd97b3a1c86
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What postgres:17.11 answered for each COPY of copy_corpus: what each CopyData message carried, in
hex. Written by tests/integration/test_copy_binary_pg17.py, never by hand."""

# Requirements: REQ-2498
# fmt: off

from __future__ import annotations

RECORDED: dict[str, list[str]] = {pformat(answers, width=100, sort_dicts=False)}
'''


def copied(conn: psycopg.Connection, sql: str) -> list[bytes]:
    """What each CopyData message of a COPY's answer carries."""
    with conn.cursor() as cur, cur.copy(sql) as copy:  # type: ignore[arg-type]
        return [bytes(message) for message in copy]


@pytest.fixture(scope="module")
def postgres():
    name = f"pg17-copy-{uuid.uuid4().hex[:8]}"
    subprocess.run(
        ["docker", "run", "-d", "--name", name, "-e", "POSTGRES_PASSWORD=pg17", "-p",
         "127.0.0.1::5432", _IMAGE],
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    try:
        port = subprocess.run(
            ["docker", "port", name, "5432/tcp"], check=True, capture_output=True, text=True
        ).stdout.split(":")[-1].strip()  # fmt: skip
        deadline = time.monotonic() + _READY_S
        while True:
            try:
                conn = psycopg.connect(
                    f"postgresql://postgres:pg17@127.0.0.1:{port}/postgres", autocommit=True
                )
                break
            except psycopg.OperationalError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)
        with conn:
            for statement in SESSION:
                conn.execute(statement)  # type: ignore[arg-type]
            yield conn
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=False)


@pytest.mark.parametrize("name", COPIES)
def test_the_encoders_copy_is_postgresql_17s(postgres, name):
    copy = COPIES[name]
    assert encoded(copy, row_messages=True) == copied(postgres, copy.sql)


def test_a_pg_node_trees_copy_is_postgresql_17s(postgres):
    """PostgreSQL reads no text as a pg_node_tree, so one of the catalog's is copied."""
    postgres.execute("CREATE TABLE defaulted (a int DEFAULT 1)")
    where = "FROM pg_attrdef WHERE adrelid = 'defaulted'::regclass"
    (text,) = postgres.execute(f"SELECT adbin::text {where}").fetchone()
    batch = pa.RecordBatch.from_arrays([pa.array([text])], names=["adbin"])
    copy = Copy(
        f"COPY (SELECT adbin {where}) TO STDOUT (FORMAT binary)", batch, ["PG_NODE_TREE"], [[]]
    )
    assert encoded(copy, row_messages=True) == copied(postgres, copy.sql)


def test_the_recorded_copies_are_postgresql_17s(postgres):
    answers = {name: [m.hex() for m in copied(postgres, c.sql)] for name, c in COPIES.items()}
    from tests.unit.pgwire_encoder.pg17_copy_answers import RECORDED

    written = Path("results") / os.environ.get("LANE_SLUG", "") / "pg17_copy_answers.py"
    if answers != RECORDED:
        written.parent.mkdir(parents=True, exist_ok=True)
        written.write_text(recording(answers))
    assert answers == RECORDED, f"recorded answers differ: {written}"
