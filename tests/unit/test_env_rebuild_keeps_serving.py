# Copyright (c) 2026 Kenneth Stott
# Canary: b8131b1f-c462-490e-a2aa-86cde2a35b57
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Test (synthetic) environment's runtime is built again once its sources are bound to its
generated store (REQ-1942, REQ-2006), and the environment stays served while it is.

A template's environment (the testdata demo's ``dev``) was dropped from the registry first and
built after: every piece of work bound to it in between -- the detached wiring and passes of the
runtime it replaced, a peer's request -- was refused with "RuntimeNotBuilt: no runtime built for
environment 'dev' of org 'sbxtpltestdata'; ensure_org_runtime must build it before the environment
is bound". The rebuild is in place (OrgRegistry.rebuild): the runtime it replaces serves until the
new one is registered.

Each test runs work bound to the environment while its new runtime is being built, against the
real registry."""

# Requirements: REQ-1942, REQ-2006

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

from provisa.api.org_runtime import OrgRegistry, OrgRuntime, runtime_key
from provisa.core.request_context import set_current_env, set_current_org

_TEMPLATE = "sbxtpltestdata"
_ENV = "dev"


class _Db:
    def __init__(self, name: str) -> None:
        self.name = name

    @asynccontextmanager
    async def acquire(self):
        yield SimpleNamespace(execute_core=None)


def _runtime(name: str) -> OrgRuntime:
    runtime = OrgRuntime(org_id=_TEMPLATE, env=_ENV)
    runtime.model_db = _Db(name)
    return runtime


def _served_while_rebuilt(monkeypatch) -> tuple[list[str], OrgRegistry]:
    """The registry holding the environment's runtime, and what work bound to the environment is
    served while its runtime is built again: the model store's name, or the refusal."""
    from provisa.api import app, redaction_load

    registry = OrgRegistry()
    registry.set(runtime_key(_TEMPLATE, _ENV), _runtime("replaced"))
    monkeypatch.setattr(app.state, "org_registry", registry)
    seen: list[str] = []

    async def _nothing(*args, **kwargs):
        return None

    async def _peer() -> None:
        set_current_org(_TEMPLATE)
        set_current_env(_ENV)
        try:
            seen.append(app.state.model_db.name)
        except RuntimeError as refused:
            seen.append(f"{type(refused).__name__}: {refused}")

    async def _build(org_id, env, *, model_cloned=False):
        # Work bound to the environment, on a task of its own, while the new runtime is built.
        await asyncio.create_task(_peer())
        return _runtime("rebuilt")

    monkeypatch.setattr(app, "ensure_org_encryption", _nothing)
    monkeypatch.setattr(redaction_load, "ensure_loaded", _nothing)
    monkeypatch.setattr(app, "build_on_its_lane", _build)
    return seen, registry


def test_a_generated_environment_stays_served_while_its_runtime_is_built_again(monkeypatch):
    """env_model._generate: its sources bound, its runtime is built again."""
    from provisa.api import app
    from provisa.core import env_store
    from provisa.synthetic import datasets, env_model, run

    seen, registry = _served_while_rebuilt(monkeypatch)
    statuses: list[tuple] = []

    async def _nothing(*args, **kwargs):
        return None

    async def _status(admin, org_id, env, **kwargs):
        statuses.append((kwargs["data_status"], kwargs["data_error"]))

    async def _generate(state, dataset_id, *, bind):
        await bind()

    monkeypatch.setattr(run, "check_closure_of", _nothing)
    monkeypatch.setattr(run, "generate", _generate)
    monkeypatch.setattr(datasets, "define", _nothing)
    monkeypatch.setattr(env_model, "bind_generated", _nothing)
    monkeypatch.setattr(env_model, "record_generation", _nothing)
    monkeypatch.setattr(env_store, "set_data", _status)

    asyncio.run(
        env_model._generate(  # noqa: SLF001 -- the generation itself
            app.state,
            org_id=_TEMPLATE,
            env=_ENV,
            runs={},
            seed=0,
            scale=1.0,
            generated_rows=0,
        )
    )

    assert seen == ["replaced"]
    assert statuses == [("ready", None)]
    assert registry.get(runtime_key(_TEMPLATE, _ENV)).model_db.name == "rebuilt"


def test_a_landed_environment_stays_served_while_its_runtime_is_built_again(monkeypatch):
    """demo_synthetic._land: a template's environment adopted from its demo's seed."""
    from provisa.api import demo_synthetic
    from provisa.federation import materialize_broker
    from provisa.synthetic import env_model

    seen, registry = _served_while_rebuilt(monkeypatch)

    class _Conn:
        @asynccontextmanager
        async def transaction(self):
            yield

        async def execute_core(self, stmt):
            return SimpleNamespace(fetchall=lambda: [])

        async def execute_core_many(self, stmt, rows):
            return None

    class _Landing:
        @asynccontextmanager
        async def acquire(self):
            yield _Conn()

    async def _model_db(org_id, env, *, cloned=False):
        return _Landing()

    async def _nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(materialize_broker, "copy_schema", lambda *args: None)
    monkeypatch.setattr("provisa.api.demo_replicas._store_path", lambda org: f"/stores/{org}")
    monkeypatch.setattr(demo_synthetic, "_model_db", _model_db)
    monkeypatch.setattr(demo_synthetic, "_admin", object)
    monkeypatch.setattr(env_model, "bind_generated", _nothing)
    monkeypatch.setattr("provisa.core.env_store.set_data", _nothing)
    records = {table.name: [] for table in demo_synthetic._record_tables()}

    asyncio.run(demo_synthetic._land(_TEMPLATE, _ENV, "/s", "from", records, cloned=True))

    assert seen == ["replaced"]
    assert registry.get(runtime_key(_TEMPLATE, _ENV)).model_db.name == "rebuilt"
