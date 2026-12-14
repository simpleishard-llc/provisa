# Copyright (c) 2026 Kenneth Stott
# Canary: ab91a26f-9b4d-4ecd-b566-c66a7ab15dcd
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A refused statement names the same table pairs, in the order the statement has them, on every
run and worker (REQ-603): never by where its tree lies in memory or how the process hashes names."""

# Requirements: REQ-603

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
from pathlib import Path

import sqlglot
from sqlglot import exp

from provisa.compiler.join_guard import unrelated_tables
from provisa.compiler.view_expand import VIEW_MARK

_REPO = Path(__file__).resolve().parents[2]
_IDS = {"a": 1, "b": 2, "c": 3, "d": 4, "v": 5}
_NAMES = {table_id: name for name, table_id in _IDS.items()}
_VIEW = f'(SELECT * FROM (SELECT k, n FROM c UNION ALL SELECT k, n FROM b) AS "{VIEW_MARK}v")'
#: a and b are related on k, and no other two tables on anything; d is keyed on k and n.
_REGISTERED = {(1, 2, "k", "k"), (2, 1, "k", "k")}

#: Each statement, and the pairs its refusal names in the order it names them: the conditions it
#: writes, then the tables it combines with nothing.
_STATEMENTS: dict[str, list[str]] = {
    "SELECT 1 FROM d, c, b, a": ["c-d no_condition"],
    "SELECT 1 FROM b, d, a, c": ["b-d no_condition"],
    "SELECT 1 FROM c, a JOIN b ON a.k = b.k, d": ["a-c no_condition"],
    "WITH w AS (SELECT k FROM d), x AS (SELECT k FROM b) SELECT 1 FROM a, x, w": [
        "b-d no_condition"
    ],
    "SELECT 1 FROM c WHERE EXISTS (SELECT 1 FROM d, a) AND EXISTS (SELECT 1 FROM b, c AS e)": [
        "a-d no_condition",
        "b-c no_condition",
    ],
    "SELECT 1 FROM (SELECT k FROM d UNION ALL SELECT k FROM c UNION ALL SELECT k FROM a) u, b": [
        "b-d no_condition",
        "b-c no_condition",
        "a-b no_condition",
    ],
    "SELECT 1 FROM (SELECT k FROM d UNION ALL SELECT k FROM c UNION ALL SELECT k FROM a) u "
    "JOIN b ON u.k = b.n": ["b-d unregistered", "b-c unregistered", "a-b unregistered"],
    "SELECT 1 FROM d JOIN c ON d.n = c.n JOIN b ON c.k = b.k JOIN a ON a.n = d.k": [
        "c-d unregistered",
        "a-d unregistered",
        "b-c unregistered",
    ],
    "SELECT 1 FROM d AS x JOIN d AS y ON x.k = y.k, b JOIN c ON b.n < c.n": [
        "d-d unregistered",
        "b-c not_equality",
    ],
    f"SELECT 1 FROM {_VIEW} AS m JOIN d ON m.k = d.k, a": [
        "c-d unregistered",
        "b-d unregistered",
        "d-v no_condition",
    ],
}


def _scattered(seed: int) -> list[exp.Table]:
    """The heap with free places all over it, so the nodes of a tree parsed next lie in memory in
    no order of theirs; what is kept must outlive that parse."""
    nodes = [exp.Table(this=exp.to_identifier("t")) for _ in range(5000)]
    random.Random(seed).shuffle(nodes)
    return nodes[:2500]


def _named(seed: int) -> list[list[str]]:
    """Each of the statements' refusals, as this process names them."""
    out: list[list[str]] = []
    for sql in _STATEMENTS:
        kept = _scattered(seed)
        tree = sqlglot.parse_one(sql, read="postgres")
        found = unrelated_tables(
            tree,
            resolve_table_id=lambda t: _IDS.get(t.name),
            columns_of=lambda _table_id: {"k", "n"},
            registered=_REGISTERED,
            exempt_table=lambda _table_id: False,
            same_remote_source=lambda _a, _b: False,
            primary_keys={4: frozenset({"k", "n"})},
        )
        del kept
        out.append([f"{_NAMES[f.left_table]}-{_NAMES[f.right_table]} {f.reason}" for f in found])
    return out


def test_every_process_names_a_refusals_pairs_the_same_in_the_statements_order():
    """Six workers, each with its own hash seed and its own free places in memory."""
    said = (
        "import json, sys; from tests.unit.test_join_refusal_names_stable import _named; "
        "print(json.dumps(_named(int(sys.argv[1]))))"
    )
    workers = [
        subprocess.run(
            [sys.executable, "-c", said, str(seed)],
            cwd=_REPO,
            env={**os.environ, "PYTHONHASHSEED": str(seed)},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in range(6)
    ]
    for seed, worker in enumerate(workers):
        assert dict(zip(_STATEMENTS, json.loads(worker), strict=True)) == _STATEMENTS, seed
