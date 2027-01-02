// Copyright (c) 2026 Kenneth Stott
// Canary: ef3f3fe4-dddf-47fc-b3eb-6529005e21aa
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2130 (THE TERM PAGE USES THE SHARED SECTIONS AND FIELD LAYOUT): a term's page is laid out as
// the other detail pages are. Its graph section is titled Graph, as a product's is; each of its
// sections collapses with the shared collapsible, its open or closed state remembered; Graph opens
// by default.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "../../../test-utils/render";
import i18n from "../../../i18n";
import type { GlossaryTermDetail } from "../../../api/glossary";

vi.mock("../../graph3d/OntologyGraph", () => ({
  OntologySnippet: (props: { testId: string }) => <div data-testid={props.testId} />,
}));
vi.mock("../GlossaryGroundedTables", () => ({ GlossaryGroundedTables: () => null }));
vi.mock("../GlossaryRelationships", () => ({ GlossaryRelationships: () => null }));
vi.mock("../../TagControl", () => ({ TagControl: () => null }));
// REQ-2141: the Class's own lists, as the term page reads them.
const lists = vi.hoisted(() => ({ refers_to: [] as { term_id: number; name: string }[] }));
vi.mock("../../../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/glossary")>()),
  fetchClassProperties: async () => ({ classes: [], properties: [], referred_to_by: [], ...lists }),
}));
// REQ-2384: the grounded lists' links are drawn for the viewer's rights.
const auth = vi.hoisted(() => ({ capabilities: [] as string[] }));
vi.mock("../../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../context/AuthContext")>()),
  useAuth: () => auth,
}));

import { TermReadView } from "../TermReadView";
import { writeCollapsibleState } from "../../collapsible/collapsibleState";

const term: GlossaryTermDetail = {
  command_refs: [],
  id: 1,
  name: "Customer",
  definition: "A party that buys.",
  calculation_method: null,
  is_abstract: false,
  deprecated: false,
  ref_count: 0,
  table_count: 0,
  identity_gap: false,
  related_to: 0,
  export_excluded: false,
  retired: false,
  grounding: "not_grounded",
  agent_visible: true,
  domains: ["sales"],
  findings: 0,
  status: "draft",
  status_reason: null,
  status_by: null,
  retire_on: null,
  refs: [],
  edges_in: [],
  uncovered: [],
  table_relationships: [],
  edges_rejected: [],
  edges_out: [],
  experts: [],
  tags: [],
  pending_on: [],
  grounding_metrics: [],
  curatable: true,
  measured_by: [],
  iri: null,
  entity: null,
  can_make_entity: false,
  definition_generated: false,
};

const t = i18n.getFixedT("en");

const view = (shown: GlossaryTermDetail = term) => (
  <TermReadView
    term={shown}
    relTypeOptions={[]}
    otherTermOptions={[]}
    relLabel={(_o, relType) => relType}
    navigateToTerm={vi.fn()}
    canEdit={false}
    onTagsChanged={vi.fn()}
    onEdgesChanged={vi.fn()}
  />
);

// Each section of the read view, by its toggle's test id and its heading.
const SECTIONS: [string, string][] = [
  ["glossary-term-graph-toggle", "Graph"],
  ["glossary-term-grounded-columns-toggle", "Grounded in columns"],
  ["glossary-term-grounded-tables-toggle", "Grounded in tables"],
  ["glossary-term-relationships-toggle", "Relationships"],
  ["glossary-term-experts-toggle", "Experts"],
];

