# Copyright (c) 2026 SimpleIsHard LLC
# Canary: 0257f15f-8f08-4254-8456-6706ccb830ad
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""Which source types read a business application (REQ-2282), listed once, here.

An application's connector says which of its tables' columns are prose; the prose of a database,
a warehouse, a file or a stream is found from a sample of its values
(:mod:`provisa.entities.prose`). A generic API (OpenAPI, GraphQL, gRPC) is listed with them: it is
how a branded application is read, and a read of it is a call of its API, never a sample.
"""

# Requirements: REQ-2282, REQ-2251

from __future__ import annotations

from provisa.core.source_type_descriptor import descriptor

APPLICATION_TYPES: frozenset[str] = frozenset(
    {
        "airtable",
        "auth0",
        "aws_cognito",
        "calcom",
        "calendly",
        "clerk",
        "cloudops",
        "google_workspace",
        "graphql_remote",
        "gravatar",
        "grpc_remote",
        "hubspot",
        "infura",
        "jira",
        "microsoft_365",
        "notion",
        "odata",
        "openapi",
        "orb",
        "paddle",
        "quickbooks",
        "salesforce",
        "servicenow",
        "sharepoint",
        "slack",
    }
)


def prose_is_sampled(source_type: str) -> bool:
    """Whether the prose of a ``source_type`` table is found from a sample of its values: not an
    application's, and not one whose connector supplies its tables' tags (REQ-1375)."""
    return source_type not in APPLICATION_TYPES and descriptor(source_type).supplied_tags is None
