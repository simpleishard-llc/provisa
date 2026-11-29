// Copyright (c) 2026 Kenneth Stott
// Canary: 3e7a9c15-6d42-4b80-a2f1-c8d5e09b7a64
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-413 (amended 2026-11-28): the suggestions table shows Score, Key match, Confidence and Jev.
// Score is the hybrid of the other three and alone decides which rows start ticked. Confidence
// is empty where the model gave none, never 0%. A row scored by its key match alone, and two
// surrogate ids whose values only coincide (the pet store's pet_visits.id -> pets.id), are listed
// but never start ticked.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { screen, fireEvent, within } from "@testing-library/react";
import {
  REPORT,
  SLOW,
  acceptBox,
  applyButton,
  hybridScore,
  openDialog,
  proposal,
  proposalsMock,
  resetDiscoveryMocks,
  runButton,
  runMock,
  runOf,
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

/** The pet store's case: two id columns counting up from 1, never named by the model. */
const COINCIDENCE = proposal({
  id: 601,
  source_column: "id",
  target_column: "id",
  key_match: 0.83,
  confidence: null,
  measured: true,
  likely_coincidence: true,
  reason: null,
  reasoning: "same name in one type group, measured whatever the model answered",
});
/** A pair measured at a strong key match the model did not name: no other number. */
const KEY_ONLY = proposal({
  id: 602,
  source_column: "region_id",
  key_match: 0.95,
  confidence: null,
  measured: true,
});
/** A strong key match the model said no to: the Score falls under the threshold. */
const MODEL_NO = proposal({
  id: 603,
  source_column: "agent_id",
  key_match: 0.95,
  confidence: 0.1,
  measured: true,
});
/** A strong key match the model agreed with: ticked. */
const BOTH = proposal({
  id: 604,
  source_column: "customer_id",
  key_match: 0.95,
  confidence: 0.9,
  measured: true,
});

async function ended(proposals = [BOTH, KEY_ONLY, COINCIDENCE, MODEL_NO]) {
  runMock.mockResolvedValue(runOf({ status: "done", report: REPORT }));
  proposalsMock.mockResolvedValue({ proposals, threshold: 0.7, kept_at: 0.7, score_filter: null });
  await openDialog();
  fireEvent.click(runButton());
  await screen.findByTestId("proposal-604", {}, SLOW);
}

describe("the hybrid Score", () => {
  it("is the geometric mean of the numbers present", () => {
    expect(hybridScore(0.95, 0.9, null)).toBeCloseTo(Math.sqrt(0.855), 4);
    expect(hybridScore(0.83, null, null)).toBe(0.83);
    expect(hybridScore(0.95, 0.1, null)).toBeLessThan(0.7);
  });

  it("starts only a row the Score puts at the threshold ticked, never a key match alone or a coincidence", () => {
    expect(startsAccepted(BOTH, 0.7)).toBe(true);
    expect(startsAccepted(MODEL_NO, 0.7)).toBe(false);
    expect(KEY_ONLY.score).toBe(0.95);
    expect(startsAccepted(KEY_ONLY, 0.7)).toBe(false);
    expect(COINCIDENCE.score).toBe(0.83);
    expect(startsAccepted(COINCIDENCE, 0.7)).toBe(false);
    // A Jev score beside a key match is a second opinion: the Score then ticks.
    expect(startsAccepted(proposal({ key_match: 0.95, confidence: null, scored: 0.9 }), 0.7)).toBe(
      true,
    );
  });
});

describe("Discovery dialog: Score, Key match, Confidence and Jev", () => {
  it("shows the four numbers in that order, Jev's column even where Jev scored none", async () => {
    await ended();
    const headers = within(screen.getByTestId("discover-proposals"))
      .getAllByRole("columnheader")
      .map((h) => h.textContent?.trim() ?? "");
    const score = headers.findIndex((h) => h.startsWith("Score"));
    expect(headers.slice(score, score + 4).map((h) => h.split(/\s/)[0])).toEqual([
      "Score",
      "Key",
      "Confidence",
      "Jev",
    ]);
    expect(screen.getByTestId("proposal-score-604")).toHaveTextContent("92%");
    expect(screen.getByTestId("proposal-key-match-604")).toHaveTextContent("95%");
    expect(screen.getByTestId("proposal-model-604")).toHaveTextContent("90%");
    expect(screen.getByTestId("proposal-jev-604")).toHaveTextContent(/^$/);
  });

  it("leaves Confidence empty where the model gave none, never 0%", async () => {
    await ended();
    expect(screen.getByTestId("proposal-model-601")).toHaveTextContent(/^$/);
    expect(screen.getByTestId("proposal-score-601")).toHaveTextContent("83%");
    expect(screen.getByTestId("proposal-key-match-601")).toHaveTextContent("83%");
    expect(screen.getByTestId("proposal-601")).not.toHaveTextContent("0%");
  });

  it("marks the pet_visits.id -> pets.id coincidence and does not tick it", async () => {
    await ended();
    expect(screen.getByTestId("proposal-601")).toHaveTextContent(
      "Likely a coincidence: both columns are their own tables' surrogate ids",
    );
    expect(acceptBox(601).checked).toBe(false);
  });

  it("lists a pair scored by its key match alone, says why, and does not tick it", async () => {
    await ended();
    expect(screen.getByTestId("proposal-602")).toHaveTextContent(
      "Scored by its key match alone, so it does not start ticked.",
    );
    expect(acceptBox(602).checked).toBe(false);
  });

  it("ticks by the Score: a strong no from the model leaves a strong key match unticked", async () => {
    await ended();
    expect(acceptBox(604).checked).toBe(true);
    expect(acceptBox(603).checked).toBe(false);
    expect(screen.getByTestId("proposal-score-603")).toHaveTextContent("31%");
    expect(applyButton()).toHaveTextContent("Accept 1");
  });
});
