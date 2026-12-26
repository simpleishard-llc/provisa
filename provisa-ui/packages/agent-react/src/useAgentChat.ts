// Copyright (c) 2026 Kenneth Stott
// Canary: a562ba93-f242-42bf-b300-d7e1125b9695
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2468: an agent's conversation in an application, which draws it as it likes. AgentChat, the
// whole chat drawn, is built on this hook.

import { useEffect, useRef, useState } from "react";
import { runAgentTool } from "./clientTools.js";
import type { ResultsVersion } from "./format.js";
import { DEFAULT_LABELS, type AgentChatLabels } from "./labels.js";
import {
  asking,
  pathOn,
  PersonChanged,
  refusalOf,
  SignInNeeded,
  type ProvisaAddress,
} from "./transport.js";
import { useConversation, type ChatMsg } from "./useConversation.js";
import { useQueue } from "./useQueue.js";

export interface AgentChatOptions extends ProvisaAddress {
  /** The agent's name. */
  agent: string;
  /** What the application has on screen, such as the open record: any JSON value, sent with each
   *  message as it is then. It is data to the model and grants nothing. */
  context?: unknown;
  labels?: Partial<AgentChatLabels>;
}

/** An agent as the person is offered it. */
export interface OfferedAgent {
  name: string;
  purpose: string | null;
  openingMessage: string | null;
  suggestedQuestions: string[];
}

/** `opening` until Provisa has answered; `open` to chat; `refused` where the person or the site may
 *  not use the agent; `sign_in` while the application is asked for a token Provisa takes, and after
 *  it had none. */
export type AgentAccess = "opening" | "open" | "sign_in" | "refused";

const NO_MESSAGES: ChatMsg[] = [];

export function useAgentChat(options: AgentChatOptions) {
  const { url, agent, organization, environment } = options;
  const labels = { ...DEFAULT_LABELS, ...options.labels };
  const [signedIn, setSignedIn] = useState(true);
  const [opens, setOpens] = useState(0);
  // What Provisa answered of the agent, and what it was asked: an answer to anything else is stale.
  const place = JSON.stringify([url, agent, organization, environment]);
  const asked = `${opens} ${place}`;
  const [answered, setAnswered] = useState<{
    asked: string;
    offer: OfferedAgent | null;
    refusal: string | null;
  } | null>(null);
  const { offer, refusal } = answered?.asked === asked ? answered : { offer: null, refusal: null };
  const access: AgentAccess = !signedIn
    ? "sign_in"
    : offer !== null
      ? "open"
      : refusal !== null
        ? "refused"
        : "opening";

  // What the application passes is read as each request is sent, never as the turn began.
  const given = useRef(options);
  useEffect(() => {
    given.current = options;
  });
  const [provisa] = useState(() => asking(setSignedIn));
  const showing = useRef<ResultsVersion | null>(null);

  const reopen = () => setOpens((n) => n + 1);

  /** A request as the person. One that finds someone else signed in begins the conversation again,
   *  and asks for the agent as that person. */
  const request = async (path: string, init: RequestInit): Promise<Response> => {
    try {
      return await provisa.request(() => given.current, path, init);
    } catch (e) {
      if (e instanceof PersonChanged) {
        startOver();
        setSignedIn(true);
        reopen();
        throw new PersonChanged(labels.personChanged);
      }
      if (e instanceof SignInNeeded) throw new SignInNeeded(labels.signIn);
      throw e;
    }
  };
  /** A request of a turn. One that finds nobody signed in ends the turn as Stop does, so that what
   *  waits to be said is kept for when they are. */
  const requestInTurn = async (path: string, init: RequestInit): Promise<Response> => {
    try {
      return await request(path, init);
    } catch (e) {
      if (e instanceof SignInNeeded) turns.stop();
      throw e;
    }
  };

  const chat = useConversation({
    request: requestInTurn,
    acting: () => ({
      role: "",
      organization: given.current.organization ?? null,
      environment: given.current.environment ?? "prod",
    }),
    about: () => ({
      agent: given.current.agent,
      showing: showing.current?.now,
      context: given.current.context,
    }),
    runClientTool: (name, input, asks) =>
      runAgentTool(name, input, { request, ...asks, titles: labels }),
    words: labels,
    onResults: (version) => {
      showing.current = version;
    },
  });
  const turns = useQueue(chat);

  const startOver = () => {
    turns.dropQueue();
    chat.cancel();
    chat.clear();
    showing.current = null;
  };

  const openRef = useRef({ request, startOver });
  useEffect(() => {
    openRef.current = { request, startOver };
  });
  const openedAs = useRef<string | null>(null);
  useEffect(() => {
    let live = true;
    // Another agent, or the same one elsewhere, is another conversation.
    if (openedAs.current !== null && openedAs.current !== place) openRef.current.startOver();
    openedAs.current = place;
    const open = async () => {
      const answer = await openRef.current.request(
        `/admin/agents/${encodeURIComponent(agent)}`,
        {},
      );
      if (!answer.ok) throw new Error(await refusalOf(answer));
      return (await answer.json()) as OfferedAgent;
    };
    open().then(
      (offered) => {
        if (live) setAnswered({ asked, offer: offered, refusal: null });
      },
      (e: unknown) => {
        if (!live || e instanceof SignInNeeded || e instanceof PersonChanged) return;
        const refused = e instanceof Error ? e.message : String(e);
        setAnswered({ asked, offer: null, refusal: refused });
      },
    );
    return () => {
      live = false;
    };
  }, [agent, place, asked]);

  // Until Provisa has said who is there, nothing anyone was answered is handed on.
  const shown = access === "open";
  return {
    access,
    /** Why the person may not use it, where `access` is `refused`. */
    refusal,
    /** Ask for the agent again: after the person signed in, or was granted it. */
    reopen,
    agent: shown ? offer : null,
    messages: shown ? chat.messages : NO_MESSAGES,
    /** The tools the present answer has run. */
    tools: shown ? chat.tools : [],
    busy: chat.busy,
    error: chat.error,
    say: turns.say,
    stop: turns.stop,
    /** What waits to be said until the present answer ends. */
    queue: shown ? turns.queue : [],
    unqueue: turns.unqueue,
    sendQueued: turns.sendQueued,
    startOver,
    /** A change to confirm: nothing is sent until `confirm(true)`. */
    confirmation: shown ? chat.confirmState : null,
    confirm: chat.resolveConfirm,
    /** A question put to the person; `choose(null)` closes it unanswered. */
    choice: shown ? chat.choiceState : null,
    choose: chat.resolveChoice,
    /** Save a file the chat handed over, asked for as the person where Provisa itself serves it. */
    saveFile: async (link: string) => {
      const path = pathOn(url, link);
      if (path === null) {
        window.open(link, "_blank", "noopener");
        return;
      }
      const answer = await request(path, {});
      if (!answer.ok) throw new Error(await refusalOf(answer));
      const held = URL.createObjectURL(await answer.blob());
      const a = document.createElement("a");
      a.href = held;
      a.download = decodeURIComponent(path.split(/[?#]/)[0].split("/").pop() ?? "");
      a.click();
      URL.revokeObjectURL(held);
    },
    attachments: shown ? chat.attachments : [],
    attach: chat.attach,
    detach: chat.detach,
  };
}

export type AgentChatSession = ReturnType<typeof useAgentChat>;
