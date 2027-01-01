# Copyright (c) 2026 Kenneth Stott
# Canary: 7f2a1e1e-2161-45d1-bd58-ad4a74e64c31
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.

"""New admin config surfaces: security posture, AI models / vector models / NL
rate limit, warm-tier + MV defaults on cache-storage, extended OTel tuning,
remote-GraphQL limits, editable sample size, and the S3 exchange-spool engine
fields.

Requirements: REQ-693, REQ-464, REQ-419, REQ-500, REQ-370, REQ-240, REQ-543,
REQ-545, REQ-165.
"""

import os
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from provisa.api.admin._config_io import read_config
from provisa.api.admin.ai_models_router import router as ai_models_router
from provisa.api.admin.security_router import router as security_router
from provisa.api.admin.settings_router import router as settings_router
from tests.role_state import RoleState


@pytest.fixture
def cfg_env(tmp_path: Path):
    """A temp config file wired to PROVISA_CONFIG for the duration of the test."""
    cfg_path = tmp_path / "provisa.yaml"
    cfg_path.write_text("sources: []\n")
    with patch.dict(os.environ, {"PROVISA_CONFIG": str(cfg_path)}):
        yield cfg_path


@pytest.fixture
def org_overrides(monkeypatch):
    """REQ-1349: the acting org's override rows, held in memory instead of its schema.

    The AI-models surface writes the ORG's storage, not the deployment config file. Standing in for
    that storage keeps this module a unit test of the router while still asserting where the write
    lands — ``tests/integration/test_org_settings_overrides.py`` drives the same functions against
    a real org schema.
    """

    import provisa.core.org_secrets as org_secrets_mod
    import provisa.core.org_settings as org_settings_mod

    store: dict = {}

    async def _read(_db):
        return store

    async def _write(_db, updates, *, updated_by):
        for key, value in updates.items():
            if value is None:
                store.pop(key, None)
            else:
                store[key] = value
        return list(updates)

    async def _read_api_keys(_db):
        return {}

    secrets: dict = {}

    async def _read_secret(_db, key):
        return secrets.get(key)

    async def _write_secret(_db, key, value, *, updated_by):
        if value is None:
            secrets.pop(key, None)
        else:
            secrets[key] = value

    monkeypatch.setattr(org_settings_mod, "read_org_overrides", _read)
    monkeypatch.setattr(org_settings_mod, "write_org_overrides", _write)
    monkeypatch.setattr(org_secrets_mod, "read_org_api_keys", _read_api_keys)
    monkeypatch.setattr(org_secrets_mod, "read_org_secret", _read_secret)
    monkeypatch.setattr(org_secrets_mod, "write_org_secret", _write_secret)
    monkeypatch.setattr(
        "provisa.api.app.state",
        # multitenancy: what a key variable's read asks of the deployment (REQ-1557).
        RoleState(
            model_db=(_one_db := object()),
            tenant_db=_one_db,
            multitenancy=False,
        ),
        raising=False,
    )
    return store


@pytest.fixture
def client(cfg_env):
    app = FastAPI()
    app.include_router(security_router)
    app.include_router(ai_models_router)
    app.include_router(settings_router)
    return TestClient(app)


# --- Security posture (REQ-693) -------------------------------------------------


class TestSecurityPosture:
    def test_get_defaults_to_standard(self, client):
        r = client.get("/admin/security")
        assert r.status_code == 200
        body = r.json()
        assert body["mode"] == "standard"
        assert {m["key"] for m in body["modes"]} == {"standard", "high"}

    def test_put_high_is_refused_for_the_anonymous_caller(self, client, cfg_env):
        """REQ-1913: with no auth provider the caller is anonymous, and a guarded setting is not
        the anonymous caller's to change. A platform administrator's save — stored in the control
        plane, not this file — is covered in tests/unit/test_security_mode_endpoint.py."""
        r = client.put("/admin/security", json={"mode": "high"})
        assert r.status_code == 403
        assert "security" not in read_config()
        assert client.get("/admin/security").json()["mode"] == "standard"

    def test_put_unknown_mode_rejected(self, client):
        # Refused either way: the anonymous caller is turned away before the mode is read.
        assert client.put("/admin/security", json={"mode": "paranoid"}).status_code == 403


# --- AI models / vector models / NL rate limit (REQ-464/419/500/370) ------------


