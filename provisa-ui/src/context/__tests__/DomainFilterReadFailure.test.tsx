// Copyright (c) 2026 Kenneth Stott
// Canary: 67964c23-c766-4ff7-9ce2-54570aa5e095
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The domain mode is the server's to give (GET /admin/settings). When that read fails, a page that
// takes its domains from the filter says so in its own place (PageErrorBoundary) instead of showing
// the mode the filter started with; the chat refuses its turn with the same error; and the shell
// around them, the sign-in page and the select-an-org prompt stay usable.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render as renderBare, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { I18nextProvider } from "react-i18next";
import App from "../../App";
import i18n from "../../i18n";
import { theme } from "../../theme/theme";
import { render } from "../../test-utils/render";
import { PageErrorBoundary } from "../../components/PageErrorBoundary";
import { DomainsQuery, RolesQuery } from "../../hooks/admin.graphql";
import { useMcpChat } from "../../hooks/useMcpChat";
import { installAuthFetch } from "../../lib/authFetch";
import { clearOrgSelectionRequired, ORG_SELECTION_REQUIRED } from "../../lib/orgSelection";
import { setActingRoles } from "../../lib/actingRole";
import { RefusedChanges } from "../../mcp/refusedChanges";
import { TOUR_DECLINED_KEY } from "../../tour/tourKeys";
import { AuthProvider } from "../AuthContext";
import { DomainFilterProvider, useDomainFilter } from "../DomainFilterContext";

vi.mock("../../lib/firebase", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../lib/firebase")>()),
  currentFirebaseToken: async () => null,
}));

const nativeFetch = window.fetch;

function json(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const STEWARD = {
  __typename: "RoleType",
  id: "steward",
  description: "steward",
  capabilities: ["glossary_read"],
  effectiveCapabilities: ["glossary_read"],
  demonstrated: [],
  domainAccess: ["*"],
  parents: [],
  standard: false,
};

/** A server whose GET /admin/settings is answered by `settings`; the paths it was asked for. */
function serve(
  settings: () => Response,
  orgs: { org_id: string; org_name: string }[] = [{ org_id: "acme", org_name: "Acme" }],
): string[] {
  const asked: string[] = [];
  window.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = input instanceof Request ? input.url : String(input);
    const path = new URL(url, window.location.origin).pathname;
    asked.push(path);
    if (path === "/admin/settings") return settings();
    if (path === "/data/domains") return json(200, ["books", "vaults"]);
    if (path === "/setup/status")
      return json(200, {
        needs_setup: false,
        demo_mode: false,
        auth_enabled: true,
        multitenancy: true,
        example_queries: [],
        named_demo: null,
        demo_tour: [],
      });
    if (path === "/auth/me")
      return json(200, {
        user_id: "carol",
        email: "carol@example.com",
        display_name: "Carol",
        given_name: null,
        family_name: null,
        dev_mode: false,
        billing: false,
        active_org_id: orgs.length === 1 ? orgs[0].org_id : null,
        control_plane_id: "cp-1",
        assignments: [{ role_id: "steward", domain_id: "*" }],
        org_memberships: orgs,
        env_capabilities: [],
        derived_roles: [],
      });
    if (path === "/auth/bootstrap-status") return json(200, { unclaimed: false });
    if (path === "/admin/graphql" && String(init?.body).includes("query RolesQuery"))
      return json(200, { data: { roles: [STEWARD] } });
    if (path === "/admin/graphql" && String(init?.body).includes("query DomainsQuery"))
      return json(200, { data: { domains: [{ __typename: "DomainType", id: "books" }] } });
    return json(404, { detail: `no stand-in for ${path}` });
  }) as typeof fetch;
  installAuthFetch();
  return asked;
}

/** What the identity bootstrap reads through the test helper's Apollo client. */
const IDENTITY = [
  { request: { query: RolesQuery }, result: { data: { roles: [STEWARD] } } },
  {
    request: { query: DomainsQuery },
    result: { data: { domains: [{ __typename: "DomainType", id: "books" }] } },
  },
];

const failed = () => json(500, { detail: "down" });
const FAILURE = /Settings fetch.*500/;

// App holds its own router, so the shared render helper's cannot wrap it.
function renderApp(path: string) {
  window.history.pushState({}, "", path);
  renderBare(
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
  // React and the boundary both log the error the page throws.
  vi.spyOn(console, "error").mockImplementation(() => {});
});

afterEach(() => {
  window.fetch = nativeFetch;
  window.history.pushState({}, "", "/");
  clearOrgSelectionRequired();
  vi.restoreAllMocks();
});

