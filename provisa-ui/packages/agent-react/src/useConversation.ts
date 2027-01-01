// Copyright (c) 2026 Kenneth Stott
// Canary: e8a3f1d6-7c25-4b90-9e4a-26d0b5c7f318
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A conversation with Provisa's chat (REQ-1795): the one implementation, which Polly, the page of
// every agent (REQ-2465) and an agent embedded in an application (REQ-2468) all hold.

import { useRef, useState } from "react";
import type { ClientToolResult } from "./clientTools.js";
import {
  CHAT_FORMAT,
  CHAT_PATH,
  type ArtifactEvent,
  type AwaitingEvent,
  type ChatArtifact,
  type ChatEvent,
  type ChatPlanStep,
  type ChatRequest,
  type MadeDetail,
  type RawTurn,
  type ResultsVersion,
  type ToolRows,
} from "./format.js";
import { usePersonRequests, type AnswerWords, type PersonAsks } from "./usePersonRequests.js";

/** REQ-2114: the largest file a person may attach, and the most a conversation may hold. The server
 *  states and enforces the same limits (provisa/api/mcp/polly_files.py) and refuses past them; the
 *  panel checks them first only so the person hears at once. */
export const MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024;
export const MAX_ATTACHMENTS = 5;
/** The files Polly reads: a CSV, an API spec, a code archive or a document. */
export const ATTACHMENT_ACCEPT =
  ".csv,.tsv,.json,.yaml,.yml,.graphql,.graphqls,.proto,.zip,.tar,.tgz,.tar.gz," +
  ".pdf,.docx,.xlsx,.md,.markdown,.txt,.html,.htm";

/** A file attached in the chat: held in this browser session and sent with every turn, as the
 *  conversation's history is; the server keeps it only for the request. */
export interface ChatAttachment {
  id: string;
  name: string;
  size: number;
  /** The file's bytes, base64. */
  data: string;
}