class TestAiModels:
    """REQ-1349: this surface is ORG-scoped — it reads the deployment config as the base and
    writes the acting org's overrides, never the deployment config file."""

    def test_get_returns_field_defaults(self, client, org_overrides):
        body = client.get("/admin/ai-models").json()
        assert body["ai_models"]["sql_generation"]  # defaulted from AIModelsConfig
        assert body["vector_models"] == []
        assert body["nl"]["rate_limit"] is None

    def test_get_shows_the_orgs_override_over_the_deployment_value(self, client, org_overrides):
        org_overrides["ai_models"] = {"sql_generation": "claude-opus-4-8"}
        assert client.get("/admin/ai-models").json()["ai_models"]["sql_generation"] == (
            "claude-opus-4-8"
        )

    def test_put_persists_assignment_vector_and_rate_limit(self, client, cfg_env, org_overrides):
        r = client.put(
            "/admin/ai-models",
            json={
                "ai_models": {"sql_generation": "claude-opus-4-8"},
                "vector_models": [
                    {"id": "text-embedding-3-small", "provider": "openai", "dimensions": 1536}
                ],
                "nl": {"rate_limit": 60},
            },
        )
        assert r.status_code == 200
        assert org_overrides["ai_models"]["sql_generation"] == "claude-opus-4-8"
        assert org_overrides["vector_models"][0]["provider"] == "openai"
        assert org_overrides["nl"]["rate_limit"] == 60
        # The deployment config is the BASE for every org and is not the org's to edit.
        assert yaml.safe_load(cfg_env.read_text()) == {"sources": []}

    def test_a_vector_models_batch_settings_are_shown_and_kept(self, client, org_overrides):
        # REQ-2282: an entry that names none shows the registration's defaults.
        entry = {"id": "m", "provider": "openai", "dimensions": 8}
        assert client.put("/admin/ai-models", json={"vector_models": [entry]}).status_code == 200
        (shown,) = client.get("/admin/ai-models").json()["vector_models"]
        assert (shown["batch_texts"], shown["batch_tokens"]) == (None, None)
        assert shown["concurrent_requests"] == 4
        own = {**shown, "batch_texts": 32, "concurrent_requests": 8}
        assert client.put("/admin/ai-models", json={"vector_models": [own]}).status_code == 200
        assert client.get("/admin/ai-models").json()["vector_models"] == [own]

    @pytest.mark.parametrize(
        ("field", "value"),
        [("batch_texts", 0), ("batch_tokens", "many"), ("concurrent_requests", None)],
    )
    def test_a_vector_models_batch_setting_is_a_whole_number(
        self, client, org_overrides, field, value
    ):
        entry = {"id": "m", "provider": "openai", "dimensions": 8, field: value}
        r = client.put("/admin/ai-models", json={"vector_models": [entry]})
        assert r.status_code == 400
        assert field in r.text
        assert "vector_models" not in org_overrides

    def test_a_vector_models_price_is_shown_unset_and_kept(self, client, org_overrides):
        # REQ-2282 (ESTIMATE): no price unless one is set; 0 is a price, kept as one.
        entry = {"id": "m", "provider": "openai", "dimensions": 8}
        assert client.put("/admin/ai-models", json={"vector_models": [entry]}).status_code == 200
        (shown,) = client.get("/admin/ai-models").json()["vector_models"]
        assert shown["price_per_million_tokens"] is None
        for price in (0.02, 0):
            own = {**shown, "price_per_million_tokens": price}
            assert client.put("/admin/ai-models", json={"vector_models": [own]}).status_code == 200
            assert client.get("/admin/ai-models").json()["vector_models"] == [own]

    @pytest.mark.parametrize("value", [-1, "cheap", True])
    def test_a_vector_models_price_is_a_number_at_or_above_zero(self, client, org_overrides, value):
        entry = {"id": "m", "provider": "openai", "dimensions": 8}
        entry["price_per_million_tokens"] = value
        r = client.put("/admin/ai-models", json={"vector_models": [entry]})
        assert r.status_code == 400
        assert "price_per_million_tokens" in r.text
        assert "vector_models" not in org_overrides

    # REQ-2389 (amended 2026-12-19): the org setting that lets the model named for
    # library_pdf_structure read the structure of the PDFs the rules find none in.
    def test_the_pdf_reading_setting_is_off_and_names_no_model_by_default(
        self, client, org_overrides
    ):
        body = client.get("/admin/ai-models").json()
        assert body["library"] == {"pdf_structure_by_model": False}
        assert body["ai_models"]["library_pdf_structure"] == ""

    def test_the_pdf_reading_setting_and_its_model_are_the_orgs_own(self, client, org_overrides):
        from provisa.reference_library import structure_model

        r = client.put(
            "/admin/ai-models",
            json={
                "ai_models": {"library_pdf_structure": "claude-haiku-4-5"},
                "library": {"pdf_structure_by_model": True},
            },
        )
        assert r.status_code == 200
        assert org_overrides["library"] == {"pdf_structure_by_model": True}
        assert org_overrides["ai_models"]["library_pdf_structure"] == "claude-haiku-4-5"
        assert client.get("/admin/ai-models").json()["library"] == {"pdf_structure_by_model": True}
        assert structure_model.enabled(org_overrides) and structure_model.named(org_overrides)

    @pytest.mark.parametrize("value", ["yes", None, 1])
    def test_the_pdf_reading_setting_is_true_or_false(self, client, org_overrides, value):
        r = client.put("/admin/ai-models", json={"library": {"pdf_structure_by_model": value}})
        assert r.status_code == 400
        assert "pdf_structure_by_model" in r.text
        assert "library" not in org_overrides

    def test_blank_assignment_drops_the_org_override(self, client, org_overrides):
        # Reverting means "use the deployment's choice", so the override goes away entirely rather
        # than being rewritten with a value copied out of the router.
        client.put("/admin/ai-models", json={"ai_models": {"sql_generation": "x"}})
        client.put("/admin/ai-models", json={"ai_models": {"sql_generation": ""}})
        assert "ai_models" not in org_overrides

    def test_get_returns_each_assigned_models_limits_and_source(self, client, org_overrides):
        # REQ-464: a known model's published figures, and the default pair for one not known.
        org_overrides["ai_models"] = {
            "sql_generation": {"vendor": "ollama", "model": "llama3:8b"},
        }
        limits = client.get("/admin/ai-models").json()["model_limits"]
        haiku = limits["anthropic"]["claude-haiku-4-5-20251001"]
        assert (haiku["input_tokens"], haiku["output_tokens"], haiku["source"]) == (
            200_000,
            64_000,
            "known",
        )
        llama = limits["ollama"]["llama3:8b"]
        assert (llama["input_tokens"], llama["output_tokens"], llama["source"]) == (
            32_000,
            4_096,
            "default",
        )

    def test_put_stores_a_limits_override_and_null_clears_it(self, client, org_overrides):
        # REQ-464: the override is the org's, beside its role assignments, and is read back.
        r = client.put(
            "/admin/ai-models",
            json={
                "model_limits": {
                    "anthropic": {
                        "claude-haiku-4-5-20251001": {
                            "input_tokens": 100_000,
                            "output_tokens": 8_000,
                        }
                    }
                }
            },
        )
        assert r.status_code == 200
        assert org_overrides["ai_models"]["model_limits"] == {
            "anthropic": {
                "claude-haiku-4-5-20251001": {"input_tokens": 100_000, "output_tokens": 8_000}
            }
        }
        haiku = client.get("/admin/ai-models").json()["model_limits"]["anthropic"][
            "claude-haiku-4-5-20251001"
        ]
        assert (haiku["input_tokens"], haiku["output_tokens"], haiku["source"]) == (
            100_000,
            8_000,
            "override",
        )
        client.put(
            "/admin/ai-models",
            json={"model_limits": {"anthropic": {"claude-haiku-4-5-20251001": None}}},
        )
        assert "ai_models" not in org_overrides
        haiku = client.get("/admin/ai-models").json()["model_limits"]["anthropic"][
            "claude-haiku-4-5-20251001"
        ]
        assert haiku["source"] == "known"

    def test_put_of_limits_keeps_the_orgs_role_assignments(self, client, org_overrides):
        client.put("/admin/ai-models", json={"ai_models": {"sql_generation": "claude-opus-4-8"}})
        client.put(
            "/admin/ai-models",
            json={"model_limits": {"openai": {"gpt-4o": {"input_tokens": 9, "output_tokens": 3}}}},
        )
        assert org_overrides["ai_models"]["sql_generation"] == "claude-opus-4-8"
        assert org_overrides["ai_models"]["model_limits"]["openai"]["gpt-4o"]["output_tokens"] == 3

    @pytest.mark.parametrize("bad", [0, -1, "100", 1.5, True, None])
    def test_put_refuses_a_limit_that_is_not_a_positive_whole_number(
        self, client, org_overrides, bad
    ):
        r = client.put(
            "/admin/ai-models",
            json={
                "model_limits": {"openai": {"gpt-4o": {"input_tokens": bad, "output_tokens": 3}}}
            },
        )
        assert r.status_code == 400
        assert "ai_models" not in org_overrides

    def test_limits_lookup_answers_for_an_unassigned_model(self, client, org_overrides):
        r = client.get("/admin/ai-models/limits", params={"vendor": "openai", "model": "gpt-4.1"})
        assert r.status_code == 200
        body = r.json()
        assert (body["input_tokens"], body["output_tokens"], body["source"]) == (
            1_047_576,
            32_768,
            "known",
        )

    def test_invalid_vector_model_rejected(self, client, org_overrides):
        r = client.put("/admin/ai-models", json={"vector_models": [{"id": "x"}]})
        assert r.status_code == 400

    # --- Custom AI endpoints (REQ-1790) ---

    def test_get_returns_no_endpoints_by_default(self, client, org_overrides):
        assert client.get("/admin/ai-models").json()["ai_endpoints"] == []

    def test_put_persists_ai_endpoint(self, client, org_overrides):
        r = client.put(
            "/admin/ai-models",
            json={
                "ai_endpoints": [
                    {
                        "id": "openrouter",
                        "style": "openai",
                        "base_url": "https://openrouter.ai/api/v1",
                        "api_key_env": "OPENROUTER_API_KEY",
                    }
                ]
            },
        )
        assert r.status_code == 200
        assert org_overrides["ai_endpoints"][0]["id"] == "openrouter"
        assert client.get("/admin/ai-models").json()["ai_endpoints"][0]["style"] == "openai"

    def test_put_ai_endpoint_missing_fields_rejected(self, client, org_overrides):
        r = client.put("/admin/ai-models", json={"ai_endpoints": [{"id": "x"}]})
        assert r.status_code == 400

    def test_put_ai_endpoint_bad_style_rejected(self, client, org_overrides):
        r = client.put(
            "/admin/ai-models",
            json={
                "ai_endpoints": [{"id": "x", "style": "bedrock", "base_url": "https://example.com"}]
            },
        )
        assert r.status_code == 400

    def test_put_ai_endpoint_duplicate_id_rejected(self, client, org_overrides):
        entry = {"id": "x", "style": "openai", "base_url": "https://example.com"}
        r = client.put("/admin/ai-models", json={"ai_endpoints": [entry, dict(entry)]})
        assert r.status_code == 400


