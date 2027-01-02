// Copyright (c) 2026 Kenneth Stott
// Canary: 3b91cb86-e709-4766-8d0d-cb129f169966
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { Role, RoleAssignment, OrgMembership, DerivedRole } from "../types/auth";
import type { ImportTextProposal } from "./importer";
import type { ViewerRequest } from "../components/nativeParams";
import type { QueryChoice } from "./queryChoices";
import type { Paging, PagingKind } from "../types/admin";
import { ORG_HEADER } from "../lib/authFetch";
import { normalizeRole, type RawRole } from "../lib/roles";
import type { ApprovedJoin } from "../components/canvas/joinGraph";
import type { FilterSpec } from "../pages/sql/columnFilter";
import { serverMessage, requestFailed, type ServerMessageShape } from "../i18n/serverMessage";
import type { MaskEntry } from "../lib/masks";
import type { ResultRedirect } from "../types/resultRedirect";
import { columnKeys, rowByKeys } from "../lib/columnKeys";
import { selectedDomainsQuery, withSelectedDomains } from "./selectedDomains";
import { changesTables } from "./servedTables";

const API_BASE = import.meta.env.VITE_API_BASE || "";

/**
 * REQ-1286: a failed /auth/me carries WHY it failed. 401/403 is "this session is not valid" —
 * sign in again. Anything else (5xx, network) is the deployment failing, and reporting that as
 * "no account access" sends the user to ask an administrator for an invitation they already have.
 * status is 0 when the request never reached the server.
 */
export class AuthMeError extends Error {
  readonly status: number;
  constructor(status: number) {
    super(`auth/me failed: ${status}`);
    this.name = "AuthMeError";
    this.status = status;
  }
}

export async function fetchMe(): Promise<{
  user_id: string;
  email: string | null;
  display_name: string | null;
  given_name: string | null;
  family_name: string | null;
  picture: string | null; // REQ-1795: the sign-in provider's picture claim
  dev_mode: boolean;
  billing: boolean; // REQ-1469
  active_org_id: string | null;
  control_plane_id: string; // REQ-2008: browser state is saved per control plane and org
  org_memberships: OrgMembership[];
  assignments: RoleAssignment[];
  // REQ-1528: rights held by OWNING the environment the request was served by.
  env_capabilities: string[];
  // REQ-2057: the derived roles the caller holds, named like any role.
  derived_roles: DerivedRole[];
}> {
  let res: Response;
  try {
    res = await fetch("/auth/me");
  } catch {
    throw new AuthMeError(0);
  }
  if (!res.ok) throw new AuthMeError(res.status);
  return res.json();
}

// REQ-1266: the user's own first/last name. display_name/email mirror the IdP and are read-only;
// given_name/family_name have no IdP source, so the user supplies them here.
export async function updateProfile(body: {
  given_name: string | null;
  family_name: string | null;
}): Promise<{ user_id: string; given_name: string | null; family_name: string | null }> {
  const res = await fetch("/auth/profile", {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("updateProfile", res.status)));
  }
  return res.json();
}

// REQ-1931: called from the sandbox exit modal so its "deleted when you log out" claim is true.
// Server refuses (409) unless the sandbox org is the caller's only membership.
export async function deleteSandboxAccount(): Promise<void> {
  const res = await fetch("/auth/sandbox-account", { method: "DELETE" });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("deleteSandboxAccount", res.status)));
  }
}

export async function fetchProviderType(): Promise<string | null> {
  const res = await fetch("/auth/provider-type");
  if (!res.ok) return null;
  const data = await res.json();
  return data.provider ?? null;
}

// REQ-1290: claim the sole platform-admin slot for the signed-in caller. Called ONLY from the
// first-login page, immediately after the user picks a provider on the page that told them what
// claiming means. The server no longer claims it while validating a token, so a refresh with a
// still-valid credential cannot take platform admin behind the user's back.
export async function claimBootstrap(): Promise<boolean> {
  const res = await fetch("/auth/claim-bootstrap", { method: "POST" });
  if (!res.ok) throw httpError("claim platform admin", res.status);
  const data = await res.json();
  return data.claimed === true;
}

// REQ-1288: is the sole platform-admin slot still unclaimed? The login page asks before the user
// picks a provider, so that whoever signs in first is told they are about to become the platform
// admin rather than discovering it afterwards. Unauthenticated, like /auth/provider-type.
export async function fetchBootstrapStatus(): Promise<boolean> {
  const res = await fetch("/auth/bootstrap-status");
  if (!res.ok) throw httpError("read bootstrap status", res.status);
  const data = await res.json();
  return data.unclaimed === true;
}

export async function registerAccount(body: {
  username: string;
  password: string;
  email?: string;
  display_name?: string;
  invite_token?: string;
}): Promise<{ user_id: string; username: string }> {
  const res = await fetch("/auth/register", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("Registration", res.status)));
  }
  return res.json();
}

export interface Org {
  id: string;
  name: string;
  created_by: string | null;
  created_at: string;
  // REQ-1043/REQ-1067: true when the org runs on a dedicated federation engine.
  isolated_engine: boolean;
  // REQ-1066: the org's subscription tier, which tier-gated features read; null when none is set.
  tier: OrgTier | null;
}

export type OrgTier = "free" | "standard" | "premium";
export const ORG_TIERS: OrgTier[] = ["free", "standard", "premium"];

/** Set an org's subscription tier (null clears it): a platform administrator's act (REQ-1066). */
export async function setOrgTier(orgId: string, tier: OrgTier | null): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/orgs/${encodeURIComponent(orgId)}/tier`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ tier }),
  });
  if (!res.ok) throw httpError("set org tier", res.status);
}

export async function fetchOrgs(): Promise<Org[]> {
  const res = await fetch(`${API_BASE}/admin/orgs`);
  if (!res.ok) throw httpError("fetchOrgs", res.status);
  return res.json();
}

export interface OrgProvisioning {
  id: string;
  name: string;
  // REQ-1476: on a commercial deployment an org is reserved as "awaiting_checkout" and only leaves
  // that state when its subscription exists.
  provisioning_state: "awaiting_checkout" | "provisioning" | "ready" | "failed";
  provisioning_error?: string | null;
}

export interface OrgJoinPolicy {
  // REQ-1268/REQ-1269: regex an invitee's email must match; auto-join grants membership to any
  // matching email with autoJoinRole, no invite required.
  emailRule?: string | null;
  autoJoin?: boolean;
  autoJoinRole?: string | null;
  // REQ-1567: the author's acceptance that a rule reaching past one exact domain may admit people
  // from outside their organization. The server measures the reach and refuses without this; it is
  // sent only after the author has been shown what the rule would admit.
  riskAcknowledged?: boolean;
}

/** An /admin/orgs error carrying the server's stable code, which the join-policy copy branches on. */
export class OrgError extends Error {
  readonly status: number;
  readonly code: string | null;
  constructor(status: number, code: string | null, message: string) {
    super(message);
    this.name = "OrgError";
    this.status = status;
    this.code = code;
  }
}

export async function createOrg(
  id: string,
  name: string,
  includeDemo = false,
  policy: OrgJoinPolicy = {},
  // REQ-1043/REQ-1067: run the org on a dedicated federation engine (premium lane; surfaced as a
  // plain checkbox until billing gates it).
  isolatedEngine = false,
): Promise<OrgProvisioning> {
  const res = await fetch(`${API_BASE}/admin/orgs`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      id,
      name,
      include_demo: includeDemo,
      email_rule: policy.emailRule ?? null,
      auto_join: policy.autoJoin ?? false,
      auto_join_role: policy.autoJoinRole ?? null,
      auto_join_risk_acknowledged: policy.riskAcknowledged ?? false,
      isolated_engine: isolatedEngine,
    }),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new OrgError(
      res.status,
      typeof data.code === "string" ? data.code : null,
      serverMessage(data, requestFailed("createOrg", res.status)),
    );
  }
  return res.json();
}

export interface OrgJoinSettings {
  id: string;
  email_rule: string | null;
  auto_join: boolean;
  auto_join_role: string | null;
}

export async function fetchOrgSettings(orgId: string): Promise<OrgJoinSettings> {
  const res = await fetch(`${API_BASE}/admin/orgs/${orgId}/settings`);
  if (!res.ok) throw httpError("fetchOrgSettings", res.status);
  return res.json();
}

export async function updateOrgSettings(
  orgId: string,
  policy: OrgJoinPolicy,
): Promise<{
  id: string;
  email_rule: string | null;
  auto_join: boolean;
  auto_join_role: string | null;
}> {
  const res = await fetch(`${API_BASE}/admin/orgs/${orgId}/settings`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      email_rule: policy.emailRule ?? null,
      auto_join: policy.autoJoin ?? false,
      auto_join_role: policy.autoJoinRole ?? null,
      auto_join_risk_acknowledged: policy.riskAcknowledged ?? false,
    }),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new OrgError(
      res.status,
      typeof data.code === "string" ? data.code : null,
      serverMessage(data, requestFailed("updateOrgSettings", res.status)),
    );
  }
  return res.json();
}

export async function fetchOrgStatus(orgId: string): Promise<OrgProvisioning> {
  const res = await fetch(`${API_BASE}/admin/orgs/${orgId}/status`);
  if (!res.ok) throw httpError("fetchOrgStatus", res.status);
  return res.json();
}

// REQ-1300: deletion is unrecoverable, so the server refuses it unless the caller repeats the org
// id back. The UI types that ceremony rather than sending a bare DELETE.
export async function deleteOrg(orgId: string, confirm: string): Promise<void> {
  const res = await fetch(
    `${API_BASE}/admin/orgs/${orgId}?confirm=${encodeURIComponent(confirm)}`,
    { method: "DELETE" },
  );
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("deleteOrg", res.status)));
  }
}

// REQ-1304: the org's live config YAML — the same document the config surface serves — so a
// departing org_admin can take their work with them before REQ-1300 destroys it.
export async function exportOrgConfig(orgId: string): Promise<string> {
  const res = await fetch(`${API_BASE}/admin/orgs/${orgId}/config-export`);
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("exportOrgConfig", res.status)));
  }
  return res.text();
}

// REQ-1303/REQ-1308: an org_admin hands the keys to someone else, or takes them back. The server
// refuses the last removal (REQ-1302), so a failure here is a real answer, not a UI guess.
export async function grantOrgAdmin(orgId: string, userId: string): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/orgs/${orgId}/admins/${userId}`, { method: "POST" });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("grantOrgAdmin", res.status)));
  }
}

export async function revokeOrgAdmin(orgId: string, userId: string): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/orgs/${orgId}/admins/${userId}`, { method: "DELETE" });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("revokeOrgAdmin", res.status)));
  }
}

// REQ-1306: leaving is the member's own act, so it is not the org_admin's member-removal route.
export async function leaveOrg(orgId: string): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/orgs/${orgId}/leave`, { method: "POST" });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("leaveOrg", res.status)));
  }
}

// REQ-1478: record that the user has been told how they came to belong to this org, so the notice
// is shown once rather than on every sign-in.
export async function acknowledgeJoin(orgId: string): Promise<void> {
  const res = await fetch(`/auth/acknowledge-join`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ org_id: orgId }),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("acknowledgeJoin", res.status)));
  }
}

// REQ-1307/REQ-1312: the account itself. Same typed ceremony as org deletion, against the user id.
export async function deleteAccount(confirm: string): Promise<void> {
  const res = await fetch(`${API_BASE}/auth/account?confirm=${encodeURIComponent(confirm)}`, {
    method: "DELETE",
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("deleteAccount", res.status)));
  }
}

// REQ-1263: personal access tokens. The caller's own tokens in their active org — there is no
// route here to read or revoke someone else's, so these take no user id.
export interface PersonalAccessToken {
  // The SHA-256 of the secret. It is the token's id for revocation; the secret itself is
  // returned once, by issuePersonalAccessToken, and is unrecoverable afterwards.
  token_hash: string;
  prefix: string;
  name: string;
  // The roles the token may act as, by name: at least one, each a role its issuer held.
  scopes: string[];
  created_at: string;
  expires_at: string | null;
  last_used_at: string | null;
  revoked_at: string | null;
  // REQ-1503: the one environment the token addresses -- the one it was issued into.
  env_name: string;
}

export async function listPersonalAccessTokens(): Promise<PersonalAccessToken[]> {
  const res = await fetch(`${API_BASE}/auth/tokens`);
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("listPersonalAccessTokens", res.status)));
  }
  return res.json();
}

export async function issuePersonalAccessToken(body: {
  name: string;
  scopes: string[];
  expires_in_days?: number | null;
}): Promise<{ token: string; prefix: string; name: string; expires_at: string | null }> {
  const res = await fetch(`${API_BASE}/auth/tokens`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("issuePersonalAccessToken", res.status)));
  }
  return res.json();
}

export async function revokePersonalAccessToken(tokenHash: string): Promise<void> {
  const res = await fetch(`${API_BASE}/auth/tokens/${encodeURIComponent(tokenHash)}`, {
    method: "DELETE",
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("revokePersonalAccessToken", res.status)));
  }
}

export interface OrgMember {
  user_id: string;
  email: string | null;
  display_name: string | null;
  provider: string | null;
  // REQ-1302/REQ-1303: whether this person holds org_admin in the org. The server joins it from the
  // tenant plane; the team page needs it to decide between a promote and a demote control.
  is_org_admin: boolean;
}

export async function fetchOrgMembers(orgId: string): Promise<OrgMember[]> {
  const res = await fetch(`${API_BASE}/admin/orgs/${orgId}/members`);
  if (!res.ok) throw httpError("fetchOrgMembers", res.status);
  return res.json();
}

export async function addOrgMember(orgId: string, userId: string): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/orgs/${orgId}/members`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_id: userId }),
  });
  if (!res.ok) throw httpError("addOrgMember", res.status);
}

// REQ-1250/REQ-1251: a person's open request to join an org, which the org's administrator decides.
export interface OrgJoinRequest {
  id: string;
  user_id: string;
  email: string | null;
  display_name: string | null;
  /** Whether their identity provider vouches for the address; if not, it is what they typed. */
  email_verified: boolean;
  requested_at: string;
  expires_at: string;
}

export async function fetchOrgJoinRequests(orgId: string): Promise<OrgJoinRequest[]> {
  const res = await fetch(`${API_BASE}/admin/orgs/${orgId}/join-requests`);
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("fetchOrgJoinRequests", res.status)));
  }
  return res.json();
}

/** Approving adds the person as a member; denying closes the request. The server refuses a request
 * already decided or expired. */
export async function decideOrgJoinRequest(
  orgId: string,
  requestId: string,
  decision: "approve" | "deny",
): Promise<void> {
  const res = await fetch(
    `${API_BASE}/admin/orgs/${orgId}/join-requests/${requestId}/${decision}`,
    { method: "POST" },
  );
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("decideOrgJoinRequest", res.status)));
  }
}

// REQ-2076: what is suspended in an org for naming a role that was not held, and the events that
// suspended it (the org's admin trail). An event names its recent statements by audit row id; their
// text is read with fetchAuditedStatement, under the view_governance right.
export interface SuspendedToken {
  token_hash: string;
  prefix: string;
  name: string;
  user_id: string;
  suspended_at: string;
  suspended_reason: string | null;
}

export interface SuspendedPrincipal {
  user_id: string;
  token_access_suspended_at: string;
  token_access_suspended_reason: string | null;
}

export interface RoleProbeEvent {
  id: number;
  subject_id: string;
  created_at: string;
  detail: {
    severity: string;
    principal: string | null;
    credential: string | null;
    credential_id: string | null;
    client: string | null;
    transport: string;
    endpoint: string;
    requested_role: string;
    held_roles: string[];
    at: string;
    suspended: "token" | "principal" | null;
    recent_statement_ids: number[];
  };
}

export interface OrgSuspensions {
  tokens: SuspendedToken[];
  principals: SuspendedPrincipal[];
  events: RoleProbeEvent[];
}

export async function fetchOrgSuspensions(orgId: string): Promise<OrgSuspensions> {
  const res = await fetch(`${API_BASE}/admin/orgs/${orgId}/suspensions`);
  if (!res.ok) throw httpError("fetchOrgSuspensions", res.status);
  return res.json();
}

export async function liftOrgSuspension(
  orgId: string,
  target: { token_hash: string } | { user_id: string },
): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/orgs/${orgId}/suspensions/lift`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(target),
  });
  if (!res.ok) throw httpError("liftOrgSuspension", res.status);
}

