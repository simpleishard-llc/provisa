// Copyright (c) 2026 Kenneth Stott
// Canary: 6f0b3d18-72c4-4e9a-b5d1-90ae7c3f214b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { Capability, Role } from "../types/auth";

/**
 * Does this capability set confer `cap`? Only by holding it: no capability stands in for another
 * (REQ-1327), exactly as on the server, where every gate names the right it reads.
 *
 * A plain function rather than only the `useCapability` hook because the same question has to be
 * answered outside a render — choosing which route to ENTER a nav group on cannot call a hook per
 * candidate item.
 */
export function hasCapability(capabilities: string[], cap: Capability): boolean {
  return capabilities.includes(cap);
}

/**
 * REQ-1361: a gate that a second right also opens.
 *
 * A surface can carry two things gated differently — the org's vault under `org_settings`, the
 * deployment's choice of secrets service under `platform_settings` — and the entry belongs in the
 * menu when EITHER is reachable. Platform authority is not org authority: a platform administrator
 * reaches the second half and never the first, because the client says exactly what the server
 * says and neither lets one right answer for another.
 */
export interface CapabilityRequirement {
  /** `null`: the surface asks no right, and every member of the org opens it (REQ-1327). */
  capability: Capability | null;
  orCapability?: Capability;
  /** REQ-1944: further rights, any one of which also opens the surface. */
  anyOf?: Capability[];
  /** REQ-1327: a right needed besides whichever of the above opened the surface. */
  andCapability?: Capability;
  /** REQ-1327: rights that, held together, also open the surface: a page with an org half beside
   * a half on the deployment check, which is two rights. */
  orAllOf?: Capability[];
}

/**
 * REQ-1327: the requirement of a row of the admin route table. A platform route asks the deployment
 * check -- `platform_settings` and `cross_org`, as require_deployment_settings does -- so a
 * single-tenant org admin, who holds `platform_settings` alone, is never shown a page it cannot use.
 */
export function routeRequirement(capability: Capability | null): CapabilityRequirement {
  return capability === "platform_settings"
    ? { capability, andCapability: "cross_org" }
    : { capability };
}

/**
 * REQ-1944: the governance rights that change how a table's columns are hidden -- grants, masks,
 * sensitive columns' fakes and tags. Each opens the Tables surface without `table_registration`;
 * the holder edits only those fields, in the domains its roles reach.
 */
export const HIDING_RIGHTS: Capability[] = [
  "masking_config",
  "column_grant",
  "access_config",
  "sensitive_data",
];

/** REQ-1944: who reaches the Tables surface -- the table editor, or a holder of a hiding right. */
export const TABLES_SURFACE: CapabilityRequirement = {
  capability: "table_registration",
  anyOf: HIDING_RIGHTS,
};

/**
 * REQ-1327: the rights that open the Import page -- any one of the rights an imported object's own
 * admin edit asks (import_router.IMPORT_RIGHTS). Applying checks each declared object's right.
 */
export const IMPORT_RIGHTS: Capability[] = [
  "agent_rw", // REQ-2465: an imported agent
  "column_grant", // REQ-2278: an imported hide column rule
  "create_relationship",
  "data_product_rw",
  "glossary_rw",
  "masking_config",
  "org_settings",
  "query_development", // REQ-1327: an imported trigger
  "source_registration",
  "table_registration",
  "user_management",
];

export const IMPORT_SURFACE: CapabilityRequirement = {
  capability: "table_registration",
  anyOf: IMPORT_RIGHTS,
};

/**
 * REQ-1944: the domains a holder of any of ``rights`` reaches with it -- the union of
 * `domain_access` over the roles that CARRY one of them (never every role held, as on the server's
 * domain_access_for_capability), or `null` when one of those roles reaches every domain.
 */
export function domainsCarrying(
  roles: readonly { effectiveCapabilities: string[]; domain_access: string[] }[],
  rights: readonly string[],
): Set<string> | null {
  const out = new Set<string>();
  for (const role of roles) {
    if (!role.effectiveCapabilities.some((c) => rights.includes(c))) continue;
    if (role.domain_access.includes("*")) return null;
    for (const d of role.domain_access) out.add(d);
  }
  return out;
}