# --- Cache-storage: Hot replication, fs read cache, MV default TTL (REQ-826, REQ-238, REQ-543) ---


class TestCacheStorageWarmAndMv:
    def test_put_mv_default_persists_and_replication_is_not_this_doors(
        self, client, settings_store
    ):
        r = client.put(
            "/admin/cache-storage",
            json={
                "replication": {"hot_threshold": 250},  # REQ-1327: the org's, saved elsewhere
                "materialized_views": {"default_ttl": 900},
            },
        )
        assert r.status_code == 200
        # REQ-1913: stored in the control plane; the node's config file is not written.
        stored = settings_store.resolve
        assert stored("replication.hot_threshold").source != "stored"
        assert stored("materialized_views.default_ttl") == (900, "stored")
        assert "replication" not in read_config()
        # ...and the page reads it back
        shown = client.get("/admin/cache-storage").json()
        assert shown["materialized_views"]["default_ttl"] == 900
        assert "replication" not in shown
        # the filesystem read-cache settings are gone (REQ-238): no block for them
        assert "warm_tables" not in shown


# --- Extended OTel tuning via _apply_otel (REQ-545) -----------------------------


@pytest.fixture
def settings_store(cfg_env, control_plane, monkeypatch):
    """REQ-1913: the `otel` block is stored in the control plane (it used to be written to the
    config file). A control plane for the settings, standing in for the platform database."""

    from provisa.core import deployment_settings, settings_registry

    db = control_plane.platform
    monkeypatch.setattr(deployment_settings, "_held", None)
    monkeypatch.setattr(deployment_settings, "_db", db)
    monkeypatch.setattr(settings_registry, "_frozen", None)
    import provisa.api.app as app_module

    # Set on whatever app state the test already runs on (another fixture may have replaced it).
    monkeypatch.setattr(app_module.state, "admin_db", db, raising=False)
    yield settings_registry


