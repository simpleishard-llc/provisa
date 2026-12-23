// Copyright (c) 2026 Kenneth Stott
// Canary: 4d6d8943-15e5-454e-b217-5128cf958891
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2376 (amended 2026-12-23): a query opened on the GraphQL page from somewhere else (Open as
// query on the ontology map) is read under a schema that holds what it names, and a typed name
// outside the selected domains is marked as that, not as an error.

import React from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { Notifications } from "@mantine/notifications";
import { buildSchema, introspectionFromSchema } from "graphql";

interface Mark {
  severity: number;
  message: string;
  startLineNumber: number;
  startColumn: number;
  endColumn: number;
}
/** The editor's marks by who made them, as Monaco keeps them: setting any tells every listener. */
const marked = vi.hoisted(() => ({
  held: new Map<string, unknown[]>(),
  listeners: new Set<(uris: unknown[]) => void>(),
}));
const MODEL = vi.hoisted(() => ({
  uri: "inmemory://operation.graphql",
  isDisposed: () => false,
  getPositionAt: (offset: number) => ({ lineNumber: 1, column: offset + 1 }),
}));
vi.mock("monaco-editor", async (importOriginal) => {
  const stub = await importOriginal<{ editor: object }>();
  return {
    ...stub,
    MarkerSeverity: { Info: 2, Error: 8 },
    Range: {
      fromPositions: (from: { column: number }, to: { column: number }) => ({
        startLineNumber: 1,
        startColumn: from.column,
        endLineNumber: 1,
        endColumn: to.column,
        containsPosition: (p: { column: number }) =>
          p.column >= from.column && p.column <= to.column,
      }),
    },
    editor: {
      ...stub.editor,
      getModelMarkers: ({ owner }: { owner: string }) => marked.held.get(owner) ?? [],
      setModelMarkers: (_model: unknown, owner: string, marks: unknown[]) => {
        marked.held.set(owner, marks);
        for (const l of [...marked.listeners]) l([MODEL.uri]);
      },
      onDidChangeMarkers: (l: (uris: unknown[]) => void) => {
        marked.listeners.add(l);
        return { dispose: () => marked.listeners.delete(l) };
      },
    },
  };
});

const editor = vi.hoisted(() => ({ tab: "" }));
vi.mock("graphiql", () => {
  const Part = ({ children }: { children?: React.ReactNode }) =>
    React.createElement("div", null, children);
  return { GraphiQL: Object.assign(Part, { Footer: Part, Toolbar: Part, Logo: Part }) };
});
vi.mock("@graphiql/react", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@graphiql/react")>()),
  useGraphiQL: (() => {
    const queryEditor = { getModel: () => MODEL, setValue: () => undefined };
    return (selector: (s: Record<string, unknown>) => unknown) =>
      selector({
        queryEditor,
        onPrettifyQuery: async (q: string) => q,
        schema: null,
        tabs: [{ title: "Query", query: editor.tab }],
        activeTabIndex: 0,
      });
  })(),
  useGraphiQLActions: () => ({ addTab: vi.fn(), updateActiveTabValues: vi.fn(), run: vi.fn() }),
}));
const ROLE = vi.hoisted(() => ({ id: "org_admin", domain_access: ["*"] }));
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ role: ROLE, actingRoles: "org_admin", selectedRoles: [ROLE] }),
}));
vi.mock("../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/admin")>()),
  fetchSettings: () => Promise.resolve({ naming: { use_domains: true } }),
}));
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
}));
vi.mock("../lib/engineWake", () => ({ prewarmEngine: () => undefined }));
vi.mock("../plugins/table-view", () => ({ ResponseTableOverlay: () => null }));
vi.mock("../plugins/headers-quick-insert", () => ({ HeadersQuickInsert: () => null }));

import "../i18n";
import { DomainFilterProvider } from "../context/DomainFilterContext";
import { QueryPage } from "../pages/QueryPage";

const QUERY = "query Ontology { _terms: on_terms { id } }";
const WHOLE = introspectionFromSchema(
  buildSchema(
    "type Query { orders: [Orders] on_terms: [ON_Terms] } type Orders { id: Int } type ON_Terms { id: Int }",
  ),
);

let version = 0;
let asked: string[];

function open(state: unknown) {
  return render(
    <MantineProvider>
      <Notifications />
      <MemoryRouter initialEntries={[{ pathname: "/query", state }]}>
        <DomainFilterProvider>
          <QueryPage />
        </DomainFilterProvider>
      </MemoryRouter>
    </MantineProvider>,
  );
}

beforeEach(() => {
  localStorage.clear();
  editor.tab = "";
  marked.held.clear();
  asked = [];
  version += 1;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: string) => {
      const url = String(input);
      const answer = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
      if (url === "/data/domains") return answer(["sales", "ontology"]);
      if (url === "/data/schema-version") return answer({ version: `pushed-${version}` });
      if (url === "/data/graph-schema")
        return answer({
          root_fields: [
            { domain_id: "sales", table_name: "orders", graphql_field: "orders" },
            { domain_id: "ontology", table_name: "_terms", graphql_field: "on_terms" },
          ],
          commands: [],
        });
      if (url.startsWith("/data/introspection")) {
        asked.push(decodeURIComponent(url));
        return answer({ data: WHOLE });
      }
      return answer({});
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

describe("the GraphQL page and the domain selection", () => {
  it("reads a handed query under a schema with its domains, and Undo takes them out", async () => {
    open({ query: QUERY });
    await waitFor(() => expect(asked).toContain("/data/introspection?domain=ontology,sales"));
    expect(await screen.findByTestId("domains-brought")).toHaveTextContent("ontology");
    act(() => screen.getByTestId("domains-brought-undo").click());
    await waitFor(() => expect(asked[asked.length - 1]).toBe("/data/introspection?domain=sales"));
  });

  it("marks a typed name as outside the selection, naming its domain, and not as an error", async () => {
    editor.tab = "{ on_terms { id } nothing }";
    const error = (word: string): Mark => {
      const at = editor.tab.indexOf(word) + 1;
      return {
        severity: 8,
        message: `Cannot query field "${word}" on type "Query".`,
        startLineNumber: 1,
        startColumn: at,
        endColumn: at + word.length,
      };
    };
    const marks = () =>
      ([...marked.held.values()].flat() as Mark[])
        .map((m) => [
          m.severity === 8 ? "error" : "info",
          editor.tab.slice(m.startColumn - 1, m.endColumn - 1),
        ])
        .sort();
    const service = () => {
      marked.held.set("graphql", [error("on_terms"), error("nothing")]);
      for (const l of [...marked.listeners]) l([MODEL.uri]);
    };
    service();
    open(null);
    await screen.findByTestId("outside-domain-ontology");
    const expected = [
      ["error", "nothing"],
      ["info", "on_terms"],
    ];
    await waitFor(() => expect(marks()).toEqual(expected));
    // The language service marks again at each change of the text or the schema.
    act(service);
    expect(marks()).toEqual(expected);
    // Typed, it changes no selection.
    expect(asked).not.toContain("/data/introspection?domain=ontology,sales");
    expect(screen.queryByTestId("domains-brought")).toBeNull();
    act(() => screen.getByTestId("outside-domain-add-ontology").click());
    await waitFor(() => expect(asked).toContain("/data/introspection?domain=ontology,sales"));
  });
});
