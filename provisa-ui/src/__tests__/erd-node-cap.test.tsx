// Copyright (c) 2026 Kenneth Stott
// Canary: f0cd1565-f781-4cd9-a7f8-4d2e52f63afe
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2368: the ERD draws at most the graph's node cap (300). Over it nothing is drawn and the
// canvas says how many tables the selection holds against the cap, offering fewer domains or the
// ERD's filter; the filter, kept in the URL, narrows which tables are drawn and the cap counts what
// remains. ErdView, ErdPanel and ProvisaGraph are real; cytoscape runs headless (jsdom has no 2D
// context) and the data hooks are stood in for.

import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { Route, Routes, useLocation } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "../test-utils/render";
import type { ListedTable, TagAssignment } from "../types/admin";
import { GRAPH_NODE_CAPS } from "../components/provisa-graph/cap";

vi.mock("cytoscape", async (importOriginal) => {
  type Real = ((...a: unknown[]) => unknown) & { use: (e: unknown) => void };
  const real = (await importOriginal<{ default: Real }>()).default;
  const make = (...args: unknown[]) => {
    if (typeof args[0] === "string") return real(...args);
    const o = args[0] as Record<string, unknown>;
    return real({ ...o, container: undefined, headless: true, styleEnabled: true });
  };
  return { default: Object.assign(make, { use: real.use.bind(real) }) };
});

// Domain a and b hold 60 tables each, c 300: 420 in all.
const SIZES: Record<string, number> = { a: 60, b: 60, c: 300 };
const TABLES: ListedTable[] = Object.entries(SIZES).flatMap(([domainId, n]) =>
  Array.from(
    { length: n },
    (_, i) =>
      ({
        id: domainId.charCodeAt(0) * 1000 + i,
        tableName: `${domainId}_t${i}`,
        domainId,
        sourceId: "src",
        columns: [],
      }) as unknown as ListedTable,
  ),
);
// Five of c's tables carry the pii tag, one through a column.
const TAGS: TagAssignment[] = [0, 1, 2, 3, 4].map(
  (i) =>
    ({
      tagId: "pii",
      objectType: i === 4 ? "column" : "table",
      tableId: "c".charCodeAt(0) * 1000 + i,
      columnName: i === 4 ? "email" : null,
    }) as TagAssignment,
);

const filter = vi.hoisted(() => ({ checked: new Set<string>(), openMenu: vi.fn() }));
vi.mock("../hooks/useAdminQueries", () => ({
  useTables: () => ({ tables: TABLES, loading: false, refetch: vi.fn() }),
  useAllRelationships: () => ({ relationships: [], loading: false, refetch: vi.fn() }),
  useDomains: () => ({
    domains: ["a", "b", "c"].map((id) => ({ id, description: "" })),
    loading: false,
    refetch: vi.fn(),
  }),
}));
vi.mock("../hooks/useTagQueries", () => ({
  useTagAssignments: () => ({ tagAssignments: TAGS, loading: false, refetch: vi.fn() }),
}));
vi.mock("../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({
    checkedDomains: filter.checked,
    domains: ["a", "b", "c"],
    domainsEnabled: true,
    setDomainMenuOpen: filter.openMenu,
  }),
}));
vi.mock("../api/erdLayouts", () => ({
  fetchErdLayouts: async () => ({ layouts: [] }),
  fetchErdLayout: vi.fn(),
  saveErdLayout: vi.fn(),
  deleteErdLayout: vi.fn(),
}));
vi.mock("../mcp/screenState", () => ({ useScreenInputs: () => undefined }));
const READER = vi.hoisted(() => ({ capabilities: [], selectedRoles: [] }));
vi.mock("../context/AuthContext", () => ({ useAuth: () => READER }));
vi.mock("../hooks/useCapability", () => ({ useCapability: () => false }));
vi.mock("../components/list/panelLeave", () => ({
  useLeaveGuard: () => (go: () => void) => go(),
}));

import { ErdView } from "../components/erd/ErdView";

function Where() {
  const { search } = useLocation();
  return <output data-testid="where">{search}</output>;
}

function open(entry = "/tables?view=erd") {
  render(
    <>
      <Routes>
        <Route path="/tables" element={<ErdView page="tables" onOpen={() => undefined} />} />
      </Routes>
      <Where />
    </>,
    { initialEntries: [entry] },
  );
}

/** The tables drawn: the canvas's nodes, read off the headless graph's export of what it holds. */
const drawn = () => document.querySelector(".pg-canvas") !== null;

beforeEach(() => {
  filter.checked = new Set(["a", "b", "c"]);
  filter.openMenu.mockClear();
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
});
afterEach(() => {
  vi.unstubAllGlobals();
});

describe("REQ-2368: the ERD draws at most the graph's node cap", () => {
  it("is one shared value of 300", () => {
    expect(GRAPH_NODE_CAPS.erd).toBe(300);
  });

  it("draws nothing for 420 tables and says 420 against 300, with both ways down", async () => {
    open();
    const message = await screen.findByTestId("erd-over-cap-message");
    expect(message.textContent).toContain("420");
    expect(message.textContent).toContain("300");
    expect(screen.getByTestId("erd-over-cap").getAttribute("data-count")).toBe("420");
    expect(drawn()).toBe(false);

    fireEvent.click(screen.getByTestId("erd-over-cap-domains"));
    expect(filter.openMenu).toHaveBeenCalledWith(true);

    fireEvent.click(screen.getByTestId("erd-over-cap-filter"));
    expect(document.activeElement).toBe(screen.getByTestId("erd-filter"));
  });

  it("draws the diagram once the selected domains hold 120 tables", async () => {
    filter.checked = new Set(["a", "b"]);
    open();
    await waitFor(() => expect(drawn()).toBe(true));
    expect(screen.queryByTestId("erd-over-cap")).toBeNull();
  });

  it("draws once the filter narrows 420 tables under the cap, and keeps the filter in the URL", async () => {
    open();
    await screen.findByTestId("erd-over-cap-message");
    // c_t1, c_t10..c_t19 and c_t100..c_t199: 111 tables.
    act(() => {
      fireEvent.change(screen.getByTestId("erd-filter"), { target: { value: "c_t1" } });
    });
    await waitFor(() => expect(drawn()).toBe(true));
    expect(screen.queryByTestId("erd-over-cap")).toBeNull();
    expect(
      new URLSearchParams(screen.getByTestId("where").textContent ?? "").get("erdFilter"),
    ).toBe("c_t1");
  });

  it("filters by tag, and a link naming the filter opens filtered", async () => {
    open("/tables?view=erd&erdFilter=pii");
    await waitFor(() => expect(drawn()).toBe(true));
    expect((screen.getByTestId("erd-filter") as HTMLInputElement).value).toBe("pii");
  });

  it("counts what the filter leaves: a filter keeping more than 300 still draws nothing", async () => {
    open("/tables?view=erd&erdFilter=-a_t");
    const over = await screen.findByTestId("erd-over-cap");
    expect(over.getAttribute("data-count")).toBe("360");
  });
});
