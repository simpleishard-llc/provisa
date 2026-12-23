// Copyright (c) 2026 Kenneth Stott
// Canary: 87ed7032-a665-40aa-954f-ad35bd34f0b4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2052, REQ-2201: a tour step that acts (a find_terms step types an address, starts a scan and
// stops it) and cannot do one of its actions stops naming the action it could not do -- the
// element the screen never drew -- not as a page still loading.

import { describe, it, expect, vi } from "vitest";
import { render, screen, act, fireEvent } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { NamedDemoContext, type NamedDemo } from "../context/NamedDemoContext";
import { ANCHOR_WAIT_MS } from "../tour/waitForElement";
import { documentMark } from "../lib/documentMark";

const t = (key: string) => key;
vi.mock("../hooks/useOrgHas", () => {
  const has = {
    sources: new Set<string>(),
    tables: new Set<string>(),
    dataProducts: 0,
    pollyConfigured: false,
  };
  const read = () => Promise.resolve(has);
  return { useOrgHas: () => read };
});
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t }) }));
vi.mock("../pageChunks", () => ({ prefetchAllPageChunks: () => Promise.resolve() }));
vi.mock("../hooks/useAdminQueries", () => ({ useTourPrefetch: () => () => Promise.resolve() }));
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
  useAuth: () => ({ loading: false, capabilities: ["glossary_read"] }),
}));

const { TourProvider, useTour } = await import("../tour/useTour");

const RULE =
  "https://www.ecfr.gov/api/versioner/v1/full/2026-10-15/title-31.xml?part=1010&section=1010.311";

const DEMO: NamedDemo = {
  name: "actionstops",
  exampleQueries: [],
  tour: [
    {
      key: "actionStopsFindTerms",
      route: "/context/ontology",
      capability: "glossary_read",
      find_terms: RULE,
    },
  ],
  landing: null,
  notebook: [],
  orgFiles: [],
};

function Launcher() {
  const { startTour } = useTour();
  return (
    <button type="button" onClick={() => startTour()}>
      launch
    </button>
  );
}

describe("a tour step whose action cannot be done", () => {
  it("stops naming the element the screen never drew", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/context/ontology"]}>
          <NamedDemoContext.Provider value={DEMO}>
            <TourProvider>
              <Launcher />
              {/* Find terms open, but showing a scan's review: no address to type. */}
              <div data-testid="find-terms-dialog" />
            </TourProvider>
          </NamedDemoContext.Provider>
        </MemoryRouter>
      </MantineProvider>,
    );
    fireEvent.click(screen.getByText("launch"));
    // The tour starts, acts, and waits out the missing element's window (ANCHOR_WAIT_MS).
    for (let waited = 0; waited < ANCHOR_WAIT_MS + 10000; waited += 1000) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
    }
    expect(
      screen.getByText(/find-terms-mode-url/, { selector: ".tour-status-message" }),
    ).toBeInTheDocument();
    expect(screen.queryByText("tour.status.stuck")).toBeNull();
    vi.useRealTimers();
  });
});

// A step with no actions whose wait times out (a scan step's clickBefore, readySelector or anchor)
// stops naming the selector it waited on, so a walk that stops says which of the three never came.
const SCAN_DEMO: NamedDemo = {
  name: "scanstops",
  exampleQueries: [],
  tour: [
    {
      key: "scanStopsRuleTerms",
      route: "/context/ontology",
      capability: "glossary_read",
      scan: RULE,
    },
  ],
  landing: null,
  notebook: [],
  orgFiles: [],
};

describe("a tour step whose wait times out", () => {
  it("stops naming the selector it waited on", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/context/ontology"]}>
          <NamedDemoContext.Provider value={SCAN_DEMO}>
            <TourProvider>
              <Launcher />
              {/* Find terms open, its list of scans holding no done scan of the rule. */}
              <div data-testid="find-terms-dialog">
                <div data-testid="find-terms-scans" />
              </div>
            </TourProvider>
          </NamedDemoContext.Provider>
        </MemoryRouter>
      </MantineProvider>,
    );
    fireEvent.click(screen.getByText("launch"));
    for (let waited = 0; waited < ANCHOR_WAIT_MS + 10000; waited += 1000) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
      });
    }
    expect(screen.getByTestId("tour-status-waited-on")).toHaveTextContent(
      `[data-testid="find-terms-scans"] [data-scan-source="${documentMark(RULE)}"]` +
        `[data-scan-status="done"] [data-find-terms-open]`,
    );
    // The visitor's message stays the page's own: still working, or gone.
    expect(screen.getByText("tour.status.stuck")).toBeInTheDocument();
    vi.useRealTimers();
  });
});
