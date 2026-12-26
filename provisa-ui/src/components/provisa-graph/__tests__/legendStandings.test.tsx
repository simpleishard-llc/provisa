// Copyright (c) 2026 Kenneth Stott
// Canary: 8c7eb00b-e160-461e-a49f-9e973293612c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459 (amended 2026-12-24): the legend shows a source of the entity and what refers to it, where
// they are drawn, told apart by more than color: a solid box, an outline with a dashed line.

import { describe, expect, it } from "vitest";
import { render, screen } from "../../../test-utils/render";
import { GraphLegend } from "../GraphLegend";

describe("the legend", () => {
  it("shows both, a reference with its dashed line", () => {
    render(
      <GraphLegend types={["table"]} standings={["source", "reference"]} typeName={(x) => x} />,
    );
    const source = screen.getByTestId("graph-legend-source");
    const reference = screen.getByTestId("graph-legend-reference");
    expect(source).toHaveTextContent("Source of the entity");
    expect(reference).toHaveTextContent("Refers to the entity");
    expect(source.querySelector(".pg-legend-dashes")).toBeNull();
    expect(reference.querySelector(".pg-legend-dashes")).not.toBeNull();
  });

  it("shows neither where no table is told apart", () => {
    render(<GraphLegend types={["table"]} standings={[]} typeName={(x) => x} />);
    expect(screen.queryByTestId("graph-legend-source")).toBeNull();
    expect(screen.queryByTestId("graph-legend-reference")).toBeNull();
  });
});
