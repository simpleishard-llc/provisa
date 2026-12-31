// Copyright (c) 2026 Kenneth Stott
// Canary: a9ba6c1e-3396-4f35-8c71-db0540a4fcc3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/** Capabilities matching provisa/security/rights.py */
export type Capability =
  | "source_registration"
  | "table_registration"
  | "create_relationship"
  | "access_config"
  | "query_development"
  | "chat"
  | "approve_view"
  | "full_results"
  | "usage"
  | "approve_relationship"
  | "create_view"
  | "materialize_view"
  | "column_grant"
  | "user_management"
  // REQ-2219: set a member's allow-list and deny-list entries within what user_management confers.
  | "assign_entitlements"
  | "masking_config"
  // REQ-1134: see the meta domain's GOVERNANCE columns (visible_to, unmasked_to, writable_by, the
  // mask definitions, view SQL) — the security posture rather than the structure.
  | "view_governance"
  // REQ-1337: RIGHTS ONLY — no role id appears in this union. Every gate, server and UI alike,
  // names a right; the seed decides which role carries it (platform_settings and cross_org go to
  // platform_admin always, and to org_admin only where single-tenant mode grants them).
  | "platform_settings"
  | "cross_org"
  // REQ-1349: the org-scoped pair. `org_settings` gates surfaces whose subject is the acting org
  // (its AI/NL provider, domains, scheduled tasks, approvals); `observability` gates read-only
  // performance and health. org_admin carries both in either tenancy mode.
  | "org_settings"
  | "observability"
  // REQ-1573: the two environment rights. `environment_management` is creating and deleting one and
  // reaching the environments admin surface; `environment_switch` is being served by one other than
  // prod. org_admin and developer carry both; analyst and modeler carry neither.
  | "environment_management"
  // REQ-2155: manage the environments the caller owns (create one, becoming its owner; delete one
  // it owns) -- a developer's; `environment_management` manages any.
  | "environment_owned_management"
  | "environment_switch"
  // REQ-1942: changing an environment's data choices; org_admin alone.
  | "environment_data"
  // REQ-1943: revealing or hiding a sensitive column; org_admin by default.
  | "sensitive_data"
  // REQ-1590: the glossary's two rights. `glossary_read` opens the surface — reading a term is not
  // administering the org, so an analyst holds it; `glossary_rw` is curation on top of it, and the
  // page renders read-only without it. A curator is granted both.
  | "glossary_read"
  | "glossary_rw"
  // REQ-1132: reads the meta domain, as `glossary_read` does ontology and `observability` ops.
  | "catalog_read"
  // REQ-1921: set, change or remove where data lives, for the region values the grant lists.
  // Exists only when the platform declares regions.
  | "data_residency"
  // REQ-1592: the org's glossary owner — curates any term whatever its domains and whoever
  // authored it, and is alone in being able to scope a term to the whole org ("*"). Seeded to
  // org_admin only; it widens what a curator may do rather than opening the surface, so a holder
  // carries `glossary_read` and `glossary_rw` as well.
  | "org_glossary_rw"
  // REQ-1634: data products' two rights. `data_product_read` opens the surface — org_admin,
  // analyst, developer, and modeler all hold it. `data_product_rw` is org_admin's and, REQ-2188,
  // comes with being named in a product's Owner field, held to that product by a row rule.
  | "data_product_read"
  | "data_product_rw"
  | "agent_rw" // REQ-2465: define agents, held by the stewards of a domain
  // REQ-2219: owning is a capability of its own, each scoped by the kind it owns: a data product, a
  // relationship, a domain (its steward), a glossary term (domain.term) and a judgment basis.
  | "data_product_owner"
  | "relationship_owner"
  | "metric_owner"
  | "domain_steward"
  | "term_owner"
  | "judgment_basis_owner"
  // REQ-2155: data quality's own rights -- reading check definitions and results, and managing
  // checks, expectations and promises -- so managing checks needs no table registration.
  // REQ-2229: send OpenLineage run events to the receiver.
  | "lineage_report"
  | "dq_read"
  | "dq_rw"
  | "ignore_relationships"
  | "write"
  // Run the commands the role is assigned, in the domains it lists.
  | "command_execution"
  | "no_aggregations";

/** REQ-1174: an LLM spend limit, in tokens or in USD at the model price list. */
export interface LlmLimit {
  amount: number;
  unit: "tokens" | "usd";
}

