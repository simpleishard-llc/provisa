// Copyright (c) 2026 Kenneth Stott
// Canary: 46b19276-ab49-43fa-915f-1fc1f3353c75
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2259 (amended 2026-12-19): the navbar has a divider between Context and Products, the same
// vertical divider that sets Security apart. It belongs to the Products entry, so a role the
// Products entry's capability gate hides it from sees no divider there either.

import { describe, expect, it, vi } from "vitest";
import { render, screen } from "../../test-utils/render";

const auth = vi.hoisted(() => ({ capabilities: [] as string[] }));

vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({
    displayName: "t",
    email: "t@example.com",
    devMode: false,
    authEnabled: true,
    capabilities: auth.capabilities,
    demonstrated: [],
    loading: false,
    billing: false,
    activeOrgId: null,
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
vi.mock("../DataAddressSwitcher", () => ({ DataAddressSwitcher: () => null }));

import { NavBar } from "../NavBar";

function renderBar(capabilities: string[]) {
  auth.capabilities = capabilities;
  render(<NavBar />, { initialEntries: ["/"] });
}

describe("the divider before Products", () => {
  it("is drawn before Products for a role that sees Products", () => {
    renderBar(["data_product_read"]);
    const divider = screen.getByTestId("nav-apart-data-products");
    const products = screen.getByRole("link", { name: "Products" });
    expect(divider).toHaveClass("navbar-links-apart");
    expect(
      divider.compareDocumentPosition(products) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).not.toBe(0);
  });

  it("is not drawn where the capability gate hides Products", () => {
    renderBar([]);
    expect(screen.queryByRole("link", { name: "Products" })).toBeNull();
    expect(screen.queryByTestId("nav-apart-data-products")).toBeNull();
  });
});
