// Copyright (c) 2026 Kenneth Stott
// Canary: 5d0c9a41-7e26-4f83-9b12-0a6f3e5c8d47
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1591: the navbar domain selection is a VIEW preference over the glossary, not authority. It
// narrows what the list asks for; the server intersects it with the role's own domain access and
// can never be widened by it. Checking every box asks for no narrowing at all — that is a different
// request from naming every domain, and the distinction is what these cases pin. The other half of
// the requirement, an abstract term DECLARING its domains because it has no refs to derive from,
// is exercised through the create modal below.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "../test-utils/render";
import i18n from "../i18n";
import { GlossaryTab } from "../components/admin/GlossaryTab";
import type { GlossaryTermDetail, ListedGlossaryTerm } from "../api/glossary";

const t = i18n.getFixedT("en");

// jsdom draws no canvas: the term page's ontology snippet is tested on its own (TermDag.test.tsx).
vi.mock("../components/graph3d/OntologyGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../components/graph3d/OntologyGraph")>()),
  OntologySnippet: () => null,
}));
vi.mock("../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/glossary")>()),
  // REQ-1592: the author/expert picker's roster.
  listAttributablePeople: vi.fn(async () => []),
  listGlossaryTerms: vi.fn(),
  fetchGlossaryTerm: vi.fn(),
  // A term with no findings: the findings list names none.
  fetchGlossaryFindings: vi.fn(async () => []),
  createGlossaryTerm: vi.fn(),
}));

vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));

// REQ-1592: mutated per case — the enterprise scope is offered to an `org_glossary_rw` holder
// alone, so the same mounted form must be checked from both sides of that right.
const auth = { capabilities: ["glossary_read", "glossary_rw"], activeOrgId: "acme" };
vi.mock("../context/AuthContext", () => ({ useAuth: () => auth }));

// The navbar state under test. Mutating the object between cases is what lets "everything checked"
// and "one box unchecked" be two assertions against one mounted component rather than two suites.
const filter = {
  domains: ["sales", "hr"],
  setDomains: () => {},
  selectedDomain: "all",
  setSelectedDomain: () => {},
  checkedDomains: new Set(["sales", "hr"]),
  toggleDomain: () => {},
  ensureDomainChecked: () => {},
  domainsEnabled: true,
  domainsPending: false,
};
vi.mock("../context/DomainFilterContext", () => ({ useDomainFilter: () => filter }));

import { createGlossaryTerm, fetchGlossaryTerm, listGlossaryTerms } from "../api/glossary";

const mockList = vi.mocked(listGlossaryTerms);
const mockCreate = vi.mocked(createGlossaryTerm);
const mockFetch = vi.mocked(fetchGlossaryTerm);

const ORDER: ListedGlossaryTerm = {
  id: 1,
  name: "Order",
  definition: "A customer's request to buy.",
  calculation_method: null,
  is_abstract: false,
  deprecated: false,
  ref_count: 2,
  table_count: 0,
  identity_gap: false,
  related_to: 0,
  grounded_to: null,
  relationships: 0,
  findings: 0,
  status: "approved",
  status_reason: null,
  status_by: null,
  retire_on: null,
  export_excluded: false,
  retired: false,
  grounding: "grounded",
  agent_visible: true,
  // REQ-1591: one term, two domains — the combined model. Its refs point at a sales table and a
  // pet-store table, and that is a single concept both domains reference, not two terms.
  domains: ["sales", "petstore"],
};

// The term a create answers with (id 9), as the glossary answers for it when it opens.
const CREATED: GlossaryTermDetail = {
  ...ORDER,
  id: 9,
  name: "cargo hold",
  definition: null,
  refs: [],
  command_refs: [],
  edges_out: [],
  edges_in: [],
  uncovered: [],
  table_relationships: [],
  edges_rejected: [],
  experts: [],
  tags: [],
  pending_on: [],
  grounding_metrics: [],
  iri: null,
  entity: null,
  can_make_entity: false,
  definition_generated: false,
  measured_by: [],
  curatable: true,
};

