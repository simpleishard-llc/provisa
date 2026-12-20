// Copyright (c) 2026 Kenneth Stott
// Canary: 180ffe27-b7b0-47a9-8c89-073834674fd1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1795 (amended 2026-12-19, A MEANING FOR EACH EMOJI; 2026-12-20, THE MEANINGS TABLE IS THE
// ONLY LIST): the picker's reply emoji come from the one table Polly reads
// (provisa/api/mcp/reply_emoji.json). They lead as a Replies row, each named and tipped by its
// meaning, and they are not repeated in the grid below.

import { readFileSync, readdirSync, existsSync } from "node:fs";
import { join, resolve } from "node:path";
import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../../test-utils/render";
import i18n from "../../i18n";
import { EmojiPicker } from "../EmojiPicker";

type Row = { emoji: string; key: string; meaning: string };
const TABLE: Row[] = JSON.parse(
  readFileSync(resolve(__dirname, "../../../../provisa/api/mcp/reply_emoji.json"), "utf8"),
);
const LOCALES = resolve(__dirname, "../../i18n/locales");

// jsdom leaves the floating dropdown at display: none (it measures no layout), so a role query
// counts its buttons as hidden; the accessible name is computed the same way either way.
const byName = (name: string) => screen.getByRole("button", { name, hidden: true });

async function openPicker(onPick = vi.fn()) {
  render(<EmojiPicker onPick={onPick} />);
  fireEvent.click(screen.getByTestId("chat-panel-emoji"));
  await screen.findByTestId("chat-panel-emoji-picker");
  return onPick;
}

describe("EmojiPicker replies", () => {
  it("leads with the table's emoji, in its order, under a Replies label", async () => {
    await openPicker();
    const replies = screen.getByTestId("emoji-replies");
    expect(within(replies).getByText("Replies")).toBeInTheDocument();
    const shown = within(replies)
      .getAllByTestId("emoji-option")
      .map((b) => b.textContent);
    expect(shown).toEqual(TABLE.map((r) => r.emoji));
    const picker = screen.getByTestId("chat-panel-emoji-picker");
    const grid = screen.getByTestId("emoji-grid");
    expect(
      replies.compareDocumentPosition(grid) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(picker.contains(grid)).toBe(true);
  });

  it("names each reply emoji by its meaning", async () => {
    await openPicker();
    for (const row of TABLE)
      expect(byName(row.meaning)).toHaveTextContent(row.emoji);
  });

  it("shows each reply emoji's meaning as its tooltip", async () => {
    await openPicker();
    for (const row of TABLE) {
      const button = byName(row.meaning);
      fireEvent.mouseEnter(button);
      expect(await screen.findByRole("tooltip")).toHaveTextContent(row.meaning);
      fireEvent.mouseLeave(button);
      await waitFor(() => expect(screen.queryByRole("tooltip")).toBeNull());
    }
  });

  it("keeps the table's emoji out of the grid", async () => {
    await openPicker();
    const grid = within(screen.getByTestId("emoji-grid"))
      .getAllByTestId("emoji-option")
      .map((b) => b.textContent);
    expect(grid.length).toBeGreaterThan(0);
    for (const row of TABLE) expect(grid).not.toContain(row.emoji);
  });

  it("inserts a reply emoji when picked", async () => {
    const onPick = await openPicker();
    fireEvent.click(byName(TABLE[0].meaning));
    expect(onPick).toHaveBeenCalledWith(TABLE[0].emoji);
  });

  it("reads the English meanings from the table, not from a catalog of its own", () => {
    for (const row of TABLE)
      expect(i18n.getResource("en", "translation", `chatPanel.replyEmoji.${row.key}`)).toBe(
        row.meaning,
      );
    const en = JSON.parse(readFileSync(join(LOCALES, "en", "chatPanel.json"), "utf8"));
    expect(en.chatPanel.replyEmoji).toBeUndefined();
  });

  it("every other locale translates every meaning and nothing else", () => {
    const locales = readdirSync(LOCALES, { withFileTypes: true })
      .filter((d) => d.isDirectory() && d.name !== "en")
      .map((d) => d.name);
    expect(locales).toHaveLength(12);
    const keys = TABLE.map((r) => r.key).sort();
    for (const lng of locales) {
      const file = join(LOCALES, lng, "chatPanel.json");
      expect(existsSync(file), lng).toBe(true);
      const replyEmoji = JSON.parse(readFileSync(file, "utf8")).chatPanel.replyEmoji ?? {};
      expect(Object.keys(replyEmoji).sort(), lng).toEqual(keys);
      for (const key of keys) expect(String(replyEmoji[key]).trim(), `${lng} ${key}`).not.toBe("");
    }
  });
});
