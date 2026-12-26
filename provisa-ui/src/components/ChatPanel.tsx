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
import { clearPollyHint, setPollyLauncherShown, usePollyHint } from "../context/pollyHints";
import "./PollyHint.css";
import { useChatSession } from "../hooks/useChatSession";
import { useResizableSize } from "../hooks/useResizableSize";
import { ChatConversation } from "./ChatConversation";
import { ChatChoice, ChatDialogs } from "./ChatRequests";
import { FormFooter } from "./form/FormLayout";
import { Tip } from "./Tip";

const DEFAULT_WIDTH = 360;

// REQ-1806: a brief, enumerated demo prompt list shown only before the first message — picked to
// showcase distinct real capabilities (catalog search, subscription sources, page awareness, the
// Data Profiler REQ-1934, fakes REQ-1494), plus one that's just for personality. Keys under
// chatPanel.suggestion in the i18n catalogs; the question sent is the text shown.
const SUGGESTION_KEYS = ["name", "page", "sources", "inflation", "profile", "fakes"] as const;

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
  const suggestedQuestions = SUGGESTION_KEYS.map((k) => t(`chatPanel.suggestion.${k}`));
  const navigate = useNavigate();
  const {
    open,
    checkingConfig,
    unconfiguredReason,
    setUnconfiguredReason,
    openPolly,
    closePolly,
    shownExchange,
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
  const { messages, busy, clear, pushMessage } = session;

  // REQ-2012: a tour step's question and its stored answer join the conversation as an exchange,
  // once for each showing; an exchange already last in the conversation (Back to the step) is not
  // added twice.
  const chatRef = useRef({ messages, pushMessage });
  useEffect(() => {
    chatRef.current = { messages, pushMessage };
  });
  useEffect(() => {
    if (shownExchange === null) return;
    const { messages: shown, pushMessage: push } = chatRef.current;
    const { question, answer } = shownExchange.exchange;
    const [asked, answered] = shown.slice(-2);
    if (asked?.text === question && answered?.text === answer) return;
    push({ role: "user", text: question });
    push({ role: "assistant", text: answer });
  }, [shownExchange]);

  // REQ-2432: Polly hints. The launcher on screen (Polly closed) is where a hint can show; one
  // ends when she opens or the reader leaves the page whose results it names.
  const hint = usePollyHint();
  const still = useReducedMotion();
  const { pathname } = useLocation();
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
        {/* REQ-2432: the hint's sentence is announced once, politely, so the sparkle is never the
            only signal. The region is on screen before the sentence goes into it. */}
        <VisuallyHidden role="status" aria-live="polite" data-testid="polly-hint-announce">
          {hintText ?? ""}
        </VisuallyHidden>
        {hint && (
          <span
            aria-hidden="true"
            data-testid="polly-hint-mark"
            data-hint={hint.trigger.id}
            data-still={still ? "true" : "false"}
            className={
              still ? "polly-hint-mark polly-hint-dot" : "polly-hint-mark polly-hint-sparkle"
            }
            style={{ zIndex: POLLY_Z + 1 }}
          >
            {!still && <Sparkle size={16} fill="currentColor" strokeWidth={1.5} />}
          </span>
        )}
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
            style={{ position: "fixed", bottom: 16, right: 16, zIndex: POLLY_Z }}
            data-polly-hint={hint?.trigger.id}
            onClick={() => {
              setOffered(hint ? t(hint.trigger.request, hint.values) : null);
              void openPolly();
            }}
          >
            <MessageCircle size={20} />
          </ActionIcon>
        </Tip>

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
          offered={offered}
          onOfferDone={() => setOffered(null)}
          onLeave={closePolly}
        />
        <ChatChoice session={session} />
      </Box>
      <ChatDialogs session={session} polly />
    </>
  );
}
