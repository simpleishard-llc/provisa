// Copyright (c) 2026 Kenneth Stott
// Canary: d746d5fb-9de3-4871-afd4-aadbfe397278
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "../test-utils/render";
import i18n from "../i18n";
import { ConfirmDialog } from "../components/ConfirmDialog";

const t = i18n.getFixedT("en");

describe("ConfirmDialog", () => {
  const defaultProps = {
    title: "Delete this item?",
    consequence: "This action cannot be undone.",
    onConfirm: vi.fn(),
  };

  beforeEach(() => {
    defaultProps.onConfirm.mockReset();
  });

  const openDialog = () => fireEvent.click(screen.getByRole("button", { name: "Open Dialog" }));

  const renderDialog = () =>
    render(
      <ConfirmDialog {...defaultProps}>
        {(open) => <button onClick={open}>Open Dialog</button>}
      </ConfirmDialog>,
    );

  it("renders only the trigger element when closed", () => {
    renderDialog();
    expect(screen.getByRole("button", { name: "Open Dialog" })).toBeInTheDocument();
    expect(screen.queryByText("Delete this item?")).not.toBeInTheDocument();
    expect(screen.queryByText("This action cannot be undone.")).not.toBeInTheDocument();
  });

  it("opens an accessible dialog with title and consequence when triggered", async () => {
    renderDialog();
    openDialog();
    // Mantine Modal exposes role="dialog" — the a11y win over the old div.
    expect(await screen.findByRole("dialog")).toBeInTheDocument();
    expect(screen.getByText("Delete this item?")).toBeInTheDocument();
    expect(screen.getByText("This action cannot be undone.")).toBeInTheDocument();
  });

  it("shows Cancel and Confirm buttons when open", async () => {
    renderDialog();
    openDialog();
    expect(await screen.findByRole("button", { name: t("common.cancel") })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: t("common.confirm") })).toBeInTheDocument();
  });

  it("closes the dialog when Cancel is clicked", async () => {
    renderDialog();
    openDialog();
    fireEvent.click(await screen.findByRole("button", { name: t("common.cancel") }));
    await waitFor(() => expect(screen.queryByText("Delete this item?")).not.toBeInTheDocument());
  });

  it("calls onConfirm when Confirm is clicked", async () => {
    defaultProps.onConfirm.mockResolvedValue(undefined);
    renderDialog();
    openDialog();
    fireEvent.click(await screen.findByRole("button", { name: t("common.confirm") }));
    await waitFor(() => expect(defaultProps.onConfirm).toHaveBeenCalledTimes(1));
  });

  it("closes the dialog after onConfirm resolves", async () => {
    defaultProps.onConfirm.mockResolvedValue(undefined);
    renderDialog();
    openDialog();
    fireEvent.click(await screen.findByRole("button", { name: t("common.confirm") }));
    await waitFor(() => expect(screen.queryByText("Delete this item?")).not.toBeInTheDocument());
  });

  it("shows Processing... and disables actions while onConfirm is in flight", async () => {
    let resolveConfirm!: () => void;
    defaultProps.onConfirm.mockReturnValue(
      new Promise<void>((res) => {
        resolveConfirm = res;
      }),
    );
    renderDialog();
    openDialog();
    fireEvent.click(await screen.findByRole("button", { name: t("common.confirm") }));

    await waitFor(() =>
      expect(screen.getByRole("button", { name: t("common.processing") })).toBeInTheDocument(),
    );
    expect(screen.getByRole("button", { name: t("common.cancel") })).toBeDisabled();
    expect(screen.getByRole("button", { name: t("common.processing") })).toBeDisabled();

    resolveConfirm();
  });

  // REQ-2369: Cancel shows Esc only while Esc closes the dialog; in flight it does not.
  it("shows Esc on Cancel while open, and not while onConfirm is in flight", async () => {
    let resolveConfirm!: () => void;
    defaultProps.onConfirm.mockReturnValue(
      new Promise<void>((res) => {
        resolveConfirm = res;
      }),
    );
    renderDialog();
    openDialog();
    const cancel = await screen.findByRole("button", { name: t("common.cancel") });
    expect(cancel.textContent).toContain("Esc");
    fireEvent.click(screen.getByRole("button", { name: t("common.confirm") }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: t("common.processing") })).toBeInTheDocument(),
    );
    expect(screen.getByRole("button", { name: t("common.cancel") }).textContent).not.toContain(
      "Esc",
    );
    resolveConfirm();
  });

  it("closes the dialog on Escape", async () => {
    renderDialog();
    openDialog();
    const dialog = await screen.findByRole("dialog");
    fireEvent.keyDown(dialog, { key: "Escape", code: "Escape" });
    await waitFor(() => expect(screen.queryByText("Delete this item?")).not.toBeInTheDocument());
  });

  describe("the confirm is the shared destructive button (maintainer 2026-11-12)", () => {
    it("is filled red, white-lettered, the size of the Cancel beside it", async () => {
      renderDialog();
      openDialog();
      const confirm = await screen.findByRole("button", { name: t("common.confirm") });
      const cancel = screen.getByRole("button", { name: t("common.cancel") });
      expect(confirm).toHaveAttribute("data-variant", "filled");
      expect(confirm).toHaveAttribute("data-size", "sm");
      expect(confirm.getAttribute("style") ?? "").toContain("red");
      expect(cancel).toHaveAttribute("data-variant", "default");
      expect(cancel).toHaveAttribute("data-size", confirm.getAttribute("data-size"));
    });

    it("says what it does where the caller gives the word", async () => {
      render(
        <ConfirmDialog {...defaultProps} confirmLabel={t("common.delete")}>
          {(open) => <button onClick={open}>Open Dialog</button>}
        </ConfirmDialog>,
      );
      openDialog();
      expect(await screen.findByRole("button", { name: t("common.delete") })).toHaveAttribute(
        "data-variant",
        "filled",
      );
    });
  });

  // REQ-413: an action that destroys nothing (Accept all) asks through the same dialog, with a
  // confirm that is not the red destructive button.
  describe("the non-destructive form", () => {
    it("confirms with a filled button that is not red, and runs the action", async () => {
      render(
        <ConfirmDialog {...defaultProps} destructive={false} confirmLabel="Accept all">
          {(open) => <button onClick={open}>Open Dialog</button>}
        </ConfirmDialog>,
      );
      openDialog();
      const confirm = await screen.findByRole("button", { name: "Accept all" });
      expect(confirm).toHaveAttribute("data-tone", "confirm");
      expect(confirm).toHaveAttribute("data-variant", "filled");
      expect(confirm).toHaveAttribute("data-size", "sm");
      expect(confirm.getAttribute("style") ?? "").not.toContain("red");
      fireEvent.click(confirm);
      await waitFor(() => expect(defaultProps.onConfirm).toHaveBeenCalledTimes(1));
    });

    it("keeps the destructive form by default", async () => {
      renderDialog();
      openDialog();
      const confirm = await screen.findByRole("button", { name: t("common.confirm") });
      expect(confirm).toHaveAttribute("data-tone", "destructive");
    });
  });
});
