// Copyright (c) 2026 Kenneth Stott
// Canary: d193460f-9c5e-4775-99e0-f8d6840808bb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/* eslint-disable react-refresh/only-export-components -- context Provider + hook colocated by design */
import {
  createContext,
  useContext,
  useState,
  useEffect,
  useMemo,
  useCallback,
  useRef,
} from "react";
import type { ReactNode } from "react";
import type {
  Capability,
  Role,
  RoleAssignment,
  AuthState,
  OrgMembership,
  DerivedRole,
} from "../types/auth";
import { AuthMeError, fetchMe } from "../api/admin";
import { useRoles, useDomains } from "../hooks/useAdminQueries";
import { unionDemonstrated } from "../lib/capabilities";
import { normalizeRole, type RawRole } from "../lib/roles";
import { clearOrgSelectionRequired, requireOrgSelection } from "../lib/orgSelection";
import { getStored, removeStored, setStored } from "../lib/browserStorage";
import { setActingRoles } from "../lib/actingRole";
import { ENV_STORAGE_KEY } from "../lib/authFetch";

// REQ-1297: dev/no-auth mirrors what the server grants an unsecured caller, and that is now
// org_admin — the DATA-plane administrator — not platform_admin. The no-auth configs' single
// default assignment is org_admin (config/provisa.yaml, config/provisa-install.yaml), and the
// middleware honours X-Provisa-Role only for roles the caller is actually assigned, so claiming
// platform_admin here would 403 every request. platform_admin carries only the control-plane bypass:
// it grants no capability the data surfaces gate on and names no column grant.
//
// REQ-1352: this list is org_admin's schema.sql seed, verbatim. It is a second copy of a definition
// that belongs to the seed alone, so it drifts silently — it had gained `read_restricted`, which
// the seed does not grant, and never gained the REQ-1349 pair
// `org_settings`/`observability`, so a dev-mode org administrator saw no Admin navigation group at
// all. `authContextDefaultAdminRole.test.ts` pins it to the seed so the next divergence fails a test
// instead of removing a tab.
export const DEFAULT_ADMIN_ROLE: Role = {
  id: "org_admin",
  // The standard role's own (provisa/core/standard_roles.yaml).
  description:
    "Administers the organization: its sources, model, governance, members and settings.",
  capabilities: [
    "environment_management",
    "environment_data",
    "materialize_view", // REQ-2516: org_admin's alone among the standard roles
    "org_glossary_rw",
    "data_product_rw",
    // REQ-2219: the owner capabilities, with no list; data_product_owner comes from its parent
    // data_product_owner (amended 2026-11-23).
    "relationship_owner",
    "metric_owner", // REQ-2342
    "domain_steward",
    "term_owner",
    "judgment_basis_owner",
  ] as Capability[],
  parents: [
    "developer",
    "data_writer", // REQ-2155: write and full_results
    "data_product_owner",
    "data_steward",
    "dq_steward",
    "source_admin",
    "member_admin", // REQ-2155: user_management and assign_entitlements
    "org_operator",
  ],
  // REQ-2155: its own capabilities and every ancestor's.
  effectiveCapabilities: [
    "source_registration",
    "table_registration",
    "create_relationship",
    "create_view",
    "materialize_view",
    "approve_view",
    "approve_relationship",
    "access_config",
    "user_management",
    "assign_entitlements", // REQ-2219
    "masking_config",
    "column_grant",
    "view_governance",
    "query_development",
    "chat",
    "full_results",
    "write",
    "usage",
    "org_settings",
    "observability",
    "environment_management",
    "environment_switch",
    "environment_owned_management", // REQ-2155: inherited from developer
    "environment_data", // REQ-1942
    "sensitive_data", // REQ-1943
    "catalog_read", // REQ-1132
    "glossary_read", // REQ-1590
    "glossary_rw", // REQ-1590
    "org_glossary_rw", // REQ-1592
    "data_product_read", // REQ-1634
    "data_product_rw", // REQ-1634
    "agent_rw", // REQ-2465: inherited from data_steward
    "dq_read", // REQ-2155
    "dq_rw", // REQ-2155
    "lineage_report", // REQ-2229
    "command_execution", // REQ-870
    "data_product_owner", // REQ-2219
    "relationship_owner", // REQ-2219
    "metric_owner", // REQ-2342
    "domain_steward", // REQ-2219
    "term_owner", // REQ-2219
    "judgment_basis_owner", // REQ-2219
  ] as Capability[],
  // REQ-1602: org_admin holds every right it is offered, so it is shown nothing it cannot use.
  demonstrated: [],
  domain_access: ["*"],
};

