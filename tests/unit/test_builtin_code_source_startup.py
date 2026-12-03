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

Before this fix the startup crashed with:
    BundleRefused: a graphql_remote source's code is builtin, written when it is saved, not None

because ``attach._prepare_dev`` started processing ATTACHED_CODE_TYPES (which now includes
graphql_remote) and reached ``_builtin_config``, which requires ``code.kind == 'builtin'``.

After the fix, ``attach._prepare_dev`` calls ``builtin.write`` for every BUILTIN_TYPES source
in ``runtime_sources`` whose mapping has no ``code`` key, the same path the admin save uses,
before ``prepare_code`` reads the mapping.  The updated mapping is also persisted to the
model store so the next restart skips the write."""

# Requirements: REQ-2267
from __future__ import annotations

import pytest

from provisa.codesource import source as code_source
from provisa.codesource.bundle import BundleRefused
from provisa.core.models import GraphQLRemoteConfig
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
    )
    # The mapping still has code: builtin and the same hash (code didn't change).
    assert mapping["code"] == {"kind": "builtin"}
    assert mapping["content_hash"] == first_hash
