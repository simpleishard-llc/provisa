// Copyright (c) 2026 Kenneth Stott
// Canary: 39f3ec91-5cb4-4b68-a50f-755d60dce888
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: the agents a person may use, each with its page, and the definitions their owners edit.

import type { CommandHints, KnownHints } from "./actions";
import { requestFailed, serverMessage } from "../i18n/serverMessage";
import { changesTables } from "./servedTables";

const API_BASE = import.meta.env.VITE_API_BASE || "";

export type AgentValueType =
  "text" | "number" | "boolean" | "date" | "choice" | "choices" | "domains";
export type AgentValue = string | number | boolean | string[] | null;
export type AgentView = "results" | "chat";
export type AgentResultType = "rows" | "estimates" | "text" | "image";
export type BlockWidth = "whole" | "half" | "third";

/** An agent as a person who may use it is offered it. */
export interface AgentOffer {
  name: string;
  domainId: string;
  purpose: string | null;
  domains: string[];
  commands: string[];
  openingMessage: string | null;
  suggestedQuestions: string[];
  chatPage: boolean;
  uri: string;
  /** The address an MCP client reaches it at; null where the MCP server is off. */
  mcpAddress: string | null;
  /** The agent Provisa ships, whose name and purpose are said in the reader's language. */
  shipped: boolean;
}

interface TypedValue {
  name: string;
  type: AgentValueType;
  default: AgentValue;
  options: string[];
}

/** A value a question takes beside its words. */
export interface AgentAskValue extends TypedValue {
  required: boolean;
}

export interface AgentSetting extends TypedValue {
  setter: "definer" | "person";
}

/** Where an image comes from (REQ-2478): a chart of a result of rows, or a command the agent uses. */
export interface AgentImageSource {
  chart?: { result: string; category: string; measure: string } | null;
  command?: string | null;
}

export interface AgentResultDeclared {
  name: string;
  type: AgentResultType;
  description: string;
  /** Of an image alone. */
  source?: AgentImageSource | null;
}

export interface AgentBlock {
  widget: string;
  width: BlockWidth;
  parameters: Record<string, unknown>;
}

/** What an agent's page is drawn from. */
export interface AgentPageLayout {
  settings: (AgentSetting & {
    value: AgentValue;
    /** The person's role leaves no choice of it, whoever sets it. */
    fixed: boolean;
  })[];
  /** Laid out by its owners, or the plain page drawn from its contract. */
  page: "own" | "plain";
  /** The views it offers, the one it opens in first. */
  views: AgentView[];
  layout: AgentBlock[];
}

export interface AgentSkill {
  name: string;
  files: Record<string, string>;
}

export interface AgentContract {
  ask: AgentAskValue[];
  results: AgentResultDeclared[];
}

/** What a step is given: a value written as it is, or one of the ask, a setting or an earlier
 *  step's rows. */
export type StepGiven =
  | string
  | number
  | boolean
  | null
  | { ask: string }
  | { setting: string }
  | { step: string; column: string; row?: number };

/** One step of an agent (REQ-2479). A model step that names no provider and model is done by the
 *  organization's. */
export type AgentStep = { name: string } & (
  | { does: "model"; provider?: string; model?: string }
  | {
      does: "query";
      sql: string;
      params?: StepGiven[];
      limit?: StepGiven;
      offset?: StepGiven;
      gives?: string | null;
    }
  | {
      does: "command";
      command: string;
      arguments?: Record<string, StepGiven>;
      gives?: string | null;
    }
  | { does: "text"; text: string; gives: string }
);

/** An agent as its owners define it. */
export interface AgentDefinition {
  name: string;
  /** Its address, which the server gives; an agent not saved yet has none. */
  uri?: string;
  /** The address an MCP client reaches it at, which the server gives as it gives `uri`; null where
   *  the MCP server is off. */
  mcpAddress?: string | null;
  domainId: string;
  roles: string[];
  purpose: string | null;
  otherDomains: string[];
  commands: string[];
  instructions: string | null;
  skills: AgentSkill[];
  openingMessage: string | null;
  suggestedQuestions: string[];
  chatPage: boolean;
  contract: AgentContract | null;
  settings: AgentSetting[];
  layout: AgentBlock[];
  updateWhen: string | null;
  views: AgentView[];
  /** The sites it may be embedded in (REQ-2468), as in https://app.example.com. */
  sites: string[];
  /** Its steps, in order. An agent that reasons is one step, done by the model. */
  plan: AgentStep[];
  /** What its author declares of it as a command (REQ-2478). */
  hints: CommandHints;
  /** What the server knows of it from its calls; an agent not saved yet has none. */
  known?: KnownHints;
  /** The agent Provisa ships: read and copied, never changed. */
  shipped?: boolean;
}

/** Whether the agent has a page people open: one with results and no layout has none (REQ-2478). */
export function hasPage(agent: Pick<AgentDefinition, "chatPage" | "contract" | "layout">): boolean {
  return agent.chatPage && !((agent.contract?.results.length ?? 0) > 0 && !agent.layout.length);
}

