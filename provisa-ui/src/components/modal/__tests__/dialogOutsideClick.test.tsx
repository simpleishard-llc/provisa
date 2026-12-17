// Copyright (c) 2026 Kenneth Stott
// Canary: 8995f250-13b7-424a-ab4b-31f27113bab6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-16, DIALOGS AND POLLY), rule one, done once in ModalLayout: a form
// dialog never closes on a click outside it (only Cancel, its close button or Escape close it);
// confirmations and pickers still close on an outside click.

import { describe, it, expect, vi } from "vitest";
import { Text, TextInput } from "@mantine/core";
import { fireEvent, render, screen } from "../../../test-utils/render";
import { ModalLayout } from "../ModalLayout";
import { FormFooter, FormField, FormLayout } from "../../form/FormLayout";

/** The overlay of the dialog with test id `id`: a click on it is a click outside the dialog. */
async function overlayOf(id: string): Promise<HTMLElement> {
  const root = await screen.findByTestId(id);
  const overlay = root.querySelector<HTMLElement>(".mantine-Modal-overlay");
  if (overlay === null) throw new Error(`dialog ${id} has no overlay`);
  return overlay;
}

describe("a click outside a dialog (REQ-2277, amended 2026-12-16)", () => {
  it("never closes a form dialog: its typed input is kept", async () => {
    const onClose = vi.fn();
    render(
      <ModalLayout opened onClose={onClose} title="New entity" data-testid="form-dialog">
        <FormLayout>
          <FormField size="long">
            <TextInput label="Name" data-testid="form-name" />
          </FormField>
        </FormLayout>
        <FormFooter onSave={() => {}} onCancel={onClose} />
      </ModalLayout>,
    );
    const name = await screen.findByTestId("form-name");
    fireEvent.change(name, { target: { value: "customer" } });
    fireEvent.click(await overlayOf("form-dialog"));
    expect(onClose).not.toHaveBeenCalled();
    expect(screen.getByTestId("form-name")).toHaveValue("customer");
  });

  it("never closes a form dialog even when its caller allows outside clicks", async () => {
    const onClose = vi.fn();
    render(
      <ModalLayout
        opened
        onClose={onClose}
        title="Rename"
        closeOnClickOutside
        data-testid="prompt-dialog"
      >
        <TextInput label="Name" />
      </ModalLayout>,
    );
    fireEvent.click(await overlayOf("prompt-dialog"));
    expect(onClose).not.toHaveBeenCalled();
  });

  it("closes a form dialog on Escape", async () => {
    const onClose = vi.fn();
    render(
      <ModalLayout opened onClose={onClose} title="New entity">
        <TextInput label="Name" data-testid="form-name" />
      </ModalLayout>,
    );
    fireEvent.keyDown(await screen.findByTestId("form-name"), { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("closes a confirmation", async () => {
    const onClose = vi.fn();
    render(
      <ModalLayout opened onClose={onClose} title="Delete?" data-testid="confirm-dialog">
        <Text>This deletes the table.</Text>
        <FormFooter onCancel={onClose} action={<button type="button">Delete</button>} />
      </ModalLayout>,
    );
    fireEvent.click(await overlayOf("confirm-dialog"));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("closes a picker whose only field is its search box", async () => {
    const onClose = vi.fn();
    render(
      <ModalLayout opened onClose={onClose} title="Source type" data-testid="picker-dialog">
        <TextInput type="search" aria-label="Search" />
        <button type="button">PostgreSQL</button>
      </ModalLayout>,
    );
    fireEvent.click(await overlayOf("picker-dialog"));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("keeps a confirmation open while its caller says so", async () => {
    const onClose = vi.fn();
    render(
      <ModalLayout
        opened
        onClose={onClose}
        title="Deleting"
        closeOnClickOutside={false}
        data-testid="busy-dialog"
      >
        <Text>Deleting the table.</Text>
      </ModalLayout>,
    );
    fireEvent.click(await overlayOf("busy-dialog"));
    expect(onClose).not.toHaveBeenCalled();
  });
});