/** A file's bytes as base64, read in the browser. */
export async function fileToBase64(file: Blob): Promise<string> {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

/** The artifact an `artifact` stream event carries: the event minus its `type` tag. Shared by every
 *  chat that reads the server's stream, so a new artifact is handled in one place. */
export function artifactFromEvent(ev: ArtifactEvent): ChatArtifact {
  const { type: _type, ...artifact } = ev;
  return artifact as ChatArtifact;
}

/** `steps`, restated after the turn went through the browser, with what the server measured of each
 *  ended one before it did: it keeps no plan between requests. */
function withMeasures(steps: ChatPlanStep[], before: ChatPlanStep[]): ChatPlanStep[] {
  return steps.map((step) => {
    const was = before.find((s) => s.text === step.text);
    if (step.status !== "done" && step.status !== "failed") return step;
    return { seconds: was?.seconds, rows: was?.rows, ...step };
  });
}

/** The plan Polly states and updates herself (the server's `plan` event). `live` while the turn
 *  that states it still runs. */
export interface ChatPlan {
  steps: ChatPlanStep[];
  live: boolean;
}

/** What a turn was sent as: what its tools read is that role's, organization's and environment's. */
export interface ActingAs {
  role: string;
  organization: string | null;
  environment: string;
}

const ACTING_PARTS = ["role", "organization", "environment"] as const;

/** What changed between two turns, in a sentence's words; "" when they act as the same. */
function actingChange(from: ActingAs, to: ActingAs): string {
  const named = (value: string | null) => (value === null ? "none" : `"${value}"`);
  return ACTING_PARTS.filter((part) => from[part] !== to[part])
    .map((part) => `the ${part} changed from ${named(from[part])} to ${named(to[part])}`)
    .join(" and ");
}

export interface ChatMsg {
  role: "user" | "assistant";
  text: string;
  artifacts?: ChatArtifact[];
  plan?: ChatPlan;
  /** The tool rounds this reply ran, each call with its result, as the turn was resumed with them.
   *  Never shown; the next question resends them. */
  rounds?: RawTurn[];
  /** What this turn was sent as; none on a message no request sent (pushMessage). */
  acting?: ActingAs;
  /** The results this reply made (REQ-2465), the last where it made them twice. */
  version?: ResultsVersion;
  /** REQ-2436: on a question asked from an inline Polly box, that box's ask, so the box shows the
   *  answer to its own question in the shared conversation. */
  ask?: number;
  /** The tools this reply called, in order: the steps a chat shows with it. */
  tools?: ToolEvent[];
  /** A question the person asked (REQ-2433), not their answer to a confirmation or a choice. */
  asked?: true;
}

/** The index of the person's last question in `messages` (REQ-2433), or -1 when there is none. */
export function lastAskedIndex(messages: ChatMsg[]): number {
  return messages.findLastIndex((m) => m.role === "user" && m.asked === true);
}

/** `version` with what the steps its results came from say beside their rows. */
function withDetail(
  version: ResultsVersion,
  details: ReadonlyMap<string, MadeDetail>,
): ResultsVersion {
  const results = Object.fromEntries(
    Object.entries(version.results).map(([name, result]) => {
      const detail = result.made_by && details.get(result.made_by.call);
      return [
        name,
        detail ? { ...result, made_by: { ...result.made_by!, detail } } : result,
      ] as const;
    }),
  );
  return { ...version, results };
}

/** The conversation as a request acting as `now` sends it. A reply is its tool rounds, then its
 *  text; one that has neither (stopped or failed before it said or did anything) is no turn, since
 *  the model's API refuses empty content.
 *
 *  Tool rounds hold what one role was served in one organization and environment, so only those
 *  that acted as `now` does are sent. Where that changed, one line tells the model so, ahead of the
 *  question that was asked next. */
function historyTurns(messages: ChatMsg[], now: ActingAs): RawTurn[] {
  const turns: RawTurn[] = [];
  let last: ActingAs | undefined;
  /** The line for a change of acting since the last turn sent, or "" when there is none. */
  const changeTo = (acting: ActingAs): string => {
    const change = last ? actingChange(last, acting) : "";
    last = acting;
    return change
      ? `(From here on ${change}. Tool results read as any other role, organization or ` +
          "environment than the current one are left out: call the tools again for what you need.)"
      : "";
  };
  for (const m of messages) {
    const line = m.acting ? changeTo(m.acting) : "";
    if (line && m.role === "user") {
      turns.push({ role: "user", content: `${line}\n\n${m.text}` });
      continue;
    }
    if (line) turns.push({ role: "user", content: line });
    if (m.rounds && m.acting && !actingChange(m.acting, now)) turns.push(...m.rounds);
    if (m.text.trim()) turns.push({ role: m.role, content: m.text });
  }
  const line = changeTo(now);
  if (line) turns.push({ role: "user", content: line });
  return turns;
}

/** One assistant reply as it streams in: its text, its plan, its tool rounds, and anything it hands
 *  over. */
interface AssistantTurn {
  text: (chunk: string) => void;
  artifact: (artifact: ChatArtifact) => void;
  plan: (plan: ChatPlan) => void;
  rounds: (rounds: RawTurn[]) => void;
  version: (version: ResultsVersion) => void;
  tool: (tool: ToolEvent) => void;
}

export interface ToolEvent {
  /** The call's own id, which its end names (REQ-2470): two calls of one tool may run at once. */
  id: string;
  name: string;
  input?: unknown;
  running?: boolean;
  error?: boolean;
  /** Run by the browser, not the server (the server's `client` mark on its start). */
  client?: boolean;
  /** What a row answer gave, once it ended. */
  rows?: ToolRows;
  /** Why the server refused the change it proposed (REQ-2114). */
  refused?: string;
}

/** `tools` with the running call `id` ended, with the rows it answered when it answered rows. */
export function withToolEnded(
  tools: ToolEvent[],
  id: string,
  isError: boolean,
  rows?: ToolRows,
  refused?: string,
): ToolEvent[] {
  return tools.map((tool) =>
    tool.id === id && tool.running
      ? {
          ...tool,
          running: false,
          error: isError,
          ...(rows && { rows }),
          ...(refused && { refused }),
        }
      : tool,
  );
}

/** The row summary a `tool_result` stream event carries; undefined for a call that answered no
 *  rows (the server adds it to row answers alone). */
function rowsOfEnd(ev: Partial<ToolRows>): ToolRows | undefined {
  if (ev.truncated === undefined) return undefined;
  return {
    row_count: ev.row_count!,
    total_rows: ev.total_rows!,
    truncated: ev.truncated,
    sampled: ev.sampled!,
  };
}

/** REQ-2436: the client tools a turn may not run, with why: an ask from an editor or an error
 *  changes nothing on the screen until the reader chooses, so a tool that would is refused for it. */
export type ClientToolRefusal = (name: string, ask: number | undefined) => string | null;

export interface ChatError {
  message: string;
  action?: { label: string; route: string };
}

/** What a conversation needs of the page it is in: Provisa's own (hooks/useMcpChat.ts), or an
 *  application's (useAgentChat). */
export interface ConversationHost {
  /** Send a request to Provisa as the person the page is for. */
  request: (path: string, init: RequestInit) => Promise<Response>;
  /** What the next request acts as. */
  acting: () => ActingAs;
  /** What each request says beside the conversation, read as it is sent. */
  about: () => Partial<ChatRequest>;
  /** Do what the model asks of the browser: put a question to the person, or a change to confirm.
   *  `ask`: the inline box the turn's question was asked from (REQ-2436), if any. */
  runClientTool: (
    name: string,
    input: Record<string, unknown>,
    asks: PersonAsks,
    ask: number | undefined,
  ) => Promise<ClientToolResult>;
  /** The words the person's answers are recorded in. */
  words: AnswerWords;
  // REQ-1820: server tools (admin_query, discover_relationships, ...) run entirely on the
  // backend — this is the ONLY signal the page gets that one succeeded. Provisa's own refetches
  // whatever page is showing the thing that just changed, which nothing did before.
  onToolResult?: (name: string, isError: boolean) => void;
  /** The person asked something: a new turn begins. */
  onAsked?: () => void;
  /** An agent's results were made again (REQ-2465). */
  onResults?: (version: ResultsVersion) => void;
}

/**
 * Drives the chat's SSE endpoint, including REQ-1795's client-tool pause/resume: when the
 * server yields `awaiting_client_tools`, this hook has the page run the pending tool(s)
 * (`host.runClientTool`), appends the results, and re-POSTs to resume — all inside one `send()`
 * call, so callers just see the exchange complete once the model is done, whether or not it paused
 * along the way.
 */
export function useConversation(host: ConversationHost, begun: ChatMsg[] = []) {
  const [messages, setMessages] = useState<ChatMsg[]>(begun);
  const [tools, setTools] = useState<ToolEvent[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ChatError | null>(null);
  // REQ-2114: the files attached in this conversation, sent with every turn.
  const [attachments, setAttachments] = useState<ChatAttachment[]>([]);
  const attachSeq = useRef(0);
  // What each answering step said beside its rows, by its call, until a result is taken from it.
  const detailsRef = useRef(new Map<string, MadeDetail>());
  // REQ-1815: the in-flight fetch a "Stop" click aborts.
  const abortRef = useRef<AbortController | null>(null);

  const pushMessage = (msg: ChatMsg) => setMessages((prev) => [...prev, msg]);
  const { confirm, presentChoice, ...asked } = usePersonRequests(pushMessage, host.words);

  const markToolResolved = (id: string, isError: boolean, rows?: ToolRows, refused?: string) => {
    setTools((prev) => withToolEnded(prev, id, isError, rows, refused));
    setMessages((prev) => {
      const of = prev.find((m) => m.tools?.some((tool) => tool.id === id));
      // In place, as a reply streams in (beginAssistantTurn): its message is found by reference.
      if (of) of.tools = withToolEnded(of.tools!, id, isError, rows, refused);
      return [...prev];
    });
  };

  /** POST one turn of `convo` and consume its SSE stream. Returns the pending
   *  `awaiting_client_tools` event if the server paused, or null if the turn truly finished. */
  const streamOnce = async (
    convo: RawTurn[],
    turn: AssistantTurn,
    showPlan: (steps: ChatPlanStep[]) => void,
    signal: AbortSignal,
  ): Promise<AwaitingEvent | null> => {
    const resp = await host.request(CHAT_PATH, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        format: CHAT_FORMAT,
        messages: convo,
        ...host.about(),
        attachments: attachments.map(({ id, name, data }) => ({ id, name, data })),
      } satisfies ChatRequest),
      signal,
    });
    if (!resp.ok) {
      // A refusal the server states (an attachment over the size limit, say) is shown as it says it.
      const refusal =
        resp.headers.get("content-type")?.includes("application/json") === true
          ? ((await resp.json()) as { detail?: unknown }).detail
          : undefined;
      throw new Error(typeof refusal === "string" ? refusal : `chat failed: ${resp.status}`);
    }
    if (!resp.body) throw new Error(`chat failed: ${resp.status}`);

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let awaiting: AwaitingEvent | null = null;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split("\n\n");
      buffer = blocks.pop() ?? "";
      for (const block of blocks) {
        const line = block.trim();
        if (!line.startsWith("data:")) continue;
        let ev: ChatEvent;
        try {
          ev = JSON.parse(line.slice(5).trim());
        } catch (parseErr) {
          // A malformed line should never take down the whole turn's remaining events.
          console.error("Malformed SSE event, skipped:", parseErr, line);
          continue;
        }
        if (ev.type === "text") turn.text(ev.text);
        else if (ev.type === "artifact") {
          turn.artifact(artifactFromEvent(ev));
        } else if (ev.type === "results") {
          const version = withDetail(ev.version, detailsRef.current);
          turn.version(version);
          host.onResults?.(version);
        } else if (ev.type === "made") {
          const { type: _type, call, ...detail } = ev;
          detailsRef.current.set(call, detail);
        } else if (ev.type === "plan") showPlan(ev.steps);
        else if (ev.type === "tool_use") {
          const tool: ToolEvent = {
            id: ev.id,
            name: ev.name,
            input: ev.input,
            running: true,
            client: ev.client === true,
          };
          setTools((p) => [...p, tool]);
          turn.tool(tool);
        } else if (ev.type === "tool_result") {
          markToolResolved(ev.id, ev.is_error, rowsOfEnd(ev));
          host.onToolResult?.(ev.name, ev.is_error);
        } else if (ev.type === "awaiting_client_tools") awaiting = ev;
        else if (ev.type === "error") setError({ message: ev.error, action: ev.action });
        else if (ev.type === "done" && ev.prior_messages) turn.rounds(ev.prior_messages);
      }
    }
    return awaiting;
  };

  // REQ-1823: each round of the tool-call loop is its OWN assistant turn — whatever Polly says
  // after a tool round trip is a new response, not a continuation of what she said before it — so
  // every round gets a fresh message bubble instead of one bubble growing across the whole
  // multi-step exchange. Tracked by a stable object REFERENCE, not an index: a present_choice
  // question/answer recorded mid-turn (REQ-1818/1813) inserts its own messages via pushMessage
  // while a round is still streaming, which would silently invalidate any precomputed index: the
  // placeholder's actual position is found fresh on every update via indexOf, immune to whatever
  // else got inserted around it. If the placeholder is gone (e.g. the conversation was cleared
  // mid-turn), the update is simply dropped rather than resurrecting a stale message.
  const beginAssistantTurn = (acting: ActingAs): AssistantTurn => {
    const placeholder: ChatMsg = { role: "assistant", text: "", acting };
    setMessages((prev) => [...prev, placeholder]);
    let assistantText = "";
    // REQ-1842: mutate `placeholder` in place — the previous version wrote `next[idx] = {
    // role: "assistant", text: current }`, a NEW object, replacing the very reference this
    // closure was tracking. Every chunk after the first then searched for an object no
    // longer in the array (indexOf always -1) and silently dropped, so the message froze on
    // the FIRST chunk forever while the server kept streaming the whole real reply
    // underneath — confirmed live via console logging of every onText call. A new outer
    // array (still built below) is what tells React to re-render either way.
    const update = (change: (msg: ChatMsg) => void) =>
      setMessages((prev) => {
        if (prev.indexOf(placeholder) === -1) return prev;
        change(placeholder);
        return [...prev];
      });
    return {
      text: (chunk: string) => {
        assistantText += chunk;
        const current = assistantText;
        update((msg) => {
          msg.text = current;
        });
      },
      artifact: (artifact: ChatArtifact) =>
        update((msg) => {
          // An updater may run twice (React StrictMode): the artifact is added once.
          if (!msg.artifacts?.includes(artifact))
            msg.artifacts = [...(msg.artifacts ?? []), artifact];
        }),
      plan: (plan: ChatPlan) =>
        update((msg) => {
          msg.plan = plan;
        }),
      rounds: (rounds: RawTurn[]) =>
        update((msg) => {
          msg.rounds = rounds;
        }),
      version: (version: ResultsVersion) =>
        update((msg) => {
          msg.version = version;
        }),
      tool: (tool: ToolEvent) =>
        update((msg) => {
          // As an artifact is, added once.
          if (!msg.tools?.some((held) => held.id === tool.id))
            msg.tools = [...(msg.tools ?? []), tool];
        }),
    };
  };

  /** Ask `raw`. REQ-2433: given `replacing`, a question in the conversation, that question and
   *  everything after it are dropped first, so this one takes its exchange's place.
   *  `ask`: the inline box the question was asked from (REQ-2436), if any. */
  const send = async (
    raw: string,
    { replacing, ask }: { replacing?: ChatMsg; ask?: number } = {},
  ) => {
    const text = raw.trim();
    if (!text || busy) return;
    host.onAsked?.();
    setError(null);
    setTools([]);
    const question: ChatMsg = { role: "user", text, acting: host.acting(), asked: true, ask };
    let before = messages;
    if (replacing === undefined) setMessages((prev) => [...prev, question]);
    else {
      // The session offers a replacement only for a question still in the conversation.
      const cut = messages.indexOf(replacing);
      if (cut === -1) throw new Error("the question replaced is not in the conversation");
      before = messages.slice(0, cut);
      setMessages([...before, question]);
    }
    setBusy(true);
    const controller = new AbortController();
    abortRef.current = controller;

    // The conversation so far, this turn's finished rounds added as they pause.
    const exchange: ChatMsg[] = [...before, question];

    // REQ-2455: one plan an answer. It stays on the message that first showed it, through every
    // round the turn takes (each has a message of its own, above).
    let endPlan = () => {};
    let planHolder: AssistantTurn | null = null;
    let planSteps: ChatPlanStep[] = [];

    try {
      for (;;) {
        // Read for each request: the person may switch while a client tool waits for them.
        const acting = host.acting();
        const turn = beginAssistantTurn(acting);
        const showPlan = (stated: ChatPlanStep[]) => {
          const steps = withMeasures(stated, planSteps);
          planSteps = steps;
          const holder = (planHolder ??= turn);
          holder.plan({ steps, live: true });
          endPlan = () => holder.plan({ steps, live: false });
        };
        const awaiting = await streamOnce(
          historyTurns(exchange, acting),
          turn,
          showPlan,
          controller.signal,
        );
        if (!awaiting) break; // the model finished for real — no pending client tools

        const clientResults = [];
        for (const p of awaiting.pending) {
          let result: ClientToolResult;
          try {
            result = await host.runClientTool(
              p.name,
              p.input ?? {},
              { confirm, presentChoice },
              ask,
            );
          } catch (e) {
            result = { success: false, message: e instanceof Error ? e.message : String(e) };
          }
          // The server's account of what this call's result can confirm (e.g. what a Graph page
          // navigate handed the page), since the browser reports only that it navigated.
          if (result.success && p.confirmation) {
            result = { ...result, message: `${result.message}. ${p.confirmation}` };
          }
          // REQ-2466: a confirmed command's result in its template is shown, not sent back.
          const { artifact, refused, ...answer } = result;
          if (artifact !== undefined) turn.artifact(artifact);
          markToolResolved(p.id, !result.success, undefined, refused);
          clientResults.push({
            type: "tool_result",
            tool_use_id: p.id,
            content: JSON.stringify(answer),
            is_error: !result.success,
          });
        }

        // REQ-1850: prior_messages carries every round the server already completed earlier in
        // THIS turn (e.g. search_catalog, graphql_field_names) before it paused on a later
        // client tool (e.g. navigate) — omitting these from the resumed turn made the model
        // resume with no memory of them and repeat the whole sequence indefinitely.
        const rounds: RawTurn[] = [
          ...(awaiting.prior_messages ?? []),
          { role: "assistant", content: awaiting.assistant_content },
          {
            role: "user",
            content: [...awaiting.server_tool_results, ...clientResults],
          },
        ];
        // Kept only now that every call has its result: a call without one is refused too.
        turn.rounds(rounds);
        exchange.push({ role: "assistant", text: "", rounds, acting });
        // Loop continues: re-POSTs the exchange to resume the model's turn.
      }
    } catch (e) {
      // A user-initiated Stop (REQ-1815) is not a failure — don't surface an error banner for it.
      if (!(e instanceof DOMException && e.name === "AbortError")) {
        setError({ message: e instanceof Error ? e.message : String(e) });
      }
    } finally {
      endPlan();
      abortRef.current = null;
      setBusy(false);
    }
  };

  return {
    messages,
    tools,
    busy,
    error,
    send,
    cancel: () => abortRef.current?.abort(),
    clear: () => {
      asked.withdraw();
      setMessages([]);
      setTools([]);
      setAttachments([]);
      setError(null);
    },
    attachments,
    /** Attach a file to the conversation, read into this browser session (REQ-2114). */
    attach: async (file: File) => {
      const data = await fileToBase64(file);
      attachSeq.current += 1;
      const id = `att${attachSeq.current}`;
      setAttachments((prev) => [...prev, { id, name: file.name, size: file.size, data }]);
    },
    detach: (id: string) => setAttachments((prev) => prev.filter((a) => a.id !== id)),
    pushMessage,
    /** REQ-2012: a question and its stored answer joined to the conversation, as an exchange no
     *  request made: no call ran for it, so the last answer's calls and error are not its own. */
    pushExchange: (question: string, answer: string) => {
      setMessages((prev) => [
        ...prev,
        { role: "user", text: question, asked: true },
        { role: "assistant", text: answer },
      ]);
      setTools([]);
      setError(null);
    },
    ...asked,
  };
}

export type Conversation = ReturnType<typeof useConversation>;
