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
  settings: (AgentSetting & { value: AgentValue })[];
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

/** An agent as its owners define it. */
export interface AgentDefinition {
  name: string;
  /** Its address, which the server gives; an agent not saved yet has none. */
  uri?: string;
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
  /** Its steps, as the server gives them; an agent not saved yet has none. The form keeps them. */
  plan?: { name: string; does: string }[];
  /** What its author declares of it as a command (REQ-2478). */
  hints: CommandHints;
  /** What the server knows of it from its calls; an agent not saved yet has none. */
  known?: KnownHints;
}

/** Whether the agent has a page people open: one with results and no layout has none (REQ-2478). */
export function hasPage(agent: Pick<AgentDefinition, "chatPage" | "contract" | "layout">): boolean {
  return agent.chatPage && !((agent.contract?.results.length ?? 0) > 0 && !agent.layout.length);
}

export interface WidgetParameter {
  name: string;
  type: "text" | "boolean" | "choice" | "choices" | "setting" | "result";
  required: boolean;
  default: unknown;
  options: string[];
  result_type: AgentResultType | null;
}

/** What a block of a layout can be. */
export interface AgentWidget {
  name: string;
  group: "page" | "ask" | "answer" | "conversation";
  shows: string;
  parameters: WidgetParameter[];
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

/** Keep the caller's own setting values, all of them; answered with the page they give. */
export function saveAgentSettings(
  name: string,
  values: Record<string, AgentValue>,
): Promise<AgentPageLayout> {
  return call("Agent settings", `agents/${at(name)}/settings`, "PUT", { values });
}

/** The definitions of the domains the caller may define agents in. */
export async function fetchAgentDefinitions(): Promise<AgentDefinition[]> {
  return (await call<{ agents: AgentDefinition[] }>("Agent definitions", "agent-definitions"))
    .agents;
}

/** What a definition is sent as: all but its name and address, which the server takes from the
 *  request's own address and refuses in its body. */
function definitionBody(agent: AgentDefinition): Omit<AgentDefinition, "name" | "uri"> {
  const body: Partial<AgentDefinition> = { ...agent };
  delete body.name;
  delete body.uri;
  delete body.known;
  return body as Omit<AgentDefinition, "name" | "uri">;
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
