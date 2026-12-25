// Copyright (c) 2026 Kenneth Stott
// Canary: 1f013d28-4bb3-4a5a-9078-2dd01d59db37
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13 (amended 2026-12-19): a row shows a time relative to now ("21h ago"), with the
// exact time on hover. RelativeTime is the one component that draws it.

import { describe, expect, it } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen } from "../../test-utils/render";
import { RelativeTime } from "../RelativeTime";
import { exactTime, minuteTime, relativeTime } from "../timeWords";

const NOW = Date.parse("2026-12-19T12:00:00Z");
const HOUR = 3_600_000;
const DAY = 24 * HOUR;

describe("relativeTime", () => {
  it("says how long ago, in the largest whole unit", () => {
    expect(relativeTime(NOW - 21 * HOUR, "en", NOW)).toBe("21h ago");
    expect(relativeTime(NOW - 21.9 * HOUR, "en", NOW)).toBe("21h ago");
    expect(relativeTime(NOW - 5 * 60_000, "en", NOW)).toBe("5m ago");
    expect(relativeTime(NOW - 3 * DAY, "en", NOW)).toBe("3d ago");
    expect(relativeTime(NOW - 400 * DAY, "en", NOW)).toBe("last yr.");
  });

  it("says now for under a second, and in N for a future time", () => {
    expect(relativeTime(NOW, "en", NOW)).toBe("now");
    expect(relativeTime(NOW + 2 * HOUR, "en", NOW)).toBe("in 2h");
  });

  it("reads an ISO string, epoch milliseconds or a Date alike", () => {
    const iso = new Date(NOW - 2 * DAY).toISOString();
    expect(relativeTime(iso, "en", NOW)).toBe("2d ago");
    expect(relativeTime(new Date(iso), "en", NOW)).toBe("2d ago");
  });

  it("speaks the reader's language", () => {
    expect(relativeTime(NOW - 2 * DAY, "fr", NOW)).toBe("avant-hier");
  });

  it("refuses a value that is not a time", () => {
    expect(() => relativeTime("not a time", "en", NOW)).toThrow(/not a time/);
  });
});

describe("exactTime", () => {
  it("gives the date and the time of day", () => {
    const text = exactTime("2026-12-18T15:04:05Z", "en");
    expect(text).toMatch(/2026/);
    expect(text).toMatch(/Dec/);
    expect(text).toMatch(/:04:05/);
  });
});

describe("minuteTime", () => {
  it("gives the date and the time of day to the minute", () => {
    const text = minuteTime("2026-12-18T15:04:05Z", "en");
    expect(text).toMatch(/Dec 18, 2026|Dec 19, 2026/);
    expect(text).toMatch(/:04/);
    expect(text).not.toMatch(/:05/);
  });

  it("refuses a value that is not a time", () => {
    expect(() => minuteTime("not a time", "en")).toThrow(/not a time/);
  });
});

describe("RelativeTime", () => {
  it("shows the relative time in a <time> element, and the exact time on hover", async () => {
    const iso = new Date(Date.now() - 21 * HOUR - 60_000).toISOString();
    render(<RelativeTime value={iso} testId="t" />);
    const el = screen.getByTestId("t");
    expect(el.tagName).toBe("TIME");
    expect(el).toHaveAttribute("datetime", iso);
    expect(el).toHaveTextContent("21h ago");
    await userEvent.hover(el);
    expect(await screen.findByRole("tooltip")).toHaveTextContent(exactTime(iso, "en"));
  });
});
