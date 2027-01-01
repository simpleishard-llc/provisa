// Copyright (c) 2026 Kenneth Stott
// Canary: 2cbec625-a0a6-4a36-bb00-f3a9cb333734
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// What the model asks of the browser, wherever the chat is drawn: to put a question to the person,
// and to send a change they confirmed.

import { CONFIRMED_COMMAND_PATH, IMPROVEMENT_PATH, type ChatArtifact } from "./format.js";

/** REQ-1810: what present_choice asks for and what it resolves with. */
export type ChoiceMode = "single" | "multi" | "yes_no";
// null: the person closed the widget without choosing -- an answer of its own, never an empty one.
export type ChoiceAnswer = string | string[] | boolean | null;

export interface PresentChoiceRequest {
  question: string;
  mode: ChoiceMode;
  options?: string[];
  /** REQ-1816: the options selected when the question is shown. */
  recommended?: string[];
}

/** What a confirmation shows: a question, and optionally the change itself (REQ-2114). */
export interface ConfirmRequest {
  title: string;
  message: string;
  detail?: string;
  /** REQ-2114: that the change this one corrects was refused, and why, in the reader's words. */
  refused?: string;
}

export interface ClientToolResult {
  success: boolean;
  message: string;
  // REQ-1810: present_choice's actual answer, read by the model from the tool_result content —
  // every other client tool leaves this unset.
  selected?: ChoiceAnswer;
  // REQ-2466: a confirmed command's result in its template, shown in the chat and never sent to
  // the model.
  artifact?: ChatArtifact;
  /** REQ-2114: why the server refused the change, shown beside the call. */
  refused?: string;
}

/** How much of a route's answer goes back to the model. */
export const ANSWER_LIMIT = 4000;

/** present_choice (REQ-1810): put the question to the person and answer with what they picked. */
export async function askChoice(
  input: Record<string, unknown>,
  presentChoice: (req: PresentChoiceRequest) => Promise<ChoiceAnswer>,
): Promise<ClientToolResult> {
  const question = String(input.question ?? "");
  const mode = input.mode as ChoiceMode;
  if (!question) return { success: false, message: "present_choice: 'question' is required" };
  if (mode !== "single" && mode !== "multi" && mode !== "yes_no") {
    return { success: false, message: `present_choice: unknown mode ${JSON.stringify(mode)}` };
  }
  const options = Array.isArray(input.options) ? input.options.map(String) : undefined;
  if (mode !== "yes_no" && (!options || options.length === 0)) {
    return { success: false, message: `present_choice: 'options' is required for mode ${mode}` };
  }
  const recommended = Array.isArray(input.recommended) ? input.recommended.map(String) : undefined;
  if (recommended && recommended.length > 0) {
    if (mode === "yes_no") {
      return { success: false, message: "present_choice: 'recommended' is not for mode yes_no" };
    }
    const unknown = recommended.filter((r) => !options!.includes(r));
    if (unknown.length > 0) {
      return {
        success: false,
        message: `present_choice: recommended ${JSON.stringify(unknown)} is not one of the options`,
      };
    }
    if (mode === "single" && recommended.length > 1) {
      return {
        success: false,
        message: "present_choice: at most one 'recommended' option for mode single",
      };
    }
  }
  const selected = await presentChoice({ question, mode, options, recommended });
  if (selected === null) {
    return {
      success: true,
      message: "The user closed the choice without picking an option.",
      selected,
    };
  }
  return { success: true, message: "Answered.", selected };
}

/** What the request the browser sent to `path` was answered, as the model is told it. A confirmed
 *  command's template (REQ-2466) is taken out for the chat to show. */
export async function answered(path: string, res: Response): Promise<ClientToolResult> {
  const text = await res.text();
  const told = (said: string) => ({
    success: res.ok,
    message: `${res.status} ${res.statusText}\n${said.slice(0, ANSWER_LIMIT)}`,
  });
  if (path !== CONFIRMED_COMMAND_PATH || !res.ok) return told(text);
  const { artifact, ...answer } = JSON.parse(text) as { artifact?: ChatArtifact };
  // One with no template is answered as the server wrote it.
  return artifact === undefined ? told(text) : { ...told(JSON.stringify(answer)), artifact };
}

/** The titles a change is confirmed under. */
export interface ChangeTitles {
  makeChange: string;
  sendRequest: string;
}

/** The title of the change sent to `path`. A request to the data stewards changes nothing
 *  (REQ-2467); the person sends it. */
export const changeTitle = (path: string, titles: ChangeTitles): string =>
  path === IMPROVEMENT_PATH ? titles.sendRequest : titles.makeChange;

export interface AgentToolContext {
  request: (path: string, init: RequestInit) => Promise<Response>;
  confirm: (opts: ConfirmRequest) => Promise<boolean>;
  presentChoice: (req: PresentChoiceRequest) => Promise<ChoiceAnswer>;
  titles: ChangeTitles;
}

/** All that an agent's chat asks of the browser: a choice, a command that changes something and an
 *  improvement request, the last two sent only once the person confirmed what they read. Any other
 *  call is refused, so that no text the model met can send the person's token elsewhere. */
export async function runAgentTool(
  name: string,
  input: Record<string, unknown>,
  ctx: AgentToolContext,
): Promise<ClientToolResult> {
  if (name === "present_choice") return askChoice(input, ctx.presentChoice);
  const { method, path, body, summary } = input;
  if (
    name !== "admin_request" ||
    method !== "POST" ||
    (path !== CONFIRMED_COMMAND_PATH && path !== IMPROVEMENT_PATH) ||
    typeof body !== "object" ||
    body === null
  ) {
    return { success: false, message: `${name}: an agent's chat does not do this` };
  }
  const ok = await ctx.confirm({
    title: changeTitle(path, ctx.titles),
    message: String(summary),
    detail: JSON.stringify(body, null, 2),
  });
  if (!ok) return { success: false, message: "Cancelled by the user." };
  return answered(
    path,
    await ctx.request(path, {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  );
}
