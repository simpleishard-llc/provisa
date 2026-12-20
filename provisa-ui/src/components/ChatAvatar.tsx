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
// carries (Polly's panel, and channel posts under REQ-2411). Polly's is a parrot head drawn as an
// icon (amended 2026-12-19, POLLY ROWS AND HEAD), a bot's a default bot avatar, a person's their sign-in picture when they have one and otherwise a default
// person avatar showing their initials.

import { Avatar } from "@mantine/core";
import { Bot } from "lucide-react";
import type { ChatAuthor } from "./chatAuthor";
import { ParrotHeadIcon } from "./ParrotHeadIcon";

/** The avatar's width: a message that shows none keeps this much room, so the text column holds. */
export const CHAT_AVATAR_SIZE = 24;
const SIZE = CHAT_AVATAR_SIZE;

export function ChatAvatar({ author }: { author: ChatAuthor }) {
  const common = { size: SIZE, "data-testid": "chat-avatar", "data-author-kind": author.kind };
  if (author.kind === "polly") {
    return (
      <Avatar {...common} role="img" aria-label="Polly" color="teal" variant="light">
        <ParrotHeadIcon size={18} />
      </Avatar>
    );
  }
  if (author.kind === "bot") {
    return (
      <Avatar {...common} role="img" aria-label={author.name} color="gray" variant="light">
        <Bot size={14} data-testid="chat-avatar-bot" aria-hidden="true" />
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
      color="initials"
      // Sign-in providers' picture hosts (Google's among them) refuse a request that names the
      // page it came from.
      imageProps={{ referrerPolicy: "no-referrer" }}
    />
  );
}
