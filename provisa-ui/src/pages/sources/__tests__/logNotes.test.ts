// Copyright (c) 2026 Kenneth Stott
// Canary: 27907364-0f2e-40b2-b4ed-60886b424f2f
//
// This source code is licensed under the Business Source License 1.1

import { beforeEach, describe, expect, it, vi } from "vitest";
import { notifications } from "@mantine/notifications";
import "../../../i18n";
import { showLogNotes } from "../logNotes";

vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));

describe("what a saved source says of its log (REQ-2451)", () => {
  beforeEach(() => vi.mocked(notifications.show).mockClear());

  it("shows the log that could not be read, until it is closed", () => {
    showLogNotes({
      code: "schema.logs_saved_with_notes",
      params: { source: "warehouse", notes: "the query log of warehouse: no privilege on it" },
      message: "said by the server",
    });
    expect(notifications.show).toHaveBeenCalledWith({
      color: "yellow",
      message: "Source 'warehouse' saved: the query log of warehouse: no privilege on it",
      autoClose: false,
    });
  });

  it("says nothing of any other save", () => {
    showLogNotes({ code: "schema.source_created", message: "created" });
    expect(notifications.show).not.toHaveBeenCalled();
  });
});
