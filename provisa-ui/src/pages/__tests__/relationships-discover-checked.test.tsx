// Copyright (c) 2026 Kenneth Stott
// Canary: 9d4b7f20-3c86-4e1a-b5d9-60f2a8c1e743
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-413 (amended 2026-12-23): what starts selected has been checked against the data. A row
// shows the model's confidence and the key match; one whose values failed the check, and one not
// checked, does not start ticked and says why, however strong its Score.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, waitFor, within } from "@testing-library/react";
import type { DiscoveryScope, MeasuredSide, PairMeasure, RunProposal } from "../../api/admin";
import {
  REPORT,
  SCOPE,
  SLOW,
  UNMEASURED,
  acceptBox,
  applyButton,
  openDialog,
  proposal,
  proposalsMock,
  resetDiscoveryMocks,
  runButton,
  runMock,
  runOf,
  startMock,
} from "./discoverDialog.fixtures";
import { startsAccepted } from "../../components/relationships/useRunProposals";

vi.mock("../../hooks/useAdminQueries", async () =>
  (await import("./discoverDialog.state")).adminQueries(),
);
vi.mock("../../context/AuthContext", async () => {
  const { AUTH } = await import("./discoverDialog.state");
  return { useAuth: () => AUTH };
});
vi.mock("../../context/DomainFilterContext", async () => {
  const { FILTER } = await import("./discoverDialog.state");
  return { useDomainFilter: () => FILTER };
});
vi.mock("../../api/admin", async (importOriginal) =>
  (await import("./discoverDialog.state")).adminApi(
    await importOriginal<typeof import("../../api/admin")>(),
  ),
);
vi.mock("../../api/actions", () => ({
  fetchActions: vi.fn().mockResolvedValue({ functions: [], webhooks: [] }),
}));

beforeEach(resetDiscoveryMocks);

const NOT_CHECKED = "Not checked against the data.";
const FAILED = "Failed its check against the data.";

const read = (values: number, distinct: boolean): MeasuredSide => ({
  values,
  more: false,
  distinct,
  unmeasured: null,
});
const unread = (why: MeasuredSide["unmeasured"]): MeasuredSide => ({
  values: null,
  more: false,
  distinct: null,
  unmeasured: why,
});
const measure = (over: Partial<PairMeasure>): PairMeasure => ({
  bound: 10000,
  source: read(4, false),
  target: read(4, true),
  source_in_target: 4,
  target_in_source: 4,
  unreadable: null,
  ...over,
});
const none = { source_in_target: null, target_in_source: null };

const PASSED = proposal({
  id: 801,
  confidence: 0.92,
  key_match: 0.95,
  measured: true,
  measure: measure({}),
});
// The model is sure and the values do not match.
const NO_MATCH = proposal({
  id: 802,
  confidence: 0.99,
  key_match: 0,
  measured: true,
  check: "failed",
  measure: measure({ source_in_target: 0, target_in_source: 0 }),
});
// A declared key nothing enforces, a quarter of its values naming no target: Score 84%.
const ORPHANS = proposal({
  id: 803,
  kind: "foreign_keys",
  confidence: 1,
  key_match: 0.7125,
  measured: true,
  check: "failed",
  measure: measure({ source_in_target: 3 }),
});
const PARAMETER = proposal({
  id: 804,
  kind: "foreign_keys",
  confidence: 1,
  check: "not_checked",
  measure: measure({ source: unread("not_read"), ...none }),
});
const UNREACHED = proposal({
  id: 805,
  check: "not_checked",
  measure: measure({
    source: unread("unreadable"),
    target: unread("unreadable"),
    ...none,
    unreadable: "connection refused",
  }),
});
const STOPPED = proposal({
  id: 806,
  check: "not_checked",
  measure: measure({ source: unread("stopped"), target: unread("stopped"), ...none }),
});
const EMPTY = proposal({
  id: 807,
  check: "not_checked",
  measure: measure({ source: read(0, true), source_in_target: 0, target_in_source: 0 }),
});
const JUNCTION = proposal({
  id: 808,
  kind: "foreign_keys",
  confidence: 1,
  check: "not_checked",
  via: { table_id: 1, source_column: "order_id", target_column: "customer_id" },
});
const FAILED_JUNCTION = proposal({ ...JUNCTION, id: 811, check: "failed" });
const PASSED_JUNCTION = proposal({ ...JUNCTION, id: 812, check: "passed" });
const UNDER = proposal({
  id: 809,
  confidence: 0.4,
  check: "not_checked",
  reason: "below_threshold",
});
const COMPOSITE = proposal({
  id: 810,
  kind: "foreign_keys",
  source_column: "order_no,line",
  target_column: "no,line_no",
});
const ALL = [PASSED, NO_MATCH, ORPHANS, PARAMETER, UNREACHED, STOPPED, EMPTY, JUNCTION, UNDER];