// REQ-1337: a CONTROL-PLANE role is identified by the right it carries, never by its name or by
// enumerating what it lacks. `cross_org` — acting in an org one is not a member of — is exactly the
// control-plane authority, and REQ-1327 keeps a role holding it off the data plane entirely. This
// mirrors is_control_plane_role() in provisa/security/rights.py.
function isControlPlaneOnly(role: Role): boolean {
  return role.effectiveCapabilities.includes("cross_org" as Capability);
}

// The acting role sent in X-Provisa-Role while "All roles" is selected is the first of this list, so
// the order decides which per-role schema the data surfaces get. It came straight from the `roles`
// query, i.e. Postgres heap order, which put platform_admin ahead of org_admin for the bootstrap
// super-admin — the GraphQL tab then built its schema for a role with zero data capabilities and the
// demo tables whose columns are granted to analyst/org_admin vanished ("Cannot query field
// 'ps__inquiriesGroupBy'"). Control-plane-only roles sort last; the rest sort by id so the choice is
// stable rather than storage-dependent.
function orderByDataPlaneFirst(roles: Role[]): Role[] {
  return [...roles].sort((a, b) => {
    const ca = Number(isControlPlaneOnly(a));
    const cb = Number(isControlPlaneOnly(b));
    return ca !== cb ? ca - cb : a.id.localeCompare(b.id);
  });
}

function unionCapabilities(roles: Role[]): Capability[] {
  const set = new Set<Capability>();
  for (const r of roles) {
    for (const c of r.effectiveCapabilities) set.add(c);
  }
  return [...set];
}