describe("a term's page sections", () => {
  beforeEach(() => window.localStorage.clear());

  it("titles the term's graph Graph, as a product's is", () => {
    render(view());
    expect(screen.getByTestId("glossary-term-graph-toggle")).toHaveTextContent(/^Graph$/);
    expect(screen.queryByText("Term graph")).toBeNull();
  });

  it("makes each section a shared collapsible, in the page's order", () => {
    render(view());
    const toggles = SECTIONS.map(([id, title]) => {
      const toggle = screen.getByTestId(id);
      expect(toggle).toHaveTextContent(title);
      // The shared collapsible's control: a button that says whether it is open.
      expect(toggle).toHaveAttribute("aria-expanded");
      expect(toggle.closest(".provisa-collapsible")).not.toBeNull();
      return toggle;
    });
    for (let i = 1; i < toggles.length; i++)
      expect(
        toggles[i - 1].compareDocumentPosition(toggles[i]) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
  });

  it("opens Graph by default, its snippet inside it", () => {
    render(view());
    expect(screen.getByTestId("glossary-term-graph-toggle")).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(screen.getByTestId("glossary-term-dag")).toBeInTheDocument();
  });

  it("keeps a section the reader closed closed after the page is drawn again", () => {
    const first = render(view());
    fireEvent.click(screen.getByTestId("glossary-term-experts-toggle"));
    expect(screen.getByTestId("glossary-term-experts-toggle")).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    first.unmount();
    render(view());
    expect(screen.getByTestId("glossary-term-experts-toggle")).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    // The others are as they were.
    expect(screen.getByTestId("glossary-term-graph-toggle")).toHaveAttribute(
      "aria-expanded",
      "true",
    );
  });
});

// The read view's cells, as [label, size class].
function cells(): [string, string][] {
  const read = screen.getByTestId("glossary-read-fields");
  return [...read.querySelectorAll<HTMLElement>(":scope > .form-field")].map((c) => [
    c.querySelector("dt")?.textContent ?? "",
    [...c.classList].find((k) => k.startsWith("form-field--")) ?? "",
  ]);
}

describe("a term's page fields", () => {
  beforeEach(() => window.localStorage.clear());

  it("reads through the form layout's read form, in the edit form's order", () => {
    render(view({ ...term, calculation_method: "Sum of orders." }));
    const read = screen.getByTestId("glossary-read-fields");
    expect(read).toHaveClass("form-layout", "form-read");
    expect(cells()).toEqual([
      ["Name", "form-field--full"],
      ["Definition", "form-field--full"],
      ["Calculation method", "form-field--full"],
      // Export exclusion and PII are toggles in the panel's head (TermHeadActions), not fields.
      ["Domains", "form-field--medium"],
      ["Role", "form-field--short"],
      ["Tags", "form-field--medium"],
      ["Status", "form-field--medium"],
      ["Grounding", "form-field--medium"],
    ]);
  });

  it("carries what a draft term lacks in the Draft badge's tip, with no paragraph under Status", async () => {
    render(view());
    const badge = screen.getByTestId("glossary-detail-status");
    expect(badge).toHaveTextContent("Draft");
    expect(badge.closest(".form-field")?.querySelector(".form-read__hint")).toBeNull();
    expect(screen.queryByRole("tooltip")).toBeNull();
    fireEvent.mouseEnter(badge);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(t("glossaryTab.draftDefined"));
    const grounding = screen.getByTestId("glossary-ungrounded");
    expect(grounding).toHaveTextContent(t("glossaryTab.draftUngrounded"));
    expect(grounding).toHaveClass("form-read__hint");
    expect(grounding.closest(".form-field")?.querySelector("dt")).toHaveTextContent("Grounding");
    expect(document.querySelector(".mantine-Alert-root")).toBeNull();
  });

  it("carries that a draft with no definition needs one in the badge's tip", async () => {
    render(view({ ...term, definition: null }));
    const badge = screen.getByTestId("glossary-detail-status");
    expect(badge.closest(".form-field")?.querySelector(".form-read__hint")).toBeNull();
    fireEvent.mouseEnter(badge);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(t("glossaryTab.draftUndefined"));
  });

  it("marks a definition generated for names found in text (REQ-2282)", () => {
    const { rerender } = render(view(term));
    expect(screen.queryByTestId("glossary-definition-generated")).toBeNull();
    rerender(view({ ...term, definition: "A named individual.", definition_generated: true }));
    expect(screen.getByTestId("glossary-definition-generated")).toHaveTextContent("Generated");
  });

  it("gives an approved term's badge no tip", () => {
    render(view({ ...term, status: "approved", grounding: "grounded", ref_count: 1 }));
    const badge = screen.getByTestId("glossary-detail-status");
    fireEvent.mouseEnter(badge);
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("says beside Grounding which drafts a term waits on", () => {
    render(
      view({
        ...term,
        status: "approved",
        grounding: "grounded_pending",
        pending_on: [{ term_id: 4, name: "Order" }],
      }),
    );
    const pending = screen.getByTestId("glossary-pending-on");
    expect(pending).toHaveTextContent(t("glossaryTab.pendingOn", { terms: "Order" }));
    expect(pending.closest(".form-field")?.querySelector("dt")).toHaveTextContent("Grounding");
    expect(screen.queryByTestId("glossary-ungrounded")).toBeNull();
  });

  it("says nothing more of an approved, grounded term", () => {
    render(
      view({
        ...term,
        status: "approved",
        grounding: "grounded",
        ref_count: 1,
      }),
    );
    expect(screen.queryByTestId("glossary-ungrounded")).toBeNull();
    expect(screen.queryByTestId("glossary-pending-on")).toBeNull();
    expect(document.querySelector(".form-read__hint")).toBeNull();
    expect(screen.queryByTestId("glossary-detail-grounding-metrics")).toBeNull();
  });

  // REQ-1387 (amended 2026-12-19, A METRIC GROUNDS ITS TERM).
  it("names the metric that grounds a term as its grounding", () => {
    render(
      view({
        ...term,
        status: "approved",
        grounding: "grounded",
        grounding_metrics: ["adoption_rate"],
      }),
    );
    const through = screen.getByTestId("glossary-detail-grounding-metrics");
    expect(through).toHaveTextContent(
      t("glossaryTab.groundingThroughMetrics", { count: 1, metrics: "adoption_rate" }),
    );
    expect(through).toHaveTextContent("adoption_rate");
    expect(through.closest(".form-field")?.querySelector("dt")).toHaveTextContent("Grounding");
    expect(screen.queryByTestId("glossary-ungrounded")).toBeNull();
  });
});

// REQ-2384: every entry in Grounded in columns links to its own page.
describe("a term's grounded columns", () => {
  beforeEach(() => window.localStorage.clear());

  const grounded: GlossaryTermDetail = {
    ...term,
    refs: [
      {
        table_id: 12,
        column_name: "customer_id",
        column_alias: null,
        source_id: "sales-pg",
        schema_name: "public",
        table_name: "orders",
        alias: null,
        domain_id: "sales",
        text: true,
        edge_kind: "ref",
      },
    ],
  };
  const row = () => screen.getByTestId("glossary-ref-12-customer_id");
  const linkIn = (name: string) => within(row()).getByRole("link", { name });

  it("links the column to its table opened at it, and its table, source and domain", () => {
    auth.capabilities = ["table_registration", "source_registration", "org_settings"];
    render(view(grounded));
    expect(screen.getByTestId("glossary-term-grounded-columns-toggle")).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(linkIn("customer_id")).toHaveAttribute(
      "href",
      "/tables?table=12&section=columns&column=customer_id",
    );
    expect(linkIn("orders")).toHaveAttribute("href", "/tables?table=12");
    expect(linkIn("sales-pg")).toHaveAttribute("href", "/sources?expanded=sales-pg");
    expect(linkIn("sales")).toHaveAttribute("href", "/admin/domains?domain=sales");
  });

  it("names each as plain text to a viewer who cannot open its page", () => {
    auth.capabilities = ["glossary_read"];
    render(view(grounded));
    expect(screen.getByTestId("glossary-term-grounded-columns-toggle")).toHaveAttribute(
      "aria-expanded",
      "true",
    );
    expect(within(row()).queryByRole("link")).toBeNull();
    for (const name of ["customer_id", "orders", "sales-pg", "sales"])
      expect(within(row()).getByText(name)).toBeInTheDocument();
  });
});

// REQ-2243 (amended 2026-12-19, MEASURED BY): under its calculation method, a term names each
// metric that names it, linked to the metric's panel; the server lists only those its reader reads.
describe("a term's Measured by", () => {
  beforeEach(() => window.localStorage.clear());

  const measured: GlossaryTermDetail = {
    ...term,
    calculation_method: "Active accounts over all accounts.",
    measured_by: [
      { name: "adoption_rate", description: "Active share of accounts" },
      { name: "weekly_adoption", description: null },
    ],
  };

  it("sits under the calculation method, each metric linked to its panel", () => {
    auth.capabilities = ["create_view"];
    render(view(measured));
    const labels = cells().map(([label]) => label);
    expect(labels.indexOf("Measured by")).toBe(labels.indexOf("Calculation method") + 1);
    const row = screen.getByTestId("glossary-detail-measured-by");
    expect(within(row).getByRole("link", { name: "adoption_rate" })).toHaveAttribute(
      "href",
      "/metrics?metric=adoption_rate",
    );
    expect(within(row).getByRole("link", { name: "weekly_adoption" })).toHaveAttribute(
      "href",
      "/metrics?metric=weekly_adoption",
    );
  });

  it("names each as plain text to a reader who cannot open the metrics page", () => {
    auth.capabilities = ["glossary_read"];
    render(view(measured));
    const row = screen.getByTestId("glossary-detail-measured-by");
    expect(within(row).queryByRole("link")).toBeNull();
    expect(row).toHaveTextContent("adoption_rate");
    expect(row).toHaveTextContent("weekly_adoption");
  });

  it("is not shown when no metric the reader reads names the term", () => {
    render(view({ ...term, calculation_method: "Active accounts over all accounts." }));
    expect(screen.queryByTestId("glossary-detail-measured-by")).toBeNull();
    expect(cells().map(([label]) => label)).not.toContain("Measured by");
  });
});

describe("the section a role card's +N more leads to", () => {
  const classes = Array.from({ length: 15 }, (_, i) => ({ term_id: 100 + i, name: `c${i}` }));
  const asClass = { ...term, table_count: 1 };

  it("lists them all, opened and scrolled to by the link though it was left closed", async () => {
    lists.refers_to = classes;
    writeCollapsibleState("glossary-term.class-properties", { "class-properties": false });
    const scrolled = vi.spyOn(Element.prototype, "scrollIntoView");
    render(view(asClass), {
      initialEntries: ["/context/ontology?term=1&section=class-properties"],
    });
    const list = await screen.findByTestId("glossary-term-classes-refers-to");
    expect(within(list).getAllByRole("listitem")).toHaveLength(15);
    expect(screen.queryByTestId("glossary-term-classes-refers-to-more")).toBeNull();
    expect(scrolled.mock.contexts).toContain(screen.getByTestId("glossary-term-class-section"));
  });

  it("is not on a Concept's page", () => {
    render(view(term));
    expect(screen.queryByTestId("glossary-term-class-section")).toBeNull();
  });
});