/** REQ-1944: the domains a holder of the hiding rights governs (see domainsCarrying). */
export function hidingDomains(
  roles: { effectiveCapabilities: string[]; domain_access: string[] }[],
): Set<string> | null {
  return domainsCarrying(roles, HIDING_RIGHTS);
}

/**
 * REQ-1602: is `req` a surface this role is being SHOWN rather than given? Read only after
 * `meetsRequirement` says no -- a right that is held needs no explanation of itself. Either half of
 * an `orCapability` pair being demonstrated is enough: the surface is the same surface.
 */
export function isDemonstrated(demonstrated: string[], req: CapabilityRequirement): boolean {
  if (req.capability !== null && demonstrated.includes(req.capability)) return true;
  if ((req.anyOf ?? []).some((c) => demonstrated.includes(c))) return true;
  if (req.orAllOf !== undefined && req.orAllOf.every((c) => demonstrated.includes(c))) return true;
  return req.orCapability !== undefined && demonstrated.includes(req.orCapability);
}

/**
 * REQ-1602: what a SET of roles is shown but not given -- the union of their `demonstrated` lists,
 * minus everything the same set actually holds. A right one selected role withholds and another
 * grants is simply held: selecting both is holding both, and a held right is used rather than
 * explained.
 */
export function unionDemonstrated(
  roles: { demonstrated: Capability[] }[],
  held: Capability[],
): Capability[] {
  const set = new Set<Capability>();
  for (const r of roles) {
    for (const c of r.demonstrated) set.add(c);
  }
  for (const c of held) set.delete(c);
  return [...set];
}

/** Does this capability set open a surface described by `req`? */
export function meetsRequirement(capabilities: string[], req: CapabilityRequirement): boolean {
  if (req.andCapability !== undefined && !hasCapability(capabilities, req.andCapability)) {
    return false;
  }
  if (req.capability === null || hasCapability(capabilities, req.capability)) return true;
  if ((req.anyOf ?? []).some((c) => hasCapability(capabilities, c))) return true;
  if (req.orAllOf !== undefined && req.orAllOf.every((c) => hasCapability(capabilities, c))) {
    return true;
  }
  return req.orCapability !== undefined && hasCapability(capabilities, req.orCapability);
}

/** The id of the standard role every organization is seeded with (rights.ORG_ADMIN_ROLE). */
const ORG_ADMIN_ROLE = "org_admin";

/**
 * REQ-1327 (amended 2026-11-16): the rights of `orgAdminRights` that `held` lacks -- none for an
 * org_admin, or for the platform (`cross_org`), which keeps an org's lifecycle and the appointment
 * of its admins. The client twin of rights.org_admin_rights_missing.
 */
function orgAdminRightsMissing(orgAdminRights: readonly string[], held: string[]): string[] {
  if (held.includes("cross_org")) return [];
  return orgAdminRights.filter((r) => !held.includes(r));
}

/**
 * REQ-1327 (amended 2026-11-16): may a caller holding `held` delete the organization, or grant or
 * revoke org_admin in it? Only an org_admin -- every right the org's org_admin role carries -- or
 * the platform; user_management alone allows none of them. Before the org's roles are read there
 * is no org_admin role to compare with, and nothing is offered.
 */
export function administersOrg(roles: readonly Role[], held: string[]): boolean {
  const orgAdmin = roles.find((r) => r.id === ORG_ADMIN_ROLE);
  return (
    orgAdmin !== undefined &&
    orgAdminRightsMissing(orgAdmin.effectiveCapabilities, held).length === 0
  );
}

/**
 * REQ-1327 (amended 2026-11-16): the roles a caller holding `held` may confer. A role carrying
 * user_management is an org administrator's -- read off its rights, never its name (REQ-1337) --
 * and is conferred only by a holder of every right it carries, or by the platform. The client twin
 * of rights.admin_role_grant_missing.
 */
export function conferrableRoles<R extends Role>(roles: readonly R[], held: string[]): R[] {
  return roles.filter(
    (r) =>
      !r.effectiveCapabilities.includes("user_management") ||
      orgAdminRightsMissing(r.effectiveCapabilities, held).length === 0,
  );
}
