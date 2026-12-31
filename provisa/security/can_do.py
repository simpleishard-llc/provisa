# Copyright (c) 2026 Kenneth Stott
# Canary: a17c5e93-0b6d-4e28-9f41-d3c86a520be7
#
# This source code is licensed under the Business Source License 1.1
# found in the LICENSE file in the root directory of this source tree.
#
# NOTICE: Use of this software for training artificial intelligence or
# machine learning models is strictly prohibited without explicit written
# permission from the copyright holder.

"""What a set of rights lets a person do, said in words (REQ-2082, REQ-2246).

``SAID`` holds one short phrase for each right, written beforehand, and whether the right is held
in domains or across the org. ``reach`` pairs each right a role set carries with the domains of the
roles that carry it, as every gate does (``domain_access_for_capability``), never with the domains
of another role. Two readers: ``describe_role`` (``can_do``) and the profile of the person in
Polly's instructions (``provisa.api.mcp.polly_person``).
"""

# Requirements: REQ-2082, REQ-2246

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, NamedTuple

from provisa.core.env_authority import domains_within
from provisa.security.rights import (
    Capability,
    capabilities_for_claims,
    domain_access_for_capability,
    domain_access_for_claims,
    platform_rights_in,
)


class Said(NamedTuple):
    """A right in words. ``by_domain``: it is held in the domains of the role that carries it;
    otherwise across the org (or, for a platform right, the deployment)."""

    action: str
    by_domain: bool = False


# Each right's phrase. A right about the data a person is served, not about what they may do, is in
# ``_ABOUT_DATA`` instead: naming it would say why a result was narrowed (REQ-2082).
SAID: dict[str, Said] = {
    "source_registration": Said("register, change and remove data sources"),
    "table_registration": Said("register, change and remove tables", True),
    "create_relationship": Said("define relationships between tables", True),
    "access_config": Said("set row rules and other access settings", True),
    "query_development": Said("use the query development features"),
    "approve_view": Said("approve views", True),
    "usage": Said("run queries on governed data", True),
    "approve_relationship": Said("approve relationships", True),
    "create_view": Said("create views and metrics", True),
    "materialize_view": Said(
        "materialize views, which releases their data from its sources' rules", True
    ),
    "column_grant": Said("set which roles read a column", True),
    "user_management": Said("manage the organization's users and their roles"),
    "assign_entitlements": Said("set a member's allow and deny lists"),
    "masking_config": Said("set column masks", True),
    "platform_settings": Said("change the whole deployment's settings"),
    "cross_org": Said("act in organizations they are not a member of"),
    "org_settings": Said("change this organization's settings"),
    "observability": Said("see performance, health and traces"),
    "environment_management": Said("create and delete any environment"),
    "environment_owned_management": Said("create environments and delete their own"),
    "environment_switch": Said("work in environments other than production"),
    "environment_data": Said("change an environment's data choices"),
    "sensitive_data": Said("mark columns sensitive and change how they are hidden", True),
    "glossary_read": Said("read the business glossary"),
    "glossary_rw": Said("edit the glossary", True),
    "org_glossary_rw": Said("edit any glossary term in the organization"),
    "data_product_read": Said("see data products"),
    "data_product_rw": Said("create, edit and delete data products", True),
    "agent_rw": Said("create, edit and delete agents", True),
    "data_product_owner": Said("own data products and approve access to them", True),
    "relationship_owner": Said("own relationships and approve access to them", True),
    "metric_owner": Said("own metrics", True),
    "domain_steward": Said("steward domains", True),
    "term_owner": Said("own glossary terms and approve changes to them", True),
    "judgment_basis_owner": Said("own judgment bases"),
    "lineage_report": Said("send OpenLineage run events"),
    "dq_read": Said("read data quality checks and their results", True),
    "dq_rw": Said("manage data quality checks, expectations and promises", True),
    "write": Said("write data where a table's write grant names the role", True),
    "command_execution": Said("run the commands assigned to the role", True),
    "data_residency": Said("set the region data is kept in"),
    "chat": Said("use Provisa's chats"),
}
_ABOUT_DATA = frozenset(
    {"full_results", "view_governance", "catalog_read", "no_aggregations", "ignore_relationships"}
)

