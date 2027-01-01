// Copyright (c) 2026 Kenneth Stott
// Canary: 15c39d6b-0556-45af-80b4-a34832acb701
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2479: an agent's steps as its form edits them: a new one, one renamed with what names it, and
// the values a statement is given.

import type { ActionArg } from "../../api/actions";
import type {
  AgentContract,
  AgentDefinition,
  AgentResultDeclared,
  AgentStep,
  StepGiven,
} from "../../api/agents";
import { resultsReturned } from "./agentDraft";

/** The question itself, a value of every ask (provisa/agents/contract.py, QUESTION). */
export const QUESTION = "question";

/** The arguments `agent` takes called as a command (provisa/agents/as_command.py): the question, the
 *  values it asks, the settings each person sets and the name of the result wanted. */
export function agentArguments(agent: AgentDefinition): ActionArg[] {
  return [
    { name: QUESTION, type: "text" },
    ...(agent.contract?.ask ?? []).map((v) => ({
      name: v.name,
      type: v.type,
      ...(v.required && v.default === null ? {} : { default: v.default }),
    })),
    ...agent.settings
      .filter((s) => s.setter === "person")
      .map((s) => ({ name: s.name, type: s.type, default: null })),
    { name: "result", type: "text", default: resultsReturned(agent.contract)[0].name },
  ];
}

export const STEP_KINDS = ["query", "command", "text", "model"] as const;
export type StepKind = (typeof STEP_KINDS)[number];
type StepOf<K extends StepKind> = Extract<AgentStep, { does: K }>;
export type QueryStep = StepOf<"query">;
export type CommandStep = StepOf<"command">;
export type TextStep = StepOf<"text">;

/** The results of the contract a step of `kind` may give: a text gives a text, and a query or a
 *  command the rest; an image is drawn by Provisa, never given by a step. */
export function resultsGivenBy(kind: StepKind, contract: AgentContract | null): string[] {
  const gives = (type: AgentResultDeclared["type"]) =>
    kind === "text" ? type === "text" : type !== "text" && type !== "image";
  return resultsReturned(contract)
    .filter((r) => gives(r.type))
    .map((r) => r.name);
}

/** A new step of `kind`, under a name no step of `agent` has. A text gives the first text result no
 *  step gives yet. */
export function newStep(kind: StepKind, agent: AgentDefinition): AgentStep {
  const names = new Set(agent.plan.map((s) => s.name));
  let name: string = kind;
  for (let n = 2; names.has(name); n += 1) name = `${kind}_${n}`;
  if (kind === "model") return { name, does: "model" };
  if (kind === "query") return { name, does: "query", sql: "", params: [], gives: null };
  if (kind === "command") return { name, does: "command", command: "", arguments: {}, gives: null };
  const given = new Set(agent.plan.map((s) => (s.does === "model" ? null : s.gives)));
  const free = resultsGivenBy("text", agent.contract).find((r) => !given.has(r));
  return { name, does: "text", text: "", gives: free ?? "" };
}

const isOf = (value: StepGiven | undefined, step: string) =>
  value !== null && typeof value === "object" && "step" in value && value.step === step;

/** `step` with each value it takes from the step `from` taken from `to`. */
function following(step: AgentStep, from: string, to: string): AgentStep {
  const put = <V extends StepGiven | undefined>(value: V): V =>
    isOf(value, from) ? ({ ...(value as object), step: to } as V) : value;
  if (step.does === "query")
    return {
      ...step,
      ...(step.params && { params: step.params.map(put) }),
      ...("limit" in step && { limit: put(step.limit) }),
      ...("offset" in step && { offset: put(step.offset) }),
    };
  if (step.does === "command" && step.arguments)
    return {
      ...step,
      arguments: Object.fromEntries(Object.entries(step.arguments).map(([k, v]) => [k, put(v)])),
    };
  return step;
}

/** The plan with its step `at` named `name`, and named so in each later step that takes a value
 *  from it. Where another step has its old name too, what names it stays with that one. */
export function renamed(plan: AgentStep[], at: number, name: string): AgentStep[] {
  const from = plan[at].name;
  const shared = plan.some((s, i) => i !== at && s.name === from);
  return plan.map((step, i) => {
    if (i === at) return { ...step, name };
    return i > at && !shared ? following(step, from, name) : step;
  });
}

/** The numbers of the `$1`, `$2`... a statement takes, in order; one inside a quoted text is not. */
export function parametersOf(sql: string): number[] {
  const bare = sql.replace(/'(?:[^']|'')*'|"(?:[^"]|"")*"|--[^\n]*|\/\*[\s\S]*?\*\//g, " ");
  return [...new Set([...bare.matchAll(/\$(\d+)/g)].map((m) => Number(m[1])))].sort(
    (a, b) => a - b,
  );
}

/** `params` with the value of `$number` set; those before it that have none are null. */
export function withParameter(params: StepGiven[], number: number, value: StepGiven): StepGiven[] {
  return Array.from({ length: Math.max(params.length, number) }, (_, i) =>
    i === number - 1 ? value : (params[i] ?? null),
  );
}

/** A step as it is saved: a model's name trimmed, and a query given the values its statement takes
 *  and no others. */
export function stepSaved(step: AgentStep): AgentStep {
  if (step.does === "model")
    return step.provider === undefined ? step : { ...step, model: step.model?.trim() };
  if (step.does !== "query") return step;
  const params = step.params ?? [];
  return { ...step, params: parametersOf(step.sql).map((n) => params[n - 1] ?? null) };
}
