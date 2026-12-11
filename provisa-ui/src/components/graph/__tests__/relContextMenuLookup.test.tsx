// Copyright (c) 2026 Kenneth Stott
// Canary: 4a9e2c71-8d35-4b06-b1f7-6c3d9a5e0b82
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2371 (LOOKUP DRAWS DOTTED): the right-click line menu shows the style the graph draws, so an
// un-overridden lookup type reads dotted, and a style the user set still wins.

import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import { RelContextMenu } from "../graph-context-menus";
import type { RelLineOverride } from "../graph-model";

const open = (type: string, overrides: Record<string, RelLineOverride>) =>
  render(
    <MantineProvider>
      <RelContextMenu
        menu={{ x: 0, y: 0, type }}
        relLineOverrides={overrides}
        lookups={new Set(["USES_CODE"])}
        onRelLineChange={vi.fn()}
        onClose={vi.fn()}
      />
    </MantineProvider>,
  );

const checked = () =>
  (screen.getAllByRole("radio") as HTMLInputElement[]).find((r) => r.checked)?.value;

describe("the relationship line menu", () => {
  it("shows dotted for a lookup type nothing is set on", () => {
    open("USES_CODE", {});
    expect(checked()).toBe("dotted");
  });

  it("shows solid for a non-lookup type nothing is set on", () => {
    open("SAME_AS", {});
    expect(checked()).toBe("solid");
  });

  it("shows the style the user set on a lookup type", () => {
    open("USES_CODE", { USES_CODE: { width: 3, style: "dashed" } });
    expect(checked()).toBe("dashed");
  });
});
