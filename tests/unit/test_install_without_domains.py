# Copyright (c) 2026 Kenneth Stott
# Canary: c4a5c0ab-2cc1-4219-b8ba-728ff6e999ad
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A fresh install runs with naming.use_domains false (REQ-2400 item 1).

The shipped install configs put every table under the default domain and keep domains out of the
served names: a table registered on a fresh install with no domain step serves ``taxiTrips``, not
``t__taxiTrips``. The domain prefix the files keep only takes effect once Admin > Domains turns
domains on."""

# Requirements: REQ-2400

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from provisa.compiler.introspect import ColumnMetadata
from provisa.core import domain_policy
from provisa.core.config_loader import parse_config_dict
from provisa.core.org_settings import declared_org_naming

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_INSTALL_CONFIGS = (
    "config/provisa-install-base.yaml",
    "config/provisa-control-plane-base.yaml",
)


@pytest.fixture(autouse=True)
def _inert_policy():
    domain_policy.reset()
    yield
    domain_policy.reset()


def _parsed(rel: str):
    return parse_config_dict(yaml.safe_load((_REPO / rel).read_text()))


@pytest.mark.parametrize("rel", _INSTALL_CONFIGS)
def test_an_install_config_ships_with_domains_off(rel):
    cfg = _parsed(rel)
    assert cfg.naming.use_domains is False
    assert cfg.domains == []
    assert {t.domain_id for t in cfg.tables} <= {cfg.naming.default_domain}
    # The org seeded from the file holds the mode as its own, which is what every build reads.
    assert declared_org_naming(cfg)["use_domains"] is False


def _served_root_fields(cfg, monkeypatch) -> set[str]:
    """The Query root fields a fresh install built from ``cfg`` serves once tlc's trips table is
    registered with no domain named, as the registration flow does when domains are off."""
    from provisa.api.app_schema_build import _resolve_naming_config
    from provisa.compiler.schema_gen import SchemaInput, generate_schema
    from provisa.core import request_context

    domain_policy.configure(cfg.naming.use_domains, cfg.naming.default_domain)
    domain_id = domain_policy.table_domain_id(None, "taxi_trips")
    monkeypatch.setattr(
        request_context, "acting_org_overrides", lambda: {"naming": declared_org_naming(cfg)}
    )
    domain_prefix, _ = _resolve_naming_config(None)
    schema = generate_schema(
        SchemaInput(
            tables=[
                {
                    "id": 1,
                    "source_id": "tlc-pg",
                    "domain_id": domain_id,
                    "schema_name": "public",
                    "table_name": "taxi_trips",
                    "columns": [{"column_name": "trip_id", "visible_to": ["admin"]}],
                    "write_ops": [],
                    "write_returns_rows": False,
                    "write_refused_forms": [],
                }
            ],
            relationships=[],
            column_types={
                1: [ColumnMetadata(column_name="trip_id", data_type="integer", is_nullable=False)]
            },
            naming_rules=[],
            role={
                "id": "admin",
                "capabilities": ["query_development"],
                "domain_access": ["*"],
            },
            domains=[{"id": domain_id}],
            domain_prefix=domain_prefix,
        )
    )
    return set(schema.query_type.fields)


def test_a_fresh_install_serves_taxi_trips_without_a_domain_prefix(monkeypatch):
    fields = _served_root_fields(_parsed("config/provisa-install-base.yaml"), monkeypatch)
    assert "taxiTrips" in fields
    assert not any(f.endswith("__taxiTrips") for f in fields)


# REQ-2400 (amended 2026-12-11): the install default governs only an org whose config states no
# mode. The --demo install and every named demo state use_domains true and keep their domains.
_DOMAIN_CONFIGS = (
    "config/provisa-install.yaml",
    "config/provisa-sandbox-regions.yaml",
    *sorted(str(p.relative_to(_REPO)) for p in (_REPO / "demo" / "named").glob("*/config.yaml")),
)


@pytest.mark.parametrize("rel", _DOMAIN_CONFIGS)
def test_the_demo_installs_and_named_demos_state_domains_on(rel):
    naming = yaml.safe_load((_REPO / rel).read_text())["naming"]
    assert naming["use_domains"] is True


def test_the_demo_install_keeps_its_domains_and_prefixed_names():
    cfg = _parsed("config/provisa-install.yaml")
    assert cfg.naming.use_domains is True
    assert cfg.naming.domain_prefix is True
    assert {"pet-store", "shelter"} <= {d.id for d in cfg.domains}
    assert declared_org_naming(cfg)["use_domains"] is True
