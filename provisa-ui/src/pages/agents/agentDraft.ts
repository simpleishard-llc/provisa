// Copyright (c) 2026 Kenneth Stott
// Canary: ea55d3ee-1a72-45c1-9510-f39554073fa3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: an agent as its form edits it.

import type {
  AgentBlock,
  AgentContract,
  AgentDefinition,
  AgentSetting,
  AgentValue,
  AgentValueType,
  AgentWidget,
  WidgetParameter,
} from "../../api/agents";
import type { AgentResultValue, ResultsVersion } from "../../hooks/useMcpChat";

/** The form's sections, one tab each, the same read and edited. */
export const AGENT_SECTIONS = ["command", "instructions", "contract", "page"] as const;
export type AgentSection = (typeof AGENT_SECTIONS)[number];

export const VALUE_TYPES: readonly AgentValueType[] = [
  "text",
  "number",
  "boolean",
  "date",
  "choice",
  "choices",
  "domains",
];
export const RESULT_TYPES = ["rows", "estimates", "text"] as const;

/** An agent with only what it must have to exist, none of it filled. */
export const EMPTY_AGENT: AgentDefinition = {
  name: "",
  domainId: "",
  roles: [],
  purpose: null,
  otherDomains: [],
  commands: [],
  instructions: null,
  skills: [],
  openingMessage: null,
  suggestedQuestions: [],
  chatPage: true,
  contract: null,
  settings: [],
  layout: [],
  updateWhen: null,
  views: [],
};

/** The agent as its form holds it: what the server adds to a definition it answers is dropped. */
export function draftOf(agent: AgentDefinition): AgentDefinition {
  return Object.fromEntries(
    Object.keys(EMPTY_AGENT).map((key) => [key, agent[key as keyof AgentDefinition]]),
  ) as unknown as AgentDefinition;
}

/** The start of an agent made from `agent`: all of it but its name, its domain and who may use it,
 *  which are the copy's own. */
export function copyOf(agent: AgentDefinition): AgentDefinition {
  return { ...draftOf(agent), name: "", domainId: "", roles: [] };
}

/** The value a setting starts from when its type is chosen: every setting but domains has one. */
export function startValue(type: AgentValueType, options: string[]): AgentValue {
  if (type === "text") return "";
  if (type === "number") return 0;
  if (type === "boolean") return false;
  if (type === "choice") return options[0] ?? null;
  if (type === "choices") return [];
  return null;
}

/** `value` with its type changed: its options and default are those of the new type. */
export function retyped<T extends { type: AgentValueType; default: AgentValue; options: string[] }>(
  value: T,
  type: AgentValueType,
  needsDefault: boolean,
): T {
  const options = type === "choice" || type === "choices" ? value.options : [];
  return { ...value, type, options, default: needsDefault ? startValue(type, options) : null };
}

const written = (lines: string[]) => lines.map((l) => l.trim()).filter((l) => l !== "");
const orNone = (text: string | null) => (text === null || text.trim() === "" ? null : text);

/** The agent as it is saved: lines left empty and texts left blank are not part of it. */
export function asSaved(agent: AgentDefinition): AgentDefinition {
  const trimmed = <T extends { options: string[] }>(v: T): T => ({
    ...v,
    options: written(v.options),
  });
  const { contract } = agent;
  return {
    ...agent,
    // The domain it sits in is its own, and never one of its others.
    otherDomains: agent.otherDomains.filter((d) => d !== agent.domainId),
    purpose: orNone(agent.purpose),
    instructions: orNone(agent.instructions),
    openingMessage: orNone(agent.openingMessage),
    updateWhen: orNone(agent.updateWhen),
    suggestedQuestions: written(agent.suggestedQuestions),
    contract:
      contract === null || contract.ask.length + contract.results.length === 0
        ? null
        : { ...contract, ask: contract.ask.map(trimmed) },
    settings: agent.settings.map(trimmed) as AgentSetting[],
  };
}

/** The results a block may draw: those of the contract of its type, or the one text of an agent
 * that declares none. */
export function resultsFor(contract: AgentContract | null, type: string | null): string[] {
  const results = contract?.results.length
    ? contract.results
    : [{ name: "answer", type: "text" as const }];
  return results.filter((r) => r.type === type).map((r) => r.name);
}

/** What a parameter that must be filled starts as. */
function firstOf(parameter: WidgetParameter, agent: AgentDefinition): unknown {
  if (parameter.type === "result")
    return resultsFor(agent.contract, parameter.result_type)[0] ?? "";
  if (parameter.type === "setting") return agent.settings[0]?.name ?? "";
  return "";
}

/** A new block of `widget`: what it must have, filled as far as the agent can fill it. */
export function newBlock(widget: AgentWidget, agent: AgentDefinition): AgentBlock {
  return {
    widget: widget.name,
    width: "whole",
    parameters: Object.fromEntries(
      widget.parameters.filter((p) => p.required).map((p) => [p.name, firstOf(p, agent)]),
    ),
  };
}

export function moved<T>(items: T[], from: number, to: number): T[] {
  const next = [...items];
  next.splice(to, 0, ...next.splice(from, 1));
  return next;
}

/** Results to show the layout with, before the agent has answered anyone. */
export function sampleVersion(contract: AgentContract, text: string): ResultsVersion {
  const madeBy = {
    call: "sample",
    tool: "run_sql",
    statement: "SELECT item, amount FROM sample",
    command: null,
    total_rows: 3,
    truncated: false,
  };
  const value = (type: string): AgentResultValue => {
    if (type === "rows")
      return {
        type: "rows",
        columns: ["item", "amount"],
        value: ["A", "B", "C"].map((item, i) => ({ item, amount: [30, 20, 10][i] })),
        made_by: madeBy,
      };
    if (type === "estimates")
      return {
        type: "estimates",
        value: [{ name: "estimate", value: 20, unit: "%", low: 10, high: 30, basis: text }],
      };
    return { type: "text", value: text };
  };
  return {
    shows: text,
    changed: "",
    at: new Date().toISOString(),
    results: Object.fromEntries(contract.results.map((r) => [r.name, value(r.type)])),
    now: null,
  };
}
