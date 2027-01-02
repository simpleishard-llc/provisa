# Copyright (c) 2026 Kenneth Stott
# Canary: 3258bda8-e63b-4e74-a2f6-8e88b1fa5ad3
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""The CatalogReader port (REQ-2247, TERMS SOURCED FROM CATALOGS).

Inbound: ``read`` reads the values of the assets a Syncing entry links, for the import review
(REQ-2247); ``list_glossary`` reads a catalog's whole business glossary, so a term present only in the
catalog can become a draft Provisa term. Separate from the outbound ``MetadataExport`` port
(REQ-1068); an adapter that does both implements both.
"""

# Requirements: REQ-2247

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from provisa.api.metadata_export.model import MetadataSnapshot
    from provisa.api.metadata_export.sync_values import Key, SyncValue


class GlossaryListingUnsupported(NotImplementedError):  # REQ-2247
    """Raised when a catalog provider that cannot read its glossary is asked to list it."""

    def __init__(self, provider: str) -> None:
        self.provider = provider
        super().__init__(f"catalog provider {provider!r} is not supported for reading yet")


class GlossaryListingFailed(RuntimeError):  # REQ-2247
    """A catalog answered a glossary listing with an error, or with a term that cannot be read
    whole: never an empty or a shortened glossary."""


class BroaderTerm(NamedTuple):  # REQ-2247
    """A term another is a kind of in the catalog: its name, to show, and the catalog's own id for
    it, which says which term it is where two share a name."""

    name: str
    ref: str


@dataclass(frozen=True)
class CatalogTerm:  # REQ-2247
    """One term of a catalog's business glossary, as the catalog holds it.

    ``ref`` is the catalog's own id for the term (an OpenMetadata entity id, a DataHub URN), kept
    as the provenance of a term made from it. ``broader`` are the terms it is a kind of in the
    catalog: OpenMetadata's parent term, DataHub's IsA (Inherits) terms. ``definition`` is None
    when the catalog holds none. ``glossary`` names the glossary holding it in a catalog that has
    several (OpenMetadata); None in one whose ``ref`` says where the term is (a DataHub URN).
    """

    name: str
    definition: str | None
    broader: tuple[BroaderTerm, ...]
    ref: str
    glossary: str | None = None


class CatalogReader(ABC):  # REQ-2247
    """Abstract base for reading an external catalog's business glossary."""

    # Stable provider identifier, the same name the adapter is configured under.
    provider_name: str

    @abstractmethod
    async def list_glossary(self) -> list[CatalogTerm]:
        """Every term of the catalog's business glossary, all pages read."""
        ...

    @abstractmethod
    def publishes(self, org_id: str, term: CatalogTerm) -> bool:
        """Whether ``term`` is in the glossary Provisa publishes ``org_id``'s terms in, a group
        term of it included: one Provisa put there, so never new from the catalog (REQ-2247)."""
        ...

    @abstractmethod
    async def read(self, snapshot: MetadataSnapshot) -> dict[Key, SyncValue]:
        """The catalog's values for the tables, columns and terms of ``snapshot`` (REQ-2247), in
        the neutral form of :mod:`provisa.api.metadata_export.sync_values`, keyed the same way as
        Provisa's. An asset the catalog does not hold has no values; a failed read raises.

        Read through the same checked, pinned client the publish uses (SEC-H6/SEC-H6b)."""
        ...