export async function fetchAuditedStatement(auditId: number): Promise<string> {
  const res = await fetch(`${API_BASE}/admin/audit/queries/${auditId}/text`);
  if (!res.ok) throw httpError("fetchAuditedStatement", res.status);
  return (await res.json()).query_text;
}

export async function removeOrgMember(orgId: string, userId: string): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/orgs/${orgId}/members/${userId}`, {
    method: "DELETE",
  });
  if (!res.ok) throw httpError("removeOrgMember", res.status);
}

export async function fetchOrgRoles(orgId: string): Promise<Role[]> {
  const res = await fetch(`${API_BASE}/admin/roles`, {
    headers: { [ORG_HEADER]: orgId },
  });
  if (!res.ok) throw httpError("fetchOrgRoles", res.status);
  const rows: RawRole[] = await res.json();
  return rows.map(normalizeRole);
}

export async function createOrgRole(
  orgId: string,
  id: string,
  capabilities: string[],
  domain_access: string[],
): Promise<Role> {
  const res = await fetch(`${API_BASE}/admin/roles`, {
    method: "POST",
    headers: { "Content-Type": "application/json", [ORG_HEADER]: orgId },
    body: JSON.stringify({ id, capabilities, domain_access }),
  });
  if (!res.ok) throw httpError("createOrgRole", res.status);
  return res.json();
}

export async function deleteOrgRole(orgId: string, roleId: string): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/roles/${roleId}`, {
    method: "DELETE",
    headers: { [ORG_HEADER]: orgId },
  });
  if (!res.ok) throw httpError("deleteOrgRole", res.status);
}

/** A preview the server did not answer with rows, with the code it gave: the viewer tells a
 * copy that is still being built (`data.replica_building`) from a refusal. */
export class PreviewRefused extends Error {
  code: string | null;
  constructor(message: string, code: string | null) {
    super(message);
    this.code = code;
  }
}

/** One page of a registered table as the table viewer shows it, read as the caller — the read a
 * DRAFT takes (REQ-1921). The body is what the viewer chose; the server writes the statement.
 * One row more than the page comes back when a next page exists. */
export async function previewTable(
  tableId: number,
  role: string,
  request: ViewerRequest,
): Promise<{
  columns: string[];
  rows: Record<string, unknown>[];
  rowCount: number;
  withdrawn: boolean;
}> {
  const resp = await fetch(`${API_BASE}/admin/tables/${tableId}/preview`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Provisa-Role": role },
    body: JSON.stringify(request),
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new PreviewRefused(
      serverMessage(body, requestFailed("previewTable", resp.status)),
      typeof body?.code === "string" ? body.code : null,
    );
  }
  return resp.json();
}

export async function profileTable(
  tableId: number,
  role: string,
): Promise<{ columns: string[]; rows: Record<string, unknown>[]; rowCount: number }> {
  const resp = await fetch(`${API_BASE}/admin/tables/${tableId}/profile`, {
    method: "POST",
    headers: { "X-Provisa-Role": role },
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed("profileTable", resp.status)));
  }
  return resp.json();
}

export interface TableMetadata {
  name: string;
  comment: string | null;
  // REQ-1954: the heading the source lists the table under (a ServiceNow table's theme); a
  // table with one is shown by its name and its label (``comment``).
  group?: string | null;
  // REQ-1924: its source says nothing of what its rows hold; the steward declares its columns.
  columnsDeclared?: boolean;
  // REQ-318: what would read the table page by page once registered, the paging its source
  // suggests, and (a connection table) the operator's row bound.
  pagingKind?: PagingKind | null;
  pagination?: Paging | null;
  pagingCeilingRows?: number | null;
  // REQ-1986: the parameters a read of it must give, by the name a caller gives each; a table
  // with any is a lookup, listed apart in the picker.
  requiredParameters?: string[];
  // REQ-1986 (amended 2026-12-08): an operation offered as a command that reads its source; it
  // is registered only under its own name, which the Commands page fills in and locks.
  sourceRead?: boolean;
  // REQ-205: the values a database routine's OUT and INOUT parameters answer, each in an IR type.
  outputs?: { name: string; type: string }[];
  // REQ-205: whether it has any such value, listed in `outputs` or not (a cursor's columns are not).
  givesValues?: boolean;
}

export interface ColumnMetadata {
  name: string;
  dataType: string;
  /** REQ-826: dataType while its size was measured from the data and not declared; else null. */
  measuredType?: string | null;
  /** REQ-2171: the subtype the column registers as; dataType is its base. */
  subtype?: string | null;
  comment: string | null;
  nativeFilterType: string | null;
  /** Whether the source requires a value for this parameter; null where it is not recorded. */
  nativeFilterRequired?: boolean | null;
  isPrimaryKey: boolean;
  /** REQ-1982: where a document source's nested field is read from; null for a top field. */
  path?: string | null;
  /** REQ-1923 (amended 2026-12-12): the tags its source supplies, which registering it applies. */
  suppliedTags?: string[];
}

/** REQ-2282 (amended 2026-12-12): why registration proposes a text column as prose, or not. */
export type ProseReason =
  | "prose"
  | "prose_by_name"
  | "sensitive"
  | "short_type"
  | "too_few"
  | "few_words"
  | "repeats"
  | "not_language";

/** What a sample of a table being registered says of one of its text columns. */
export interface TextColumnProposal {
  name: string;
  prose: boolean;
  reason: ProseReason;
  /** The values judged, their usual count of words and the share of them that differ; the last
   * two null where the column was not judged on its values. */
  values: number;
  words: number | null;
  different: number | null;
  /** What the values are instead, as a classification kind names it. */
  found: string | null;
}

/** What registering a table proposes for its text; nothing is tagged by it. */
export interface TextProposal {
  /** source_declares: the source supplies its tags itself; not_read: nothing samples the source. */
  status: "sampled" | "source_declares" | "not_read" | "failed";
  error: string | null;
  columns: TextColumnProposal[];
  /** The table's key as its source declares it; empty when it declares none. */
  key: string[];
  suggestedKey: string | null;
  /** Whether the source feeds its own changes. */
  updatesFollowed: boolean;
  suggestedTimestamp: string | null;
}

/** REQ-2282 (amended 2026-12-12, ESTIMATE): what one column of a table would have embedded. */
export interface EmbeddingColumnEstimate {
  name: string;
  /** Its texts that hold a character. */
  texts: number;
  /** About how many input tokens they make. */
  tokens: number;
}

/** REQ-2282 (ESTIMATE): what embedding a table's columns would take with the org's model. */
export interface EmbeddingEstimate {
  /** counted: every row was; estimated: the source's own estimate of its rows, since counting them
   * would be slow; more_than: more rows than `bound` and the source keeps no estimate; not_read:
   * nothing counts the table; no_model: the org has no embedding model. */
  status: "counted" | "estimated" | "more_than" | "not_read" | "no_model";
  columns: EmbeddingColumnEstimate[];
  bound: number | null;
  /** Texts a second: measured by the model's refreshes, or the stated assumption before any. */
  perSecond: number | null;
  rateMeasured: boolean;
  /** USD a million input tokens; null: no price is set. */
  pricePerMillionTokens: number | null;
  model: string | null;
  service: string | null;
  serviceHost: string | null;
}

export async function fetchSdl(roleId: string): Promise<string> {
  const resp = await fetch(`${API_BASE}/data/sdl`, {
    // X-Provisa-Role is the role header the server validates; X-Role names no role.
    headers: { "X-Provisa-Role": roleId },
  });
  if (!resp.ok) throw httpError("SDL fetch", resp.status);
  return resp.text();
}

// --- Discovery ---

const API_BASE_RAW = import.meta.env.VITE_API_BASE || "";

/** The kinds of relationship discovery: foreign keys read from the sources' own constraints,
 *  semantics inferred by an AI model, and matching key names and types (REQ-2262). */
export type DiscoveryKind = "foreign_keys" | "semantics" | "key_names";

/** REQ-413: what a run can look for: the kinds, and Key value overlap. With semantics it measures
 *  the pairs whose scores reach its cutoff; without semantics, every candidate pair (amended
 *  2026-12-10). */
export type DiscoveryRunKind = DiscoveryKind | "key_values";

/** An /admin/discover error carrying the server's stable code (e.g. `discovery.vendor_unknown`). */
export class DiscoveryError extends Error {
  readonly status: number;
  readonly code: string | null;
  constructor(status: number, code: string | null, message: string) {
    super(message);
    this.name = "DiscoveryError";
    this.status = status;
    this.code = code;
  }
}