class TestOtelExtended:
    def test_apply_otel_persists_pipeline_fields(self, settings_store):
        from provisa.api.admin.settings_router import _apply_otel

        updated: list[str] = []
        _apply_otel(
            {
                "log_level": "DEBUG",
                "compact_batch_size": 42,
                "s3_endpoint": "http://localhost:9000",
                "ops_snapshot_retention_hours": 24,
                "collector_batch_timeout_ms": 500,
            },
            updated,
        )
        stored = settings_store.resolve
        assert stored("otel.log_level") == ("DEBUG", "stored")
        assert stored("otel.compact_batch_size") == (42, "stored")
        assert stored("otel.s3_endpoint") == ("http://localhost:9000", "stored")
        assert stored("otel.ops_snapshot_retention_hours") == (24, "stored")
        assert stored("otel.collector_batch_timeout_ms") == (500, "stored")
        assert "otel.log_level" in updated
        # The node's config file is no longer where a saved setting goes.
        assert "observability" not in read_config()

    def test_apply_otel_blank_retention_is_none(self, settings_store):
        from provisa.api.admin.settings_router import _apply_otel

        _apply_otel({"ops_snapshot_retention_hours": 24}, [])
        _apply_otel({"ops_snapshot_retention_hours": ""}, [])
        assert settings_store.resolve("otel.ops_snapshot_retention_hours") == (None, "default")


# --- Remote-GraphQL limits + editable sample size (REQ-165) ---------------------


class TestSettingsGraphqlRemoteAndSampling:
    def test_get_settings_reports_graphql_remote_defaults(self, client):
        body = client.get("/admin/settings").json()
        assert body["graphql_remote"]["max_object_depth"] == 5
        assert body["graphql_remote"]["max_list_items"] == 100

    def test_put_graphql_remote_persists(self, client):
        r = client.put("/admin/settings", json={"graphql_remote": {"max_object_depth": 9}})
        assert r.status_code == 200
        assert read_config()["graphql_remote"]["max_object_depth"] == 9

    def test_put_sample_size_is_stored_in_the_orgs_rows(self, client, org_overrides):
        """REQ-1327: the default sample size is the org's, a row of its own settings, not a
        deployment-wide value and not an environment write in the worker that served it."""
        from provisa.api.admin import settings_router

        with (
            patch.dict(os.environ, {}, clear=False),
            patch.object(settings_router._deployment_settings, "write") as write,
        ):
            os.environ.pop("PROVISA_SAMPLE_SIZE", None)
            r = client.put("/admin/settings", json={"sampling": {"default_sample_size": 555}})
            assert r.status_code == 200
            assert r.json()["updated"] == ["sampling.default_sample_size"]
            assert "PROVISA_SAMPLE_SIZE" not in os.environ
        write.assert_not_called()
        assert org_overrides["sampling"] == {"default_sample_size": 555}


# --- Encryption provider registry (REQ-918) -------------------------------------


@pytest.fixture
def recorded_key(monkeypatch):
    """The fingerprint the deployment has recorded its secrets under, held in memory: the record
    is a row in the platform control plane, which this module's bare app does not have.
    tests/integration/test_settings_router_api.py reads the real row.

    The host starts with no master key either (the session's key store may hold one another test
    minted), so a test states the key it runs with."""
    import provisa.api.admin.settings_router as router_mod

    held: dict[str, str | None] = {"fingerprint": None}

    async def _recorded():
        return held["fingerprint"]

    monkeypatch.setattr(router_mod, "_deployment_key_fingerprint", _recorded)
    monkeypatch.delenv("PROVISA_ENCRYPTION_KEY", raising=False)
    monkeypatch.setattr("provisa.encryption.providers._load_from_keychain", lambda key_id: None)
    return held


@pytest.mark.usefixtures("recorded_key")
class TestMasterKeyIsProvisionedNeverReplaced:
    """REQ-918: a deployment whose secrets are written under a key generates no other."""

    def test_the_settings_show_no_fingerprint_while_no_key_is_in_use(self, client):
        assert client.get("/admin/encryption").json()["key_fingerprint"] is None

    def test_the_settings_show_the_recorded_keys_fingerprint(self, client, recorded_key):
        recorded_key["fingerprint"] = "fb98f0cf0a1b2c3d"
        assert client.get("/admin/encryption").json()["key_fingerprint"] == "fb98f0cf0a1b2c3d"

    def test_a_key_this_host_holds_is_shown_and_not_replaced(self, client, monkeypatch):
        """No secret has recorded it, but encrypted columns and row filters are written under it."""
        import base64
        import hashlib

        key = bytes(range(32))
        monkeypatch.setattr(
            "provisa.encryption.providers._load_from_keychain",
            lambda key_id: base64.b64encode(key).decode(),
        )
        stored: list[str | None] = []
        monkeypatch.setattr(
            "provisa.encryption.providers.store_master_key",
            lambda key_b64, key_id: stored.append(key_id) or True,
        )
        fingerprint = hashlib.sha256(key).hexdigest()[:16]
        assert client.get("/admin/encryption").json()["key_fingerprint"] == fingerprint

        r = client.post("/admin/encryption/generate-key", json={})
        assert r.status_code == 409, r.text
        assert fingerprint in r.json()["detail"]
        assert stored == []

    def test_generating_is_refused_once_a_key_is_recorded(self, client, recorded_key, monkeypatch):
        stored: list[str | None] = []
        monkeypatch.setattr(
            "provisa.encryption.providers.store_master_key",
            lambda key_b64, key_id: stored.append(key_id) or True,
        )
        recorded_key["fingerprint"] = "fb98f0cf0a1b2c3d"
        r = client.post("/admin/encryption/generate-key", json={})
        assert r.status_code == 409, r.text
        assert "fb98f0cf0a1b2c3d" in r.json()["detail"]
        assert stored == []  # the key this host holds is untouched


