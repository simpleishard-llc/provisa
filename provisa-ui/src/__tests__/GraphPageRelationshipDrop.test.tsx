// Copyright (c) 2026 Kenneth Stott
// Canary: a1f60c47-52be-4d3b-8e19-c4b7093d6e25
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2135: a relationship pill dragged from the sidebar onto a Cypher frame edits the frame's query
// and runs it.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter, useNavigate } from "react-router-dom";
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
import { GraphPage } from "../pages/GraphPage";
import { graphStateOf } from "../components/graph/graph-persistence";

const FIRST = "MATCH (p:Person) RETURN p LIMIT 25";
const json = (body: unknown) =>
  new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });
const NODE = {
  domain_label: null,
  domain_id: null,
  system_domain: false,
  properties: ["id"],
  pk_columns: ["id"],
  id_column: "id",
  native_filter_columns: [],
  property_types: {},
};
const SCHEMA = {
  node_labels: [
    { ...NODE, label: "Person", table_label: "Person", table_id: 1 },
    { ...NODE, label: "Company", table_label: "Company", table_id: 2 },
  ],
  relationship_types: [
    { type: "WORKS_AT", source: "Person", target: "Company", properties: [], join: "w" },
  ],
};

const COUNTS = { node_count: 0, rel_count: 0, label_counts: {}, rel_counts: {} };

function Run() {
  const navigate = useNavigate();
  return <button onClick={() => navigate("/graph", { state: { query: FIRST } })}>run</button>;
}

describe("a relationship pill dropped on a Cypher frame", () => {
  const asked: string[] = [];
  beforeEach(() => {
    localStorage.clear();
    graphStateOf("cypher").frames = [];
    asked.length = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (String(url).includes("/data/cypher")) {
          asked.push((JSON.parse(String(init?.body)) as { query: string }).query);
          const body = { rows: [], columns: ["p"] };
          return json({ results: [{ statement: "s", status: 200, body }] });
        }
        if (String(url).includes("/data/graph-schema")) return json(SCHEMA);
        return json(String(url).includes("/data/graph-counts") ? COUNTS : {});
      }),
    );
  });

  it("runs the frame's query with the relationship of its node in a part of its own", async () => {
    render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/graph"]}>
          <Run />
          <GraphPage />
        </MemoryRouter>
      </MantineProvider>,
    );
    fireEvent.click(screen.getByText("run"));
    await waitFor(() => expect(asked).toEqual([FIRST]));
    const pill = await screen.findByRole("button", { name: "WORKS_AT" });
    expect(pill).toHaveAttribute("draggable", "true");
    const carried: Record<string, string> = {};
    const dataTransfer = {
      setData: (type: string, value: string) => (carried[type] = value),
      getData: (type: string) => carried[type] ?? "",
      get types() {
        return Object.keys(carried);
      },
    };
    fireEvent.dragStart(pill, { dataTransfer });
    fireEvent.drop(document.querySelector(".gf-frame") as HTMLElement, { dataTransfer });
    await waitFor(() => expect(asked).toHaveLength(2));
    expect(asked[1]).toBe(
      [
        "MATCH (p:Person)",
        "RETURN p, null AS rWORKSAT, null AS mWORKSAT",
        "LIMIT 25",
        "UNION ALL",
        "MATCH (p:Person)",
        "WITH *",
        "LIMIT 25",
        "MATCH (p)-[rWORKSAT:WORKS_AT]-(mWORKSAT:Company)",
        "RETURN p, rWORKSAT, mWORKSAT",
        "LIMIT 25",
      ].join("\n"),
    );
  });
});
