// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 441ded97-7a7a-42a2-8999-bce076623eab
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2259: the row every count of Context Health's cards is drawn in. Its layout is measured in the
// browser by e2e/context-health-counts.spec.ts; here, that each count sits in the cell that keeps it
// whole, and its label in the one that gives way.

import { describe, expect, it, vi } from "vitest";
import { render, screen } from "../../../test-utils/render";

vi.mock("../../../context/AuthContext", () => ({ useAuth: () => ({ capabilities: [] }) }));

import { CountLine, CountRow } from "../HealthCard";

const NAME = "gql_remote__graphql-demo__assignmentsByBreed__breed";

describe("a card's counted row", () => {
  it.each([
    ["unlinked", <CountLine label={NAME} count={12345} testId="n" />],
    ["linked", <CountRow label={NAME} count={12345} href="/context/tags" testId="n" />],
  ])("keeps an %s count whole while its label wraps", (_kind, row) => {
    render(row);
    const cell = screen.getByTestId("n").closest("[data-count-cell]");
    expect(cell).toHaveTextContent("12345");
    expect(cell).toHaveStyle({ flex: "none", whiteSpace: "nowrap" });
    expect(screen.getByText(NAME).parentElement).toHaveStyle({ overflowWrap: "anywhere" });
  });
});
