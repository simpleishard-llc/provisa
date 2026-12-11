// Copyright (c) 2026 Kenneth Stott
// Canary: 4ee2a3e6-2a4f-4df6-a862-cb1a780b2575
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2376: the Cypher explorer sends the navbar domain filter's selection with each statement,
// one ``domains=`` each, so its wildcards reach only those domains; with every domain checked it
// sends none, and the role alone decides.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, useNavigate } from "react-router-dom";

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
vi.mock("../components/graph/GraphFrame", () => ({ GraphFrame: () => null }));
vi.mock("../components/graph/GraphSidebar", () => ({ Sidebar: () => null }));
vi.mock("../components/graph/Neo4jExportModal", () => ({ Neo4jExportModal: () => null }));

import { GraphPage } from "../pages/GraphPage";

const QUERY = "MATCH p = (t:Ontology:Terms {id: 29})-[*]-(n) RETURN p";
const urls: string[] = [];

function Run() {
  const navigate = useNavigate();
  return <button onClick={() => navigate("/graph", { state: { query: QUERY } })}>run</button>;
}

function renderPage() {
  render(
    <MantineProvider>
      <MemoryRouter initialEntries={["/graph"]}>
        <Run />
        <GraphPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  act(() => screen.getByText("run").click());
}

describe("the Cypher explorer's statements carry the domain filter", () => {
  beforeEach(() => {
    localStorage.clear();
    urls.length = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (String(url).startsWith("/data/cypher")) urls.push(String(url));
        const body = String(url).startsWith("/data/cypher") ? { results: [] } : {};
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
    await waitFor(() => expect(urls).toHaveLength(1));
    expect(urls[0]).toBe("/data/cypher?domains=pet_store&domains=shelter");
  });

  it("sends none when every domain is checked", async () => {
    filter.checkedDomains = new Set(["finance", "pet_store", "shelter"]);
    renderPage();
    await waitFor(() => expect(urls).toHaveLength(1));
    expect(urls[0]).toBe("/data/cypher");
  });
});
