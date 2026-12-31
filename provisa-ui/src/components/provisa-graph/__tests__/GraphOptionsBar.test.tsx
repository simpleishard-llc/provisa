// Copyright (c) 2026 Kenneth Stott
// Canary: 402b8cd7-1b93-4ab3-a911-8f4fd1ed2a6b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2239: what a layered graph draws besides is chosen by checkboxes, together in one group.

import { describe, expect, it } from "vitest";
import { MantineProvider } from "@mantine/core";
import { render } from "@testing-library/react";
import { within } from "../../../test-utils/render";
import { theme } from "../../../theme/theme";
import { GraphOptionsBar } from "../GraphOptionsBar";
import { ParameterizedToggle } from "../ParameterizedToggle";

describe("a graph's checkboxes", () => {
  it("are Parameterized tables, Withdrawn and Orphans, in one group, drawn square", () => {
    const { getByTestId } = render(
      <MantineProvider theme={theme}>
        <GraphOptionsBar
          testId="g"
          options={{ detail: "key", routing: "bezier", gridSnap: 0, showOrphans: true }}
          onOptions={() => undefined}
          groupIds={[]}
          collapsed={new Set()}
          onCollapsedChange={() => undefined}
          parameterized={
            <ParameterizedToggle
              testId="g"
              held
              include={false}
              onChange={() => undefined}
              hidden={10}
            />
          }
          showWithdrawn={{ shown: false, onChange: () => undefined }}
        />
      </MantineProvider>,
    );
    const boxes = within(getByTestId("g-shown")).getAllByRole("checkbox");
    expect(boxes.map((b) => (b as HTMLInputElement).labels?.[0].textContent)).toEqual([
      "Parameterized tables (10)",
      "Withdrawn",
      "Orphans",
    ]);
    for (const box of boxes)
      expect(box.closest<HTMLElement>(".mantine-Checkbox-root")?.outerHTML).toContain(
        "--checkbox-radius: var(--mantine-radius-xs)",
      );
  });
});
