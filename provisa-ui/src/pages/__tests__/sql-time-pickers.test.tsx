// Copyright (c) 2026 Kenneth Stott
// Canary: 16f29906-853a-4640-8e83-f0ae7d2e90a8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1163, REQ-2401: the SQL explorer offers the time pickers its statement's relations take. An
// ontology table takes as_of alone, and a picked time is written into the statement as as_of.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../test-utils/render";
import { Fragment } from "react";

vi.mock("../../api/favorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/favorites")>()),
  fetchFavorites: vi.fn(async () => ({ favorites: [] })),
}));
vi.mock("react-router-dom", () => ({
  MemoryRouter: ({ children }: { children: React.ReactNode }) => <Fragment>{children}</Fragment>,
  useSearchParams: () => [new URLSearchParams(), vi.fn()],
  useNavigate: () => vi.fn(),
  useLocation: () => ({ state: null, pathname: "/sql", search: "", hash: "", key: "x" }),
}));
import { MemoryRouter } from "react-router-dom";

// Hoisted with the idb-keyval mock: apolloClient reads it at module load.
const idbStore = vi.hoisted(() => new Map<string, unknown>());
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
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ role: analyst, selectedRoles: [analyst] }),
}));
vi.mock("../../hooks/useCapability", () => ({ useCapability: () => true }));
const tables = vi.hoisted(() =>
  [
    { id: 1, domainId: "ontology", tableName: "_terms", timeTravel: "history" },
    { id: 2, domainId: "banking", tableName: "view_eod_totals", timeTravel: "bitemporal" },
  ].map((t) => ({
    sourceId: "src",
    schemaName: "public",
    alias: null,
    description: null,
    columns: [],
    implicitMeasures: [],
    implicitDimensions: [],
    ...t,
  })),
);
vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useRoles: () => ({ roles: [{ id: "analyst" }], loading: false, refetch: vi.fn() }),
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
  useTables: () => ({ tables, loading: false, refetch: vi.fn() }),
  useRelationships: () => ({ relationships: [], loading: false, refetch: vi.fn() }),
  useRegisterTable: () => ({ registerTable: vi.fn(), loading: false }),
  useUpdateTable: () => ({ updateTable: vi.fn(), loading: false }),
}));

import { SqlPage } from "../SqlPage";

async function editorHolding(text: string) {
  vi.stubGlobal(
    "fetch",
    vi.fn(
      async () =>
        new Response(JSON.stringify({ joins: [], choices: ["api", "sql_cypher"] }), {
          headers: { "content-type": "application/json" },
        }),
    ),
  );
  render(
    <MemoryRouter>
      <SqlPage />
    </MemoryRouter>,
  );
  const editor = await screen.findByTestId("sql-editor");
  fireEvent.change(editor, { target: { value: text } });
  await waitFor(() => expect(editor).toHaveValue(text));
  return editor;
}

describe("the SQL explorer's time pickers", () => {
  beforeEach(() => {
    localStorage.clear();
    idbStore.clear();
  });

  it("offer only as_of over an ontology table, and write it", async () => {
    const editor = await editorHolding('SELECT * FROM "ontology"."_terms"');
    expect(screen.queryByRole("button", { name: "As recorded at" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "As of" }));
    const days = await screen.findAllByRole("button", { name: /^15 / });
    fireEvent.click(days[0]);
    await waitFor(() =>
      expect((editor as HTMLTextAreaElement).value).toMatch(
        /^SELECT \* FROM "ontology"\."_terms"\(as_of => '\d{4}-\d{2}-15T[\d:]{8}'\)$/,
      ),
    );
    expect(screen.queryByRole("button", { name: "As recorded at" })).toBeNull();
  });

  it("offer both over a bitemporal one", async () => {
    await editorHolding('SELECT * FROM "banking"."view_eod_totals"');
    expect(screen.getByRole("button", { name: "As of" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "As recorded at" })).toBeInTheDocument();
  });
});
