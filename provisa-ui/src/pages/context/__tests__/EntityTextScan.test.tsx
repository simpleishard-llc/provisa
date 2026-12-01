// Copyright (c) 2026 Kenneth Stott
// Canary: 4f1a7c3e-8b2d-4e6a-9c0f-3d5b7a1e9c28
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2282 (amended 2026-11-30): the org's setting for the statistical model's entity types, on
// the Entities page. Asserted here: each type is mapped to an entity and given a handling; a type
// with no entity can only be ignored; an administrator saves the setting; a reader without the
// right changes nothing; the scanner's status line, with Scan now for a steward.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { TextScanSettings } from "../../../api/entityText";

const api = vi.hoisted(() => ({
  fetchTextScanSettings: vi.fn(),
  saveTextScanSettings: vi.fn(),
  fetchTextScanStatus: vi.fn(),
  scanTextNow: vi.fn(),
}));
vi.mock("../../../api/entityText", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityText")>()),
  ...api,
}));

import { TextScanLine, TextScanSettingsForm } from "../EntityTextScan";

const settings = (canEdit: boolean): TextScanSettings => ({
  types: [
    { type: "ORG", entity: "organization", handling: "add" },
    { type: "PERSON", entity: null, handling: "ignore" },
  ],
  placement: "server",
  budget: 200,
  entities: ["organization", "person"],
  can_edit: canEdit,
});

beforeEach(() => {
  vi.clearAllMocks();
});

describe("TextScanSettingsForm", () => {
  it("shows each type's entity and handling, and a type with no entity can only be ignored", async () => {
    api.fetchTextScanSettings.mockResolvedValue(settings(true));
    render(<TextScanSettingsForm onClose={() => {}} />);
    expect(await screen.findByTestId("text-scan-entity-ORG")).toHaveValue("organization");
    expect(screen.getByTestId("text-scan-handling-ORG")).toHaveValue("Add");
    await userEvent.click(screen.getByTestId("text-scan-handling-PERSON"));
    // ORG's handling list offers Add; PERSON's, with no entity, does not.
    const adds = await screen.findAllByRole("option", { name: "Add", hidden: true });
    expect(adds.map((o) => o.getAttribute("data-combobox-disabled"))).toEqual([null, "true"]);
  });

  it("saves the types, the placement and the budget", async () => {
    api.fetchTextScanSettings.mockResolvedValue(settings(true));
    api.saveTextScanSettings.mockResolvedValue(settings(true));
    render(<TextScanSettingsForm onClose={() => {}} />);
    await userEvent.click(await screen.findByTestId("text-scan-save"));
    expect(api.saveTextScanSettings).toHaveBeenCalledWith({
      types: settings(true).types,
      placement: "server",
      budget: 200,
    });
  });

  it("taking a type's entity away leaves it ignored", async () => {
    api.fetchTextScanSettings.mockResolvedValue(settings(true));
    api.saveTextScanSettings.mockResolvedValue(settings(true));
    render(<TextScanSettingsForm onClose={() => {}} />);
    const row = await screen.findByTestId("text-scan-type-ORG");
    const clear = row.querySelector("button");
    expect(clear).not.toBeNull();
    await userEvent.click(clear as HTMLButtonElement);
    await userEvent.click(screen.getByTestId("text-scan-save"));
    expect(api.saveTextScanSettings).toHaveBeenCalledWith(
      expect.objectContaining({
        types: [
          { type: "ORG", entity: null, handling: "ignore" },
          { type: "PERSON", entity: null, handling: "ignore" },
        ],
      }),
    );
  });

  it("a reader without the right changes nothing", async () => {
    api.fetchTextScanSettings.mockResolvedValue(settings(false));
    render(<TextScanSettingsForm onClose={() => {}} />);
    expect(await screen.findByTestId("text-scan-entity-ORG")).toBeDisabled();
    expect(screen.queryByTestId("text-scan-save")).not.toBeInTheDocument();
  });
});

describe("TextScanLine", () => {
  it("shows the status line and scans now for a steward", async () => {
    api.fetchTextScanStatus.mockResolvedValue({
      line: "Text scan: 0 of 1 items current",
      items: [],
      can_scan: true,
    });
    api.scanTextNow.mockResolvedValue({
      line: "Text scan: 1 of 1 items current",
      items: [],
      can_scan: true,
    });
    render(<TextScanLine />);
    const line = await screen.findByTestId("text-scan-line");
    expect(within(line).getByTestId("text-scan-status")).toHaveTextContent("0 of 1 items current");
    await userEvent.click(within(line).getByTestId("text-scan-now"));
    expect(await screen.findByText("Text scan: 1 of 1 items current")).toBeInTheDocument();
  });

  it("offers no scan to a reader", async () => {
    api.fetchTextScanStatus.mockResolvedValue({
      line: "Text scan: nothing is tagged natural_language",
      items: [],
      can_scan: false,
    });
    render(<TextScanLine />);
    expect(await screen.findByTestId("text-scan-status")).toBeInTheDocument();
    expect(screen.queryByTestId("text-scan-now")).not.toBeInTheDocument();
  });
});