@pytest.mark.usefixtures("recorded_key")
class TestEncryptionProviders:
    def test_get_lists_registry_providers_with_fields_and_availability(self, client):
        body = client.get("/admin/encryption").json()
        by_key = {p["key"]: p for p in body["providers"]}
        assert by_key["null"]["available"] is True
        assert by_key["local"]["available"] is True
        # AWS KMS is available (boto3 is a base dependency) and declares its config fields.
        assert by_key["aws_kms"]["available"] is True
        assert {"key_arn", "region", "endpoint_url"} <= {
            f["config_key"] for f in by_key["aws_kms"]["config_fields"]
        }
        # Vault/Azure/GCP appear regardless of whether their SDK is installed.
        assert {"hashicorp_vault", "gcp_kms", "azure_key_vault"} <= set(by_key)
        assert "config" in body

    def test_put_unavailable_provider_rejected(self, client):
        # An unavailable provider (its runtime probe is False) must be rejected — fail closed.
        # Registered here so the assertion is independent of which optional SDKs are installed.
        from provisa.encryption import EncryptionProviderSpec, register_encryption_provider
        from provisa.encryption.service import NullEncryption

        register_encryption_provider(
            EncryptionProviderSpec(
                key="unavailable_kms",
                label="Unavailable",
                description="test",
                available=lambda: False,
                build=lambda cfg, key_id, ttl: NullEncryption(),
            )
        )
        r = client.put("/admin/encryption", json={"provider": "unavailable_kms"})
        assert r.status_code == 400
        assert "not available" in r.json()["detail"]

    def test_put_unknown_provider_rejected(self, client):
        assert client.put("/admin/encryption", json={"provider": "rot13"}).status_code == 400

    def test_put_aws_kms_persists_config_block(self, client):
        r = client.put(
            "/admin/encryption",
            json={
                "provider": "aws_kms",
                "config": {"key_arn": "arn:aws:kms:us-east-1:1:key/x", "region": "us-east-1"},
            },
        )
        assert r.status_code == 200
        enc = read_config()["encryption"]
        assert enc["provider"] == "aws_kms"
        assert enc["aws_kms"]["key_arn"] == "arn:aws:kms:us-east-1:1:key/x"
        assert enc["aws_kms"]["region"] == "us-east-1"

    def test_alias_persists_canonical_key(self, client):
        r = client.put("/admin/encryption", json={"provider": "none"})
        assert r.status_code == 200
        assert read_config()["encryption"]["provider"] == "null"

    def test_available_provider_persists_and_config_roundtrips(self, client):
        r = client.put("/admin/encryption", json={"provider": "local", "key_id": "k1"})
        assert r.status_code == 200
        enc = read_config()["encryption"]
        assert enc["provider"] == "local"
        assert enc["key_id"] == "k1"
        assert client.get("/admin/encryption").json()["provider"] == "local"

    def test_custom_provider_registration_surfaces_in_api(self, client):
        from provisa.encryption import EncryptionProviderSpec, register_encryption_provider
        from provisa.encryption.service import NullEncryption

        register_encryption_provider(
            EncryptionProviderSpec(
                key="acme_hsm",
                label="ACME HSM",
                description="Enterprise custom endpoint.",
                build=lambda cfg, key_id, ttl: NullEncryption(),
                config_fields=[
                    {
                        "config_key": "endpoint",
                        "label": "Endpoint",
                        "type": "string",
                        "required": True,
                    },
                ],
            )
        )
        by_key = {p["key"]: p for p in client.get("/admin/encryption").json()["providers"]}
        assert by_key["acme_hsm"]["available"] is True
        assert by_key["acme_hsm"]["config_fields"][0]["config_key"] == "endpoint"
        # And it is now selectable (available) — persists its config block.
        r = client.put(
            "/admin/encryption",
            json={"provider": "acme_hsm", "config": {"endpoint": "https://hsm.internal"}},
        )
        assert r.status_code == 200
        assert read_config()["encryption"]["acme_hsm"]["endpoint"] == "https://hsm.internal"


