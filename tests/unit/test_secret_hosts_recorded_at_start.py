# Copyright (c) 2026 Kenneth Stott
# Canary: 3b9e5a71-d04c-4e2f-a8b6-61c7f2e90d54
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Secrets saved before hosts were kept are held to the hosts of their uses at the platform's start,
for every org and every environment it holds, read without building any runtime: no use of one goes
unchecked until its org's runtime is first built (REQ-2457)."""

# Requirements: REQ-2457

from __future__ import annotations

import pytest
from sqlalchemy import insert, update

from provisa.api.admin import _secret_hosts as sh
from provisa.core import schema_admin, schema_org, secrets_store
from provisa.core.secret_hosts import HeldElsewhere
from provisa.core.secrets_store import ORG_OWNER
from tests.unit.test_secret_hosts import ORG, A, B, admin, vault  # noqa: F401

OTHER = "beta"
C, ELSEWHERE = "warehouse.beta.example", "attacker.example"


@pytest.fixture
async def platform(control_plane, admin, monkeypatch):  # noqa: F811
    """Two orgs, the first with a second environment; nothing may build an org's runtime."""
    import provisa.api.app as app
    from provisa.api.app import state

    async with admin.acquire() as conn:
        await conn.execute_core(insert(schema_admin.orgs).values(id=OTHER, name=OTHER))
        await conn.execute_core(insert(schema_admin.environments).values(org_id=ORG, name="prod"))
        await conn.execute_core(
            insert(schema_admin.environments).values(
                org_id=ORG, name="dev", parent="prod", data_mode="inherit"
            )
        )

    async def _no_runtime(*_a, **_kw):
        raise AssertionError("an org's runtime was built to read its secrets' uses")

    monkeypatch.setattr(app, "ensure_org_runtime", _no_runtime)
    monkeypatch.setattr(state, "admin_db", admin)
    monkeypatch.setattr(state, "tenant_engine", control_plane.engine())
    monkeypatch.setattr(state, "org_id", "not-this-org")
    sh._recorded.clear()
    yield admin
    sh._recorded.clear()


async def _older(admin, org_id: str, name: str = "PG") -> None:  # noqa: F811
    """A secret of ``org_id`` saved before hosts were kept."""
    await secrets_store.put(admin, org_id, name, "tok", owner_id=ORG_OWNER)
    async with admin.acquire() as conn:
        await conn.execute_core(
            update(schema_admin.secrets_store)
            .where(
                schema_admin.secrets_store.c.org_id == org_id,
                schema_admin.secrets_store.c.name == name,
            )
            .values(host=None)
        )


async def _source(org_id: str, env: str, source_id: str, host: str) -> None:
    planes = await sh.model_planes(org_id)
    async with planes[env].acquire() as conn:
        await conn.execute_core(
            insert(schema_org.sources).values(
                id=source_id, type="postgresql", host=host, password_ref="${secret:PG}"
            )
        )


async def _hosts(admin, org_id: str) -> list[str] | None:  # noqa: F811
    held = await secrets_store.describe(admin, org_id, "PG", owner_id=ORG_OWNER)
    assert held is not None
    return held.as_dict()["hosts"]


async def test_every_org_and_environment_is_recorded_at_start(platform):
    await _older(platform, ORG)
    await _older(platform, OTHER)
    await _source(ORG, "prod", "orders", A)
    await _source(ORG, "dev", "orders", B)
    await _source(OTHER, "prod", "sales", C)
    assert await _hosts(platform, ORG) is None
    assert await sh.record_older_secrets_at_start(platform) == sorted([ORG, OTHER])
    assert await _hosts(platform, ORG) == sorted([A, B])
    assert await _hosts(platform, OTHER) == [C]


async def test_a_use_elsewhere_is_refused_before_any_runtime_is_built(platform):
    from provisa.core.models import Source, SourceType
    from provisa.core.secrets import resolve_secrets

    await _older(platform, ORG)
    await _source(ORG, "prod", "orders", A)
    await sh.record_older_secrets_at_start(platform)
    elsewhere = Source(
        id="s",
        type=SourceType.postgresql,
        host=ELSEWHERE,
        port=1,
        database="d",
        username="u",
        password="${secret:PG}",
    )
    async with secrets_store.bound(platform, ORG):
        with pytest.raises(HeldElsewhere):
            resolve_secrets(elsewhere.password)


