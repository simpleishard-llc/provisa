// Copyright (c) 2027 Kenneth Stott
// Canary: c25775dd-b9e6-4405-a928-c82877261e89
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// @vitest-environment node

// REQ-2286: the privacy page lists everything the site collects, the contact form included, and
// the number it states is the number it lists.

import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import path from "node:path";

const html = readFileSync(path.resolve(__dirname, "../../../site/privacy.html"), "utf8");
const NUMBERS = ["Zero", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten"];

const collected = /<h2>What we collect<\/h2>\s*<p>(\w+) things, and nothing beyond them:<\/p>\s*<ul>(.*?)<\/ul>/s.exec(html);
const items = [...(collected?.[2] ?? "").matchAll(/<li>(.*?)<\/li>/gs)].map((m) => m[1].replace(/\s+/g, " ").trim());

describe("REQ-2286 privacy page", () => {
  it("describes itself to search engines in the agreed words", () => {
    const head = /<head>(.*?)<\/head>/s.exec(html)?.[1] ?? "";
    const descriptions = [...head.matchAll(/<meta (?:name|property)="(?:\w+:)?description" content="([^"]*)"/g)].map((m) => m[1]);
    expect(descriptions).toEqual(["What Provisa collects, why, and how to control it."]);
  });

  it("lists as many things as it says it collects", () => {
    expect(items.length).toBeGreaterThan(0);
    expect(collected?.[1]).toBe(NUMBERS[items.length]);
  });

  it("names the contact form's fields, who carries them and what they are for", () => {
    expect(items).toContain(
      "If you send us a message, we receive the <strong>name, email address, company and message</strong> " +
        "you enter by email through Resend, and we use them only to answer you.",
    );
  });

  it("names every sub-processor", () => {
    expect(html.replace(/\s+/g, " ")).toContain(
      "Firebase, Cloudflare, Resend and Microsoft (for meeting bookings) process data",
    );
  });
});
