// Copyright (c) 2026 Kenneth Stott
// Canary: 4f8a2c61-93d7-4e15-b0a8-6c2e9d1f7b34
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2436: inline Polly. A reader asks Polly from the spot they work on (an editor's selection, a
// result column's header, an error) in a small box anchored there instead of her side panel. The
// box is drawn by Polly's panel with her one conversation (useChatSession), so the rights, the
// model and the conversation are the panel's, and the exchange can be continued there. Nothing an
// answer holds is applied until the reader chooses Replace selection or Insert below.

import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon, Box, Button, CloseButton, Group, Text, TextInput } from "@mantine/core";
import { Sparkles } from "lucide-react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { usePolly, type InlineAsk } from "../context/pollyState";
import { lastCodeBlock } from "./inlinePollyReady";
import type { ChatMsg } from "../hooks/useMcpChat";
import type { ChatSession } from "../hooks/useChatSession";
import { shortcutAriaKeys, shortcutLabel, useShortcutForFocus } from "./shortcut/shortcuts";
import { fetchMcpChatStatus } from "../api/mcpChat";
import { useCapability } from "../hooks/useCapability";
import { ChatWorkingMark } from "./ChatWorkingMark";
import { StopButton } from "./StopButton";
import { Tip } from "./Tip";
import { POLLY_ATTR, POLLY_Z } from "./modal/pollyLayer";
import { WRAP } from "./chatWrap";

/** On a region that offers inline Polly: the shortcut presses that region's trigger. */
export const INLINE_POLLY_HOST = "data-inline-polly-host";
/** On the trigger the shortcut presses for its region. */
export const INLINE_POLLY_TRIGGER = "data-inline-polly-trigger";

const BOX_WIDTH = 420;
const GAP = 4;
const EDGE = 8;

const MARKDOWN_COMPONENTS = {
  pre: (props: React.ComponentPropsWithoutRef<"pre">) => <pre {...props} style={WRAP} />,
};

/**
 * REQ-2436: inline Polly is offered only on a configured model (REQ-1804) and to who holds the
 * chat right. Drawn beside her panel, it reads whether the model is configured once, not only when
 * the panel is opened, and only for who holds the right (a right only demonstrated draws her panel
 * inert, and offers nothing inline). A failed read leaves it unknown: nothing is offered. It also
 * binds the one shortcut that opens inline Polly where focus is.
 */
export function InlinePollyStatus() {
  const { configured, setConfigured } = usePolly();
  const chatHeld = useCapability("chat");
  useEffect(() => {
    if (!chatHeld) return;
    let live = true;
    fetchMcpChatStatus()
      .then((status) => {
        if (live) setConfigured(status.configured);
      })
      .catch((e: unknown) => console.error("Polly's configuration could not be read:", e));
    return () => {
      live = false;
    };
  }, [chatHeld, setConfigured]);
  useShortcutForFocus(
    "askPolly",
    INLINE_POLLY_HOST,
    INLINE_POLLY_TRIGGER,
    chatHeld && configured === true,
  );
  return null;
}

/** The button that opens an inline box anchored to itself; its tooltip shows the shortcut. */
export function AskPollyButton({
  onAsk,
  testId,
  inHeader = false,
}: {
  onAsk: (trigger: HTMLElement) => void;
  testId: string;
  /** In a result column's header, drawn as the column's filter button is. */
  inHeader?: boolean;
}) {
  const { t } = useTranslation();
  return (
    <Tip text={t("inlinePolly.askTip", { keys: shortcutLabel("askPolly") })}>
      <ActionIcon
        variant="subtle"
        size={inHeader ? "xs" : "sm"}
        className={inHeader ? "th-filter-btn" : undefined}
        aria-label={t("inlinePolly.ask")}
        aria-keyshortcuts={shortcutAriaKeys("askPolly")}
        data-testid={testId}
        {...{ [INLINE_POLLY_TRIGGER]: "" }}
        onClick={(e) => {
          e.stopPropagation();
          onAsk(e.currentTarget);
        }}
      >
        <Sparkles size={inHeader ? 11 : 14} />
      </ActionIcon>
    </Tip>
  );
}

type Answer =
  | { state: "unasked" }
  | { state: "queued" }
  | { state: "removed" }
  | { state: "answering" | "answered"; text: string; last: boolean };

