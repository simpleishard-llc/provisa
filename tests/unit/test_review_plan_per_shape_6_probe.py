# Copyright (c) 2026 Kenneth Stott
# Canary: 3bd5d7a4-8239-4ca8-ab65-aae638f8f26b
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Review probe (review-plan-per-shape-6, REQ-1877): before the DuckDB runtime is built,
``statement_shape._store_scheme`` asks the engine for its store (``materialize_store``). The
DuckDB engine as it is built, with no store pinned or configured, declares the embedded DuckDB
file of the bound org (``_embedded_duckdb_materialize_default``), so the default demo's engine
answers, raises nothing, and binds a date on (duckdb, duckdb) and (duckdb, postgresql). With no
org bound the same read raises the unbound-org error, which the tree path (``lifted_tree``)
raises to its caller, and so does the text path's ``ShapeRequest.answer``, from the request that
reads the statement's values (the last test)."""

# Requirements: REQ-1877

from __future__ import annotations

import pytest

from provisa.compiler.result_shape import registered_type
from provisa.federation.engine import build_engine
from provisa.federation.runtime import EngineRuntime
from provisa.pgwire import statement_shape
from tests.unit.test_cypher_kept_plan import _graph_sessions, _no_rebuild  # noqa: F401
from tests.unit.test_cypher_statement_shape import SURFACES, pipe  # noqa: F401


@pytest.fixture
def default_duckdb(monkeypatch):
    """The DuckDB engine as a clean install builds it: no store pinned or configured, the bound
    org's runtime built with no store of its own."""
    import provisa.api.app as appmod
    from provisa.api.org_runtime import OrgRuntime
    from provisa.core.request_context import current_org
    from provisa.federation import engine as engines

    monkeypatch.delenv("PROVISA_MATERIALIZE_URL", raising=False)
    monkeypatch.setattr(engines, "configured_materialize_url", lambda: None)
    org = current_org.get()
    if org is not None:
        monkeypatch.setitem(appmod.state.org_registry._runtimes, org, OrgRuntime(org_id=org))
    return EngineRuntime(build_engine("duckdb"), None)


@pytest.mark.parametrize("platform", ["duckdb", "postgresql"])
def test_the_default_duckdb_engine_binds_a_date_with_no_store_configured(default_duckdb, platform):
    assert default_duckdb.engine.backend._runtime is None  # not built yet
    assert default_duckdb.engine.materialize_store().startswith("duckdb:///")
    operand = statement_shape._operand_of(registered_type("date", None), platform, default_duckdb)
    assert operand is not None and operand.kind == "date"


@pytest.mark.unbound
def test_with_no_org_bound_the_store_read_raises(default_duckdb):
    with pytest.raises(RuntimeError, match="No active org bound"):
        statement_shape._operand_of(registered_type("date", None), "duckdb", default_duckdb)


class _StoreUnresolved(RuntimeError):
    """What the engine's store read raises in the probe below: any error of ``materialize_store``
    (an unbound org, ``OrgFolderUnavailable``, a refused store)."""


def _unresolved() -> str:
    raise _StoreUnresolved("store not resolved")


@pytest.fixture
def unresolved_store(pipe):  # noqa: F811
    """The pipeline's engine as a DuckDB engine whose runtime is not built and whose store read
    fails."""
    from types import SimpleNamespace

    pipe.state.federation_engine = SimpleNamespace(
        dialect="duckdb",
        name="duckdb",
        engine=SimpleNamespace(
            backend=SimpleNamespace(engine_kind="duckdb", _runtime=None),
            materialize_store=_unresolved,
        ),
        connector_pushdown=pipe.state.federation_engine.connector_pushdown,
    )
    return pipe


@SURFACES
async def test_a_store_that_cannot_be_read_fails_the_cypher_request(unresolved_store, send):
    """``ShapeRequest._lifts`` raises the store read's own error, as SPARQL's tree path
    (``_by_tree_shape._read``) does; the shape is never kept per text for it."""
    query = "MATCH (o:Orders) WHERE o.placed = '2024-01-0{}' RETURN o.id"
    # The first request of a shape is planned on its own text and never reads the store.
    await send(unresolved_store, query.format(1), {})
    [(answered, params)] = unresolved_store.governed
    assert "'2024-01-01'" in answered and not params
    for value in (2, 3):
        with pytest.raises(_StoreUnresolved):
            await send(unresolved_store, query.format(value), {})
    assert len(unresolved_store.governed) == 1  # neither was answered on its own text
