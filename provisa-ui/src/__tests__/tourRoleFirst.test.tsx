// Copyright (c) 2026 Kenneth Stott
// Canary: 9a9e1596-ddde-4e89-8e4c-3e9487c78904
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A demo step that names a role and what to run: the role is picked as the step opens, on the
// step's page, and what the step names then runs as it, so no step announces a role over an empty
// editor.

import { useEffect, useState, type ReactNode } from "react";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, act, fireEvent, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes, useLocation } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { useNavPayload } from "../hooks/useNavPayload";
import { demoTourSteps } from "../tour/demoTour";
import { NamedDemoContext } from "../context/NamedDemoContext";
import { GraphPage } from "../pages/GraphPage";

vi.mock("../hooks/useOrgHas", () => {
  const read = () =>
    Promise.resolve({
      sources: new Set<string>(),
      tables: new Set<string>(),
      dataProducts: 0,
      pollyConfigured: true,
    });
  return { useOrgHas: () => read };
});
// One value across renders: a new `t`, or new rights, re-runs the tour's step.
const stable = vi.hoisted(() => ({
  t: (key: string) => key,
  auth: {
    loading: false,
    capabilities: ["query_development"],
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }],
    actingRoles: "analyst",
  },
}));
vi.mock("react-i18next", async (importOriginal) => ({
  // The app's i18n, which the explorer's frames read a refusal through, starts with the library's.
  ...(await importOriginal<typeof import("react-i18next")>()),
  useTranslation: () => ({ t: stable.t }),
}));
vi.mock("../pageChunks", () => ({ prefetchAllPageChunks: () => Promise.resolve() }));
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useTourPrefetch: () => () => Promise.resolve(),
  // What the Cypher explorer reads besides its statements' answers.
  useRelationships: () => ({ relationships: [], refetch: () => {} }),
  useAllRelationships: () => ({ relationships: [], refetch: () => {} }),
  useUpsertRelationship: () => ({ upsertRelationship: () => {} }),
  useTables: () => ({ tables: [], loading: false }),
  useCompileQuery: () => ({ compileQuery: () => {} }),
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
// A Cypher frame as far as a step reaches it: the statement it ran and whether it has answered.
vi.mock("../components/graph/GraphFrame", () => ({
  GraphFrame: ({ frame }: { frame: { query: string; status: string } }) => (
    <div className="gf-frame" data-testid="cypher-frame" data-status={frame.status}>
      {frame.query}
    </div>
  ),
}));
vi.mock("../components/graph/GraphSidebar", () => ({ Sidebar: () => null }));
vi.mock("../components/graph/Neo4jExportModal", () => ({ Neo4jExportModal: () => null }));
vi.mock("../context/pollyState", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../context/pollyState")>()),
  usePolly: () => ({
    open: false,
    checkingConfig: false,
    unconfiguredReason: null,
    setUnconfiguredReason: () => {},
    openPolly: () => Promise.resolve(),
    closePolly: () => {},
    showExchange: () => {},
    shownExchange: null,
  }),
}));
vi.mock("../context/AuthContext", () => ({
  useAuth: () => stable.auth,
}));

const { TourProvider, useTour } = await import("../tour/useTour");

const EXAMPLES = [{ name: "first", query: "{ first }" }];

function Launcher() {
  const { startTour } = useTour();
  return (
    <button type="button" onClick={() => startTour()}>
      launch
    </button>
  );
}

/** The SQL explorer as far as the step reaches it: its run-as picker and its results. */
function Explorer({ log }: { log: string[] }) {
  const [open, setOpen] = useState(false);
  useNavPayload<{ sql?: string }>((payload) => {
    if (payload.sql) log.push(`run ${payload.sql}`);
  });
  return (
    <>
      <button
        type="button"
        data-testid="sql-role"
        onClick={() => {
          log.push("open");
          setOpen(!open);
        }}
      >
        run as
      </button>
      {open && (
        <button
          type="button"
          data-sql-role-option="analyst"
          onClick={() => {
            log.push("pick analyst");
            setOpen(false);
          }}
        >
          analyst
        </button>
      )}
      <table className="sql-results-table">
        <tbody>
          <tr>
            <td>row</td>
          </tr>
        </tbody>
      </table>
    </>
  );
}

