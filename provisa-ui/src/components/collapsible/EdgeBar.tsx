// Copyright (c) 2026 Kenneth Stott
// Canary: 5a23bdf0-ebe8-45d6-94a1-463db3802046
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { ReactNode, Ref } from "react";
import { UnstyledButton } from "@mantine/core";
import { Tip } from "../Tip";
import { shortcutAriaKeys, shortcutLabel } from "../shortcut/shortcuts";
import "./collapsible.css";

/**
 * REQ-2277 rule 11: the thin bar a collapsed detail panel leaves on its edge. It names what the
 * panel holds, read down the bar. Hovering it peeks the panel (`onPeek`); a click, or the panel
 * shortcut, pins the panel back (`onPin`). The bar's look is the side panel's handle (REQ-2239).
 */
export function EdgeBar({
  title,
  label,
  onPeek,
  onPin,
  testId,
  ref,
}: {
  /** What the collapsed panel holds. */
  title: ReactNode;
  /** The bar's name: what a click does. */
  label: string;
  onPeek: () => void;
  onPin: () => void;
  testId: string;
  ref?: Ref<HTMLButtonElement>;
}) {
  return (
    <Tip text={`${label} (${shortcutLabel("panel")})`} named position="left">
      <UnstyledButton
        ref={ref}
        className="provisa-edge-bar"
        aria-label={label}
        aria-expanded={false}
        aria-keyshortcuts={shortcutAriaKeys("panel")}
        onMouseEnter={onPeek}
        onClick={onPin}
        data-testid={testId}
      >
        <span className="provisa-edge-bar__chevron" aria-hidden="true">
          ‹
        </span>
        <span className="provisa-edge-bar__title">{title}</span>
      </UnstyledButton>
    </Tip>
  );
}
