// Copyright (c) 2026 Kenneth Stott
// Canary: 0364fc8f-b96a-4e04-a5d1-5c294bbd0175
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2010, REQ-2201: a demo's term step opens a glossary term by its name. The banksecrecy tour
// stopped on "The law's words, grounded" ("This step is taking longer than expected"): it clicked
// the term's row in the Ontology list, and the list pages at fifty, so "transaction in currency",
// past the fiftieth term of the demo's glossary, had no row to click. The term left open before
// (customer) stayed open behind the stuck card. The step names the term in the page's address
// instead, and its anchor is the detail showing that term.

import { describe, it, expect, vi, afterEach, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "../test-utils/render";
import { GlossaryTab } from "../components/admin/GlossaryTab";
import { forgetDetailForEveryone } from "../components/list/useDetailParam";
import { demoTourSteps } from "../tour/demoTour";
import { tourItinerary, type TourStep } from "../tour/tourSteps";
import type { GlossaryTermDetail, ListedGlossaryTerm } from "../api/glossary";

vi.mock("../components/graph3d/OntologyGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../components/graph3d/OntologyGraph")>()),
  OntologySnippet: () => null,
  OntologyView: () => <div data-testid="ontology-view" />,
}));
vi.mock("../components/admin/TermReadView", () => ({
  TermReadView: () => <div data-testid="term-read-view" />,
}));
vi.mock("../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/glossary")>()),
  listAttributablePeople: vi.fn(async () => []),
  listGlossaryTerms: vi.fn(),
  fetchGlossaryTerm: vi.fn(),
  fetchGlossaryFindings: vi.fn(async () => []),
}));
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));
const auth = { capabilities: ["glossary_read"], activeOrgId: "bank" };
vi.mock("../context/AuthContext", () => ({ useAuth: () => auth }));
const filter = {
  domains: ["banksecrecy"],
  setDomains: () => {},
  selectedDomain: "all",
  setSelectedDomain: () => {},
  checkedDomains: new Set<string>(["banksecrecy"]),
  toggleDomain: () => {},
  ensureDomainChecked: () => {},
  domainsEnabled: true,
  domainsPending: false,
};
vi.mock("../context/DomainFilterContext", () => ({ useDomainFilter: () => filter }));

import { fetchGlossaryTerm, listGlossaryTerms } from "../api/glossary";

const summary = (id: number, name: string) =>
  ({
    id,
    name,
    status: "approved",
    grounding: "grounded",
    related_to: 0,
    findings: 0,
    grounded_to: null,
    relationships: 0,
    domains: ["banksecrecy"],
  }) as unknown as ListedGlossaryTerm;

// The demo's glossary as a sandbox holds it: its own terms, the column terms its tables carry and
// the terms its scans kept -- more than the list's page of fifty. Sorted by name, "transaction in
// currency" comes after the fiftieth.
const FILLER = Array.from({ length: 60 }, (_, i) =>
  summary(100 + i, `column term ${String(i).padStart(2, "0")}`),
);
const CUSTOMER = summary(4, "customer");
const CTR = summary(9, "currency transaction report");
const IN_CURRENCY = summary(1, "transaction in currency");
// The server answers the list sorted by name.
const ALL = [IN_CURRENCY, CUSTOMER, CTR, ...FILLER].sort((a, b) => a.name.localeCompare(b.name));

const detailOf = (term: ListedGlossaryTerm) =>
  ({
    ...term,
    definition: "",
    refs: [],
    edges_out: [],
    edges_in: [],
    table_relationships: [],
    edges_rejected: [],
    uncovered: [],
    experts: [],
    tags: [],
    pending_on: [],
    grounding_metrics: [],
    curatable: false,
    measured_by: [],
  }) as unknown as GlossaryTermDetail;

const [GROUNDED, RECAP] = demoTourSteps(
  [
    {
      key: "banksecrecyGrounded",
      route: "/context/ontology",
      capability: "glossary_read",
      term: "transaction in currency",
    },
    {
      key: "banksecrecyRecap",
      route: "/context/ontology",
      capability: "glossary_read",
      term: "currency transaction report",
    },
  ],
  [],
);

/** The step walked as the runner walks it: its page, its click if it has one, then its anchor. */
async function walk(step: TourStep): Promise<HTMLElement> {
  render(<GlossaryTab />, { initialEntries: [step.route ?? "/context/ontology"] });
  await screen.findByTestId("glossary-item-100");
  if (step.clickBefore !== undefined) {
    const click = step.clickBefore;
    await waitFor(() =>
      expect(document.querySelector(click), `${step.key}: no row to click`).not.toBeNull(),
    );
    fireEvent.click(document.querySelector<HTMLElement>(click)!);
  }
  await waitFor(() => expect(document.querySelector(step.element), step.key).not.toBeNull());
  return document.querySelector<HTMLElement>(step.element)!;
}

beforeEach(() => {
  vi.mocked(listGlossaryTerms).mockImplementation(async (q) =>
    ALL.filter((term) => term.name.includes(q)),
  );
  vi.mocked(fetchGlossaryTerm).mockImplementation(async (id) =>
    detailOf(ALL.find((term) => term.id === id)!),
  );
});

afterEach(() => {
  vi.clearAllMocks();
  forgetDetailForEveryone("ontology");
});

describe("a demo's term step", () => {
  it("opens a term past the list's first page of fifty, by its name", async () => {
    const anchor = await walk(GROUNDED);
    expect(anchor).toHaveAttribute("data-glossary-open", "transaction in currency");
    expect(await screen.findByTestId("term-read-view")).toBeInTheDocument();
  });

  it("opens its own term, not the one left open before", async () => {
    // The visitor had customer open: the page reopens it on a visit naming no term.
    const first = render(<GlossaryTab />, { initialEntries: ["/context/ontology?term=4"] });
    await screen.findByTestId("term-read-view");
    first.unmount();
    const anchor = await walk(RECAP);
    expect(anchor).toHaveAttribute("data-glossary-open", "currency transaction report");
  });

  it("names the term in the page's address, and anchors on the detail showing it", () => {
    expect(GROUNDED.route).toBe("/context/ontology?open=transaction+in+currency");
    expect(GROUNDED.clickBefore).toBeUndefined();
    expect(GROUNDED.element).toBe(
      '[data-testid="glossary-detail"][data-glossary-open="transaction in currency"]',
    );
  });

  it("continuing on its page, names the term on that page under the page's capability", () => {
    // banksecrecyBusinessDay follows banksecrecyGrounded on the Ontology page with no route of its
    // own: its address is that page's, and an address with no capability stopped the e2e walk
    // ("Tour: step 69 declares a route with no capability").
    const steps = demoTourSteps(
      [
        {
          key: "banksecrecyGrounded",
          route: "/context/ontology",
          capability: "glossary_read",
          term: "transaction in currency",
        },
        { key: "banksecrecyBusinessDay", term: "business day" },
      ],
      [],
    );
    expect(steps[1].route).toBe("/context/ontology?open=business+day");
    expect(steps[1].capability).toBe("glossary_read");
    expect(tourItinerary(() => true, undefined, steps)).toEqual([0, 1]);
  });
});
