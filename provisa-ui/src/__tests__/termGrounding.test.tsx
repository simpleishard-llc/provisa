// Copyright (c) 2026 Kenneth Stott
// Canary: d8e1f5b6-313f-4577-8a22-e60a2695133e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2130 (class grounding): a term grounded in tables (the term editor's "Grounded in tables"),
// a table's "Rows are instances of <term>", and each term's role: Class, Property or Concept.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../test-utils/render";

const api = vi.hoisted(() => ({
  grounded: new Map<number, number[]>(),
  calls: [] as string[],
  refuse: null as string | null,
}));
const TABLES = [
  {
    table_id: 10,
    source_id: "erp",
    schema_name: "public",
    table_name: "customers",
    domain_id: "sales",
  },
  {
    table_id: 11,
    source_id: "erp",
    schema_name: "public",
    table_name: "orders",
    domain_id: "sales",
  },
];
// jsdom draws no canvas: the term page's ontology snippet is tested on its own (TermDag.test.tsx).
vi.mock("../components/graph3d/OntologyGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../components/graph3d/OntologyGraph")>()),
  OntologySnippet: () => null,
}));
vi.mock("../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/glossary")>()),
  listTermTables: async (termId: number) =>
    (api.grounded.get(termId) ?? []).map((id) => ({
      ...TABLES.find((t) => t.table_id === id),
      edge_kind: "class",
    })),
  groundTermTable: async (termId: number, tableId: number) => {
    api.calls.push(`ground ${termId} ${tableId}`);
    if (api.refuse) throw new Error(api.refuse);
    api.grounded.set(termId, [...(api.grounded.get(termId) ?? []), tableId]);
  },
  ungroundTermTable: async (termId: number, tableId: number) => {
    api.calls.push(`unground ${termId} ${tableId}`);
    api.grounded.set(
      termId,
      (api.grounded.get(termId) ?? []).filter((id) => id !== tableId),
    );
  },
  fetchClassProperties: async () => ({
    classes: [],
    properties: [],
    refers_to: [],
    referred_to_by: [],
  }),
  listGlossaryTerms: async () => [
    { id: 1, name: "Customer" },
    { id: 2, name: "Order" },
  ],
}));
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useTables: () => ({
    tables: TABLES.map((t) => ({
      id: t.table_id,
      domainId: t.domain_id,
      tableName: t.table_name,
      draft: false,
    })),
    loading: false,
  }),
}));
const auth = vi.hoisted(() => ({ capabilities: ["glossary_read", "glossary_rw"] as string[] }));
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ ...auth, actingRoles: "analyst" }),
}));
// The table's class term as the meta domain answers it: from the grounding above.
vi.mock("../api/metaGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/metaGraph")>()),
  metaReader: async () => ({ schema: null, roots: new Map() }),
  rootQuery: (_m: unknown, _n: string, _v: string, _s: unknown, where: { id: { eq: number } }) =>
    JSON.stringify(where.id.eq),
  dataGraphql: async (query: string) => {
    const tableId = Number(JSON.parse(query));
    const term = [...api.grounded.entries()].find(([, ids]) => ids.includes(tableId))?.[0];
    const names: Record<number, string> = { 1: "Customer", 2: "Order" };
    return {
      registered_tables: [
        { id: tableId, classTerm: term === undefined ? null : { id: term, name: names[term] } },
      ],
    };
  },
}));

import { GlossaryGroundedTables } from "../components/admin/GlossaryGroundedTables";
import { TableClassTerm } from "../pages/tables/TableClassTerm";
import { TermKindIcon, TermListBadges } from "../components/admin/TermRoleBadge";
import { termRole, type GlossaryTermSummary } from "../api/glossary";

beforeEach(() => {
  api.grounded = new Map();
  api.calls = [];
  api.refuse = null;
  auth.capabilities = ["glossary_read", "glossary_rw"];
});

const SUMMARY: GlossaryTermSummary = {
  id: 1,
  name: "Customer",
  definition: "One who buys.",
  calculation_method: null,
  is_abstract: false,
  deprecated: false,
  ref_count: 0,
  table_count: 0,
  identity_gap: false,
  related_to: 0,
  findings: 0,
  status: "approved",
  status_reason: null,
  status_by: null,
  retire_on: null,
  export_excluded: false,
  retired: false,
  grounding: "grounded",
  agent_visible: true,
  domains: [],
};

describe("a term's role", () => {
  it("is Class with a table, else Property with a column, else Concept", () => {
    expect(termRole({ table_count: 1, ref_count: 3 })).toBe("class");
    expect(termRole({ table_count: 0, ref_count: 2 })).toBe("property");
    expect(termRole({ table_count: 0, ref_count: 0 })).toBe("concept");
  });

  it("is badged on each term in the list", () => {
    render(<TermKindIcon term={{ ...SUMMARY, table_count: 1 }} />);
    expect(screen.getByTestId("glossary-role-1")).toHaveAccessibleName("Class");
    render(<TermKindIcon term={{ ...SUMMARY, id: 2, ref_count: 1 }} />);
    expect(screen.getByTestId("glossary-role-2")).toHaveAccessibleName("Property");
    render(<TermKindIcon term={{ ...SUMMARY, id: 3 }} />);
    expect(screen.getByTestId("glossary-role-3")).toHaveAccessibleName("Concept");
  });
});

