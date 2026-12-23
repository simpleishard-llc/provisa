// Copyright (c) 2026 Kenneth Stott
// Canary: 4d8a1f26-9c3e-4b75-a0d2-6e1b7c9f3a48
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-203: remembering the approval service's answers is off by default; turned on it starts at the
// deployment's time, and the page says the service no longer sees every query. A save holds with no
// restart (REQ-1913), so it ends in the saved toast.

import { describe, it, expect, vi, beforeEach } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen, waitFor } from "../test-utils/render";
import { ApprovalHookTab } from "../components/admin/ApprovalHookTab";
import type { ApprovalHookState } from "../api/approvalHook";

const toast = vi.hoisted(() => ({ notifySuccess: vi.fn() }));
vi.mock("../lib/notifySuccess", () => toast);
vi.mock("../api/approvalHook", () => ({ fetchApprovalHook: vi.fn(), setApprovalHook: vi.fn() }));

import { fetchApprovalHook, setApprovalHook } from "../api/approvalHook";
const mockFetch = vi.mocked(fetchApprovalHook);
const mockSet = vi.mocked(setApprovalHook);

function state(overrides: Partial<ApprovalHookState> = {}): ApprovalHookState {
  return { configured: true, remember_s: 0, remember_on_s: 5, remember_max_s: 60, ...overrides };
}

describe("ApprovalHookTab", () => {
  beforeEach(() => {
    mockFetch.mockReset();
    mockSet.mockReset();
    toast.notifySuccess.mockReset();
  });

  it("is off by default and still says what turning it on gives up", async () => {
    mockFetch.mockResolvedValue(state());
    render(<ApprovalHookTab />);
    await waitFor(() => expect(screen.getByTestId("approval-hook-remember")).not.toBeChecked());
    expect(screen.queryByTestId("approval-hook-remember-seconds")).toBeNull();
    expect(screen.getByTestId("approval-hook-remember-warning")).toHaveTextContent(
      "no longer sees every query",
    );
  });

  it("turned on, it starts at five seconds and saves them", async () => {
    mockFetch.mockResolvedValue(state());
    mockSet.mockResolvedValue({ success: true, remember_s: 5 });
    render(<ApprovalHookTab />);
    await userEvent.click(await screen.findByTestId("approval-hook-remember"));
    expect(screen.getByTestId("approval-hook-remember-seconds")).toHaveValue("5");
    expect(screen.getByTestId("approval-hook-remember-warning")).toHaveTextContent("5 seconds");
    await userEvent.click(screen.getByTestId("approval-hook-save-button"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledWith({ remember_s: 5 }));
    await waitFor(() => expect(toast.notifySuccess).toHaveBeenCalledWith("Saved."));
    expect(screen.queryByText(/Restart Provisa/)).toBeNull();
  });

  it("turned off, it saves zero", async () => {
    mockFetch.mockResolvedValue(state({ remember_s: 8 }));
    mockSet.mockResolvedValue({ success: true, remember_s: 0 });
    render(<ApprovalHookTab />);
    await waitFor(() =>
      expect(screen.getByTestId("approval-hook-remember-seconds")).toHaveValue("8"),
    );
    await userEvent.click(screen.getByTestId("approval-hook-remember"));
    await userEvent.click(screen.getByTestId("approval-hook-save-button"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledWith({ remember_s: 0 }));
  });

  it("an empty seconds box is refused with a message and never turns remembering off", async () => {
    mockFetch.mockResolvedValue(state({ remember_s: 8 }));
    render(<ApprovalHookTab />);
    const box = await screen.findByTestId("approval-hook-remember-seconds");
    await waitFor(() => expect(box).toHaveValue("8"));
    await userEvent.clear(box);
    expect(screen.getByTestId("approval-hook-remember")).toBeChecked();
    await userEvent.click(screen.getByTestId("approval-hook-save-button"));
    expect(await screen.findByText(/from 1 to 60/)).toBeInTheDocument();
    expect(mockSet).not.toHaveBeenCalled();
  });

  it("says so when no hook is configured", async () => {
    mockFetch.mockResolvedValue(state({ configured: false }));
    render(<ApprovalHookTab />);
    expect(await screen.findByTestId("approval-hook-not-configured")).toBeInTheDocument();
    expect(screen.queryByTestId("approval-hook-save-button")).toBeNull();
  });
});