/** REQ-1174: the rolling windows a role's LLM spend is held to. */
export const LLM_WINDOWS = ["hour", "day", "week", "month"] as const;
export type LlmWindow = (typeof LLM_WINDOWS)[number];

export interface RoleRateLimit {
  requestsPerSecond: number | null;
  maxQueryComplexity: number | null;
  maxQueryTimeMs: number | null;
  /** REQ-1174: the most one Polly turn or LLM service call may use. */
  llmCallCap?: LlmLimit | null;
  /** REQ-1174: null when the role sets no window; a window not set is null. */
  llmWindows?: Partial<Record<LlmWindow, LlmLimit | null>> | null;
}

/** REQ-1682: one of a role's constant session values. */
export interface SessionVar {
  name: string;
  value: string;
}

export interface Role {
  id: string;
  /** REQ-2080: what the role is for, as an access review reads it. Shown even where the role's
   *  definition is withheld: it explains, it grants nothing. */
  description: string;
  capabilities: Capability[];
  /** REQ-2155: what the role holds: what it is given of what its parents hold. A caller's rights
   *  are the union of this over the roles it acts as. */
  effectiveCapabilities: Capability[];
  /** REQ-2155: the data domains and regions it holds, what its children may be given. */
  effectiveDomains?: string[];
  effectiveResidencyValues?: string[];
  /**
   * REQ-1602: rights the role does NOT hold, whose surfaces it is shown anyway -- disabled and
   * badged as belonging to the production system. A role defined by subtraction (the sandbox,
   * REQ-1597) is a demonstration of the product, and a feature that is simply absent demonstrates
   * nothing. Disjoint from `capabilities`.
   */
  demonstrated: Capability[];
  domain_access: string[];
  rateLimit?: RoleRateLimit | null; // REQ-1174: per-role rate + query-complexity limits
  /** REQ-2155: the roles this one inherits from, in order; it holds what it is given of what they
   *  hold. */
  parents?: string[];
  /** REQ-2155: a standard role is Provisa's and locked -- extended with child roles, never edited. */
  standard?: boolean;
  /** REQ-1921: with data_residency, the region values its grant covers (regions, "no_region"). */
  residencyValues?: string[];
  /** REQ-1682: the role's own constant session values, what its row rules read when the request
   *  binds nothing of that name. */
  sessionVars?: SessionVar[];
  /** REQ-2077: a grant of the role unused this many days is removed; null/absent: never. */
  inactivityDays?: number | null;
  /** The server withheld this role's definition from the caller; the lists above are empty placeholders. */
  detailsHidden?: boolean;
}

/** A single role:domain pair from a user's identity claims or DB assignments. */
export interface RoleAssignment {
  role_id: string;
  domain_id: string;
}

// REQ-1478: how the membership came about ("created" | "invite" | "auto_join" | "admin"), and
// whether the member has been shown that explanation. null joined_via predates the column.
export interface OrgMembership {
  org_id: string;
  org_name: string;
  joined_via?: string | null;
  acknowledged?: boolean;
  /** Set only for a per_visitor ephemeral membership (provisa/api/invite_env.py) -- the visitor
   *  never chose to belong to the org, an invite minted them a throwaway sandbox, so there is
   *  nothing about "joining" worth announcing. */
  env_name?: string | null;
}

/** A derived role the user holds (REQ-2057): a declared attribute (parent null) or the sub-role
 *  of the value their attributes give it. Rightless; a request acts as it only by naming it. */
export interface DerivedRole {
  id: string;
  parent: string | null;
}

export interface AuthState {
  /** First selected role — used for API headers that require a single role. */
  role: Role | null;
  /** All currently selected roles (kept for backwards compat). */
  selectedRoles: Role[];
  /** Unioned capabilities across all selected roles. */
  capabilities: Capability[];
  /** Unioned domain_access across all selected roles. */
  domainAccess: string[];
  /** REQ-1602: rights shown-but-withheld across all selected roles, minus any actually held. */
  demonstrated: Capability[];
  selectedRole: Role | "all";
  selectedDomain: string | null;
  /** All role:domain pairs for the authenticated user (empty in dev mode until roles load). */
  assignments: RoleAssignment[];
  loading: boolean;
  error: string | null;
  activeOrgId: string | null;
  orgMemberships: OrgMembership[];
  userId: string | null;
  email: string | null;
  displayName: string | null;
  givenName: string | null;
  familyName: string | null;
  /** REQ-1795: the picture the sign-in provider gives, the person's avatar; null when it gives none. */
  picture: string | null;
}