async function discoveryRequest<T>(path: string, label: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${API_BASE_RAW}/admin/discover${path}`, init);
  if (!resp.ok) {
    const body = (await resp.json().catch(() => ({ detail: resp.statusText }))) as {
      code?: string;
    };
    throw new DiscoveryError(
      resp.status,
      typeof body.code === "string" ? body.code : null,
      serverMessage(body as ServerMessageShape, requestFailed(label, resp.status)),
    );
  }
  return resp.json() as Promise<T>;
}

const postJson = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

/** REQ-413: what a run looks at. A null table list is every table of the chosen domains; with
 *  `target_same_as_source` the target fields are ignored. `vendor` and `model` are both given (a
 *  model for this run only) or both null (the model assigned to relationship inference). */
export interface DiscoveryScope {
  kinds: DiscoveryRunKind[];
  source_domains: string[];
  source_tables: number[] | null;
  target_same_as_source: boolean;
  target_domains: string[];
  target_tables: number[] | null;
  vendor: string | null;
  model: string | null;
  /** REQ-413 (amended 2026-11-18): Tick from (0 to 1), the score from which the run's proposals
   *  start ticked; the model is told it and the key value overlap band runs up to it. */
  threshold: number;
  /** The distinct sample values read and shown to the model of each compared column. */
  samples_per_column: number;
  /** Key value overlap's measure cutoff (0 to 1), given while it is chosen, else null. */
  measure_cutoff: number | null;
  /** How a pair is measured, sent with every run, since every run measures what would start
   *  selected (REQ-413, amended 2026-12-23): the sample size (the most non-null values read of
   *  each column), the share of a source's values in a key target at which a pair is a key
   *  relationship (0 to 1), and the most a pair scores when neither side is a key (0 to 1). Null
   *  only in a run recorded without them, and in the review's start, which reads none. */
  sample_size: number | null;
  contained_at: number | null;
  shared_ceiling: number | null;
  /** REQ-2262: a relationship between the source and target sets counts in either direction:
   *  the review after registration, the tables just registered against every table. */
  either_way: boolean;
}

/** REQ-413: Key value overlap as the signed-in person last set it, remembered as the threshold
 *  is: chosen, and its settings. */
export interface KeyValueSettings {
  chosen: boolean;
  cutoff: number;
  sample_size: number;
  contained_at: number;
  shared_ceiling: number;
}

/** REQ-413 (amended 2026-11-18): every threshold and sample size a run uses, as the person last
 *  set them in the discover dialog. */
export interface DiscoveryRunSettings {
  threshold: number;
  samples_per_column: number;
  key_values: KeyValueSettings;
}

/** REQ-413 (amended 2026-11-18): the person's discovery settings, one store: the run settings
 *  and the filter on a run's Score column the results open with (null: cleared). */
export interface DiscoverySettings extends DiscoveryRunSettings {
  score_filter: ScoreFilter | null;
}

/** The person's settings, which prefill the dialog, and the defaults Reset to defaults
 *  restores. */
export function fetchDiscoverySettings(): Promise<
  DiscoverySettings & { defaults: DiscoverySettings }
> {
  return discoveryRequest("/settings", "Discovery settings");
}

/** Where a model's two limits come from: set by hand, the vendor's published figures, or the
 *  default pair. */
export type LimitsSource = "override" | "known" | "default";

export interface DiscoveryModel {
  vendor: string;
  model: string;
  input_tokens: number;
  output_tokens: number;
  limits_source: LimitsSource;
}

/** The Model select's start: the assigned model and every vendor with a key. */
export interface DiscoveryModels {
  assigned: (DiscoveryModel & { has_key: boolean }) | null;
  vendors: string[];
  semantics_available: boolean;
}

export interface ModelLimits {
  vendor: string;
  model: string;
  input_tokens: number;
  output_tokens: number;
  source: LimitsSource;
}

/** The type groups columns are compared within. */
export type TypeGroup = "whole_number" | "decimal" | "text" | "uuid";

/** At most how many calls to the model a run of this scope makes, and the table pairs they list.
 *  The count reads no table: it is an upper bound from what is registered, and the run may make
 *  fewer. */
export interface DiscoveryCount {
  requests: number;
  requests_are: "upper_bound";
  /** Empty: calls list table pairs, not type groups (REQ-413, amended 2026-11-18). */
  by_group: Partial<Record<TypeGroup, number>>;
  table_pairs: number;
  table_pairs_per_request: number;
  suggestions_per_request?: number;
  model: DiscoveryModel | null;
  source_tables: number;
  target_tables: number;
  /** REQ-1986: the tables of the scope that require a parameter, so the run never reads them. */
  tables_not_read: number;
}

/** What semantic inference did in a run, and when it found none, why. */
export interface SemanticsReport {
  suggested: number;
  empty_reason:
    "requests_failed" | "unreadable" | "none_proposed" | "below_threshold" | "filtered" | null;
  requests_total: number;
  requests_done: number;
  split: number;
  proposed: number;
  /** Elements of an answer that named no two compared columns. */
  invalid: number;
  /** Proposals the model itself gave less than the threshold. */
  below_threshold: number;
  threshold: number;
  // The four below are absent from a run recorded before a run kept what it left out.
  /** Proposals whose two columns are not compared: their classes do not meet. */
  not_comparable?: number;
  /** Proposals Jev was asked to score, and those it scored under the threshold. Jev's score is
   *  shown beside the model's and removes none. */
  scored?: number;
  scored_below_threshold?: number;
  /** Requests whose proposals Jev could not score: they kept the model's confidence. */
  scoring_failed?: number;
  /** Pairs measured for Key value overlap, and those of them kept on their Score (REQ-413,
   *  amended 2026-12-10). */
  measured?: number;
  admitted?: number;
  cut_short: number;
  unreadable: number;
  /** Each failed request: its group and the server's catalogued message (code and params; the
   * English `message` is used where this build has no wording for the code). */
  failed: { group: TypeGroup; code: string; params: Record<string, unknown>; message: string }[];
  stopped: boolean;
}

export type RemovedKind = "same_column" | "existing" | "rejected" | "out_of_scope";

/** Why a proposal is not among a run's suggestions: a reason of an answer's reading, or a
 *  removal. */
export type ProposalReason =
  "invalid_shape" | "unknown_column" | "not_comparable" | "below_threshold" | RemovedKind;

/** REQ-413: one column of a measured pair: how many distinct values were read (`more`: it holds
 *  more than the bound), whether its values are distinct, and why it was not measured. */
export interface MeasuredSide {
  values: number | null;
  more: boolean;
  distinct: boolean | null;
  unmeasured: "not_read" | "not_readable" | "unreadable" | "stopped" | null;
}

/** REQ-413: a proposed pair's values measured against each other, at most `bound` distinct values
 *  read of each column. */
export interface PairMeasure {
  bound: number;
  source: MeasuredSide;
  target: MeasuredSide;
  source_in_target: number | null;
  target_in_source: number | null;
  /** Why the pair's query could not be read (each side `unreadable`); null where it was. */
  unreadable: string | null;
}

/** REQ-413 (amended 2026-12-23): what the data said of a proposal. Passed: the target is a key and
 *  holds the run's share of the source's values. Not checked: no values were compared. */
export type ProposalCheck = "passed" | "failed" | "not_checked";

/** REQ-413: a proposal a run read. `reason` null: one of the run's suggestions. One that named no
 *  two compared columns has no tables or confidence, and `answer` is the element as the model
 *  wrote it. `score` decides: the measure's where values were compared (`measured`), else the
 *  model's `confidence`, which is shown beside it; `scored` is Jev's where Jev scored it. */
export interface RunProposal {
  id: number;
  run_id: number;
  kind: DiscoveryKind;
  source_table_id: number | null;
  source_column: string | null;
  target_table_id: number | null;
  target_column: string | null;
  cardinality: string | null;
  /** REQ-413 (amended 2026-11-28): the hybrid of the key match, the confidence and Jev's, of
   *  those present; it alone orders the rows and ticks them. Null for an element naming no pair. */
  score: number | null;
  /** The measured value overlap; null where no values were compared. */
  key_match: number | null;
  measured: boolean;
  measure: PairMeasure | null;
  /** Only a proposal that passed starts selected; a junction's is its two legs'. */
  check: ProposalCheck;
  /** The model's confidence (a rule's, for a constraint or name match); null where none was
   *  stated, never shown as 0. */
  confidence: number | null;
  /** Jev's re-score; null where Jev gave none. */
  scored: number | null;
  /** Two surrogate ids whose values only coincide: marked, and never ticked to start. */
  likely_coincidence: boolean;
  reasoning: string | null;
  suggested_name: string | null;
  reason: ProposalReason | null;
  answer: string | null;
  /** Whether a reviewer may accept it or mark it not to be recommended again. */
  decidable: boolean;
  /** Whether a reviewer may accept it: decidable, and a many-to-many pair names its dimension. */
  acceptable: boolean;
  /** One of its tables requires a parameter, so it is never read: no values were compared. */
  reduced_information: boolean;
  /** A suggestion the model rated under the threshold, admitted on key values matching in the
   *  data: its measure is shown beside the model's confidence. */
  admitted_on_key_values: boolean;
  /** A many-to-many pair: the shared dimension accepting it makes, or the registered one it
   *  joins (``reused``). Null for any other pair. */
  dimension: { name: string; reused: boolean } | null;
  /** REQ-1586: a junction suggestion, the junction its two ends are joined through. Null for
   *  any other pair. */
  via: { table_id: number; source_column: string; target_column: string } | null;
  /** REQ-2192: it names its two tables and no columns (an OData navigation property with no
   *  referential constraint): the reviewer supplies them in its edit dialog to accept it. */
  needs_columns: boolean;
}

/** A run's report once semantics is under way or the run has ended. */
export interface DiscoveryReport {
  suggestions: number;
  stored_ids: number[];
  removed: Partial<Record<RemovedKind, number>>;
  decided_by?: Record<string, number>;
  foreign_keys?: { found: number; suggested: number };
  key_names?: { found: number; suggested: number };
  semantics?: SemanticsReport;
  /** Key value overlap's settings, when the run chose it. Without Semantics its counts are here
   *  too, once it has measured a table pair: the pairs measured and those of them kept. With
   *  Semantics they are in `semantics`. */
  key_values?: { cutoff: number; sample_size: number; measured?: number; admitted?: number };
  model?: DiscoveryModel;
  // What the run compared; absent from a run recorded before a run said so.
  source_domains?: string[];
  target_domains?: string[];
  source_tables?: number;
  target_tables?: number;
  target_same_as_source?: boolean;
  // Tables chosen by name that the run left out; absent from a run recorded before it said so.
  source_left_out?: number;
  target_left_out?: number;
  /** Tables whose read failed: left out of the run, each named with why. Absent from a run
   *  recorded before a run said so. */
  tables_unread?: DiscoveryUnreadTable[];
}

/** A table of a run's sets that could not be read, so took no part in the run. */
export interface DiscoveryUnreadTable {
  table_id: number;
  /** ``domain.table`` */
  table: string;
  reason: string;
}

/** A run's report while it still reads its tables. */
export interface DiscoveryReading {
  phase: "reading";
  tables_read: number;
  tables_total: number;
}

export type DiscoveryRunStatus = "running" | "done" | "stopped" | "failed";

export interface DiscoveryRun {
  id: number;
  status: DiscoveryRunStatus;
  scope: DiscoveryScope;
  model: string | null;
  requests_total: number;
  requests_done: number;
  suggestions: number;
  report: DiscoveryReport | DiscoveryReading | null;
  error: string | null;
  stop_requested: boolean;
  stopped_by: string | null;
  started_by: string | null;
  started_at: string;
  finished_at: string | null;
}

export function isReading(report: DiscoveryRun["report"]): report is DiscoveryReading {
  return report !== null && "phase" in report && report.phase === "reading";
}

export function fetchDiscoveryModels(): Promise<DiscoveryModels> {
  return discoveryRequest("/models", "Discovery models");
}

/** The models a vendor serves, read live from the vendor with the org's key. */
export async function fetchVendorModels(vendor: string): Promise<string[]> {
  const found = await discoveryRequest<{ models: string[] }>(
    `/vendors/${encodeURIComponent(vendor)}/models`,
    "Vendor models",
  );
  return found.models;
}

export function fetchModelLimits(vendor: string, model: string): Promise<ModelLimits> {
  const q = new URLSearchParams({ vendor, model });
  return discoveryRequest(`/limits?${q}`, "Model limits");
}

// REQ-2253: a run carries the navbar filter's selection (selectedDomainsQuery), so the server
// reads, counts and proposes no table outside it.

export function countDiscoveryRun(
  scope: DiscoveryScope,
  domains: ReadonlySet<string> | null,
): Promise<DiscoveryCount> {
  return discoveryRequest(
    `/runs/count${selectedDomainsQuery(domains)}`,
    "Discovery count",
    postJson(scope),
  );
}

export async function startDiscoveryRun(
  scope: DiscoveryScope,
  domains: ReadonlySet<string> | null,
): Promise<DiscoveryRun> {
  return (
    await discoveryRequest<{ run: DiscoveryRun }>(
      `/runs${selectedDomainsQuery(domains)}`,
      "Discovery",
      postJson(scope),
    )
  ).run;
}

export async function fetchDiscoveryRun(id: number): Promise<DiscoveryRun> {
  return (await discoveryRequest<{ run: DiscoveryRun }>(`/runs/${id}`, "Discovery run")).run;
}

/** The latest runs, newest first. */
export async function fetchDiscoveryRuns(limit: number): Promise<DiscoveryRun[]> {
  return (
    await discoveryRequest<{ runs: DiscoveryRun[] }>(`/runs?limit=${limit}`, "Discovery runs")
  ).runs;
}

/** Stop after the request in flight; what was found is kept. */
export async function stopDiscoveryRun(id: number): Promise<DiscoveryRun> {
  return (
    await discoveryRequest<{ run: DiscoveryRun }>(`/runs/${id}/stop`, "Stop discovery", {
      method: "POST",
    })
  ).run;
}

/** REQ-2371: how one location's rows of an external MDM's crosswalk read as a registered table's
 *  keys, as the server gave it: chosen here, never written here. */
export type MdmRule = { table_id: number } & Record<string, unknown>;

/** What one view into the canonical MDM crosswalk table translates. */
export type MdmMappingRules = { entity: string; rules: MdmRule[] } & Record<string, unknown>;

/** One reading of a location's rows: the table, how many different values are keys of it, and how
 *  many of the records it pairs agree. `reads`: the example as that table's key columns. */
export interface MdmOption {
  rule: MdmRule;
  table: string;
  found: number;
  of: number;
  agree: number;
  compared: number;
  reads: [string, string][] | null;
}

/** One location's rows: the values that name it, the text before its keys, and its readings. More
 *  than one reading is left for the person to choose. */
export interface MdmPlace {
  column: string;
  where: [string, string | null][];
  prefix: string;
  rows: number;
  example: string;
  options: MdmOption[];
}

/** What a view gives: the rows of each registered table it names and how many find their record,
 *  the rows of each location it leaves out, and the rows naming another entity. */
export interface MdmPreview {
  lines: {
    source: string | null;
    table: string | null;
    rows: number;
    found: number;
    refused: { reason: string; rows: number; samples: string[] }[];
  }[];
  uncovered: { location: string; rows: number; samples: string[] }[];
  other_entities: { entity: string | null; rows: number }[];
}

/** The view's SQL and what it gives; both null while no reading is chosen. */
export type MdmView = { sql: string; preview: MdmPreview } | { sql: null; preview: null };

/** A table that looks like an external MDM's crosswalk, with the view that would translate it. */
export type MdmSuggestion = MdmView & {
  mapping: MdmMappingRules;
  table: string;
  domain_id: string;
  name: string;
  places: MdmPlace[];
  checks: {
    tables: string[];
    once: number;
    agreeing: number;
    compared: number;
    /** Records the crosswalk pairs, as each is called, and whether they agree. */
    pairs: [string, string, boolean][];
  };
};

/** What was looked at for an external MDM's crosswalk: what looks like one, and the tables that
 *  could not be read, with why. */
export interface MdmFound {
  suggestions: MdmSuggestion[];
  unread: { table: string; reason: string }[];
}

/** The tables of an ended run's sets that look like an external MDM's crosswalk, read now as the
 *  signed-in person: a run keeps no row it read. */
export function fetchMdmMappings(
  runId: number,
  domains: ReadonlySet<string> | null,
): Promise<MdmFound> {
  return discoveryRequest(
    `/runs/${runId}/mdm-mappings${selectedDomainsQuery(domains)}`,
    "MDM mappings",
  );
}

/** The view for the readings chosen, and what it gives. */
export function chooseMdmReadings(mapping: MdmMappingRules): Promise<MdmView> {
  return discoveryRequest("/mdm-mappings/sql", "MDM mapping", postJson(mapping));
}

/** What a view's SQL gives, as the person edited it. */
export async function previewMdmMapping(entity: string, sql: string): Promise<MdmPreview> {
  return (
    await discoveryRequest<{ preview: MdmPreview }>(
      "/mdm-mappings/preview",
      "MDM mapping counts",
      postJson({ entity, sql }),
    )
  ).preview;
}

/** Create the view, marked as an MDM mapping. `queued`: it waits for approval. */
export function acceptMdmMapping(view: {
  name: string;
  domain_id: string;
  sql: string;
}): Promise<{ name: string; status: "created" | "queued" }> {
  return changesTables(discoveryRequest("/mdm-mappings", "MDM mapping", postJson(view)));
}

/** Every proposal of a run no reviewer has decided, the highest score first, and the score from
 *  which a row starts ticked. */
export interface RunProposals {
  proposals: RunProposal[];
  /** The signed-in person's threshold: rows scoring at least it start ticked. */
  threshold: number;
  /** The score a run keeps a suggestion at, which `below_threshold` is against. */
  kept_at: number;
  /** The signed-in person's filter on the Score column, in percent, applied when the results
   *  open (REQ-413, amended 2026-11-18); null when they cleared it. */
  score_filter: ScoreFilter | null;
}

/** REQ-413: a filter on a run's Score column, as the list's column filter holds it; a number
 *  column's menu offers only number operators, which are all the server keeps. */
export type ScoreFilter = FilterSpec;

/** REQ-413: keep the Score filter set in a run's results as the signed-in person's own; null
 *  keeps it cleared. */
export function saveDiscoveryScoreFilter(
  filter: ScoreFilter | null,
): Promise<{ filter: ScoreFilter | null }> {
  return discoveryRequest("/score-filter", "Discovery score filter", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ filter }),
  });
}

export function fetchRunProposals(runId: number): Promise<RunProposals> {
  return discoveryRequest(`/runs/${runId}/proposals`, "Run proposals");
}

/** REQ-413: keep the score from which a run's proposals start ticked as the signed-in person's
 *  own. */
export function saveDiscoveryThreshold(threshold: number): Promise<{ threshold: number }> {
  return discoveryRequest("/threshold", "Discovery threshold", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ threshold }),
  });
}

/** What a reviewer decided in a run's result: the proposals to accept, and those not to
 *  recommend again. One in neither stays undecided. An accepted proposal carries a name only
 *  where a person typed one in the row's edit dialog (with the cardinality they set there); without one the server names it, telling it apart from names
 *  already held (REQ-415). */
export interface RunDecisions {
  accept: {
    id: number;
    name?: string;
    cardinality?: string;
    /** REQ-2192: the columns supplied for a proposal that names none; both or neither. */
    source_column?: string;
    target_column?: string;
  }[];
  not_again: number[];
}

export interface DecisionResult {
  id: number;
  action: "accept" | "not_again";
  ok: boolean;
  error?: string;
  relationship_id?: string;
}

export async function applyRunDecisions(
  runId: number,
  decisions: RunDecisions,
): Promise<DecisionResult[]> {
  return (
    await changesTables(
      discoveryRequest<{ results: DecisionResult[] }>(
        `/runs/${runId}/apply`,
        "Apply",
        postJson(decisions),
      ),
    )
  ).results;
}

export async function fetchRejectedCount(): Promise<number> {
  const resp = await fetch(`${API_BASE_RAW}/admin/discover/candidates/rejected/count`);
  if (!resp.ok) throw httpError("Fetch rejected count", resp.status);
  const data = await resp.json();
  return data.count;
}

export async function clearRejectedCandidates(): Promise<{ deleted: number }> {
  const resp = await fetch(`${API_BASE_RAW}/admin/discover/candidates/rejected`, {
    method: "DELETE",
  });
  if (!resp.ok) throw httpError("Clear rejections", resp.status);
  return resp.json();
}

// --- Schema Discovery ---

export interface DiscoveredColumn {
  name: string;
  type: string;
  nullable: boolean;
  description: string;
  source_path: string;
}

export interface DiscoverSchemaResponse {
  source_id: string;
  source_type: string;
  columns: DiscoveredColumn[];
}

export async function discoverSourceSchema(
  sourceId: string,
  hints?: {
    collection?: string;
    index?: string;
    keyspace?: string;
    table?: string;
    metric?: string;
    sample_limit?: number;
    // REQ-1767: kafka discovery hints.
    topic?: string;
    value_format?: string;
    schema_registry_url?: string;
    // REQ-150: kafka SchemaSource.SAMPLE mode — used only when schema_registry_url is unset.
    bootstrap_servers?: string;
  },
): Promise<DiscoverSchemaResponse> {
  const resp = await fetch(`${API_BASE_RAW}/admin/schema-discovery/discover/${sourceId}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(hints ?? {}),
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed("discoverSourceSchema", resp.status)));
  }
  return resp.json();
}

/** REQ-2234: a table defined on a Redis, Elasticsearch or Prometheus source, each type's fields. */
export interface DefinedTableInput {
  name: string;
  columns: { name: string; data_type: string; path?: string }[];
  key_pattern?: string;
  key_column?: string;
  value_type?: string;
  index?: string;
  metric?: string;
  value_column?: string;
  default_range?: string;
}

