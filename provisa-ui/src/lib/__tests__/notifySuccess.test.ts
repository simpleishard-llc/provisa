// Copyright (c) 2026 Kenneth Stott
// Canary: 45c44bbe-608f-47fb-938a-9234ad5eaa6c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2386: a success confirmation is a green toast that closes by itself.

import { describe, it, expect, vi, beforeEach } from "vitest";

const { show } = vi.hoisted(() => ({ show: vi.fn() }));
vi.mock("@mantine/notifications", () => ({ notifications: { show } }));

import { notifySuccess, SUCCESS_TOAST_MS } from "../notifySuccess";

describe("notifySuccess", () => {
  beforeEach(() => show.mockClear());

  it("shows one green notification that closes by itself after a few seconds", () => {
    notifySuccess("Saved.");
    expect(show).toHaveBeenCalledTimes(1);
    expect(show).toHaveBeenCalledWith({
      color: "green",
      message: "Saved.",
      autoClose: SUCCESS_TOAST_MS,
    });
    expect(SUCCESS_TOAST_MS).toBeGreaterThanOrEqual(2000);
    expect(SUCCESS_TOAST_MS).toBeLessThanOrEqual(8000);
  });

  it("carries a title when one is given", () => {
    notifySuccess("Body", "Created");
    expect(show).toHaveBeenCalledWith({
      color: "green",
      title: "Created",
      message: "Body",
      autoClose: SUCCESS_TOAST_MS,
    });
  });
});
