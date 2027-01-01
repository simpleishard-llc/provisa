// Copyright (c) 2026 Kenneth Stott
// Canary: 4b8e1d63-2a95-4f07-9c3e-7d1f5a0b2e86
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-413 (amended 2026-12-10): Key value overlap is a choice of its own in the discovery dialog,
// with Semantics or without it, chosen by default. Chosen, it shows its measure cutoff (default 20%)
// and its sample size (default 10,000 distinct values per column). All three start as the person
// last set them; "Reset to defaults" restores the defaults; the run's summary lists it and states
// both settings. A suggestion admitted on its measure says so.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, screen, fireEvent, waitFor } from "@testing-library/react";
import i18n from "../../i18n";
import { type DiscoveryScope } from "../../api/admin";
import {
  SETTINGS_DEFAULT,
  REPORT,
  SCOPE,
  NO_VENDOR,
  SLOW,
  UNMEASURED,
  fkBox,
  modelsMock,
  settingsMock,
  lastScope,
  openDialog,
  proposal,
  proposalsMock,
  resetDiscoveryMocks,
  runButton,
  runMock,
  runOf,
  semanticsBox,
  startMock,
  SELECTED,
} from "./discoverDialog.fixtures";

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

const keyValuesBox = () =>
  screen.queryByTestId("discover-kind-key-values") as HTMLInputElement | null;
const cutoff = () => screen.queryByTestId("discover-measure-cutoff") as HTMLInputElement | null;
const sampleSize = () => screen.queryByTestId("discover-sample-size") as HTMLInputElement | null;

