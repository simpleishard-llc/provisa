// Copyright (c) 2026 Kenneth Stott
// Canary: c80cdc61-3767-4440-8fe9-9dc24f3beba3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1795 (amended 2026-12-17, AVATARS AND EMOJI): the emoji picker beside Polly's prompt box. A
// Mantine Popover holding the emoji people reach for most in a working conversation; any other
// emoji can still be typed or pasted, and is kept as written.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon, Popover, SimpleGrid, UnstyledButton } from "@mantine/core";
import { Smile } from "lucide-react";
import { Tip } from "./Tip";
import { POLLY_ATTR } from "./modal/pollyLayer";

const PICKER_EMOJI = [
  "👍",
  "👎",
  "🙏",
  "👏",
  "🙌",
  "👋",
  "👀",
  "💪",
  "😀",
  "🙂",
  "😉",
  "😂",
  "😅",
  "🤔",
  "😮",
  "😢",
  "✅",
  "❌",
  "⚠️",
  "❓",
  "💡",
  "🔍",
  "📌",
  "📎",
  "📊",
  "📈",
  "📉",
  "🗂️",
  "🧮",
  "📝",
  "🧪",
  "🐛",
  "🎉",
  "✨",
  "🚀",
  "🔥",
  "⭐",
  "❤️",
  "⏳",
  "🔒",
  "🦜",
  "👩‍💻",
  "🧑‍💻",
  "🤖",
  "☕",
  "🌍",
  "💬",
  "🔑",
] as const;

export function EmojiPicker({
  onPick,
  disabled,
}: {
  onPick: (emoji: string) => void;
  disabled?: boolean;
}) {
  const { t } = useTranslation();
  const [opened, setOpened] = useState(false);
  return (
    <Popover opened={opened} onChange={setOpened} position="top-end" shadow="md" withArrow>
      <Popover.Target>
        <Tip text={t("chatPanel.emoji")} named>
          <ActionIcon
            variant="subtle"
            size="sm"
            data-testid="chat-panel-emoji"
            aria-label={t("chatPanel.emoji")}
            disabled={disabled}
            onClick={() => setOpened((o) => !o)}
          >
            <Smile size={14} />
          </ActionIcon>
        </Tip>
      </Popover.Target>
      {/* Portaled out of Polly's panel, so it carries her attribute: a key or a click in it is
          hers, never counted against a dialog open beneath her (REQ-2277). */}
      <Popover.Dropdown
        p={6}
        data-testid="chat-panel-emoji-picker"
        {...{ [POLLY_ATTR]: "emoji-picker" }}
      >
        <SimpleGrid cols={8} spacing={2} verticalSpacing={2}>
          {PICKER_EMOJI.map((emoji) => (
            <UnstyledButton
              key={emoji}
              data-testid="emoji-option"
              onClick={() => {
                setOpened(false);
                onPick(emoji);
              }}
              style={{
                fontSize: 18,
                lineHeight: 1,
                padding: 4,
                borderRadius: 4,
                textAlign: "center",
              }}
            >
              {emoji}
            </UnstyledButton>
          ))}
        </SimpleGrid>
      </Popover.Dropdown>
    </Popover>
  );
}