export interface WidgetParameter {
  name: string;
  type:
    | "text"
    | "boolean"
    | "choice"
    | "choices"
    | "setting"
    | "result"
    | "source"
    | "value"
    | "filters"
    | "list"
    | "typed";
  required: boolean;
  default: unknown;
  options: string[];
  result_type: AgentResultType | null;
}

/** What a block of a layout can be. */
export interface AgentWidget {
  name: string;
  group: "page" | "ask" | "answer" | "conversation" | "data" | "action";
  shows: string;
  parameters: WidgetParameter[];
  /** A data widget draws a result or a source of its own, exactly one of the two. */
  drawn_from: string[];
}

/** What a data widget draws when it draws no result (provisa/agents/contract.py, Source): a view, a
 *  metric or an entity by its name, or a query kept in the block, whose $1, $2... are bound to the
 *  page values it lists. */
export interface WidgetSource {
  kind: "view" | "metric" | "query" | "entity";
  name: string;
  sql: string;
  values: string[];
  by: string[];
}

/** The rows a data widget read from its source, as its reader, and when. */
export interface WidgetRows {
  columns: string[];
  rows: Record<string, unknown>[];
  total_rows: number;
  truncated: boolean;
  at: string;
  /** The statement run; null for a reader who is shown no query (REQ-2469). */
  statement: string | null;
}

