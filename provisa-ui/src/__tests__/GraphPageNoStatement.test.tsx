// Copyright (c) 2026 Kenneth Stott
// Canary: fe0b8157-049b-4d22-b8ac-8b2a612cd178
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2176, REQ-2376: a pill whose click makes no statement (the view draws nothing it could read)
// says why on the page and sends nothing; the next statement run takes the message away. The
// sidebar disables such a pill, so its clicks are made here through a stand-in for it.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { MemoryRouter } from "react-router-dom";
import "../i18n";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }],
    loading: false,
  }),
}));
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
vi.mock("../components/graph/GraphFrame", () => ({ GraphFrame: () => null }));
vi.mock("../components/graph/GraphSidebar", () => ({
  Sidebar: (p: {
    onLabelClick: (label: string) => void;
    onRelClick: (type: string) => void;
    onPropertyKeyClick: (key: string) => void;
  }) => (
    <>
      <button onClick={() => p.onLabelClick("*")}>all labels</button>
      <button onClick={() => p.onRelClick("*")}>all types</button>
      <button onClick={() => p.onRelClick("KNOWS")}>type</button>
      <button onClick={() => p.onPropertyKeyClick("since")}>key</button>
      <button onClick={() => p.onLabelClick("Draft")}>label</button>
    </>
  ),
}));

import { GraphPage } from "../pages/GraphPage";

const sent: string[] = [];

beforeEach(() => {
  localStorage.clear();
  sent.length = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const u = String(url);
      if (u.startsWith("/data/cypher") && init?.method === "POST") {
        sent.push((JSON.parse(String(init.body)) as { query: string }).query);
        return new Response(JSON.stringify({ results: [] }));
      }
      if (u.includes("/data/graph-schema"))
        return new Response(JSON.stringify({ node_labels: [], relationship_types: [] }));
      return new Response("{}");
    }),
  );
});

describe("a pill whose click makes no statement", () => {
  it.each([
    ["all labels", "*"],
    ["all types", "*"],
    ["type", "KNOWS"],
    ["key", "since"],
  ])("says why on the page: %s", async (button, name) => {
    render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/graph"]}>
          <GraphPage />
        </MemoryRouter>
      </MantineProvider>,
    );
    fireEvent.click(screen.getByText(button));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      `Nothing to run for ${name}: the selected domains hold nothing it reads without arguments.`,
    );
    expect(sent).toEqual([]);

    fireEvent.click(screen.getByText("label"));
    await waitFor(() => expect(sent).toEqual(["MATCH (n:Draft) RETURN n LIMIT 25"]));
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
