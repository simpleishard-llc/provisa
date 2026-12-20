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
  Alert,
  Badge,
  Box,
  Button,
  Checkbox,
  CloseButton,
  Code,
  CopyButton,
  FileButton,
  FileInput,
  Group,
  Loader,
  Paper,
  Pill,
  TextInput,
  Radio,
  ScrollArea,
  Stack,
  Text,
  Textarea,
  Title,
} from "@mantine/core";
import { ModalLayout } from "./modal/ModalLayout";
import { POLLY_ATTR, POLLY_Z } from "./modal/pollyLayer";
import { useApolloClient } from "@apollo/client/react";
import {
  Check,
  Copy,
  Eraser,
  GripHorizontal,
  MessageCircle,
  Mic,
  MicOff,
  Paperclip,
  Pencil,
  Play,
  Square,
  Trash2,
  X,
} from "lucide-react";
import ReactMarkdown from "react-markdown";
import { MarkdownLink } from "./DocsLink";
import remarkGfm from "remark-gfm";
import { useAuth } from "../context/AuthContext";
import {
  ATTACHMENT_ACCEPT,
  MAX_ATTACHMENT_BYTES,
  MAX_ATTACHMENTS,
  useMcpChat,
} from "../hooks/useMcpChat";
import { useSpeechToText } from "../hooks/useSpeechToText";
import { usePromptHistory } from "../hooks/usePromptHistory";
import { refreshMvCommand } from "../mcp/refreshMvCommand";
import { usePolly } from "../context/pollyState";
import type {
  ChoiceAnswer,
  ClientToolResult,
  ConfirmRequest,
  PresentChoiceRequest,
} from "../mcp/clientTools";
import { gql } from "@apollo/client";
import { useResizableSize } from "../hooks/useResizableSize";
import { FormField, FormFooter, FormLayout } from "./form/FormLayout";
import { Tip, TipSurface } from "./Tip";
import { ChatArtifact } from "./ChatArtifact";
import { ChatAvatar } from "./ChatAvatar";
import { personName, type ChatAuthor } from "./chatAuthor";
import { EmojiPicker } from "./EmojiPicker";
import { insertAtCaret } from "../lib/insertAtCaret";
import { adminRequestSent, serverToolRan } from "../mcp/pollyWrites";

const MIN_WIDTH = 320;
const MAX_WIDTH = 900;
const DEFAULT_WIDTH = 360;

// REQ-1806: a brief, enumerated demo prompt list shown only before the first message — picked to
// showcase distinct real capabilities (catalog search, subscription sources, page awareness, the
// Data Profiler REQ-1934, fakes REQ-1494), plus one that's just for personality. Keys under
// chatPanel.suggestion in the i18n catalogs; the question sent is the text shown.
const SUGGESTION_KEYS = ["name", "page", "sources", "inflation", "profile", "fakes"] as const;

/**
 * REQ-1795: the chat assistant panel — a v1 slice proving the client-tool pause/resume
 * plumbing end to end (navigate + refresh_mv), separate from the existing McpExplorePage.tsx
 * (a dedicated page using the same backend but not yet sharing this hook).
 *
 * Docked, not an overlay (REQ-1803): rendered as a flex sibling of `<main>` inside `.app-body`,
 * so opening it SHRINKS the main content's flex-basis rather than covering it — the same layout
 * relationship `.section-nav` already has with `<main>`. `App.tsx` places `<ChatPanel />` after
 * `<main>` in that row; this component owns only its own width and contents, not the row layout.
 *
 * Kept deliberately minimal: no persisted history, no input recall, no Claude Desktop panel —
 * those are McpExplorePage.tsx concerns. This proves the mechanism; broadening the client-tool
 * set to the full admin_schema mutation surface, sharing this hook with McpExplorePage, and
 * persisting the panel's conversation are explicit follow-ups.
 */
/** A code block wraps within the panel instead of running past it (a mutation, a long SQL). */
const WRAP = { whiteSpace: "pre-wrap", wordBreak: "break-word" } as const;
const MARKDOWN_COMPONENTS = {
  pre: (props: React.ComponentPropsWithoutRef<"pre">) => <pre {...props} style={WRAP} />,
  a: MarkdownLink,
};