@pytest.mark.usefixtures("recorded_key")
class TestGenerateEncryptionKey:  # REQ-918, REQ-1801
    """POST /admin/encryption/generate-key must take effect immediately, no restart. These run as
    a deployment that has recorded no key; TestMasterKeyIsProvisionedNeverReplaced is the one
    that has."""

    @pytest.fixture(autouse=True)
    def _reset_encryption_service(self):
        from provisa.encryption.runtime import reset_encryption

        reset_encryption()
        yield
        reset_encryption()

    def test_no_keystore_returns_503_and_does_not_touch_the_live_service(self, client, monkeypatch):
        monkeypatch.setattr(
            "provisa.encryption.providers.store_master_key", lambda key_b64, key_id: False
        )
        r = client.post("/admin/encryption/generate-key", json={})
        assert r.status_code == 503
        assert "no OS keychain" in r.json()["detail"]

    def test_success_rebuilds_the_live_encryption_service_without_a_restart(
        self, client, monkeypatch
    ):
        # Simulate an OS keychain: store_master_key "writes" the key, _load_from_keychain "reads"
        # the same key back — exactly what configure_encryption's rebuild depends on.
        keychain: dict[str | None, str] = {}

        def _fake_store(key_b64: str, key_id: str | None) -> bool:
            keychain[key_id] = key_b64
            return True

        def _fake_load(key_id: str | None) -> str | None:
            return keychain.get(key_id)

        monkeypatch.setattr("provisa.encryption.providers.store_master_key", _fake_store)
        monkeypatch.setattr("provisa.encryption.providers._load_from_keychain", _fake_load)

        from provisa.encryption.runtime import encryption_service
        from provisa.encryption.service import NullEncryption

        # Before: no key configured, so the process serves the passthrough (matches the reported
        # bug's symptom — an encrypted write would fail/no-op here).
        assert isinstance(encryption_service(), NullEncryption)

        r = client.post("/admin/encryption/generate-key", json={})
        assert r.status_code == 200
        assert r.json() == {"stored": True, "key_id": "master"}

        # After: the SAME already-running process now serves a real envelope service — no
        # configure_encryption() call, PUT /admin/encryption, or restart needed by the caller.
        service = encryption_service()
        assert not isinstance(service, NullEncryption)
        plaintext = b"a secret value"
        assert service.decrypt(service.encrypt(plaintext)) == plaintext

    def test_success_with_a_key_id_rebuilds_under_that_key_id(self, client, monkeypatch):
        keychain: dict[str | None, str] = {}
        monkeypatch.setattr(
            "provisa.encryption.providers.store_master_key",
            lambda key_b64, key_id: keychain.__setitem__(key_id, key_b64) or True,
        )
        monkeypatch.setattr(
            "provisa.encryption.providers._load_from_keychain", lambda key_id: keychain.get(key_id)
        )

        r = client.post("/admin/encryption/generate-key", json={"key_id": "org-42"})
        assert r.status_code == 200
        assert r.json() == {"stored": True, "key_id": "org-42"}

        from provisa.encryption.runtime import encryption_service
        from provisa.encryption.service import NullEncryption

        assert not isinstance(encryption_service(), NullEncryption)


# --- Secrets service registry (REQ-1557, REQ-1558) ------------------------------


class TestSecretsService:
    """Which secrets service the deployment resolves ``${secret:NAME}`` through."""

    def test_get_lists_every_backend_with_availability_and_library(self, client):
        body = client.get("/admin/secrets-service").json()
        by_key = {p["key"]: p for p in body["providers"]}
        # Unset selects Provisa's own store; it needs nothing installed and is the writable one.
        assert body["provider"] == "provisa"
        assert by_key["provisa"]["available"] is True
        assert by_key["provisa"]["requires"] is None
        assert by_key["provisa"]["writable"] is True
        # Every central backend is listed whether or not its SDK is installed, and each names the
        # distribution the page renders as "(requires hvac import)".
        assert {
            "hashicorp_vault",
            "aws_secrets_manager",
            "gcp_secret_manager",
            "azure_key_vault",
        } <= set(by_key)
        assert by_key["hashicorp_vault"]["requires"] == "hvac"
        assert by_key["aws_secrets_manager"]["requires"] == "boto3"
        assert by_key["hashicorp_vault"]["writable"] is False
        assert {"url", "token", "mount", "namespace"} == {
            f["config_key"] for f in by_key["hashicorp_vault"]["config_fields"]
        }

    def test_put_unknown_backend_rejected(self, client):
        assert client.put("/admin/secrets-service", json={"provider": "rot13"}).status_code == 400

    def test_put_unavailable_backend_rejected_and_names_the_library(self, client):
        from provisa.core.secrets import SecretsProvider
        from provisa.core.secrets_registry import (
            SecretsProviderSpec,
            register_secrets_provider,
        )

        class _Never(SecretsProvider):
            def resolve(self, reference: str) -> str:
                raise AssertionError("never built")

        register_secrets_provider(
            SecretsProviderSpec(
                key="absent_vault",
                label="Absent",
                description="test",
                build=lambda cfg: _Never(),
                available=lambda: False,
                requires="absent-sdk",
            )
        )
        r = client.put("/admin/secrets-service", json={"provider": "absent_vault"})
        assert r.status_code == 400
        assert "absent-sdk" in r.json()["detail"]
        # Fail closed: the refused selection did not become the deployment's.
        assert client.get("/admin/secrets-service").json()["provider"] == "provisa"

    def test_put_persists_config_block_and_rebinds_the_process(self, client):
        from provisa.core.secrets_runtime import reset_secrets, secrets_backend_spec

        try:
            r = client.put(
                "/admin/secrets-service",
                json={
                    "provider": "aws",  # alias
                    "config": {"region": "us-east-1", "not_a_field": "dropped"},
                },
            )
            assert r.status_code == 200
            sec = read_config()["secrets"]
            # The canonical key is persisted, so an alias resolves the same way at boot.
            assert sec["provider"] == "aws_secrets_manager"
            assert sec["aws_secrets_manager"] == {"region": "us-east-1"}
            # Applied to THIS process, not deferred to a restart.
            assert secrets_backend_spec().key == "aws_secrets_manager"
            assert client.get("/admin/secrets-service").json()["provider"] == "aws_secrets_manager"
        finally:
            reset_secrets()

    def test_get_requires_platform_settings(self, client, monkeypatch):
        """The SERVICE is the deployment's. An org's secret NAMES are a different endpoint."""
        import provisa.api.admin.settings_router as sr

        def _deny(_request):
            from provisa.api.errors import ApiError

            raise ApiError(403, "auth.forbidden", "platform_settings required")

        monkeypatch.setattr(sr, "require_deployment_settings", _deny)
        assert client.get("/admin/secrets-service").status_code == 403
        assert client.put("/admin/secrets-service", json={"provider": "provisa"}).status_code == 403


