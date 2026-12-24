// Copyright (c) 2026 Kenneth Stott
// Canary: 3f6b1c52-8d0e-4a47-b9a1-7c2e5d94f1a8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Admin and Docs are in the user menu, below a divider after Profile and What's new, and
// not in the top navigation. Admin is shown to every member: My Secrets and Requests ask no right.

import { beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen } from "../../test-utils/render";

const auth = vi.hoisted(() => ({ capabilities: [] as string[], authEnabled: true }));
vi.mock("../../lib/releaseNotes", () => ({
  RELEASE_NOTES: {
    version: "v0.1.0",
    previous: "v0.0.9",
    date: "2026-11-08",
    features: [],
    changes: [],
  },
}));
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({
    displayName: "Ada",
    email: "ada@example.com",
    devMode: false,
    authEnabled: auth.authEnabled,
    capabilities: auth.capabilities,
    demonstrated: [],
    loading: false,
    billing: false,
    activeOrgId: "acme",
  }),
}));
// One Set for every render, as the provider's state is: a new one each render re-runs every
// effect that depends on it, and one whose answer re-renders the page then runs without end.
const checkedDomains = vi.hoisted(() => new Set<string>());
vi.mock("../../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({
    domains: [],
    checkedDomains,
    toggleDomain: vi.fn(),
    domainsEnabled: false,
  }),
}));
vi.mock("../../tour/useTour", () => ({
  useTour: () => ({
    startTour: vi.fn(),
    canResume: false,
    coreSeen: false,
    status: null,
    available: false,
  }),
}));
vi.mock("../OrgSwitcher", () => ({ OrgSwitcher: () => null }));
vi.mock("../EnvSwitcher", () => ({ EnvSwitcher: () => null }));
vi.mock("../RoleSelector", () => ({ RoleSelector: () => null }));
vi.mock("../../api/favorites", () => ({
  fetchFavorites: vi.fn(async () => ({
    favorites: [
      {
        id: 1,
        kind: "query",
        label: "Orders",
        language: "sql",
        text: "SELECT 1",
        objectId: null,
        createdAt: "2026-12-20T00:00:00Z",
        available: true,
        target: null,
      },
    ],
  })),
}));

import { NavBar } from "../NavBar";

async function openUserMenu() {
  await userEvent.click(screen.getByTestId("navbar-user-trigger"));
  await screen.findAllByRole("menuitem", { hidden: true });
}

function menuLabels(): string[] {
  return screen.getAllByRole("menuitem", { hidden: true }).map((el) => el.textContent ?? "");
}

function topNavLabels(): string[] {
  const links = document.querySelector(".navbar-links")!;
  return Array.from(links.querySelectorAll("a, button")).map((el) => el.textContent ?? "");
}

describe("Admin and Docs in the user menu", () => {
  beforeEach(() => {
    auth.authEnabled = true;
    auth.capabilities = ["org_settings", "observability", "query_development"];
  });

  it("are not in the top navigation", () => {
    render(<NavBar />);
    const labels = topNavLabels();
    expect(labels).not.toContain("Admin");
    expect(labels).not.toContain("Docs");
    expect(document.querySelector('[data-tour="nav-admin"]')).toBeNull();
    expect(document.querySelector('[data-tour="nav-docs"]')).toBeNull();
    expect(screen.queryByTestId("nav-group-admin")).toBeNull();
  });

  it("are in the user menu below a divider after What's new", async () => {
    render(<NavBar />);
    await openUserMenu();
    expect(menuLabels()).toEqual(["Profile", "Favorites", "What's new", "Admin", "Docs", "Logout"]);
    // REQ-1327: Admin is the one way into administration, so there is no Settings entry.
    expect(menuLabels()).not.toContain("Settings");
    const divider = document.querySelector('[data-testid="navbar-menu-divider"]');
    expect(divider).not.toBeNull();
    const whatsNew = screen.getByTestId("navbar-whats-new");
    const admin = screen.getByTestId("navbar-admin");
    expect(
      whatsNew.compareDocumentPosition(divider!) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(divider!.compareDocumentPosition(admin) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("opens the Docs page from the menu, in a new tab", async () => {
    render(<NavBar />);
    await openUserMenu();
    const link = screen.getByTestId("navbar-docs").closest("a");
    expect(link).toHaveAttribute("href", "/docs");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
  });

  it("offers Admin to a member who holds no admin right, for the pages every member opens", async () => {
    // REQ-1327 (amended 2026-11-14), REQ-1560: My Secrets and Requests open to every member.
    auth.capabilities = ["query_development"];
    render(<NavBar />);
    await openUserMenu();
    expect(menuLabels()).toEqual(["Profile", "Favorites", "What's new", "Admin", "Docs", "Logout"]);
  });
});

// REQ-2425: Favorites sits after Profile and opens the person's own, read from the server.
describe("Favorites in the user menu", () => {
  beforeEach(() => {
    auth.authEnabled = true;
    auth.capabilities = ["query_development"];
  });

  it("is offered with sign-in off and opens the dev's favorites", async () => {
    // REQ-2425 amended 2026-12-21: a deployment that signs nobody in has one person, the dev.
    auth.authEnabled = false;
    render(<NavBar />);
    await openUserMenu();
    expect(menuLabels()).toEqual(["Profile", "Favorites", "What's new", "Admin", "Docs"]);
    await userEvent.click(screen.getByTestId("navbar-favorites"));
    expect(await screen.findByTestId("favorite-1")).toHaveTextContent("Orders");
  });

  it("opens Favorites with the person's own", async () => {
    render(<NavBar />);
    await openUserMenu();
    await userEvent.click(screen.getByTestId("navbar-favorites"));
    expect(await screen.findByTestId("favorite-1")).toHaveTextContent("Orders");
  });
});
