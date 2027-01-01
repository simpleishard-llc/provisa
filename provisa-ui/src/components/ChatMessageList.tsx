// Copyright (c) 2026 Kenneth Stott
// Canary: c62e1f94-0a7d-4b8e-93f5-2d81b6e7a4c3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The messages of a chat, Polly's or an agent's (REQ-2465): one row per message, each with its author's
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
//
// REQ-2433, POLLY ANSWER ACTIONS: given `actions` (Polly's panel, not an agent's chat), each message's
// floating bar adds to Copy: Retry on the last answer, Edit and resend on the reader's last question
// (both disabled while she answers), and for an answer that holds a query, Open in its editor and
// Insert at cursor (ChatQueryActions). The message takes focus, which shows its bar.

import { Box, Group } from "@mantine/core";
import { Pencil, RotateCcw } from "lucide-react";
import { useTranslation } from "react-i18next";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { ReactNode } from "react";
import type { ChatMsg } from "../hooks/useMcpChat";
import { ChatArtifact } from "./ChatArtifact";
import { CHAT_AVATAR_SIZE, ChatAvatar } from "./ChatAvatar";
import type { ChatAuthor } from "./chatAuthor";
import { MarkdownLink } from "./DocsLink";
import { ChatPlan } from "./ChatPlan";
import { ChatTools } from "./ChatTools";
import { ChatWorkingMark } from "./ChatWorkingMark";
import { CopySymbolButton } from "./CopyButton";
import { HOVER_BAR_HOST, HOVER_BAR_ICON, HoverBar, HoverBarButton } from "./HoverBar";
import { ChatQueryActions } from "./ChatAnswerActions";
import { queriesIn } from "./chatQueries";
import { WRAP } from "./chatWrap";

const MARKDOWN_COMPONENTS = {
  pre: (props: React.ComponentPropsWithoutRef<"pre">) => <pre {...props} style={WRAP} />,
  a: MarkdownLink,
};

type Props = {
  messages: ChatMsg[];
  /** Polly is answering: the last message is the live one. */
  busy: boolean;
  /** The signed-in person, author of the user's messages. */
  me: ChatAuthor;
  /** Who answers. */
  answeredBy: ChatAuthor;
  /** What a message shows under its text. */
  under?: (message: ChatMsg) => ReactNode;
  /** REQ-2433: the answer actions of Polly's panel; none in an agent's chat. */
  actions?: ChatMessageActions;
  /** Whether each reply shows the tools it called, above what it says. */
  steps?: boolean;
};

/** REQ-2433: what Retry and Edit and resend do, and where the reader's last question is. */
export interface ChatMessageActions {
  /** The index of the reader's last question in `messages`; -1 when there is none. */
  lastAsked: number;
  retry: () => void;
  editLast: () => void;
}

export function ChatMessageList({ messages, busy, me, answeredBy, under, actions, steps = false }: Props) {
  const { t } = useTranslation();
  const shown = messages
    .map((m, i) => ({ m, i, live: busy && i === messages.length - 1 }))
    .filter(
      ({ m, live }) =>
        m.text !== "" ||
        (m.artifacts?.length ?? 0) > 0 ||
        m.plan !== undefined ||
        m.version !== undefined ||
        (steps && (m.tools?.length ?? 0) > 0) ||
        live,
    );
  // The last answer: the last message of Polly's shown after the reader's last question (one answer
  // may take several messages, REQ-1823).
  const lastAnswer =
    actions === undefined || actions.lastAsked === -1
      ? -1
      : (shown.findLast(({ m, i }) => m.role === "assistant" && i > actions.lastAsked)?.i ?? -1);
  return shown.map(({ m, i, live }, k) => {
    const retry = actions !== undefined && i === lastAnswer;
    const edit = actions !== undefined && i === actions.lastAsked;
    const queries =
      actions !== undefined && m.role === "assistant" && !live ? queriesIn(m.text) : [];
    const bar = m.text !== "" || retry || edit;
    return (
      <Group key={i} data-testid="chat-message" align="flex-start" gap={6} wrap="nowrap" mb="sm">
        {k === 0 || shown[k - 1].m.role !== m.role ? (
          <ChatAvatar author={m.role === "user" ? me : answeredBy} />
        ) : (
          <Box
            data-testid="chat-avatar-spacer"
            w={CHAT_AVATAR_SIZE}
            miw={CHAT_AVATAR_SIZE}
            aria-hidden="true"
          />
        )}
        <Box
          className={`chat-message ${HOVER_BAR_HOST}`}
          // REQ-2433: focusing the message shows its bar.
          tabIndex={actions !== undefined && bar ? 0 : undefined}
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
          {steps && m.tools && (
            <Box mb={6} data-testid="chat-steps">
              <ChatTools tools={m.tools} live={live} />
            </Box>
          )}
          {m.text ? (
            <ReactMarkdown remarkPlugins={[remarkGfm]} components={MARKDOWN_COMPONENTS}>
              {m.text}
            </ReactMarkdown>
          ) : (
            live && !m.artifacts?.length && !m.version && <ChatWorkingMark />
          )}
          {m.artifacts?.map((a, j) => (
            <ChatArtifact key={j} artifact={a} />
          ))}
          {under?.(m)}
          {bar && (
            <HoverBar>
              {m.text && <CopySymbolButton text={m.text} testId="chat-message-copy" />}
              {retry && (
                <HoverBarButton
                  label={t("chatPanel.retry")}
                  icon={<RotateCcw size={HOVER_BAR_ICON} />}
                  onClick={actions.retry}
                  disabled={busy}
                  changes
                  testId="chat-message-retry"
                />
              )}
              {edit && (
                <HoverBarButton
                  label={t("chatPanel.editResend")}
                  icon={<Pencil size={HOVER_BAR_ICON} />}
                  onClick={actions.editLast}
                  disabled={busy}
                  testId="chat-message-edit"
                />
              )}
              {queries.length > 0 && <ChatQueryActions queries={queries} />}
            </HoverBar>
          )}
        </Box>
      </Group>
    );
  });
}
