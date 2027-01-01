# Copyright (c) 2026 Kenneth Stott
# Canary: c3a8f94e-7b21-4f69-a81d-3e56d7c90b4a
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2267: a config-declared graphql_remote (or openapi/odata) source that arrives at startup
without ``code: {kind: builtin}`` must be saved the same way the admin save does it — its builtin
code written, its code kind recorded — before the attach path prepares it.

Before the first fix the startup crashed with:
    BundleRefused: a graphql_remote source's code is builtin, written when it is saved, not None

because ``attach._prepare_dev`` started processing ATTACHED_CODE_TYPES (which now includes
graphql_remote) and reached ``_builtin_config``, which requires ``code.kind == 'builtin'``.

After the first fix, ``attach._prepare_dev`` calls ``builtin.write`` for every BUILTIN_TYPES source
in ``runtime_sources`` whose mapping has no ``code`` key, the same path the admin save uses,
before ``prepare_code`` reads the mapping.  The updated mapping is also persisted to the
model store so the next restart skips the write.

The second fix (this file's lower section) addresses a follow-on case: the builtin write itself
fails because the source's remote host is not yet reachable at boot (name resolution fails).
Before this fix the whole server startup aborted with the BundleRefused from the unreachable
host.  After the fix ``_prepare_dev`` catches the BundleRefused for that source, logs it by name,
and continues — the source is unavailable until the next schema build retries it."""

# Requirements: REQ-2267
from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from provisa.codesource import attach, pgwire_sidecar, source as code_source
from provisa.codesource.bundle import BundleRefused
from provisa.core.models import GraphQLRemoteConfig
from provisa.federation import codehost_connectors
from provisa.federation.codehost_connectors import DuckDBCodeHostConnector
from tests.unit.test_builtin_code_source_create import saving  # noqa: F401 -- fixture
from tests.unit.test_graphql_code_source import (
    remote,  # noqa: F401 -- fixture
)

pytestmark = pytest.mark.unit


# -- RED: prepare raises BundleRefused for a config-declared mapping with no code ----------------


async def test_config_declared_mapping_without_code_raises_bundle_refused(saving, remote):  # noqa: F811
    """A graphql_remote source declared in config has no ``code`` key.
    Calling ``code_source.prepare`` directly raises BundleRefused — this is the startup crash."""
    mapping: dict = {"namespace": ""}
    with pytest.raises(BundleRefused, match="not None"):
        await code_source.prepare("gql-src", "graphql_remote", mapping, saving.ctx)


# -- GREEN: the startup seed writes the code and prepare succeeds --------------------------------


async def test_startup_seed_writes_config_declared_graphql_remote_before_prepare(saving, remote):  # noqa: F811
    """A config-declared graphql_remote source is written at startup via the same path the admin
    save uses, then prepared successfully as a built-in code source (REQ-2267)."""
    from provisa.codesource.attach import seed_config_declared_builtin

    mapping: dict = {"namespace": ""}
    await seed_config_declared_builtin(
        "gql-src",
        "graphql_remote",
        mapping,
        remote.url,
        saving.ctx,
        GraphQLRemoteConfig(),
        base_url=None,
    )
    assert mapping["code"] == {"kind": "builtin"}
    assert "content_hash" in mapping
    ready = await code_source.prepare("gql-src", "graphql_remote", mapping, saving.ctx)
    assert ready.manifest.export("authors") is not None


async def test_startup_seed_idempotent_when_code_already_written(saving, remote):  # noqa: F811
    """A source whose mapping already has ``code: {kind: builtin}`` is not re-written."""
    from provisa.codesource.attach import seed_config_declared_builtin

    # First write via the admin-equivalent path:
    mapping: dict = {"namespace": ""}
    await seed_config_declared_builtin(
        "gql-src",
        "graphql_remote",
        mapping,
        remote.url,
        saving.ctx,
        GraphQLRemoteConfig(),
        base_url=None,
    )
    first_hash = mapping["content_hash"]

    # A second call (simulating a hot-reload) must not error and must leave the mapping intact.
    code_source.forget("gql-src")
    await seed_config_declared_builtin(
        "gql-src",
        "graphql_remote",
        mapping,
        remote.url,
        saving.ctx,
        GraphQLRemoteConfig(),
        base_url=None,
    )
    # The mapping still has code: builtin and the same hash (code didn't change).
    assert mapping["code"] == {"kind": "builtin"}
    assert mapping["content_hash"] == first_hash


# -- Unreachable built-in source at startup must not stop the server (second fix) ----------------


@pytest.fixture
def _dev_state(saving, monkeypatch):  # noqa: F811
    """A minimal state with one config-declared graphql_remote source (no code key) and a
    DuckDB code-host connector; isolated from global sidecar and DEV registries."""
    monkeypatch.setattr(codehost_connectors, "_DEV", {})
    monkeypatch.setattr(pgwire_sidecar, "_listeners", {})
    monkeypatch.setattr(pgwire_sidecar, "_sidecars", {})
    monkeypatch.setattr("provisa.core.request_context.require_current_org", lambda: "acme")
    connector = DuckDBCodeHostConnector("graphql_remote")
    state = SimpleNamespace(
        runtime_sources={
            "gql-src": {
                "type": "graphql_remote",
                "mapping": {},
                "path": "http://graphql-demo:4000/graphql",
                "base_url": None,
            }
        },
        federation_engine=SimpleNamespace(
            engine=SimpleNamespace(scan_connectors={"graphql_remote": connector})
        ),
        tables=[
            {
                "source_id": "gql-src",
                "schema_name": "graphql_remote",
                "table_name": "users",
                "id": 1,
                "cache_ttl": None,
                "columns": [],
            }
        ],
        model_db=None,
        config=SimpleNamespace(graphql_remote=GraphQLRemoteConfig()),
    )
    return SimpleNamespace(state=state, connector=connector)


async def _fail_seed(source_id, source_type, mapping, path, ctx, limits, *, base_url):
    raise BundleRefused(
        "introspect_failed",
        f"source {source_id}: its built-in code could not be written: "
        "[Errno -3] Temporary failure in name resolution",
        source=source_id,
    )


# -- RED: seed raises BundleRefused when the remote host is unreachable ----------------------


async def test_seed_raises_bundle_refused_when_introspection_fails(saving, monkeypatch):  # noqa: F811
    """RED (root cause): seed_config_declared_builtin raises BundleRefused when the remote's
    introspection fails — this is what propagated uncaught before the fix and crashed startup."""
    from provisa.codesource.attach import seed_config_declared_builtin
    from provisa.graphql_remote import introspect as gql_introspect

    async def _dns_fail(url, config):
        raise OSError(-3, "Temporary failure in name resolution")

    monkeypatch.setattr(gql_introspect, "introspect_schema", _dns_fail)

    mapping: dict = {}
    with pytest.raises(BundleRefused, match="name resolution"):
        await seed_config_declared_builtin(
            "gql-src",
            "graphql_remote",
            mapping,
            "http://graphql-demo:4000/graphql",
            saving.ctx,
            GraphQLRemoteConfig(),
            base_url=None,
        )


# -- GREEN: after the fix, the server starts and the source is logged unavailable by name -------


async def test_prepare_dev_skips_unreachable_builtin_and_logs_warning(
    _dev_state, monkeypatch, caplog
):
    """An unreachable built-in source does not crash _prepare_dev: it is logged by source name
    and skipped; the connector receives no entry for it."""
    monkeypatch.setattr(attach, "seed_config_declared_builtin", _fail_seed)

    with caplog.at_level(logging.WARNING, logger="provisa.codesource.attach"):
        await attach._prepare_dev(_dev_state.state)  # must not raise

    assert "gql-src" in caplog.text
    assert not _dev_state.connector.dev_ready("gql-src")


async def test_prepare_dev_serves_source_on_retry_when_remote_answers(
    _dev_state,
    remote,  # noqa: F811
    monkeypatch,
):
    """After an unreachable seed failure, a subsequent _prepare_dev with the remote up
    writes the code and names the source to the connector."""
    # Capture the real function before monkeypatching so the closure can call it.
    from provisa.codesource.attach import seed_config_declared_builtin as _real_seed

    call_count = [0]

    async def _seed_on_retry(
        source_id, source_type, mapping, path, ctx, limits, *, base_url, reached
    ):
        call_count[0] += 1
        if call_count[0] == 1:
            raise BundleRefused("introspect_failed", "DNS failed", source=source_id)
        # Second call: seed succeeds — write builtin code from the real remote fixture.
        await _real_seed(
            source_id, source_type, mapping, remote.url, ctx, limits, base_url=base_url
        )

    monkeypatch.setattr(attach, "seed_config_declared_builtin", _seed_on_retry)
    state = _dev_state.state

    # First call: remote unreachable, source skipped.
    await attach._prepare_dev(state)
    assert not _dev_state.connector.dev_ready("gql-src")

    # Second call: remote answers, source is written and named to the connector.
    code_source.forget("gql-src")
    state.runtime_sources["gql-src"]["mapping"] = {}  # reset: no code key yet
    await attach._prepare_dev(state)
    assert _dev_state.connector.dev_ready("gql-src")