// REQ-2234: write a defined table to its source's mapping, so that it can be registered and read.
export async function defineSourceTable(sourceId: string, table: DefinedTableInput): Promise<void> {
  const resp = await fetch(`${API_BASE_RAW}/admin/schema-discovery/tables/${sourceId}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(table),
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed("defineSourceTable", resp.status)));
  }
}

// REQ-1093: introspect declared UNIQUE constraints for one (schema, table) to seed the
// register/edit "Uniques" panel. Empty list when the source declares none.
export async function fetchTableUniqueConstraints(
  sourceId: string,
  schema: string,
  table: string,
): Promise<{ name: string; columns: string[] }[]> {
  const qs = new URLSearchParams({ schema, table }).toString();
  const resp = await fetch(
    `${API_BASE_RAW}/admin/schema-discovery/unique-constraints/${sourceId}?${qs}`,
  );
  if (!resp.ok) {
    const body = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(body, requestFailed("fetchTableUniqueConstraints", resp.status)));
  }
  const json = await resp.json();
  return json.unique_constraints ?? [];
}

// The canonical IR data-type vocabulary (REQ-846) offered when a steward assigns a
// column's type during schema discovery — engine-independent, translated to the store's
// physical type at landing.
export async function fetchIrTypes(): Promise<string[]> {
  const resp = await fetch(`${API_BASE_RAW}/admin/schema-discovery/ir-types`);
  if (!resp.ok) throw httpError("IR types fetch", resp.status);
  return resp.json();
}

// --- Config ---

export async function downloadConfig(): Promise<string> {
  const resp = await fetch(`${API_BASE_RAW}/admin/config`);
  if (!resp.ok) throw httpError("Config download", resp.status);
  return resp.text();
}

// REQ-1919: the sections of the model a configuration file can carry, in the order a file writes them.
export const MODEL_SECTIONS = [
  "stores",
  "regions",
  "sources",
  "domains",
  "roles",
  "data_products",
  "glossary_terms",
  "tables",
  "relationships",
  "metrics",
  "tags",
  "tag_assignments",
  "rls_rules",
  "functions",
  "webhooks",
  "scheduled_triggers",
] as const;

// REQ-1919: the model as it stands, written as a configuration file — the whole model, or only the
// chosen sections. Applied to an empty model store it builds the same model.
export async function exportModelConfig(sections: string[]): Promise<string> {
  const query = sections.length > 0 ? `?sections=${encodeURIComponent(sections.join(","))}` : "";
  const resp = await fetch(`${API_BASE_RAW}/admin/config/live${query}`);
  if (!resp.ok) throw httpError("Model export", resp.status);
  return resp.text();
}

// Both sides of the config diff — original (on-disk file) and current (live state) — normalized
// identically server-side so the diff shows only genuine changes, not section/key reordering.
export async function fetchConfigDiff(): Promise<{ original: string; current: string }> {
  const resp = await fetch(`${API_BASE_RAW}/admin/config/diff`);
  if (!resp.ok) throw httpError("Config diff", resp.status);
  return resp.json();
}

// A unified-diff patch (git-apply / patch compatible) from the startup baseline to the curated
// config — for committing UI config changes through CI/CD.
export async function downloadConfigPatch(revised: string): Promise<string> {
  const resp = await fetch(`${API_BASE_RAW}/admin/config/patch`, {
    method: "POST",
    headers: { "Content-Type": "application/x-yaml" },
    body: revised,
  });
  if (!resp.ok) throw httpError("Config patch", resp.status);
  return resp.text();
}

/** What PUT /admin/config answers: an applied file's proposals, one for each table it registered
 *  for the first time (REQ-2282), or why it was not applied. */
export type ConfigUploaded =
  | { success: true; message: string; text_proposals: ImportTextProposal[] }
  | { success: false; message: string };

export async function uploadConfig(yaml: string): Promise<ConfigUploaded> {
  const resp = await changesTables(
    fetch(`${API_BASE_RAW}/admin/config`, {
      method: "PUT",
      headers: { "Content-Type": "application/x-yaml" },
      body: yaml,
    }),
  );
  if (!resp.ok) throw httpError("Config upload", resp.status);
  return resp.json();
}

/**
 * A failed HTTP request as an Error carrying its `status`, so a surface can tell "platform
 * administrator required" (403) from a failure without parsing the message.
 */
export function httpError(op: string, status: number | string): Error {
  return Object.assign(new Error(requestFailed(op, status)), { status: Number(status) });
}

// --- Platform Settings ---

/** REQ-1432: the trace switches, one per logical subsystem. Mirrors SubsystemTracesConfig. */
export interface SubsystemTraces {
  http_api: boolean;
  outbound_http: boolean;
  catalog_database: boolean;
  result_cache: boolean;
  document_sources: boolean;
  search_sources: boolean;
  grpc_services: boolean;
}

export const SUBSYSTEM_TRACE_KEYS: (keyof SubsystemTraces)[] = [
  "http_api",
  "outbound_http",
  "catalog_database",
  "result_cache",
  "document_sources",
  "search_sources",
  "grpc_services",
];

export interface PlatformSettings {
  features?: {
    live_config_export: boolean;
    // REQ-1349: true when the caller holds `platform_settings`. The deployment-wide blocks below
    // are OMITTED from the payload for a caller without it, so a surface that edits one renders
    // only when this is set rather than reading an absent block.
    platform_settings?: boolean;
    // True only for a platform administrator: the deployment-wide platform surfaces gate on this,
    // not on `platform_settings`, which a single-tenant org administrator also holds.
    deployment_settings?: boolean;
  };
  // Deployment-wide (platform_settings). Optional because GET /admin/settings drops them for an
  // org administrator, whose settings are the org-scoped `redirect`, `cache` and `naming` mode.
  engine?: {
    jvm_heap_gb: number;
    query_max_memory: string;
    query_max_memory_per_node: string;
    query_max_total_memory: string;
    fault_tolerant_execution: boolean;
    fault_tolerant_task_memory: string;
    exchange_spool_dir: string;
  };
  redirect: {
    enabled: boolean;
    threshold: number;
    default_format: string;
    ttl: number;
  };
  sampling: {
    default_sample_size: number;
  };
  // REQ-1327: the org's hot-table and replicate settings.
  hot_tables: {
    auto_threshold: number;
    max_rows: number;
    max_bytes: number;
    refresh_interval: number | null;
  };
  replication: { hot_threshold: number; hot_interval: number; hot_max_rows: number };
  cache: {
    default_ttl: number;
  };
  // REQ-259: the org's Apollo Federation subgraph and the role whose schema it publishes.
  federation: {
    enabled: boolean;
    subgraph_name: string;
    sdl_role: string | null;
  };
  // REQ-194 (CLASH POLICY): how the org's names table settles a name clash.
  names: {
    clash_policy: "refuse" | "disambiguate";
  };
  // REQ-2365: the roles a new column's list starts with, beside the registering role.
  columns: {
    default_read_roles: string[];
  };
  naming: {
    // REQ-1327: the org's own, inherited from the deployment where it set none.
    domain_prefix: boolean;
    // REQ-194: the GraphQL convention the org's schema is named by.
    convention: string;
    sql_convention: string;
    use_domains: boolean | null;
    default_domain: string;
  };
  otel?: {
    endpoint: string;
    service_name: string;
    sample_rate: number;
    log_level: string;
    compact_cron: string;
    compact_batch_size: number;
    compact_file_chunk: number;
    ops_snapshot_retention_hours: number | null;
    span_export_delay_millis: number;
    otlp2parquet_max_age_secs: number;
    collector_batch_timeout_ms: number;
    s3_endpoint: string;
    support_endpoint: string;
    support_redact_sql_literals: boolean;
    support_redact_attributes: string[];
    // REQ-1432: which subsystems emit spans. Keys are the logical subsystem names the backend's
    // SubsystemTracesConfig declares.
    subsystem_traces: SubsystemTraces;
  };
  // The row limit is the org's (REQ-1327); the traversal limits are absent for an org administrator.
  graphql_remote: {
    max_object_depth?: number;
    max_list_depth?: number;
    max_list_items?: number;
    max_rows: number;
  };
  cdc?: {
    consumer_group_id: string;
  };
  materialize?: {
    store_url: string;
  };
  // REQ-1905: `request_timeouts` holds one value per transport, null where the transport uses the
  // default `request_timeout`.
  limits?: {
    default_row_limit: number;
    request_timeout: number;
    request_timeouts: Record<string, number | null>;
  };
}

/**
 * A settings read started ahead of the page that will consume it.
 *
 * TablesPage (and its viewsOnly twin, /views) holds its loading state until this call returns, so
 * on a loaded machine the whole page waits on one uncached round-trip that only begins once the
 * route has mounted. The guided tour knows one step early that such a page is next and calls
 * {@link prefetchSettings}; the page's own fetchSettings then adopts that promise.
 *
 * The entry is consumed exactly once, so a later read — a save on the Admin page, a manual
 * refresh — always re-queries the server and can never be served a stale snapshot.
 */
let prefetchedSettings: Promise<PlatformSettings> | null = null;

/**
 * Start the settings read now so a later {@link fetchSettings} resolves without waiting. A
 * rejection is held until the real caller adopts it, so the error still reaches the page that
 * asked for settings.
 */
export function prefetchSettings(): void {
  if (prefetchedSettings) return;
  const inflight = fetchSettings();
  prefetchedSettings = inflight;
  // An unadopted rejection would surface as an unhandled promise rejection; a no-op handler marks
  // it handled without discarding it — the stored promise still rejects for whoever adopts it.
  inflight.catch(() => undefined);
}

export async function fetchSettings(): Promise<PlatformSettings> {
  const warm = prefetchedSettings;
  if (warm) {
    prefetchedSettings = null;
    return warm;
  }
  const resp = await fetch(`${API_BASE_RAW}/admin/settings`);
  if (!resp.ok) {
    // `status` lets a surface tell "platform administrator required" (403) from a failure.
    throw Object.assign(new Error(requestFailed("Settings fetch", resp.status)), {
      status: resp.status,
    });
  }
  return resp.json();
}

// --- Federation engine selection (REQ-916) ---

export interface EngineConfigField {
  config_key: string;
  label: string;
  type: "string" | "number" | "boolean" | "select";
  required: boolean;
  placeholder?: string;
  /** Choices for `type: "select"`. */
  options?: { value: string; label: string }[];
  /** REQ-1575: write-only — the GET carries no value, only `secret_set`'s bit. */
  secret?: boolean;
}

export interface EngineRegistryEntry {
  key: string;
  label: string;
  /** The hosted services that are this engine (e.g. managed PostgreSQL), shown in the picker. */
  managed?: string;
  description: string;
  config_fields: EngineConfigField[];
  /** Every type configurable on this engine: live-attach ∪ landed-replica reach (REQ-947). */
  reachable_source_types?: string[];
  /** Types this engine reads LIVE (queried in place, always fresh): an attach connector, or a code
   *  type whose built and dev-mode sources it attaches (REQ-2100, REQ-2267). */
  live_source_types?: string[];
  /** Code types this engine reads LIVE in dev mode alone; their built sources land (REQ-2267). */
  dev_live_source_types?: string[];
  /** The part of `dev_live_source_types` whose built sources the engine refuses by name for want
   *  of the identity directory shared with its server (a Postgres engine). */
  identity_gated_source_types?: string[];
  /** REQ-2492: every type this engine reaches, by its reach label, as the server computes it. */
  source_type_reach?: Record<string, SourceTypeReach>;
  /** What this install could not load for the engine (its driver library), or null: an
   *  unavailable engine reaches nothing and cannot be selected. */
  unavailable?: string | null;
}

/** REQ-2492: a type's reach on an engine: read in place (live; in dev mode alone for a code
 *  type), written by its own process (push), or a copy Provisa refreshes (pull). */
export type SourceTypeReach = "live" | "live_dev" | "live_dev_identity" | "push" | "pull";

export interface FederationEngineState {
  /** The engine the service is actually running (resolved at boot), not the persisted selection. */
  current: string;
  /** The selection stored in the platform config — what a restart would use absent an env pin. */
  persisted: string;
  /** `$PROVISA_ENGINE` when the deployment pins the engine; the pin outranks `persisted`. */
  env_pinned_engine: string | null;
  /** Current value of every config key any engine declares (connection + execution tuning).
   *  REQ-1575: minus every key declared `secret`, and with DSN passwords stripped. */
  config: Record<string, string | number | boolean | null>;
  /** REQ-1575: per secret config key, whether a value is stored. Never the value. */
  secret_set: Record<string, boolean>;
  engines: EngineRegistryEntry[];
  restart_required_note: string;
}

/** What the Sources type list is gated and annotated by (REQ-947): the engine serving the org,
 *  and what each engine reads live or from a replica. Readable by whoever registers sources --
 *  none of the engine settings, which are the platform's. */
export interface SourceReach {
  engine: string;
  engines: (Pick<
    EngineRegistryEntry,
    | "key"
    | "label"
    | "live_source_types"
    | "dev_live_source_types"
    | "identity_gated_source_types"
    | "reachable_source_types"
    | "unavailable"
  > &
    Required<Pick<EngineRegistryEntry, "source_type_reach">>)[];
}

export async function fetchSourceReach(): Promise<SourceReach> {
  const resp = await fetch(`${API_BASE_RAW}/admin/source-kinds`);
  if (!resp.ok) throw httpError("Source reach fetch", resp.status);
  return resp.json();
}

export async function fetchFederationEngine(): Promise<FederationEngineState> {
  const resp = await fetch(`${API_BASE_RAW}/admin/federation-engine`);
  if (!resp.ok) throw httpError("Federation engine fetch", resp.status);
  return resp.json();
}

export async function setFederationEngine(
  body: { engine: string } & Record<string, unknown>,
): Promise<{ success: boolean; updated: string[]; restart_required: boolean }> {
  const resp = await fetch(`${API_BASE_RAW}/admin/federation-engine`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw httpError("Federation engine update", resp.status);
  return resp.json();
}

// --- Per-org engine lane (REQ-1412) ---
// Which coordinator an org's queries land on. Separate from the deployment-wide engine KIND above:
// the org's own administrator reads and saves it on org_settings, and an operator can set it for a
// named org on the deployment check.

export type OrgEngineMode = "shared" | "isolated" | "external";

/** How an engine kind is reached: a DSN, a coordinator host/port pair (REQ-1418). */
export type OrgEngineAddressing = "url" | "endpoint";

export interface OrgEngineKind {
  key: string;
  label: string;
  description: string;
  addressing: OrgEngineAddressing;
}

export interface OrgEngineState {
  org_id: string;
  mode: OrgEngineMode;
  external_host: string | null;
  external_port: number | null;
  /** REQ-1418: the kind this org's own engine is; null means the deployment's kind. */
  engine_kind: string | null;
  /** Whether a DSN is on file. The value itself is never sent — it carries a warehouse token. */
  external_url_set: boolean;
  /** The kinds an org may operate itself, with the address each one needs. */
  external_kinds: OrgEngineKind[];
  /** False when the deployment cannot resolve a dedicated coordinator, so the option is unusable. */
  isolated_available: boolean;
  /** REQ-1412: false when the org's plan does not include a coordinator of its own. */
  isolated_entitled: boolean;
  /** The engine kind the deployment runs — the default for an org that picks none of its own. */
  engine_name: string;
  // REQ-1510/REQ-1512: on a hosted deployment the lane and the size come from the org's plan, so
  // this surface reports them and offers no control that changes them.
  /** The plan that decides the lane, or null where nothing does (self-hosted and enterprise). */
  plan: string | null;
  plan_derived: boolean;
  /** The machine the plan's lane gives this org, or null on the shared lane. */
  engine_size: OrgEngineSize | null;
  /** The dedicated coordinator's state, or null where the deployment creates none. */
  isolated_engine: IsolatedEngineStatus | null;
}

export interface OrgEngineSize {
  label: string;
  machine_type: string;
  vcpu: number;
  memory_gib: number;
  query_max_memory_gb: number;
}

export interface IsolatedEngineStatus {
  /** "ready", "starting", "stopped", "absent", or docker's own container state. */
  state: string;
}

export async function fetchOrgEngine(): Promise<OrgEngineState> {
  const resp = await fetch(`${API_BASE_RAW}/admin/org-engine`);
  if (!resp.ok) throw httpError("Org engine fetch", resp.status);
  return resp.json();
}

export interface OrgEngineSave {
  mode: OrgEngineMode;
  engine_kind?: string | null;
  external_host?: string | null;
  external_port?: number | null;
  external_url?: string | null;
}

export interface OrgEngineSaved {
  success: boolean;
  mode: OrgEngineMode;
}

async function putOrgEngine(path: string, body: OrgEngineSave): Promise<OrgEngineSaved> {
  const resp = await fetch(path, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw httpError("Org engine update", resp.status);
  return resp.json();
}

// REQ-1412: the acting org's administrator, saving the org's own lane.
export function setOrgEngine(body: OrgEngineSave): Promise<OrgEngineSaved> {
  return putOrgEngine(`${API_BASE_RAW}/admin/org-engine`, body);
}

// REQ-1412, REQ-1327: the platform administrator's, naming the org.
const platformOrgEnginePath = (orgId: string) =>
  `${API_BASE_RAW}/admin/platform/orgs/${encodeURIComponent(orgId)}/engine`;

export async function fetchPlatformOrgEngine(orgId: string): Promise<OrgEngineState> {
  const resp = await fetch(platformOrgEnginePath(orgId));
  if (!resp.ok) throw httpError("Org engine fetch", resp.status);
  return resp.json();
}

export function setPlatformOrgEngine(orgId: string, body: OrgEngineSave): Promise<OrgEngineSaved> {
  return putOrgEngine(platformOrgEnginePath(orgId), body);
}

// --- The org's own encryption key (REQ-1574) ---

/** What may be said about an org's key. No field here carries key material, by design. */
export interface OrgEncryptionState {
  org_id: string;
  configured: boolean;
  key_id?: string;
  /** First 16 hex of SHA-256 over the key: enough to recognise it, never enough to be it. */
  fingerprint?: string;
  supplied?: boolean;
  created_at?: string | null;
  created_by?: string | null;
  retired_count?: number;
}

export async function fetchOrgEncryption(): Promise<OrgEncryptionState> {
  const resp = await fetch(`${API_BASE_RAW}/admin/org-encryption`);
  if (!resp.ok) throw httpError("Org encryption fetch", resp.status);
  return resp.json();
}

/**
 * Set or rotate the key. `key_b64` null means "generate one", in which case the key exists only in
 * the ring — the response carries a fingerprint and never the key, on this call as on every other.
 */
export async function setOrgEncryption(body: { key_b64: string | null }): Promise<{
  key_id: string;
  fingerprint: string;
  supplied: boolean;
  created_at: string | null;
  created_by: string | null;
  retired_count: number;
}> {
  const resp = await fetch(`${API_BASE_RAW}/admin/org-encryption`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!resp.ok) {
    const data = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(data, requestFailed("Org encryption update", resp.status)));
  }
  return resp.json();
}

// --- Central redaction rules (REQ-2087) ---

export interface RedactionRule {
  name: string;
  pattern: string | null;
  reference: string | null;
  source?: "builtin" | "deployment" | "org";
}

export interface RedactionState {
  builtins: RedactionRule[];
  deployment: RedactionRule[];
  org: RedactionRule[];
  /** Names only: the org's secrets redacted by the automatic rule. Never a value. */
  automatic: string[];
  resolved_at_use: number;
  unresolved: string[];
  can_edit_deployment: boolean;
}

export async function fetchRedaction(): Promise<RedactionState> {
  const resp = await fetch(`${API_BASE_RAW}/admin/redaction`);
  if (!resp.ok) throw httpError("Redaction rules fetch", resp.status);
  return resp.json();
}

/** Replace the org's own rules (`scope` "org") or the deployment's (`scope` "deployment"). */
export async function saveRedactionRules(
  scope: "org" | "deployment",
  rules: RedactionRule[],
): Promise<RedactionState> {
  const path = scope === "org" ? "/admin/redaction" : "/admin/redaction/deployment";
  const resp = await fetch(`${API_BASE_RAW}${path}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      rules: rules.map(({ name, pattern, reference }) => ({ name, pattern, reference })),
    }),
  });
  if (!resp.ok) {
    const data = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(data, requestFailed("Redaction rules update", resp.status)));
  }
  return resp.json();
}

