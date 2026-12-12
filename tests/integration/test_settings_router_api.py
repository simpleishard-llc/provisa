# Copyright (c) 2026 Kenneth Stott
# Canary: 2fc98bcd-14be-4432-985f-a113ad194f11
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Integration tests for Admin REST settings endpoints (settings_router.py)."""

import os

import pytest
import yaml
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

pytestmark = [
    pytest.mark.requires_trino,
    pytest.mark.e2e,
    pytest.mark.asyncio(loop_scope="session"),
]


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def client():
    os.environ.setdefault("PG_PASSWORD", "provisa")

    from provisa.api.app import create_app

    app = create_app()

    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


class TestDownloadConfig:
    async def test_get_config(self, client):
        resp = await client.get("/admin/config")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("application/x-yaml")


class TestLiveConfigDisabledByDefault:
    async def test_the_model_export_is_open_without_live_export(self, client):
        """REQ-1919: exporting the model is an admin's action in every deployment; only the
        diff and the patch need live config export."""
        resp = await client.get("/admin/config/live")
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("application/x-yaml")
        part = await client.get("/admin/config/live", params={"sections": "sources,domains"})
        assert part.status_code == 200
        assert set(yaml.safe_load(part.text)) == {"sources", "domains", "tables", "roles"}
        unknown = await client.get("/admin/config/live", params={"sections": "server"})
        assert unknown.status_code == 400

    async def test_config_diff_404(self, client):
        resp = await client.get("/admin/config/diff")
        assert resp.status_code == 404

    async def test_config_patch_404(self, client):
        resp = await client.post("/admin/config/patch", content=b"sources: []")
        assert resp.status_code == 404


class TestLiveConfigEnabled:
    async def test_live_config_and_diff_and_patch(self, client):
        from provisa.api.app import state

        prev = getattr(state, "config_live_export", False)
        state.config_live_export = True
        try:
            live_resp = await client.get("/admin/config/live")
            assert live_resp.status_code == 200
            assert live_resp.headers["content-type"].startswith("application/x-yaml")

            diff_resp = await client.get("/admin/config/diff")
            assert diff_resp.status_code == 200
            diff = diff_resp.json()
            assert "original" in diff
            assert "current" in diff

            patch_resp = await client.post("/admin/config/patch", content=live_resp.content)
            assert patch_resp.status_code == 200
            assert patch_resp.headers["content-type"].startswith("text/x-patch")
        finally:
            state.config_live_export = prev


class TestGetSettings:
    async def test_get_settings_shape(self, client):
        resp = await client.get("/admin/settings")
        assert resp.status_code == 200
        body = resp.json()
        for key in (
            "features",
            "engine",
            "redirect",
            "limits",
            "cache",
            "naming",
            "relationships",
            "cdc",
            "materialize",
            "sampling",
            "otel",
            "graphql_remote",
        ):
            assert key in body


class TestUpdateSettings:
    async def test_update_settings_scalars(self, client):
        # Stored in the control plane the whole lane shares: put back below.
        row_limit = (await client.get("/admin/settings")).json()["limits"]["default_row_limit"]
        resp = await client.put(
            "/admin/settings",
            json={
                "redirect": {
                    "enabled": True,
                    "threshold": 1000,
                    "default_format": "arrow",
                    "ttl": 60,
                },
                "limits": {"default_row_limit": 500},
                "cache": {"default_ttl": 120},
                "sampling": {"default_sample_size": 5000},
                "relationships": {"auto_track_fk": False},
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert "redirect.enabled" in body["updated"]
        assert "limits.default_row_limit" in body["updated"]
        assert "cache.default_ttl" in body["updated"]
        assert "sampling.default_sample_size" in body["updated"]
        assert "relationships.auto_track_fk" in body["updated"]
        # Restore auto_track_fk and the row limit so later tests aren't affected: every read of a
        # later module (test_hasura_v2_live_import's 100 rows) is bounded by the stored limit.
        restored = await client.put(
            "/admin/settings",
            json={
                "relationships": {"auto_track_fk": True},
                "limits": {"default_row_limit": row_limit},
            },
        )
        assert "limits.default_row_limit" in restored.json()["updated"]

    async def test_update_settings_naming_invalid_convention(self, client):
        resp = await client.put(
            "/admin/settings", json={"naming": {"convention": "not-a-real-convention"}}
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is False
        assert "Invalid convention" in body["message"]

    async def test_update_settings_naming_valid(self, client):
        resp = await client.put(
            "/admin/settings",
            json={"naming": {"domain_prefix": True, "convention": "apollo_graphql"}},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert "naming.domain_prefix" in body["updated"]
        assert "naming.convention" in body["updated"]

    async def test_update_settings_otel(self, client):
        resp = await client.put(
            "/admin/settings",
            json={"otel": {"service_name": "provisa-test", "sample_rate": 0.5}},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert "otel.service_name" in body["updated"]
        assert "otel.sample_rate" in body["updated"]

    async def test_update_settings_cdc(self, client):
        resp = await client.put(
            "/admin/settings", json={"cdc": {"consumer_group_id": "smtest-group"}}
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert "cdc.consumer_group_id" in body["updated"]
        assert body["restart_required"] is True
        # Clear it again so later runs don't depend on this state.
        await client.put("/admin/settings", json={"cdc": {"consumer_group_id": ""}})

    async def test_update_settings_graphql_remote(self, client):
        resp = await client.put(
            "/admin/settings",
            json={
                "graphql_remote": {"max_object_depth": 6, "max_list_depth": 3, "max_list_items": 50}
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert "graphql_remote.max_object_depth" in body["updated"]

    async def test_update_settings_engine(self, client):
        resp = await client.put("/admin/settings", json={"engine": {"jvm_heap_gb": 2}})
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert "engine.jvm_heap_gb" in body["updated"]
        assert body["restart_required"] is True


class TestFederationEngine:
    async def test_get_federation_engine(self, client):
        resp = await client.get("/admin/federation-engine")
        assert resp.status_code == 200
        body = resp.json()
        assert "current" in body
        assert "engines" in body

    async def test_current_is_the_running_engine_not_the_persisted_field(self, client):
        """``current`` must name the engine the process booted. $PROVISA_ENGINE outranks the persisted
        ``federation_engine`` field, so reporting the field lies about a pinned deployment."""
        from provisa.api.app import state

        resp = await client.get("/admin/federation-engine")
        body = resp.json()
        assert body["current"] == state.federation_engine.selected_key
        assert body["current"] in {e["key"] for e in body["engines"]}
        assert "persisted" in body

    async def test_env_pin_is_reported(self, client, monkeypatch):
        monkeypatch.setenv("PROVISA_ENGINE", "trino")
        body = (await client.get("/admin/federation-engine")).json()
        assert body["env_pinned_engine"] == "trino"
        # The pin is reported as data only. FederationEngineTab renders its own translated alert
        # from `env_pinned_engine`, so restating the pin in the server's note put two pin banners
        # on the page — one of them un-translatable server prose.
        pinned_note = body["restart_required_note"]
        assert "PROVISA_ENGINE" not in pinned_note

        monkeypatch.delenv("PROVISA_ENGINE")
        body = (await client.get("/admin/federation-engine")).json()
        assert body["env_pinned_engine"] is None
        assert body["restart_required_note"] == pinned_note

    async def test_set_federation_engine_unknown(self, client):
        resp = await client.put("/admin/federation-engine", json={"engine": "no-such-engine-xyz"})
        assert resp.status_code == 400


class TestCacheStorage:
    async def test_get_cache_storage(self, client):
        resp = await client.get("/admin/cache-storage")
        assert resp.status_code == 200
        body = resp.json()
        assert "cache" in body
        assert "hot_tables" not in body  # REQ-1327: the org's, read from GET /admin/settings

    async def test_set_cache_storage(self, client):
        resp = await client.put(
            "/admin/cache-storage",
            json={"cache": {"default_ttl": 300}, "hot_tables": {"max_rows": 10000}},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert "cache.default_ttl" in body["updated"]
        # REQ-1327: hot tables are the org's, not this door's.
        assert "hot_tables.max_rows" not in body["updated"]


class TestEncryption:
    async def test_get_encryption(self, client):
        resp = await client.get("/admin/encryption")
        assert resp.status_code == 200
        body = resp.json()
        assert "provider" in body
        assert "providers" in body

    async def test_set_encryption_unknown_provider(self, client):
        resp = await client.put("/admin/encryption", json={"provider": "no-such-provider-xyz"})
        assert resp.status_code == 400

    async def test_a_deployment_with_a_recorded_key_generates_no_other(self, client):
        """REQ-918: a master key is provisioned, never replaced. This deployment's control plane
        is the session's, shared with every other module: once it has stored a secret, the key
        that secret is written under is the only key its servers start with, so a key generated
        over it would stop every server started afterwards (VaultKeyError). The request is
        refused and the key this host holds is the one it held before.

        The 200 on a deployment with no recorded key is tests/unit/test_admin_config_tabs.py's:
        generating one here would replace the session's key."""
        from provisa.api.app import state
        from provisa.core import secrets_store
        from provisa.encryption.providers import master_key_fingerprint
        from tests.integration.vault_state import vault_left_as_found

        with vault_left_as_found(state.admin_db.engine):
            await secrets_store.put(
                state.admin_db, "default", "REQ918_PROBE", "v", owner_id=secrets_store.ORG_OWNER
            )
            recorded = await secrets_store.recorded_key_fingerprint(state.admin_db)
            assert recorded is not None and recorded == master_key_fingerprint()

            shown = (await client.get("/admin/encryption")).json()
            assert shown["key_fingerprint"] == recorded

            resp = await client.post("/admin/encryption/generate-key", json={})
            assert resp.status_code == 409, resp.text
            assert recorded in resp.text
            # REQ-1574: the key is never handed back, on any answer.
            assert "key_b64" not in resp.text
            assert master_key_fingerprint() == recorded
            assert await secrets_store.recorded_key_fingerprint(state.admin_db) == recorded

    async def test_encryption_get_returns_no_secret_values(self, client):
        """REQ-1575: a field the registry marks secret is absent, with a set/unset bit beside it."""
        resp = await client.get("/admin/encryption")
        body = resp.json()
        assert "secret_set" in body
        for provider in body["providers"]:
            secret = {f["config_key"] for f in provider["config_fields"] if f.get("secret")}
            returned = set(body["config"].get(provider["key"], {}))
            assert not (secret & returned), f"{provider['key']} leaked {secret & returned}"
            assert set(body["secret_set"].get(provider["key"], {})) == secret


