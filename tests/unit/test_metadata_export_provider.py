# Copyright (c) 2026 Kenneth Stott
# Canary: 7c90db9f-cdad-4fd2-ab8d-02110a73c527
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""MetadataExport port, registry and config tests (REQ-1068)."""

from __future__ import annotations

import logging

import pytest
from pydantic import ValidationError

from provisa.api.metadata_export import registry as registry_module
from provisa.api.metadata_export.model import AssetKind, AssetRef, MetadataSnapshot
from provisa.api.metadata_export.provider import (
    AssetError,
    MetadataExport,
    MetadataExportNotConfiguredError,
    PublishResult,
)
from provisa.api.metadata_export.registry import (
    metadata_export,
    register_provider,
    registered_providers,
)
from provisa.core.models import (
    CatalogConnection,
    CatalogsConfig,
    MetadataExportTarget,
)


@pytest.fixture()
def isolated_registry(monkeypatch):
    """A registry with only the providers a test registers itself."""
    monkeypatch.setattr(registry_module, "_PROVIDERS", {})
    return registry_module


def _stub(name: str) -> type[MetadataExport]:
    class _Stub(MetadataExport):
        provider_name = name

        async def publish(self, snapshot: MetadataSnapshot) -> PublishResult:
            return PublishResult(provider_name=name, published=snapshot.asset_count())

        async def health(self) -> None:
            return None

    _Stub.__name__ = f"Stub_{name}"
    return _Stub


def _target(**overrides) -> MetadataExportTarget:
    base = {"id": "catalog", "provider": "stub", "endpoint": "https://catalog.example.com"}
    base.update(overrides)
    return MetadataExportTarget(**base)


# ---------------------------------------------------------------------------
# Registry (REQ-1068)
# ---------------------------------------------------------------------------


def test_factory_resolves_each_registered_name(isolated_registry):
    for name in ("openlineage", "openmetadata", "atlas"):
        isolated_registry.register_provider(_stub(name))
    assert isolated_registry.registered_providers() == ["atlas", "openlineage", "openmetadata"]
    for name in ("openlineage", "openmetadata", "atlas"):
        provider = isolated_registry.metadata_export(_target(provider=name))
        assert provider.provider_name == name


def test_unknown_provider_is_refused_at_construction(isolated_registry):
    isolated_registry.register_provider(_stub("openlineage"))
    with pytest.raises(MetadataExportNotConfiguredError) as exc:
        isolated_registry.metadata_export(_target(provider="nope"))
    assert "nope" in str(exc.value)
    assert "openlineage" in str(exc.value)


def test_a_configuration_stating_the_org_wide_export_schedule_is_refused_by_name():
    # REQ-1072, REQ-2247: the schedule is each Syncing entry's own; a file stating the former one is
    # told where it goes rather than read past.
    from provisa.core.config_loader import parse_config_dict

    with pytest.raises(ValueError) as exc:
        parse_config_dict({"metadata_export": {"reconcile_cron": "0 * * * *"}})
    assert "metadata_export.reconcile_cron is no longer a setting" in str(exc.value)
    assert "Set export_cron on each entry" in str(exc.value)


def test_provider_without_a_name_fails_registration(isolated_registry):
    class Nameless(MetadataExport):
        async def publish(self, snapshot):  # pragma: no cover - never constructed
            ...

        async def health(self):  # pragma: no cover - never constructed
            ...

    with pytest.raises(ValueError, match="provider_name"):
        isolated_registry.register_provider(Nameless)


def test_duplicate_provider_name_fails_registration(isolated_registry):
    isolated_registry.register_provider(_stub("atlas"))
    with pytest.raises(ValueError, match="already registered"):
        isolated_registry.register_provider(_stub("atlas"))


def test_register_provider_is_idempotent_for_the_same_class(isolated_registry):
    cls = _stub("atlas")
    isolated_registry.register_provider(cls)
    isolated_registry.register_provider(cls)
    assert isolated_registry.registered_providers() == ["atlas"]


def test_module_level_factory_is_the_same_function():
    # The package re-exports the factory; tests that patch the module must patch the one
    # callers reach.
    assert metadata_export is registry_module.metadata_export
    assert register_provider is registry_module.register_provider
    assert registered_providers is registry_module.registered_providers


# ---------------------------------------------------------------------------
# Config (REQ-1068)
# ---------------------------------------------------------------------------


def test_a_target_without_provider_or_endpoint_is_rejected():
    with pytest.raises(ValidationError, match="provider"):
        MetadataExportTarget(id="catalog", endpoint="https://catalog.example.com")
    with pytest.raises(ValidationError, match="has no endpoint"):
        MetadataExportTarget(id="catalog", provider="atlas")
    # REQ-1635: an engine-native target has no endpoint to give.
    assert MetadataExportTarget(id="horizon", provider="snowflake_horizon").endpoint == ""


def test_several_targets_one_provider_among_them_each_named_once():  # REQ-2118, REQ-2122
    entry = {"type": "data_catalog", "direction": "export", "provider": "openmetadata"}
    two = CatalogsConfig.model_validate(
        {
            "catalogs": [
                {**entry, "id": "om-prod", "endpoint": "https://a.example", "domains": ["sales"]},
                {**entry, "id": "om-lab", "endpoint": "https://b.example", "domains": ["sales"]},
            ]
        }
    )
    assert [(t.id, t.endpoint) for t in two.export_targets()] == [
        ("om-prod", "https://a.example"),
        ("om-lab", "https://b.example"),
    ]
    with pytest.raises(ValidationError, match="entries named twice: om"):
        CatalogsConfig.model_validate(
            {
                "catalogs": [
                    {**entry, "id": "om", "endpoint": "https://a.example", "domains": ["a"]},
                    {
                        **entry,
                        "id": "om",
                        "provider": "datahub",
                        "endpoint": "https://b.example",
                        "domains": ["a"],
                    },
                ]
            }
        )


def test_a_publish_to_one_entry_names_an_entry_of_the_org():  # REQ-2122, REQ-2247
    with pytest.raises(KeyError, match="gone"):
        CatalogsConfig().export_targets(only="gone")


def test_a_catalog_serves_at_least_one_domain():  # REQ-2122
    with pytest.raises(ValidationError, match="assigned to no domain"):
        CatalogConnection(
            id="om",
            type="data_catalog",
            direction="both",
            provider="openmetadata",
            endpoint="https://a.example",
            domains=[],
        )


def test_an_org_with_no_entry_publishes_nowhere():
    assert CatalogsConfig().export_targets() == []


def test_credentials_are_redacted_in_repr_and_logs(caplog):
    config = _target(
        api_key="sk-live-do-not-print",
        token="tok-do-not-print",
        entra_client_secret="entra-do-not-print",
    )
    rendered = f"{config!r} {config!s} {config.model_dump()}"
    for secret in ("sk-live-do-not-print", "tok-do-not-print", "entra-do-not-print"):
        assert secret not in rendered
    assert config.api_key.get_secret_value() == "sk-live-do-not-print"

    with caplog.at_level(logging.INFO):
        logging.getLogger(__name__).info("export config: %s", config)
    assert "sk-live-do-not-print" not in caplog.text


def test_the_entries_are_mounted_on_provisa_config_and_no_export_section_is():
    from provisa.core.models import ProvisaConfig

    assert "catalogs" in ProvisaConfig.model_fields
    assert "metadata_export" not in ProvisaConfig.model_fields


# ---------------------------------------------------------------------------
# PublishResult (REQ-1068)
# ---------------------------------------------------------------------------


def test_publish_result_surfaces_partial_failure():
    ref = AssetRef(kind=AssetKind.COLUMN, parts=("pg", "orders", "total"))
    result = PublishResult(
        provider_name="atlas",
        published={"table": 10, "column": 160},
        errors=[AssetError(asset=ref, message="type not registered")],
    )
    assert result.ok is False
    assert result.total_published() == 170
    assert result.errors[0].asset.fqn() == "pg.orders.total"


def test_publish_result_with_no_errors_is_ok():
    assert PublishResult(provider_name="atlas", published={"table": 1}).ok is True
