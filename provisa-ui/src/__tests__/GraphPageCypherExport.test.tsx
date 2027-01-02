// Copyright (c) 2026 Kenneth Stott
// Canary: 1dacd8c5-fb88-4999-a44c-b2ac368bd7bb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Each tab offers its own language's exports: the Cypher tab's is the Neo4j export, never the
// SPARQL tab's RDF and SPARQL results.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import "../i18n";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ role: { id: "all" }, selectedRoles: [{ id: "all" }], loading: false }),
}));
// One Set for every render, as the provider's state is: a new one each render re-runs every
// effect that depends on it, and one whose answer re-renders the page then runs without end.
const checkedDomains = vi.hoisted(() => new Set<string>());
vi.mock("../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({
    checkedDomains,
    domains: [],
    domainsEnabled: true,
    domainsPending: false,
  }),
}));
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useRelationships: () => ({ relationships: [], refetch: vi.fn() }),
  useAllRelationships: () => ({ relationships: [], refetch: vi.fn() }),
  useUpsertRelationship: () => ({ upsertRelationship: vi.fn() }),
  useTables: () => ({ tables: [], loading: false }),
}));
vi.mock("../components/graph/GraphCanvas", () => ({ GraphCanvas: () => null }));
vi.mock("../components/graph/Neo4jExportModal", () => ({
  Neo4jExportModal: ({ queries }: { queries: { query: string }[] }) => (
    <div data-testid="neo4j-export-modal">{queries.map((q) => q.query).join(" | ")}</div>
  ),
}));

import { GraphPage } from "../pages/GraphPage";
import { graphStateOf } from "../components/graph/graph-persistence";

const json = (body: unknown) =>
  new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });

describe("the Cypher tab's export", () => {
  beforeEach(() => {
    localStorage.clear();
    graphStateOf("cypher").frames = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        String(url).includes("/data/graph-schema")
          ? json({ node_labels: [], relationship_types: [] })
          : json({}),
      ),
    );
  });

  it("is the Neo4j export", async () => {
    render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/graph"]}>
          <GraphPage />
        </MemoryRouter>
      </MantineProvider>,
    );
    const tab = screen.getByTestId("graph-sidebar-tab-export");
    expect(tab).toHaveAttribute("aria-label", "Export to Neo4j");
    fireEvent.click(tab);
    expect(await screen.findByTestId("neo4j-export-modal")).toBeInTheDocument();
    expect(screen.queryByTestId("sparql-export-modal")).toBeNull();
  });

  it("offers each query a frame answered, each of its statements apart", async () => {
    const answered = { nodes: new Map(), edges: new Map(), rows: [], columns: [] };
    const done = { ...answered, status: "done" as const };
    graphStateOf("cypher").frames = [
      {
        ...done,
        id: "2",
        query: "Q1; Q2",
        statementIndex: 0,
        statements: [
          { ...done, query: "Q1" },
          { ...answered, status: "error", query: "Q2" },
        ],
      },
      { ...answered, id: "3", query: "Q3", status: "error" },
      { ...done, id: "4", query: "Q4" },
    ];
    render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/graph"]}>
          <GraphPage />
        </MemoryRouter>
      </MantineProvider>,
    );
    fireEvent.click(screen.getByTestId("graph-sidebar-tab-export"));
    expect(await screen.findByTestId("neo4j-export-modal")).toHaveTextContent("Q1 | Q4");
  });
});