// --- MCP server status (REQ-1008) ---

export interface McpTool {
  name: string;
  description: string;
}

export interface McpServerStatus {
  enabled: boolean;
  port: number | null;
  transport: string | null;
  // Scheme-aware connect URL (https when the server serves TLS) and the TLS flag — REQ-1102/1106.
  url?: string | null;
  tls?: boolean;
  // Bundled mcp-proxy bridge command/args for the Claude Desktop config fallback — REQ-1104.
  bridge_command?: string | null;
  bridge_args?: string[];
  stdio_role: string | null;
  // The principal local calls act for, beside the role; null -> they are refused — REQ-1105.
  principal: string | null;
  max_rows: number;
  tools: McpTool[];
  enable_env_var: string;
  role_env_var: string;
  principal_env_var: string;
}

export async function fetchMcpServer(): Promise<McpServerStatus> {
  const resp = await fetch(`${API_BASE_RAW}/admin/mcp-server`);
  if (!resp.ok) throw httpError("MCP server status fetch", resp.status);
  return resp.json();
}

// --- MCP catalog search (the "explore" surface, REQ-1008) ---

export interface CatalogSearchColumn {
  name: string;
  type: string;
  description: string;
}

export interface CatalogSearchHit {
  schema: string;
  table: string;
  breadcrumb: string;
  matched_on: { level: string; column: string | null };
  score: number;
  branch: {
    schema: string;
    table: string;
    description: string;
    columns: CatalogSearchColumn[];
    foreign_keys: {
      column: string;
      references_schema: string;
      references_table: string;
      references_column: string;
    }[];
  };
}

export async function searchCatalog(
  query: string,
  role: string,
  k = 5,
): Promise<CatalogSearchHit[]> {
  const resp = await fetch(`${API_BASE_RAW}/admin/mcp/search-catalog`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "x-provisa-role": role },
    body: JSON.stringify({ query, k }),
  });
  if (!resp.ok) {
    const data = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(data, requestFailed("Catalog search", resp.status)));
  }
  const json = await resp.json();
  return json.results ?? [];
}

// --- Cache (Redis) + materialize-store settings (REQ-917) ---

export interface CacheStorageState {
  cache: { enabled: boolean; redis_url: string; default_ttl: number | null };
  materialized_views: { default_ttl: number | null };
  materialize: { store_url: string; default_store_url: string };
  restart_required_note: string;
}

export async function fetchCacheStorage(): Promise<CacheStorageState> {
  const resp = await fetch(`${API_BASE_RAW}/admin/cache-storage`);
  if (!resp.ok) throw httpError("Cache/storage fetch", resp.status);
  return resp.json();
}

export async function setCacheStorage(
  body: Partial<{
    cache: Partial<CacheStorageState["cache"]>;
    materialized_views: Partial<CacheStorageState["materialized_views"]>;
    materialize: { store_url: string };
  }>,
): Promise<{ success: boolean; updated: string[]; restart_required: boolean }> {
  const resp = await fetch(`${API_BASE_RAW}/admin/cache-storage`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw httpError("Cache/storage update", resp.status);
  return resp.json();
}

// --- Encryption key management (REQ-918) ---

export interface EncryptionProviderField {
  config_key: string;
  label: string;
  type: "string";
  required: boolean;
  secret?: boolean;
  placeholder?: string;
}

export interface EncryptionProvider {
  key: string;
  label: string;
  description: string;
  /** False for providers whose runtime hasn't landed yet — shown but not selectable. */
  available: boolean;
  config_fields: EncryptionProviderField[];
}

export interface EncryptionState {
  provider: string;
  key_id: string | null;
  key_present: boolean | null;
  /** The fingerprint of the master key in use: the one this deployment's secrets are recorded
   *  under, else the one this host holds; null when there is none. A deployment with one
   *  generates no other (REQ-918). */
  key_fingerprint: string | null;
  providers: EncryptionProvider[];
  /** Per-provider persisted config (keyed by provider key), minus every secret field (REQ-1575). */
  config: Record<string, Record<string, unknown>>;
  /** REQ-1575: per provider, per secret field, whether a value is stored. Never the value. */
  secret_set: Record<string, Record<string, boolean>>;
  restart_required_note: string;
}

export async function fetchEncryption(): Promise<EncryptionState> {
  const resp = await fetch(`${API_BASE_RAW}/admin/encryption`);
  if (!resp.ok) throw httpError("Encryption fetch", resp.status);
  return resp.json();
}

export async function setEncryption(body: {
  provider: string;
  key_id?: string | null;
  config?: Record<string, unknown>;
}): Promise<{ success: boolean; restart_required: boolean }> {
  const resp = await fetch(`${API_BASE_RAW}/admin/encryption`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw httpError("Encryption update", resp.status);
  return resp.json();
}

// REQ-1574: the key is generated INTO the OS keychain and is never returned. With no keychain to
// hold it the server refuses (503) rather than putting a master key on the wire. REQ-918: a
// deployment whose secrets are already written under a key refuses too (409) — it provisions a
// key, it does not replace one.
export async function generateEncryptionKey(body: {
  key_id?: string | null;
}): Promise<{ stored: boolean; key_id: string }> {
  const resp = await fetch(`${API_BASE_RAW}/admin/encryption/generate-key`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw httpError("Key generation", resp.status);
  return resp.json();
}

// --- Auth provider config (REQ-919) ---

export interface AuthProviderField {
  config_key: string;
  label: string;
  /** REQ-1265: "boolean" is a true/false setting, shown as a checkbox and saved as a boolean. */
  type: "string" | "boolean";
  required: boolean;
  secret?: boolean;
  placeholder?: string;
}

export interface AuthProviderMeta {
  key: string;
  label: string;
  description: string;
  config_fields: AuthProviderField[];
}

export interface AuthConfigState {
  provider: string;
  providers: AuthProviderMeta[];
  /** Per-provider config, minus client secrets and signing secrets (REQ-1575). */
  config: Record<string, Record<string, unknown>>;
  /** REQ-1575: per provider, per secret field, whether a value is stored. Never the value. */
  secret_set: Record<string, Record<string, boolean>>;
  common: {
    default_role: string;
    assignments_source: string;
    trust_upstream: boolean;
    allow_simple_auth: boolean;
    /** REQ-1265: whether /auth/register creates local accounts (basic provider). */
    allow_registration: boolean;
  };
  restart_required_note: string;
}

export async function fetchAuthConfig(): Promise<AuthConfigState> {
  const resp = await fetch(`${API_BASE_RAW}/admin/auth`);
  if (!resp.ok) throw httpError("Auth config fetch", resp.status);
  return resp.json();
}

export async function setAuthConfig(body: {
  provider: string;
  config?: Record<string, unknown>;
  common?: Partial<AuthConfigState["common"]>;
}): Promise<{ success: boolean; restart_required: boolean }> {
  const resp = await fetch(`${API_BASE_RAW}/admin/auth`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw httpError("Auth config update", resp.status);
  return resp.json();
}

export async function updateSettings(
  settings: Partial<PlatformSettings>,
): Promise<{ success: boolean; updated: string[]; restart_required: boolean }> {
  const resp = await changesTables(
    fetch(`${API_BASE_RAW}/admin/settings`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(settings),
    }),
  );
  if (!resp.ok) {
    // A 400 names the offending field in its error `params`; the error carries them so the surface
    // can show the message on that field.
    const body = await resp.json().catch(() => null);
    throw Object.assign(
      new Error(serverMessage(body, requestFailed("Settings update", resp.status))),
      { code: body?.code, params: body?.params },
    );
  }
  const data = await resp.json();
  // A rejected value (an unknown naming convention, an engine setting that fails validation) comes
  // back 200 with success:false and a message instead of `updated`, so reading `updated.length`
  // here threw a TypeError and the reason the server gave never reached the operator.
  if (!data.success) throw new Error(serverMessage(data, "Settings update rejected"));
  return data;
}

export async function setDomainPolicy(body: {
  use_domains: boolean | null;
  default_domain: string;
}): Promise<{
  success: boolean;
  use_domains: boolean | null;
  /** REQ-2400: set when domains were turned off -- the one domain every table is stored under. */
  default_domain?: string;
}> {
  const resp = await changesTables(
    fetch(`${API_BASE_RAW}/admin/domain-policy`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  );
  if (!resp.ok) {
    const data = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(data, requestFailed("Domain policy update", resp.status)));
  }
  return resp.json();
}

// --- Views ---

// --- Query compilation and submission ---

export interface CompileResult {
  sql: string;
  semantic_sql: string;
  engine_sql: string | null;
  direct_sql: string | null;
  params: unknown[];
  route: string;
  route_reason: string;
  sources: string[];
  root_field: string;
  canonical_field: string;
  column_aliases: { field_name: string; column: string }[];
  optimizations?: string[];
  warnings?: string[];
  compiled_cypher?: string | null;
  cypher_error?: string | null;
  /** REQ-2136: the root's read as a SPARQL SELECT, its PREFIX lines with it; null with
   * ``sparql_error`` saying why there is none. */
  compiled_sparql?: string | null;
  sparql_error?: string | null;
  /** REQ-062, REQ-2136: the same read on each API served from GraphQL. */
  apis: ServedRequests;
}

/** One thing an answer says about itself (REQ-1350), as the server sends it. */
export interface StatementWarning {
  code: string;
  params: Record<string, unknown>;
  message: string;
}

/** The server's redirect handle (``redirect_url``, ``row_count``, …) as the UI holds it. Every
 *  buffered data surface answers a redirected result with one (REQ-1194, REQ-1224). */
export function toResultRedirect(handle: {
  redirect_url: string;
  row_count: number;
  expires_in?: number | null;
  content_type?: string | null;
}): ResultRedirect {
  return {
    url: handle.redirect_url,
    rowCount: handle.row_count,
    expiresIn: handle.expires_in ?? null,
    contentType: handle.content_type ?? null,
  };
}

/** What a refused statement says: in the reader's language by its code and params (serverErrors),
 * else in the server's own words; never the body it came in. */
async function refusal(resp: Response, op: string): Promise<string> {
  const text = await resp.text();
  let body: unknown = null;
  try {
    body = JSON.parse(text);
  } catch {
    // Not JSON (a proxy's page, a bare message): its text is all there is to say.
  }
  return body !== null && typeof body === "object"
    ? serverMessage(body as ServerMessageShape, requestFailed(op, resp.status))
    : text || requestFailed(op, resp.status);
}

function sqlHeaders(role: string, statsEnabled: boolean): Record<string, string> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    Accept: "application/json",
    // REQ-273: the server trusts only this header to select the acting role — the body's
    // `role` is a fallback for callers with no auth context at all. Without it here, the
    // middleware's default-assigned role silently overrode the SQL Explorer's picker.
    "X-Provisa-Role": role,
  };
  if (statsEnabled) headers["X-Provisa-Stats"] = "true";
  return headers;
}

export async function runSql(
  // A statement, or a statement with the values of its $1…$n placeholders. The values are
  // sent beside the text and bound by the server; they are never written into it.
  statement: string | { sql: string; params: (string | number)[] },
  role: string,
  statsEnabled: boolean = false,
  /** True for one page the caller bounds with its own LIMIT (a grid reading pageSize+1 rows): the
      server does not measure it against the large-result threshold. */
  paged: boolean = false,
): Promise<{
  columns: string[];
  /** REQ-1937: each column's SQL type, parallel to `columns`; null when the engine reported none. */
  column_types?: string[] | null;
  rows: Record<string, unknown>[];
  /** REQ-1350: what the answer says about itself (a row limit that cut it, …). */
  warnings?: StatementWarning[];
  error?: string;
  /** The role may not run the statement (403), as `error` says; any other failure is not one. */
  refused?: boolean;
  provisa_stats?: unknown;
  /**
   * REQ-1194 / REQ-1224: the result was landed in the results store and is there, not in `rows`
   * (which is then empty): where it is and how many rows it holds.
   */
  redirect?: ResultRedirect;
}> {
  try {
    const headers = sqlHeaders(role, statsEnabled);
    const resp = await fetch(`${API_BASE_RAW}/data/sql`, {
      // The acting role travels ONLY in X-Provisa-Role. Under "Role: All" that header is the
      // comma-separated set; a body `role` repeating it is refused as a mismatch (data.role_mismatch,
      // api/acting_role.py), because the server's acting role is one member of the set.
      method: "POST",
      headers,
      body: JSON.stringify({
        ...(typeof statement === "string"
          ? { sql: statement }
          : statement.params.length > 0
            ? statement
            : { sql: statement.sql }),
        ...(paged ? { paged: true } : {}),
      }),
    });
    if (!resp.ok) {
      return {
        columns: [],
        column_types: null,
        rows: [],
        error: await refusal(resp, "runSql"),
        ...(resp.status === 403 ? { refused: true } : {}),
      };
    }
    const json = await resp.json();
    // A result landed in the results store comes back as a handle to it, not rows.
    if (json?.redirect) {
      const handle = json.redirect;
      return {
        columns: [],
        column_types: null,
        rows: [],
        warnings: json?.extensions?.warnings ?? [],
        redirect: toResultRedirect(handle),
      };
    }
    const rows: Record<string, unknown>[] = json?.data?.sql ?? [];
    // REQ-1436: the projection comes from the response, not from the first row. Read off a row, an
    // empty result has no columns, so a filter matching nothing left the grid with no header row —
    // and therefore no filter input to clear it with. /data/sql returns `columns` on every JSON
    // response, empty result included; an answer without them is not a result, and is said as the
    // server's own words, never handed on as one with no columns.
    if (!Array.isArray(json?.columns)) {
      return {
        columns: [],
        column_types: null,
        rows: [],
        error: serverMessage(json, requestFailed("runSql", resp.status)),
      };
    }
    const columns: string[] = json.columns;
    return {
      columns,
      column_types: json.column_types ?? null,
      rows,
      warnings: json?.extensions?.warnings ?? [],
      provisa_stats: json?.provisa_stats,
    };
  } catch (e) {
    return {
      columns: [],
      column_types: null,
      rows: [],
      error: e instanceof Error ? e.message : String(e),
    };
  }
}

/** One statement's answer in a batch answered one result per statement. */
export interface StatementAnswer {
  statement: string;
  /** Each column's key, unique by position (lib/columnKeys); columnLabel gives its name. */
  columns: string[];
  column_types: string[] | null;
  rows: Record<string, unknown>[];
  warnings: StatementWarning[];
  /** Why the statement failed, as it alone would have been refused; the others still ran. */
  error?: string;
  /** REQ-1194 / REQ-1224: landed in the results store, not in `rows`. */
  redirect?: ResultRedirect;
}

/** The joins the acting role's statements may write: what the SQL canvas draws. */
export async function fetchApprovedJoins(): Promise<ApprovedJoin[]> {
  const resp = await fetch(`${API_BASE_RAW}/data/sql/approved-joins`, {
    headers: { Accept: "application/json" },
  });
  if (!resp.ok) throw new Error(await refusal(resp, "fetchApprovedJoins"));
  return ((await resp.json()) as { joins: ApprovedJoin[] }).joins;
}

/** REQ-2429: what the SQL page's Canvas draws of a statement, as the server parses it. */
/** The join types the Canvas offers. */
export type SqlJoinType = "inner" | "left" | "right" | "full";

export interface SqlCanvasModel {
  /** Tables of one ``group`` are joined to each other; ``unjoined``: no join ties it to the rest. */
  tables: { alias: string; tableId: number; group: number; unjoined: boolean }[];
  joins: {
    fromAlias: string;
    fromColumn: string;
    toAlias: string;
    toColumn: string;
    approved: boolean;
    /** The alias of the table this line's join brings in, and that join's type: null for a kind
     * the Canvas does not offer. Every line of a composite key is of the one join. */
    joined: string;
    type: SqlJoinType | null;
  }[];
  /** Each type the statement's joins have, once. */
  joinTypes: SqlJoinType[];
  columns: { alias: string; column: string }[];
  /** Each select item that is no plain column and reads one table alone, on that table's card:
   * its name in the result (null when it has none), the columns it reads and its SQL. */
  expressions: { alias: string; name: string | null; reads: string; sql: string }[];
  metric: { name: string; dimensions: string[] } | null;
  /** What the Canvas cannot draw, read only: its kind (where, cte, select ...) and its SQL. */
  also: { kind: string; sql: string }[];
  editable: boolean;
  /** The statement does not parse: the parser's message and position. */
  error: { message: string; line: number | null; col: number | null } | null;
}

/** REQ-2429: one Canvas edit of the statement. */
export type SqlCanvasEdit =
  | { op: "addTable"; tableId: number; type: SqlJoinType }
  | { op: "removeTable"; alias: string }
  | { op: "toggleColumn"; alias: string; column: string }
  | { op: "removeExpression"; alias: string; sql: string }
  | {
      op: "removeJoin";
      fromAlias: string;
      fromColumn: string;
      toAlias: string;
      toColumn: string;
    }
  | {
      op: "addJoin";
      fromAlias: string;
      fromColumn: string;
      toAlias: string;
      toColumn: string;
      type: SqlJoinType;
    }
  // REQ-2506: every join's type at once; a route's new tables and joins.
  | { op: "setJoinTypes"; type: SqlJoinType }
  | {
      op: "addRoute";
      tables: { tableId: number; alias: string | null }[];
      steps: Pick<TableRouteStep, "from" | "to" | "fromColumns" | "toColumns">[];
      type: SqlJoinType;
    }
  | { op: "setJoinType"; alias: string; type: SqlJoinType }
  // REQ-1322: a metric query's dimension chosen or not; the drawn statement removed.
  | { op: "toggleDimension"; dimension: string }
  | { op: "removeStatement" };

/** REQ-2429: what the Canvas draws of ``sql`` (POST /data/sql/canvas). The UI parses no SQL. */
export async function fetchSqlCanvas(sql: string, signal?: AbortSignal): Promise<SqlCanvasModel> {
  const resp = await fetch(`${API_BASE_RAW}/data/sql/canvas`, {
    method: "POST",
    signal,
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ sql }),
  });
  if (!resp.ok) throw new Error(await refusal(resp, "fetchSqlCanvas"));
  return (await resp.json()) as SqlCanvasModel;
}

