// Copyright (c) 2026 Kenneth Stott
// Canary: c62e1f94-0a7d-4b8e-93f5-2d81b6e7a4c3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The conversation in Polly's panel (ChatPanel): one row per message, each with its author's
// avatar (REQ-1795, amended 2026-12-17, AVATARS AND EMOJI), its text as markdown, what it attached,
// and a copy button.
//
// REQ-1795 (amended 2026-12-19, POLLY ROWS AND HEAD): a message with no text and nothing attached
// (a step that only ran tools) draws no row, except the live last one while Polly answers, which
// shows her working mark (ChatWorkingMark, animated: amended 2026-12-19). Consecutive rows by one
// author show the avatar once, on the first; the rest keep its room so the text column holds.
//
// REQ-2455: Polly's plan is drawn at the head of the message that first showed it. Its live region
// is on every message of hers, there before a plan is, so a screen reader announces the plan too.

import { ActionIcon, Box, CopyButton, Group } from "@mantine/core";
import { Check, Copy } from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { ChatMsg } from "../hooks/useMcpChat";
import { ChatArtifact } from "./ChatArtifact";
import { CHAT_AVATAR_SIZE, ChatAvatar } from "./ChatAvatar";
import type { ChatAuthor } from "./chatAuthor";
import { MarkdownLink } from "./DocsLink";
import { ChatPlan } from "./ChatPlan";
import { ChatWorkingMark } from "./ChatWorkingMark";
import { Tip } from "./Tip";
import { WRAP } from "./chatWrap";

const MARKDOWN_COMPONENTS = {
  pre: (props: React.ComponentPropsWithoutRef<"pre">) => <pre {...props} style={WRAP} />,
  a: MarkdownLink,
};

const POLLY: ChatAuthor = { kind: "polly" };

type Props = {
  messages: ChatMsg[];
  /** Polly is answering: the last message is the live one. */
  busy: boolean;
  /** The signed-in person, author of the user's messages. */
  me: ChatAuthor;
};

export function ChatMessageList({ messages, busy, me }: Props) {
  const shown = messages
    .map((m, i) => ({ m, i, live: busy && i === messages.length - 1 }))
    .filter(
      ({ m, live }) =>
        m.text !== "" || (m.artifacts?.length ?? 0) > 0 || m.plan !== undefined || live,
    );
  return shown.map(({ m, i, live }, k) => (
    <Group key={i} data-testid="chat-message" align="flex-start" gap={6} wrap="nowrap" mb="sm">
      {k === 0 || shown[k - 1].m.role !== m.role ? (
        <ChatAvatar author={m.role === "user" ? me : POLLY} />
      ) : (
        <Box
          data-testid="chat-avatar-spacer"
          w={CHAT_AVATAR_SIZE}
          miw={CHAT_AVATAR_SIZE}
          aria-hidden="true"
        />
      )}
      <Box
        className="chat-message"
        pos="relative"
        p="xs"
        style={{
          flex: 1,
          minWidth: 0,
          borderRadius: 8,
          background: m.role === "user" ? "var(--mantine-color-blue-light)" : "transparent",
          fontSize: "var(--mantine-font-size-xs)",
        }}
      >
        {m.role === "assistant" && (
          <div aria-live="polite" data-testid="chat-plan-region">
            {m.plan && <ChatPlan plan={m.plan} />}
          </div>
        )}
        {m.text ? (
          <ReactMarkdown remarkPlugins={[remarkGfm]} components={MARKDOWN_COMPONENTS}>
            {m.text}
          </ReactMarkdown>
        ) : (
          live && !m.artifacts?.length && <ChatWorkingMark />
        )}
        {m.artifacts?.map((a, j) => (
          <ChatArtifact key={j} artifact={a} />
        ))}
        {m.text && (
          <CopyButton value={m.text} timeout={1500}>
            {({ copied, copy }) => (
              <Tip text={copied ? "Copied" : "Copy"}>
                <ActionIcon
                  className="chat-message-copy"
                  size="xs"
                  variant="subtle"
                  color={copied ? "teal" : "gray"}
                  onClick={copy}
                  data-testid="chat-message-copy"
                  style={{ position: "absolute", top: 2, right: 2 }}
                >
                  {copied ? <Check size={12} /> : <Copy size={12} />}
                </ActionIcon>
              </Tip>
            )}
          </CopyButton>
        )}
      </Box>
    </Group>
  ));
}