describe("glossary domain filter", () => {
  beforeEach(() => {
    mockList.mockReset();
    mockCreate.mockReset();
    mockList.mockResolvedValue([ORDER]);
    mockCreate.mockResolvedValue({ id: 9 });
    mockFetch.mockReset();
    mockFetch.mockResolvedValue(CREATED);
    filter.domains = ["sales", "hr"];
    filter.checkedDomains = new Set(["sales", "hr"]);
    filter.domainsEnabled = true;
    filter.domainsPending = false;
    auth.capabilities = ["glossary_read", "glossary_rw"];
  });

  it("asks for no narrowing when every domain is checked", async () => {
    render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    // Not ["sales","hr"]: naming every domain and asking for nothing look alike here but differ at
    // the server, where a role holding a domain the navbar does not list would lose it.
    expect(mockList).toHaveBeenCalledWith("", true, null);
  });

  // REQ-2277 (amended 2026-12-16): until the role's domains are answered the domains in view are
  // not known, so the list is not read: read then, it would ask for every domain.
  it("reads no list until the role's domains are answered", async () => {
    filter.domainsPending = true;
    const { rerender } = render(<GlossaryTab />);
    await new Promise((resolve) => setTimeout(resolve, 300));
    expect(mockList).not.toHaveBeenCalled();
    filter.domainsPending = false;
    rerender(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    expect(mockList).toHaveBeenCalledWith("", true, null);
  });

  it("narrows to the checked subset when a box is unchecked", async () => {
    filter.checkedDomains = new Set(["sales"]);
    render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    expect(mockList).toHaveBeenCalledWith("", true, ["sales"]);
  });

  it("asks for no narrowing at all in single-domain mode", async () => {
    filter.domainsEnabled = false;
    filter.checkedDomains = new Set(["sales"]);
    render(<GlossaryTab />);
    await screen.findByTestId("glossary-item-1");
    expect(mockList).toHaveBeenCalledWith("", true, null);
  });

  it("declares a concept's domains, because it has no refs to derive them from", async () => {
    render(<GlossaryTab />);
    fireEvent.click(await screen.findByTestId("glossary-new-btn"));

    fireEvent.change(await screen.findByTestId("glossary-add-name-input"), {
      target: { value: "Customer" },
    });
    // The declaration is required in multi-domain mode: an unscoped term is reachable by every
    // glossary-right holder, so minting one with no domains would be a way around the gate.
    // REQ-1968: Create is never disabled by it; pressing it marks the empty domains and refuses.
    const save = screen.getByTestId("glossary-add-save-btn");
    expect(save).toBeEnabled();
    fireEvent.click(save);
    expect(mockCreate).not.toHaveBeenCalled();
    const input = screen.getByTestId("glossary-add-domains-input");
    expect(input).toHaveAttribute("aria-invalid", "true");

    fireEvent.click(input);
    const listbox = document.getElementById(
      input.getAttribute("aria-controls") as string,
    ) as HTMLElement;
    fireEvent.click(within_(listbox, "sales"));

    await waitFor(() => expect(input).not.toHaveAttribute("aria-invalid", "true"));
    fireEvent.click(save);
    await waitFor(() =>
      expect(mockCreate).toHaveBeenCalledWith({ name: "Customer", domains: ["sales"] }),
    );
  });

  // REQ-2281 (amended 2026-12-24): + Entity on the Entities page leads here when no term fits.
  it("opens the new-term form on the name a link gives, and drops it from the address", async () => {
    render(<GlossaryTab />, {
      initialEntries: ["/context/ontology?panel=terms&newTerm=cargo+hold"],
    });
    expect(await screen.findByTestId("glossary-add-name-input")).toHaveValue("cargo hold");
    fireEvent.click(screen.getByRole("button", { name: /Cancel/ }));
    await waitFor(() => expect(screen.queryByTestId("glossary-add-name-input")).toBeNull());
  });

  it("creates the term a link names, and does not open the form again", async () => {
    render(<GlossaryTab />, {
      initialEntries: ["/context/ontology?panel=terms&newTerm=cargo+hold"],
    });
    const input = await screen.findByTestId("glossary-add-domains-input");
    fireEvent.click(input);
    const listbox = document.getElementById(
      input.getAttribute("aria-controls") as string,
    ) as HTMLElement;
    fireEvent.click(within_(listbox, "sales"));
    // Created, it is in the list read next.
    mockList.mockResolvedValue([ORDER, { ...ORDER, id: 9, name: "cargo hold" }]);
    fireEvent.click(screen.getByTestId("glossary-add-save-btn"));
    await waitFor(() =>
      expect(mockCreate).toHaveBeenCalledWith({ name: "cargo hold", domains: ["sales"] }),
    );
    // The new term opens, with the form gone.
    await waitFor(() => expect(mockFetch).toHaveBeenCalledWith(9));
    expect(await screen.findByTestId("glossary-edit-btn")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByTestId("glossary-add-name-input")).toBeNull());
  });

  it("opens no new-term form from a link for a reader who may not add a term", async () => {
    auth.capabilities = ["glossary_read"];
    render(<GlossaryTab />, { initialEntries: ["/context/ontology?newTerm=cargo"] });
    await screen.findByTestId("glossary-item-1");
    expect(screen.queryByTestId("glossary-add-name-input")).toBeNull();
  });

  // REQ-1592: "*" is the whole org, and it is the org's glossary owner who admits a term to it.
  it("offers the enterprise scope to the org's glossary owner alone", async () => {
    render(<GlossaryTab />);
    fireEvent.click(await screen.findByTestId("glossary-new-btn"));
    const input = await screen.findByTestId("glossary-add-domains-input");
    fireEvent.click(input);
    const listbox = document.getElementById(
      input.getAttribute("aria-controls") as string,
    ) as HTMLElement;
    expect(listbox.textContent).not.toContain(t("glossaryTab.enterpriseDomainLabel"));
  });

  it("makes the enterprise scope exclusive of the named domains", async () => {
    auth.capabilities = ["glossary_read", "glossary_rw", "org_glossary_rw"];
    render(<GlossaryTab />);
    fireEvent.click(await screen.findByTestId("glossary-new-btn"));
    fireEvent.change(await screen.findByTestId("glossary-add-name-input"), {
      target: { value: "Customer" },
    });

    const input = screen.getByTestId("glossary-add-domains-input");
    fireEvent.click(input);
    const listbox = document.getElementById(
      input.getAttribute("aria-controls") as string,
    ) as HTMLElement;
    fireEvent.click(within_(listbox, "sales"));
    fireEvent.click(within_(listbox, t("glossaryTab.enterpriseDomainLabel")));

    // The term is the whole org's or a named set of domains', never both: picking the enterprise
    // scope drops what was already chosen rather than adding to it.
    fireEvent.click(screen.getByTestId("glossary-add-save-btn"));
    await waitFor(() =>
      expect(mockCreate).toHaveBeenCalledWith({ name: "Customer", domains: ["*"] }),
    );
  });

  it("declares nothing in single-domain mode, where a domain gates nothing", async () => {
    filter.domainsEnabled = false;
    render(<GlossaryTab />);
    fireEvent.click(await screen.findByTestId("glossary-new-btn"));

    fireEvent.change(await screen.findByTestId("glossary-add-name-input"), {
      target: { value: "Customer" },
    });
    expect(screen.queryByTestId("glossary-add-domains-input")).not.toBeInTheDocument();
    expect(screen.queryByText(t("glossaryTab.domainsLabel"))).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("glossary-add-save-btn"));
    await waitFor(() => expect(mockCreate).toHaveBeenCalledWith({ name: "Customer" }));
  });
});

// Mantine's MultiSelect renders its dropdown detached, and floating-ui gives every option a zero
// rect in jsdom, so the visible-only role queries miss them. Scope to the listbox the input names
// through aria-controls and match on text.
function within_(listbox: HTMLElement, label: string): HTMLElement {
  const opt = [...listbox.querySelectorAll("*")].find((el) => el.textContent === label);
  if (!opt) throw new Error(`option ${label} not in dropdown`);
  return opt as HTMLElement;
}