class TestAuth:
    async def test_get_auth(self, client):
        resp = await client.get("/admin/auth")
        assert resp.status_code == 200
        body = resp.json()
        assert "provider" in body
        assert "providers" in body

    async def test_set_auth_unknown_provider(self, client):
        resp = await client.put("/admin/auth", json={"provider": "no-such-provider-xyz"})
        assert resp.status_code == 400


class TestSecretsAreWriteOnly:
    """REQ-1575: names go in, values never come back out -- on every settings surface."""

    async def test_auth_get_returns_no_secret_values(self, client):
        body = (await client.get("/admin/auth")).json()
        assert "secret_set" in body
        for provider in body["providers"]:
            secret = {f["config_key"] for f in provider["config_fields"] if f.get("secret")}
            assert not (secret & set(body["config"].get(provider["key"], {})))
            assert set(body["secret_set"].get(provider["key"], {})) == secret

    async def test_secrets_service_get_returns_no_secret_values(self, client):
        body = (await client.get("/admin/secrets-service")).json()
        assert "secret_set" in body
        for provider in body["providers"]:
            secret = {f["config_key"] for f in provider["config_fields"] if f.get("secret")}
            assert not (secret & set(body["config"].get(provider["key"], {})))

    async def test_federation_engine_get_returns_no_secret_values(self, client):
        body = (await client.get("/admin/federation-engine")).json()
        assert "secret_set" in body
        secret = {
            f["config_key"] for e in body["engines"] for f in e["config_fields"] if f.get("secret")
        }
        assert not (secret & set(body["config"]))
        assert secret <= set(body["secret_set"])