/** REQ-2429: ``sql`` with one Canvas edit applied by the server to its FROM/JOIN clauses and
 * select list, everything else as written (POST /data/sql/canvas/edit). */
export async function editSqlCanvas(
  sql: string,
  edit: SqlCanvasEdit,
): Promise<{ sql: string; canvas: SqlCanvasModel }> {
  const resp = await fetch(`${API_BASE_RAW}/data/sql/canvas/edit`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ sql, edit }),
  });
  if (!resp.ok) throw new Error(await refusal(resp, "editSqlCanvas"));
  return (await resp.json()) as { sql: string; canvas: SqlCanvasModel };
}

/** One join of a route, between two of its tables by place. */
export interface TableRouteStep {
  from: number;
  to: number;
  fromColumns: string[];
  toColumns: string[];
  condition: string;
  cardinality: "many-to-one" | "one-to-many" | "one-to-one";
  relationships: string[];
}

/** REQ-1955: a way tables connect. ``asked`` is a table's place among the asked, null in between. */
export interface TableRoute {
  tables: { tableId: number; name: string; alias: string; asked: number | null }[];
  steps: TableRouteStep[];
}

export interface TableRoutes {
  routes: TableRoute[];
  /** A bound cut the answer short: there may be routes it does not list. */
  cut: boolean;
  /** The most in-between tables a route is looked for with. */
  maxBetween: number;
}

/** REQ-1955: how registered tables connect, fewest in-between tables first
 * (GET /data/table-routes). Read from the model: no query runs. */
export async function fetchTableRoutes(
  ask: { tables: number[]; domains: string[] | null; joined: number[][] },
  signal?: AbortSignal,
): Promise<TableRoutes> {
  const query = new URLSearchParams(ask.tables.map((id) => ["tables", String(id)]));
  // No domain at all is said by one empty name: left out, every domain is meant.
  if (ask.domains !== null)
    (ask.domains.length === 0 ? [""] : ask.domains).forEach((d) => query.append("domains", d));
  ask.joined.forEach((places) => query.append("joined", places.join(",")));
  const resp = await fetch(`${API_BASE_RAW}/data/table-routes?${query.toString()}`, {
    signal,
    headers: { Accept: "application/json" },
  });
  if (!resp.ok) throw new Error(await refusal(resp, "fetchTableRoutes"));
  return (await resp.json()) as TableRoutes;
}

/** The statements of a batch, as /data/sql splits it (a `;` in a string, a comment or a
 * dollar-quoted block does not split). Nothing is run. */
export async function splitSql(sql: string, signal?: AbortSignal): Promise<string[]> {
  const resp = await fetch(`${API_BASE_RAW}/data/sql/statements`, {
    method: "POST",
    signal,
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ sql }),
  });
  if (!resp.ok) throw new Error(await refusal(resp, "splitSql"));
  return ((await resp.json()) as { statements: string[] }).statements;
}

interface EachEntry {
  statement: string;
  warnings: StatementWarning[];
  /** Each row's values in column order. */
  data?: unknown[][];
  columns?: string[];
  column_types?: string[] | null;
  redirect?: Parameters<typeof toResultRedirect>[0];
  error?: { status: number; body: unknown };
}

/** Run a batch answered one result per statement, in order: each governed and run on its own,
 * in one request. `error` is the request's own failure (refused before any statement ran). */
export async function runSqlEach(
  sql: string,
  role: string,
  statsEnabled: boolean,
  // REQ-1937: the values of the statement's $1…$n placeholders, bound by the server; none sent
  // when there are none.
  params: (string | number)[] = [],
  // Aborts the request (Stop in the SQL editor).
  signal?: AbortSignal,
): Promise<{ answers: StatementAnswer[]; provisa_stats?: unknown; error?: string }> {
  try {
    const resp = await fetch(`${API_BASE_RAW}/data/sql`, {
      method: "POST",
      signal,
      headers: sqlHeaders(role, statsEnabled),
      body: JSON.stringify(
        params.length > 0 ? { sql, results: "each", params } : { sql, results: "each" },
      ),
    });
    if (!resp.ok) return { answers: [], error: await refusal(resp, "runSql") };
    const json = (await resp.json()) as { results: EachEntry[]; provisa_stats?: unknown };
    const answers = await Promise.all(
      json.results.map(async (e): Promise<StatementAnswer> => {
        const empty = { statement: e.statement, columns: [], column_types: null, rows: [] };
        if (e.error)
          return {
            ...empty,
            warnings: e.warnings,
            // Said as the same statement's refusal alone is said.
            error: await refusal(
              new Response(JSON.stringify(e.error.body), { status: e.error.status }),
              "runSql",
            ),
          };
        if (e.redirect)
          return { ...empty, warnings: e.warnings, redirect: toResultRedirect(e.redirect) };
        if (!Array.isArray(e.columns) || !Array.isArray(e.data))
          throw new Error(`runSql: an answer for "${e.statement}" holds neither rows nor error`);
        // Keyed by position, so two columns of one name each keep their own value.
        const keys = columnKeys(e.columns);
        return {
          statement: e.statement,
          columns: keys,
          column_types: e.column_types ?? null,
          rows: e.data.map((row) => rowByKeys(keys, row)),
          warnings: e.warnings,
        };
      }),
    );
    return { answers, provisa_stats: json.provisa_stats };
  } catch (e) {
    return { answers: [], error: e instanceof Error ? e.message : String(e) };
  }
}

// REQ-1519: the plan the ONE pipeline would have executed, described by the target's own EXPLAIN.
export interface ExplainNodeDto {
  op: string;
  detail: Record<string, string>;
  rows: number | null;
  cost: number | null;
  actual_ms: number | null;
  children: ExplainNodeDto[];
}

export interface ExplainResponse {
  route: string;
  route_reason: string;
  dialect: string;
  analyzed: boolean;
  sources: string[];
  optimizations: string[];
  sql: string;
  // REQ-1322: the metric expansion in semantic terms; null when the statement referenced no
  // metric. `sql` is the physical lowering — it names source catalogs the pipeline refuses on
  // the way back in, so this is the only expansion form that can be pasted into an editor.
  semantic_sql: string | null;
  plan: ExplainNodeDto[];
  mermaid: string;
}

export async function explainSql(
  sqlText: string,
  role: string = "org_admin",
  analyze: boolean = false,
): Promise<ExplainResponse> {
  const resp = await fetch(`${API_BASE_RAW}/data/sql/explain`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
      "X-Provisa-Role": role,
    },
    body: JSON.stringify({ sql: sqlText, analyze }),
  });
  if (!resp.ok) throw new Error(await refusal(resp, "explainSql"));
  return resp.json();
}

/** REQ-2377: one surface's equivalent of a SQL statement: its query (text, or a gRPC or MCP
 * call), or why it has none there, with the part of the statement to blame. ``clause`` is null
 * where no part of it is: the statement lacks something, or is refused as a whole. */
export interface SqlEquivalent<Q = string> {
  query: Q | null;
  clause: string | null;
  reason: string | null;
}

/** REQ-2377: a JSON:API request reads a page. ``first_page`` is set where the statement reads more
 * rows than one holds: the request reads its first ``rows``. The rest are at the answer's
 * ``links.next`` where it is ``linked``, else at the next ``page[number]``, up to the statement's
 * own ``limit`` where it has one. */
export interface JsonApiEquivalent extends SqlEquivalent {
  first_page: { rows: number; limit: number | null; linked: boolean } | null;
}

/** REQ-2377: a relationship a statement joins along that is not registered: the two tables, their
 * columns in pairs, and how many rows meet, null where the tables' keys do not settle it. */
export interface MissingRelationship {
  source_table_id: number;
  source_columns: string[];
  target_table_id: number;
  target_columns: string[];
  cardinality: string | null;
}

/** REQ-2377: where the statement has no GraphQL form only because relationships are missing,
 * ``missing`` is them; else it is empty. */
export interface GraphqlEquivalent extends SqlEquivalent {
  missing: MissingRelationship[];
}

/** A gRPC call as the server writes it: the root field its method is named from, the method's
 * variant and its JSON body (provisa/compiler/sql_to_api.py GrpcRequest). */
export interface GrpcCall {
  root_field: string;
  variant: "" | "Aggregate" | "GroupBy";
  body: Record<string, unknown>;
}

/** An MCP tool call: the tool and its arguments. */
export interface McpCall {
  tool: string;
  arguments: Record<string, unknown>;
}

/** REQ-2377: a SQL statement's equivalent on each other API (POST /data/sql/convert). */
export interface SqlConversion {
  graphql: GraphqlEquivalent;
  rest: SqlEquivalent;
  jsonapi: JsonApiEquivalent;
  grpc: SqlEquivalent<GrpcCall>;
  mcp: SqlEquivalent<McpCall>;
  cypher: SqlEquivalent;
  sparql: SqlEquivalent;
}

/** REQ-062, REQ-2136: a GraphQL root field as the same read on each API served from GraphQL. */
export interface ServedRequests extends Pick<SqlConversion, "grpc" | "jsonapi" | "rest"> {
  odata: SqlEquivalent;
}

export async function convertSql(sqlText: string, role: string): Promise<SqlConversion> {
  const resp = await fetch(`${API_BASE_RAW}/data/sql/convert`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
      "X-Provisa-Role": role,
    },
    body: JSON.stringify({ sql: sqlText }),
  });
  if (!resp.ok) throw new Error(await refusal(resp, "convertSql"));
  return resp.json();
}

// REQ-2253: an NL request carries the navbar filter's selection (useViewDomains) as a list; null
// asks for no narrowing and sends none. The server intersects it with the role's domains and sends
// the model, and reads, nothing outside it.
function selectedDomainsBody(domains: ReadonlySet<string> | null): { domains?: string[] } {
  return domains ? { domains: [...domains] } : {};
}

export async function nlToSql(
  question: string,
  role: string,
  choice: QueryChoice,
  domains: ReadonlySet<string> | null,
): Promise<{ sql: string; cypher?: string; attempts: number; error?: string }> {
  try {
    const resp = await fetch(`${API_BASE_RAW}/data/nl-to-sql`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Provisa-Role": role },
      body: JSON.stringify({ question, strict: choice, ...selectedDomainsBody(domains) }),
    });
    if (!resp.ok) {
      return { sql: "", attempts: 0, error: await refusal(resp, "nlToSql") };
    }
    const result = await resp.json();
    if (result.sql) {
      const { format } = await import("sql-formatter");
      result.sql = format(result.sql, { language: "trino", tabWidth: 2, keywordCase: "upper" });
    }
    return result;
  } catch (e) {
    return { sql: "", attempts: 0, error: e instanceof Error ? e.message : String(e) };
  }
}

export async function executeQuery(
  roleId: string,
  query: string,
  variables?: Record<string, unknown>,
): Promise<unknown> {
  const resp = await fetch(`${API_BASE}/data/graphql`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "X-Provisa-Role": roleId,
    },
    body: JSON.stringify({ query, variables }),
  });
  return resp.json();
}

// --- Admin: MV, Cache, Health ---

export interface MVInfo {
  id: string;
  sourceTables: string[];
  targetTable: string;
  refreshInterval: number;
  enabled: boolean;
  status: string;
  lastRefreshAt: number | null;
  rowCount: number | null;
  lastError: string | null;
  /** The table whose version log this view is; null for any other view. */
  versionLogOf: string | null;
  /** Seconds a row its refresh reads may be committed late. */
  allowedLateness: number;
}

export interface CacheStats {
  totalKeys: number;
  hitCount: number;
  missCount: number;
  storeType: string;
  usedMemoryBytes: number | null;
  maxMemoryBytes: number | null;
  evictedKeys: number | null;
  /** Cache writes skipped because Redis had no room for them. */
  skippedWrites: number | null;
  expiredKeys: number | null;
  connectedClients: number | null;
  opsPerSec: number | null;
}

export interface CacheTableStat {
  tableId: number;
  cachedEntries: number;
}

/** One replica and its build, as the admin API reports it (REQ-1915). */
export interface ReplicaBuild {
  sourceId: string;
  schemaName: string;
  tableName: string;
  /** REQ-1922: the table's home region; null when none / no regions declared. */
  region: string | null;
  /** idle (built, nothing pending) | requested | building | failed | retired */
  state: string;
  requestedReason: string | null;
  /** engine_statement | stream_batches | store_pipeline | delta | apply_units, of the running or
   * last build */
  method: string | null;
  /** bulk_stream | row_copy */
  loadKind: string | null;
  startedAt: string | null;
  rowsCopied: number | null;
  /** A running build's rate so far. */
  rowsPerSecond: number | null;
  /** A running build waiting out a throttle: who asked it to wait, for how many seconds, and
   * until when (ISO 8601). Null when it is not waiting. */
  wait?: { by: string; seconds: number; until: string } | null;
  /** The rows of the last build that copied the whole table: an estimate of its size for a
   * running build's progress. Null before the first such build. */
  completedRows: number | null;
  /** A running build that lands a part at a time: how many of the source's mailboxes it has
   * read to their end. `first` says the replica had no copy before this build. */
  progress?: { done: number; total: number; unit: string; first: boolean } | null;
  /** The replica is read while its first build is still filling it. */
  partial?: boolean;
  /** null: there is no replica yet. */
  completedAt: string | null;
  /** When its probe last found the source unchanged since that build; null: not since. */
  verifiedAt: string | null;
  nextRefreshAt: string | null;
  /** The last failure, in English; with (REQ-1350) its code and params when the cause is a named one. */
  lastError: string | null;
  lastErrorCode: string | null;
  lastErrorParams: Record<string, unknown> | null;
  /** Builds that have failed in a row since the last one that completed. */
  failedAttempts: number;
  /** When a failed build is tried next (its wait grows with each failure in a row); null unless failed. */
  nextAttemptAt: string | null;
  /** Why a requested build has not started: English text and its code. */
  waitingOn: string | null;
  waitingOnCode: string | null;
  /** REQ-1861: while a change-feed table's listener is down, since when and the server's reason. */
  feedDownSince: string | null;
  feedError: string | null;
  /** REQ-874: the last build of a delta table. `deltaSkipped` is the code for why it was a whole
   * rebuild instead of a delta (a delta.SKIP_* value), or null when a delta was applied;
   * `deltaCursor` is the stored watermark the next delta resumes from. Both null for a non-delta table. */
  deltaSkipped: string | null;
  deltaCursor: unknown | null;
  /** What the last completed build had to say of the copy it made: a code and its particulars
   * (`replication.unreadable_messages`: count, ids, more). Null when it had nothing to say. */
  buildNotes: { code: string; params: Record<string, unknown> | null }[];
  /** REQ-2015: each index the standing landing asked for, and how it stands. */
  indexes: ReplicaIndex[];
}

