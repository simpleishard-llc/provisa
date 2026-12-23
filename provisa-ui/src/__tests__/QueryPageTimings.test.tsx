// Copyright (c) 2026 Kenneth Stott
// Canary: 5a714c5a-f8d0-457f-8a9a-c7fb8e6f881b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2441: the GraphQL explorer's toolbar shows a run's time in its parts: the browser's round
// trip, labelled as such, and the server's own prep, query, audit and stats times for that
// request, which come with its answer (extensions.timings), Query Stats on or off. An answer the
// server gave without them is its bug, said as an error, never shown as a partial time.
//
// GraphiQL is stood in for as in QueryPageStopQuery.test.tsx.

import React from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import "../i18n";

interface StoreState {
  isFetching: boolean;
  subscription: { unsubscribe: () => void } | null;
  queryId: number;
  response: string;
  [k: string]: unknown;
}

const graphiql = vi.hoisted(() => {
  const listeners = new Set<() => void>();
  const responseEditor = { setValue: (v: string) => graphiql.set({ response: v }) };
  const queryEditor = { setValue: () => undefined, getValue: () => "{ orders { id } }" };
  const g = {
    state: {} as StoreState,
    fetcher: null as null | ((p: unknown, o: unknown) => unknown),
    reset() {
      g.state = {
        isFetching: false,
        subscription: null,
        queryId: 0,
        response: "",
        queryEditor,
        responseEditor,
        schema: null,
        tabs: [{ title: "Query", query: "{ orders { id } }" }],
        activeTabIndex: 0,
      };
    },
    set(part: Partial<StoreState>) {
      g.state = { ...g.state, ...part };
      listeners.forEach((l) => l());
    },
    subscribe(l: () => void) {
      listeners.add(l);
      return () => listeners.delete(l);
    },
    actions: {
      addTab: () => undefined,
      updateActiveTabValues: () => undefined,
      stop() {
        g.state.subscription?.unsubscribe();
        g.set({ isFetching: false, subscription: null });
      },
      async run() {
        if (g.state.subscription) {
          g.actions.stop();
          return;
        }
        const id = g.state.queryId + 1;
        g.set({ queryId: id, response: "", isFetching: true });
        const show = (result: unknown) => {
          if (id !== g.state.queryId) return;
          g.set({ isFetching: false, response: JSON.stringify(result) });
        };
        try {
          const value = (await g.fetcher!({ query: "{ orders { id } }" }, { headers: {} })) as
            AsyncIterable<unknown> | unknown;
          if (value && typeof value === "object" && Symbol.asyncIterator in value) {
            const iterable = value as AsyncIterable<unknown>;
            g.set({
              subscription: { unsubscribe: () => void iterable[Symbol.asyncIterator]().return?.() },
            });
            for await (const result of iterable) show(result);
            g.set({ isFetching: false, subscription: null });
          } else show(value);
        } catch (error) {
          g.set({ isFetching: false, response: `error: ${String(error)}`, subscription: null });
        }
      },
    },
  };
  g.reset();
  return g;
});

vi.mock("graphiql", () => {
  const GraphiQL = ({
    children,
    fetcher,
  }: {
    children?: React.ReactNode;
    fetcher: (p: unknown, o: unknown) => unknown;
  }) => {
    React.useEffect(() => {
      graphiql.fetcher = fetcher;
    }, [fetcher]);
    const state = React.useSyncExternalStore(graphiql.subscribe, () => graphiql.state);
    return (
      <div>
        {!(state.isFetching || state.subscription) && (
          <button className="graphiql-execute-button" onClick={() => void graphiql.actions.run()}>
            execute
          </button>
        )}
        {state.isFetching && <span data-testid="graphiql-fetching" />}
        <pre data-testid="graphiql-response">{state.response}</pre>
        {children}
      </div>
    );
  };
  const Part = ({ children }: { children?: React.ReactNode }) => <div>{children}</div>;
  const Toolbar = ({
    children,
  }: {
    children?: React.ReactNode | ((p: Record<string, React.ReactNode>) => React.ReactNode);
  }) => (
    <div>
      {typeof children === "function"
        ? children({ prettify: null, merge: null, copy: null })
        : children}
    </div>
  );
  GraphiQL.Footer = Part;
  GraphiQL.Toolbar = Toolbar;
  GraphiQL.Logo = Part;
  return { GraphiQL };
});
vi.mock("@graphiql/react", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@graphiql/react")>()),
  useGraphiQL: (selector: (s: StoreState) => unknown) =>
    React.useSyncExternalStore(graphiql.subscribe, () => selector(graphiql.state)),
  useGraphiQLActions: () => graphiql.actions,
}));
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ role: { id: "org_admin" }, selectedRoles: [{ id: "org_admin" }] }),
}));
// One Set for every render, as the provider's state is: a new one each render would re-run the
// page's introspection effect on every render, and its answer re-renders the page, without end.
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
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
}));
vi.mock("../lib/engineWake", () => ({ prewarmEngine: () => undefined }));
vi.mock("../plugins/table-view", () => ({ ResponseTableOverlay: () => null }));
vi.mock("../plugins/headers-quick-insert", () => ({ HeadersQuickInsert: () => null }));

