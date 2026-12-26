// Copyright (c) 2026 Kenneth Stott
// Canary: 5a23bbb7-5db9-4396-9622-9f85d73934df
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2468: an agent's whole chat, drawn. Plain elements and one style sheet (styles.css), whose
// colors, type and spacing are CSS variables an application sets.

import { useEffect, useRef, useState, type FormEvent } from "react";
import { AgentRequests } from "./AgentRequests.js";
import { DEFAULT_LABELS, type AgentChatLabels } from "./labels.js";
import { AgentMessage, Written } from "./Messages.js";
import { useAgentChat, type AgentChatOptions, type AgentChatSession } from "./useAgentChat.js";
import { ATTACHMENT_ACCEPT, MAX_ATTACHMENTS, MAX_ATTACHMENT_BYTES } from "./useConversation.js";

export interface AgentChatProps extends AgentChatOptions {
  /** A class of the application's own, to size it and to set its variables. */
  className?: string;
}

export function AgentChat({ className, ...options }: AgentChatProps) {
  const chat = useAgentChat(options);
  const labels = { ...DEFAULT_LABELS, ...options.labels };
  // Held here, so that what is being typed outlasts a sign-in.
  const [draft, setDraft] = useState("");
  return (
    <section
      className={["provisa-chat", className].filter(Boolean).join(" ")}
      aria-label={options.agent}
    >
      {chat.access === "opening" && <p role="status">{labels.opening}</p>}
      {chat.access === "refused" && <p role="alert">{chat.refusal}</p>}
      {chat.access === "sign_in" && (
        <div role="alert">
          <p>{labels.signIn}</p>
          <button type="button" onClick={chat.reopen}>
            {labels.signInAgain}
          </button>
        </div>
      )}
      {chat.access === "open" && <Open {...{ chat, labels, draft, setDraft }} />}
    </section>
  );
}

function Open({ chat, labels, draft, setDraft }: ComposerProps) {
  const { agent, messages, busy, error, tools } = chat;
  const list = useRef<HTMLDivElement>(null);
  // The newest words are kept in view as they come.
  useEffect(() => {
    const el = list.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [messages]);
  const running = tools.filter((t) => t.running);
  // A step that only ran tools has nothing to show, but for the one that is being answered.
  const shown = messages.filter(
    (m, i) =>
      m.text !== "" ||
      m.artifacts?.length ||
      m.plan !== undefined ||
      m.version !== undefined ||
      (busy && i === messages.length - 1),
  );
  return (
    <>
      <div className="provisa-chat-messages" ref={list} role="log">
        {messages.length === 0 && agent?.openingMessage && (
          <div className="provisa-chat-opening">
            <Written text={agent.openingMessage} />
          </div>
        )}
        {messages.length === 0 && agent !== null && agent.suggestedQuestions.length > 0 && (
          <div className="provisa-chat-suggestions">
            <p>{labels.tryAsking}</p>
            {agent.suggestedQuestions.map((question) => (
              <button key={question} type="button" onClick={() => chat.say(question)}>
                {question}
              </button>
            ))}
          </div>
        )}
        {shown.map((message, i) => (
          <AgentMessage
            key={i}
            message={message}
            author={message.role === "user" ? labels.you : (agent?.name ?? "")}
            live={busy && i === shown.length - 1}
            labels={labels}
            onSave={chat.saveFile}
          />
        ))}
        {running.length > 0 && (
          <p className="provisa-chat-tools">{running.map((t) => t.name).join(", ")}</p>
        )}
        {error !== null && (
          <p className="provisa-chat-error" role="alert">
            {error.message}
          </p>
        )}
      </div>
      <AgentRequests chat={chat} labels={labels} />
      {chat.queue.length > 0 && (
        <ul className="provisa-chat-queue">
          {chat.queue.map((item) => (
            <li key={item.id}>
              <span>
                {labels.queued}: {item.text}
              </span>
              {!busy && (
                <button type="button" onClick={() => chat.sendQueued(item.id)}>
                  {labels.sendNow}
                </button>
              )}
              <button type="button" onClick={() => chat.unqueue(item.id)}>
                {labels.remove}
              </button>
            </li>
          ))}
        </ul>
      )}
      <Composer {...{ chat, labels, draft, setDraft }} />
    </>
  );
}

interface ComposerProps {
  chat: AgentChatSession;
  labels: AgentChatLabels;
  draft: string;
  setDraft: (draft: string) => void;
}

function Composer({ chat, labels, draft, setDraft }: ComposerProps) {
  const [refused, setRefused] = useState<string | null>(null);
  const { busy, attachments } = chat;
  const send = (e?: FormEvent) => {
    e?.preventDefault();
    if (!draft.trim()) return;
    chat.say(draft);
    setDraft("");
  };
  // The server states and enforces the same limits; the person hears of them here at once.
  const attach = (file: File) => {
    if (attachments.length >= MAX_ATTACHMENTS) return setRefused(labels.attachTooMany);
    if (file.size > MAX_ATTACHMENT_BYTES) return setRefused(labels.attachTooLarge);
    setRefused(null);
    void chat.attach(file);
  };
  return (
    <form className="provisa-chat-composer" onSubmit={send}>
      <textarea
        aria-label={labels.placeholder}
        placeholder={labels.placeholder}
        rows={2}
        value={draft}
        onChange={(e) => setDraft(e.currentTarget.value)}
        onKeyDown={(e) => {
          // Enter that ends a word an input method is composing is not a send.
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            send();
          }
        }}
      />
      {refused !== null && <p role="alert">{refused}</p>}
      {attachments.length > 0 && (
        <ul className="provisa-chat-attachments">
          {attachments.map((a) => (
            <li key={a.id}>
              {a.name}
              <button
                type="button"
                aria-label={`${labels.detach}: ${a.name}`}
                disabled={busy}
                onClick={() => chat.detach(a.id)}
              >
                ×
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="provisa-chat-actions">
        <button type="submit" className="provisa-chat-primary" disabled={!draft.trim()}>
          {labels.send}
        </button>
        {busy && (
          <button type="button" onClick={chat.stop}>
            {labels.stop}
          </button>
        )}
        <label className="provisa-chat-attach">
          {labels.attach}
          <input
            type="file"
            accept={ATTACHMENT_ACCEPT}
            disabled={busy}
            onChange={(e) => {
              const [file] = e.currentTarget.files ?? [];
              e.currentTarget.value = "";
              if (file) attach(file);
            }}
          />
        </label>
        <button
          type="button"
          disabled={chat.messages.length === 0 || busy}
          onClick={chat.startOver}
        >
          {labels.startOver}
        </button>
      </div>
    </form>
  );
}