/** The routes, each location shown 150 ms after it is navigated to, as a navigation rendered as a
 *  transition can be. */
function Late({ children }: { children: ReactNode }) {
  const location = useLocation();
  const [held, setHeld] = useState(location);
  useEffect(() => {
    const timer = setTimeout(() => act(() => setHeld(location)), 150);
    return () => clearTimeout(timer);
  }, [location]);
  return <Routes location={held}>{children}</Routes>;
}

describe("a step's role, as the runner picks it", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
  });

  it("is picked once on the step's page, before its statement is handed over", async () => {
    const log: string[] = [];
    render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/sources"]}>
          <NamedDemoContext.Provider
            value={{
              name: "weblogs",
              exampleQueries: [],
              tour: [
                {
                  key: "s1",
                  route: "/sql",
                  capability: "query_development",
                  role: "analyst",
                  sql: "SELECT 1",
                },
              ],
              landing: null,
              notebook: [],
              orgFiles: [],
            }}
          >
            <TourProvider>
              <Launcher />
              <Routes>
                <Route path="/sql" element={<Explorer log={log} />} />
              </Routes>
            </TourProvider>
          </NamedDemoContext.Provider>
        </MemoryRouter>
      </MantineProvider>,
    );
    fireEvent.click(screen.getByText("launch"));
    await waitFor(() => expect(log).toContain("run SELECT 1"), { timeout: 8000 });
    // The step's page re-renders as it runs: the picker is opened, and the statement sent, once.
    await act(async () => new Promise((r) => setTimeout(r, 300)));
    expect(log).toEqual(["open", "pick analyst", "run SELECT 1"]);
  });
});

describe("a step's statement, handed to the explorer the step before is still on", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
  });

  it("is explained over its own answer, not the rows the step before left on screen", async () => {
    // The retail tour's access request, opened over the marketing audience's rows: the router
    // handed the statement over some frames later, and the card came up over a statement still
    // running. The explorer, once handed it, shows it running in a new tab until it answers.
    const later = (ms: number, then: () => void) => setTimeout(() => act(then), ms);
    function Explorer() {
      const [shown, setShown] = useState<string | null>(null);
      useNavPayload<{ sql?: string }>((payload) => {
        setShown(null);
        later(120, () => setShown(payload.sql!));
      });
      if (shown === null) return <div>running</div>;
      return (
        <table className="sql-results-table">
          <tbody>
            <tr>
              <td data-testid="answer">{shown}</td>
            </tr>
          </tbody>
        </table>
      );
    }
    render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/sources"]}>
          <NamedDemoContext.Provider
            value={{
              name: "weblogs",
              exampleQueries: [],
              tour: [
                { key: "s1", route: "/sql", capability: "query_development", sql: "SELECT 1" },
                { key: "s2", sql: "SELECT 2" },
              ],
              landing: null,
              notebook: [],
              orgFiles: [],
            }}
          >
            <TourProvider>
              <Launcher />
              <Late>
                <Route path="/sql" element={<Explorer />} />
              </Late>
            </TourProvider>
          </NamedDemoContext.Provider>
        </MemoryRouter>
      </MantineProvider>,
    );
    const title = () => document.querySelector(".driver-popover-title")?.textContent;
    fireEvent.click(screen.getByText("launch"));
    await waitFor(() => expect(title()).toBe("tour.steps.s1.title"), { timeout: 5000 });
    fireEvent.click(document.querySelector(".driver-popover-next-btn")!);
    let under: string | null | undefined;
    await waitFor(
      () => {
        expect(title()).toBe("tour.steps.s2.title");
        under = document.querySelector('[data-testid="answer"]')?.textContent;
      },
      { timeout: 5000, interval: 5 },
    );
    expect(under).toBe("SELECT 2");
  });
});

