// Copyright (c) 2026 Kenneth Stott
// Canary: 3c7e1a95-4b2d-4f68-8e01-b9d5c2a7f463
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2433: a statement from Polly's answer, put in the SQL editor: Insert at cursor puts it in at
// the editor's cursor and runs nothing; Open in SQL editor opens one that does not parse exactly as
// written, in a new tab.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, renderHook, screen, waitFor } from "@testing-library/react";
import { useNavigate } from "react-router-dom";
import { renderWithProviders } from "../test-utils/render";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ role: { id: "org_admin" }, selectedRoles: [{ id: "org_admin" }] }),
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
const runSqlEach = vi.hoisted(() => vi.fn());
vi.mock("../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/admin")>()),
  runSqlEach,
}));
vi.mock("../hooks/useCapability", () => ({ useCapability: () => true }));
vi.mock("../hooks/useAdminQueries", () => ({
  useRoles: () => ({ roles: [{ id: "org_admin" }] }),
  useDomains: () => ({ domains: [] }),
  useTables: () => ({ tables: [], refetch: vi.fn() }),
  useRelationships: () => ({ relationships: [], refetch: vi.fn() }),
  useMetrics: () => ({ metrics: [] }),
  useRegisterTable: () => ({ registerTable: vi.fn() }),
  useUpdateTable: () => ({ updateTable: vi.fn() }),
}));

import { EditorView } from "@codemirror/view";
import { SqlPage } from "../pages/SqlPage";
import { tabSqlKey } from "../pages/sql/types";
import { storageKey as scopedKey } from "../lib/browserStorage";
import { useEditorInserter } from "../lib/editorInsert";

// CodeMirror measures text with Range.getClientRects, which jsdom does not implement.
Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
Range.prototype.getBoundingClientRect = () => new DOMRect();

/** The SQL each open tab holds, as the page persists it. */
function tabSql(): string[] {
  return Object.keys(localStorage)
    .filter((k) => k.startsWith(scopedKey(tabSqlKey(""))))
    .map((k) => localStorage.getItem(k) ?? "");
}

const UNPARSEABLE = "SELECT * FROM sales.orders WHERE region = {{region}}";

function Polly() {
  const navigate = useNavigate();
  return (
    <button onClick={() => navigate("/sql", { state: { sql: UNPARSEABLE, autoRun: false } })}>
      polly
    </button>
  );
}

describe("SqlPage — a statement from Polly's answer (REQ-2433)", () => {
  beforeEach(() => {
    localStorage.clear();
    runSqlEach.mockReset();
  });

  it("Insert at cursor puts it in at the editor's cursor and runs nothing", async () => {
    renderWithProviders(<SqlPage />, { initialEntries: ["/sql"] });
    await screen.findAllByText(/Query 1/);
    const content = await waitFor(() => {
      const el = document.querySelector(".cm-content");
      expect(el).not.toBeNull();
      return el as HTMLElement;
    });
    const view = EditorView.findFromDOM(content)!;
    act(() => {
      view.dispatch({
        changes: { from: 0, to: view.state.doc.length, insert: "SELECT  FROM sales.orders" },
        selection: { anchor: 7 },
      });
    });
    const { result } = renderHook(() => useEditorInserter("/sql"));
    expect(result.current).not.toBeNull();
    act(() => result.current!("id, total"));
    expect(view.state.doc.toString()).toBe("SELECT id, total FROM sales.orders");
    expect(view.state.selection.main.head).toBe(16);
    expect(runSqlEach).not.toHaveBeenCalled();
  });

  it("a statement that does not parse opens as written, in a new tab, not run", async () => {
    renderWithProviders(
      <>
        <Polly />
        <SqlPage />
      </>,
      { initialEntries: ["/sql"] },
    );
    await screen.findAllByText(/Query 1/);
    act(() => screen.getByText("polly").click());
    await waitFor(() => expect(screen.getAllByText(/Query 2/).length).toBeGreaterThan(0));
    await waitFor(() => expect(tabSql()).toContain(UNPARSEABLE));
    expect(runSqlEach).not.toHaveBeenCalled();
  });
});
