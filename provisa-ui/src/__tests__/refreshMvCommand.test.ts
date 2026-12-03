// Copyright (c) 2026 Kenneth Stott
// Canary: 3d34292f-2940-4575-a8fa-5f2059bd3e01
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1008: Polly's refresh_mv, once confirmed, runs the system command provisa.refresh_mv as the
// acting role, and answers what the command answered.

import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api/admin", () => ({ runSql: vi.fn() }));

import { runSql } from "../api/admin";
import { refreshMvCommand } from "../mcp/refreshMvCommand";

const run = vi.mocked(runSql);

describe("refreshMvCommand", () => {
  beforeEach(() => run.mockReset());

  it("calls provisa.refresh_mv as the acting role, the view's id quoted", async () => {
    run.mockResolvedValue({
      columns: ["success", "message"],
      rows: [{ success: true, message: 'MV "o\'neil" refreshed' }],
    });
    const answered = await refreshMvCommand("o'neil", "analyst,loader");
    expect(run).toHaveBeenCalledWith(
      "SELECT * FROM provisa.refresh_mv('o''neil')",
      "analyst,loader",
    );
    expect(answered).toEqual({ success: true, message: 'MV "o\'neil" refreshed' });
  });

  it("answers a failed refresh as one, with the view's own error", async () => {
    run.mockResolvedValue({
      columns: ["success", "message"],
      rows: [{ success: false, message: "source unreachable" }],
    });
    expect(await refreshMvCommand("mv1", "loader")).toEqual({
      success: false,
      message: "source unreachable",
    });
  });

  it("answers a refusal in the server's words", async () => {
    run.mockResolvedValue({
      columns: [],
      rows: [],
      error: "Unknown command: 'provisa.refresh_mv'",
    });
    expect(await refreshMvCommand("mv1", "viewer")).toEqual({
      success: false,
      message: "Unknown command: 'provisa.refresh_mv'",
    });
  });
});
