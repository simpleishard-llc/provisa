// Copyright (c) 2026 Kenneth Stott
// Canary: 09d3b997-1af2-4786-9bb9-2029ed53525d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A conversation as its person has it: the tools at work, the messages, the prompts waiting and the
// prompt box. Polly's panel and an agent's Chat view (REQ-2465) both draw this one.

import { useEffect, useRef, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  FileButton,
  Group,
  Paper,
  Pill,
  ScrollArea,
  Stack,
  Text,
  Textarea,
} from "@mantine/core";
import { Mic, MicOff, Paperclip, Pencil, Play, Square, Trash2 } from "lucide-react";
import { useAuth } from "../context/AuthContext";
import type { ChatSession } from "../hooks/useChatSession";
import {
  ATTACHMENT_ACCEPT,
  MAX_ATTACHMENT_BYTES,
  MAX_ATTACHMENTS,
  type ChatMsg,
} from "../hooks/useMcpChat";
import { useSpeechToText } from "../hooks/useSpeechToText";
import { insertAtCaret } from "../lib/insertAtCaret";
import { followUpChips } from "../lib/followUps";
import { ChatFollowUps } from "./ChatFollowUps";
import { ChatMessageList } from "./ChatMessageList";
import { personName, type ChatAuthor } from "./chatAuthor";
import { WRAP } from "./chatWrap";
import { EmojiPicker } from "./EmojiPicker";
import { ChatTools } from "./ChatTools";
import { Tip } from "./Tip";

