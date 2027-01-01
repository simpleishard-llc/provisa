// Copyright (c) 2026 Kenneth Stott
// Canary: e1385537-91dd-44d5-b0bd-61862296ec11
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2071 (amended 2026-12-24): Polly's navigate to the Python or Notebook tab hands over the code
// and answers with what the screen shows. The person runs it, so there is no run to wait for.

import { RefusedChanges } from "../mcp/refusedChanges";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { executeClientTool, type ClientToolContext } from "../mcp/clientTools";
import { readBack } from "../mcp/readBack";
import { summarise } from "../dataScience/runReports";

vi.mock("../mcp/readBack", () => ({ readBack: vi.fn() }));

type Go = (route: string, options?: { state: Record<string, unknown> }) => void;

function ctx() {
  const go = vi.fn<Go>();
  const c: ClientToolContext = {
    navigate: go as unknown as ClientToolContext["navigate"],
    confirm: vi.fn(),
    runMutation: vi.fn(),
    presentChoice: vi.fn(),
    runAdminMutation: vi.fn(),
    chooseFile: vi.fn(),
    refusals: new RefusedChanges(),
    refusedBefore: String,
    changed: vi.fn(),
  };
  return { c, go };
}

beforeEach(() => vi.mocked(readBack).mockReset());

describe("navigate to the Python tab", () => {
  it("hands over the code as it is, with no run to report, and answers once it is shown", async () => {
    vi.mocked(readBack).mockResolvedValue({ shown: true, screen: null });
    const { c, go } = ctx();
    const state = { code: "print(1)\ndf" };
    const out = await executeClientTool("navigate", { route: "/python", state }, c);
    expect(go).toHaveBeenCalledWith("/python", { state });
    expect(out).toEqual({ success: true, message: "Navigated to /python" });
  });

  it("answers a page that did not take the code as a failure saying why", async () => {
    const difference = 'the editor shows "", not the code handed to it';
    vi.mocked(readBack).mockResolvedValue({ shown: false, difference, screen: null });
    const { c } = ctx();
    const out = await executeClientTool("navigate", { route: "/python", state: { code: "x" } }, c);
    expect(out.success).toBe(false);
    expect(out.message).toContain(difference);
  });

  it("waits for no run even when the state asks for one", async () => {
    vi.mocked(readBack).mockResolvedValue({ shown: true, screen: null });
    const { c, go } = ctx();
    const state = { code: "while True: pass", autoRun: true };
    const out = await executeClientTool("navigate", { route: "/python", state }, c);
    expect(go.mock.calls[0][1]?.state).not.toHaveProperty("runId");
    expect(out.message).toBe("Navigated to /python");
  });

  it("navigates without waiting when there is no code to run", async () => {
    const { c } = ctx();
    const out = await executeClientTool("navigate", { route: "/python" }, c);
    expect(out).toEqual({ success: true, message: "Navigated to /python" });
    expect(readBack).not.toHaveBeenCalled();
  });
});

describe("navigate to the Notebook tab", () => {
  it("hands over the cells as they are, with no run to report", async () => {
    vi.mocked(readBack).mockResolvedValue({ shown: true, screen: null });
    const { c, go } = ctx();
    const state = { cells: ["%%sql eu\nSELECT 1"] };
    const out = await executeClientTool("navigate", { route: "/notebook", state }, c);
    expect(go).toHaveBeenCalledWith("/notebook", { state });
    expect(out).toEqual({ success: true, message: "Navigated to /notebook" });
  });
});

describe("summarise", () => {
  it("shows a table as its columns, first rows and row count, and counts figures", () => {
    const rows = Array.from({ length: 30 }, (_, i) => [i]);
    const report = summarise({
      stdout: "",
      value: { kind: "table", columns: ["n"], rows, total: 1000 },
      images: ["a", "b"],
      error: null,
    });
    expect(report.value.split("\n")[0]).toBe('columns: ["n"]');
    expect(report.value).toContain("(1000 rows; first 20 shown)");
    expect(report.value).toContain("(2 figure(s) drawn)");
  });
});