/** One index a replica's standing landing asked for. A failed one carries its English text and
 * the code the UI words (`replica.index_duplicate_key`, `replica.index_failed`). */
export interface ReplicaIndex {
  name: string;
  columns: string[];
  primary: boolean;
  state: "built" | "pending" | "failed";
  error: string | null;
  errorCode: string | null;
}

export interface ReplicaBuilds {
  builds: ReplicaBuild[];
  /** The last failure to bring replicas in line with the model; null when the last pass worked. */
  convergenceError: string | null;
  convergenceErrorAt: string | null;
}

export interface HotTableStat {
  tableName: string;
  catalog: string;
  schemaName: string;
  rowCount: number;
  // What is being kept for this table: a registered promotion candidate with nothing mirrored yet
  // ("hot_candidate"), a mirrored hot copy ("hot"), a table past its Hot threshold and served
  // from its replica ("replica", REQ-826), or one past its threshold whose replica is still
  // being built and which is read live meanwhile ("replica_building").
  kind: "hot_candidate" | "hot" | "replica" | "replica_building";
  /** REQ-1922: the table's home region; null when none / no regions declared. */
  region: string | null;
}

export interface MaterializeStoreInfo {
  engineName: string;
  storeRef: string | null; // null when no materialization store is configured yet
  mvCount: number;
  instanceLocalStore: boolean; // resolved store is a local file (per-instance copy) vs shared
}

export interface ProtocolHealth {
  name: string;
  status: "running" | "down" | "disabled";
  port: number | null;
  /** Where an HTTP surface is served; a socket listener has a `port` instead. */
  path: string | null;
}

export interface SystemHealth {
  engineConnected: boolean;
  engineWorkerCount: number;
  engineActiveWorkers: number;
  metadataPoolSize: number;
  metadataPoolFree: number;
  metadataDialect: string;
  cacheMode: "disabled" | "embedded" | "server";
  cacheConnected: boolean;
  protocols: ProtocolHealth[];
  mvRefreshLoopRunning: boolean;
}

// --- Admin: Scheduled Tasks ---

/** A trigger: when it fires (a cron schedule, or a registered table's change or event), what it
 * runs (a webhook, a SQL statement or a command) and as which role, and how its last run ended. */
export interface ScheduledTask {
  id: string;
  name: string;
  /** "schedule" (cronExpression), or "change" / "event" (onTable, for onEvent). */
  firesOn: "schedule" | "change" | "event";
  cronExpression: string | null;
  /** The text scan's schedule, in place of a cron expression. */
  everyMinutes: number | null;
  onTable: string | null;
  /** change | error | quarantine. */
  onEvent: string | null;
  webhookUrl: string | null;
  /** "text_scan": the scan of text for entities (REQ-2282), changed in the Entities settings. */
  kind: "webhook" | "sql" | "command" | "agent" | "text_scan";
  sql: string | null;
  command: string | null;
  /** The agent it starts, and the person it acts for (REQ-2471). */
  agent: string | null;
  person: string | null;
  role: string | null;
  enabled: boolean;
  lastRunAt: string | null;
  /** succeeded | refused | failed. */
  lastOutcome: string | null;
  lastError: string | null;
  /** What fired the last run ("change:<table>"); null for a schedule. */
  lastFiredBy: string | null;
  /** A schedule's next firing; null for a trigger on a table. */
  nextRunAt: string | null;
}

/** REQ-2054 (TRIGGER LOAD): one trigger's, or one owner's, runs over the load view's window. */
export interface TriggerLoadTotal {
  /** The trigger, in the top triggers; null in the top owners. */
  triggerId: string | null;
  /** hand | mv | bot. */
  ownerKind: string;
  /** The owning MV's or bot's id; null for a trigger made by hand. */
  ownerId: string | null;
  runs: number;
  skipped: number;
  failed: number;
  totalMs: number;
  cpuMs: number;
  engineMs: number;
  rows: number;
  maxWaitMs: number;
}

/** REQ-2054 (TRIGGER LOAD): one trigger run, or one skipped firing. */
export interface TriggerLoadRun {
  triggerId: string;
  ownerKind: string;
  ownerId: string | null;
  firedBy: string | null;
  dueAt: string;
  startedAt: string;
  waitMs: number;
  durationMs: number;
  cpuMs: number;
  rows: number | null;
  engineMs: number | null;
  /** succeeded | refused | failed | skipped. */
  outcome: string;
  error: string | null;
}

/** REQ-2054 (TRIGGER LOAD): the load of the org's triggers over a window. */
export interface TriggerLoad {
  since: string;
  windowHours: number;
  /** time | cpu. */
  rankBy: string;
  topTriggers: TriggerLoadTotal[];
  topOwners: TriggerLoadTotal[];
  overlapped: TriggerLoadRun[];
  skipped: TriggerLoadRun[];
  waited: TriggerLoadRun[];
}

export interface LocalUser {
  id: string;
  username: string;
  email: string | null;
  display_name: string | null;
  roles: string[];
  attributes: Record<string, unknown>;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export async function fetchLocalUsers(): Promise<LocalUser[]> {
  const res = await fetch(`${API_BASE}/admin/users`);
  if (!res.ok) throw httpError("fetch users", res.status);
  return res.json();
}

export async function createLocalUser(body: {
  username: string;
  password: string;
  email?: string;
  display_name?: string;
  roles?: string[];
}): Promise<LocalUser> {
  const res = await fetch(`${API_BASE}/admin/users`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("create user", res.status)));
  }
  return res.json();
}

/** What removing a user did: an org administrator removes the person from their org; the holder
 *  of the cross-org right deletes the account everywhere. The server decides, and says which. */
export type UserRemovalScope = "org" | "account";

export async function deleteLocalUser(userId: string): Promise<UserRemovalScope> {
  const res = await fetch(`${API_BASE}/admin/users/${userId}`, { method: "DELETE" });
  if (!res.ok) {
    const body = await res.json().catch(() => null);
    throw new Error(serverMessage(body, requestFailed("delete user", res.status)));
  }
  return ((await res.json()) as { scope: UserRemovalScope }).scope;
}

export interface UserAssignment {
  id: number;
  role_id: string;
  domain_id: string;
  created_at: string;
  /** REQ-2077: a time-limited grant is held until this instant; null is held until removed. */
  expires_at: string | null;
  /** REQ-2077: the last day a request depended on the grant; null when never used. */
  last_used_at: string | null;
}

export async function fetchUserAssignments(userId: string): Promise<UserAssignment[]> {
  const res = await fetch(`${API_BASE}/admin/users/${userId}/assignments`);
  if (!res.ok) throw httpError("fetch assignments", res.status);
  return res.json();
}

/** A member's access in this environment, given in one save (REQ-2155). */
export interface MemberAccess {
  role_ids: string[];
  domain_id: string;
  expires_at: string | null;
  /** Entitlement lists of grants the save makes (REQ-2219). */
  entitlements: { role_id: string; kind: string; identifiers: string[] }[];
  /** Recorded with every list; required when there is one. */
  reason: string;
}

/** Grant a member several roles and their entitlement lists at once: all of it, or none. */
export async function grantMemberAccess(
  userId: string,
  access: MemberAccess,
): Promise<{ assignments: UserAssignment[] }> {
  const res = await fetch(`${API_BASE}/admin/users/${userId}/access`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(access),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("grant access", res.status)));
  }
  return res.json();
}

export async function removeUserAssignment(userId: string, assignmentId: number): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/users/${userId}/assignments/${assignmentId}`, {
    method: "DELETE",
  });
  if (!res.ok) throw httpError("remove assignment", res.status);
}

/** A grant, mask or row rule that names a derived role or one of its value roles (REQ-2079). */
export interface DerivedRoleUse {
  kind: string;
  name: string;
  via: string[];
}

/** An attribute the org declares as a derived role (REQ-2057, REQ-2078): its description, the
 *  values it has been seen with (each a value role, `<attribute>__<value>`) and what names it. */
export interface DeclaredDerivedRole {
  attribute: string;
  description: string;
  values: string[];
  uses: DerivedRoleUse[];
}

/** The org's derived roles, and whether the list is the org's own or the deployment
 *  configuration's. */
export interface DerivedRoles {
  roles: DeclaredDerivedRole[];
  source: "org" | "deployment";
}

export async function fetchDerivedRoles(): Promise<DerivedRoles> {
  const res = await fetch(`${API_BASE}/admin/derived-roles`);
  if (!res.ok) throw httpError("fetch derived roles", res.status);
  return res.json();
}

async function refusedOrJson(res: Response, what: string): Promise<unknown> {
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed(what, res.status)));
  }
  return res.json();
}

/** Declare a derived role, or change its description. */
export async function saveDerivedRole(attribute: string, description: string): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/derived-roles/${encodeURIComponent(attribute)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ description }),
  });
  await refusedOrJson(res, "save derived role");
}

/** Stop deriving roles from an attribute. */
export async function deleteDerivedRole(attribute: string): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/derived-roles/${encodeURIComponent(attribute)}`, {
    method: "DELETE",
  });
  await refusedOrJson(res, "delete derived role");
}

/** One attribute of a member: the org's record, or what their identity provider supplied at their
 *  last sign-in. Where both name it, the org's value is in force and the provider's is overridden. */
export interface MemberAttribute {
  name: string;
  value: string;
  source: "org" | "idp";
  overridden: boolean;
}

function attributesPath(userId: string, name?: string): string {
  const base = `${API_BASE}/admin/users/${encodeURIComponent(userId)}/attributes`;
  return name === undefined ? base : `${base}/${encodeURIComponent(name)}`;
}

export async function fetchMemberAttributes(userId: string): Promise<MemberAttribute[]> {
  const res = await fetch(attributesPath(userId));
  if (!res.ok) throw httpError("fetch attributes", res.status);
  return res.json();
}

export async function setMemberAttribute(
  userId: string,
  name: string,
  value: string,
): Promise<MemberAttribute> {
  const res = await fetch(attributesPath(userId, name), {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ value }),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("set attribute", res.status)));
  }
  return res.json();
}

export async function deleteMemberAttribute(userId: string, name: string): Promise<void> {
  const res = await fetch(attributesPath(userId, name), { method: "DELETE" });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("delete attribute", res.status)));
  }
}

/** REQ-1551: a person's username on the organization's git host; null when none is recorded. */
export async function fetchGitId(userId: string): Promise<string | null> {
  const res = await fetch(`${API_BASE}/admin/users/${encodeURIComponent(userId)}/git-id`);
  if (!res.ok) throw httpError("fetch git id", res.status);
  return ((await res.json()) as { git_id: string | null }).git_id;
}

/** Record it, or clear it with null; what was stored. */
export async function setGitId(userId: string, gitId: string | null): Promise<string | null> {
  const res = await fetch(`${API_BASE}/admin/users/${encodeURIComponent(userId)}/git-id`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ git_id: gitId }),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("set git id", res.status)));
  }
  return ((await res.json()) as { git_id: string | null }).git_id;
}

export interface OrgInvite {
  token: string;
  org_id: string;
  org_name: string;
  role_id: string | null;
  // REQ-1287: the address the invitation was sent to, absent on a shareable link.
  email: string | null;
  created_by: string;
  expires_at: string;
  used_at: string | null;
  used_by: string | null;
  // REQ-1310: only on the creation response — what happened to the message. "not_addressed",
  // "saas_only", "sent", or "failed: <reason>".
  delivery?: string;
  // REQ-1594: how many redemptions the link has admitted and how many it admits in total. null is
  // unlimited — an open link, which "used_at is set" no longer describes.
  uses: number;
  max_uses: number | null;
  // REQ-1595/REQ-1600: what each redeemer is given to work in. "none" seats them in the org;
  // "shared" seats everyone in `env_name`; "per_visitor" mints one per redeemer, reaped after
  // `env_ttl_seconds` of disuse.
  env_policy: string;
  env_ttl_seconds: number | null;
  env_name: string | null;
}

// REQ-1595: the env policies an invitation can carry, as the API names them.
export const ENV_POLICY_NONE = "none";
export const ENV_POLICY_PER_VISITOR = "per_visitor";
export const ENV_POLICY_SHARED = "shared";

export interface CreateInviteOptions {
  roleId?: string;
  expiresInDays?: number;
  // REQ-1287: addressing the invite to an email is what lets the invitee be told they have a
  // pending invitation on first sign-in. Omit for a shareable link.
  email?: string;
  // REQ-1594: null is unlimited, which is the only answer an open link can give. Omitted is the
  // single-use invitation every caller minted before open invites existed.
  maxUses?: number | null;
  // REQ-1595/REQ-1600.
  envPolicy?: string;
  envTtlSeconds?: number | null;
  envName?: string | null;
}

export interface InviteInfo {
  token: string;
  org_id: string;
  org_name: string;
  role_id: string | null;
  valid: boolean;
  /** REQ-2006: the demo whose sandbox it opens with no account; null, an account redeems it. */
  demo: string | null;
}

export async function fetchInvites(): Promise<OrgInvite[]> {
  const res = await fetch(`${API_BASE}/admin/invites`);
  if (!res.ok) throw httpError("fetchInvites", res.status);
  return res.json();
}

export async function createInvite(
  orgId: string,
  opts: CreateInviteOptions = {},
): Promise<OrgInvite> {
  const res = await fetch(`${API_BASE}/admin/invites`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      org_id: orgId,
      role_id: opts.roleId ?? null,
      expires_in_days: opts.expiresInDays ?? 7,
      email: opts.email ?? null,
      // REQ-1594: `undefined` is absent from the JSON, so an omitted ceiling is the server's
      // default of one rather than the unlimited that `null` means.
      max_uses: opts.maxUses === undefined ? 1 : opts.maxUses,
      env_policy: opts.envPolicy ?? ENV_POLICY_NONE,
      env_ttl_seconds: opts.envTtlSeconds ?? null,
      env_name: opts.envName ?? null,
    }),
  });
  if (!res.ok) throw httpError("createInvite", res.status);
  return res.json();
}

export async function revokeInvite(token: string): Promise<void> {
  const res = await fetch(`${API_BASE}/admin/invites/${token}`, { method: "DELETE" });
  if (!res.ok) throw httpError("revokeInvite", res.status);
}

/** What the server answers for an invitation nobody can redeem any more: unknown, spent, expired. */
const DEAD_INVITE_CODES = new Set([
  "auth.invite_not_found",
  "auth.invite_already_used",
  "auth.invite_expired",
]);

export async function fetchInviteInfo(token: string): Promise<InviteInfo> {
  // Use public endpoint that's not behind auth middleware — invites must be
  // fetchable before login, when there's no bearer token.
  const res = await fetch(`/public/invite-info/${token}`);
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    const message = serverMessage(data, requestFailed("fetchInviteInfo", res.status));
    if (DEAD_INVITE_CODES.has(data.code)) throw new InviteRefusedError(message);
    throw new Error(message);
  }
  return res.json();
}

// Redeem an invite for the CURRENT bearer-authenticated user (Firebase/OIDC). The global
// authFetch wrapper attaches the just-stored provisa_token as the bearer, so no header is set here.
export interface PendingInvite {
  token: string;
  org_id: string;
  org_name: string;
  role_id: string | null;
  expires_at: string;
}

/**
 * REQ-1287: invitations addressed to the signed-in user's email that are still open. Onboarding
 * uses this to answer "do you have an invitation?" without the user needing to already hold the
 * token — an invited person who arrives via the front door otherwise looks like a stranger.
 */
