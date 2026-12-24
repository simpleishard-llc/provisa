// Copyright (c) 2026 Kenneth Stott
// Canary: f07d96f8-ccee-4629-8b91-441563ec99f1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1551: the git host username on a person's record, read, saved and cleared on the Team page.

import { describe, it, expect, vi, beforeEach } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen, waitFor } from "../test-utils/render";

vi.mock("../api/admin", () => ({ fetchGitId: vi.fn(), setGitId: vi.fn() }));

import { fetchGitId, setGitId } from "../api/admin";
import { GitIdField } from "../components/admin/GitIdField";

const mockFetch = vi.mocked(fetchGitId);
const mockSet = vi.mocked(setGitId);

beforeEach(() => {
  vi.clearAllMocks();
  mockFetch.mockResolvedValue("ann-gh");
  mockSet.mockImplementation(async (_user, gitId) => gitId);
});

const field = () => screen.getByTestId<HTMLInputElement>("git-id-input");

describe("a person's git host username", () => {
  it("shows the one recorded, with nothing to save", async () => {
    render(<GitIdField userId="ann" />);
    await waitFor(() => expect(field()).toHaveValue("ann-gh"));
    expect(mockFetch).toHaveBeenCalledWith("ann");
    expect(screen.getByTestId("git-id-save")).toBeDisabled();
  });

  it("saves a new one, trimmed", async () => {
    mockFetch.mockResolvedValue(null);
    render(<GitIdField userId="ann" />);
    await waitFor(() => expect(field()).toBeEnabled());
    await userEvent.type(field(), " ann-gl ");
    await userEvent.click(screen.getByTestId("git-id-save"));
    expect(mockSet).toHaveBeenCalledWith("ann", "ann-gl");
    await waitFor(() => expect(field()).toHaveValue("ann-gl"));
  });

  it("clears it when emptied", async () => {
    render(<GitIdField userId="ann" />);
    await waitFor(() => expect(field()).toHaveValue("ann-gh"));
    await userEvent.clear(field());
    await userEvent.click(screen.getByTestId("git-id-save"));
    expect(mockSet).toHaveBeenCalledWith("ann", null);
  });

  it("says why a save was refused and keeps what was typed", async () => {
    mockSet.mockRejectedValue(new Error("User not found"));
    render(<GitIdField userId="ann" />);
    await waitFor(() => expect(field()).toHaveValue("ann-gh"));
    await userEvent.type(field(), "2");
    await userEvent.click(screen.getByTestId("git-id-save"));
    expect(await screen.findByTestId("git-id-error")).toHaveTextContent("User not found");
    expect(field()).toHaveValue("ann-gh2");
  });
});