import { MantineProvider } from "@mantine/core";
import { QueryPage } from "../pages/QueryPage";

const json = (body: unknown) =>
  new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });

const TIMINGS = { prep_ms: 1.25, query_ms: 42.04, audit_ms: 0.31, stats_ms: 0 };

function answering(document: unknown, status = 200) {
  const asked: Headers[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (String(url).endsWith("/data/graphql") && init?.method === "POST") {
        asked.push(new Headers(init.headers));
        return new Response(JSON.stringify(document), {
          status,
          headers: { "content-type": "application/json" },
        });
      }
      return json({});
    }),
  );
  return asked;
}

async function run() {
  render(
    <MantineProvider>
      <MemoryRouter initialEntries={["/query"]}>
        <QueryPage />
      </MemoryRouter>
    </MantineProvider>,
  );
  fireEvent.click(await screen.findByText("execute"));
  await waitFor(() => expect(screen.queryByTestId("graphiql-fetching")).toBeNull());
}

describe("a GraphQL run's time in the explorer's toolbar", () => {
  beforeEach(() => {
    localStorage.clear();
    graphiql.reset();
  });

  it("shows the round trip and the server's prep, query, audit and stats times", async () => {
    answering({ data: { orders: [{ id: 1 }] }, extensions: { timings: TIMINGS } });
    await run();
    const timings = await screen.findByTestId("query-timings");
    expect(within(timings).getByTestId("query-round-trip")).toHaveTextContent(
      /^Round trip \d+ ms$/,
    );
    expect(within(timings).getByTestId("query-server-timings")).toHaveTextContent(
      "Server: prep 1.3 · query 42.0 · audit 0.3 · stats 0.0 ms",
    );
  });

  it("shows the server's times with Query Stats off, as the server sends them", async () => {
    const asked = answering({ data: { orders: [] }, extensions: { timings: TIMINGS } });
    await run();
    expect(asked[0].get("X-Provisa-Stats")).toBeNull();
    expect(await screen.findByTestId("query-server-timings")).toHaveTextContent("query 42.0");
  });

  it("says an answer without the server's times is wrong, and shows no partial time", async () => {
    answering({
      data: { orders: [] },
      extensions: { timings: { prep_ms: 1, query_ms: 2, audit_ms: 3 } },
    });
    await run();
    expect(screen.getByTestId("graphiql-response")).toHaveTextContent(/stats_ms timing/);
    expect(screen.queryByTestId("query-server-timings")).toBeNull();
  });

  it("shows a document's errors and the server's times, as it shows an answer's rows", async () => {
    answering({
      errors: [{ message: "Cannot query field 'nope'" }],
      extensions: { timings: TIMINGS },
    });
    await run();
    expect(screen.getByTestId("graphiql-response")).toHaveTextContent("Cannot query field 'nope'");
    expect(await screen.findByTestId("query-server-timings")).toHaveTextContent("prep 1.3");
  });

  it("shows the round trip alone for an error the server raised, which carries no times", async () => {
    answering({ detail: "No schema available for role" }, 400);
    await run();
    expect(await screen.findByTestId("query-round-trip")).toHaveTextContent(/^Round trip/);
    expect(screen.queryByTestId("query-server-timings")).toBeNull();
  });
});
