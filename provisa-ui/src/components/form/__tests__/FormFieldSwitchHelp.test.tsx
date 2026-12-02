// Copyright (c) 2026 Kenneth Stott
// Canary: b9a2870e-2103-43db-b76e-34c7ad707781
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A file of its own: React reports an unknown DOM attribute once per process, so a warning raised
// by an earlier test in a shared file would hide this one.

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, it, expect, vi } from "vitest";
import { Checkbox, Switch } from "@mantine/core";
import { fireEvent, render, screen } from "../../../test-utils/render";
import { FormField, FormLayout } from "../FormLayout";

describe("a field's help on a switch", () => {
  it("gives the switch no prop its element does not take", () => {
    // A Switch has no asterisk to drop: handed `withAsterisk`, it set it on its <input>, and React
    // warned of an unknown attribute -- an uncaught browser error to the e2e suite (a fake's
    // "stable" switch, on the Test data deep dive's path).
    const spy = vi.spyOn(console, "error").mockImplementation(() => {});
    render(
      <FormLayout>
        <FormField size="short" help="The same fake every run.">
          <Switch label="Stable" />
        </FormField>
      </FormLayout>,
    );
    const warned = spy.mock.calls.map((c) => c.join(" ")).filter((m) => /withAsterisk/i.test(m));
    spy.mockRestore();
    expect(warned).toEqual([]);
  });
});

describe("a field's help text on a switch or a tick", () => {
  it.each([
    ["Switch", <Switch key="s" label="Closed" />],
    ["Checkbox", <Checkbox key="c" label="Closed" />],
  ])("shows the help text of a %s when its (?) is hovered", async (_name, control) => {
    render(
      <FormLayout>
        <FormField size="medium" help="Only the canonical sources mint rows.">
          {control}
        </FormField>
      </FormLayout>,
    );
    fireEvent.mouseEnter(screen.getByRole("img", { name: "Only the canonical sources mint rows." }));
    // jsdom lays nothing out, so the card is read as present, not as visible.
    expect(
      await screen.findByText("Only the canonical sources mint rows.", { selector: "p" }),
    ).toBeInTheDocument();
  });

  it("draws the (?) above the invisible input a switch or tick lays over its label", () => {
    // Mantine's Switch and Checkbox put their native <input> (opacity 0, position: absolute,
    // 100% x 100%) over the whole body of the label, the (?) included. A (?) with no stacking
    // level of its own sat under it: the pointer landed on the input and the card never opened.
    // jsdom applies no stylesheet, so the rule is read from the source.
    const css = readFileSync(resolve(__dirname, "../../../App.css"), "utf8");
    const rule = /(?:^|\n)\.form-help\s*\{([^}]*)\}/.exec(css);
    expect(rule).not.toBeNull();
    expect(rule![1]).toMatch(/position:\s*relative/);
    expect(rule![1]).toMatch(/z-index:\s*[1-9]/);
  });
});
