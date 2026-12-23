// Copyright (c) 2026 Kenneth Stott
// Canary: 7a2f9c63-0d41-4e85-b1c7-5e98d2a4f016
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425: the one pin control keeps the current item in the person's pins on the server, under
// its label; with nothing to pin it is idle. Where nobody signs in it shows and pins too: the server
// keeps those pins under the dev identity (REQ-2425 amended 2026-12-21).

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { render } from "../../test-utils/render";
import * as pinsApi from "../../api/pins";

const auth = vi.hoisted(() => ({ authEnabled: true }));
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ authEnabled: auth.authEnabled }),
}));
vi.mock("../../api/pins", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/pins")>()),
  createPin: vi.fn(),
}));
const createPin = vi.mocked(pinsApi.createPin);

import { PinButton } from "../PinButton";

describe("PinButton", () => {
  beforeEach(() => {
    auth.authEnabled = true;
    createPin.mockReset();
  });

  it("pins the item under its label", async () => {
    createPin.mockResolvedValue({
      id: 1,
      kind: "view",
      label: "CTRs",
      language: null,
      text: null,
      objectId: "7",
      createdAt: "2026-12-20T00:00:00Z",
      available: true,
      target: "view_ctr_required",
    });
    render(<PinButton label="CTRs" target={{ kind: "view", objectId: "7" }} data-testid="pin" />);
    const button = screen.getByTestId("pin");
    expect(button).toHaveAttribute("aria-label", "Pin to My pins");
    fireEvent.click(button);
    await waitFor(() =>
      expect(createPin).toHaveBeenCalledWith("CTRs", { kind: "view", objectId: "7" }),
    );
  });

  it("is idle with nothing to pin", () => {
    render(<PinButton label="Query 1" target={null} data-testid="pin" />);
    expect(screen.getByTestId("pin")).toBeDisabled();
  });

  it("is shown and pins where nobody signs in", async () => {
    // REQ-2425 amended 2026-12-21: with sign-in off the dev keeps pins (the server names them dev).
    auth.authEnabled = false;
    createPin.mockResolvedValue({
      id: 2,
      kind: "query",
      label: "Q",
      language: "sql",
      text: "select 1",
      objectId: null,
      createdAt: "2026-12-21T00:00:00Z",
      available: true,
      target: null,
    });
    render(
      <PinButton
        label="Q"
        target={{ kind: "query", language: "sql", text: "select 1" }}
        data-testid="pin"
      />,
    );
    fireEvent.click(screen.getByTestId("pin"));
    await waitFor(() =>
      expect(createPin).toHaveBeenCalledWith("Q", {
        kind: "query",
        language: "sql",
        text: "select 1",
      }),
    );
  });
});