async function call<T>(op: string, path: string, method = "GET", body?: unknown): Promise<T> {
  const resp = await fetch(`${API_BASE}/admin/${path}`, {
    method,
    ...(body !== undefined && {
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  });
  if (!resp.ok) {
    const data = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(data, requestFailed(op, resp.status)));
  }
  return resp.json() as Promise<T>;
}

const at = (name: string) => encodeURIComponent(name);

/** The agents the caller may use. */
export async function fetchAgents(): Promise<AgentOffer[]> {
  return (await call<{ agents: AgentOffer[] }>("Agents", "agents")).agents;
}

export interface AgentOpened {
  offer: AgentOffer;
  page: AgentPageLayout;
  /** The further values a question takes. */
  ask: AgentAskValue[];
}

/** Everything the page of the agent `name` is drawn from. */
export async function fetchAgent(name: string): Promise<AgentOpened> {
  const [offer, page, contract] = await Promise.all([
    call<AgentOffer>("Agent", `agents/${at(name)}`),
    call<AgentPageLayout>("Agent page", `agents/${at(name)}/page`),
    call<AgentContract>("Agent contract", `agents/${at(name)}/contract`),
  ]);
  return { offer, page, ask: furtherValues(page, contract) };
}

/** What a question takes beside its words. The contract names the question and the settings too, as
 * a call's arguments; the page draws both itself. */
export function furtherValues(page: AgentPageLayout, contract: AgentContract): AgentAskValue[] {
  const drawn = new Set(["question", ...page.settings.map((s) => s.name)]);
  return contract.ask.filter((v) => !drawn.has(v.name));
}

/** What a save of the person's own values sends, `name` set to `value`: a setting at its default is
 *  left out, so that it follows the agent when that changes, and so is a choice of no domain, which
 *  is a choice of all of them, as it is in the navbar. */
export function ownValues(
  { settings }: AgentPageLayout,
  name: string,
  value: AgentValue,
): Record<string, AgentValue> {
  const values = settings
    .filter((s) => s.setter === "person" && !s.fixed)
    .map((s) => ({ ...s, value: s.name === name ? value : s.value }));
  const same = (a: AgentValue, b: AgentValue) =>
    JSON.stringify(Array.isArray(a) ? [...a].sort() : a) ===
    JSON.stringify(Array.isArray(b) ? [...b].sort() : b);
  const none = (s: { type: AgentValueType; value: AgentValue }) =>
    s.type === "domains" && Array.isArray(s.value) && s.value.length === 0;
  return Object.fromEntries(
    values.filter((s) => !same(s.value, s.default) && !none(s)).map((s) => [s.name, s.value]),
  );
}

/** Keep the caller's own setting values, all of them; answered with the page they give. */
export function saveAgentSettings(
  name: string,
  values: Record<string, AgentValue>,
): Promise<AgentPageLayout> {
  return call("Agent settings", `agents/${at(name)}/settings`, "PUT", { values });
}

/** One thing the agent did by itself for the caller, or asks them (REQ-2471). */
export interface AgentOwnAction {
  id: string;
  at: string;
  /** The trigger that started it; null in a conversation. */
  triggerId: string | null;
  /** What covered it, what it asks, or its closing word; null when withheld. */
  says: string | null;
  command: string | null;
  arguments: Record<string, unknown> | null;
  statement: string | null;
  outcome: "running" | "succeeded" | "failed" | "waiting" | "dismissed" | "said";
  error: string | null;
  /** The rows a statement changed, as they were before it. */
  earlier: { rows: Record<string, unknown>[]; total_rows: number } | null;
  /** Its words, arguments, statement, error and earlier rows were kept, but the caller's role no
   * longer reads what it read as it did then, so each is null (REQ-2471). */
  withheld: boolean;
}

/** What the caller approved an agent to do without asking, and what came of it. */
export interface AgentApprovalState {
  approval: { text: string; roles: string[]; givenAt: string } | null;
  actions: AgentOwnAction[];
}

export function fetchAgentApproval(name: string): Promise<AgentApprovalState> {
  return call("Agent approval", `agents/${at(name)}/approval`);
}

export function giveAgentApproval(name: string, text: string): Promise<AgentApprovalState> {
  return changesTables(
    call<AgentApprovalState>("Agent approval", `agents/${at(name)}/approval`, "PUT", { text }),
  );
}

export function withdrawAgentApproval(name: string): Promise<AgentApprovalState> {
  return changesTables(
    call<AgentApprovalState>("Agent approval", `agents/${at(name)}/approval`, "DELETE"),
  );
}

/** Answer a question that waits: have its change made, or dismiss it. The change may be a command
 * that registers, changes or removes a served table. */
export function answerAgentQuestion(
  name: string,
  id: string,
  run: boolean,
): Promise<AgentApprovalState> {
  return changesTables(
    call<AgentApprovalState>("Agent question", `agents/${at(name)}/questions/${at(id)}`, "POST", {
      run,
    }),
  );
}

/** The definitions of the domains the caller may define agents in, and the shipped agent's. */
export async function fetchAgentDefinitions(): Promise<AgentDefinition[]> {
  return (await call<{ agents: AgentDefinition[] }>("Agent definitions", "agent-definitions"))
    .agents;
}

type DefinitionBody = Omit<AgentDefinition, "name" | "uri" | "mcpAddress">;

/** What a definition is sent as: all but its name, which the server takes from the request's own
 *  address, and what the server alone says of it; it refuses either in the body. */
function definitionBody(agent: AgentDefinition): DefinitionBody {
  const body: Partial<AgentDefinition> = { ...agent };
  delete body.name;
  delete body.uri;
  delete body.mcpAddress;
  delete body.known;
  delete body.shipped;
  return body as DefinitionBody;
}

/** The providers a model step may name: those the organization has set up. */
export async function fetchModelProviders(): Promise<string[]> {
  return (await call<{ providers: string[] }>("Model providers", "agent-models")).providers;
}

/** The models `provider` serves the organization now. */
export async function fetchProviderModels(provider: string): Promise<string[]> {
  return (await call<{ models: string[] }>("Models", `agent-models/${at(provider)}`)).models;
}

/** One agent's definition: the shipped one's too, which an organization copies. */
export function fetchAgentDefinition(name: string): Promise<AgentDefinition> {
  return call("Agent", `agent-definitions/${at(name)}`);
}

export function saveAgentDefinition(agent: AgentDefinition): Promise<AgentDefinition> {
  return call("Agent", `agent-definitions/${at(agent.name)}`, "PUT", definitionBody(agent));
}

/** The page `agent` would draw, and what a call of it takes and returns; nothing is saved. */
export function previewAgentPage(
  agent: AgentDefinition,
): Promise<{ page: AgentPageLayout; contract: AgentContract }> {
  return call(
    "Agent page",
    `agent-definitions/${at(agent.name)}/page`,
    "POST",
    definitionBody(agent),
  );
}

export async function deleteAgentDefinition(name: string): Promise<void> {
  await call("Agent", `agent-definitions/${at(name)}`, "DELETE");
}

export async function fetchAgentWidgets(): Promise<AgentWidget[]> {
  return (await call<{ widgets: AgentWidget[] }>("Agent widgets", "agent-widgets")).widgets;
}

/** The rows of the data widget at `place` on the agent's page, read from its source with the page
 *  `values` as the caller (REQ-2465). A refusal is thrown, in the server's words. */
export function fetchWidgetRows(
  name: string,
  place: number,
  values: Record<string, AgentValue>,
): Promise<WidgetRows> {
  return call("Agent widget", `agents/${at(name)}/widgets/${place}/rows`, "POST", { values });
}

/** Put an answer of the conversation on the agent's page as a data widget that reads the query it
 *  came from whenever the page opens; for whoever may change the agent. */
export function addAnswerToPage(
  name: string,
  answer: {
    widget: "number" | "chart" | "table";
    sql: string;
    /** The question it answered. */
    question: string;
    /** The agent's result it is; null for a query that made none. */
    result: string | null;
  },
): Promise<AgentDefinition> {
  return call("Agent", `agent-definitions/${at(name)}/pin`, "POST", answer);
}

/** The page of the agent `name` as the caller is offered it. */
export function fetchAgentPage(name: string): Promise<AgentPageLayout> {
  return call("Agent page", `agents/${at(name)}/page`);
}