describe("a failed read of the domain mode", () => {
  function inFilter(page: React.ReactElement) {
    render(
      <AuthProvider authEnabled={false} authSettled>
        <DomainFilterProvider>
          <nav>the bar</nav>
          <PageErrorBoundary>{page}</PageErrorBoundary>
        </DomainFilterProvider>
      </AuthProvider>,
      { mocks: IDENTITY },
    );
  }

  function ShowsMode() {
    return <p>{useDomainFilter().domainsEnabled ? "domains on" : "domains off"}</p>;
  }
  function NarrowedByRole() {
    return <p>{useDomainFilter().checkedDomains.size} checked</p>;
  }
  function NarrowedByProduct() {
    return <p>{useDomainFilter().checkedProductDomains.size} products checked</p>;
  }

  it.each([
    ["shows the domain mode", <ShowsMode />],
    ["is narrowed by the checked domains", <NarrowedByRole />],
    ["is narrowed by the checked product domains", <NarrowedByProduct />],
  ])("is shown by a page that %s", async (_name, page) => {
    serve(failed);
    inFilter(page);
    expect(await screen.findByTestId("page-error-message")).toHaveTextContent(FAILURE);
    expect(screen.getByText("the bar")).toBeInTheDocument();
  });

  it("leaves a page that takes nothing from the mode as it is", async () => {
    function BringsIn() {
      const { domains, ensureDomainChecked } = useDomainFilter();
      return <button onClick={() => ensureDomainChecked("new")}>{domains.join(",")}</button>;
    }
    serve(failed);
    inFilter(<BringsIn />);
    const button = await screen.findByRole("button", { name: "books,vaults" });
    act(() => button.click());
    expect(await screen.findByRole("button", { name: "books,vaults,new" })).toBeInTheDocument();
    expect(screen.queryByTestId("page-error")).not.toBeInTheDocument();
  });

  it("refuses the chat's turn with it, sending nothing", async () => {
    function Chat() {
      const { send, error } = useMcpChat("steward", {
        refusals: new RefusedChanges(),
      } as Parameters<typeof useMcpChat>[1]);
      return (
        <>
          <button onClick={() => void send("which orders?")}>send</button>
          <p data-testid="chat-error">{error?.message}</p>
        </>
      );
    }
    const asked = serve(failed);
    render(
      <AuthProvider authEnabled={false} authSettled>
        <DomainFilterProvider>
          <Chat />
        </DomainFilterProvider>
      </AuthProvider>,
      { mocks: IDENTITY },
    );
    await waitFor(() => expect(asked).toContain("/data/domains"));
    await act(async () => screen.getByText("send").click());
    expect(screen.getByTestId("chat-error")).toHaveTextContent(FAILURE);
    expect(asked).not.toContain("/admin/mcp/chat");
  });
});

describe("the app around a failed read of the domain mode", () => {
  it("keeps its bar, without the Domains menu, beside the page's error", async () => {
    localStorage.setItem("provisa_token", "t");
    localStorage.setItem(TOUR_DECLINED_KEY, "true");
    serve(failed);
    renderApp("/context/glossary");
    expect(
      await screen.findByTestId("page-error-message", {}, { timeout: 20000 }),
    ).toHaveTextContent(FAILURE);
    expect(screen.getByTestId("nav-group-context")).toBeVisible();
    expect(screen.queryByTestId("navbar-domain-trigger")).not.toBeInTheDocument();
  }, 30000);

  it("is not there for a signed-out caller: the settings are not read and sign-in is shown", async () => {
    const asked = serve(failed);
    renderApp("/login");
    await waitFor(() => expect(asked).toContain("/setup/status"));
    expect(
      await screen.findByText(i18n.t("landingPage.tagline"), {}, { timeout: 20000 }),
    ).toBeInTheDocument();
    expect(asked).not.toContain("/admin/settings");
    expect(screen.queryByTestId("page-error")).not.toBeInTheDocument();
  }, 30000);

  it("leaves a caller with no org selected the prompt to select one", async () => {
    localStorage.setItem("provisa_token", "t");
    serve(
      () => json(401, { detail: "Org selection required", code: ORG_SELECTION_REQUIRED }),
      [
        { org_id: "acme", org_name: "Acme" },
        { org_id: "globex", org_name: "Globex" },
      ],
    );
    renderApp("/context/glossary");
    const option = await screen.findByTestId("org-selection-option-globex", {}, { timeout: 20000 });
    act(() => option.click());
    expect(localStorage.getItem("provisa_org")).toBe("globex");
  }, 30000);
});