# Rights held over one object or granted table by table, or by a tool's own account: a person
# without one lacks no kind of action, so it is never said that they do.
_NOT_SAID_LACKING = frozenset(
    {
        "data_product_owner",
        "relationship_owner",
        "metric_owner",
        "domain_steward",
        "term_owner",
        "judgment_basis_owner",
        "lineage_report",
        "write",
        "usage",
        "command_execution",
        "cross_org",
    }
)


def check_said(rights: set[str]) -> None:
    """Refuse a build with a right that has no phrase, or a phrase for no right."""
    said = SAID.keys() | _ABOUT_DATA
    if said != rights or SAID.keys() & _ABOUT_DATA:
        raise RuntimeError(
            f"rights with no words (can_do.SAID): {sorted(rights - said)}; words for no right: "
            f"{sorted(said - rights)}; in both tables: {sorted(SAID.keys() & _ABOUT_DATA)}"
        )


check_said({c.value for c in Capability})


def words(right: str) -> str:
    return f"{SAID[right].action} ({right})"


def rights_of(state: Any, roles: Iterable[str]) -> frozenset[str]:
    """The rights ``roles`` carry in the org acted in, with the platform rights they carry in the
    deployment's own definitions, where those are read (REQ-1327)."""
    held = list(roles)
    return frozenset(
        capabilities_for_claims(held, state.roles)
        | platform_rights_in(capabilities_for_claims(held, state.platform_roles))
    )


def reach(
    state: Any, roles: Iterable[str], rights: frozenset[str]
) -> dict[str, frozenset[str] | None]:
    """The domains each of ``rights`` held by domain reaches for ``roles``: None for every domain.
    A right no role carries is one owning the environment confers (REQ-1528), held in the domains
    the roles reach; a right reaching no domain is left out."""
    held = list(roles)
    out: dict[str, frozenset[str] | None] = {}
    for right in sorted(rights & SAID.keys()):
        if not SAID[right].by_domain:
            continue
        access = (
            domain_access_for_capability(held, state.roles, right)
            if right in capabilities_for_claims(held, state.roles)
            else domain_access_for_claims(held, state.roles)
        )
        within = domains_within(sorted(access))
        if within is None or within:
            out[right] = within
    return out


def grouped(
    reached: dict[str, frozenset[str] | None],
) -> tuple[list[str], list[tuple[list[str], list[str]]]]:
    """The rights held in every domain, and the rest by the domains they are held in alike."""
    everywhere = sorted(r for r, within in reached.items() if within is None)
    groups: dict[tuple[str, ...], list[str]] = {}
    for right, within in sorted(reached.items()):
        if within is not None:
            groups.setdefault(tuple(sorted(within)), []).append(right)
    return everywhere, [(list(domains), held) for domains, held in sorted(groups.items())]


def across_org(rights: frozenset[str]) -> list[str]:
    return sorted(r for r in rights & SAID.keys() if not SAID[r].by_domain)


def lacking(held: Iterable[str]) -> list[str]:
    """The rights whose kind of action a person holding ``held`` may not do."""
    return sorted(SAID.keys() - _NOT_SAID_LACKING - set(held))


def can_do(state: Any, roles: Iterable[str], owned: frozenset[str]) -> dict[str, Any]:
    """The actions ``roles`` allow, in each domain and across the org (REQ-2082). ``owned``: the
    rights owning the environment served confers. Only what may be done: nothing about data the
    roles are not served, and no action they lack."""
    held = list(roles)
    rights = rights_of(state, held) | owned
    return said(rights, reach(state, held, rights))


def said(rights: frozenset[str], reach: dict[str, frozenset[str] | None]) -> dict[str, Any]:
    """:func:`can_do` of ``rights`` and where each held by domain reaches."""
    everywhere, groups = grouped(reach)
    return {
        "across_the_org": [words(r) for r in across_org(rights)],
        "in_every_domain": [words(r) for r in everywhere],
        "in_domains": [
            {"domains": domains, "actions": [words(r) for r in held_there]}
            for domains, held_there in groups
        ],
    }