async function ended(proposals: RunProposal[] = ALL) {
  runMock.mockResolvedValue(runOf({ status: "done", report: REPORT }));
  proposalsMock.mockResolvedValue({ proposals, threshold: 0.7, kept_at: 0.7, score_filter: null });
  await openDialog();
  fireEvent.click(runButton());
  await screen.findByTestId("proposal-801", {}, SLOW);
}

/** What hovering a row's check badge says. */
async function hint(id: number): Promise<string | null> {
  fireEvent.mouseOver(screen.getByTestId(`proposal-check-${id}`));
  return (await screen.findByRole("tooltip", {}, SLOW)).textContent;
}

describe("what starts selected has been checked against the data", () => {
  it("ticks only what passed, at any Tick from", () => {
    expect(ORPHANS.score).toBeGreaterThan(0.7);
    for (const threshold of [0, 0.7]) {
      expect(ALL.filter((p) => startsAccepted(p, threshold)).map((p) => p.id)).toEqual([801]);
    }
  });

  it("shows both numbers on each measured row and ticks only the one that passed", async () => {
    await ended();
    expect(screen.getByTestId("proposal-model-802")).toHaveTextContent("99%");
    expect(screen.getByTestId("proposal-key-match-802")).toHaveTextContent("0%");
    expect(screen.getByTestId("proposal-model-803")).toHaveTextContent("100%");
    expect(screen.getByTestId("proposal-key-match-803")).toHaveTextContent("71%");
    for (const p of ALL) expect(acceptBox(p.id).checked, String(p.id)).toBe(p.id === 801);
    expect(applyButton()).toHaveTextContent("Accept 1");
  });

  it("badges each row's check beside its Score", async () => {
    await ended();
    for (const p of ALL) {
      const score = within(screen.getByTestId(`proposal-score-${p.id}`));
      const label = { passed: "Passed", failed: "Failed", not_checked: "Not checked" }[p.check];
      expect(score.getByTestId(`proposal-check-${p.id}`).textContent, String(p.id)).toBe(label);
    }
  });

  it("says why a check failed on hover, the Measured cell keeping the numbers alone", async () => {
    await ended();
    expect(await hint(803)).toBe(
      `${FAILED} The target is a key. 3 of 4 source values in the target. 4 of 4 target values in the source.`,
    );
    const cell = screen.getByTestId("proposal-measure-803");
    expect(cell).toHaveTextContent("3 of 4 source values in the target.");
    expect(cell).not.toHaveTextContent(FAILED);
  });

  it("names a junction row's two legs on hover, failed or passed", async () => {
    await ended([PASSED, FAILED_JUNCTION, PASSED_JUNCTION]);
    const failed = await hint(811);
    expect(failed).toContain(FAILED);
    expect(failed).toContain("Two declared foreign keys through");
    fireEvent.mouseLeave(screen.getByTestId("proposal-check-811"));
    await waitFor(() => expect(screen.queryByRole("tooltip")).toBeNull());
    expect(await hint(812)).toMatch(/^Two declared foreign keys through/);
  });

  it("shows a key of several columns as one row naming each", async () => {
    await ended([PASSED, COMPOSITE]);
    const row = screen.getByTestId("proposal-810");
    expect(row).toHaveTextContent("order_no, line");
    expect(row).toHaveTextContent("no, line_no");
  });

  it.each([
    [804, "The source was not read: its table requires a parameter."],
    [805, "It could not be read (connection refused)."],
    [806, "The run was stopped before it was measured."],
    [807, "The source holds no values."],
    [808, "One of its two legs was not measured."],
    [809, "Its score is under what this run measures from."],
  ])("row %i says why it was not checked on hover", async (id, why) => {
    await ended();
    const said = await hint(id);
    expect(said).toContain(NOT_CHECKED);
    expect(said).toContain(why);
    expect(screen.getByTestId(`proposal-measure-${id}`)).not.toHaveTextContent(NOT_CHECKED);
  });

  it("New run keeps how the ended run measured, with Key value overlap not chosen", async () => {
    const ran: DiscoveryScope = {
      ...SCOPE,
      ...UNMEASURED,
      kinds: ["foreign_keys", "semantics"],
      sample_size: 700,
      contained_at: 0.8,
      shared_ceiling: 0.4,
    };
    runMock.mockResolvedValue(runOf({ status: "done", scope: ran, report: REPORT }));
    startMock.mockResolvedValue(runOf({ scope: ran }));
    await openDialog();
    fireEvent.click(runButton());
    fireEvent.click(await screen.findByTestId("discover-new-run", {}, SLOW));
    await waitFor(() => expect(runButton()).toBeEnabled(), SLOW);
    const value = (id: string) => (screen.getByTestId(id) as HTMLInputElement).value;
    expect(screen.queryByTestId("discover-measure-cutoff")).toBeNull();
    expect(value("discover-sample-size")).toBe("700");
    expect(value("discover-contained-at")).toBe("80%");
    expect(value("discover-shared-ceiling")).toBe("40%");
  });
});
