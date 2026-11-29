// Copyright (c) 2026 Kenneth Stott
// Canary: bd03207d-5e50-4e58-88e3-913d3a83277e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A tour step whose page read failed stops naming the read's error, instead of sitting on "Waiting
// for this page to finish loading" while its anchor never comes. A step whose anchor is drawn goes
// on though the page shows a read error.

import { describe, it, expect, vi } from "vitest";
import { render, screen, act, fireEvent } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { NamedDemoContext, type NamedDemo } from "../context/NamedDemoContext";

const t = (key: string) => key;
vi.mock("../hooks/useOrgHas", () => {
  const has = {
    sources: new Set(["crm"]),
    tables: new Set(["crm.customers"]),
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
  useAuth: () => ({ loading: false, capabilities: ["source_registration", "table_registration"] }),
}));

const { TourProvider, useTour } = await import("../tour/useTour");

const DEMO: NamedDemo = {
  name: "readerror",
  exampleQueries: [],
  tour: [
    {
      key: "readErrorSources",
      route: "/sources",
      capability: "source_registration",
      source: "crm",
    },
    {
      key: "readErrorTerrain",
      route: "/tables",
      capability: "table_registration",
      table: "crm.customers",
      open: "quality",
      graph: "terrain",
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

describe("a tour step on a page whose read failed", () => {
  it("goes on where its anchor is drawn, and stops at once naming the error where it is not", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(
      <MantineProvider>
        <MemoryRouter>
          <NamedDemoContext.Provider value={DEMO}>
            <TourProvider>
              <Launcher />
              <table>
                <tbody>
                  <tr data-testid="sources-row-crm" />
                </tbody>
              </table>
              {/* Shown from the start: the first step's anchor is drawn, so it goes on. */}
              <div data-page-read-error="">fetch tables failed (403)</div>
            </TourProvider>
          </NamedDemoContext.Provider>
        </MemoryRouter>
      </MantineProvider>,
    );
    fireEvent.click(screen.getByText("launch"));
    expect(await screen.findByText("tour.steps.readErrorSources.title")).toBeInTheDocument();
    fireEvent.click(document.querySelector<HTMLElement>(".driver-popover-next-btn")!);
    // Well inside the anchor's window (ANCHOR_WAIT_MS): the step did not wait it out.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(
      screen.getByText("fetch tables failed (403)", { selector: ".tour-status-message" }),
    ).toBeInTheDocument();
    expect(screen.queryByText("tour.status.waiting")).toBeNull();
    expect(screen.getByText("tour.status.skip")).toBeInTheDocument();
    vi.useRealTimers();
  });
});
