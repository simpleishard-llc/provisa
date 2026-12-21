// Copyright (c) 2026 Kenneth Stott
// Canary: 6d1f3a85-2c94-4e70-b7a3-8e5c0d9b4f12
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The navbar's domain selector is on every page the selection narrows, the SPARQL page among them
// (its vocabulary is narrowed by it, as the Cypher page's labels are).

import { beforeEach, describe, expect, it, vi } from "vitest";
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderWithProviders } from "../../test-utils/render";
import { NavBar } from "../NavBar";

// REQ-2277: unordered, business and internal domains mixed, as /data/domains answers them.
// REQ-2281 (amended 2026-12-20, THE ENTITIES DOMAIN IS FOR VERIFYING): the server lists entities
// only for a role holding rights in it; `served.domains` is what it answered.
const DOMAINS = ["ops", "pet-store", "meta", "hr", "entities", "ontology", "finance"];
const served = vi.hoisted(() => ({ domains: [] as string[] }));
// One Set for every render, as the provider's state is: a new one each render re-runs every
// effect that depends on it, and one whose answer re-renders the page then runs without end.
const checkedDomains = vi.hoisted(() => new Set<string>(["hr", "ops"]));
vi.mock("../../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({
    domains: served.domains,
    checkedDomains,
    toggleDomain: () => {},
    domainsEnabled: true,
  }),
}));
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({
    displayName: "t",
    email: "t@example.com",
    devMode: true,
    authEnabled: false,
    capabilities: [] as string[],
    demonstrated: [] as string[],
    billing: null,
    activeOrgId: null,
    role: { id: "admin", capabilities: [] },
    selectedRoles: [{ id: "admin", capabilities: [] }],
    loading: false,
  }),
}));

// REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS): which domains are technical is the server's
// to say: meta, ontology and ops built in, and any a person tagged.
const technical = vi.hoisted(() => ({ domains: ["meta", "ontology", "ops"] }));
vi.mock("../../hooks/useTagQueries", () => ({
  useTechnicalScope: () => ({
    technicalScope: {
      domains: technical.domains,
      builtInDomains: ["meta", "ontology", "ops"],
      removedTableIds: [],
    },
    loaded: true,
  }),
}));

// What the bar embeds is not under test: only its domain selector is.
vi.mock("../RoleSelector", () => ({ RoleSelector: () => null }));
vi.mock("../OrgSwitcher", () => ({ OrgSwitcher: () => null }));
vi.mock("../EnvSwitcher", () => ({ EnvSwitcher: () => null }));
vi.mock("../UserProfileModal", () => ({ UserProfileModal: () => null }));
vi.mock("../WhatsNewModal", () => ({ WhatsNewModal: () => null }));
vi.mock("../CapabilityGate", () => ({ CapabilityGate: () => null }));
vi.mock("../../tour/useTour", () => ({
  useTour: () => ({
    startTour: () => {},
    canResume: false,
    coreSeen: false,
    status: "idle",
    available: false,
  }),
}));

