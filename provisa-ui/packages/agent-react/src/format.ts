// Copyright (c) 2026 Kenneth Stott
// Canary: 5b0e7c92-3a14-4f6d-8d27-c1e96f40b8a3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2468: the chat's requests and events, as docs/embedded-agents.md describes them. An application
// in another framework may speak them directly.

/** The format's number. It changes when a client written for the one before would break; the server
 *  refuses a request that names another (provisa/agents/embedding.py). */
export const CHAT_FORMAT = 1;

/** Where a message is sent; the answer is a stream of server-sent events, each a ChatEvent. */
export const CHAT_PATH = "/admin/mcp/chat";
/** Where a command the person confirmed is run. */
export const CONFIRMED_COMMAND_PATH = "/admin/mcp/call-command";
/** Where an improvement request the person confirmed is sent. */
export const IMPROVEMENT_PATH = "/admin/improvement-requests";

/** What Polly hands over besides text (the server's `artifact` event): a graph render_graph drew,
 *  a result run_sql delivered as a file, or a file offer_download handed back (REQ-2114). Shown in
 *  the reply, never sent back to the model. */
export type ChatArtifact =
  | { kind: "graph"; png: string; cypher: string; nodes: number; relationships: number }
  | {
      kind: "file";
      redirect_url: string;
      row_count: number;
      expires_in: number | null;
      content_type: string | null;
    }
  | { kind: "download"; filename: string; content_type: string; size: number; data: string };

/** A result of an agent as it stands (REQ-2465), and what made it. */
export type AgentResultValue = {
  made_by?: {
    tool: string;
    statement: string | null;
    command: string | null;
    total_rows: number;
    truncated: boolean;
  };
} & (
  | { type: "rows"; value: Record<string, unknown>[]; columns: string[] }
  | { type: "estimates"; value: AgentEstimate[] }
  | { type: "text"; value: string }
);

export interface AgentEstimate {
  name: string;
  value: number;
  unit: string;
  low: number | null;
  high: number | null;
  basis: string | null;
}

/** All the results of an agent, made together for one message (the server's `results` event). */
export interface ResultsVersion {
  /** What they show, with every condition they were made under. */
  shows: string;
  /** What this update changed. */
  changed: string;
  at: string;
  results: Record<string, AgentResultValue>;
  /** What the server is told the results show, with the next message. */
  now: unknown;
}

/** One step of Polly's plan (REQ-2455), in her words. `result` is what an ended step gave, or why
 *  it failed. A part of the request worked on beside others (REQ-2470) is timed by the server:
 *  `seconds` is 0 while it runs and what it took once it ended, and `rows` how many a lookup read. */
export interface ChatPlanStep {
  text: string;
  status: "pending" | "running" | "done" | "failed";
  result?: string;
  seconds?: number;
  rows?: number;
}

// Anthropic-shaped raw content (SDK JSON block form, not the display-only ChatMsg below) — the
// history POSTed to /admin/mcp/chat, extended across a client-tool pause/resume (REQ-1795).
export type RawTurn = { role: "user" | "assistant"; content: unknown };

/** A message to the chat, with the conversation so far: the server keeps none between requests. */
export interface ChatRequest {
  format: number;
  messages: RawTurn[];
  /** The agent the chat is with. */
  agent?: string;
  /** What the agent's results show now: `now` of the last `results` event. */
  showing?: unknown;
  /** What the application has on screen, any JSON value: data to the model, granting nothing. */
  context?: unknown;
  /** The domains to work within, of those the agent and the person reach; left out, all of them. */
  domains?: string[];
  attachments?: { id: string; name: string; data: string }[];
  /** The page of Provisa the person is on: Provisa's own chat alone. */
  current_route?: string;
}

export type ArtifactEvent = { type: "artifact" } & ChatArtifact;

/** A call the browser runs, and the result of which resumes the answer. */
export interface PendingCall {
  id: string;
  name: string;
  input?: Record<string, unknown>;
  /** What a success of it can confirm, added to its result. */
  confirmation?: string;
}

/** The answer waits for the browser: it is resumed by sending the conversation again, with
 *  `prior_messages`, then `assistant_content`, then every result. */
export interface AwaitingEvent {
  type: "awaiting_client_tools";
  assistant_content: unknown;
  server_tool_results: unknown[];
  pending: PendingCall[];
  /** The earlier rounds of this answer; left out, there are none. */
  prior_messages?: RawTurn[];
}

export type ChatEvent =
  | { type: "text"; text: string; unanswered?: boolean }
  | { type: "reasoning"; text: string }
  | { type: "plan"; steps: ChatPlanStep[] }
  | { type: "tool_use"; id: string; name: string; input?: unknown; client?: boolean }
  | { type: "tool_result"; id: string; name: string; is_error: boolean }
  | ArtifactEvent
  | { type: "results"; version: ResultsVersion }
  | AwaitingEvent
  | { type: "error"; error: string; action?: { label: string; route: string } }
  | { type: "usage" }
  | { type: "done" };
