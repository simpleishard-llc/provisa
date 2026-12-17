// Copyright (c) 2026 Kenneth Stott
// Canary: 89eaf135-5abd-4385-b2cb-a730ea1d2827
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2365: the org's default read roles, a multi-select of the org's roles, saved as the org's
// `columns` block alone; after the save the role list cells read the setting again.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import { DefaultReadRolesCard } from "../DefaultReadRolesCard";
import * as api from "../../../api/admin";
import * as readRoles from "../../../hooks/useDefaultReadRoles";

vi.mock("../../../api/admin", async (orig) => ({
  ...(await orig<typeof import("../../../api/admin")>()),
  fetchSettings: vi.fn(),
  updateSettings: vi.fn(),
}));

vi.mock("../../../hooks/useDefaultReadRoles", () => ({
  useDefaultReadRoles: () => ["viewer"],
  forgetDefaultReadRoles: vi.fn(),
}));

vi.mock("../../../hooks/useAdminQueries", async (orig) => ({
  ...(await orig<typeof import("../../../hooks/useAdminQueries")>()),
  useRoles: () => ({ roles: [{ id: "viewer" }, { id: "analyst" }], loading: false }),
}));

const SETTINGS = {
  naming: { use_domains: true, default_domain: "default" },
  columns: { default_read_roles: ["viewer"] },
};

describe("DefaultReadRolesCard", () => {
  beforeEach(() => {
    vi.mocked(api.fetchSettings).mockResolvedValue(
      SETTINGS as unknown as Awaited<ReturnType<typeof api.fetchSettings>>,
    );
    vi.mocked(api.updateSettings).mockResolvedValue({
      success: true,
      updated: ["columns.default_read_roles"],
      restart_required: false,
    } as unknown as Awaited<ReturnType<typeof api.updateSettings>>);
  });

  it("opens with the org's default read roles picked", async () => {
    render(<DefaultReadRolesCard />);
    const shown = await screen.findByTestId("default-read-roles-settings");
    expect(within(shown).getByText("viewer")).toBeInTheDocument();
    expect(within(shown).queryByText("analyst")).toBeNull();
  });

  it("saves the picked roles as the org's columns block alone, then the cells read it again", async () => {
    render(<DefaultReadRolesCard />);
    const field = await screen.findByRole("combobox", {
      name: "Roles a new column is restricted to",
    });
    await userEvent.click(field);
    const list = await vi.waitFor(() => {
      const id = field.getAttribute("aria-controls");
      const open = id === null ? null : document.getElementById(id);
      if (open === null) throw new Error("the field's list is not open");
      return open;
    });
    await userEvent.click(within(list).getByRole("option", { name: "analyst", hidden: true }));
    fireEvent.click(screen.getByRole("button", { name: /save/i }));
    await waitFor(() =>
      expect(api.updateSettings).toHaveBeenCalledWith({
        columns: { default_read_roles: ["viewer", "analyst"] },
      }),
    );
    await waitFor(() => expect(readRoles.forgetDefaultReadRoles).toHaveBeenCalled());
  });
});