/** The answer to the ask numbered `ask` in the conversation: every reply of Polly's from its
 *  question to the next question sent (a confirmation or a choice recorded on the way is not one). */
function answerOf(
  messages: ChatMsg[],
  queued: boolean,
  busy: boolean,
  ask: number,
  asked: boolean,
): Answer {
  const start = messages.findIndex((m) => m.role === "user" && m.ask === ask);
  if (start === -1) {
    if (queued) return { state: "queued" };
    return asked ? { state: "removed" } : { state: "unasked" };
  }
  let end = messages.length;
  for (let i = start + 1; i < messages.length; i++) {
    if (messages[i].role === "user" && messages[i].acting !== undefined) {
      end = i;
      break;
    }
  }
  const text = messages
    .slice(start + 1, end)
    .filter((m) => m.role === "assistant" && m.text !== "")
    .map((m) => m.text)
    .join("\n\n");
  const last = end === messages.length;
  return { state: busy && last ? "answering" : "answered", text, last };
}

/** Where the box is drawn: under its anchor, or over it when there is no room under it. */
function placeUnder(r: { left: number; top: number; bottom: number }, box: HTMLElement | null) {
  const height = box?.offsetHeight ?? 0;
  const left = Math.max(EDGE, Math.min(r.left, window.innerWidth - BOX_WIDTH - EDGE));
  const below = r.bottom + GAP;
  const top =
    below + height > window.innerHeight - EDGE && r.top - GAP - height > EDGE
      ? r.top - GAP - height
      : below;
  return { top, left };
}