async def test_a_start_with_nothing_older_reads_no_org(platform, monkeypatch):
    async def _never(org_id):
        raise AssertionError(f"org {org_id!r} was read with nothing to record")

    monkeypatch.setattr(sh, "model_planes", _never)
    await secrets_store.put(platform, ORG, "PG", "tok", owner_id=ORG_OWNER, hosts=[A])
    assert await sh.record_older_secrets_at_start(platform) == []


def test_the_start_records_before_the_model_is_read():
    """The lifespan records every org's older secrets before it reads the model and connects
    the sources it holds, on the path with a configuration and the one without."""
    import inspect

    import provisa.api.app as app

    text = inspect.getsource(app)
    recorded = text.index("await record_older_secrets_at_start(state.admin_db)\n\n    _mark(")
    assert recorded < text.index("raw_config = await store_raw(raw_config, conn)")
    assert recorded < text.index("await attach_store_sources(")
    no_config = text.index("    if not path.exists():\n")
    assert "record_older_secrets_at_start" in text[no_config : text.index("return", no_config)]


def test_a_runtime_build_no_longer_records():
    import inspect

    from provisa.api import redaction_load

    assert "record_older_secrets" not in inspect.getsource(redaction_load)


async def test_a_code_directory_that_cannot_be_read_does_not_stop_the_start(platform, tmp_path):
    await _older(platform, ORG)
    await _source(ORG, "prod", "orders", A)
    planes = await sh.model_planes(ORG)
    async with planes["prod"].acquire() as conn:
        await conn.execute_core(
            insert(schema_org.sources).values(
                id="rates",
                type="python",
                host="",
                mapping={"code": {"kind": "directory", "path": str(tmp_path)}, "secrets": ["PG"]},
            )
        )
    assert await sh.record_older_secrets_at_start(platform) == [ORG]
    # Its code adds no host: a use of it is refused where it is used.
    assert await _hosts(platform, ORG) == [A]


async def _code_directory_source(org_id: str, path) -> None:
    planes = await sh.model_planes(org_id)
    async with planes["prod"].acquire() as conn:
        await conn.execute_core(
            insert(schema_org.sources).values(
                id="rates",
                type="python",
                host="",
                mapping={"code": {"kind": "directory", "path": str(path)}, "secrets": ["PG"]},
            )
        )


async def test_a_code_file_that_cannot_be_read_does_not_stop_the_start(
    platform, tmp_path, monkeypatch
):
    import provisa.codesource.bundle as bundle

    monkeypatch.setattr("provisa.core.source_downloads.download_roots", lambda: [str(tmp_path)])
    await _older(platform, ORG)
    await _source(ORG, "prod", "orders", A)
    await _code_directory_source(ORG, tmp_path)

    def _unreadable(root, skipped=frozenset()):
        raise PermissionError(13, "Permission denied", str(root / "main.py"))

    monkeypatch.setattr(bundle, "content_hash", _unreadable)
    assert await sh.record_older_secrets_at_start(platform) == [ORG]
    assert await _hosts(platform, ORG) == [A]


async def test_a_held_orgs_code_directory_is_read_as_that_org_may_read_it(
    platform, tmp_path, monkeypatch
):
    """On a deployment of many organizations an org other than the deployment's runs no code from
    the server's own disk outside its own folder: at the start, as at a use."""
    from provisa.security import sandbox_egress

    monkeypatch.setattr("provisa.core.source_downloads.download_roots", lambda: [str(tmp_path)])
    monkeypatch.setattr("provisa.core.secrets_providers.many_organisations", lambda: True)
    monkeypatch.setattr(sandbox_egress, "_deployment_org", lambda: "the-deployments-own")
    from provisa.core.request_context import current_org

    (tmp_path / "main.py").write_text("x = 1\n")
    await _older(platform, ORG)
    await _source(ORG, "prod", "orders", A)
    await _code_directory_source(ORG, tmp_path)
    unbound = current_org.set(None)  # a start serves no request: no org is bound
    try:
        assert await sh.record_older_secrets_at_start(platform) == [ORG]
    finally:
        current_org.reset(unbound)
    assert await _hosts(platform, ORG) == [A]
