// Copyright (c) 2026 Kenneth Stott
// Canary: 121c4f2a-a71a-4b36-bfa4-761b24773c07
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 17: a button with a keyboard shortcut shows it, in the key names of the viewer's
// OS (Cmd on macOS, Ctrl elsewhere), and the shortcut presses the button from anywhere on the page,
// an editor or a text box included, but not from inside an open dialog, whose own primary button
// takes the same keys.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { ShortcutActionIcon, ShortcutButton } from "../ShortcutButton";
import { shortcutAriaKeys, shortcutLabel } from "../shortcuts";

function pressRun(target: Window | Element = window) {
  fireEvent.keyDown(target, { key: "Enter", ctrlKey: true });
}

function button(onClick: () => void, extra: { disabled?: boolean; loading?: boolean } = {}) {
  render(
    <MantineProvider>
      <ShortcutButton shortcut="run" onClick={onClick} data-testid="b" {...extra}>
        Run
      </ShortcutButton>
      <textarea data-testid="editor" />
      <div role="dialog">
        <input data-testid="in-dialog" />
      </div>
    </MantineProvider>,
  );
}

describe("the shortcut registry", () => {
  it("names the run keys by OS", () => {
    expect(shortcutLabel("run", true)).toBe("⌘⏎");
    expect(shortcutLabel("run", false)).toBe("Ctrl+Enter");
    expect(shortcutAriaKeys("run", true)).toBe("Meta+Enter");
    expect(shortcutAriaKeys("run", false)).toBe("Control+Enter");
  });

  it("names the detail panel's keys by OS (REQ-2277 rule 11)", () => {
    expect(shortcutLabel("panel", true)).toBe("⌘\\");
    expect(shortcutLabel("panel", false)).toBe("Ctrl+\\");
    expect(shortcutAriaKeys("panel", true)).toBe("Meta+\\");
    expect(shortcutAriaKeys("panel", false)).toBe("Control+\\");
  });
});

describe("a shortcut button", () => {
  it("shows its shortcut in this OS's key names", () => {
    button(vi.fn());
    const b = screen.getByTestId("b");
    // jsdom's user agent is not a Mac's.
    expect(b.textContent).toContain("Ctrl+Enter");
    expect(b.textContent).not.toContain("⌘");
    expect(b).toHaveAttribute("aria-keyshortcuts", "Control+Enter");
  });

  it("is pressed by its shortcut, from the page or from a text box", () => {
    const run = vi.fn();
    button(run);
    pressRun();
    pressRun(screen.getByTestId("editor"));
    expect(run).toHaveBeenCalledTimes(2);
  });

  it("is not pressed by its shortcut while disabled or busy", () => {
    const run = vi.fn();
    button(run, { disabled: true });
    pressRun();
    expect(run).not.toHaveBeenCalled();
  });

  it("is not pressed by its shortcut while busy", () => {
    const run = vi.fn();
    button(run, { loading: true });
    pressRun();
    expect(run).not.toHaveBeenCalled();
  });

  it("leaves the keys to an open dialog", () => {
    const run = vi.fn();
    button(run);
    pressRun(screen.getByTestId("in-dialog"));
    expect(run).not.toHaveBeenCalled();
  });

  it("ignores Enter without the modifier", () => {
    const run = vi.fn();
    button(run);
    fireEvent.keyDown(window, { key: "Enter" });
    expect(run).not.toHaveBeenCalled();
  });
});

describe("a shortcut icon button", () => {
  function icon(onClick: () => void, disabled = false) {
    render(
      <MantineProvider>
        <ShortcutActionIcon
          shortcut="panel"
          label="Hide the panel"
          onClick={onClick}
          disabled={disabled}
          data-testid="i"
        >
          <span>x</span>
        </ShortcutActionIcon>
      </MantineProvider>,
    );
  }
  const pressPanel = () => fireEvent.keyDown(window, { key: "\\", ctrlKey: true });

  it("is named by its label and says its keys to assistive technology", () => {
    icon(vi.fn());
    const i = screen.getByTestId("i");
    expect(i).toHaveAccessibleName("Hide the panel");
    expect(i).toHaveAttribute("aria-keyshortcuts", "Control+\\");
  });

  it("is pressed by its shortcut", () => {
    const run = vi.fn();
    icon(run);
    pressPanel();
    expect(run).toHaveBeenCalledTimes(1);
  });

  it("is not pressed by its shortcut while disabled", () => {
    const run = vi.fn();
    icon(run, true);
    pressPanel();
    expect(run).not.toHaveBeenCalled();
  });
});
