# Copyright (c) 2026 Kenneth Stott
# Canary: 3f3bcf57-9b9a-4f7c-a6c0-48834188101f
# Canary: placeholder
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The org ``acme``'s vault for an SAP source's tests. A built-in host reads its credential through
Provisa's services at each call (REQ-2267), which resolve it in the org's vault and audit the read;
these tests run without an admin plane, so the vault is this double."""

from __future__ import annotations


def org_vault(monkeypatch) -> list:
    """Stand the org ``acme``'s vault in for the services' credential reads. It stores nothing, so
    the ``${env:...}`` references resolve from the environment; each read is audited into the
    list returned as ``(source, name, outcome)``."""
    from provisa.codesource import services
    from provisa.core import secrets_store

    audited: list = []

    async def decrypted(admin_db, org_id, owner_id):
        assert org_id == "acme", org_id
        return {}

    async def audit(grant, name, outcome):
        audited.append((grant.source_id, name, outcome))

    monkeypatch.setattr(secrets_store, "_decrypted", decrypted)
    monkeypatch.setattr(services, "_audit", audit)
    return audited
