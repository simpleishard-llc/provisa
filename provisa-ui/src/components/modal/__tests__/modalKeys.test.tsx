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

  it("Cancel shows Esc only while Esc closes the dialog", async () => {
    const { rerender } = render(
      <ModalLayout opened onClose={() => {}} title="T" closeOnEscape={false}>
        <FormFooter onSave={() => {}} onCancel={() => {}} />
      </ModalLayout>,
    );
    const cancel = await screen.findByRole("button", { name: /cancel/i });
    expect(cancel.textContent).not.toContain("Esc");
    rerender(
      <ModalLayout opened onClose={() => {}} title="T">
        <FormFooter onSave={() => {}} onCancel={() => {}} />
      </ModalLayout>,
    );
    expect((await screen.findByRole("button", { name: /cancel/i })).textContent).toContain("Esc");
  });

  it("a destructive dialog that Esc does not close keeps only the submit key on Cancel", async () => {
    const onConfirm = vi.fn();
    const onCancel = vi.fn();
    render(
      <ModalLayout opened onClose={() => {}} title="T" closeOnEscape={false}>
        <Textarea aria-label="notes" />
        <FormFooter
          onCancel={onCancel}
          action={<DestructiveConfirmButton onClick={onConfirm}>Delete</DestructiveConfirmButton>}
        />
      </ModalLayout>,
    );
    const cancel = await screen.findByRole("button", { name: /cancel/i });
    expect(cancel.textContent).not.toContain("Esc");
    expect(cancel.textContent).toContain(submitKeyLabel(IS_MAC));
    fireEvent.keyDown(await screen.findByLabelText("notes"), submitKey());
    expect(onCancel).toHaveBeenCalledTimes(1);
    expect(onConfirm).not.toHaveBeenCalled();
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
        <FormFooter
          destructive
          onCancel={onCancel}
          action={<button onClick={onApply}>Retire</button>}
        />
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
    expect(submitKeyLabel(true)).toBe("\u2318\u23CE");
    expect(submitKeyLabel(false)).toBe("Ctrl+Enter");
  });

  it("shows each hint as plain muted text, not as a key cap", async () => {
    render(
      <ModalLayout opened onClose={() => {}} title="T">
        <FormFooter onSave={() => {}} onCancel={() => {}} />
      </ModalLayout>,
    );
    const save = await screen.findByRole("button", { name: /save/i });
    const cancel = await screen.findByRole("button", { name: /cancel/i });
    for (const [button, keys] of [
      [save, submitKeyLabel(IS_MAC)],
      [cancel, "Esc"],
    ] as const) {
      expect(button.querySelector("kbd, .mantine-Kbd-root")).toBeNull();
      const hint = button.querySelector<HTMLElement>(".modal-key-hint");
      expect(hint?.tagName).toBe("SPAN");
      expect(hint?.textContent).toBe(keys);
      expect(hint?.classList.contains("mantine-Text-root")).toBe(true);
      expect(hint?.style.color).toBe("inherit");
      expect(hint?.style.opacity).toBe("0.7");
      expect(hint?.dataset.size).toBe("sm");
    }
  });
});