export async function fetchMyInvites(): Promise<PendingInvite[]> {
  const res = await fetch("/auth/my-invites");
  if (!res.ok) throw httpError("my-invites", res.status);
  const data = await res.json();
  return data.invites;
}

/**
 * REQ-1616: the server refused the invitation itself -- unknown (deleted, or from before a reset of
 * the deployment), spent or expired. Every retry would be refused the same way, so whoever holds it
 * drops it; any other failure leaves it held for a retry.
 */
export class InviteRefusedError extends Error {
  /** REQ-1308: refused because this account issued it, not because the link is spent. */
  readonly selfIssued: boolean;
  constructor(message: string, selfIssued = false) {
    super(message);
    this.name = "InviteRefusedError";
    this.selfIssued = selfIssued;
  }
}

export async function redeemInvite(
  token: string,
): Promise<{ user_id: string; org_id: string; role_id: string }> {
  const res = await fetch(`/auth/redeem-invite`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ token }),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    const message = serverMessage(data, requestFailed("Redeem invite", res.status));
    if (res.status === 400 && data.code === "auth.invalid_invite_token") {
      throw new InviteRefusedError(message);
    }
    if (res.status === 403 && data.code === "auth.self_invite_redemption") {
      throw new InviteRefusedError(message, true);
    }
    throw new Error(message);
  }
  return res.json();
}

/** REQ-1568: an org whose auto-join rule matches the signed-in address, offered as a choice. */
export interface AutoJoinOffer {
  org_id: string;
  org_name: string;
  role_id: string;
}

/**
 * REQ-1568: the orgs claiming this address that were NOT joined at sign-in.
 *
 * Empty in the ordinary case — a single claim is joined before the page loads. A list here means
 * several orgs matched and the server declined to pick one, so the question comes to the person.
 */
export async function fetchAutoJoinOffers(): Promise<AutoJoinOffer[]> {
  const res = await fetch("/auth/auto-join-offers");
  if (!res.ok) throw httpError("auto-join-offers", res.status);
  const data = await res.json();
  return data.offers;
}

/** Join the chosen org. The server records the opt-out for every claim passed over. */
export async function acceptAutoJoin(orgId: string): Promise<{ org_id: string; role_id: string }> {
  const res = await fetch("/auth/auto-join", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ org_id: orgId }),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("auto-join", res.status)));
  }
  return res.json();
}

/** Turn down every claim, so the page can go on offering org creation. */
export async function declineAutoJoin(): Promise<string[]> {
  const res = await fetch("/auth/auto-join/decline", { method: "POST" });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("auto-join decline", res.status)));
  }
  return (await res.json()).declined;
}

export async function reloadQueryEngineCatalog(
  catalog = "otel",
): Promise<{ success: boolean; errors: string[] }> {
  const res = await fetch(
    `${API_BASE}/admin/query-engine/reload-catalog?catalog=${encodeURIComponent(catalog)}`,
    { method: "POST" },
  );
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("reload-catalog", res.status)));
  }
  return res.json();
}

export async function restartQueryEngine(): Promise<{
  success: boolean;
  container: string;
  output: string;
}> {
  const res = await fetch(`${API_BASE}/admin/query-engine/restart`, { method: "POST" });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("restart", res.status)));
  }
  return res.json();
}

export async function recomputeSchemaClusters(): Promise<{
  success: boolean;
  tables_clustered: number;
}> {
  const res = await fetch(`${API_BASE}/admin/schema-clusters/recompute`, { method: "POST" });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("recompute", res.status)));
  }
  return res.json();
}

/** REQ-2427 (3): the example questions the language model wrote for what `role` reaches in
 * `domains` (null: every domain), in `language`. None when no language model is set up. */
export async function fetchNlExamples(
  role: string,
  domains: ReadonlySet<string> | null,
  language: string,
): Promise<string[]> {
  const res = await fetch(`${API_BASE}/query/nl/examples`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Provisa-Role": role },
    body: JSON.stringify({ language, ...selectedDomainsBody(domains) }),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ error: res.statusText }));
    throw new Error(serverMessage(data, data.error || requestFailed("NL examples", res.status)));
  }
  return (await res.json()).examples;
}

/** REQ-2427 (5): how an NL answer was reached, as its job recorded it (the chat's format states it). */
export type { HowAnswered as NlHowAnswered } from "../../packages/agent-react/src/index";

// --- Apache Ossie semantic interchange (REQ-1316) ---

/** The live Ossie export endpoint path (shown copyable in the Model area UI). */
export const OSSIE_ENDPOINT_PATH = "/admin/ossie";

export interface OssieColumnProposal {
  name: string;
  /** The field's own name, when it differs from the column it reads. */
  alias: string | null;
  datatype: string | null;
  description: string | null;
  is_primary_key: boolean;
}

export interface OssieTableProposal {
  name: string;
  table_name: string;
  schema_name: string;
  source_id: string;
  description: string | null;
  columns: OssieColumnProposal[];
  /** Fields that are computations, not columns of the source: named, never registered. */
  not_importable: { name: string; expression: string }[];
  primary_key: string[];
  unique_keys: string[][];
  modeling_role?: string | null;
  modeling_history?: string | null;
}

export interface OssieRelationshipProposal {
  name: string;
  from: string;
  to: string;
  from_columns: string[];
  to_columns: string[];
}

export interface OssieMetricProposal {
  name: string;
  expression: string;
  datatype: string | null;
  description: string | null;
  ai_context: string | null;
}

/** Registration PROPOSALS parsed from a posted Ossie document — nothing is
 * registered server-side; the review screen applies checked items through the
 * existing registration mutations (imports never bypass registration review). */
export interface OssieImportProposals {
  model_name: string;
  tables: OssieTableProposal[];
  relationships: OssieRelationshipProposal[];
  metrics: OssieMetricProposal[];
}

/** GET the canonical live Ossie YAML document. */
export async function fetchOssieYaml(): Promise<string> {
  const resp = await fetch(`${API_BASE}${OSSIE_ENDPOINT_PATH}`);
  if (!resp.ok) throw httpError("Ossie export", resp.status);
  return resp.text();
}

/** REQ-1967: the governed catalog as a dbt sources file, as `role` is served it. */
export const DBT_SOURCES_ENDPOINT_PATH = "/admin/dbt/sources";

export async function fetchDbtSourcesYaml(role: string): Promise<string> {
  const resp = await fetch(
    `${API_BASE}${DBT_SOURCES_ENDPOINT_PATH}?role=${encodeURIComponent(role)}`,
  );
  if (!resp.ok) {
    const body = await resp.json().catch(() => null);
    throw new Error(serverMessage(body, requestFailed("dbt sources export", resp.status)));
  }
  return resp.text();
}

/** POST a raw Ossie YAML/JSON document; returns registration proposals. */
export async function importOssie(body: string): Promise<OssieImportProposals> {
  const resp = await fetch(`${API_BASE}${OSSIE_ENDPOINT_PATH}/import`, {
    method: "POST",
    headers: { "Content-Type": "application/yaml" },
    body,
  });
  if (!resp.ok) {
    const data = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(data, requestFailed("Ossie import", resp.status)));
  }
  return resp.json();
}

// --- Settings catalog (REQ-1913) ---

export type CatalogType = "int" | "float" | "bool" | "enum" | "str" | "list" | "map" | "secret";

export interface CatalogSetting {
  key: string;
  type: CatalogType;
  unit?: string;
  min?: number;
  max?: number;
  choices?: string[];
  /** What the process runs with. For a restart setting, `stored` is what the next start uses. */
  value?: unknown;
  running_value?: unknown;
  source: "stored" | "env" | "config" | "default";
  default: unknown;
  stored?: unknown;
  env?: unknown;
  config_key: string | null;
  restart_required: boolean;
  pending_restart: boolean;
  secret: boolean;
  /** A credential field that keeps what was typed (a value, or a reference to a secret) and
   * shows it again in a masked input. */
  credential?: boolean;
  /** Secrets only: whether a value is stored. A secret never carries a value. */
  set?: boolean;
  editable: boolean;
  guard: null | "confirm";
  /** An i18n key naming why the setting is not editable. */
  readonly_reason?: string;
  /** The Helm chart value that sets it, where the chart renders the engine's config. */
  chart_value?: string;
  /** A map with a fixed set of entries: rendered as one row per key. */
  map_keys?: string[];
  /** A list whose entries are rows of these columns, space-separated: shown as a table. */
  columns?: string[];
  /** A map's per-entry source. */
  sources?: Record<string, "stored" | "env" | "config" | "default">;
  updated_by: string | null;
  updated_at: string | null;
  /** Set when the current value is unusable (`value` is then null): where it came from and why. */
  error?: { field: string; source: string; reason: string };
}

export interface SettingsCatalog {
  snapshot_ttl_seconds: number;
  pending_restart: string[];
  cards: { id: string; settings: CatalogSetting[] }[];
}

/** platform_admin only: a 403 carries `status` so the page can show that state, not an empty one. */
/** REQ-2291: a standing warning the deployment carries on `GET /health` — while exactly one
 *  platform administrator exists, `single_platform_admin`; REQ-2410: while the audit store takes no
 *  record, `audit_store_down`, `audit_records_missing` or `audit_kept_records`. */
export interface DeploymentWarning {
  code: string;
  message: string;
}

/** The deployment's standing warnings, as `GET /health` reports them. `null` when the report
 *  could not read them (its control plane busy or unreachable): unknown, not "none". */
export async function fetchDeploymentWarnings(): Promise<DeploymentWarning[] | null> {
  const resp = await fetch(`${API_BASE_RAW}/health`);
  if (!resp.ok) throw httpError("Health fetch", resp.status);
  const report: { warnings: DeploymentWarning[] | null } = await resp.json();
  return report.warnings;
}

export async function fetchSettingsCatalog(): Promise<SettingsCatalog> {
  const resp = await fetch(`${API_BASE_RAW}/admin/settings/catalog`);
  if (!resp.ok) {
    throw Object.assign(new Error(requestFailed("Settings catalog fetch", resp.status)), {
      status: resp.status,
    });
  }
  return resp.json();
}

/** `null` clears a stored value. A 400 names the field and a `reason` in its error `params`. */
export async function updateSettingsCatalog(
  values: Record<string, unknown>,
  confirm: string[],
): Promise<{ updated: string[]; pending_restart: string[] }> {
  const resp = await fetch(`${API_BASE_RAW}/admin/settings/catalog`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ values, confirm }),
  });
  if (!resp.ok) {
    const body = await resp.json().catch(() => null);
    throw Object.assign(
      new Error(serverMessage(body, requestFailed("Settings catalog update", resp.status))),
      { status: resp.status, code: body?.code, params: body?.params },
    );
  }
  return resp.json();
}

/** REQ-464: one candidate a natural-language table search ranked, with the confidence and the
 *  reasoning the ranker gave (empty when no model ranked it). */
export interface TableSearchCandidate {
  schema_name: string;
  table_name: string;
  comment: string | null;
  confidence: number;
  reasoning: string;
  cache_warm: boolean;
}

/** REQ-464: what a table search answers with, and what it searched. Table names are complete
 *  from the first answer. Column names are loaded the first time a schema is searched:
 *  "loading" means a table that matches only by a column may be missing — ask again;
 *  "unavailable" means they could not be loaded. */
export interface TableSearchAnswer {
  table_names: "complete";
  column_names: "complete" | "loading" | "unavailable";
  candidates: TableSearchCandidate[];
}

/** REQ-464: search a source's schema for the tables a description fits. The steward chooses;
 *  nothing is registered by a search. REQ-2253: within the navbar filter's selection
 *  (useViewDomains; null for none). */
export async function searchSourceTables(
  sourceId: string,
  query: string,
  schemaName: string,
  selected: ReadonlySet<string> | null,
): Promise<TableSearchAnswer> {
  const params = withSelectedDomains(
    new URLSearchParams({ q: query, schema_name: schemaName }),
    selected,
  );
  const res = await fetch(
    `${API_BASE}/admin/sources/${encodeURIComponent(sourceId)}/tables/search?${params}`,
  );
  if (!res.ok) {
    const body = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(body, requestFailed("table search", res.status)));
  }
  return res.json();
}

/** REQ-1992: whether the org's file folder is encrypted, and the vault reference naming its key. */
export interface OrgFilesState {
  org_id: string;
  encrypted: boolean;
  key_reference: string | null;
}

export async function fetchOrgFiles(): Promise<OrgFilesState> {
  const resp = await fetch(`${API_BASE_RAW}/admin/org-files`);
  if (!resp.ok) throw httpError("Org files fetch", resp.status);
  return resp.json();
}

export async function setOrgFiles(body: {
  encrypted: boolean;
  key_reference: string | null;
}): Promise<OrgFilesState> {
  const resp = await fetch(`${API_BASE_RAW}/admin/org-files`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw httpError("Org files save", resp.status);
  return resp.json();
}

/** A new 256-bit key, answered once: the server keeps no copy. */
export async function generateOrgFilesKey(): Promise<string> {
  const resp = await fetch(`${API_BASE_RAW}/admin/org-files/generate-key`, { method: "POST" });
  if (!resp.ok) throw httpError("Key generation", resp.status);
  return ((await resp.json()) as { key: string }).key;
}

/** The server's verdict on a regex entry's pattern or replacement: a construct outside the
 *  universal regex dialect, where it starts. ``ok`` true is a warning, not a refusal. */
export interface MaskPatternVerdict {
  entry: number;
  field: "pattern" | "replace";
  ok: boolean;
  construct: string;
  position: number;
  message: string;
}

export interface MasksReport {
  unreachable: { entry: number; covered_by: number | null }[];
  /** What a save of this list is refused with; null when every entry is reached. */
  refusal: { code: string; message: string; params: { entries: string } } | null;
  applies: number | null;
  /** Each construct of a regex entry outside the universal dialect; empty when all pass. */
  patterns: MaskPatternVerdict[];
}

/** A regex mask the server offers, in the universal dialect, with an example of what it does.
 *  One with ``params`` has a ``pattern_template`` the editor fills with a number for each. */
export interface MaskPreset {
  id: string;
  label: string;
  pattern?: string;
  pattern_template?: string;
  params?: string[];
  replace: string;
  example: { input: string; output: string };
}

/** The regex masks offered beside a regex entry's Pattern and Replacement. */
export async function maskPresets(): Promise<MaskPreset[]> {
  const res = await fetch(`${API_BASE}/admin/masks/presets`);
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("mask presets", res.status)));
  }
  return res.json();
}

/** The server's check of a mask list as edited: unreachable entries, readers left unmasked, and
 *  with ``roles`` the entry a reader acting as them reads the column through. */
export async function checkMasks(masks: MaskEntry[], roles?: string[]): Promise<MasksReport> {
  const res = await fetch(`${API_BASE}/admin/masks/check`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ masks, roles: roles ?? null }),
  });
  if (!res.ok) {
    const data = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(serverMessage(data, requestFailed("check masks", res.status)));
  }
  return res.json();
}

// --- Admin Dashboard Use cards (REQ-2428 (4)) ---

/** The dashboard's period switch: every card that reports change or use reads this period. */
export const DASHBOARD_PERIODS = ["24h", "7d", "30d"] as const;
export type DashboardPeriod = (typeof DASHBOARD_PERIODS)[number];

/** How the org was used over the period and the period before it (provisa/audit/usage_summary.py).
 *  A rate or percentile is null over a period with no queries: none, never 0. */
export interface DashboardUsage {
  period: DashboardPeriod;
  window_start: string;
  window_end: string;
  queries: { count: number; prior_count: number; per_hour: { hour: string; count: number }[] };
  cache: {
    hit_rate: number | null;
    prior_hit_rate: number | null;
    most_missed: { query_hash: string; misses: number; audit_id: number } | null;
  };
  latency: {
    p95_ms: number | null;
    prior_p95_ms: number | null;
    slowest_source: { source: string; p95_ms: number } | null;
  };
}

/** The usage, or "audit_log_off" while the query audit log records no statements (REQ-596): the
 *  measures then have no data, which an empty answer would hide. */
export async function fetchDashboardUsage(
  period: DashboardPeriod,
): Promise<DashboardUsage | "audit_log_off"> {
  const resp = await fetch(
    `${API_BASE_RAW}/admin/dashboard/usage?period=${encodeURIComponent(period)}`,
  );
  if (resp.status === 409) {
    const body: { code?: string } = await resp.json();
    if (body.code === "query.audit_log_off") return "audit_log_off";
  }
  if (!resp.ok) throw httpError("Dashboard usage fetch", resp.status);
  return resp.json();
}
