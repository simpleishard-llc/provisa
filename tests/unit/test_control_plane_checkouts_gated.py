# Copyright (c) 2026 Kenneth Stott
# Canary: 7983ed51-5a29-476c-8469-9c288fdd922f
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1900, REQ-2006: no control-plane checkout bypasses the pool gate.

The gate in ``provisa.core.database`` counts the shared engine's connections; a checkout taken
from the engine directly (``engine.begin()`` / ``engine.connect()``) is not counted, so the gate
admits a borrower the pool cannot serve and it fails with SQLAlchemy's "QueuePool limit ...
timeout" in place of ``PoolBusy``. Every such call outside the gate module is either gated
(``bounded_connection``, ``Database.acquire``, ``Connection.run_sync``) or listed below with the
reason its engine is not a shared control-plane pool.
"""

# Requirements: REQ-1900, REQ-2006

from __future__ import annotations

import ast
import re
from pathlib import Path

PROVISA = Path(__file__).resolve().parents[2] / "provisa"
GATE_MODULE = "core/database.py"
_CHECKOUTS = {"begin", "connect", "raw_connection"}
_ENGINE = re.compile(r"(^|[._])engine$", re.IGNORECASE)

_OWN_ENGINE = "an engine this function creates and disposes itself, not a shared pool"
_LOCK_SESSION = (
    "control_plane_lock_engine: a NullPool engine of its own for a session advisory lock"
)

_SOURCE = "a data source's engine, not the control plane"
_SINGLESTORE = "the SingleStore federation engine, not the control plane"
_PLACED = (
    "the federation engine's own store, or commit_in_store's engine of its own, "
    "not the control plane"
)
_OPS = "the ops telemetry store's engine, not the control plane"

# (path under provisa/, innermost enclosing function, receiver) -> why it is not a gated checkout.
ALLOWED: dict[tuple[str, str, str], str] = {
    ("api_source/engine_cache.py", "_create_and_insert_directly_against_store", "engine"): (
        _OWN_ENGINE
    ),
    ("api_source/engine_cache.py", "_create_schema_directly_against_store", "engine"): (
        _OWN_ENGINE
    ),
    ("api/demo_template_prepare.py", "_region_databases", "engine"): _OWN_ENGINE,
    ("api_source/oauth_store.py", "try_acquire", "self._engine"): _LOCK_SESSION,
    ("cli.py", "_control_plane_drift", "engine"): _OWN_ENGINE,
    ("core/region_purge.py", "_require_reachable", "engine"): _OWN_ENGINE,
    ("core/region_purge.py", "_drop_attached", "engine"): _OWN_ENGINE,
    ("core/region_purge.py", "_drop_schemas", "engine"): _OWN_ENGINE,
    ("executor/drivers/sqlalchemy_driver.py", "_sqlite_write", "engine"): _SOURCE,
    ("executor/drivers/sqlalchemy_driver.py", "_transaction", "engine"): _SOURCE,
    ("executor/drivers/sqlalchemy_driver.py", "__init__", "engine"): _SOURCE,
    ("executor/drivers/sqlalchemy_driver.py", "sqlite_file", "engine"): _SOURCE,
    ("federation/placed_rows.py", "commit_together", "sa_engine"): _PLACED,
    ("federation/replica_locks.py", "__init__", "self._engine"): _LOCK_SESSION,
    ("federation/singlestore_kafka.py", "ensure", "sa_engine"): _SINGLESTORE,
    ("federation/singlestore_kafka.py", "new_batches", "sa_engine"): _SINGLESTORE,
    ("federation/singlestore_kafka.py", "sweep", "sa_engine"): _SINGLESTORE,
    ("observability/ops_schema.py", "ensure_tables", "engine"): _OPS,
    ("observability/otlp2sql.py", "_prune_trace_details", "_engine"): _OPS,
    ("observability/otlp2sql.py", "_insert", "_engine"): _OPS,
    ("profiler/carry.py", "export_runs", "engine"): _OWN_ENGINE,
    ("term_finding/carry.py", "export_scans", "engine"): _OWN_ENGINE,
    ("scheduler/holder.py", "_holds_locked", "self._engine"): _LOCK_SESSION,
}


class _Checkouts(ast.NodeVisitor):
    """Every ``<engine>.begin()`` / ``.connect()`` / ``.raw_connection()`` call, keyed by the
    innermost function it is in (``<module>`` outside any)."""

    def __init__(self, rel: str) -> None:
        self.rel = rel
        self.scope = ["<module>"]
        self.found: set[tuple[str, str, str]] = set()

    def _function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    visit_FunctionDef = _function
    visit_AsyncFunctionDef = _function

    def visit_Call(self, node: ast.Call) -> None:
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr in _CHECKOUTS
            and not node.args
            and _ENGINE.search(receiver := ast.unparse(node.func.value))
        ):
            self.found.add((self.rel, self.scope[-1], receiver))
        self.generic_visit(node)


def _engine_checkouts() -> set[tuple[str, str, str]]:
    found: set[tuple[str, str, str]] = set()
    for path in sorted(PROVISA.rglob("*.py")):
        rel = path.relative_to(PROVISA).as_posix()
        if rel == GATE_MODULE:
            continue
        visitor = _Checkouts(rel)
        visitor.visit(ast.parse(path.read_text(), filename=str(path)))
        found |= visitor.found
    return found


def test_no_engine_checkout_skips_the_pool_gate() -> None:
    found = _engine_checkouts()
    ungated = sorted(found - ALLOWED.keys())
    assert not ungated, (
        "a checkout from an engine outside provisa/core/database.py: take it through "
        "bounded_connection or Database.acquire, reuse the held Connection (run_sync), or list it "
        f"in ALLOWED with the reason its engine is not a shared control-plane pool: {ungated}"
    )


def test_every_allowed_checkout_still_exists() -> None:
    stale = sorted(ALLOWED.keys() - _engine_checkouts())
    assert not stale, f"ALLOWED names checkouts that are gone; remove them: {stale}"