export function ChatPanel() {
  const { t } = useTranslation();
  const suggestedQuestions = SUGGESTION_KEYS.map((k) => t(`chatPanel.suggestion.${k}`));
  const { role, selectedRoles, givenName, familyName, displayName, email, picture } = useAuth();
  // REQ-1795 (amended 2026-12-17, AVATARS AND EMOJI): who wrote each message, for its avatar.
  const me: ChatAuthor = {
    kind: "person",
    name: personName({ givenName, familyName, displayName, email }),
    picture,
  };
  const POLLY: ChatAuthor = { kind: "polly" };
  // REQ-1812: local-dev/demo (unsecured) auth reconstructs request.state.assignments purely from
  // this header, splitting it on commas (see provisa/auth/middleware.py) — sending only role?.id
  // (the single collapsed "acting" role) meant the "Role: All" case never actually carried the
  // rest of the user's held roles to the server, so a capability held only via a second role (e.g.
  // org_admin's source_registration) never triggered REQ-1799's confirm_required shortcut and
  // Polly always queued a pending request instead of asking permission to act directly. In the
  // real authenticated path this is harmless: the server ignores extra ids there and re-derives
  // the true assignment set from the DB/claims regardless of what the header says.
  const roleId = selectedRoles.map((r) => r.id).join(",") || (role?.id ?? "");
  const navigate = useNavigate();
  const location = useLocation();
  const {
    open,
    checkingConfig,
    unconfiguredReason,
    setUnconfiguredReason,
    openPolly,
    closePolly,
    shownExchange,
  } = usePolly();
  const [draft, setDraft] = useState("");
  // REQ-1795: the prompts sent, stepped through with Up and Down.
  const promptHistory = usePromptHistory(draft, setDraft);

  // Resizable width (REQ-1795), persisted per browser so it survives closing/reopening the
  // panel and page reloads. Dragged from a handle on the drawer's left edge.
  // The mechanism is shared with the pages' detail panels (useResizableSize).
  const {
    ref: panelRef,
    size: width,
    startResize,
    onHandleKeyDown,
  } = useResizableSize<HTMLDivElement>("provisa.chatPanel.width", {
    initial: DEFAULT_WIDTH,
    min: MIN_WIDTH,
    max: MAX_WIDTH,
  });

  // A single pending confirmation at a time — refresh_mv (and future confirm-gated tools) await
  // this Promise before the client tool executor returns its result.
  const pendingResolveRef = useRef<((ok: boolean) => void) | null>(null);
  const [confirmState, setConfirmState] = useState<ConfirmRequest | null>(null);
  const confirm = (opts: ConfirmRequest): Promise<boolean> =>
    new Promise((resolve) => {
      pendingResolveRef.current = resolve;
      // REQ-2114: a change Polly makes through the admin API is shown in the conversation, and the
      // user's answer is recorded there, so the transcript says what was done and who agreed.
      if (opts.detail !== undefined) {
        pushMessage({
          role: "assistant",
          text: `${opts.message}\n\n\`\`\`\n${opts.detail}\n\`\`\``,
        });
      }
      setConfirmState(opts);
    });
  const resolveConfirm = (ok: boolean) => {
    if (confirmState?.detail !== undefined) {
      pushMessage({ role: "user", text: ok ? t("chatPanel.confirmed") : t("chatPanel.cancelled") });
    }
    setConfirmState(null);
    pendingResolveRef.current?.(ok);
    pendingResolveRef.current = null;
  };

  // REQ-1810: present_choice's widget — a single pending question at a time, same await-a-Promise
  // shape as `confirm` above, generalized to carry the answer's actual value (not just ok/cancel).
  const pendingChoiceResolveRef = useRef<((answer: ChoiceAnswer) => void) | null>(null);
  const [choiceState, setChoiceState] = useState<PresentChoiceRequest | null>(null);
  const [choiceDraft, setChoiceDraft] = useState<string[]>([]);
  // REQ-1816: the listed options are never exhaustive — every mode also offers a free-text
  // "Something else" escape hatch rather than forcing the user into one of the model's options.
  const OTHER = "__other__";
  const [otherText, setOtherText] = useState("");
  const [yesNoOther, setYesNoOther] = useState(false);
  // REQ-1843: the dialog defaulted to dead center, which reliably covered the very message the
  // choice was ABOUT — reported live for a glossary-update confirmation, where the choice sat
  // directly over the term list it was asking about. Default position moved to the top of the
  // panel (the newest content is at the BOTTOM, since REQ-1841's auto-scroll follows it there),
  // and this offset is the escape hatch for whatever that default still doesn't clear: dragging
  // by the handle bar repositions it anywhere within the panel. Reset to the default (null) for
  // every new question — a drag offset from answering one choice has no reason to apply to the
  // next, unrelated one.
  const [choiceDragOffset, setChoiceDragOffset] = useState<{ x: number; y: number } | null>(null);
  const choiceDragStateRef = useRef<{
    startX: number;
    startY: number;
    origX: number;
    origY: number;
  } | null>(null);
  const onChoiceDragPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    // jsdom (unit tests) has no Pointer Capture implementation; a real browser always does.
    e.currentTarget.setPointerCapture?.(e.pointerId);
    choiceDragStateRef.current = {
      startX: e.clientX,
      startY: e.clientY,
      origX: choiceDragOffset?.x ?? 0,
      origY: choiceDragOffset?.y ?? 0,
    };
  };
  const onChoiceDragPointerMove = (e: React.PointerEvent<HTMLDivElement>) => {
    const drag = choiceDragStateRef.current;
    if (!drag) return;
    setChoiceDragOffset({
      x: drag.origX + (e.clientX - drag.startX),
      y: drag.origY + (e.clientY - drag.startY),
    });
  };
  const onChoiceDragPointerUp = () => {
    choiceDragStateRef.current = null;
  };
  const presentChoice = (req: PresentChoiceRequest): Promise<ChoiceAnswer> =>
    new Promise((resolve) => {
      pendingChoiceResolveRef.current = resolve;
      // REQ-1816: the options Polly recommends arrive selected; clientTools checked each is an option.
      setChoiceDraft(req.recommended ?? []);
      setOtherText("");
      setYesNoOther(false);
      setChoiceDragOffset(null);
      setChoiceState(req);
      // REQ-1818: the question itself is tool INPUT, never part of the model's own streamed text
      // — without this the transcript shows the answer with no question it was answering. Recorded
      // as the assistant's own message so the chat window stays a complete record of the exchange.
      pushMessage({ role: "assistant", text: req.question });
    });
  // REQ-1813: record what was picked as an ordinary chat message, so the choice has a visible,
  // scrollable trace in the conversation instead of vanishing once the widget closes.
  const describeChoice = (answer: ChoiceAnswer): string => {
    if (answer === null) return t("chatPanel.choiceClosed");
    if (typeof answer === "boolean") return answer ? "Yes" : "No";
    if (Array.isArray(answer)) return answer.length > 0 ? answer.join(", ") : "(none selected)";
    return answer;
  };
  const resolveChoice = (answer: ChoiceAnswer) => {
    setChoiceState(null);
    pushMessage({ role: "user", text: describeChoice(answer) });
    pendingChoiceResolveRef.current?.(answer);
    pendingChoiceResolveRef.current = null;
  };

  // REQ-1795: the ONLY place clientTools.ts's `refresh_mv` dispatch makes its change. REQ-1008:
  // it runs the system command provisa.refresh_mv as the acting role, as every surface does.
  const runMutation = async (
    name: string,
    variables: Record<string, unknown>,
  ): Promise<ClientToolResult> => {
    if (name === "refresh_mv") return refreshMvCommand(String(variables.mvId), roleId);
    return { success: false, message: `no mutation wired for client tool ${name}` };
  };

  // REQ-1820: create_source_now/register_table_now run entirely server-side — no Apollo mutation
  // is ever issued from the browser for them, so nothing tells an already-open admin page (e.g.
  // Sources) that its list is now stale. Refetch every ACTIVE query on the page whenever one of
  // these tools completes, success or failure, so the UI reconciles with whatever the server
  // actually did rather than staying frozen at pre-chat state.
  const apolloClient = useApolloClient();
  // REQ-1845: the glossary admin page is REST-backed (`/admin/glossary/*`, never GraphQL), so
  // Apollo's refetchQueries above does nothing for it — reported live: editing terms through
  // Polly left an already-open Glossary page showing stale data until manually refreshed. A
  // plain window CustomEvent (not another Apollo/context wiring) lets any REST-backed admin page
  // opt in the same way GlossaryTab does below, without ChatPanel needing to know which page, if
  // any, is currently mounted.
  // REQ-2114: any admin mutation Polly proposes, sent once the user confirmed it, by the user's own
  // Apollo session -- the UI's own path, so every capability check the UI meets applies. Every
  // active query is refetched afterwards, so an open admin page shows what the change did.
  const runAdminMutation = async (
    mutation: string,
    variables: Record<string, unknown>,
  ): Promise<ClientToolResult> => {
    try {
      const result = await apolloClient.mutate({ mutation: gql(mutation), variables });
      return { success: true, message: JSON.stringify(result.data ?? null) };
    } catch (e) {
      return { success: false, message: String(e) };
    } finally {
      void apolloClient.refetchQueries({ include: "active" });
    }
  };
  // REQ-2114: the file a route that uploads one is sent, chosen by the user in the chat.
  const pendingFileResolveRef = useRef<((file: File | null) => void) | null>(null);
  const [filePrompt, setFilePrompt] = useState<string | null>(null);
  const [chosenFile, setChosenFile] = useState<File | null>(null);
  const chooseFile = (prompt: string): Promise<File | null> =>
    new Promise((resolve) => {
      pendingFileResolveRef.current = resolve;
      setChosenFile(null);
      setFilePrompt(prompt);
    });
  const resolveFile = (file: File | null) => {
    setFilePrompt(null);
    pendingFileResolveRef.current?.(file);
    pendingFileResolveRef.current = null;
  };

  const onServerToolResult = (name: string) => serverToolRan(name);
  // A change sent through admin_request refreshes what it changed, as runAdminMutation's does.
  const changed = (path: string) =>
    adminRequestSent(path, () => void apolloClient.refetchQueries({ include: "active" }));

  const {
    messages,
    tools,
    busy,
    error,
    send,
    cancel,
    clear,
    pushMessage,
    attachments,
    attach,
    detach,
  } = useMcpChat(
    roleId,
    { navigate, confirm, runMutation, presentChoice, runAdminMutation, chooseFile, changed },
    // The route with its query: a page's open object is in it (the Ontology page's ?term=<id>).
    `${location.pathname}${location.search}`,
    onServerToolResult,
  );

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

  // REQ-2114: a file the person attaches is read into this browser session and sent with every
  // turn; one over the stated limit is refused here at once (the server refuses it as well).
  const [attachError, setAttachError] = useState<string | null>(null);
  const attachLimitMb = MAX_ATTACHMENT_BYTES / (1024 * 1024);
  const onAttach = async (file: File | null) => {
    if (!file) return;
    if (attachments.length >= MAX_ATTACHMENTS) {
      setAttachError(t("chatPanel.attachTooMany", { max: MAX_ATTACHMENTS }));
      return;
    }
    if (file.size > MAX_ATTACHMENT_BYTES) {
      setAttachError(t("chatPanel.attachTooLarge", { name: file.name, limit: attachLimitMb }));
      return;
    }
    setAttachError(null);
    await attach(file);
  };

  const onSend = () => {
    // REQ-1806: while the suggestions are showing, typing just the number of one ("1", "2", …)
    // and sending it means the same thing as clicking it — send the full question, not the digit.
    const asIndex = messages.length === 0 ? Number(draft.trim()) : NaN;
    const text =
      Number.isInteger(asIndex) && asIndex >= 1 && asIndex <= suggestedQuestions.length
        ? suggestedQuestions[asIndex - 1]
        : draft;
    setDraft("");
    promptHistory.record(text);
    // REQ-1795 (amended 2026-12-17, STOP AND QUEUED PROMPTS): while Polly answers, the prompt waits
    // in the queue and is sent when her answer ends.
    if (busy) {
      if (text.trim()) enqueue(text.trim());
      return;
    }
    void send(text);
  };

  // REQ-1815: Stop refocuses + briefly highlights the prompt box so the user can immediately
  // continue typing, instead of just silently killing the request. The textarea is still
  // `disabled={busy}` at the instant Stop is clicked — a disabled element can't take focus — so
  // the actual focus+flash is deferred to the effect below, which fires once `busy` (and the
  // `disabled` attribute with it) has actually flipped back to false.
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const [flashPrompt, setFlashPrompt] = useState(false);
  const stoppedRef = useRef(false);
  const stopSend = () => {
    stoppedRef.current = true;
    cancel();
  };

  // REQ-1795 (amended 2026-12-17, STOP AND QUEUED PROMPTS): prompts sent while Polly answers, in
  // order. Each can be edited or removed until it is sent; Stop leaves them in place.
  const [queue, setQueue] = useState<{ id: number; text: string }[]>([]);
  const queueSeq = useRef(0);
  const [editing, setEditing] = useState<{ id: number; text: string } | null>(null);
  const enqueue = (text: string) => setQueue((q) => [...q, { id: ++queueSeq.current, text }]);
  const unqueue = (id: number) => setQueue((q) => q.filter((item) => item.id !== id));
  const saveEdit = () => {
    if (editing === null) return;
    const text = editing.text.trim();
    // Emptied, the prompt is removed: there is nothing left to send.
    setQueue((q) =>
      text
        ? q.map((item) => (item.id === editing.id ? { ...item, text } : item))
        : q.filter((item) => item.id !== editing.id),
    );
    setEditing(null);
  };
  const sendQueued = (id: number) => {
    const item = queue.find((q) => q.id === id);
    if (item === undefined || busy) return;
    unqueue(id);
    void send(item.text);
  };
  // What the effect below reads when her answer ends: this render's queue and `send`, whose
  // history already holds the answer that just ended.
  const drainRef = useRef({ queue, editing, send });
  useEffect(() => {
    drainRef.current = { queue, editing, send };
  });
  const wasBusyRef = useRef(busy);
  useEffect(() => {
    const ended = wasBusyRef.current && !busy;
    wasBusyRef.current = busy;
    if (!ended) return;
    if (stoppedRef.current) {
      // Stopped: the queue stays as it is (each prompt in it can still be sent, edited or
      // removed), and the prompt box takes focus for the next thing to say.
      stoppedRef.current = false;
      textareaRef.current?.focus();
      setFlashPrompt(true);
      const t = window.setTimeout(() => setFlashPrompt(false), 650);
      return () => window.clearTimeout(t);
    }
    // Her answer ended: the first queued prompt not being edited goes next.
    const { queue: waiting, editing: inEdit, send: sendNow } = drainRef.current;
    const next = waiting.find((item) => item.id !== inEdit?.id);
    if (next === undefined) return;
    setQueue((q) => q.filter((item) => item.id !== next.id));
    void sendNow(next.text);
  }, [busy]);

  // REQ-1795 (amended 2026-12-17, AVATARS AND EMOJI): a picked emoji goes in at the caret, and
  // the caret is put back right after it once the draft has re-rendered.
  const caretAfterInsert = useRef<number | null>(null);
  const insertEmoji = (emoji: string) => {
    // The picker sits in the prompt box's own corner, so the box is mounted whenever it is.
    const box = textareaRef.current!;
    const { value, caret } = insertAtCaret(draft, box.selectionStart, box.selectionEnd, emoji);
    caretAfterInsert.current = caret;
    setDraft(value);
  };
  useEffect(() => {
    const caret = caretAfterInsert.current;
    if (caret === null) return;
    caretAfterInsert.current = null;
    const box = textareaRef.current!;
    box.focus();
    box.setSelectionRange(caret, caret);
  }, [draft]);

  // REQ-1821: the tool-call log has a max height (it can grow long over a multi-step turn), so it
  // needs to auto-scroll to the newest entry the same way the message list would, rather than
  // leaving new badges to appear below the visible area.
  const toolsScrollRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = toolsScrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [tools]);

  // REQ-1841: the message list itself never had this — a long streamed reply (many tool round
  // trips + a growing assistant bubble) just grows BELOW the current scroll position with the
  // viewport never following it, so the visible text looks frozen at whatever was on screen when
  // the turn started, even though the full reply already arrived. Verified live: the network/SSE
  // stream completes correctly (confirmed via a server-side event log capturing the full,
  // multi-round exchange) while the on-screen text stays stuck on the first sentence. Every
  // update to `messages` follows the newest content, matching toolsScrollRef just above.
  const messagesScrollRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = messagesScrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages]);

  // REQ-1805: mic-to-text — appends the transcript to whatever's already typed, so a person can
  // dictate a follow-on clause instead of only replacing the draft.
  const speech = useSpeechToText((transcript) =>
    setDraft((prev) => (prev.trim() ? `${prev.trim()} ${transcript}` : transcript)),
  );

  if (!open) {
    return (
      <>
        <Tip text={t("chatPanel.toggleTooltip")} position="left">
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
            onClick={() => void openPolly()}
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
          flex: `0 0 ${width}px`,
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

        {tools.length > 0 && (
          <ScrollArea.Autosize
            mah={96}
            mb="xs"
            viewportRef={toolsScrollRef}
            data-testid="chat-panel-tool-log"
          >
            <Group gap={6} wrap="wrap">
              {tools.map((tl, i) => (
                <TipSurface
                  key={i}
                  content={
                    <Text
                      component="pre"
                      size="xs"
                      style={{ margin: 0, whiteSpace: "pre-wrap", maxWidth: 280 }}
                    >
                      {tl.input !== undefined ? JSON.stringify(tl.input, null, 2) : "(no params)"}
                    </Text>
                  }
                >
                  <Badge
                    size="sm"
                    variant={tl.running ? "outline" : "light"}
                    color={tl.error ? "red" : tl.running ? "grape" : "teal"}
                    data-testid="chat-panel-tool-badge"
                    data-running={tl.running ? "true" : "false"}
                    leftSection={
                      tl.running ? (
                        <Loader size={10} color="grape" data-testid="chat-panel-tool-spinner" />
                      ) : tl.error ? (
                        <X size={10} data-testid="chat-panel-tool-error-icon" />
                      ) : (
                        <Check size={10} data-testid="chat-panel-tool-done-icon" />
                      )
                    }
                  >
                    {tl.name}
                  </Badge>
                </TipSurface>
              ))}
            </Group>
          </ScrollArea.Autosize>
        )}

        {error && (
          <Alert color="red" mb="xs" data-testid="chat-panel-error">
            {error.message}
            {error.action && (
              <Button
                size="xs"
                variant="light"
                mt={6}
                onClick={() => {
                  closePolly();
                  navigate(error.action!.route);
                }}
              >
                {error.action.label}
              </Button>
            )}
          </Alert>
        )}

        <ScrollArea style={{ flex: 1 }} mb="sm" viewportRef={messagesScrollRef}>
          {messages.length === 0 && (
            <Stack gap={6} align="flex-start" data-testid="chat-panel-suggestions">
              <Text size="xs" c="dimmed">
                {t("chatPanel.tryAsking")}
              </Text>
              {suggestedQuestions.map((q, i) => (
                <Button
                  key={q}
                  variant="light"
                  size="xs"
                  justify="flex-start"
                  // Its own width, but never wider than the panel.
                  maw="100%"
                  onClick={() => {
                    promptHistory.record(q);
                    void send(q);
                  }}
                  disabled={busy}
                >
                  {i + 1}. {q}
                </Button>
              ))}
            </Stack>
          )}
          {messages.map((m, i) => (
            <Group
              key={i}
              data-testid="chat-message"
              align="flex-start"
              gap={6}
              wrap="nowrap"
              mb="sm"
            >
              <ChatAvatar author={m.role === "user" ? me : POLLY} />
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
                <ReactMarkdown remarkPlugins={[remarkGfm]} components={MARKDOWN_COMPONENTS}>
                  {m.text || (busy && i === messages.length - 1 && !m.artifacts ? "…" : "")}
                </ReactMarkdown>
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
          ))}
        </ScrollArea>

        {queue.length > 0 && (
          <Stack gap={4} mb="xs" data-testid="chat-panel-queue">
            {queue.map((item) => (
              <Paper key={item.id} withBorder p={4} radius="sm" data-testid="chat-panel-queued">
                <Group gap={4} wrap="nowrap" align="flex-start">
                  <Badge size="xs" variant="light" color="gray" mt={2} style={{ flexShrink: 0 }}>
                    {t("chatPanel.queued")}
                  </Badge>
                  {editing?.id === item.id ? (
                    <Textarea
                      data-testid="chat-panel-queued-editor"
                      aria-label={t("chatPanel.queuedEdit")}
                      size="xs"
                      autosize
                      minRows={1}
                      maxRows={4}
                      autoFocus
                      style={{ flex: 1 }}
                      value={editing.text}
                      onChange={(e) => setEditing({ id: item.id, text: e.currentTarget.value })}
                      onBlur={saveEdit}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && !e.shiftKey) {
                          e.preventDefault();
                          saveEdit();
                        } else if (e.key === "Escape") {
                          e.preventDefault();
                          setEditing(null);
                        }
                      }}
                    />
                  ) : (
                    <Text size="xs" style={{ flex: 1, minWidth: 0, ...WRAP }}>
                      {item.text}
                    </Text>
                  )}
                  {!busy && (
                    <Tip text={t("chatPanel.queuedSend")} named>
                      <ActionIcon
                        size="xs"
                        variant="subtle"
                        data-testid="chat-panel-queued-send"
                        aria-label={t("chatPanel.queuedSend")}
                        onClick={() => sendQueued(item.id)}
                      >
                        <Play size={10} fill="currentColor" />
                      </ActionIcon>
                    </Tip>
                  )}
                  <Tip text={t("chatPanel.queuedEdit")} named>
                    <ActionIcon
                      size="xs"
                      variant="subtle"
                      color="gray"
                      data-testid="chat-panel-queued-edit"
                      aria-label={t("chatPanel.queuedEdit")}
                      onClick={() => setEditing({ id: item.id, text: item.text })}
                    >
                      <Pencil size={10} />
                    </ActionIcon>
                  </Tip>
                  <Tip text={t("chatPanel.queuedRemove")} named>
                    <ActionIcon
                      size="xs"
                      variant="subtle"
                      color="gray"
                      data-testid="chat-panel-queued-remove"
                      aria-label={t("chatPanel.queuedRemove")}
                      onClick={() => {
                        if (editing?.id === item.id) setEditing(null);
                        unqueue(item.id);
                      }}
                    >
                      <Trash2 size={10} />
                    </ActionIcon>
                  </Tip>
                </Group>
              </Paper>
            ))}
          </Stack>
        )}

        <Textarea
          ref={textareaRef}
          className={flashPrompt ? "chat-panel-textarea-flash" : undefined}
          placeholder={t("chatPanel.composerPlaceholder")}
          value={draft}
          onChange={(e) => setDraft(e.currentTarget.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              onSend();
              return;
            }
            promptHistory.onKeyDown(e);
          }}
          autosize
          minRows={2}
          maxRows={6}
          rightSectionPointerEvents="auto"
          // 26px per icon: Stop while she answers, the emoji picker, attach, and the mic.
          rightSectionWidth={6 + 26 * ((busy ? 1 : 0) + 2 + (speech.supported ? 1 : 0))}
          rightSection={
            <Group gap={2} wrap="nowrap">
              {/* REQ-1795 (amended 2026-12-17): Stop is a square icon in the prompt box's corner,
                  its label the tooltip and aria-label; the box stays usable meanwhile. */}
              {busy && (
                <Tip text={t("chatPanel.stop")} named>
                  <ActionIcon
                    variant="subtle"
                    color="red"
                    size="sm"
                    data-testid="chat-panel-stop"
                    aria-label={t("chatPanel.stop")}
                    onClick={stopSend}
                  >
                    <Square size={12} fill="currentColor" className="chat-panel-stop-icon" />
                  </ActionIcon>
                </Tip>
              )}
              <EmojiPicker onPick={insertEmoji} />
              <FileButton onChange={(f) => void onAttach(f)} accept={ATTACHMENT_ACCEPT}>
                {(props) => (
                  <Tip text={t("chatPanel.attach", { limit: attachLimitMb })}>
                    <ActionIcon
                      {...props}
                      variant="subtle"
                      size="sm"
                      data-testid="chat-panel-attach"
                      aria-label={t("chatPanel.attach", { limit: attachLimitMb })}
                      disabled={busy}
                    >
                      <Paperclip size={14} />
                    </ActionIcon>
                  </Tip>
                )}
              </FileButton>
              {speech.supported && (
                <Tip text={speech.listening ? t("chatPanel.stopListening") : t("chatPanel.speak")}>
                  <ActionIcon
                    variant={speech.listening ? "filled" : "subtle"}
                    color={speech.listening ? "red" : undefined}
                    size="sm"
                    data-testid="chat-panel-mic"
                    disabled={busy}
                    onClick={() => (speech.listening ? speech.stop() : speech.start())}
                  >
                    {speech.listening ? <MicOff size={14} /> : <Mic size={14} />}
                  </ActionIcon>
                </Tip>
              )}
            </Group>
          }
        />
        {attachError && (
          <Text size="xs" c="red" mt={4} data-testid="chat-panel-attach-error">
            {attachError}
          </Text>
        )}
        {attachments.length > 0 && (
          <Group gap={4} mt={4} data-testid="chat-panel-attachments">
            {attachments.map((a) => (
              <Pill
                key={a.id}
                withRemoveButton
                disabled={busy}
                onRemove={() => detach(a.id)}
                removeButtonProps={{
                  "aria-label": t("chatPanel.removeAttachment", { name: a.name }),
                }}
                data-testid="chat-panel-attachment"
              >
                {a.name}
              </Pill>
            ))}
          </Group>
        )}
        {/* REQ-1815, REQ-1795 (amended 2026-12-17): Send. While Polly answers it queues the
            prompt; Stop is the icon in the prompt box's corner. */}
        <Button
          mt="xs"
          leftSection={<Play size={14} fill="currentColor" />}
          onClick={onSend}
          disabled={!draft.trim()}
          data-testid="chat-panel-send"
        >
          {t("chatPanel.send")}
        </Button>

        {/* REQ-1812: confined WITHIN the chat panel, not the viewport. Must be a DESCENDANT of this
          Box (not a sibling rendered after it closes) — position: absolute anchors against the
          nearest POSITIONED ancestor, and rendering it outside the panel meant its ancestor was
          effectively the document, so it covered the whole app regardless of where the panel was
          docked. A plain overlay Box here, not Mantine's <ModalLayout> (which portals to document.body
          and can't be confined to an arbitrary container at all).
          REQ-1843: anchored to the TOP now, not centered — the newest content (the message the
          choice is usually asking about) sits at the BOTTOM, since REQ-1841's auto-scroll follows
          it there, so a top anchor is the default position least likely to cover it. The backdrop
          is a light scrim (just enough to show something is modal and to catch a click-outside),
          not the near-opaque one before, so anything it does still cover stays legible
          underneath. The drag handle is the escape hatch for whatever that isn't enough for. */}
        {choiceState && (
          <Box
            data-testid="chat-panel-choice-modal"
            style={{
              position: "absolute",
              inset: 0,
              display: "flex",
              alignItems: "flex-start",
              justifyContent: "center",
              padding: "var(--mantine-spacing-md)",
              background: "rgba(0, 0, 0, 0.12)",
              zIndex: 20,
            }}
            onClick={(e) => {
              // Closed without choosing: an answer of its own, recorded and sent as such.
              if (e.target === e.currentTarget) resolveChoice(null);
            }}
          >
            <Paper
              shadow="md"
              radius="md"
              p="md"
              withBorder
              style={{
                maxWidth: "90%",
                width: 340,
                transform: choiceDragOffset
                  ? `translate(${choiceDragOffset.x}px, ${choiceDragOffset.y}px)`
                  : undefined,
              }}
            >
              <Group
                justify="center"
                mb="xs"
                data-testid="chat-panel-choice-modal-drag-handle"
                onPointerDown={onChoiceDragPointerDown}
                onPointerMove={onChoiceDragPointerMove}
                onPointerUp={onChoiceDragPointerUp}
                onPointerCancel={onChoiceDragPointerUp}
                style={{ cursor: "grab", touchAction: "none", margin: "-8px -8px 4px" }}
              >
                <GripHorizontal size={16} color="var(--mantine-color-dimmed)" />
              </Group>
              <Text fw={600} size="sm" mb="sm">
                {choiceState.question}
              </Text>

              {choiceState.mode === "yes_no" &&
                (yesNoOther ? (
                  <Stack gap="sm">
                    <TextInput
                      placeholder={t("chatPanel.typeAnswer")}
                      value={otherText}
                      onChange={(e) => setOtherText(e.currentTarget.value)}
                      autoFocus
                    />
                    <Group justify="flex-start">
                      <Button
                        disabled={!otherText.trim()}
                        onClick={() => resolveChoice(otherText.trim())}
                      >
                        {t("chatPanel.submit")}
                      </Button>
                      <Button variant="subtle" size="xs" onClick={() => setYesNoOther(false)}>
                        {t("chatPanel.backToYesNo")}
                      </Button>
                    </Group>
                  </Stack>
                ) : (
                  <Group justify="flex-start">
                    <Button onClick={() => resolveChoice(true)}>{t("chatPanel.yes")}</Button>
                    <Button variant="default" onClick={() => resolveChoice(false)}>
                      {t("chatPanel.no")}
                    </Button>
                    <Button variant="subtle" size="xs" onClick={() => setYesNoOther(true)}>
                      {t("chatPanel.typeSomethingElse")}
                    </Button>
                  </Group>
                ))}

              {choiceState.mode === "single" && (
                <Stack gap="sm">
                  <Radio.Group value={choiceDraft[0] ?? ""} onChange={(v) => setChoiceDraft([v])}>
                    <Stack gap={6} mt="xs">
                      {choiceState.options?.map((opt) => (
                        <Radio key={opt} value={opt} label={opt} />
                      ))}
                      <Radio value={OTHER} label={t("chatPanel.typeSomethingElse")} />
                    </Stack>
                  </Radio.Group>
                  {choiceDraft[0] === OTHER && (
                    <TextInput
                      placeholder={t("chatPanel.typeAnswer")}
                      value={otherText}
                      onChange={(e) => setOtherText(e.currentTarget.value)}
                      autoFocus
                    />
                  )}
                  <Group justify="flex-start">
                    <Button
                      disabled={!choiceDraft[0] || (choiceDraft[0] === OTHER && !otherText.trim())}
                      onClick={() =>
                        resolveChoice(choiceDraft[0] === OTHER ? otherText.trim() : choiceDraft[0])
                      }
                    >
                      {t("chatPanel.submit")}
                    </Button>
                  </Group>
                </Stack>
              )}

              {choiceState.mode === "multi" && (
                <Stack gap="sm">
                  <Checkbox.Group value={choiceDraft} onChange={setChoiceDraft}>
                    <Stack gap={6} mt="xs">
                      {choiceState.options?.map((opt) => (
                        <Checkbox key={opt} value={opt} label={opt} />
                      ))}
                      <Checkbox value={OTHER} label={t("chatPanel.typeSomethingElse")} />
                    </Stack>
                  </Checkbox.Group>
                  {choiceDraft.includes(OTHER) && (
                    <TextInput
                      placeholder={t("chatPanel.typeAnswer")}
                      value={otherText}
                      onChange={(e) => setOtherText(e.currentTarget.value)}
                      autoFocus
                    />
                  )}
                  <Group justify="flex-start">
                    <Button
                      onClick={() => {
                        const rest = choiceDraft.filter((v) => v !== OTHER);
                        const extra =
                          choiceDraft.includes(OTHER) && otherText.trim() ? [otherText.trim()] : [];
                        resolveChoice([...rest, ...extra]);
                      }}
                    >
                      {t("chatPanel.submit")}
                    </Button>
                  </Group>
                </Stack>
              )}
            </Paper>
          </Box>
        )}
      </Box>

      <ModalLayout
        opened={confirmState !== null}
        onClose={() => resolveConfirm(false)}
        title={confirmState?.title}
        polly
      >
        <FormLayout>
          <FormField size="full">
            <Text size="sm">{confirmState?.message}</Text>
          </FormField>
          {confirmState?.detail !== undefined && (
            <FormField size="full">
              <Code block data-testid="chat-confirm-detail" style={WRAP}>
                {confirmState.detail}
              </Code>
            </FormField>
          )}
          <FormFooter
            onCancel={() => resolveConfirm(false)}
            action={<Button onClick={() => resolveConfirm(true)}>{t("chatPanel.confirm")}</Button>}
          />
        </FormLayout>
      </ModalLayout>

      <ModalLayout
        opened={filePrompt !== null}
        onClose={() => resolveFile(null)}
        title={filePrompt}
        polly
      >
        <FormLayout>
          <FormField size="full">
            <FileInput
              label={t("chatPanel.chooseFile")}
              data-testid="chat-choose-file"
              value={chosenFile}
              onChange={setChosenFile}
            />
          </FormField>
          <FormFooter
            onCancel={() => resolveFile(null)}
            action={
              <Button
                data-testid="chat-choose-file-send"
                disabled={chosenFile === null}
                onClick={() => resolveFile(chosenFile)}
              >
                {t("chatPanel.send")}
              </Button>
            }
          />
        </FormLayout>
      </ModalLayout>
    </>
  );
}