# --- Engine registry exposes the S3 exchange-spool fields -----------------------


class TestEngineSpoolFields:
    def test_trino_engine_declares_s3_spool_fields(self):
        from provisa.federation.engine import ENGINE_REGISTRY

        trino = next(e for e in ENGINE_REGISTRY if e["key"] == "trino")
        keys = {f["config_key"] for f in trino["config_fields"]}
        assert {
            "exchange_spool_s3_endpoint",
            "exchange_spool_bucket",
            "exchange_spool_s3_region",
            "exchange_spool_s3_access_key",
            "exchange_spool_s3_secret_key",
        } <= keys


def test_config_files_are_valid_yaml_after_writes(client, cfg_env, org_overrides, settings_store):
    """Every write path leaves parseable YAML.

    The AI-models write is included deliberately: since REQ-1349 it lands in the org's storage, so
    what this asserts of it is that it leaves the deployment file alone.
    """
    client.put("/admin/security", json={"mode": "high"})
    client.put("/admin/ai-models", json={"nl": {"rate_limit": 30}})
    client.put("/admin/cache-storage", json={"materialized_views": {"default_ttl": 120}})
    parsed = yaml.safe_load(cfg_env.read_text())
    assert "nl" not in parsed
    assert org_overrides["nl"] == {"rate_limit": 30}


def teardown_module(_mod):
    # Drop test-registered providers so global registry state doesn't leak to other modules.
    import provisa.encryption.registry as reg

    for k in ("acme_hsm", "unavailable_kms"):
        reg._REGISTRY.pop(k, None)


# --- Live vendor model listing for the model picker (REQ-1399) ------------------


