# Copyright (c) 2026 Kenneth Stott
# Canary: 82d87d2f-c712-418f-ac42-aa26ea3e0d6d
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-1619: the control plane starts whether or not a shard can be allocated, and (maintainer
2026-11-28) without waiting for one at all.

The shared engine scales to zero, so every cold start asks the cluster for a brand-new node. When it
cannot supply one — quota, capacity — the wake raises, and boot used to carry that failure all the
way out of ``lifespan``: ``Application startup failed. Exiting.`` and a 503 on every page, including
sign-in, org administration and the metadata surfaces, none of which touch the engine.

The recovery already exists on the query path (REQ-1448): ``ensure_engine_awake`` wakes the shard and
``restore_shared_terminal`` rebuilds the terminal on whatever coordinator it lands on. So boot skips
its engine phase and leaves the default runtime's generation unstamped, which that comparison reads
as "restarted" — the first query does the wake and the restore.
"""

import inspect

import pytest

from provisa.core.config_loader import parse_config_dict

from provisa.api import app as app_module
from provisa.api import app_loaders, startup_seed


def test_the_boot_starts_the_wake_and_does_not_wait_for_it():
    """Maintainer 2026-11-28 ("wake trino async"): the boot starts the shard's converge in the
    background and goes on deferred, wherever engines are provisioned. A wake that cannot be
    allocated is therefore no longer the boot's failure at all; it is logged by the background
    runner and the first query wakes the shard (REQ-1619)."""
    src = inspect.getsource(app_module._load_and_build)
    assert "converge_boot_shard()" not in src
    assert "K8sProvisioningError" not in src
    guard = src.index("if provisioning_available():")
    branch = src[guard : src.index('_mark("engine-wake")')]
    assert "start_boot_wake()" in branch
    assert "engine_deferred = True" in branch
    assert "await" not in branch


def test_the_lifespan_finishes_the_wake_in_the_background_before_serving():
    """The converge's restore of the shared terminal is started by the lifespan once its own
    phases are done, before any server starts: a query arriving after that waits on the same wake
    (engine_wake.ensure_engine_awake)."""
    src = inspect.getsource(app_module.lifespan)
    finish = src.index("finish_boot_wake(state, record_endpoint=not _applied_elsewhere)")
    assert src.index("await _start_servers(_log)") > finish
    assert "await finish_boot_wake" not in src


def test_every_engine_step_of_the_boot_is_behind_the_flag():
    """A guard on the wake alone moves the crash rather than removing it: the seed reads the
    coordinator's address, the terminal dials it, provision_infra sets up over it, and
    attach_store_sources issues catalogs on it (REQ-1919: the seed itself issues none). Each is
    skipped by the same flag the wake failure sets."""
    src = inspect.getsource(app_module._load_and_build)
    assert "_seed_built_in_sources(\n            pg_host" in src
    assert "engine_addressable=not engine_deferred" in src
    assert (
        "_apply_server_and_engine_config(\n"
        "        raw_config, connect_engine=not engine_deferred, provision_engine=apply\n"
        "    )"
    ) in src
    assert "if not engine_deferred:\n        await state.federation_engine.provision_infra()" in src
    assert "if apply and not engine_deferred:" in src
    assert src.index("attach_store_sources(") > src.index("if apply and not engine_deferred:")
    # The landed tables' DDL is issued on the coordinator; restore_shared_terminal reconciles them.
    reconcile = src.index("reconcile_landed_tables()")
    assert src.rindex("if not engine_deferred:", 0, reconcile) > src.index(
        "_bind_region_stores(state.org_id"
    )


def test_the_generation_is_left_unstamped_so_the_restore_runs():
    """The boot never stamps the default runtime's generation: stamping it before the shard served
    would tell the query path the terminal is current on a coordinator that was never connected,
    and the restore would never run. The restore stamps it (engine_wake.restore_shared_terminal)."""
    src = inspect.getsource(app_module._load_and_build)
    assert "engine_generation = _boot_generation" not in src
    assert "state._default_runtime().shard = boot_shard()" in src


def test_the_settings_are_applied_without_connecting_the_terminal(monkeypatch):
    """The server config is not engine state: hostname, limits and security mode are read by every
    non-engine surface, so they are applied on the deferred path too."""
    from provisa.core.request_context import reset_current_org, set_current_org

    # The boot applies the config with the deployment's own org bound (REQ-1266).
    token = set_current_org(app_module.state.org_id)
    try:
        calls: list[str] = []

        class _Engine:
            def provision(self, _views):
                calls.append("provision")

            def configure_session(self, _cfg):
                calls.append("configure_session")

        monkeypatch.setattr(app_module.state, "federation_engine", _Engine())
        monkeypatch.delenv("PROVISA_HOSTNAME", raising=False)
        # Everything the call publishes is process-wide — the app state's settings and the limits
        # module the compiler reads the default row cap from — so it is put back when the test ends;
        # left in place, the row limit of 7 governed every later test in the same worker.
        from provisa.core import limits

        for attr in ("server_cfg", "security_high", "hostname", "server_limits"):
            monkeypatch.setattr(app_module.state, attr, getattr(app_module.state, attr))
        monkeypatch.setattr(limits, "_server_limits", limits.server_limits())
        # REQ-1913: applying the server config also installs the encryption provider and selects the
        # secrets service (a stored secret setting is read as the restart settings are fixed).
        from provisa.core import secrets_runtime
        from provisa.encryption import runtime as encryption_runtime

        monkeypatch.setattr(encryption_runtime, "_service", encryption_runtime._service)
        monkeypatch.setattr(secrets_runtime, "_selected", secrets_runtime._selected)
        monkeypatch.setattr(secrets_runtime, "_backend", secrets_runtime._backend)
        monkeypatch.delenv("PROVISA_DEFAULT_ROW_LIMIT", raising=False)

        app_loaders._apply_server_and_engine_config(
            {"server": {"hostname": "example.test", "limits": {"default_row_limit": 7}}},
            connect_engine=False,
        )

        assert calls == []
        assert app_module.state.hostname == "example.test"
        assert app_module.state.server_limits["default_row_limit"] == 7
    finally:
        monkeypatch.undo()  # routed attributes are put back while the org is still bound
        reset_current_org(token)


def test_the_seed_asks_for_an_address_only_when_there_is_one():
    """``configured_engine_endpoint`` RAISES on a shard that has not been woken — a guessed address
    is an engine nothing can reach (REQ-1448) — so the deferred boot must not call it at all."""
    src = inspect.getsource(startup_seed._seed_built_in_sources)
    assert "configured_engine_endpoint() if engine_addressable else None" in src
    # The otel row's host/port are the only thing that reads it, and a column the boot cannot
    # supply is not a column it may name in the update list.
    # (is_system is written by the seed itself, so it is always in the row and always updated.)
    assert "*(c for c in _DERIVED_FROM_DEPLOYMENT if c in _otel_row)" in src


def test_the_seed_is_given_the_engine_whether_or_not_the_wake_is_deferred():
    """REQ-471: the seed settles each table's registered name from the configured engine. That
    engine is built (build_engine) before the boot reaches the seed, deferred or not, so a deferred
    boot hands the seed the same engine a live one does rather than none (r515-seed-rename-clash:
    a deferred demo boot stored animalBreed where a live one stored animal_breed)."""
    src = inspect.getsource(app_module._load_and_build)
    assert "_seed_engine = state.federation_engine\n" in src
    assert "None if engine_deferred" not in src


class _LiveTerminal:
    """The terminal a live boot has opened on the engine by the time it seeds."""

    connected = True


@pytest.mark.parametrize("kind", ["trino", "duckdb"])
def test_a_deferred_boot_settles_the_names_a_live_boot_does(kind):
    """REQ-471 with REQ-1619: the names a table is registered under depend on the engine's
    connectors, which are fixed when it is built and need no connection. A boot whose wake is
    deferred (the engine built, its terminal never opened) settles exactly the names a boot with a
    live engine settles: a table the engine cannot attach in place is named by apply_sql_name."""
    from provisa.core.config_loader import _settle_table_names
    from provisa.federation.engine import build_engine

    def declared():
        return parse_config_dict(
            {
                "sources": [
                    {"id": "pets", "type": "openapi", "base_url": "https://pets.example.test"}
                ],
                "domains": [{"id": "pets"}],
                "roles": [
                    {
                        "id": "keeper",
                        "description": "Test role.",
                        "capabilities": [],
                        "domain_access": ["pets"],
                    }
                ],
                "tables": [
                    {
                        "source_id": "pets",
                        "domain_id": "pets",
                        "schema": "public",
                        "table": "animalBreed",
                        "columns": [
                            {"name": "id", "visible_to": ["keeper"], "data_type": "integer"}
                        ],
                    }
                ],
                "relationships": [],
            }
        )

    deferred_config, live_config = declared(), declared()
    deferred = build_engine(kind)
    live = build_engine(kind)
    live._backend = _LiveTerminal()

    _settle_table_names(deferred, deferred_config)
    _settle_table_names(live, live_config)

    assert [t.table_name for t in deferred_config.tables] == ["animal_breed"]
    assert [t.table_name for t in live_config.tables] == ["animal_breed"]
