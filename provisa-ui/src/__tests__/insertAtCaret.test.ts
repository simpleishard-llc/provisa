// Copyright (c) 2026 Kenneth Stott
// Canary: 2745daaf-3dca-4fa8-98d7-f049f7bf0afb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1795 (amended 2026-12-17, AVATARS AND EMOJI): an emoji picked beside the prompt box goes in
// at the caret, replacing any selection, and the caret lands right after it.

import { describe, it, expect } from "vitest";
import { insertAtCaret } from "../lib/insertAtCaret";

describe("insertAtCaret", () => {
  it("inserts at the caret", () => {
    expect(insertAtCaret("ab", 1, 1, "🎉")).toEqual({ value: "a🎉b", caret: 3 });
  });

  it("replaces the selection", () => {
    expect(insertAtCaret("hello world", 6, 11, "🌍")).toEqual({ value: "hello 🌍", caret: 8 });
  });

  it("counts the caret in UTF-16 units for a joined emoji", () => {
    const coder = "👩‍💻";
    const { value, caret } = insertAtCaret("x", 1, 1, coder);
    expect(value).toBe(`x${coder}`);
    expect(caret).toBe(1 + coder.length);
  });
});