class TestVendorModelListing:
    """The Model field's options come from the vendor's own list-models API, so a model the
    vendor started serving after this build is selectable without a release."""

    def test_lists_the_models_the_vendor_serves(self, client, org_overrides, monkeypatch):
        import provisa.core.org_secrets as org_secrets_mod
        import provisa.llm.vendor_models as vendor_models_mod

        async def _keys(_db):
            return {"anthropic": "sk-ant-org"}

        seen: dict = {}

        async def _fetch(vendor, api_key, **_kw):
            seen["vendor"], seen["api_key"] = vendor, api_key
            return ["claude-haiku-4-5-20251001", "claude-opus-4-6"]

        monkeypatch.setattr(org_secrets_mod, "read_org_api_keys", _keys)
        monkeypatch.setattr(vendor_models_mod, "fetch_vendor_models", _fetch)

        r = client.get("/admin/ai-models/vendors/anthropic/models")
        assert r.status_code == 200
        assert r.json() == {
            "vendor": "anthropic",
            "models": ["claude-haiku-4-5-20251001", "claude-opus-4-6"],
        }
        # The ORG's key, not the deployment's — the picker lists what the org's queries reach.
        assert seen == {"vendor": "anthropic", "api_key": "sk-ant-org"}

    def test_vendor_without_a_listing_api_is_rejected(self, client, org_overrides):
        r = client.get("/admin/ai-models/vendors/ollama/models")
        assert r.status_code == 400
        # This bare app registers no ApiError handler (provisa.api.app does), so the machine
        # code is not in the body here — the message is.
        assert "publishes no list-models API" in r.json()["detail"]

    def test_vendor_with_no_key_anywhere_is_rejected(self, client, org_overrides, monkeypatch):
        from provisa.core.org_secrets import AiKeyRequired

        monkeypatch.delenv("CO_API_KEY", raising=False)
        # This bare app registers no handler for the refusal (provisa.api.app answers it 409).
        with pytest.raises(AiKeyRequired) as refused:
            client.get("/admin/ai-models/vendors/cohere/models")
        assert refused.value.code == "ai.key_required" and refused.value.vendor == "cohere"

    def test_a_vendor_rejecting_the_key_surfaces_as_502(self, client, org_overrides, monkeypatch):
        import httpx

        import provisa.core.org_secrets as org_secrets_mod
        import provisa.llm.vendor_models as vendor_models_mod

        async def _keys(_db):
            return {"openai": "sk-bad"}

        async def _fetch(_vendor, _api_key, **_kw):
            raise httpx.HTTPStatusError(
                "401",
                request=httpx.Request("GET", "https://api.openai.com/v1/models"),
                response=httpx.Response(401),
            )

        monkeypatch.setattr(org_secrets_mod, "read_org_api_keys", _keys)
        monkeypatch.setattr(vendor_models_mod, "fetch_vendor_models", _fetch)

        r = client.get("/admin/ai-models/vendors/openai/models")
        assert r.status_code == 502
        assert "rejected the model listing: HTTP 401" in r.json()["detail"]

    # --- Custom AI endpoints as a vendor (REQ-1790) ---

    def test_lists_the_models_a_custom_endpoint_serves(self, client, org_overrides, monkeypatch):
        import provisa.llm.vendor_models as vendor_models_mod

        org_overrides["ai_endpoints"] = [
            {
                "id": "my-gateway",
                "style": "openai",
                "base_url": "https://gw.internal/v1",
                "api_key_env": "MY_GATEWAY_KEY",
                "enabled": True,
            }
        ]
        monkeypatch.setenv("MY_GATEWAY_KEY", "gw-secret")

        seen: dict = {}

        async def _fetch(style, base_url, api_key, **_kw):
            seen["style"], seen["base_url"], seen["api_key"] = style, base_url, api_key
            return ["gpt-4o", "gpt-4o-mini"]

        monkeypatch.setattr(vendor_models_mod, "fetch_endpoint_models", _fetch)

        r = client.get("/admin/ai-models/vendors/my-gateway/models")
        assert r.status_code == 200
        assert r.json() == {"vendor": "my-gateway", "models": ["gpt-4o", "gpt-4o-mini"]}
        assert seen == {
            "style": "openai",
            "base_url": "https://gw.internal/v1",
            "api_key": "gw-secret",
        }

    def test_custom_endpoint_with_no_key_env_lists_unauthenticated(
        self, client, org_overrides, monkeypatch
    ):
        import provisa.llm.vendor_models as vendor_models_mod

        org_overrides["ai_endpoints"] = [
            {"id": "local-gw", "style": "openai", "base_url": "http://localhost:4000/v1"}
        ]
        seen: dict = {}

        async def _fetch(style, base_url, api_key, **_kw):
            seen["api_key"] = api_key
            return ["local-model"]

        monkeypatch.setattr(vendor_models_mod, "fetch_endpoint_models", _fetch)
        r = client.get("/admin/ai-models/vendors/local-gw/models")
        assert r.status_code == 200
        assert seen["api_key"] is None

    def test_custom_endpoint_missing_key_env_value_is_rejected(
        self, client, org_overrides, monkeypatch
    ):
        org_overrides["ai_endpoints"] = [
            {
                "id": "my-gateway",
                "style": "openai",
                "base_url": "https://gw.internal/v1",
                "api_key_env": "UNSET_GATEWAY_KEY_FOR_TEST",
            }
        ]
        monkeypatch.delenv("UNSET_GATEWAY_KEY_FOR_TEST", raising=False)
        from provisa.core.org_secrets import AiKeyRequired

        # The router's refusal; the API answers it 409 (provisa.api.app).
        with pytest.raises(AiKeyRequired) as refused:
            client.get("/admin/ai-models/vendors/my-gateway/models")
        assert refused.value.code == "ai.endpoint_key_unset"
        assert refused.value.params == {
            "vendor": "my-gateway",
            "field": "UNSET_GATEWAY_KEY_FOR_TEST",
        }

    def test_disabled_custom_endpoint_is_not_listable(self, client, org_overrides):
        org_overrides["ai_endpoints"] = [
            {"id": "off-gw", "style": "openai", "base_url": "https://gw", "enabled": False}
        ]
        r = client.get("/admin/ai-models/vendors/off-gw/models")
        assert r.status_code == 400
        assert "publishes no list-models API" in r.json()["detail"]

    def test_unknown_vendor_and_unknown_endpoint_id_is_rejected(self, client, org_overrides):
        r = client.get("/admin/ai-models/vendors/nonexistent/models")
        assert r.status_code == 400
        assert "publishes no list-models API" in r.json()["detail"]

    @pytest.mark.parametrize(
        "payload,expected",
        [
            ({"data": [{"id": "b"}, {"id": "a"}]}, ["a", "b"]),  # OpenAI / Anthropic
            ({"models": [{"name": "cmd-r"}]}, ["cmd-r"]),  # Cohere
            ([{"id": "z"}, "y"], ["y", "z"]),  # Together's bare list
        ],
    )
    def test_parses_every_list_models_response_shape(self, payload, expected):
        from provisa.llm.vendor_models import parse_model_ids

        assert parse_model_ids(payload) == expected

    def test_an_unrecognized_shape_raises_rather_than_listing_nothing(self):
        from provisa.llm.vendor_models import parse_model_ids

        # An empty catalog would read as "this vendor serves no models"; the shape is the defect.
        with pytest.raises(ValueError):
            parse_model_ids({"result": []})


# --- Apollo Federation subgraph: the org's sdl_role (REQ-259) ---------------


@pytest.fixture
def subgraph_org(org_overrides):
    from provisa.api.app import state

    state.settings_overrides = {}
    state.config = None
    state.roles = {"partner": {"id": "partner"}}
    return org_overrides


class TestSettingsFederation:
    def test_put_persists_the_orgs_whole_subgraph(self, client, subgraph_org):
        r = client.put(
            "/admin/settings", json={"federation": {"enabled": True, "sdl_role": "partner"}}
        )
        assert r.status_code == 200, r.text
        assert subgraph_org["federation"] == {
            "enabled": True,
            "subgraph_name": "provisa",
            "sdl_role": "partner",
        }
        assert set(r.json()["updated"]) == {"federation.enabled", "federation.sdl_role"}

    def test_enabled_without_an_sdl_role_refused(self, client, subgraph_org):
        r = client.put("/admin/settings", json={"federation": {"enabled": True}})
        assert r.status_code == 400
        assert "federation" not in subgraph_org

    def test_sdl_role_not_of_the_org_refused(self, client, subgraph_org):
        r = client.put(
            "/admin/settings", json={"federation": {"enabled": True, "sdl_role": "ghost"}}
        )
        assert r.status_code == 400
        assert "ghost" in r.text

    def test_the_former_name_is_no_setting(self, client, subgraph_org):
        r = client.put("/admin/settings", json={"federation": {"role": "partner"}})
        assert r.status_code == 400
        assert "federation" not in subgraph_org

    def test_unknown_field_refused(self, client, subgraph_org):
        r = client.put("/admin/settings", json={"federation": {"version": 2}})
        assert r.status_code == 400
        assert "version" in r.text