export function ChatConversation({
  session,
  messages = session.messages,
  answeredBy,
  placeholder,
  suggestions: starters,
  followUps = [],
  offered = null,
  onOfferDone,
  opening,
  under,
  stepsInline = false,
  onLeave,
  answerActions = false,
}: {
  session: ChatSession;
  /** The messages shown: the last of them, where only what was just said is; else all. */
  messages?: ChatMsg[];
  /** Who answers, for the avatar. */
  answeredBy: ChatAuthor;
  placeholder: string;
  /** REQ-1806: questions to start from, shown until the first message. */
  suggestions: string[];
  /** REQ-2434: the follow-up chips of the last answer, each its text; none, no row. */
  followUps?: string[];
  /** REQ-2432: the request a Polly hint offers, shown as a suggestion (the first of them, before
      the first message) until it is chosen or the person sends something else; never sent for
      them. */
  offered?: string | null;
  /** Told when the offered request is chosen or another message is sent. */
  onOfferDone?: () => void;
  /** What is shown before the first message, above the suggestions. */
  opening?: ReactNode;
  /** What a message shows under its text. */
  under?: (message: ChatMsg) => ReactNode;
  /** Whether each reply shows the tools it called, in place of the last one's above them all. */
  stepsInline?: boolean;
  /** Told before the chat sends the person to another page. */
  onLeave?: () => void;
  /** REQ-2433: its answers offer Retry, Edit and resend, and their queries' editors (Polly's). */
  answerActions?: boolean;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { givenName, familyName, displayName, email, picture } = useAuth();
  // REQ-1795 (amended 2026-12-17, AVATARS AND EMOJI): who wrote each message, for its avatar.
  const me: ChatAuthor = {
    kind: "person",
    name: personName({ givenName, familyName, displayName, email }),
    picture,
  };
  const {
    tools,
    busy,
    error,
    attachments,
    attach,
    detach,
    draft,
    setDraft,
    followUpsHiddenFor,
    setFollowUpsHiddenFor,
    promptHistory,
    say,
    stop,
    stops,
    queue,
    editing,
    setEditing,
    saveEdit,
    sendQueued,
    unqueue,
    lastAsked,
    retry,
    editLast,
    endEdit,
  } = session;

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

  // REQ-2432: before the first message the offered request leads the suggestions.
  const suggestions = offered && messages.length === 0 ? [offered, ...starters] : starters;

  const onSend = () => {
    // REQ-1806: while the suggestions are showing, typing just the number of one ("1", "2", …)
    // and sending it means the same thing as clicking it — send the full question, not the digit.
    const asIndex = messages.length === 0 ? Number(draft.trim()) : NaN;
    const text =
      Number.isInteger(asIndex) && asIndex >= 1 && asIndex <= suggestions.length
        ? suggestions[asIndex - 1]
        : draft;
    setDraft("");
    onOfferDone?.();
    say(text);
  };

  // REQ-2432: what a Polly hint offers, a suggestion the person chooses or leaves.
  const offeredBlock = offered && (
    <Stack gap={6} align="flex-start" mb="xs" data-testid="chat-panel-offered">
      <Text size="xs" c="dimmed">
        {t("chatPanel.tryAsking")}
      </Text>
      <Button
        variant="light"
        size="xs"
        justify="flex-start"
        maw="100%"
        mih={30}
        h="auto"
        py={6}
        styles={{ label: { whiteSpace: "normal", textAlign: "start", lineHeight: 1.4 } }}
        onClick={() => {
          onOfferDone?.();
          say(offered);
        }}
        disabled={busy}
      >
        {offered}
      </Button>
    </Stack>
  );

  // REQ-1815: Stop refocuses + briefly highlights the prompt box so the user can immediately
  // continue typing, instead of just silently killing the request.
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const [flashPrompt, setFlashPrompt] = useState(false);
  const stopsSeen = useRef(stops);
  useEffect(() => {
    if (stops === stopsSeen.current) return;
    stopsSeen.current = stops;
    textareaRef.current?.focus();

    setFlashPrompt(true);
    const timer = window.setTimeout(() => setFlashPrompt(false), 650);
    return () => window.clearTimeout(timer);
  }, [stops]);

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

  // REQ-2434 (amended 2026-12-21): the follow-up row sits on the input while it is empty and no
  // answer is being made. Typing or pasting into the empty input, or its x, hides it until the next
  // answer: the answer it was hidden for is its last message.
  const followUpRowRef = useRef<HTMLDivElement>(null);
  const lastMessage = messages[messages.length - 1];
  const showFollowUps =
    followUps.length > 0 && !busy && draft === "" && followUpsHiddenFor !== lastMessage;
  const chooseFollowUp = (text: string) => {
    caretAfterInsert.current = text.length;
    setDraft(text);
  };

  // REQ-2433, EDIT AND RESEND: the question goes back in the prompt box, which takes focus with the
  // caret at its end.
  const editLastQuestion = () => {
    const text = session.messages[lastAsked].text;
    if (draft === text) {
      const box = textareaRef.current!;
      box.focus();
      box.setSelectionRange(text.length, text.length);
    } else caretAfterInsert.current = text.length;
    editLast();
  };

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
    // REQ-2432: and to a request a Polly hint offers, which sits under the last message.
  }, [messages, offered]);

  // REQ-1805: mic-to-text — appends the transcript to whatever's already typed, so a person can
  // dictate a follow-on clause instead of only replacing the draft.
  const speech = useSpeechToText((transcript) =>
    setDraft((prev) => (prev.trim() ? `${prev.trim()} ${transcript}` : transcript)),
  );

  return (
    <>
      {tools.length > 0 && !stepsInline && (
        <ScrollArea.Autosize
          mah={96}
          mb="xs"
          viewportRef={toolsScrollRef}
          data-testid="chat-panel-tool-log"
        >
          <ChatTools tools={tools} live />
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
                onLeave?.();
                navigate(error.action!.route);
              }}
            >
              {error.action.label}
            </Button>
          )}
        </Alert>
      )}

      <ScrollArea style={{ flex: 1 }} mb="sm" viewportRef={messagesScrollRef}>
        {messages.length === 0 && opening}
        {messages.length === 0 && suggestions.length > 0 && (
          <Stack gap={6} align="flex-start" data-testid="chat-panel-suggestions">
            <Text size="xs" c="dimmed">
              {t("chatPanel.tryAsking")}
            </Text>
            {suggestions.map((q, i) => (
              <Button
                key={q}
                variant="light"
                size="xs"
                justify="flex-start"
                // Its own width, but never wider than the panel: a longer question wraps.
                maw="100%"
                mih={30}
                h="auto"
                py={6}
                styles={{ label: { whiteSpace: "normal", textAlign: "start", lineHeight: 1.4 } }}
                onClick={() => {
                  if (q === offered) onOfferDone?.();
                  say(q);
                }}
                data-offered={q === offered ? "true" : undefined}
                disabled={busy}
              >
                {i + 1}. {q}
              </Button>
            ))}
          </Stack>
        )}
        <ChatMessageList
          messages={messages}
          busy={busy}
          me={me}
          answeredBy={answeredBy}
          under={under}
          actions={answerActions ? { lastAsked, retry, editLast: editLastQuestion } : undefined}
          steps={stepsInline}
        />
        {messages.length > 0 && offeredBlock}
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
                    data-changes="true"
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
                      data-changes="true"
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

      {showFollowUps && (
        <ChatFollowUps
          items={followUps}
          rowRef={followUpRowRef}
          onChoose={chooseFollowUp}
          onDismiss={() => {
            setFollowUpsHiddenFor(lastMessage);
            textareaRef.current?.focus();
          }}
          onBack={() => textareaRef.current?.focus()}
        />
      )}
      <Textarea
        ref={textareaRef}
        className={flashPrompt ? "chat-panel-textarea-flash" : undefined}
        placeholder={placeholder}
        value={draft}
        onChange={(e) => {
          if (draft === "" && showFollowUps) setFollowUpsHiddenFor(lastMessage);
          const value = e.currentTarget.value;
          setDraft(value);
          // REQ-2433: emptied, the box no longer holds the question put back by Edit and resend.
          if (value.trim() === "") endEdit();
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            onSend();
            return;
          }
          // REQ-2434: from the empty input, Left and Right go onto the follow-up chips; Up and
          // Down stay the prompt history's.
          if (
            showFollowUps &&
            (e.key === "ArrowLeft" || e.key === "ArrowRight") &&
            !(e.shiftKey || e.altKey || e.ctrlKey || e.metaKey)
          ) {
            const chips = followUpChips(followUpRowRef.current);
            e.preventDefault();
            chips[e.key === "ArrowRight" ? 0 : chips.length - 1].focus();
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
                  onClick={stop}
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
        data-changes="true"
        data-testid="chat-panel-send"
      >
        {t("chatPanel.send")}
      </Button>
    </>
  );
}