/** REQ-2436: the open inline box, drawn by Polly's panel with her session. */
export function InlinePollyBox({ ask, session }: { ask: InlineAsk; session: ChatSession }) {
  const { t } = useTranslation();
  const { closeInline, openPolly } = usePolly();
  const boxRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const [request, setRequest] = useState("");
  const [asked, setAsked] = useState(false);
  const [notWritten, setNotWritten] = useState<string | null>(null);
  const [place, setPlace] = useState({ top: 0, left: 0 });

  const close = () => {
    closeInline();
    ask.returnFocus();
  };

  // Follows its anchor as the page scrolls or resizes; closes when the anchor is gone (its tab or
  // page changed), since there is nothing left to answer about.
  useLayoutEffect(() => {
    const follow = () => {
      const at = ask.anchor.rect();
      if (at === null) {
        closeInline();
        return;
      }
      const next = placeUnder(at, boxRef.current);
      setPlace((prev) => (prev.top === next.top && prev.left === next.left ? prev : next));
    };
    follow();
    window.addEventListener("resize", follow);
    window.addEventListener("scroll", follow, true);
    const watch = new MutationObserver(follow);
    watch.observe(document.body, { childList: true, subtree: true });
    return () => {
      window.removeEventListener("resize", follow);
      window.removeEventListener("scroll", follow, true);
      watch.disconnect();
    };
  }, [ask.anchor, closeInline]);

  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  const send = (prompt: string) => {
    setAsked(true);
    setNotWritten(null);
    session.askInline(prompt, ask.id, ask.holdScreen);
    // The button or box that sent it is gone with the asking: the box keeps focus, so Escape
    // still closes it.
    boxRef.current?.focus();
  };

  const queued = session.queue.some((q) => q.ask === ask.id);
  const answer = answerOf(session.messages, queued, session.busy, ask.id, asked);
  // A control that held focus may go as the answer moves on (Stop once it ends): focus left on
  // nothing comes back to the box, so Escape still closes it.
  useEffect(() => {
    if (document.activeElement === document.body) boxRef.current?.focus();
  }, [answer.state]);
  const code = answer.state === "answered" ? lastCodeBlock(answer.text) : null;

  const choose = (write: (text: string) => string | null) => {
    if (code === null) return;
    const why = write(code);
    if (why === null) close();
    else setNotWritten(why);
  };

  let body: ReactNode;
  if (answer.state === "unasked") {
    body = (
      <>
        <Group gap={6} mb="xs">
          {ask.actions.map((a) => (
            <Button
              key={a.testId}
              size="compact-xs"
              variant="light"
              data-testid={a.testId}
              onClick={() => {
                if (a.prompt !== undefined) send(a.prompt);
                else {
                  setRequest(a.prefill ?? "");
                  inputRef.current?.focus();
                }
              }}
            >
              {a.label}
            </Button>
          ))}
        </Group>
        <TextInput
          ref={inputRef}
          size="xs"
          value={request}
          placeholder={t("inlinePolly.requestPlaceholder")}
          aria-label={t("inlinePolly.requestPlaceholder")}
          data-testid="inline-polly-request"
          onChange={(e) => setRequest(e.currentTarget.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && request.trim()) send(ask.typed(request.trim()));
          }}
        />
      </>
    );
  } else if (answer.state === "queued" || answer.state === "removed") {
    body = (
      <Text size="xs" c="dimmed" data-testid={`inline-polly-${answer.state}`}>
        {t(`inlinePolly.${answer.state}`)}
      </Text>
    );
  } else {
    body = (
      <Box
        data-testid="inline-polly-answer"
        aria-live="polite"
        style={{ maxHeight: 280, overflowY: "auto", fontSize: "var(--mantine-font-size-xs)" }}
      >
        {answer.text ? (
          <ReactMarkdown remarkPlugins={[remarkGfm]} components={MARKDOWN_COMPONENTS}>
            {answer.text}
          </ReactMarkdown>
        ) : (
          answer.state === "answering" && <ChatWorkingMark />
        )}
        {answer.last && session.error && answer.state === "answered" && (
          <Text size="xs" c="red" role="alert">
            {session.error.message}
          </Text>
        )}
      </Box>
    );
  }

  return (
    <Box
      ref={boxRef}
      role="dialog"
      tabIndex={-1}
      aria-label={t("inlinePolly.boxLabel")}
      data-testid="inline-polly"
      {...{ [POLLY_ATTR]: "inline" }}
      onKeyDown={(e) => {
        if (e.key === "Escape") {
          // Only the box closes, never a dialog it is opened over.
          e.stopPropagation();
          e.preventDefault();
          close();
        }
      }}
      style={{
        position: "fixed",
        top: place.top,
        left: place.left,
        width: BOX_WIDTH,
        zIndex: POLLY_Z,
        background: "var(--mantine-color-body)",
        border: "1px solid var(--mantine-color-default-border)",
        borderRadius: 8,
        boxShadow: "var(--mantine-shadow-md)",
        padding: "var(--mantine-spacing-xs)",
      }}
    >
      <Group justify="space-between" mb={6} wrap="nowrap">
        <Group gap={4} wrap="nowrap">
          <Sparkles size={14} aria-hidden />
          <Text size="xs" fw={600}>
            {t("inlinePolly.boxLabel")}
          </Text>
        </Group>
        <CloseButton
          size="sm"
          aria-label={t("inlinePolly.close")}
          data-testid="inline-polly-close"
          onClick={close}
        />
      </Group>
      {body}
      {notWritten !== null && (
        <Text size="xs" c="red" role="alert" data-testid="inline-polly-not-written">
          {t("inlinePolly.notWritten", { why: notWritten })}
        </Text>
      )}
      {answer.state !== "unasked" && (
        <Group gap={6} mt="xs" justify="space-between" wrap="wrap">
          <Group gap={6} wrap="nowrap">
            {answer.state === "answering" && (
              <StopButton
                onClick={session.stop}
                tip={t("inlinePolly.stopTip")}
                testId="inline-polly-stop"
              />
            )}
            {ask.apply !== undefined && code !== null && (
              <>
                <Button
                  size="compact-xs"
                  data-testid="inline-polly-replace"
                  onClick={() => choose(ask.apply!.replace)}
                >
                  {t("inlinePolly.replace")}
                </Button>
                <Button
                  size="compact-xs"
                  variant="default"
                  data-testid="inline-polly-insert"
                  onClick={() => choose(ask.apply!.insertBelow)}
                >
                  {t("inlinePolly.insertBelow")}
                </Button>
                <Button
                  size="compact-xs"
                  variant="subtle"
                  color="gray"
                  data-testid="inline-polly-discard"
                  onClick={close}
                >
                  {t("inlinePolly.discard")}
                </Button>
              </>
            )}
          </Group>
          <Button
            size="compact-xs"
            variant="subtle"
            data-testid="inline-polly-continue"
            onClick={() => {
              closeInline();
              void openPolly();
            }}
          >
            {t("inlinePolly.continue")}
          </Button>
        </Group>
      )}
    </Box>
  );
}