interface AuthContextValue extends AuthState {
  selectRole: (role: Role | "all") => void;
  // REQ-2057: the derived roles the user holds, those selected to act as beside the roles, and the
  // switch for one. They never join a request unselected.
  derivedRoles: DerivedRole[];
  selectedDerivedRoles: string[];
  toggleDerivedRole: (id: string) => void;
  // The X-Provisa-Role value every request sends: the selected roles, then the selected
  // derived roles. Null with no role selected (a derived role alone reaches no data).
  actingRoles: string | null;
  availableRoles: Role[];
  availableDomains: string[];
  selectDomain: (domain: string | null) => void;
  // REQ-1935: act in `orgId`. What the caller holds is an org's, so this reads the identity, roles
  // and domains of that org, with `loading` raised meanwhile; it resolves once they are in hand. The
  // org need not be among the memberships read so far: one just created or joined (REQ-1266) is
  // reported by this read.
  selectOrg: (orgId: string) => Promise<void>;
  // Re-run the identity bootstrap (fetchMe + roles/domains), with `loading` raised.
  refresh: () => Promise<void>;
  // REQ-1528: re-read the identity for the environment now selected, without the loading gate --
  // roles and the owner's rights are per environment, so a switch changes what the caller holds.
  rebind: () => Promise<void>;
  // REQ-1286: HTTP status of the last /auth/me failure (0 = the request never reached the server),
  // null when the identity resolved. The onboarding gate routes on this: 401/403 means the session
  // is not valid, anything else means the deployment is broken — two different screens.
  identityErrorStatus: number | null;
  devMode: boolean;
  // REQ-1469: whether this deployment mounts /billing at all. Reported by /auth/me from the
  // commercial plugin seam; a self-hosted deployment has no billing surface to offer.
  billing: boolean;
  // Runtime auth-enforcement flag from /setup/status (REQ-1267). Drives the login gate
  // and logout affordance instead of a build-time constant.
  authEnabled: boolean;
  // Tenancy mode from /setup/status: false hides org-lifecycle affordances (e.g. Delete
  // Organization) that make no sense on a single-tenant deploy.
  multitenancy: boolean;
  // REQ-2008: the control plane's id from /auth/me; null until it answers (or when it failed).
  controlPlaneId: string | null;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({
  children,
  authEnabled,
  authSettled,
  authVersion = 0,
  multitenancy = false,
}: {
  children: ReactNode;
  authEnabled: boolean;
  // True once /setup/status has answered, i.e. once `authEnabled` carries the deployment's real
  // value rather than the `false` it is initialised to. The bootstrap waits for it: run before the
  // flag settles, the whole identity fetch is thrown away and repeated the moment it flips, so
  // every page load paid for two serialised rounds of /auth/me + roles + domains and the capability
  // gates stayed on "Checking your credentials…" until the SECOND round landed.
  authSettled: boolean;
  // REQ-1291: bumped by App every time a token is stored or dropped. The provider outlives the
  // login page, so without this the identity fetched at mount (none) was never revisited: a
  // just-signed-in user stayed userId=null and OnboardGate read the fresh token as a rejected
  // credential, cleared it, and put them back on sign-in — an unbreakable loop.
  authVersion?: number;
  multitenancy?: boolean;
}) {
  const [availableRoles, setAvailableRoles] = useState<Role[]>([]);
  const [assignments, setAssignments] = useState<RoleAssignment[]>([]);
  const [selectedRole, setSelectedRole] = useState<Role | "all">("all");
  const [selectedDomain, setSelectedDomain] = useState<string | null>(null);
  const [allDomainsList, setAllDomainsList] = useState<string[]>([]);
  const [devMode, setDevMode] = useState(false);
  const [billing, setBilling] = useState(false);
  const [controlPlaneId, setControlPlaneId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selectedOrg, setSelectedOrg] = useState<string | null>(() =>
    getStored("provisa_org", { global: true }),
  );
  const [wasSelectedOrgValid, setWasSelectedOrgValid] = useState(true);
  const [orgMemberships, setOrgMemberships] = useState<OrgMembership[]>([]);
  // REQ-1528: what owning the environment being read confers, as the server reports it.
  const [envCapabilities, setEnvCapabilities] = useState<Capability[]>([]);
  const [derivedRoles, setDerivedRoles] = useState<DerivedRole[]>([]);
  const [pickedDerived, setPickedDerived] = useState<string[]>([]);
  const [userId, setUserId] = useState<string | null>(null);
  const [identityErrorStatus, setIdentityErrorStatus] = useState<number | null>(null);
  const [email, setEmail] = useState<string | null>(null);
  const [displayName, setDisplayName] = useState<string | null>(null);
  const [givenName, setGivenName] = useState<string | null>(null);
  const [familyName, setFamilyName] = useState<string | null>(null);
  const [picture, setPicture] = useState<string | null>(null);
  // REQ-1935: both are an org's queries, so neither is sent as this mounts, before /auth/me has
  // settled which org is acting; the bootstrap below sends them.
  const { refetch: refetchRoles } = useRoles({ skip: true });
  const { refetch: refetchDomains } = useDomains({ skip: true });

  // REQ-1291: raise `loading` in the SAME render that authVersion changes, not in the effect that
  // re-runs the bootstrap. OnboardGate is a descendant, and React runs child effects before parent
  // effects — so an effect here is too late: the gate would already have seen the freshly stored
  // token alongside the pre-login (null) identity, read it as a rejected credential, and deleted
  // it. An in-flight identity fetch is `loading`, never a resolved absence of identity.
  const [bootstrappedVersion, setBootstrappedVersion] = useState(authVersion);
  if (bootstrappedVersion !== authVersion) {
    setBootstrappedVersion(authVersion);
    setLoading(true);
  }

  // The bootstrap last started. An older one still in flight read another org or environment, so it
  // applies nothing and leaves `loading` to the newer.
  const latestBootstrap = useRef(0);

  const bootstrap = useCallback(async () => {
    const started = ++latestBootstrap.current;
    const superseded = () => started !== latestBootstrap.current;
    try {
      let allRoles: Role[] = [];
      let isDev: boolean;
      let userAssignments: RoleAssignment[] = [];
      // REQ-1935: whether an org is acting. Only an auth-enforced multi-tenant deployment can have
      // none; everywhere else the deployment's one org is.
      let orgActing = !(authEnabled && multitenancy);

      try {
        const me = await fetchMe();
        if (superseded()) return;
        isDev = me.dev_mode;
        setBilling(me.billing);
        setControlPlaneId(me.control_plane_id);
        userAssignments = me.assignments;
        setEnvCapabilities(me.env_capabilities as Capability[]);
        setDerivedRoles(me.derived_roles);
        setOrgMemberships(me.org_memberships);
        setUserId(me.user_id);
        setIdentityErrorStatus(null);
        setEmail(me.email ?? null);
        setDisplayName(me.display_name ?? null);
        setGivenName(me.given_name ?? null);
        setFamilyName(me.family_name ?? null);
        setPicture(me.picture);
        // REQ-1326: the server is the authority on which orgs this identity may act in. A stored
        // `provisa_org` is only honoured while it names an org `/auth/me` still reports membership
        // of; otherwise it is stale (org deleted, or left behind by a previous sign-in) and rides
        // on every request as X-Org-Provisa, scoping the whole app to an org that is not theirs.
        const storedOrg = getStored("provisa_org", { global: true });
        const isMember = me.org_memberships.some((m) => m.org_id === storedOrg);
        if (storedOrg && !isMember) {
          removeStored("provisa_org", { global: true });
        }
        if (!storedOrg || !isMember) {
          const settled =
            me.active_org_id ??
            (me.org_memberships.length === 1 ? me.org_memberships[0].org_id : null);
          setSelectedOrg(settled);
          // REQ-1235: the server refuses a request that names no org and never picks one from a
          // lone membership, so the org settled on here must reach the requests that follow. They
          // take it from `provisa_org` (lib/authFetch.ts, apolloClient.ts), not from this state,
          // and the roles query below is the first of them. Only a membership /auth/me just
          // reported is stored, for the REQ-1326 reason above.
          if (settled && me.org_memberships.some((m) => m.org_id === settled)) {
            setStored("provisa_org", settled, { global: true });
          }
          if (settled) orgActing = true;
        } else {
          orgActing = true;
        }
        // REQ-1935: a member of several orgs with none selected is asked which. One who belongs to
        // none has nothing to select: OnboardGate gives them the onboarding page (REQ-1266).
        if (!orgActing && me.org_memberships.length > 0) requireOrgSelection();
      } catch (e) {
        if (superseded()) return;
        // /auth/me failed. On an unsecured deploy that means dev mode (full admin). When auth
        // IS enforced, a failure here is an unauthenticated caller — never grant dev admin;
        // RequireAuth redirects to /login before any admin content renders (REQ-1267).
        isDev = !authEnabled;
        // REQ-1286: keep WHY it failed. A 5xx is the deployment failing, not an access decision,
        // and must not be reported to the user as "this account has no access".
        setIdentityErrorStatus(e instanceof AuthMeError ? e.status : 0);
        // Clear any prior identity so a session that dies mid-app (token expired / account
        // removed) resolves to userId=null — the signal OnboardGate uses to treat the stored
        // token as a dead session rather than a live, member-less onboarding state.
        setUserId(null);
        setBilling(false);
        setControlPlaneId(null);
        setOrgMemberships([]);
        setEmail(null);
        setDisplayName(null);
        setGivenName(null);
        setFamilyName(null);
        setPicture(null);
      }

      let rolesError: string | null = null;
      try {
        // REQ-1935: the roles are an org's, so with none acting there are none to read.
        const data = orgActing ? (await refetchRoles()).data : undefined;
        // refetch returns RAW query data; the GraphQL field is camelCase `domainAccess`,
        // but the rest of the app reads snake_case `domain_access` (e.g. DomainFilterContext).
        // Apply the same mapping useRoles()'s return value does.
        const roles = (data?.roles ?? []).map((r) => ({
          ...r,
          ...normalizeRole(r as unknown as RawRole),
        }));
        if (roles.length > 0) {
          if (isDev) {
            allRoles = orderByDataPlaneFirst(roles);
          } else {
            const assignedRoleIds = new Set(userAssignments.map((a) => a.role_id));
            allRoles = orderByDataPlaneFirst(roles.filter((r) => assignedRoleIds.has(r.id)));
          }
        }
      } catch (e) {
        rolesError = e instanceof Error ? e.message : String(e);
      }
      if (superseded()) return;

      // REQ-1295: the full-capability `admin` role is real ONLY where auth is not enforced — there
      // the server grants every capability to every caller and the client mirrors that. Under
      // enforced auth it is a fiction: the server honors X-Provisa-Role only for roles the user is
      // assigned (provisa/auth/middleware.py), so handing an org_admin a client-side `admin` makes
      // every subsequent request 403 "Role 'admin' is not assigned to this user" — which is exactly
      // what a self-service org creator saw. An empty role list is reported, never papered over.
      if (allRoles.length === 0) {
        if (isDev) {
          allRoles = [DEFAULT_ADMIN_ROLE];
          userAssignments = [{ role_id: "org_admin", domain_id: "*" }];
        } else if (rolesError) {
          setError(`Could not load roles: ${rolesError}`);
        } else if (orgActing && userAssignments.length > 0) {
          setError("Your assigned roles are not defined in this org.");
        }
      }
      if (allRoles.length > 0) setError(null);

      const hasWildcard = userAssignments.some((a) => a.domain_id === "*");
      if (orgActing && hasWildcard) {
        try {
          const { data } = await refetchDomains();
          if (superseded()) return;
          setAllDomainsList((data?.domains ?? []).map((d) => d.id));
        } catch {
          if (superseded()) return;
          setAllDomainsList([]);
        }
      }

      setDevMode(isDev);
      setAvailableRoles(allRoles);
      setAssignments(userAssignments);

      // REQ-273/REQ-1295: reconcile the acting role against the roles just resolved, in BOTH
      // directions. A role the caller no longer holds — after an org switch, which keeps
      // `provisa_role` and the selectedRole state from the org being left, or after an assignment
      // is revoked — must not stay acting: it is stamped into the `role=` parameter of
      // /data/rest/docs, whose Swagger page repeats it as X-Provisa-Role, and the server refuses a
      // role the user is not assigned with 403 "Role 'x' is not assigned to this user". The rest of
      // the app never sends that header, so the stale role surfaces only there — the OpenAPI page
      // failing to load its spec while every other surface works.
      const savedRoleId = getStored("provisa_role", { global: true });
      const saved = savedRoleId ? allRoles.find((r) => r.id === savedRoleId) : undefined;
      if (saved) {
        setSelectedRole(saved);
      } else {
        if (savedRoleId) removeStored("provisa_role", { global: true });
        setSelectedRole((current) =>
          current === "all" || allRoles.some((r) => r.id === current.id) ? current : "all",
        );
      }
    } finally {
      // Also when the read throws, as it does when the browser refuses to keep the session's
      // identity (SessionStorageError): the gate lifts and the caller hears the failure.
      if (!superseded()) setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- setters are stable; gate on authEnabled
  }, [authEnabled, authVersion, multitenancy]);

  const refresh = useCallback(async () => {
    setLoading(true);
    await bootstrap();
  }, [bootstrap]);

  useEffect(() => {
    // Bootstrap once the runtime auth-enforcement flag has resolved, so the dev-mode fallback keys
    // off the settled value; and again on every authVersion bump (REQ-1291). An unsettled flag is
    // not a value to bootstrap against — see `authSettled`.
    if (!authSettled) return;
    async function run() {
      await bootstrap();
    }
    void run();
  }, [bootstrap, authSettled]);

  const availableDomains = useMemo(() => {
    const roleFilter = selectedRole === "all" ? null : (selectedRole as Role).id;
    const relevant = roleFilter ? assignments.filter((a) => a.role_id === roleFilter) : assignments;
    const domainIds = relevant.map((a) => a.domain_id);
    if (domainIds.includes("*")) return allDomainsList;
    return [...new Set(domainIds)];
  }, [selectedRole, assignments, allDomainsList]);

  const activeRoles = useMemo(
    () => (selectedRole === "all" ? availableRoles : [selectedRole as Role]),
    [selectedRole, availableRoles],
  );
  // REQ-1528: what owning the environment confers is added only while acting as every role held,
  // counted as the server counts them (AuthIdentity.acts_as_all): the data-plane roles.
  const actsAsAll = useMemo(
    () =>
      availableRoles.every(
        (held) => isControlPlaneOnly(held) || activeRoles.some((r) => r.id === held.id),
      ),
    [availableRoles, activeRoles],
  );
  const capabilities = useMemo(
    () => [...new Set([...unionCapabilities(activeRoles), ...(actsAsAll ? envCapabilities : [])])],
    [activeRoles, actsAsAll, envCapabilities],
  );
  // A selection survives only while the derived role is still held (an identity re-read can drop it).
  const selectedDerivedRoles = useMemo(
    () => pickedDerived.filter((id) => derivedRoles.some((p) => p.id === id)),
    [pickedDerived, derivedRoles],
  );
  const actingRoles = useMemo(
    () =>
      activeRoles.length > 0
        ? [...activeRoles.map((r) => r.id), ...selectedDerivedRoles].join(",")
        : null,
    [activeRoles, selectedDerivedRoles],
  );
  // Every request acts as the selected roles: the server reads rights from them, as these gates do.
  useEffect(() => setActingRoles(actingRoles), [actingRoles]);
  const demonstrated = useMemo(
    () => unionDemonstrated(activeRoles, capabilities),
    [activeRoles, capabilities],
  );
  const domainAccess = availableDomains;
  const role = activeRoles.length > 0 ? activeRoles[0] : null;
  const selectedRoles = activeRoles;

  function selectRole(r: Role | "all") {
    setSelectedRole(r);
    setSelectedDomain(null);
    if (r === "all") removeStored("provisa_role", { global: true });
    else setStored("provisa_role", (r as Role).id, { global: true });
  }

  function toggleDerivedRole(id: string) {
    setPickedDerived((prev) => (prev.includes(id) ? prev.filter((p) => p !== id) : [...prev, id]));
  }

  function selectDomain(domain: string | null) {
    setSelectedDomain(domain);
  }

  async function selectOrg(orgId: string): Promise<void> {
    setSelectedOrg(orgId);
    // REQ-1297/REQ-2008: the domain filter is saved per org, so the org being entered reads its own
    // and the one being left keeps its own for when it is entered again.
    setStored("provisa_org", orgId, { global: true });
    // REQ-1487: an environment is one org's. Its name carried into another is refused there (unknown,
    // or not this caller's to read), the identity read below included; naming none is its prod.
    removeStored(ENV_STORAGE_KEY, { global: true });
    clearOrgSelectionRequired();
    // REQ-273: what is held in the org being left is not held in this one, and the server refuses a
    // request naming a role its caller does not hold there -- the identity read below included, so
    // the acting roles are dropped now, not by the effect that follows a render. The bootstrap
    // takes `provisa_role` up again when this org gives the caller that role too.
    setActingRoles(null);
    setAvailableRoles([]);
    setAssignments([]);
    setSelectedRole("all");
    setSelectedDomain(null);
    setAllDomainsList([]);
    setEnvCapabilities([]);
    setDerivedRoles([]);
    setPickedDerived([]);
    await refresh();
  }

  // For control-plane roles on first login, default to "default" org (control plane)
  // Otherwise use the single membership or previously selected org
  const isControlPlane = capabilities?.some((cap) => cap === "cross_org");
  // A stored org id names a membership from a PRIOR identity on this browser (shared machine, a
  // reused tab, a stale invite-redemption localStorage). Trusting it unvalidated routed a
  // freshly-invited visitor into whatever org an earlier session left behind rather than the org
  // they were just granted -- so it is only honored once it is confirmed among this identity's
  // current memberships, same as the stored-env repair in EnvSwitcher.
  const selectedOrgValid =
    selectedOrg !== null && orgMemberships.some((m) => m.org_id === selectedOrg);
  const activeOrgId =
    (selectedOrgValid ? selectedOrg : null) ??
    (isControlPlane && orgMemberships.some((m) => m.org_id === "default") ? "default" : null) ??
    (orgMemberships.length === 1 ? orgMemberships[0].org_id : null);

  // React-endorsed "adjust state while rendering" pattern (not an effect): a ref-free
  // render-time comparison against the previous validity so the reset happens exactly once
  // per invalid transition, without the cascading-render risk of setState-in-effect.
  if (!loading && selectedOrg !== null && !selectedOrgValid && wasSelectedOrgValid) {
    setWasSelectedOrgValid(false);
    removeStored("provisa_org", { global: true });
    setSelectedOrg(null);
  } else if (selectedOrgValid && !wasSelectedOrgValid) {
    setWasSelectedOrgValid(true);
  }

  return (
    <AuthContext.Provider
      value={{
        role,
        selectedRoles,
        capabilities,
        domainAccess,
        demonstrated,
        selectedRole,
        selectedDomain,
        selectRole,
        derivedRoles,
        selectedDerivedRoles,
        toggleDerivedRole,
        actingRoles,
        selectDomain,
        availableRoles,
        availableDomains,
        assignments,
        devMode,
        billing,
        loading,
        error,
        activeOrgId,
        orgMemberships,
        selectOrg,
        refresh,
        rebind: bootstrap,
        identityErrorStatus,
        userId,
        email,
        displayName,
        givenName,
        familyName,
        picture,
        authEnabled,
        multitenancy,
        controlPlaneId,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be inside AuthProvider");
  return ctx;
}
