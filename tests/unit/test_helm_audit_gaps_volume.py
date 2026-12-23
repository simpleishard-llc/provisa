# Copyright (c) 2026 Kenneth Stott
# Canary: 99aa0b3f-adcf-490f-b9df-c58a0f7b9387
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a pod could not write to the audit log outlives the pod (REQ-2410): the chart keeps the
server's gap folder on a persistent volume every replica mounts."""

# Requirements: REQ-2410

from __future__ import annotations

from pathlib import Path

import pytest

from provisa.audit import gap_files
from tests.unit.test_helm_auth import _LOCAL, _documents, _render


def _rendered(*sets: str) -> list[dict]:
    rendered = _render(*_LOCAL, *sets)
    assert rendered.returncode == 0, rendered.stderr
    return list(_documents(rendered.stdout))


def _pod(documents: list[dict]) -> dict:
    (deployment,) = [
        d
        for d in documents
        if d.get("kind") == "Deployment"
        and any(c["name"] == "provisa" for c in d["spec"]["template"]["spec"]["containers"])
    ]
    return deployment["spec"]["template"]["spec"]


def _claim_of_the_gap_folder(pod: dict, monkeypatch: pytest.MonkeyPatch) -> str | None:
    """The claim the folder the server uses is on, as the pod's environment and mounts place it."""
    (container,) = [c for c in pod["containers"] if c["name"] == "provisa"]
    env = {e["name"]: e.get("value") for e in container["env"]}
    if "PROVISA_DATA_DIR" not in env:
        return None
    monkeypatch.setenv("PROVISA_DATA_DIR", env["PROVISA_DATA_DIR"])
    folder = gap_files.folder()
    mounts = [
        m for m in container["volumeMounts"] if Path(m["mountPath"]) in (folder, *folder.parents)
    ]
    if not mounts:
        return None
    nearest = max(mounts, key=lambda m: len(m["mountPath"]))
    (volume,) = [v for v in pod["volumes"] if v["name"] == nearest["name"]]
    return volume.get("persistentVolumeClaim", {}).get("claimName")


def _claims(documents: list[dict]) -> dict[str, dict]:
    return {d["metadata"]["name"]: d for d in documents if d.get("kind") == "PersistentVolumeClaim"}


def test_by_default_the_gap_folder_is_on_a_claim_every_replica_mounts(monkeypatch):
    documents = _rendered()
    pod = _pod(documents)
    name = _claim_of_the_gap_folder(pod, monkeypatch)
    assert name == "rel-provisa-audit-gaps"
    claim = _claims(documents)[name]
    assert claim["spec"]["accessModes"] == ["ReadWriteMany"]
    assert claim["metadata"]["annotations"]["helm.sh/resource-policy"] == "keep"
    assert pod["securityContext"]["fsGroup"] == 1000  # the containers do not run as root


def _strategy(documents: list[dict]) -> str | None:
    (deployment,) = [
        d
        for d in documents
        if d.get("kind") == "Deployment" and d["metadata"]["name"] == "rel-provisa"
    ]
    return deployment["spec"].get("strategy", {}).get("type")


def test_one_replica_needs_no_shared_storage_and_stops_before_its_successor_starts():
    documents = _rendered("provisa.replicaCount=1,provisa.hpa.enabled=false")
    claim = _claims(documents)["rel-provisa-audit-gaps"]
    assert claim["spec"]["accessModes"] == ["ReadWriteOnce"]
    assert _strategy(documents) == "Recreate"
    assert _strategy(_rendered()) is None


@pytest.mark.parametrize("several", ["provisa.replicaCount=3", "provisa.hpa.enabled=true"])
def test_several_replicas_share_a_claim_and_none_only_one_node_mounts(several):
    one = "provisa.replicaCount=1,provisa.hpa.enabled=false"
    claim = _claims(_rendered(one, several))["rel-provisa-audit-gaps"]
    assert claim["spec"]["accessModes"] == ["ReadWriteMany"]
    refused = _render(*_LOCAL, several, "provisa.auditGaps.volume.accessMode=ReadWriteOnce")
    assert refused.returncode != 0
    assert "every replica must mount the same volume" in refused.stderr


def test_the_access_mode_given_is_used():
    documents = _rendered(
        "provisa.replicaCount=1,provisa.hpa.enabled=false,"
        "provisa.auditGaps.volume.accessMode=ReadWriteMany"
    )
    claim = _claims(documents)["rel-provisa-audit-gaps"]
    assert claim["spec"]["accessModes"] == ["ReadWriteMany"]
    assert _strategy(documents) is None


def test_a_data_volume_holds_the_gap_folder_itself(monkeypatch):
    documents = _rendered("encryption.dataVolume.enabled=true")
    pod = _pod(documents)
    assert _claim_of_the_gap_folder(pod, monkeypatch) == "rel-provisa-data"
    assert "rel-provisa-audit-gaps" not in _claims(documents)
    assert "fsGroup" not in pod["securityContext"]


def test_beside_the_shared_file_folders_and_on_a_claim_the_operator_has(monkeypatch):
    documents = _rendered(
        "provisa.orgFiles.sharedVolume.enabled=true,provisa.auditGaps.volume.existingClaim=mine",
    )
    assert _claim_of_the_gap_folder(_pod(documents), monkeypatch) == "mine"
    assert "rel-provisa-audit-gaps" not in _claims(documents)


def test_turned_off_there_is_no_claim(monkeypatch):
    documents = _rendered("provisa.auditGaps.volume.enabled=false")
    assert _claim_of_the_gap_folder(_pod(documents), monkeypatch) is None
    assert "rel-provisa-audit-gaps" not in _claims(documents)
