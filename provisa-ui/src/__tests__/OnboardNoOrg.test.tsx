// Copyright (c) 2026 Kenneth Stott
// Canary: d8349328-c6e4-469c-a28f-0ded6cd085e3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1266 / REQ-1935: the real App against a multi-tenant server that refuses, as ours does, every
// org-scoped request naming no org. A signed-in user who belongs to no org has the onboarding page
// as their answer: nothing org-scoped is asked for them, and the select-an-org prompt never covers
// the create form. A member of several orgs with none selected is still asked which, and the org
// they pick -- there, or later in the navbar -- gives them its own roles without a reload.
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { I18nextProvider } from "react-i18next";
import App from "../App";
import i18n from "../i18n";
import { theme } from "../theme/theme";
import { installAuthFetch, ORG_HEADER } from "../lib/authFetch";
import {
  clearOrgSelectionRequired,
  ORG_SELECTION_REQUIRED,
  orgSelectionRequired,
} from "../lib/orgSelection";
import { ROLE_HEADER, setActingRoles } from "../lib/actingRole";
import { TOUR_DECLINED_KEY } from "../tour/tourKeys";
import type { OrgMembership } from "../types/auth";

vi.mock("../lib/firebase", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../lib/firebase")>()),
  currentFirebaseToken: async () => null,
}));

const nativeFetch = window.fetch;

interface Sent {
  method: string;
  path: string;
  org: string | null;
  /** The roles it asked to act as (X-Provisa-Role). */
  roles: string | null;
  body: string | null;
}

/** The one role the caller holds in an org, over every domain of it. */
interface Held {
  id: string;
  capability: string;
  domain: string;
}

/** The server's routes that serve a request naming no org (_PLATFORM_PLANE_PATHS, middleware.py),
 * and those open to every caller. */
const SERVES_NO_ORG = ["/auth/", "/setup", "/admin/orgs", "/billing", "/sandboxes/"];

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

/** What an org's admin GraphQL answers the identity bootstrap's two queries. */
function bootstrapData(held: Held, query: string): Response {
  if (query.includes("query RolesQuery"))
    return json(200, {
      data: {
        roles: [
          {
            __typename: "RoleType",
            id: held.id,
            description: held.id,
            capabilities: [held.capability],
            effectiveCapabilities: [held.capability],
            demonstrated: [],
            domainAccess: ["*"],
            parents: [],
            standard: false,
          },
        ],
      },
    });
  if (query.includes("query DomainsQuery"))
    return json(200, { data: { domains: [{ __typename: "DomainType", id: held.domain }] } });
  return json(404, { detail: "no stand-in for this query" });
}

/** A multi-tenant deployment whose signed-in caller holds `memberships`, and in each org of
 * `heldIn` that role; what it was sent. */
function serve(memberships: OrgMembership[], heldIn: Record<string, Held> = {}): Sent[] {
  const sent: Sent[] = [];
  const answers: Record<string, unknown> = {
    "/setup/status": {
      needs_setup: false,
      demo_mode: false,
      auth_enabled: true,
      multitenancy: true,
      example_queries: [],
      named_demo: null,
      demo_tour: [],
    },
    "/auth/me": {
      user_id: "carol",
      email: "carol@example.com",
      display_name: "Carol",
      given_name: null,
      family_name: null,
      dev_mode: false,
      billing: false,
      active_org_id: null,
      control_plane_id: "cp-1",
      assignments: [],
      org_memberships: memberships,
      env_capabilities: [],
      derived_roles: [],
    },
    "/auth/bootstrap-status": { unclaimed: false },
    "/auth/my-invites": { invites: [] },
    "/auth/auto-join-offers": { offers: [] },
    "/admin/orgs": { id: "carolco", name: "Carol Co", provisioning_state: "provisioning" },
    "/admin/orgs/carolco/status": {
      id: "carolco",
      name: "Carol Co",
      provisioning_state: "provisioning",
    },
  };
  window.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = input instanceof Request ? input.url : String(input);
    const path = new URL(url, window.location.origin).pathname;
    const headers = new Headers(init?.headers);
    const org = headers.get(ORG_HEADER);
    const roles = headers.get(ROLE_HEADER);
    const held = org === null ? undefined : heldIn[org];
    sent.push({
      method: init?.method ?? "GET",
      path,
      org,
      roles,
      body: typeof init?.body === "string" ? init.body : null,
    });
    if (org === null && !SERVES_NO_ORG.some((p) => path.startsWith(p)))
      return json(401, { detail: "Org selection required", code: ORG_SELECTION_REQUIRED });
    // REQ-273: a role the caller does not hold in the org named is refused, never ignored.
    if (held && roles !== null && roles !== held.id)
      return json(403, { detail: `Role '${roles}' is not assigned to this user` });
    if (held && path === "/auth/me")
      return json(200, {
        ...(answers[path] as object),
        active_org_id: org,
        assignments: [{ role_id: held.id, domain_id: "*" }],
      });
    if (held && path === "/admin/graphql") return bootstrapData(held, String(init?.body));
    if (!(path in answers)) return json(404, { detail: `no stand-in for ${path}` });
    return json(200, answers[path]);
  }) as typeof fetch;
  installAuthFetch();
  return sent;
}

