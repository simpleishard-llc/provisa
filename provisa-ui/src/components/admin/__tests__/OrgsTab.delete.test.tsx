// Copyright (c) 2026 Kenneth Stott
// Canary: e45ce013-a768-42e2-8bf1-e6d8245166d0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 2: a one-field prompt is a form like any other. Deleting an org in Admin > Orgs
// asks for its id (REQ-1300) in a dialog with the shared form layout, never the browser's prompt:
// the field is checked when Delete is pressed, and a refusal is shown in the dialog.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";

const org = (id: string, name: string) => ({
  id,
  name,
  created_by: null,
  created_at: "",
  isolated_engine: false,
  tier: null,
});

vi.mock("../../../context/AuthContext", () => ({ useAuth: () => ({ multitenancy: true }) }));

vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  fetchOrgs: vi.fn(),
  fetchInvites: vi.fn().mockResolvedValue([]),
  fetchOrgMembers: vi.fn().mockResolvedValue([]),
  deleteOrg: vi.fn(),
}));

import { deleteOrg, fetchOrgs } from "../../../api/admin";
import { OrgsTab } from "../OrgsTab";

const prompt = vi.fn();

beforeEach(() => {
  localStorage.clear();
  prompt.mockReset();
  vi.stubGlobal("prompt", prompt);
  vi.mocked(deleteOrg).mockReset().mockResolvedValue(undefined);
  vi.mocked(fetchOrgs)
    .mockReset()
    .mockResolvedValue([org("acme", "Acme"), org("globex", "Globex")]);
});
afterEach(() => vi.unstubAllGlobals());

async function openDelete() {
  render(<OrgsTab title="Admin — Orgs" />);
  fireEvent.click(await screen.findByTestId("org-row-acme"));
  fireEvent.click(await screen.findByTestId("org-delete-acme"));
  return screen.findByRole("dialog", { name: "Delete Acme" });
}

const typeId = (value: string) =>
  fireEvent.change(screen.getByTestId("org-delete-id"), { target: { value } });

describe("deleting an org in Admin > Orgs", () => {
  it("asks for the org's id in a form dialog, not the browser's prompt", async () => {
    const dialog = await openDelete();
    expect(prompt).not.toHaveBeenCalled();
    const form = within(dialog).getByTestId("org-delete-form");
    expect(form).toHaveClass("form-layout");
    expect(form).toHaveTextContent("Type acme to confirm");
    expect(within(form).getByRole("textbox", { name: /^ID/ })).toBeRequired();
    expect(deleteOrg).not.toHaveBeenCalled();
  });

  it("marks an empty or wrong id at the field and deletes nothing", async () => {
    await openDelete();
    const field = screen.getByTestId("org-delete-id");
    fireEvent.click(screen.getByTestId("org-delete-submit"));
    expect(field).toBeInvalid();
    expect(field).toHaveFocus();

    typeId("globex");
    fireEvent.click(screen.getByTestId("org-delete-submit"));
    expect(field).toBeInvalid();
    expect(field).toHaveAccessibleDescription("Type acme to confirm");
    expect(deleteOrg).not.toHaveBeenCalled();

    typeId("acme");
    expect(field).toBeValid();
  });

  it("deletes the org once its id is typed, and closes the dialog and the panel", async () => {
    await openDelete();
    typeId("acme");
    vi.mocked(fetchOrgs).mockResolvedValue([org("globex", "Globex")]);
    fireEvent.click(screen.getByTestId("org-delete-submit"));
    await waitFor(() => expect(deleteOrg).toHaveBeenCalledWith("acme", "acme"));
    await waitFor(() => expect(screen.queryByTestId("org-row-acme")).toBeNull());
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(screen.queryByTestId("org-detail-acme")).toBeNull();
  });

  it("keeps the dialog open and says why when the server refuses", async () => {
    vi.mocked(deleteOrg).mockRejectedValue(new Error("org is busy"));
    const dialog = await openDelete();
    typeId("acme");
    fireEvent.click(screen.getByTestId("org-delete-submit"));
    expect(await within(dialog).findByTestId("form-problem")).toHaveTextContent("org is busy");
    expect(screen.getByTestId("org-row-acme")).toBeInTheDocument();
  });

  it("deletes nothing on Cancel, and asks again from an empty field", async () => {
    const dialog = await openDelete();
    typeId("acme");
    fireEvent.click(within(dialog).getByRole("button", { name: /Cancel/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(deleteOrg).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("org-delete-acme"));
    expect(await screen.findByTestId("org-delete-id")).toHaveValue("");
  });
});
