// Copyright (c) 2026 Kenneth Stott
// Canary: 6a1e9d34-8f27-4b6c-b0a5-3e7d2c9f1b48
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import {
  ActionIcon,
  Box,
  Button,
  CloseButton,
  Group,
  Text,
  Title,
  VisuallyHidden,
} from "@mantine/core";
import { useReducedMotion } from "@mantine/hooks";
import { Eraser, MessageCircle, Sparkle } from "lucide-react";
import { ModalLayout } from "./modal/ModalLayout";
import {
  POLLY_ATTR,
  POLLY_MIN_WIDTH,
  POLLY_Z,
  pollyWidthCap,
  useDrawnPollyWidth,
  usePollyRoom,
} from "./modal/pollyLayer";
import { usePolly } from "../context/pollyState";
import { useCapability } from "../hooks/useCapability";
import { followUps } from "../lib/followUps";
import { clearPollyHint, setPollyLauncherShown, usePollyHint } from "../context/pollyHints";
import "./PollyHint.css";
import { useChatSession } from "../hooks/useChatSession";
import { useMovableCorner } from "../hooks/useMovableCorner";
import { useResizableSize } from "../hooks/useResizableSize";
import { ChatConversation } from "./ChatConversation";
import { ChatChoice, ChatDialogs } from "./ChatRequests";
import { FormFooter } from "./form/FormLayout";
import { Tip } from "./Tip";
import { InlinePollyBox } from "./InlinePolly";
import { starterKeys } from "./pollyStarters";
import { useScreenGlance } from "../mcp/screenState";

const DEFAULT_WIDTH = 360;
/** Her launcher's width and height (an `xl` ActionIcon), and where it starts, in px. */
const LAUNCHER = 44;
const START = { right: 16, bottom: 16 };

/**
 * REQ-1795: the chat assistant panel: Polly's chat session (useChatSession) drawn by the
 * conversation every chat uses (ChatConversation), in a panel of its own.
 *
 * Docked, not an overlay (REQ-1803): rendered as a flex sibling of `<main>` inside `.app-body`,
 * so opening it SHRINKS the main content's flex-basis rather than covering it — the same layout
 * relationship `.section-nav` already has with `<main>`. `App.tsx` places `<ChatPanel />` after
 * `<main>` in that row; this component owns only its own width and head, not the row layout.
 */

