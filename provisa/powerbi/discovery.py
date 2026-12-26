# Copyright (c) 2026 Kenneth Stott
# Canary: b3d61f8a-0e27-4c94-a5b8-7f2c9e1d4a06
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""A Power BI source's semantic models, read for discovery (REQ-2495): its type's ``bi_models``
(provisa/core/source_type_descriptor.py). The APIs are read in the server with the source's own
client secret, its reference resolved now, exactly as its code reads them."""

# Requirements: REQ-2495
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from provisa.discovery.bi_model import BIModel


class SourceMissing(LookupError):
    """No registered Power BI source of that id."""


async def models(state: Any, source_id: str) -> tuple[BIModel, ...]:
    """The semantic models of the Power BI source ``source_id``."""
    from provisa.core.secrets_store import resolved_credential
    from provisa.federation.registry_view import registered_sources
    from provisa.powerbi.code_source import CREDENTIAL_FIELD, configuration, read_snapshot, settings

    found = [s for s in await registered_sources(state) if s.id == source_id]
    if not found:
        raise SourceMissing(f"no registered source {source_id}")
    source = found[0]
    if source.path is None:
        raise SourceMissing(f"the Power BI source {source_id} names no REST API root")
    config = configuration(source_id, await resolved_credential(source.path), source.mapping)
    secret = await resolved_credential(config["auth"][CREDENTIAL_FIELD])
    snap = await read_snapshot(source_id, settings(config, secret), datetime.now(UTC))
    return snap.models
