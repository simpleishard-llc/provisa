// Copyright (c) 2026 Kenneth Stott
// Canary: 8b976951-c36e-439f-9b17-8dee33709cdf
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1795 (amended 2026-12-19, A MEANING FOR EACH EMOJI; 2026-12-20, THE MEANINGS TABLE IS THE
// ONLY LIST): the emoji the picker offers as replies and their one stated meaning. The table is
// Polly's own file (provisa/api/mcp/reply_emoji.json), which her prompt reads too; its English
// meanings are the en catalog's chatPanel.replyEmoji.<key>, and the other locales translate them.

import i18n, { defaultNS } from "../i18n";
import table from "../../../provisa/api/mcp/reply_emoji.json";

export type ReplyEmoji = { emoji: string; key: string; meaning: string };

export const REPLY_EMOJI: readonly ReplyEmoji[] = table;

i18n.addResourceBundle(
  "en",
  defaultNS,
  { chatPanel: { replyEmoji: Object.fromEntries(table.map((row) => [row.key, row.meaning])) } },
  true,
  false,
);
