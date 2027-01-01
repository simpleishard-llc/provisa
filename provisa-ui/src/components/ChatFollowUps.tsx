// Copyright (c) 2026 Kenneth Stott
// Canary: e19a4c7d-3b52-4f80-a6d1-92c0b7e5f348
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2434 (amended 2026-12-21, ON THE INPUT, LIKE APPLE MESSAGES): the follow-up chips of Polly's
// last answer, a compact wrapping row on the top edge of her input. Choosing one fills the input
// (the conversation does that); the x hides the row until the next answer. Left and Right move
// between the chips, Escape goes back to the input.

import type { KeyboardEvent, RefObject } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon, Button, Group } from "@mantine/core";
import { X } from "lucide-react";
import { FOLLOW_UP_ATTR, followUpChips } from "../lib/followUps";
import { Tip } from "./Tip";

export function ChatFollowUps({
  items,
  rowRef,
  onChoose,
  onDismiss,
  onBack,
}: {
  /** Each chip's text, which is also what it fills the input with. */
  items: string[];
  rowRef: RefObject<HTMLDivElement | null>;
  onChoose: (text: string) => void;
  onDismiss: () => void;
  /** Back to the input, from the keyboard. */
  onBack: () => void;
}) {
  const { t } = useTranslation();

  const onKeyDown = (e: KeyboardEvent<HTMLButtonElement>, at: number) => {
    if (e.key === "Escape") {
      e.preventDefault();
      onBack();
      return;
    }
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    const chips = followUpChips(rowRef.current);
    const step = e.key === "ArrowRight" ? 1 : -1;
    chips[(at + step + chips.length) % chips.length].focus();
  };

  return (
    <Group
      ref={rowRef}
      role="group"
      aria-label={t("chatPanel.followUp.label")}
      data-testid="chat-panel-follow-ups"
      gap={4}
      wrap="wrap"
      mb={4}
    >
      {items.map((text, i) => (
        <Button
          key={text}
          {...{ [FOLLOW_UP_ATTR]: "" }}
          data-testid="chat-panel-follow-up"
          variant="light"
          size="compact-xs"
          radius="xl"
          onClick={() => onChoose(text)}
          onKeyDown={(e) => onKeyDown(e, i)}
        >
          {text}
        </Button>
      ))}
      <Tip text={t("chatPanel.followUp.dismiss")} named>
        <ActionIcon
          variant="subtle"
          color="gray"
          size="xs"
          data-testid="chat-panel-follow-ups-dismiss"
          aria-label={t("chatPanel.followUp.dismiss")}
          onClick={onDismiss}
        >
          <X size={12} />
        </ActionIcon>
      </Tip>
    </Group>
  );
}
