// Copyright (c) 2026 Kenneth Stott
// Canary: d3c9c641-0712-4348-a00b-b9dfe591055e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The one floating bar of controls over content: its copy icon, its order (the bin last, behind a
// divider only beside others), and that no page draws a hover bar of its own. How it shows and where
// it stands is CSS (hover-bar.css), read here from the source: jsdom lays nothing out.

import { describe, it, expect, vi } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { fireEvent, render, screen, waitFor } from "../../test-utils/render";
import { CopySymbolButton } from "../CopyButton";
import { HOVER_BAR_HOST, HoverBar, HoverBarButton } from "../HoverBar";
import { FrameQueryActions } from "../graph/FrameParts";
import { CanvasControls } from "../provisa-graph/CanvasControls";

const SRC = resolve(__dirname, "../..");
const css = (file: string) => readFileSync(resolve(SRC, file), "utf8");
const rule = (sheet: string, selector: string) => {
  const at = sheet.indexOf(`${selector} {`);
  expect(at, selector).toBeGreaterThanOrEqual(0);
  return sheet.slice(at, sheet.indexOf("}", at));
};

describe("the copy button beside other icon buttons", () => {
  it("draws the copy icon, then the check once copied, not a text character", async () => {
    Object.assign(navigator, { clipboard: { writeText: vi.fn(() => Promise.resolve()) } });
    render(<CopySymbolButton text="x" title="Copy query" />);
    const button = screen.getByRole("button", { name: "Copy query" });
    expect(button.querySelector("svg.lucide-copy")).not.toBeNull();
    expect(button.textContent).toBe("");
    fireEvent.click(button);
    await waitFor(() => expect(button.querySelector("svg.lucide-check")).not.toBeNull());
    expect(button).toHaveAccessibleName("Copied!");
  });
});

describe("a hover bar", () => {
  it("holds the bin last, behind a divider", () => {
    render(<FrameQueryActions query="q" onDelete={vi.fn()} />);
    const [copy, divider, bin, ...rest] = Array.from(
      screen.getByTestId("graph-frame-query-actions").children,
    );
    expect(copy).toHaveAttribute("data-testid", "copy-symbol-button");
    expect(divider).toHaveClass("hover-bar__divider");
    expect(bin).toHaveAttribute("data-testid", "graph-frame-delete");
    expect(rest).toEqual([]);
  });

  it("has no divider round a button that stands alone", () => {
    render(<FrameQueryActions query="q" />);
    expect(screen.getByTestId("graph-frame-query-actions").children).toHaveLength(1);
  });

  it("leaves the focus in its host's editor when a button is pressed, and only there", () => {
    render(
      <>
        <div className={HOVER_BAR_HOST}>
          <input aria-label="in" />
          <HoverBar>
            <HoverBarButton label="Clear" icon={null} />
          </HoverBar>
        </div>
        <input aria-label="out" />
      </>,
    );
    screen.getByLabelText("in").focus();
    // fireEvent returns false when the press's default, which moves the focus, is prevented.
    expect(fireEvent.mouseDown(screen.getByRole("button", { name: "Clear" }))).toBe(false);
    screen.getByLabelText("out").focus();
    expect(fireEvent.mouseDown(screen.getByRole("button", { name: "Clear" }))).toBe(true);
  });

  it("shares its surface with the canvases' stack of controls", () => {
    render(<CanvasControls testId="g">x</CanvasControls>);
    expect(screen.getByTestId("g-canvas-bar")).toHaveClass("hover-bar", "pg-controls");
    expect(rule(css("components/provisa-graph/canvas-controls.css"), ".pg-controls")).not.toMatch(
      /border|background|shadow/,
    );
  });

  it("shows on its own host's hover and on keyboard focus, and can be reached by Tab", () => {
    const sheet = css("components/hover-bar.css");
    expect(sheet).toMatch(
      /\.hover-bar-host:hover > \.hover-bar--row,\s*\.hover-bar--row:has\(:focus-visible\) \{\s*opacity: 1;/,
    );
    expect(sheet).not.toMatch(/display: none|visibility: hidden/);
  });

  // REQ-2431: a panel's commands show while the panel is hovered or holds the focus, and on a
  // touch screen, where nothing is hovered, they stay shown.
  it("shows while its host holds the focus, and always on a touch screen", () => {
    const sheet = css("components/hover-bar.css");
    expect(sheet).toMatch(
      /\.hover-bar-host:focus-within > \.hover-bar--row[,\s][^{]*\{\s*opacity: 1;/,
    );
    expect(sheet).toMatch(
      /@media \(hover: none\) \{\s*\.hover-bar--row:not\(\.hover-bar--centred\) \{\s*opacity: 1;\s*\}\s*\}/,
    );
    expect(css("components/provisa-graph/canvas-controls.css")).toMatch(
      /@media \(hover: none\) \{\s*\.pg-controls \{\s*opacity: 1;\s*\}\s*\}/,
    );
  });

  it("keeps one inset from its host's border on every side", () => {
    const row = rule(css("components/hover-bar.css"), "\n.hover-bar--row");
    expect(row).toContain("inset-block-start: var(--hover-bar-inset)");
    expect(row).toContain("inset-inline-end: var(--hover-bar-inset)");
    expect(css("components/hover-bar.css")).toContain(
      "--hover-bar-line: calc(var(--hover-bar-height) + 2 * var(--hover-bar-inset))",
    );
  });
});
