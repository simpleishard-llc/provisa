// Copyright (c) 2026 Kenneth Stott
// Canary: 58172d9f-2ca1-492d-949a-16a14de77fe6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1795 (amended 2026-12-17, AVATARS AND EMOJI): the avatar every message in a conversation
// carries (Polly's panel, and channel posts under REQ-2411). Polly's is the parrot emoji, a bot's a
// default bot avatar, a person's their sign-in picture when they have one and otherwise a default
// person avatar showing their initials. Amended 2026-12-20 (POLLY AVATAR IS THE EMOJI, LARGER): the
// parrot-head icon is withdrawn, every avatar is drawn larger, and each sits on a filled theme
// colour that contrasts at least 3:1 with the conversation panel (tokens.css --bg: #ffffff light,
// #0f1117 dark) in both themes: brand.5 4.5:1 / 4.2:1, gray.6 3.3:1 / 5.7:1, blue.7 4.2:1 / 4.5:1.

import { Avatar } from "@mantine/core";
import { Bot } from "lucide-react";
import type { ChatAuthor } from "./chatAuthor";

/** Mantine's md avatar size (38px). A message that shows no avatar keeps this much room, so the
 * text column holds. */
export const CHAT_AVATAR_SIZE = 38;

/** The filled background each kind of author sits on; see the contrast figures above. */
const BG: Record<ChatAuthor["kind"], string> = {
  polly: "brand.5",
  bot: "gray.6",
  person: "blue.7",
};

/** The emoji and icon fill most of the larger avatar, centred. */
const GLYPH = 24;

export function ChatAvatar({ author }: { author: ChatAuthor }) {
  const common = {
    size: CHAT_AVATAR_SIZE,
    variant: "filled",
    color: BG[author.kind],
    "data-testid": "chat-avatar",
    "data-author-kind": author.kind,
  };
  if (author.kind === "polly") {
    return (
      <Avatar
        {...common}
        role="img"
        aria-label="Polly"
        styles={{ placeholder: { fontSize: GLYPH, lineHeight: 1 } }}
      >
        <span aria-hidden="true">🦜</span>
      </Avatar>
    );
  }
  if (author.kind === "bot") {
    return (
      <Avatar {...common} role="img" aria-label={author.name}>
        <Bot size={GLYPH} data-testid="chat-avatar-bot" aria-hidden="true" />
      </Avatar>
    );
  }
  // A person: their picture; failing that (none given, or it does not load) Mantine shows the
  // initials of `name`, and with no name known its default person avatar. REQ-1795 requires these
  // defaults by name ("otherwise a default person avatar showing their initials").
  return (
    <Avatar
      {...common}
      src={author.picture}
      alt={author.name ?? undefined}
      name={author.name ?? undefined}
      // Sign-in providers' picture hosts (Google's among them) refuse a request that names the
      // page it came from.
      imageProps={{ referrerPolicy: "no-referrer" }}
    />
  );
}
