// Copyright (c) 2026 Kenneth Stott
// Canary: b6f3b8d1-6674-47f2-a715-facebfbc2df2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A page's create button (REQ-2277, maintainer 2026-12-19): it reads "+ <Thing>", the plus icon
// then the bare noun ("+ Term", "+ Table", "+ Tag"), never "New <thing>" or "Add <thing>". While the
// form it opens is shown, the button is its outlined close (X). The guard
// (__tests__/createButtonGuard.test.ts) requires every page head create action to be drawn by it.

import { forwardRef, type ComponentPropsWithoutRef } from "react";
import { Button, type ButtonProps } from "@mantine/core";
import { Plus, X } from "lucide-react";

export interface CreateButtonProps
  extends Omit<ButtonProps, "children" | "leftSection">,
    Omit<ComponentPropsWithoutRef<"button">, keyof ButtonProps | "children"> {
  /** The thing it creates, translated and bare ("Table"): the icon draws the plus. */
  label: string;
  /** The form it opens is shown: the button is that form's close. */
  open?: boolean;
  /** The close's accessible name; required with open. */
  closeLabel?: string;
}

export const CreateButton = forwardRef<HTMLButtonElement, CreateButtonProps>(function CreateButton(
  { label, open = false, closeLabel, variant, ...rest },
  ref,
) {
  if (open) {
    if (closeLabel === undefined) throw new Error("an open CreateButton needs its closeLabel");
    return (
      <Button ref={ref} {...rest} variant="outline" aria-label={closeLabel}>
        <X size={14} />
      </Button>
    );
  }
  return (
    <Button ref={ref} {...rest} variant={variant ?? "filled"} leftSection={<Plus size={14} />}>
      {label}
    </Button>
  );
});