describe("the term list's chips", () => {
  const carded = (word: string) => word === "Class" || word === "Property";
  const cases: [string, string, string, Record<string, unknown>, string][] = [
    ["glossary-role-1", "Class", "Box", { table_count: 1 }, "grape"],
    ["glossary-role-1", "Property", "Tag", { ref_count: 1 }, "blue"],
    ["glossary-role-1", "Concept", "Lightbulb", {}, "gray"],
    ["glossary-review-1", "To review", "Eye", { table_count: 2, findings: 1 }, "orange"],
  ];
  it.each(cases)(
    "%s %s renders the %s icon with its name and tip",
    async (id, word, icon, over, colour) => {
      const term = { ...SUMMARY, ...over } as typeof SUMMARY;
      render(
        <>
          <TermKindIcon term={term} />
          <TermListBadges term={term} />
        </>,
      );
      const chip = screen.getByTestId(id);
      expect(chip).toHaveAttribute("aria-label", word);
      expect(chip).toHaveTextContent("");
      expect(chip.querySelector("svg")).toHaveClass(
        `lucide-${icon.replace(/([a-z])([A-Z])/g, "$1-$2").toLowerCase()}`,
      );
      // A concept with no grounding is drawn red: it names no data.
      if (!(word === "Concept")) expect(chip.style.color).toContain(`-${colour}-6`);
      fireEvent.mouseEnter(chip);
      // REQ-2141: a Class's or Property's role opens a card; any other chip has the tip.
      const said = carded(word) ? `${id}-card` : null;
      expect(
        said ? await screen.findByTestId(said) : await screen.findByRole("tooltip"),
      ).toHaveTextContent(new RegExp(`^${word}`));
    },
  );
});

describe("a draft in the term list", () => {
  // REQ-1387 (amended 2026-12-07, COVERAGE STATES): draft status is shown only where it is sought
  // (the counts, the To review filter, the term's Status line); a list row carries no Draft badge.
  it("carries no Draft badge", () => {
    render(<TermListBadges term={{ ...SUMMARY, status: "draft" } as typeof SUMMARY} />);
    expect(screen.queryByTestId("glossary-status-1")).toBeNull();
  });

  it("keeps the word of a deprecated term", () => {
    render(<TermListBadges term={{ ...SUMMARY, status: "deprecated" } as typeof SUMMARY} />);
    expect(screen.getByTestId("glossary-status-1")).toBeInTheDocument();
  });
});

describe("a class whose tables are not all declared one entity", () => {
  it("is marked To review in the list when it has a finding", () => {
    render(<TermListBadges term={{ ...SUMMARY, table_count: 2, findings: 1 }} />);
    expect(screen.getByTestId("glossary-review-1")).toHaveAccessibleName("To review");
    render(<TermListBadges term={{ ...SUMMARY, id: 2, table_count: 2 }} />);
    expect(screen.queryByTestId("glossary-review-2")).toBeNull();
  });
});

describe("a term's Grounded in tables", () => {
  it("grounds and lets go of each table as it is chosen, and says so", async () => {
    const changed = vi.fn();
    render(<GlossaryGroundedTables termId={1} canEdit onChanged={changed} />);
    const select = await screen.findByTestId("glossary-grounded-tables-select");
    fireEvent.click(select);
    fireEvent.click(await screen.findByRole("option", { name: "sales.customers", hidden: true }));
    await waitFor(() => expect(api.calls).toEqual(["ground 1 10"]));
    expect(changed).toHaveBeenCalledTimes(1);
    await waitFor(() =>
      expect(screen.getByTestId("glossary-grounded-tables")).toHaveTextContent("sales.customers"),
    );
  });

  it("says why the server refused, and keeps what was grounded", async () => {
    api.refuse = "table orders has no primary key";
    const changed = vi.fn();
    render(<GlossaryGroundedTables termId={1} canEdit onChanged={changed} />);
    fireEvent.click(await screen.findByTestId("glossary-grounded-tables-select"));
    fireEvent.click(await screen.findByRole("option", { name: "sales.orders", hidden: true }));
    expect(await screen.findByTestId("glossary-grounded-tables-error")).toHaveTextContent(
      "table orders has no primary key",
    );
    expect(changed).not.toHaveBeenCalled();
  });

  it("is listed, not chosen, to a reader who may not curate", async () => {
    api.grounded.set(1, [10, 11]);
    render(<GlossaryGroundedTables termId={1} canEdit={false} onChanged={vi.fn()} />);
    expect(await screen.findByTestId("glossary-grounded-tables-list")).toHaveTextContent(
      "sales.customers class, sales.orders class",
    );
    expect(screen.queryByTestId("glossary-grounded-tables-select")).toBeNull();
  });
});

describe("a table's Rows are instances of", () => {
  it("is read-only and linked to its term, even to one who may curate; none says so", async () => {
    api.grounded.set(1, [10]);
    render(<TableClassTerm tableId={10} />);
    expect(await screen.findByTestId("table-class-term-link")).toHaveAttribute(
      "href",
      "/context/ontology?term=1",
    );
    expect(screen.getByTestId("table-class-term-link")).toHaveTextContent("Customer");
    render(<TableClassTerm tableId={11} />);
    expect(await screen.findByTestId("table-class-term-none")).toHaveTextContent("No term");
    expect(within(document.body).queryByTestId("table-class-term-select")).toBeNull();
    expect(api.calls).toEqual([]);
  });

  it("is read the same by one who may not curate", async () => {
    auth.capabilities = ["glossary_read"];
    api.grounded.set(1, [10]);
    render(<TableClassTerm tableId={10} />);
    expect(await screen.findByTestId("table-class-term-link")).toHaveAttribute(
      "href",
      "/context/ontology?term=1",
    );
  });
});
