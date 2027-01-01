// Copyright (c) 2026 Kenneth Stott
// Canary: 5e0b7c92-41fd-4a6e-9d38-c7a1f26b8e04
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The buttons shown over content while the pointer is on it: one small floating bar, at the top end
// of the element that carries HOVER_BAR_HOST, its direct parent. One surface, border and shadow go
// round the group (hover-bar.css); the buttons inside have none of their own. A destructive button
// stands last, behind a HoverBarDivider when others stand beside it. The canvases' vertical stack
// (CanvasControls) is drawn on the same surface.

import type { ReactNode } from "react";
import { ActionIcon } from "@mantine/core";
import { Tip } from "./Tip";
import "./hover-bar.css";

/** The class of the element a bar floats over: the bar shows while the pointer is on it. */
export const HOVER_BAR_HOST = "hover-bar-host";
/** The size of every icon in a bar. */
export const HOVER_BAR_ICON = 14;

export function HoverBar({
  testId,
  label,
  className,
  children,
}: {
  testId?: string;
  /** Its name, for a bar that is a toolbar of its own. */
  label?: string;
  /** Where it stands, when that is not the host's top end. */
  className?: string;
  children: ReactNode;
}) {
  return (
    <div
      className={`hover-bar hover-bar--row${className ? ` ${className}` : ""}`}
      role={label ? "toolbar" : undefined}
      aria-label={label}
      data-testid={testId}
      // A press leaves the focus in the host's own editor: losing it, the editor would redraw
      // itself before the button is clicked.
      onMouseDown={(e) => {
        if (e.currentTarget.parentElement?.contains(document.activeElement)) e.preventDefault();
      }}
    >
      {children}
    </div>
  );
}

export function HoverBarButton({
  label,
  tip,
  icon,
  onClick,
  testId,
  className,
  pressed,
  disabled,
  changes,
}: {
  /** Its name, and its tooltip unless `tip` says more. */
  label: string;
  tip?: string;
  icon: ReactNode;
  onClick?: () => void;
  testId?: string;
  className?: string;
  pressed?: boolean;
  disabled?: boolean;
  /** Pressing it may change something: Polly asks the person first (uiActions). */
  changes?: boolean;
}) {
  return (
    <Tip text={tip ?? label} named={tip === undefined}>
      <ActionIcon
        type="button"
        variant={pressed ? "light" : "subtle"}
        className={`quiet-icon-btn${className ? ` ${className}` : ""}`}
        aria-label={label}
        aria-pressed={pressed}
        disabled={disabled}
        data-testid={testId}
        data-changes={changes}
        onClick={onClick}
      >
        {icon}
      </ActionIcon>
    </Tip>
  );
}

/** Sets a destructive button apart from the ones before it. */
export function HoverBarDivider() {
  return <span className="hover-bar__divider" aria-hidden />;
}
