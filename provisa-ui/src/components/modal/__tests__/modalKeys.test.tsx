// Copyright (c) 2026 Kenneth Stott
// Canary: 2e8b6d40-91c7-4a53-b8f2-6d0c47a915e3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2369: a dialog's buttons carry keyboard shortcuts and show them.

import { describe, it, expect, vi } from "vitest";
import { Textarea } from "@mantine/core";
import { fireEvent, render, screen } from "../../../test-utils/render";
import { ModalLayout } from "../ModalLayout";
import { FormFooter } from "../../form/FormLayout";
import { DestructiveConfirmButton } from "../../form/DestructiveConfirmButton";
import { IS_MAC, isMacPlatform, submitKeyLabel } from "../modalKeys";

const submitKey = (): { key: string; metaKey: boolean; ctrlKey: boolean } => ({
  key: "Enter",
  metaKey: IS_MAC,
  ctrlKey: !IS_MAC,
});

describe("modal shortcuts (REQ-2369)", () => {
  it("submits from a text area on the submit shortcut and shows it on Save", async () => {
    const onSave = vi.fn();
    render(
      <ModalLayout opened onClose={() => {}} title="T">
        <Textarea aria-label="notes" />
        <FormFooter onSave={onSave} onCancel={() => {}} />
      </ModalLayout>,
    );
    const area = await screen.findByLabelText("notes");
    const save = await screen.findByRole("button", { name: /save/i });
    expect(save.textContent).toContain(submitKeyLabel(IS_MAC));
    fireEvent.keyDown(area, submitKey());
    expect(onSave).toHaveBeenCalledTimes(1);
  });

  it("closes on Esc and Cancel shows Esc", async () => {
    const onClose = vi.fn();
    render(
      <ModalLayout opened onClose={onClose} title="T">
        <Textarea aria-label="notes" />
        <FormFooter onSave={() => {}} onCancel={onClose} />
      </ModalLayout>,
    );
    const area = await screen.findByLabelText("notes");
    const cancel = await screen.findByRole("button", { name: /cancel/i });
    expect(cancel.textContent).toContain("Esc");
    fireEvent.keyDown(area, { key: "Escape" });
    expect(onClose).toHaveBeenCalled();
  });

  it("sends the submit shortcut of a destructive dialog to Cancel", async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(
      <ModalLayout opened onClose={() => {}} title="T">
        <Textarea aria-label="notes" />
        <FormFooter
          onCancel={onCancel}
          action={<DestructiveConfirmButton onClick={onConfirm}>Delete</DestructiveConfirmButton>}
        />
      </ModalLayout>,
    );
    const area = await screen.findByLabelText("notes");
    const del = await screen.findByRole("button", { name: /delete/i });
    expect(del.textContent).not.toContain(submitKeyLabel(IS_MAC));
    fireEvent.keyDown(area, submitKey());
    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(onConfirm).not.toHaveBeenCalled();
  });

  it("the destructive flag sends it to Cancel for any action", async () => {
    const onApply = vi.fn();
    const onCancel = vi.fn();
    render(
      <ModalLayout opened onClose={() => {}} title="T">
        <Textarea aria-label="notes" />
        <FormFooter destructive onCancel={onCancel} action={<button onClick={onApply}>Retire</button>} />
      </ModalLayout>,
    );
    fireEvent.keyDown(await screen.findByLabelText("notes"), submitKey());
    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(onApply).not.toHaveBeenCalled();
  });

  it("presses an action that is not a Save", async () => {
    const onApply = vi.fn();
    render(
      <ModalLayout opened onClose={() => {}} title="T">
        <Textarea aria-label="notes" />
        <FormFooter onCancel={() => {}} action={<button onClick={onApply}>Apply</button>} />
      </ModalLayout>,
    );
    fireEvent.keyDown(await screen.findByLabelText("notes"), submitKey());
    expect(onApply).toHaveBeenCalledTimes(1);
  });

  it("names the key by platform", () => {
    expect(isMacPlatform("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)")).toBe(true);
    expect(isMacPlatform("Mozilla/5.0 (X11; Linux x86_64)")).toBe(false);
    expect(submitKeyLabel(true)).toBe("⌘↵");
    expect(submitKeyLabel(false)).toBe("Ctrl+↵");
  });
});
