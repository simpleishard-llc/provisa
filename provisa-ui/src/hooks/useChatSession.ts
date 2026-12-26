// Copyright (c) 2026 Kenneth Stott
// Canary: 1c80f3fd-e2bd-4ae1-a61b-de865dfec357
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// One chat with its person's side of it (REQ-1795): the conversation (useMcpChat), what it asks them
// (a confirmation, a choice, a file), the prompts waiting and the one being typed. Polly's panel and
// the page of every agent (REQ-2465) hold one each; ChatConversation and ChatRequests draw it.

import { useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { gql } from "@apollo/client";
import { useApolloClient } from "@apollo/client/react";
import { forgetTables } from "../apolloClient";
import { useAuth } from "../context/AuthContext";
import type {
  ChoiceAnswer,
  ClientToolResult,
  ConfirmRequest,
  CredentialsAnswer,
  CredentialsForm,
  PresentChoiceRequest,
} from "../mcp/clientTools";
import { adminRequestSent, serverToolRan } from "../mcp/pollyWrites";
import { refreshMvCommand } from "../mcp/refreshMvCommand";
import { useMcpChat, type ChatAgent } from "./useMcpChat";
import { usePromptHistory } from "./usePromptHistory";

/** Every chat a page draws with ChatConversation. */
export type ChatSession = ReturnType<typeof useChatSession>;

/** `agent`: the agent the chat is with; none, it is Polly's. */
export function useChatSession(agent?: ChatAgent) {
  const { t } = useTranslation();
  const { role, selectedRoles } = useAuth();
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
  const [draft, setDraft] = useState("");
  // REQ-1795: the prompts sent, stepped through with Up and Down.
  const promptHistory = usePromptHistory(draft, setDraft);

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
  // Each question has an id of its own, so that its widget starts afresh (ChatChoice).
  const pendingChoiceResolveRef = useRef<((answer: ChoiceAnswer) => void) | null>(null);
  const [choiceState, setChoiceState] = useState<(PresentChoiceRequest & { id: number }) | null>(
    null,
  );
  const choiceSeq = useRef(0);
  const presentChoice = (req: PresentChoiceRequest): Promise<ChoiceAnswer> =>
    new Promise((resolve) => {
      pendingChoiceResolveRef.current = resolve;
      choiceSeq.current += 1;
      setChoiceState({ ...req, id: choiceSeq.current });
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
  const readAgain = () => {
    // REQ-2252: the change may be to a table, so its query links are read again too.
    forgetTables(apolloClient);
    void apolloClient.refetchQueries({ include: "active" });
  };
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
      readAgain();
    }
  };
  // REQ-2114: the file a route that uploads one is sent, chosen by the user in the chat.
  const pendingFileResolveRef = useRef<((file: File | null) => void) | null>(null);
  const [filePrompt, setFilePrompt] = useState<string | null>(null);
  const chooseFile = (prompt: string): Promise<File | null> =>
    new Promise((resolve) => {
      pendingFileResolveRef.current = resolve;
      setFilePrompt(prompt);
    });
  const resolveFile = (file: File | null) => {
    setFilePrompt(null);
    pendingFileResolveRef.current?.(file);
    pendingFileResolveRef.current = null;
  };

  // REQ-2457: the form for a source's credentials. Its values stay in it: this holds what the
  // server drew up and what comes back, the references. The conversation records the names alone.
  const pendingCredentialsRef = useRef<((answer: CredentialsAnswer) => void) | null>(null);
  // Each call's form is a form of its own: `call` keys it, so nothing of the one before is in it.
  const credentialsCall = useRef(0);
  const [credentials, setCredentials] = useState<{ call: number; form: CredentialsForm } | null>(
    null,
  );
  const requestCredentials = (form: CredentialsForm): Promise<CredentialsAnswer> =>
    new Promise((resolve) => {
      pendingCredentialsRef.current = resolve;
      credentialsCall.current += 1;
      setCredentials({ call: credentialsCall.current, form });
    });
  const resolveCredentials = (answer: CredentialsAnswer) => {
    setCredentials(null);
    const names = Object.values(answer.references).join(", ");
    const entered = names
      ? t("chatCredentials.savedNote", { names })
      : t("chatCredentials.signedIn");
    pushMessage({ role: "user", text: answer.cancelled ? t("chatPanel.cancelled") : entered });
    pendingCredentialsRef.current?.(answer);
    pendingCredentialsRef.current = null;
  };

  const onServerToolResult = (name: string) => serverToolRan(name);
  // A change sent through admin_request refreshes what it changed, as runAdminMutation's does.
  const changed = (path: string) => adminRequestSent(path, readAgain);

  const chat = useMcpChat(
    roleId,
    {
      navigate,
      confirm,
      runMutation,
      presentChoice,
      runAdminMutation,
      chooseFile,
      changed,
      requestCredentials,
    },
    // The route with its query: a page's open object is in it (the Ontology page's ?term=<id>).
    `${location.pathname}${location.search}`,
    onServerToolResult,
    agent,
  );
  const { busy, send, cancel, pushMessage } = chat;

  // REQ-1815: stopping is told once the turn has ended, so that the prompt box can take focus for
  // the next thing to say.
  const stoppedRef = useRef(false);
  const [stops, setStops] = useState(0);
  const stop = () => {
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

      setStops((n) => n + 1);
      return;
    }
    // Her answer ended: the first queued prompt not being edited goes next.
    const { queue: waiting, editing: inEdit, send: sendNow } = drainRef.current;
    const next = waiting.find((item) => item.id !== inEdit?.id);
    if (next === undefined) return;
    setQueue((q) => q.filter((item) => item.id !== next.id));
    void sendNow(next.text);
  }, [busy]);

  /** Say `raw` in the chat, or queue it: REQ-1795 (amended 2026-12-17, STOP AND QUEUED PROMPTS),
   *  while an answer is made a prompt waits and is sent when that answer ends. */
  const say = (raw: string) => {
    const text = raw.trim();
    if (!text) return;
    promptHistory.record(text);
    if (busy) enqueue(text);
    else void send(text);
  };

  return {
    ...chat,
    draft,
    setDraft,
    promptHistory,
    say,
    stop,
    /** How many turns the person has stopped, each counted when it ended. */
    stops,
    queue,
    editing,
    setEditing,
    saveEdit,
    sendQueued,
    unqueue,
    confirmState,
    resolveConfirm,
    choiceState,
    resolveChoice,
    filePrompt,
    resolveFile,
    credentials,
    resolveCredentials,
  };
}
