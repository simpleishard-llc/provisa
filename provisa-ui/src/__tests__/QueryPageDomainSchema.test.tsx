// Copyright (c) 2026 Kenneth Stott
// Canary: 26f73e6c-ff41-4c1c-91df-9d0301c2d247
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The GraphQL explorer shows only the domains checked in the navbar's Domains filter. Its schema is
// the page's per-domain introspection (/data/introspection?domain=...), never one GraphiQL reads
// for itself: given no schema, GraphiQL introspects through the query fetcher, which answers with
// the role's whole schema. With only "entities" checked the per-domain fetch failed, and the
// explorer listed every domain beside the schema error (local-dev, 2026-12-19).

import React from "react";
import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { buildSchema, introspectionFromSchema, type GraphQLSchema } from "graphql";

/** The schema prop of each GraphiQL render, in order. */
const schemaProps: (GraphQLSchema | null | undefined)[] = [];

vi.mock("graphiql", () => {
  const GraphiQL = ({
    children,
    schema,
  }: {
    children?: React.ReactNode;
    schema?: GraphQLSchema | null;
  }) => {
    schemaProps.push(schema);
    return React.createElement("div", null, children);
  };
  const Part = ({ children }: { children?: React.ReactNode }) =>
    React.createElement("div", null, children);
  GraphiQL.Footer = Part;
  GraphiQL.Toolbar = Part;
  GraphiQL.Logo = Part;
  return { GraphiQL };
});
vi.mock("@graphiql/react", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@graphiql/react")>()),
  useGraphiQL: (selector: (s: Record<string, unknown>) => unknown) =>
    selector({
      queryEditor: null,
      schema: null,
      tabs: [{ title: "Query", query: "" }],
      activeTabIndex: 0,
    }),
  useGraphiQLActions: () => ({ addTab: vi.fn(), updateActiveTabValues: vi.fn(), run: vi.fn() }),
}));
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "org_admin" },
    actingRoles: "org_admin",
    selectedRoles: [{ id: "org_admin" }],
  }),
}));
vi.mock("../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({ checkedDomains: CHECKED }),
}));
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
}));
vi.mock("../lib/engineWake", () => ({ prewarmEngine: () => undefined }));
vi.mock("../plugins/table-view", () => ({ ResponseTableOverlay: () => null }));
vi.mock("../plugins/headers-quick-insert", () => ({ HeadersQuickInsert: () => null }));

import { MantineProvider } from "@mantine/core";
import { QueryPage } from "../pages/QueryPage";

let CHECKED = new Set(["entities"]);

const ENTITIES = introspectionFromSchema(buildSchema("type Query { e__pet: Int }"));

let introspectionUrls: string[] = [];
// Each test its own schema version: the page keeps an introspected schema for the page load.
let version = 0;
let answer: () => Response;

function renderPage() {
  return render(
    <MantineProvider>
      <MemoryRouter initialEntries={["/query"]}>
        <QueryPage />
      </MemoryRouter>
    </MantineProvider>,
  );
}

describe("QueryPage — the explorer's schema is the checked domains'", () => {
  beforeEach(() => {
    schemaProps.length = 0;
    introspectionUrls = [];
    CHECKED = new Set(["entities"]);
    version += 1;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (String(url).startsWith("/data/schema-version")) {
          return new Response(JSON.stringify({ version: `v-domain-schema-${version}` }), {
            status: 200,
          });
        }
        if (String(url).startsWith("/data/introspection")) {
          introspectionUrls.push(String(url));
          return answer();
        }
        return new Response("{}", { status: 200 });
      }),
    );
  });
  afterEach(() => vi.restoreAllMocks());

  it("asks for the checked domains and gives GraphiQL that schema alone", async () => {
    answer = () => new Response(JSON.stringify({ data: ENTITIES }), { status: 200 });
    renderPage();
    await waitFor(() => expect(introspectionUrls).toEqual(["/data/introspection?domain=entities"]));
    await waitFor(() => {
      const last = schemaProps[schemaProps.length - 1];
      expect(last && Object.keys(last.getQueryType()!.getFields())).toEqual(["e__pet"]);
    });
    // Never undefined: GraphiQL would introspect the role's whole schema through the fetcher.
    expect(schemaProps.every((s) => s !== undefined)).toBe(true);
  });

  it("gives GraphiQL no schema, not its own introspection, when the domain schema fails", async () => {
    answer = () =>
      new Response(JSON.stringify({ detail: "Internal server error", type: "KeyError" }), {
        status: 500,
      });
    renderPage();
    await screen.findByText(/schemaError/i);
    expect(schemaProps.length).toBeGreaterThan(0);
    expect(schemaProps.every((s) => s === null)).toBe(true);
  });

  it("asks for the role's whole schema, with no domain, when no domain is checked", async () => {
    CHECKED = new Set();
    answer = () => new Response(JSON.stringify({ data: ENTITIES }), { status: 200 });
    renderPage();
    await waitFor(() => expect(introspectionUrls).toEqual(["/data/introspection"]));
    await waitFor(() => expect(schemaProps[schemaProps.length - 1]).toBeTruthy());
    expect(schemaProps.every((s) => s !== undefined)).toBe(true);
  });
});