describe("a step's statement, handed to an explorer that has just opened", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
  });

  it("is explained over its own answer, not the kept rows the explorer shows before it takes it", async () => {
    // The retail tour's EU marketing audience: the step picks its role on the SQL explorer, just
    // opened on the tab an earlier step ran. That tab's kept rows come up a moment later, and the
    // router hands the statement over later still, as a navigation rendered as a transition can be.
    // The card came up over the kept rows, and then the statement ran.
    const later = (ms: number, then: () => void) => setTimeout(() => act(then), ms);
    function Explorer() {
      const [open, setOpen] = useState(false);
      // The active tab: its statement and the rows on screen for it.
      const [tab, setTab] = useState<{ sql: string; rows: string | null }>({
        sql: "SELECT 0",
        rows: null,
      });
      useEffect(() => {
        // The kept rows of the tab the explorer opened on, read after it opens; only that tab's.
        later(60, () =>
          setTab((cur) => (cur.sql === "SELECT 0" ? { ...cur, rows: cur.sql } : cur)),
        );
      }, []);
      useNavPayload<{ sql?: string }>((payload) => {
        setTab({ sql: payload.sql!, rows: null });
        later(200, () => setTab({ sql: payload.sql!, rows: payload.sql! }));
      });
      return (
        <>
          <button type="button" data-testid="sql-role" onClick={() => setOpen(!open)}>
            run as
          </button>
          {open && (
            <button type="button" data-sql-role-option="analyst" onClick={() => setOpen(false)}>
              analyst
            </button>
          )}
          {tab.rows === null ? (
            <div>running</div>
          ) : (
            <table className="sql-results-table">
              <tbody>
                <tr>
                  <td data-testid="answer">{tab.rows}</td>
                </tr>
              </tbody>
            </table>
          )}
        </>
      );
    }
    render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/sources"]}>
          <NamedDemoContext.Provider
            value={{
              name: "weblogs",
              exampleQueries: [],
              tour: [
                {
                  key: "s1",
                  route: "/sql",
                  capability: "query_development",
                  role: "analyst",
                  sql: "SELECT 1",
                },
              ],
              landing: null,
              notebook: [],
              orgFiles: [],
            }}
          >
            <TourProvider>
              <Launcher />
              <Late>
                <Route path="/sql" element={<Explorer />} />
              </Late>
            </TourProvider>
          </NamedDemoContext.Provider>
        </MemoryRouter>
      </MantineProvider>,
    );
    const title = () => document.querySelector(".driver-popover-title")?.textContent;
    fireEvent.click(screen.getByText("launch"));
    let under: string | null | undefined;
    await waitFor(
      () => {
        expect(title()).toBe("tour.steps.s1.title");
        under = document.querySelector('[data-testid="answer"]')?.textContent;
      },
      { timeout: 5000, interval: 5 },
    );
    expect(under).toBe("SELECT 1");
  });
});