describe("the navbar's domain selector", () => {
  beforeEach(() => {
    served.domains = DOMAINS;
  });

  it.each(["/graph", "/sparql"])("is offered on %s", (path) => {
    renderWithProviders(<NavBar />, { initialEntries: [path] });
    expect(screen.getByTestId("navbar-domain-trigger")).toBeInTheDocument();
  });

  // Every Explore tab whose listing, schema or spec the selection narrows offers it: the OData
  // explorer's entity sets among them, which it once narrowed with no selector to undo it.
  it.each(["/schema", "/query", "/sql", "/grpc", "/jsonapi", "/odata", "/openapi"])(
    "is offered on the Explore tab %s",
    (path) => {
      renderWithProviders(<NavBar />, { initialEntries: [path] });
      expect(screen.getByTestId("navbar-domain-trigger")).toBeInTheDocument();
    },
  );

  // REQ-2259, REQ-2281 (amended 2026-12-04): the Context pages that take the navbar filter offer it.
  // REQ-2282 (amended 2026-12-14): Search among them.
  it.each([
    "/context/health",
    "/context/glossary",
    "/context/entities",
    "/context/documents",
    "/context/search",
  ])("is offered on the Context page %s", (path) => {
    renderWithProviders(<NavBar />, { initialEntries: [path] });
    expect(screen.getByTestId("navbar-domain-trigger")).toBeInTheDocument();
  });

  // REQ-1319 (amended 2026-12-04): both Metrics pages narrow by the metrics' derived domains.
  it.each(["/metrics", "/context/metrics"])("is offered on the Metrics page %s", (path) => {
    renderWithProviders(<NavBar />, { initialEntries: [path] });
    expect(screen.getByTestId("navbar-domain-trigger")).toBeInTheDocument();
  });

  it("is not offered where the selection narrows nothing", () => {
    renderWithProviders(<NavBar />, { initialEntries: ["/docs"] });
    expect(screen.queryByTestId("navbar-domain-trigger")).toBeNull();
  });

  // REQ-2277 (amended 2026-11-27): business domains first, alphabetically, then a divider and a
  // System label over the internal domains; the count on the trigger is every domain.
  // REQ-2281 (amended 2026-12-20, ENTITIES IS A DOMAIN YOU CAN VIEW, superseding REQ-2277's
  // ENTITIES IS NEVER A SELECTION): Entities is listed under System, unchecked, and the count counts
  // exactly the domains listed.
  it("lists the business domains alphabetically, then the system domains under a System label", async () => {
    renderWithProviders(<NavBar />, { initialEntries: ["/graph"] });
    const trigger = screen.getByTestId("navbar-domain-trigger");
    expect(trigger).toHaveTextContent("Domains (2/7)");

    await userEvent.click(trigger);
    // Mantine keeps the dropdown display:none in jsdom (no layout), so find it by its contents.
    const systemLabel = await screen.findByTestId("navbar-domain-system-label");
    const menu = systemLabel.closest<HTMLElement>('[role="menu"]');
    if (!menu) throw new Error("the System label is not inside the domains menu");
    const sequence = Array.from(
      menu.querySelectorAll<HTMLElement>(
        '[data-testid^="navbar-domain-item-"], [data-testid^="navbar-domain-system-"]',
      ),
    )
      .map((el) => el.dataset.testid)
      // Mantine repeats the test id on a checkbox's root and its input.
      .filter((id, i, all) => all.indexOf(id) === i);
    expect(sequence).toEqual([
      "navbar-domain-item-finance",
      "navbar-domain-item-hr",
      "navbar-domain-item-pet-store",
      "navbar-domain-system-divider",
      "navbar-domain-system-label",
      "navbar-domain-item-entities",
      "navbar-domain-item-meta",
      "navbar-domain-item-ontology",
      "navbar-domain-item-ops",
    ]);
    expect(within(menu).getByTestId("navbar-domain-system-label")).toHaveTextContent("System");
    expect(trigger).toHaveTextContent("Domains (2/7)");
  });

  // REQ-2281 (amended 2026-12-20, THE ENTITIES DOMAIN IS FOR VERIFYING): a reader without rights in
  // Entities never sees it listed or counted.
  it("neither lists nor counts Entities for a reader the server does not list it for", async () => {
    served.domains = DOMAINS.filter((d) => d !== "entities");
    renderWithProviders(<NavBar />, { initialEntries: ["/tables"] });
    const trigger = screen.getByTestId("navbar-domain-trigger");
    expect(trigger).toHaveTextContent("Domains (2/6)");
    await userEvent.click(trigger);
    expect(await screen.findAllByTestId("navbar-domain-item-meta")).not.toHaveLength(0);
    expect(screen.queryByTestId("navbar-domain-item-entities")).toBeNull();
  });

  // REQ-2141 (amended 2026-12-08): no internal domain is part of the ontology, so a Context page's
  // picker offers none, and counts only what it offers; a Data page keeps the System group.
  // REQ-2277 (amended 2026-12-16): the Context pages that describe the business show no system
  // domain, Entities included: no System group at all.
  it.each([
    "/context/ontology",
    "/context/glossary",
    "/context/health",
    "/context/metrics",
    "/context/search",
    "/context/documents",
  ])("offers no system domain and no System group on the Context page %s", async (path) => {
    renderWithProviders(<NavBar />, { initialEntries: [path] });
    const trigger = screen.getByTestId("navbar-domain-trigger");
    expect(trigger).toHaveTextContent("Domains (1/3)");
    await userEvent.click(trigger);
    expect(await screen.findAllByTestId("navbar-domain-item-hr")).not.toHaveLength(0);
    for (const id of ["entities", "meta", "ontology", "ops"]) {
      expect(screen.queryByTestId(`navbar-domain-item-${id}`)).toBeNull();
    }
    expect(screen.queryByTestId("navbar-domain-system-label")).toBeNull();
    expect(screen.queryByTestId("navbar-domain-system-divider")).toBeNull();
  });

  // REQ-2277 (amended 2026-12-16): the Entities page keeps the technical domains out (REQ-2141).
  // REQ-2281 (amended 2026-12-20, ENTITIES IS A DOMAIN YOU CAN VIEW): Entities is listed there under
  // System, and the count counts the four domains listed.
  it("lists Entities alone under System on the Entities page", async () => {
    renderWithProviders(<NavBar />, { initialEntries: ["/context/entities"] });
    const trigger = screen.getByTestId("navbar-domain-trigger");
    expect(trigger).toHaveTextContent("Domains (1/4)");
    await userEvent.click(trigger);
    expect(await screen.findAllByTestId("navbar-domain-item-hr")).not.toHaveLength(0);
    expect(screen.getByTestId("navbar-domain-system-label")).toBeInTheDocument();
    expect(screen.getAllByTestId("navbar-domain-item-entities")).not.toHaveLength(0);
    for (const id of ["meta", "ontology", "ops"]) {
      expect(screen.queryByTestId(`navbar-domain-item-${id}`)).toBeNull();
    }
  });

  // REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS): a domain a person tagged technical leaves the
  // Context pages' picker as the built-in ones do, and stays on a Data page.
  it("offers no domain tagged technical on a Context page", async () => {
    technical.domains = ["meta", "ontology", "ops", "finance"];
    try {
      renderWithProviders(<NavBar />, { initialEntries: ["/context/glossary"] });
      const trigger = screen.getByTestId("navbar-domain-trigger");
      expect(trigger).toHaveTextContent("Domains (1/2)");
      await userEvent.click(trigger);
      expect(await screen.findAllByTestId("navbar-domain-item-hr")).not.toHaveLength(0);
      expect(screen.queryByTestId("navbar-domain-item-finance")).toBeNull();
    } finally {
      technical.domains = ["meta", "ontology", "ops"];
    }
  });

  it("keeps the internal domains on a Data page", async () => {
    renderWithProviders(<NavBar />, { initialEntries: ["/tables"] });
    const trigger = screen.getByTestId("navbar-domain-trigger");
    expect(trigger).toHaveTextContent("Domains (2/7)");
    await userEvent.click(trigger);
    expect(await screen.findByTestId("navbar-domain-system-label")).toBeInTheDocument();
    expect(screen.getAllByTestId("navbar-domain-item-ops")).not.toHaveLength(0);
  });
});