// App holds its own router, so the shared render helper's cannot wrap it.
function renderApp() {
  render(
    <MantineProvider theme={theme} defaultColorScheme="dark">
      <I18nextProvider i18n={i18n}>
        <App />
      </I18nextProvider>
    </MantineProvider>,
  );
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  clearOrgSelectionRequired();
  setActingRoles(null);
  localStorage.setItem("provisa_token", "t");
});

afterEach(() => {
  window.fetch = nativeFetch;
  clearOrgSelectionRequired();
});

describe("a signed-in user who belongs to no org", () => {
  it("creates one: no org-scoped query is sent and no prompt covers the form", async () => {
    const sent = serve([]);
    renderApp();

    const id = await screen.findByTestId("onboard-org-id", {}, { timeout: 20000 });
    // Whatever the app asks for beside the page, it has asked by now.
    await act(() => new Promise((resolve) => setTimeout(resolve, 300)));
    expect(sent.filter((r) => r.path === "/admin/graphql")).toEqual([]);
    expect(orgSelectionRequired()).toBe(false);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    fireEvent.change(id, { target: { value: "carolco" } });
    fireEvent.change(screen.getByTestId("onboard-org-name"), { target: { value: "Carol Co" } });
    fireEvent.click(screen.getByTestId("onboard-org-submit"));

    await waitFor(() =>
      expect(sent.filter((r) => r.method === "POST" && r.path === "/admin/orgs")).toHaveLength(1),
    );
    const create = sent.find((r) => r.method === "POST" && r.path === "/admin/orgs");
    expect(JSON.parse(create?.body ?? "null")).toMatchObject({ id: "carolco", name: "Carol Co" });
    expect(await screen.findByTestId("onboard-org-provisioning")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  }, 30000);
});

describe("a member of several orgs with none selected", () => {
  it("is asked which one", async () => {
    serve([
      { org_id: "acme", org_name: "Acme" },
      { org_id: "globex", org_name: "Globex" },
    ]);
    renderApp();

    fireEvent.click(
      await screen.findByTestId("org-selection-option-globex", {}, { timeout: 20000 }),
    );
    expect(localStorage.getItem("provisa_org")).toBe("globex");
    await waitFor(() => expect(orgSelectionRequired()).toBe(false));
  }, 30000);
});

describe("a member of several orgs, each giving them another role", () => {
  const ORGS = [
    { org_id: "acme", org_name: "Acme" },
    { org_id: "globex", org_name: "Globex" },
  ];
  const HELD = {
    acme: { id: "guard", capability: "access_config", domain: "vaults" },
    globex: { id: "reader", capability: "glossary_read", domain: "books" },
  };

  /** The requests of the identity bootstrap that named `org`, by what each asks for. */
  function identityReads(sent: Sent[], org: string): string[] {
    const reads = sent.filter((r) => r.org === org);
    return [
      ...reads.filter((r) => r.path === "/auth/me").map(() => "identity"),
      ...reads.filter((r) => r.body?.includes("query RolesQuery")).map(() => "roles"),
      ...reads.filter((r) => r.body?.includes("query DomainsQuery")).map(() => "domains"),
    ];
  }

  it("holds the picked org's role as the prompt closes, with no reload", async () => {
    const sent = serve(ORGS, HELD);
    renderApp();

    fireEvent.click(
      await screen.findByTestId("org-selection-option-globex", {}, { timeout: 20000 }),
    );

    expect(await screen.findByTestId("nav-group-context", {}, { timeout: 20000 })).toBeVisible();
    expect(screen.queryByTestId("nav-group-security")).not.toBeInTheDocument();
    expect(identityReads(sent, "globex")).toEqual(
      expect.arrayContaining(["identity", "roles", "domains"]),
    );
    expect(sent.filter((r) => r.org === "acme")).toEqual([]);
  }, 30000);

  it("holds the role of the org the navbar switches to, and never acts there as the last", async () => {
    localStorage.setItem("provisa_org", "acme");
    localStorage.setItem(TOUR_DECLINED_KEY, "true"); // its offer would cover the navbar
    const sent = serve(ORGS, HELD);
    renderApp();
    expect(await screen.findByTestId("nav-group-security", {}, { timeout: 20000 })).toBeVisible();

    fireEvent.click(screen.getByTestId("org-switcher-trigger"));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Globex" }));

    expect(await screen.findByTestId("nav-group-context", {}, { timeout: 20000 })).toBeVisible();
    expect(screen.queryByTestId("nav-group-security")).not.toBeInTheDocument();
    expect(identityReads(sent, "globex")).toEqual(
      expect.arrayContaining(["identity", "roles", "domains"]),
    );
    expect(sent.filter((r) => r.org === "globex" && r.roles === "guard")).toEqual([]);
  }, 30000);
});

describe("a member of one org, which the browser has not stored", () => {
  it("is asked nothing: every org-scoped request names that org", async () => {
    const sent = serve([{ org_id: "acme", org_name: "Acme" }]);
    renderApp();

    await waitFor(() => expect(sent.some((r) => r.path === "/admin/graphql")).toBe(true), {
      timeout: 20000,
    });
    // A member holding no role lands on their own vault, which has mounted by now.
    await waitFor(
      () => expect(sent.some((r) => r.path === "/admin/orgs/acme/my-secrets")).toBe(true),
      { timeout: 20000 },
    );
    expect(sent.filter((r) => r.path === "/admin/graphql" && r.org !== "acme")).toEqual([]);
    expect(orgSelectionRequired()).toBe(false);
  }, 30000);
});
