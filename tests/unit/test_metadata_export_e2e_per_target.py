# Copyright (c) 2026 Kenneth Stott
# Canary: 936489e7-8314-4652-a2bd-1707b511eb30
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""REQ-2119: every metadata export target is proven against its real service, and wired.

Each target below has an end-to-end test of its own, ``tests/integration/
test_metadata_export_<provider>_e2e.py``, publishing through the production path and reading the
result back from the real service. Every registered provider is named by the wiring test
(``test_metadata_export_wiring.py``): an HTTP target it publishes to on a socket, or a target
publishing inside its engine, whose wiring proof is its own end-to-end test. A provider with an
end-to-end test is not labelled beta (``MetadataExport.beta``: not yet proven against a live
instance). Read from the sources here, so a target added without its proof fails in the unit run.
"""

# Requirements: REQ-2119

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from provisa.api.metadata_export.registry import beta_providers, registered_providers

pytestmark = pytest.mark.unit

_INTEGRATION = Path(__file__).resolve().parents[1] / "integration"
_WIRING = _INTEGRATION / "test_metadata_export_wiring.py"

#: The targets with a real-service end-to-end test: the self-hostable ones in containers the test
#: starts, the cloud ones against the project's own accounts.
PROVEN = (
    "atlas",
    "datahub",
    "dataplex",
    "datazone",
    "openlineage",
    "openmetadata",
    "purview",
    "snowflake_horizon",
    "unity_catalog",
)


def _e2e(provider: str) -> Path:
    return _INTEGRATION / f"test_metadata_export_{provider}_e2e.py"


def _wiring_tables() -> dict[str, dict]:
    """HTTP_TARGETS and ENGINE_NATIVE from the wiring test, read as literals."""
    tree = ast.parse(_WIRING.read_text(), filename=str(_WIRING))
    found: dict[str, dict] = {}
    for node in tree.body:
        target = node.target if isinstance(node, ast.AnnAssign) else None
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        if isinstance(target, ast.Name) and target.id in {"HTTP_TARGETS", "ENGINE_NATIVE"}:
            assert node.value is not None
            found[target.id] = ast.literal_eval(node.value)
    assert set(found) == {"HTTP_TARGETS", "ENGINE_NATIVE"}, sorted(found)
    return found


@pytest.mark.parametrize("provider", PROVEN)
def test_a_proven_target_has_its_real_service_e2e_test(provider):
    path = _e2e(provider)
    assert path.is_file(), f"{provider}: no end-to-end test at {path.name}"
    assert "# Requirements:" in path.read_text() and "REQ-2119" in path.read_text(), path.name


def test_every_proven_target_is_a_registered_provider():
    assert not sorted(set(PROVEN) - set(registered_providers()))


def test_every_registered_provider_is_named_by_the_wiring_test():
    tables = _wiring_tables()
    named = set(tables["HTTP_TARGETS"]) | set(tables["ENGINE_NATIVE"])
    unwired = sorted(set(registered_providers()) - named)
    assert not unwired, f"metadata export targets the wiring test never publishes to: {unwired}"


def test_an_engine_native_targets_wiring_proof_is_its_own_e2e_test():
    for provider, proof in _wiring_tables()["ENGINE_NATIVE"].items():
        assert proof == f"tests/integration/{_e2e(provider).name}", (provider, proof)
        assert _e2e(provider).is_file(), (provider, proof)


def test_a_target_proven_against_its_service_is_not_labelled_beta():
    labelled = sorted(set(PROVEN) & set(beta_providers()))
    assert not labelled, f"targets with a real-service e2e test still labelled beta: {labelled}"
