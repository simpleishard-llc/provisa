// Copyright (c) 2026 Kenneth Stott
// Canary: c220ff55-1cd2-4583-be19-1691b610c1b2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1795 (amended 2026-12-20, THE MEANINGS TABLE IS THE ONLY LIST): the English of
// chatPanel.replyEmoji.<key> is provisa/api/mcp/reply_emoji.json, not en/chatPanel.json. The locale
// tooling (scripts/locale-diff.mjs) reads it as such: a locale's translations of the meanings are
// neither extra keys nor untracked, and a changed meaning flags exactly its translations as stale.

import { describe, it, expect, beforeEach, afterEach } from "vitest";
import { mkdtempSync, mkdirSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { LOCALES, englishByTmKey, needed, problems } from "../../../scripts/locale-diff.mjs";

const write = (p: string, data: unknown) => writeFileSync(p, JSON.stringify(data));

let dir: string;
let locales: string;
let table: string;

const rows = (doneMeaning: string) => [
  { emoji: "a", key: "yes", meaning: "yes, agree" },
  { emoji: "b", key: "done", meaning: doneMeaning },
];

beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), "locale-diff-"));
  locales = join(dir, "locales");
  table = join(dir, "reply_emoji.json");
  mkdirSync(join(locales, "en"), { recursive: true });
  mkdirSync(join(locales, "xx"), { recursive: true });
  write(join(locales, "en.json"), { app: { title: "Title" } });
  write(join(locales, "en", "chatPanel.json"), { chatPanel: { send: "Send" } });
  write(join(locales, "xx.json"), { app: { title: "Titre" } });
  write(join(locales, "xx", "chatPanel.json"), {
    chatPanel: { send: "Envoyer", replyEmoji: { yes: "oui", done: "fait" } },
  });
  write(join(locales, "xx", ".tm.json"), {
    "xx.json::app.title": "Title",
    "xx/chatPanel.json::chatPanel.send": "Send",
    "xx/chatPanel.json::chatPanel.replyEmoji.yes": "yes, agree",
    "xx/chatPanel.json::chatPanel.replyEmoji.done": "done, approved",
  });
  write(table, rows("done, approved"));
});

afterEach(() => rmSync(dir, { recursive: true, force: true }));

describe("locale-diff reads reply_emoji.json as the English of chatPanel.replyEmoji", () => {
  it("validates a locale that translates the meanings", () => {
    expect(problems("xx", { locales, replyEmojiTable: table })).toEqual([]);
  });

  it("needs nothing when every meaning's translation is current", () => {
    expect(needed("xx", { locales, replyEmojiTable: table })).toEqual({});
  });

  it("a changed meaning flags exactly its translations", () => {
    write(table, rows("done, signed off"));
    expect(needed("xx", { locales, replyEmojiTable: table })).toEqual({
      "xx/chatPanel.json": { "chatPanel.replyEmoji.done": "done, signed off" },
    });
    expect(problems("xx", { locales, replyEmojiTable: table })).toEqual([]);
  });

  it("a row with no translation is missing", () => {
    write(table, [...rows("done, approved"), { emoji: "c", key: "later", meaning: "later" }]);
    expect(problems("xx", { locales, replyEmojiTable: table })).toEqual([
      "MISSING  xx/chatPanel.json :: chatPanel.replyEmoji.later",
    ]);
  });

  it("a translation of a key the table does not have is extra", () => {
    write(table, rows("done, approved").slice(0, 1));
    expect(problems("xx", { locales, replyEmojiTable: table })).toEqual([
      "EXTRA    xx/chatPanel.json :: chatPanel.replyEmoji.done",
    ]);
  });

  it("refuses an en/chatPanel.json that carries a second copy of a meaning", () => {
    write(join(locales, "en", "chatPanel.json"), { chatPanel: { send: "Send", replyEmoji: { yes: "yes" } } });
    expect(() => englishByTmKey("xx", { locales, replyEmojiTable: table })).toThrow(/carries chatPanel\.replyEmoji\.yes/);
  });

  it("every shipped locale validates against the real catalogs and table", () => {
    const shipped = readdirSync(LOCALES, { withFileTypes: true })
      .filter((d) => d.isDirectory() && d.name !== "en")
      .map((d) => d.name);
    expect(shipped.length).toBe(12);
    for (const lng of shipped) expect([lng, problems(lng)]).toEqual([lng, []]);
  });
});