class TestSchemaClusters:
    async def test_recompute_schema_clusters(self, client):
        resp = await client.post("/admin/schema-clusters/recompute")
        assert resp.status_code == 200
        body = resp.json()
        assert body["success"] is True
        assert "tables_clustered" in body


class TestRecentTraces:
    async def test_get_recent_traces(self, client):
        resp = await client.get("/admin/traces/recent")
        assert resp.status_code == 200
        body = resp.json()
        assert "traces" in body
        assert isinstance(body["traces"], list)

    async def test_get_recent_traces_limit(self, client):
        resp = await client.get("/admin/traces/recent", params={"limit": 5})
        assert resp.status_code == 200
        assert "traces" in resp.json()


class TestDomainPolicyValidation:
    """Validation-only branches."""

    async def test_invalid_use_domains_type(self, client):
        resp = await client.post("/admin/domain-policy", json={"use_domains": "yes"})
        assert resp.status_code == 400

    async def test_missing_default_domain_when_use_domains_false(self, client):
        resp = await client.post(
            "/admin/domain-policy", json={"use_domains": False, "default_domain": ""}
        )
        assert resp.status_code == 400


class TestDomainPolicyOffRefusedWhileDomainsHoldTables:
    """REQ-2400: turning domains off is refused by name while more than one domain holds tables,
    and the refusal removes nothing. The demo's pet-store and shelter domains both hold tables."""

    async def test_turning_domains_off_is_refused_naming_the_domains(self, client):
        before = await client.post(
            "/admin/graphql", json={"query": "{ sources { id } domains { id } tables { id } }"}
        )
        resp = await client.post(
            "/admin/domain-policy", json={"use_domains": False, "default_domain": "default"}
        )
        assert resp.status_code == 409, resp.text
        body = resp.json()
        assert body["code"] == "settings.domain_policy_domains_hold_tables", body
        named = body["params"]["domains"].split(", ")
        assert len(named) > 1 and {"pet-store", "shelter"} <= set(named), body

        after = await client.post(
            "/admin/graphql", json={"query": "{ sources { id } domains { id } tables { id } }"}
        )
        assert after.json()["data"] == before.json()["data"]
        assert "pet-store-pg" in {s["id"] for s in after.json()["data"]["sources"]}
