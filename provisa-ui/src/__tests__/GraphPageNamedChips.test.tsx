// Copyright (c) 2026 Kenneth Stott
// Canary: 8117a4cb-8e7f-40a2-abac-4aea96ef1efa
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2376 (amended 2026-12-03, GENERATED QUERIES HAVE NO WILDCARDS): the Graph page's * chips and
// a property key's chip run a query naming each label and relationship type the view draws, never
// MATCH (n), ()-->() or ()-[r]-().

import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import "../i18n";

const ONE = { role: { id: "org_admin" }, selectedRoles: [{ id: "org_admin" }], loading: false };
vi.mock("../context/AuthContext", () => ({ useAuth: () => ONE }));
// One selection for every render, as the real context keeps it: the counts are read again when it
// changes.
const NONE = vi.hoisted(() => new Set<string>());
vi.mock("../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({ checkedDomains: NONE }),
}));
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useRelationships: () => ({ relationships: [], refetch: vi.fn() }),
  useAllRelationships: () => ({ relationships: [], refetch: vi.fn() }),
  useUpsertRelationship: () => ({ upsertRelationship: vi.fn() }),
  useTables: () => ({ tables: [], loading: false }),
}));
vi.mock("../components/graph/GraphCanvas", () => ({ GraphCanvas: () => null }));
vi.mock("../components/graph/Neo4jExportModal", () => ({ Neo4jExportModal: () => null }));

import { GraphPage } from "../pages/GraphPage";
import { graphStateOf } from "../components/graph/graph-persistence";

const SCHEMA = {
  node_labels: [
    { table_label: "Customers", table_id: 1, properties: ["id", "name"], pk_columns: ["id"] },
    { table_label: "Orders", table_id: 2, properties: ["id", "total"], pk_columns: ["id"] },
  ],
  relationship_types: [
    { type: "BOUGHT", source: "Customers", target: "Orders", properties: [] },
    { type: "REFERRED", source: "Customers", target: "Customers", properties: [] },
  ],
};

const ok = (body: unknown) =>
  new Response(JSON.stringify(body), {
    status: 200,
    headers: { "content-type": "application/json" },
  });

const sent: string[] = [];

function serve() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const at = String(url);
      if (at.includes("/data/graph-counts"))
        return ok({ node_count: 2, rel_count: 2, label_counts: {}, rel_counts: {} });
      if (at.includes("/data/graph-schema")) return ok(SCHEMA);
      if (at.includes("/data/cypher/session"))
        return ok({ labels: [], types: [], statements: 0, empty: true });
      if (at.startsWith("/data/cypher") && init?.method === "POST") {
        const { query } = JSON.parse(String(init.body)) as { query: string };
        sent.push(query);
        return ok({
          results: [{ statement: query, status: 200, body: { columns: [], rows: [] } }],
        });
      }
      return ok({});
    }),
  );
}

function renderPage() {
  render(
    <MantineProvider>
      <MemoryRouter initialEntries={["/graph"]}>
        <GraphPage />
      </MemoryRouter>
    </MantineProvider>,
  );
}

const WILDCARD = /\(\s*\w*\s*\)|-\[\s*\w*\s*\]-|-->|<--/;

describe("GraphPage's sidebar chips name every label and type (REQ-2376)", () => {
  beforeEach(() => {
    localStorage.clear();
    // The page keeps its frames across mounts: each test starts with none.
    graphStateOf("cypher").frames = [];
    sent.length = 0;
    serve();
  });

  it("* labels runs one MATCH per label the view draws", async () => {
    renderPage();
    fireEvent.click(await screen.findByTestId("graph-all-nodes"));
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toBe(
      "MATCH (n:Customers) RETURN n LIMIT 25\nUNION ALL\nMATCH (n:Orders) RETURN n LIMIT 25",
    );
  });

  it("* relationships runs one MATCH per relationship, its type and ends named", async () => {
    renderPage();
    fireEvent.click(await screen.findByTestId("graph-all-rels"));
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toBe(
      "MATCH p=(:Customers)-[:BOUGHT]->(:Orders) RETURN p LIMIT 25\nUNION ALL\n" +
        "MATCH p=(:Customers)-[:REFERRED]->(:Customers) RETURN p LIMIT 25",
    );
    expect(sent[0]).not.toMatch(WILDCARD);
  });

  it("a type's chip names the ends of its relationships and returns them", async () => {
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "BOUGHT" }));
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toBe("MATCH (a:Customers)-[r:BOUGHT]->(b:Orders) RETURN a, r, b LIMIT 25");
  });
});
