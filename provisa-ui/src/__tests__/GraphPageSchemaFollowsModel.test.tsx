// Copyright (c) 2026 Kenneth Stott
// Canary: 5c1e9a47-2b8d-4f63-9e0a-7d4b1c3f8a26
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The graph page's schema follows the model it was read from. The maintainer's report: after a
// relationship's Cypher alias changed (TREATED_BY to TREATED_BY_TEST), a query by the new alias
// answered, but the Cypher page's relationship types still said TREATED_BY until a reload. The
// page reads /data/graph-schema again each time the model changes (onModelReread), and a result
// names a relationship by the type its query answered with.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, useNavigate } from "react-router-dom";
import "../i18n";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ role: { id: "all" }, selectedRoles: [{ id: "all" }], loading: false }),
}));
// One Set for every render, as the provider's state is (see GraphPageFrameAnswer.test.tsx).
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
// The Apollo client tells its listeners when the model changed (a write ended, the schema version
// advanced); the test is that write.
const modelListeners = vi.hoisted(() => new Set<() => void>());
vi.mock("../apolloClient", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../apolloClient")>()),
  onModelReread: (listener: () => void) => {
    modelListeners.add(listener);
    return () => {
      modelListeners.delete(listener);
    };
  },
}));
vi.mock("../components/graph/GraphCanvas", () => ({
  GraphCanvas: () => null,
  GraphCutNote: () => null,
}));
vi.mock("../components/graph/Neo4jExportModal", () => ({ Neo4jExportModal: () => null }));

import { GraphPage } from "../pages/GraphPage";
import { graphStateOf } from "../components/graph/graph-persistence";

const graphState = graphStateOf("cypher");
const QUERY = "MATCH (p:Patients)-[r:TREATED_BY_TEST]->(d:Doctors) RETURN p, r, d LIMIT 25";

const json = (body: unknown) =>
  new Response(JSON.stringify(body), {
    status: 200,
    headers: { "content-type": "application/json" },
  });

// The relationship's alias as the server's model holds it.
let alias = "TREATED_BY";

const node = (id: number, label: string) => ({
  id,
  identity: id,
  label,
  tableLabel: label,
  labels: [label],
  properties: { id },
});

function serve() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const u = String(url);
      if (u.includes("/data/graph-schema"))
        return json({
          node_labels: [],
          relationship_types: [
            {
              type: alias,
              source: "Patients",
              target: "Doctors",
              join: "",
              constant_source: false,
            },
          ],
        });
      if (u.includes("/data/cypher")) {
        const p = node(1, "Patients");
        const d = node(2, "Doctors");
        const r = {
          identity: "r1",
          start: 1,
          end: 2,
          type: alias,
          properties: {},
          startNode: p,
          endNode: d,
        };
        return json({
          results: [
            {
              statement: QUERY,
              status: 200,
              body: {
                columns: ["p", "r", "d"],
                rows: [{ p, r, d }],
                graph_columns: { p: "node", r: "relationship", d: "node" },
              },
            },
          ],
        });
      }
      if (u.includes("/data/graph-counts"))
        return json({ node_count: 2, rel_count: 1, label_counts: {}, rel_counts: {} });
      return json({});
    }),
  );
}

function Run() {
  const navigate = useNavigate();
  return <button onClick={() => navigate("/graph", { state: { query: QUERY } })}>run</button>;
}

const relTypes = () => [...document.querySelectorAll(".graph-rel-badge")].map((b) => b.textContent);

describe("the graph page's schema after a model change", () => {
  beforeEach(() => {
    localStorage.clear();
    graphState.frames = [];
    modelListeners.clear();
    alias = "TREATED_BY";
  });

  it("lists the relationship's new alias, and a result names the type it answered with", async () => {
    serve();
    render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/graph"]}>
          <Run />
          <GraphPage />
        </MemoryRouter>
      </MantineProvider>,
    );
    await waitFor(() => expect(relTypes()).toEqual(["TREATED_BY"]));

    // The alias is changed (on the relationships page, or this page's inspector): the write ends.
    alias = "TREATED_BY_TEST";
    act(() => modelListeners.forEach((listener) => listener()));

    await waitFor(() => expect(relTypes()).toEqual(["TREATED_BY_TEST"]));

    fireEvent.click(screen.getByText("run"));
    expect(await screen.findByTestId("overview-pill-type-TREATED_BY_TEST")).toBeInTheDocument();
    expect(screen.queryByTestId("overview-pill-type-TREATED_BY")).toBeNull();
  });
});
