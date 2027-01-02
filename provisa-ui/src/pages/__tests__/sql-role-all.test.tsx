// Copyright (c) 2026 Kenneth Stott
// Canary: 7c2e9b48-3a5d-4f16-b8e0-9d4c1a67e2f5
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/**
 * REQ-1620 in the SQL Explorer: under the app-wide "Role: All" the picker seeds to the whole
 * active set and a run sends it comma-separated in X-Provisa-Role, the way Cypher and GraphQL do.
 * Seeding the first role by id (analyst in the demo) had the server refuse the run with V003 for
 * columns the union can see.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, within } from "../../test-utils/render";
import userEvent from "@testing-library/user-event";
import { Fragment } from "react";

const navigateTo = vi.fn();
// What another page, or a demo's tour, hands this one.
const nav = vi.hoisted(() => ({ location: {} as Record<string, unknown> }));
vi.mock("react-router-dom", () => ({
  MemoryRouter: ({ children }: { children: React.ReactNode }) => <Fragment>{children}</Fragment>,
  useSearchParams: () => [new URLSearchParams(), vi.fn()],
  useNavigate: () => navigateTo,
  useLocation: () => nav.location,
}));
import { MemoryRouter } from "react-router-dom";

const idbStore = new Map<string, unknown>();
vi.mock("idb-keyval", () => ({
  get: vi.fn(async (k: string) => idbStore.get(k)),
  set: vi.fn(async (k: string, v: unknown) => void idbStore.set(k, v)),
  del: vi.fn(async (k: string) => void idbStore.delete(k)),
}));
vi.mock("@uiw/react-codemirror", () => ({
  default: ({ value, onChange }: { value: string; onChange?: (v: string) => void }) => (
    <textarea data-testid="sql-editor" value={value} onChange={(e) => onChange?.(e.target.value)} />
  ),
}));
vi.mock("@codemirror/lang-sql", () => ({ sql: () => [], PostgreSQL: {} }));
vi.mock("../../components/semanticSql", () => ({ semanticSql: () => [], SemanticSQL: {} }));
vi.mock("@codemirror/theme-one-dark", () => ({ oneDark: [] }));
vi.mock("@codemirror/view", () => ({
  EditorView: { lineWrapping: [], decorations: { of: () => [] }, domEventHandlers: () => [] },
}));
// One Set for every render, as the provider's state is: a new one each render re-runs every
// effect that depends on it, and one whose answer re-renders the page then runs without end.
const checkedDomains = vi.hoisted(() => new Set<string>());
vi.mock("../../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({
    checkedDomains,
    domains: [],
    domainsEnabled: true,
    domainsPending: false,
  }),
}));

const analyst = { id: "analyst", capabilities: [], domain_access: ["*"] };
const orgAdmin = { id: "org_admin", capabilities: [], domain_access: ["*"] };
// "Role: All": the context exposes the first role as `role` and the whole set as selectedRoles.
const all = { role: analyst, selectedRoles: [analyst, orgAdmin] };
const auth = vi.hoisted(() => ({ now: {} as Record<string, unknown> }));
vi.mock("../../context/AuthContext", () => ({ useAuth: () => auth.now }));
const fetchQueryChoices = vi.hoisted(() => vi.fn(async (_role: string) => ["api", "sql_cypher"]));
vi.mock("../../api/queryChoices", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/queryChoices")>()),
  fetchQueryChoices,
}));
vi.mock("../../hooks/useCapability", () => ({
  useCapability: () => true,
}));

// The page runs a batch answered one result per statement, split as the server splits it.
const runSql = vi.fn().mockResolvedValue({
  answers: [
    { statement: "SELECT 1", columns: ["id"], column_types: null, rows: [{ id: 1 }], warnings: [] },
  ],
});
const ROLES = [{ id: "analyst" }, { id: "org_admin" }];
const listed = vi.hoisted(() => ({ roles: [] as { id: string }[] }));
const registerTable = vi.fn().mockResolvedValue({ success: true, message: "View created (id=7)" });
vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  runSqlEach: (...a: unknown[]) => runSql(...a),
  splitSql: async (sql: string) => [sql],
}));
vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useRoles: () => ({ roles: listed.roles, loading: false, refetch: vi.fn() }),
  useDomains: () => ({
    domains: [{ id: "pet-store", description: "Pet store" }],
    loading: false,
    refetch: vi.fn(),
  }),
  useTables: () => ({ tables: [], loading: false, refetch: vi.fn() }),
  useRelationships: () => ({ relationships: [], loading: false, refetch: vi.fn() }),
  useRegisterTable: () => ({
    registerTable: (...a: unknown[]) => registerTable(...a),
    loading: false,
  }),
  useUpdateTable: () => ({ updateTable: vi.fn(), loading: false }),
}));

import { SqlPage } from "../SqlPage";

describe("SQL Explorer under Role: All (REQ-1620)", () => {
  beforeEach(() => {
    localStorage.clear();
    idbStore.clear();
    nav.location = { state: null, pathname: "/sql", search: "", hash: "", key: "x" };
    vi.clearAllMocks();
    auth.now = all;
    listed.roles = ROLES;
  });

  // REQ-2076: a role the caller does not hold, named in a request, is a recorded security event.
  // The tour of a demo sandbox, whose visitor is no org_admin, was refused on every SQL page.
  const page = () => (
    <MemoryRouter>
      <SqlPage />
    </MemoryRouter>
  );
  const asked = () => [...new Set(fetchQueryChoices.mock.calls.map(([role]) => role))];

  it("asks as the caller's own role while the list of roles is still out", async () => {
    auth.now = { role: analyst, selectedRoles: [analyst] };
    listed.roles = [];
    const { rerender } = render(page());
    await waitFor(() => expect(fetchQueryChoices).toHaveBeenCalled());
    listed.roles = ROLES;
    rerender(page());
    await waitFor(() => expect(screen.getByTestId("sql-role")).toHaveValue("analyst"));
    expect(asked()).toEqual(["analyst"]);
  });

  it("asks as no role until the caller's own is known", async () => {
    auth.now = { role: null, selectedRoles: [] };
    listed.roles = [];
    const { rerender } = render(page());
    expect(asked()).toEqual([]);
    auth.now = all;
    listed.roles = ROLES;
    rerender(page());
    await waitFor(() => expect(screen.getByTestId("sql-role")).toHaveValue("All"));
    expect(asked()).toEqual(["analyst,org_admin"]);
  });

  it("seeds the picker to the whole active set and runs with it", async () => {
    render(
      <MemoryRouter>
        <SqlPage />
      </MemoryRouter>,
    );
    await waitFor(() => expect(screen.getByTestId("sql-role")).toHaveValue("All"));
    const editor = screen.getByTestId("sql-editor") as HTMLTextAreaElement;
    await userEvent.clear(editor);
    await userEvent.type(editor, "SELECT 1");
    await userEvent.click(screen.getByTestId("sql-run"));
    await waitFor(() => expect(runSql).toHaveBeenCalled());
    expect(runSql.mock.calls[0][1]).toBe("analyst,org_admin");
  });

  it("a new view's default visibleTo is the role ids, never the picker's All entry", async () => {
    render(
      <MemoryRouter>
        <SqlPage />
      </MemoryRouter>,
    );
    await waitFor(() => expect(screen.getByTestId("sql-role")).toHaveValue("All"));
    const editor = screen.getByTestId("sql-editor") as HTMLTextAreaElement;
    await userEvent.clear(editor);
    await userEvent.type(editor, "SELECT 1 AS id");
    await userEvent.click(screen.getByTestId("sql-run"));
    await waitFor(() => expect(runSql).toHaveBeenCalled());
    await userEvent.click(await screen.findByTestId("sql-open-view-modal"));
    await userEvent.type(await screen.findByTestId("view-alias-input"), "e2e_mv_a");
    // Mantine Select portals its listbox; jsdom applies no layout so it reads as hidden.
    const combobox = screen.getByTestId("view-domain-select");
    await userEvent.click(combobox);
    // The dropdown mounts after the click resolves; under a loaded suite run aria-controls is not
    // yet set when the click returns, so wait for it rather than reading it once.
    const listbox = await waitFor(() => {
      const id = combobox.getAttribute("aria-controls");
      const el = id ? document.getElementById(id) : null;
      if (!el) throw new Error("no listbox for the domain select");
      return el;
    });
    await userEvent.click(
      await within(listbox).findByRole("option", { name: /pet-store/, hidden: true }),
    );
    await userEvent.click(screen.getByTestId("save-view-button"));
    // REQ-2109: the view is handed to the Views page, where its settings follow and Save registers it.
    await waitFor(() =>
      expect(navigateTo).toHaveBeenCalledWith(
        "/views",
        expect.objectContaining({ state: expect.anything() }),
      ),
    );
    const sent = navigateTo.mock.calls.at(-1)![1] as {
      state: { createView: { input: { columns: { visibleTo: unknown }[] } } };
    };
    expect(sent.state.createView.input.columns[0].visibleTo).toEqual(["analyst", "org_admin"]);
    expect(registerTable).not.toHaveBeenCalled();
  });

  it("marks only the whole set as All, never a set of roles handed to it", async () => {
    // REQ-2010: a tour's "every role" step picks the entry marked "all" after another step handed
    // over a set (reviewer,region__eu); that set is a comma-separated list too.
    nav.location = { ...nav.location, state: { role: "analyst,region__eu" } };
    render(
      <MemoryRouter>
        <SqlPage />
      </MemoryRouter>,
    );
    const picker = screen.getByTestId("sql-role");
    await waitFor(() => expect(picker).toHaveValue("analyst + region__eu"));
    await userEvent.click(picker);
    await waitFor(() =>
      expect(document.querySelector('[data-sql-role-option="all"]')).not.toBeNull(),
    );
    const marked = document.querySelectorAll<HTMLElement>('[data-sql-role-option="all"]');
    expect([...marked].map((m) => m.textContent)).toEqual(["All"]);
    await userEvent.click(marked[0]);
    await waitFor(() => expect(picker).toHaveValue("All"));
  });
});
