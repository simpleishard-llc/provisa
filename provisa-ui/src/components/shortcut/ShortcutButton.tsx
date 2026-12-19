// Copyright (c) 2026 Kenneth Stott
// Canary: bad7446f-b1a6-4a7b-9a08-5bca6a909fcb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 17: a button with a keyboard shortcut shows it. The one way a page binds a
// shortcut to a button: the button binds the registry's keys while it can be pressed and shows
// them after its label, in the viewer's OS key names, as a dialog's Save does (KeyHint, REQ-2369).

import type { ComponentPropsWithoutRef } from "react";
import { Button, type ButtonProps } from "@mantine/core";
import { KeyHint } from "../modal/KeyHint";
import { shortcutAriaKeys, shortcutLabel, useShortcut, type ShortcutId } from "./shortcuts";

/** The registry's label for a shortcut, drawn as a dialog button's key hint. */
export function ShortcutHint({ shortcut }: { shortcut: ShortcutId }) {
  return <KeyHint keys={shortcutLabel(shortcut)} testId={`shortcut-hint-${shortcut}`} />;
}

type ShortcutButtonProps = Omit<ButtonProps, "rightSection"> &
  Omit<ComponentPropsWithoutRef<"button">, keyof ButtonProps | "onClick"> & {
    shortcut: ShortcutId;
    onClick: () => void;
  };

export function ShortcutButton({ shortcut, onClick, disabled, loading, ...rest }: ShortcutButtonProps) {
  useShortcut(shortcut, onClick, !disabled && !loading);
  return (
    <Button
      {...rest}
      disabled={disabled}
      loading={loading}
      onClick={onClick}
      rightSection={<ShortcutHint shortcut={shortcut} />}
      aria-keyshortcuts={shortcutAriaKeys(shortcut)}
    />
  );
}
