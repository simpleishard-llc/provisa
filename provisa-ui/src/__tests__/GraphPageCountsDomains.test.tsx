// Copyright (c) 2026 Kenneth Stott
// Canary: 74a03651-bc22-4616-abf1-c91633ff7ec2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2376: the graph-counts sweep is a listing, a wildcard. The explorer sends the navbar domain
// filter's selection with it, one ``domains=`` each, so it counts only those domains; with every
// domain checked it sends none.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import "../i18n";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "org_admin" },
    selectedRoles: [{ id: "org_admin" }],
    loading: false,
  }),
}));
const filter = {
  domains: ["finance", "pet_store", "shelter"],
  checkedDomains: new Set<string>(),
  domainsEnabled: true,
};
vi.mock("../context/DomainFilterContext", () => ({ useDomainFilter: () => filter }));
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

const SCHEMA = {
  node_labels: [{ table_label: "Customers", table_id: 1, properties: [], pk_columns: ["id"] }],
  relationship_types: [{ type: "BOUGHT", source: "Customers", target: "Customers" }],
};
const urls: string[] = [];

function renderPage() {
  render(
    <MantineProvider>
      <MemoryRouter initialEntries={["/graph"]}>
        <GraphPage />
      </MemoryRouter>
    </MantineProvider>,
  );
}

describe("the graph-counts sweep carries the domain filter", () => {
  beforeEach(() => {
    localStorage.clear();
    urls.length = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const u = String(url);
        if (u.startsWith("/data/graph-counts")) urls.push(u);
        const body = u.startsWith("/data/graph-schema")
          ? SCHEMA
          : u.startsWith("/data/graph-counts")
            ? { node_count: 0, rel_count: 0, label_counts: {}, rel_counts: {} }
            : u.startsWith("/data/cypher/session")
              ? { labels: [], types: [], statements: 0, empty: true }
              : {};
        return new Response(JSON.stringify(body), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      }),
    );
  });

  it("sends the selected domains, one domains= each", async () => {
    filter.checkedDomains = new Set(["pet_store", "shelter"]);
    renderPage();
    await waitFor(() => expect(urls.length).toBeGreaterThan(0));
    expect(urls[0]).toBe("/data/graph-counts?domains=pet_store&domains=shelter");
  });

  it("sends none when every domain is checked", async () => {
    filter.checkedDomains = new Set(["finance", "pet_store", "shelter"]);
    renderPage();
    await waitFor(() => expect(urls.length).toBeGreaterThan(0));
    expect(urls[0]).toBe("/data/graph-counts");
  });
});