describe("Discovery dialog: Key value overlap", () => {
  it("shows beside Semantics, chosen, with its cutoff at 20% and sample size at 10,000", async () => {
    await openDialog();
    expect(keyValuesBox()).not.toBeNull();
    expect(keyValuesBox()?.checked).toBe(true);
    expect(screen.getByLabelText("Key value overlap")).toBe(keyValuesBox());
    expect(cutoff()?.value).toBe("20%");
    expect(sampleSize()?.value).toBe("10,000");
    await waitFor(() => expect(lastScope()).toEqual(SCOPE), SLOW);
    fireEvent.click(runButton());
    await waitFor(() => expect(startMock).toHaveBeenCalledWith(SCOPE, SELECTED));
  });

  it("runs on its own, without Semantics or foreign keys, with the settings shown", async () => {
    await openDialog();
    fireEvent.click(fkBox());
    fireEvent.click(semanticsBox());
    expect(semanticsBox().checked).toBe(false);
    expect(keyValuesBox()?.checked).toBe(true);
    fireEvent.change(cutoff() as HTMLInputElement, { target: { value: "35" } });
    expect(sampleSize()?.value).toBe("10,000");
    expect(
      screen.getByText(/When key value overlap is the only test, every pair is measured\./),
    ).toBeInTheDocument();
    const alone: DiscoveryScope = { ...SCOPE, kinds: ["key_values"], measure_cutoff: 0.35 };
    await waitFor(() => expect(lastScope()).toEqual(alone), SLOW);
    fireEvent.click(runButton());
    await waitFor(() => expect(startMock).toHaveBeenCalledWith(alone, SELECTED));
  });

  it("says in the count line that every candidate pair is measured, only without Semantics", async () => {
    await openDialog();
    const line = () => screen.getByTestId("discover-count");
    const everyPair = "No requests to the model. Every candidate pair is measured on its data.";
    await waitFor(() => expect(line()).toHaveTextContent("At most 3 calls to the model"), SLOW);
    expect(line()).not.toHaveTextContent("Every candidate pair");
    fireEvent.click(semanticsBox());
    await waitFor(() => expect(line()).toHaveTextContent(everyPair), SLOW);
    fireEvent.click(keyValuesBox() as HTMLInputElement);
    await waitFor(
      () => expect(line()).toHaveTextContent("No requests to the model. Source tables: 2."),
      SLOW,
    );
    expect(line()).not.toHaveTextContent("Every candidate pair");
  });

  it("can be ticked and unticked without Semantics", async () => {
    await openDialog();
    fireEvent.click(semanticsBox());
    fireEvent.click(keyValuesBox() as HTMLInputElement);
    expect(cutoff()).toBeNull();
    await waitFor(
      () => expect(lastScope()).toEqual({ ...SCOPE, ...UNMEASURED, kinds: ["foreign_keys"] }),
      SLOW,
    );
    fireEvent.click(keyValuesBox() as HTMLInputElement);
    expect(cutoff()?.value).toBe("20%");
    await waitFor(
      () => expect(lastScope()).toEqual({ ...SCOPE, kinds: ["foreign_keys", "key_values"] }),
      SLOW,
    );
  });

  it("is offered when no vendor has a key for Semantics", async () => {
    modelsMock.mockResolvedValue(NO_VENDOR);
    await openDialog();
    expect(semanticsBox()).toBeDisabled();
    expect(keyValuesBox()).toBeEnabled();
    expect(keyValuesBox()?.checked).toBe(true);
    expect(cutoff()?.value).toBe("20%");
  });

  it("unticked, hides its cutoff and keeps how a pair is measured, since every run checks what would start ticked", async () => {
    await openDialog();
    fireEvent.click(keyValuesBox() as HTMLInputElement);
    expect(cutoff()).toBeNull();
    expect(sampleSize()?.value).toBe("10,000");
    const unmeasured: DiscoveryScope = {
      ...SCOPE,
      ...UNMEASURED,
      kinds: ["foreign_keys", "semantics"],
    };
    await waitFor(() => expect(lastScope()).toEqual(unmeasured), SLOW);
    fireEvent.click(runButton());
    await waitFor(() => expect(startMock).toHaveBeenCalledWith(unmeasured, SELECTED));
  });

  it("sends the cutoff and sample size set", async () => {
    await openDialog();
    fireEvent.change(cutoff() as HTMLInputElement, { target: { value: "35" } });
    fireEvent.change(sampleSize() as HTMLInputElement, { target: { value: "500" } });
    const set = { ...SCOPE, measure_cutoff: 0.35, sample_size: 500 };
    await waitFor(() => expect(lastScope()).toEqual(set), SLOW);
    fireEvent.click(runButton());
    await waitFor(() => expect(startMock).toHaveBeenCalledWith(set, SELECTED));
  });

  // A language that groups digits with a point writes the sample size as it does, and the figure
  // typed as it writes it is the one sent.
  it("shows and takes the sample size as the page's language writes it", async () => {
    await act(async () => void (await i18n.changeLanguage("de")));
    try {
      await openDialog();
      expect(sampleSize()?.value).toBe("10.000");
      fireEvent.change(sampleSize() as HTMLInputElement, { target: { value: "25.000" } });
      expect(sampleSize()?.value).toBe("25.000");
      await waitFor(() => expect(lastScope()).toEqual({ ...SCOPE, sample_size: 25000 }), SLOW);
    } finally {
      await act(async () => void (await i18n.changeLanguage("en")));
    }
  });

  it("starts as the person last set it", async () => {
    settingsMock.mockResolvedValue({
      ...SETTINGS_DEFAULT,
      key_values: {
        chosen: false,
        cutoff: 0.4,
        sample_size: 2500,
        contained_at: 0.9,
        shared_ceiling: 0.5,
      },
      defaults: SETTINGS_DEFAULT,
    });
    await openDialog();
    expect(keyValuesBox()?.checked).toBe(false);
    fireEvent.click(keyValuesBox() as HTMLInputElement);
    expect(cutoff()?.value).toBe("40%");
    expect(sampleSize()?.value).toBe("2,500");
  });

  it("New run takes the ended run's settings; Reset to defaults restores the defaults", async () => {
    const ran: DiscoveryScope = { ...SCOPE, measure_cutoff: 0.3, sample_size: 2000 };
    settingsMock.mockResolvedValue({
      ...SETTINGS_DEFAULT,
      key_values: {
        chosen: false,
        cutoff: 0.5,
        sample_size: 700,
        contained_at: 0.9,
        shared_ceiling: 0.5,
      },
      defaults: SETTINGS_DEFAULT,
    });
    runMock.mockResolvedValue(runOf({ status: "done", scope: ran, report: REPORT }));
    startMock.mockResolvedValue(runOf({ scope: ran }));
    await openDialog();
    fireEvent.click(runButton());
    fireEvent.click(await screen.findByTestId("discover-new-run", {}, SLOW));
    await waitFor(() => expect(runButton()).toBeEnabled(), SLOW);
    expect(keyValuesBox()?.checked).toBe(true);
    expect(cutoff()?.value).toBe("30%");
    expect(sampleSize()?.value).toBe("2,000");
    fireEvent.click(screen.getByTestId("discover-reset-defaults"));
    await waitFor(() => expect(runButton()).toBeEnabled(), SLOW);
    expect(keyValuesBox()?.checked).toBe(true);
    expect(cutoff()?.value).toBe("20%");
    expect(sampleSize()?.value).toBe("10,000");
  });

  it("a suggestion kept on its measure says its key match counts in its Score", async () => {
    runMock.mockResolvedValue(runOf({ status: "done", report: REPORT }));
    proposalsMock.mockResolvedValue({
      proposals: [proposal({ confidence: 0.45, score: 0.95, admitted_on_key_values: true })],
      threshold: 0.7,
      kept_at: 0.7,
      score_filter: null,
    });
    await openDialog();
    fireEvent.click(runButton());
    const row = await screen.findByTestId("proposal-501", {}, SLOW);
    expect(row).toHaveTextContent(
      "Measured on its data: its key match counts in its Score beside the model's confidence.",
    );
  });
});
