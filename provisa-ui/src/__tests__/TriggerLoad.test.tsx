// Copyright (c) 2026 Kenneth Stott
// Canary: 2b7e4c19-8f5a-4d63-a1c0-7e9d3b6f5a28
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2054 (TRIGGER LOAD): the load view on the Triggers page -- top triggers and owners by total
// time or CPU over a chosen window, and the runs that overlapped, were skipped or waited.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../test-utils/render";
import { TriggerLoad } from "../components/admin/TriggerLoad";
import { spanText } from "../lib/spanText";
import type { TriggerLoad as Load, TriggerLoadRun, TriggerLoadTotal } from "../api/admin";

const held = vi.hoisted(() => ({
  load: null as unknown,
  asked: [] as Array<[number, string]>,
}));

vi.mock("../hooks/useAdminOpsQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminOpsQueries")>()),
  useTriggerLoad: (windowHours: number, rankBy: string) => {
    held.asked.push([windowHours, rankBy]);
    return { load: held.load, loading: false, error: undefined };
  },
}));

const total = (over: Partial<TriggerLoadTotal>): TriggerLoadTotal => ({
  triggerId: "nightly",
  ownerKind: "hand",
  ownerId: null,
  runs: 1,
  skipped: 0,
  failed: 0,
  totalMs: 100,
  cpuMs: 10,
  engineMs: 50,
  rows: 3,
  maxWaitMs: 0,
  ...over,
});

const run = (over: Partial<TriggerLoadRun>): TriggerLoadRun => ({
  triggerId: "nightly",
  ownerKind: "hand",
  ownerId: null,
  firedBy: null,
  dueAt: "2026-12-16T02:00:00+00:00",
  startedAt: "2026-12-16T02:00:00+00:00",
  waitMs: 0,
  durationMs: 100,
  cpuMs: 10,
  rows: 3,
  engineMs: 50,
  outcome: "succeeded",
  error: null,
  ...over,
});

const load = (over: Partial<Load> = {}): Load => ({
  since: "2026-12-15T02:00:00+00:00",
  windowHours: 24,
  rankBy: "time",
  topTriggers: [
    total({ triggerId: "rollup", totalMs: 7_200_000, cpuMs: 90_000, runs: 4, skipped: 2 }),
    total({ triggerId: "nightly", totalMs: 1500 }),
  ],
  topOwners: [total({ triggerId: null, totalMs: 7_201_500, cpuMs: 90_010, runs: 5, skipped: 2 })],
  overlapped: [run({ triggerId: "rollup", durationMs: 65_000 })],
  skipped: [run({ triggerId: "rollup", outcome: "skipped", durationMs: 0 })],
  waited: [run({ triggerId: "nightly", waitMs: 4200 })],
  ...over,
});

const names: Record<string, string> = { rollup: "Hourly rollup", nightly: "Nightly purge" };

function renderView(onOpen = vi.fn()) {
  render(<TriggerLoad nameOf={(id) => names[id] ?? null} onOpen={onOpen} />);
  return onOpen;
}

describe("TriggerLoad", () => {
  beforeEach(() => {
    held.load = load();
    held.asked = [];
  });

  it("lists the top triggers in the server's order, by name, with their totals", () => {
    renderView();
    const rows = within(screen.getByTestId("trigger-load-triggers")).getAllByRole("row").slice(1);
    expect(rows.map((r) => within(r).getAllByRole("cell")[0].textContent)).toEqual([
      "Hourly rollup",
      "Nightly purge",
    ]);
    const rollup = screen.getByTestId("trigger-load-trigger-rollup");
    expect(rollup).toHaveTextContent("Made by hand");
    expect(rollup).toHaveTextContent("2.0 h");
    expect(rollup).toHaveTextContent("1.5 min");
    expect(rollup).toHaveTextContent("2 skipped, 0 not succeeded");
  });

  it("totals each owner", () => {
    renderView();
    const owner = screen.getByTestId("trigger-load-owner-hand-");
    expect(owner).toHaveTextContent("Made by hand");
    expect(owner).toHaveTextContent("5");
    expect(owner).toHaveTextContent("2.0 h");
  });

  it("lists the runs that overlapped, were skipped or waited", () => {
    renderView();
    expect(screen.getByTestId("trigger-load-run-overlapped-rollup")).toHaveTextContent(
      "Overlapped",
    );
    expect(screen.getByTestId("trigger-load-run-overlapped-rollup")).toHaveTextContent("1.1 min");
    expect(screen.getByTestId("trigger-load-run-skipped-rollup")).toHaveTextContent("Not run");
    expect(screen.getByTestId("trigger-load-run-waited-nightly")).toHaveTextContent("4.2 s");
  });

  it("asks for the chosen window and ranking", async () => {
    renderView();
    expect(held.asked.at(-1)).toEqual([24, "time"]);
    fireEvent.click(screen.getByTestId("trigger-load-window"));
    fireEvent.click(await screen.findByRole("option", { name: "Last 7 days", hidden: true }));
    await waitFor(() => expect(held.asked.at(-1)).toEqual([168, "time"]));
    fireEvent.click(screen.getByTestId("trigger-load-rank"));
    fireEvent.click(await screen.findByRole("option", { name: "CPU", hidden: true }));
    await waitFor(() => expect(held.asked.at(-1)).toEqual([168, "cpu"]));
  });

  it("opens a listed trigger's panel from its row, and a deleted trigger's row opens nothing", () => {
    held.load = load({
      topTriggers: [total({ triggerId: "gone" }), total({ triggerId: "nightly" })],
    });
    const onOpen = renderView();
    fireEvent.click(screen.getByTestId("trigger-load-trigger-nightly"));
    expect(onOpen).toHaveBeenCalledWith("nightly");
    fireEvent.click(screen.getByTestId("trigger-load-trigger-gone"));
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId("trigger-load-trigger-gone")).toHaveTextContent("gone");
  });

  it("says when no trigger ran in the window", () => {
    held.load = load({ topTriggers: [], topOwners: [], overlapped: [], skipped: [], waited: [] });
    renderView();
    expect(screen.getByTestId("trigger-load-triggers-empty")).toHaveTextContent(
      "No trigger ran in this window.",
    );
    expect(screen.getByTestId("trigger-load-runs-empty")).toBeInTheDocument();
  });

  it("writes a span of time in the unit a reader takes in", () => {
    expect([spanText(12.4), spanText(4200), spanText(90_000), spanText(7_200_000)]).toEqual([
      "12 ms",
      "4.2 s",
      "1.5 min",
      "2.0 h",
    ]);
  });
});
