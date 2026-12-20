// Copyright (c) 2026 Kenneth Stott
// Canary: 029ee31f-f392-4287-bdc5-59742ca62c97
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277: a list's search box draws its magnifier on the input itself, so the icon sits centred on
// the box in any container. It was painted on the wrapper (.search-wrap::before at top: 50%); in a
// column (a Stack in a stretched grid cell, as on Context Health) the wrapper grew taller than the
// box and the icon sat below it. The wrapper also never grows past its content on the block axis.

import { readFileSync } from "fs";
import { resolve } from "path";
import { describe, expect, it } from "vitest";
import { render, screen } from "../../../test-utils/render";
import { FilterInput } from "../FilterInput";

const css = readFileSync(resolve(__dirname, "../../../App.css"), "utf8");
const rule = (selector: string): string | null => {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const m = new RegExp(`(?:^|\\n)${escaped}\\s*\\{([^}]*)\\}`).exec(css);
  return m === null ? null : m[1];
};

describe("a list's search box icon", () => {
  it("is the input's own left section, inside the box", () => {
    render(<FilterInput value="" onChange={() => undefined} />);
    const icon = screen.getByTestId("filter-input-icon");
    const input = screen.getByTestId("filter-input");
    // Mantine positions a left section against the input's own wrapper, which holds only the
    // input, so the icon is centred on the box whatever height the outer wrapper takes.
    const section = icon.closest("[data-position='left']");
    expect(section).not.toBeNull();
    expect(section?.parentElement).toBe(input.parentElement);
  });

  it("is not painted on the wrapper", () => {
    expect(rule(".search-wrap::before")).toBeNull();
  });

  it("sits in a wrapper that never grows taller than its content", () => {
    const wrap = rule(".search-wrap");
    expect(wrap).not.toBeNull();
    // In a column the wrapper's flex grow runs on the block axis; max-height clamps it there.
    expect(wrap).toMatch(/max-height:\s*max-content;/);
  });
});
