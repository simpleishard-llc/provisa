// Copyright (c) 2026 Kenneth Stott
// Canary: 7b1a6a86-efea-479a-b382-674f2daf168c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A tour start whose read of what the org has fails is shown, not swallowed: the status overlay
// leaves "Starting the tour" for its stuck card, carrying the read's error, with Retry and Exit.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { MantineProvider } from "@mantine/core";
import { STANDARD_DEMO_ORG } from "../test-utils/tourOrg";

const t = (key: string, opts?: Record<string, unknown>) =>
  opts ? `${key} ${JSON.stringify(opts)}` : key;
vi.mock("react-i18next", () => ({ useTranslation: () => ({ t }) }));

const org = vi.hoisted(() => ({ read: null as unknown as () => Promise<unknown> }));
vi.mock("../hooks/useOrgHas", () => {
  // One function, as the hook's useCallback gives.
  const read = () => org.read();
  return { useOrgHas: () => read };
});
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
  }),
}));
vi.mock("../context/AuthContext", async () => {
  const { TOUR_STEPS } = await import("../tour/tourSteps");
  const capabilities = [
    ...new Set(TOUR_STEPS.flatMap((s) => (s.capability ? [s.capability] : []))),
  ];
  return { useAuth: () => ({ loading: false, capabilities }) };
});

const { TourProvider, useTour } = await import("../tour/useTour");

function Launcher() {
  const { startTour } = useTour();
  return (
    <button type="button" onClick={() => startTour()}>
      launch
    </button>
  );
}

function renderTour() {
  return render(
    <MantineProvider>
      <MemoryRouter>
        <TourProvider>
          <Launcher />
        </TourProvider>
      </MemoryRouter>
    </MantineProvider>,
  );
}

describe("a tour start whose read of the org fails", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    localStorage.setItem("provisa_tour_seen", "true"); // a read that succeeds opens the menu
  });

  it("shows the read's error in the overlay's stuck card", async () => {
    org.read = () => Promise.reject(new Error("sources query failed: 502"));
    renderTour();
    fireEvent.click(screen.getByText("launch"));
    const message = await screen.findByText(/sources query failed: 502/);
    expect(message.textContent).toContain("tour.status.startFailed");
    expect(screen.queryByText("tour.status.starting")).toBeNull();
    expect(screen.getByText("tour.status.retry")).toBeInTheDocument();
    expect(screen.queryByText("tour.status.skip")).toBeNull();
  });

  it("starts again on Retry, and the overlay goes on Exit", async () => {
    org.read = () => Promise.reject(new Error("sources query failed: 502"));
    renderTour();
    fireEvent.click(screen.getByText("launch"));
    await screen.findByText(/sources query failed: 502/);
    org.read = () => Promise.resolve(STANDARD_DEMO_ORG);
    fireEvent.click(screen.getByText("tour.status.retry"));
    expect(await screen.findByTestId("tour-menu")).toBeInTheDocument();
    expect(screen.queryByText(/sources query failed/)).toBeNull();
  });

  it("closes on Exit", async () => {
    org.read = () => Promise.reject(new Error("sources query failed: 502"));
    renderTour();
    fireEvent.click(screen.getByText("launch"));
    await screen.findByText(/sources query failed: 502/);
    fireEvent.click(screen.getByText("tour.status.exit"));
    expect(screen.queryByText(/sources query failed/)).toBeNull();
    expect(screen.queryByRole("status")).toBeNull();
  });
});
