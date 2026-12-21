// Copyright (c) 2026 Kenneth Stott
// Canary: 90e8c04d-5032-436d-af29-00f29112ca0a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13: the one status badge names its status in its tone's colour and may carry a count.

import { describe, expect, it } from "vitest";
import { render, screen } from "../../test-utils/render";
import { StatusBadge } from "../StatusBadge";

describe("StatusBadge", () => {
  it("names the status and keeps its raw value and tone", () => {
    render(<StatusBadge status="draft" label="Draft" tone="pending" testId="b" />);
    const badge = screen.getByTestId("b");
    expect(badge).toHaveTextContent("Draft");
    expect(badge).toHaveAttribute("data-status", "draft");
    expect(badge).toHaveAttribute("data-tone", "pending");
    expect(badge.querySelector("[data-count]")).toBeNull();
  });

  it("carries a count before its label", () => {
    render(<StatusBadge status="pending" label="pending" tone="pending" count={3} testId="b" />);
    const badge = screen.getByTestId("b");
    expect(badge).toHaveTextContent("3 pending");
    expect(badge.querySelector("[data-count]")).toHaveAttribute("data-count", "3");
  });

  it("shows a zero count rather than dropping it", () => {
    render(<StatusBadge status="failed" label="failed" tone="error" count={0} testId="b" />);
    expect(screen.getByTestId("b")).toHaveTextContent("0 failed");
  });

  it("colours each tone differently", () => {
    render(
      <>
        <StatusBadge status="a" label="A" tone="ok" testId="ok" />
        <StatusBadge status="b" label="B" tone="error" testId="error" />
      </>,
    );
    expect(screen.getByTestId("ok").getAttribute("style")).not.toEqual(
      screen.getByTestId("error").getAttribute("style"),
    );
  });
});
