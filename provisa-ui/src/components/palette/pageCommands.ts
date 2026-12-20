// Copyright (c) 2026 Kenneth Stott
// Canary: 8c1e5a39-4d72-4b06-9f3a-2e6d8b7c1a54
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 14: the commands of the page on screen, as the command palette offers them. Every
// PageCommand registers itself here while it is mounted (in its page's header row or in the row's
// (...) menu, which keeps its items mounted), so each page's commands reach the palette with no
// list of its own to keep. Running one presses its control.

import { useSyncExternalStore } from "react";

export interface PaletteCommand {
  id: number;
  /** What the command does: the PageCommand's description. */
  description: string;
  /** The element holding the command's control. */
  element: HTMLElement;
}

let next = 1;
let commands: readonly PaletteCommand[] = [];
const listeners = new Set<() => void>();

function changed(): void {
  for (const listener of listeners) listener();
}

/** Adds the command held by `element`; the returned function takes it away. */
export function registerPageCommand(description: string, element: HTMLElement): () => void {
  const command: PaletteCommand = { id: next++, description, element };
  commands = [...commands, command];
  changed();
  return () => {
    commands = commands.filter((c) => c.id !== command.id);
    changed();
  };
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The commands of the page on screen, in the order they mounted. */
export function usePageCommands(): readonly PaletteCommand[] {
  return useSyncExternalStore(subscribe, () => commands);
}

/** The control a command's element holds: the first button or link in it. */
export function commandControl(element: HTMLElement): HTMLElement | null {
  return element.querySelector<HTMLElement>("button, a[href], [role='button']");
}

/** The name the command's control is known by: its label, or its text. */
export function commandName(element: HTMLElement): string {
  const control = commandControl(element);
  if (control === null) return "";
  const label = control.getAttribute("aria-label");
  return (label ?? control.textContent ?? "").trim();
}

/** Runs the command: presses its control. */
export function runPageCommand(command: PaletteCommand): void {
  const control = commandControl(command.element);
  if (control === null) throw new Error(`the command "${command.description}" holds no control`);
  control.click();
}
