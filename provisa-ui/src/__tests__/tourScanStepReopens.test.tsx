// Copyright (c) 2026 Kenneth Stott
// Canary: e0b7f5b2-6681-414a-8b9b-c8970c88ecb7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2201: a scan step opens Find terms on its list of scans by the dialog's deep link. The step
// before it (a find_terms or scan step) closes the window as it is left, and the router commits
// that close as a transition: the window is still on the page, showing the step before's scan,
// when the scan step starts. A step that took the window on the page for the one it wants opened
// nothing, and waited out its window on a list that never came.

import { describe, it, expect, vi } from "vitest";
import { render, screen, act, fireEvent } from "@testing-library/react";
import { MemoryRouter, useSearchParams } from "react-router-dom";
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
const MARK = documentMark(RULE);

const DEMO: NamedDemo = {
  name: "scanreopens",
  exampleQueries: [],
  tour: [
    {
      key: "scanReopensRuleTerms",
      route: "/context/ontology",
      capability: "glossary_read",
      scan: RULE,
    },
  ],
  landing: null,
  notebook: [],
  orgFiles: [],
};

/** The glossary's Find terms as its deep link shows it: `?findTerms=open` the list of scans,
 *  `?findTerms=<id>` that scan's review. With no deep link, the window the step before left
 *  closing: still on the page, on that step's stopped scan. */
function FindTerms() {
  const [params, setParams] = useSearchParams();
  const shown = params.get("findTerms");
  if (shown === null) {
    return (
      <div data-testid="find-terms-dialog">
        <div data-testid="find-terms-queue" data-scan-source={MARK} data-scan-status="failed" />
      </div>
    );
  }
  if (shown === "open") {
    return (
      <div data-testid="find-terms-dialog">
        <table data-testid="find-terms-scans">
          <tbody>
            <tr data-scan-source={MARK} data-scan-status="done">
              <td>
                <button
                  type="button"
                  data-find-terms-open
                  onClick={() => setParams({ findTerms: "7" })}
                >
                  open
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    );
  }
  return (
    <div data-testid="find-terms-dialog">
      <div data-testid="find-terms-queue" data-scan-source={MARK} data-scan-status="done">
        <div data-testid="find-terms-draft-1">a draft</div>
      </div>
    </div>
  );
}

function Launcher() {
  const { startTour } = useTour();
  return (
    <button type="button" onClick={() => startTour()}>
      launch
    </button>
  );
}

describe("a scan step entered as the window the step before closed is still drawn", () => {
  it("opens Find terms on its list and anchors on the scan done ahead", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(
      <MantineProvider>
        <MemoryRouter initialEntries={["/context/ontology"]}>
          <NamedDemoContext.Provider value={DEMO}>
            <TourProvider>
              <Launcher />
              <FindTerms />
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
      if (document.querySelector(".driver-popover")) break;
    }
    expect(screen.queryByTestId("tour-status-waited-on")).toBeNull();
    expect(document.querySelector(".tour-status-message")).toBeNull();
    expect(screen.getByTestId("find-terms-draft-1")).toBeInTheDocument();
    expect(document.querySelector(".driver-popover-title")?.textContent).toBe(
      "tour.steps.scanReopensRuleTerms.title",
    );
    vi.useRealTimers();
  });
});