export function ChatPanel() {
  const { t } = useTranslation();
  // REQ-1806 / REQ-2435: a brief, numbered list shown only before the first message, chosen from
  // what is on screen (pollyStarters.ts); the question sent is the text shown.
  const { pathname } = useLocation();
  const suggestedQuestions = starterKeys(pathname, useScreenGlance(pathname)).map((k) => t(k));
  const navigate = useNavigate();
  const {
    open,
    checkingConfig,
    unconfiguredReason,
    setUnconfiguredReason,
    openPolly,
    closePolly,
    shownExchange,
    inlineAsk,
  } = usePolly();

  // Resizable width (REQ-1795), persisted per browser so it survives closing/reopening the
  // panel and page reloads. Dragged from a handle on the drawer's left edge.
  // The mechanism is shared with the pages' detail panels (useResizableSize).
  const {
    ref: panelRef,
    size: keptWidth,
    startResize,
    onHandleKeyDown,
  } = useResizableSize<HTMLDivElement>("provisa.chatPanel.width", {
    initial: DEFAULT_WIDTH,
    min: POLLY_MIN_WIDTH,
    max: pollyWidthCap,
  });
  const width = useDrawnPollyWidth(keptWidth);
  // REQ-2277 (amended 2026-12-21): every dialog lays out beside the open panel.
  usePollyRoom(open ? width : null);

  const session = useChatSession();
  const { messages, busy, clear, pushExchange } = session;

  // REQ-2434: the next steps for her last answer, from what it produced: every message of hers
  // since the reader's last, and the calls that answer made.
  const canCreateView = useCapability("create_view");
  const sinceAsked = messages.slice(messages.findLastIndex((m) => m.role === "user") + 1);
  const nextSteps =
    messages.length === 0
      ? []
      : followUps({
          tools: session.tools,
          answer: sinceAsked.map((m) => m.text).join("\n\n"),
          canCreateView,
        }).map((k) => t(`chatPanel.followUp.${k}`));

  // REQ-2012: a tour step's question and its stored answer join the conversation as an exchange,
  // once for each showing; an exchange already last in the conversation (Back to the step) is not
  // added twice.
  const chatRef = useRef({ messages, pushExchange });
  useEffect(() => {
    chatRef.current = { messages, pushExchange };
  });
  useEffect(() => {
    if (shownExchange === null) return;
    const { messages: shown, pushExchange: push } = chatRef.current;
    const { question, answer } = shownExchange.exchange;
    const [asked, answered] = shown.slice(-2);
    if (asked?.text === question && answered?.text === answer) return;
    push(question, answer);
  }, [shownExchange]);

  // REQ-2436: the inline box, with this panel's session.
  const inline = inlineAsk && (
    <InlinePollyBox key={inlineAsk.id} ask={inlineAsk} session={session} />
  );

  const launcher = useMovableCorner("provisa.polly.launcher", { initial: START, size: LAUNCHER });

  // REQ-2432: Polly hints. The launcher on screen (Polly closed) is where a hint can show; one
  // ends when she opens or the reader leaves the page whose results it names.
  const hint = usePollyHint();
  const still = useReducedMotion();
  useEffect(() => {
    setPollyLauncherShown(!open);
    return () => setPollyLauncherShown(false);
  }, [open]);
  useEffect(() => {
    clearPollyHint();
  }, [pathname]);
  const hintText = hint ? t(hint.trigger.tip, hint.values) : null;
  // What the hint offers her, shown as a suggestion when she opens; never sent for the reader.
  const [offered, setOffered] = useState<string | null>(null);

  if (!open) {
    return (
      <>
        {inline}
        {/* REQ-2436: what she asks the reader while the panel is closed (an inline ask's turn, still
            running after its box closed) is asked over the page, so the turn never waits unseen. */}
        <ChatDialogs session={session} polly />
        {session.choiceState !== null && (
          <Box
            {...{ [POLLY_ATTR]: "choice" }}
            style={{ position: "fixed", inset: 0, zIndex: POLLY_Z }}
          >
            <ChatChoice session={session} />
          </Box>
        )}
        {/* REQ-2432: the hint's sentence is announced once, politely, so the sparkle is never the
            only signal. The region is on screen before the sentence goes into it. */}
        <VisuallyHidden role="status" aria-live="polite" data-testid="polly-hint-announce">
          {hintText ?? ""}
        </VisuallyHidden>
        {/* REQ-2277: she is dragged to where she covers nothing the reader needs, and stays there. */}
        <Box
          data-testid="polly-launcher"
          style={{ position: "fixed", ...launcher.corner, zIndex: POLLY_Z }}
        >
          <Tip text={hintText ?? t("chatPanel.toggleTooltip")} position="left">
            <ActionIcon
              variant="filled"
              size="xl"
              radius="xl"
              data-testid="chat-panel-toggle"
              data-tour="polly-toggle"
              {...{ [POLLY_ATTR]: "toggle" }}
              loading={checkingConfig}
              // REQ-2277 (amended 2026-12-16): Polly opens while a dialog is open, above its overlay.
              style={{ touchAction: "none" }}
              onPointerDown={launcher.startMove}
              onClickCapture={launcher.onClickCapture}
              data-polly-hint={hint?.trigger.id}
              onClick={() => {
                setOffered(hint ? t(hint.trigger.request, hint.values) : null);
                void openPolly();
              }}
            >
              <MessageCircle size={20} />
            </ActionIcon>
          </Tip>
          {hint && (
            <span
              aria-hidden="true"
              data-testid="polly-hint-mark"
              data-hint={hint.trigger.id}
              data-still={still ? "true" : "false"}
              className={
                still ? "polly-hint-mark polly-hint-dot" : "polly-hint-mark polly-hint-sparkle"
              }
              style={{ zIndex: 1 }}
            >
              {!still && <Sparkle size={16} fill="currentColor" strokeWidth={1.5} />}
            </span>
          )}
        </Box>

        <ModalLayout
          opened={unconfiguredReason !== null}
          onClose={() => setUnconfiguredReason(null)}
          title={t("chatPanel.notSetUpTitle")}
          polly
          data-testid="chat-panel-unconfigured-modal"
        >
          <Text size="sm" mb="md">
            {unconfiguredReason
              ? t("chatPanel.needsVendorReason", { reason: unconfiguredReason })
              : t("chatPanel.needsVendor")}
          </Text>
          {/* The way on first, at the start; "Not now" follows. */}
          <FormFooter
            action={
              <Button
                onClick={() => {
                  setUnconfiguredReason(null);
                  navigate("/admin/ai-models");
                }}
              >
                {t("chatPanel.openAiModels")}
              </Button>
            }
          >
            <Button variant="default" onClick={() => setUnconfiguredReason(null)}>
              {t("chatPanel.notNow")}
            </Button>
          </FormFooter>
        </ModalLayout>
      </>
    );
  }

  return (
    <>
      {/* Docked flex sibling of `<main>` inside `.app-body` (REQ-1803) — a fixed flex-basis, not
          an overlay, so `<main>` (flex: 1; min-width: 0) shrinks to the remaining width instead
          of being covered. */}
      <Box
        ref={panelRef}
        data-testid="chat-panel"
        {...{ [POLLY_ATTR]: "panel" }}
        style={{
          position: "relative",
          // REQ-2277 (amended 2026-12-16): above any open dialog's overlay, so a click in Polly
          // lands on her and she takes focus and typing while the dialog stays open.
          zIndex: POLLY_Z,
          // REQ-2277: opaque, so a dialog's overlay never shows through her.
          background: "var(--bg)",
          flex: `0 0 ${width}px`,
          // Exactly that wide: a flex item otherwise grows to its content's narrowest, past the room
          // the dialogs leave her (usePollyRoom).
          minWidth: 0,
          // Without this, a flex item's min-height defaults to its content's natural height, so
          // a tall message list grows the panel (and the whole `.app-body` row) taller than the
          // viewport instead of clipping here — the page then scrolls as one unit, taking `<main>`
          // with it, instead of each panel's own ScrollArea scrolling independently.
          minHeight: 0,
          display: "flex",
          flexDirection: "column",
          borderLeft: "1px solid var(--mantine-color-default-border)",
          padding: "var(--mantine-spacing-sm)",
        }}
      >
        {/* Drag handle: resizes the panel by adjusting its flex-basis (REQ-1795). */}
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label={t("chatPanel.resize")}
          data-testid="chat-panel-resize-handle"
          tabIndex={0}
          onPointerDown={startResize}
          onKeyDown={onHandleKeyDown}
          style={{
            position: "absolute",
            top: 0,
            bottom: 0,
            left: 0,
            width: 6,
            cursor: "ew-resize",
            zIndex: 10,
          }}
        />

        <Group justify="space-between" mb="xs">
          <Title order={5}>Polly</Title>
          <Group gap={4}>
            <Tip text={t("chatPanel.clear")}>
              <ActionIcon
                variant="subtle"
                color="gray"
                data-testid="chat-panel-clear"
                disabled={messages.length === 0 || busy}
                onClick={clear}
              >
                <Eraser size={16} />
              </ActionIcon>
            </Tip>
            <CloseButton data-testid="chat-panel-close" onClick={closePolly} />
          </Group>
        </Group>

        <ChatConversation
          session={session}
          answeredBy={{ kind: "polly" }}
          placeholder={t("chatPanel.composerPlaceholder")}
          suggestions={suggestedQuestions}
          followUps={nextSteps}
          offered={offered}
          onOfferDone={() => setOffered(null)}
          onLeave={closePolly}
          answerActions
        />
        <ChatChoice session={session} />
      </Box>
      <ChatDialogs session={session} polly />
      {inline}
    </>
  );
}