describe("a Cypher step's statement, handed to the Cypher explorer the step before ran in", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
  });

  it("is waited on in its own frame, not the step before's answered one", async () => {
    // A Cypher step after a Cypher step: the explorer is taken the second statement while the
    // first one's frame, answered, is the one its status reads. The step waits on that status once
    // the explorer has taken the statement, so taken must already mean the old frame is not read.
    const FIRST = "MATCH (n:First) RETURN n";
    const SECOND = "MATCH (n:Second) RETURN n";
    // The second statement answers slowly.
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        const body = String(init?.body ?? "");
        if (String(url).includes("/data/cypher") && body.includes("Second")) {
          await new Promise((r) => setTimeout(r, 400));
        }
        return new Response(
          JSON.stringify({
            results: [
              {
                statement: "MATCH",
                status: 200,
                body: { columns: [], data: [], nodes: [], relationships: [] },
              },
            ],
          }),
          { status: 200, headers: { "content-type": "application/json" } },
        );
      }),
    );
    // What the explorer's status reads at the moment it says it has taken each hand-off.
    const statusWhenTaken: (string | null)[] = [];
    const onTaken = () =>
      statusWhenTaken.push(
        document.querySelector(".graph-stream")?.getAttribute("data-handoff-status") ?? null,
      );
    window.addEventListener("provisa:handoff-taken", onTaken);
    try {
      render(
        <MantineProvider>
          <MemoryRouter initialEntries={["/sources"]}>
            <NamedDemoContext.Provider
              value={{
                name: "weblogs",
                exampleQueries: [],
                tour: [
                  { key: "c1", route: "/graph", capability: "query_development", cypher: FIRST },
                  { key: "c2", cypher: SECOND },
                ],
                landing: null,
                notebook: [],
                orgFiles: [],
              }}
            >
              <TourProvider>
                <Launcher />
                <Routes>
                  <Route path="/graph" element={<GraphPage />} />
                </Routes>
              </TourProvider>
            </NamedDemoContext.Provider>
          </MemoryRouter>
        </MantineProvider>,
      );
      const title = () => document.querySelector(".driver-popover-title")?.textContent;
      fireEvent.click(screen.getByText("launch"));
      await waitFor(() => expect(title()).toBe("tour.steps.c1.title"), { timeout: 5000 });
      fireEvent.click(document.querySelector(".driver-popover-next-btn")!);
      let newest: Element | undefined;
      await waitFor(
        () => {
          expect(title()).toBe("tour.steps.c2.title");
          newest = screen.getAllByTestId("cypher-frame")[0];
        },
        { timeout: 5000, interval: 5 },
      );
      // The card comes up over the second statement's answer.
      expect(newest?.textContent).toBe(SECOND);
      expect(newest?.getAttribute("data-status")).toBe("done");
      // Neither hand-off was reported taken while an answered frame's status was still read.
      expect(statusWhenTaken).toHaveLength(2);
      expect(statusWhenTaken).not.toContain("done");
    } finally {
      window.removeEventListener("provisa:handoff-taken", onTaken);
      vi.unstubAllGlobals();
    }
  });
});

describe("a demo step naming a role and what to run", () => {
  it("a role beside what the step runs is picked as it opens, in the page's picker", () => {
    const [example, sql, mcp] = demoTourSteps(
      [
        {
          key: "e",
          route: "/query",
          capability: "query_development",
          role: "customer",
          example: EXAMPLES[0].name,
        },
        {
          key: "s",
          route: "/sql",
          capability: "query_development",
          role: "analyst",
          sql: "SELECT 1",
        },
        {
          key: "m",
          route: "/explore",
          capability: "query_development",
          role: "support_west",
          mcp: "Who ordered?",
        },
      ],
      EXAMPLES,
    );
    expect(example.chooseFirst).toEqual({
      open: '[data-testid="role-selector-trigger"]',
      option: '[data-role-option="customer"]',
    });
    expect(example.chooseOnNext).toBeUndefined();
    expect(example.openQuery).toEqual({ stateKey: "query", text: EXAMPLES[0].query });
    expect(example.element).toBe(".graphiql-response");
    // Shown once the query has answered, not over a query still running.
    expect(example.readySelector).toBe("[data-graphql-answered]");
    expect(sql.chooseFirst).toEqual({
      open: '[data-testid="sql-role"]',
      option: '[data-sql-role-option="analyst"]',
    });
    expect(sql.openQuery).toEqual({ stateKey: "sql", text: "SELECT 1" });
    expect(mcp.chooseFirst?.option).toBe('[data-role-option="support_west"]');
    expect(mcp.openQuery).toEqual({ stateKey: "mcpQuestion", text: "Who ordered?" });
    expect(mcp.element).toBe(".mcp-chat-wrap");
  });
});
