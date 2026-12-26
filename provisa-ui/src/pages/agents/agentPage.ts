// Copyright (c) 2026 Kenneth Stott
// Canary: 33bbf513-ebf4-4124-aa20-77dce27506e1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: what the page of an agent works out for itself: the view last used, the domain values
// its question box adds to a question, what an update changed, and the steps behind it.

import type { TFunction } from "i18next";
import type {
  AgentAskValue,
  AgentOffer,
  AgentPageLayout,
  AgentValue,
  AgentView,
} from "../../api/agents";
import type { ChatMsg, ChatPlan, ResultsVersion } from "../../hooks/useMcpChat";
import { commandId, detailHref } from "../../components/list/useDetailParam";
import { getStored, setStored } from "../../lib/browserStorage";
import { readBulk, removeBulk, writeBulk } from "../../lib/bulkStorage";

/** Where the view last used is kept, and the conversation: the tour shows an answer of its own and
 *  puts both back. */
export const viewKey = (agent: string) => `agents.view.${agent}`;

/** The view the page opens in: the one last used where the agent still offers it, else its first. */
export function openingView(agent: string, { views }: AgentPageLayout): AgentView {
  const last = getStored(viewKey(agent));
  return views.find((v) => v === last) ?? views[0];
}

export function rememberView(agent: string, view: AgentView): void {
  setStored(viewKey(agent), view);
}

export const conversationKey = (agent: string) => `agents.conversation.${agent}`;

/** The conversation with `agent` as this browser last held it: a person who opens a query and comes
 *  back finds their answer. */
export async function keptConversation(agent: string): Promise<ChatMsg[]> {
  return (await readBulk<ChatMsg[]>(conversationKey(agent))) ?? [];
}

export function keepConversation(agent: string, messages: ChatMsg[]): void {
  const key = conversationKey(agent);
  void (messages.length === 0 ? removeBulk(key) : writeBulk(key, messages));
}

/** The results of `next` that are not as they were in `before`; none where nothing was before. */
export function changedResults(before: ResultsVersion | null, next: ResultsVersion): string[] {
  if (before === null) return [];
  return Object.keys(next.results).filter(
    (name) =>
      JSON.stringify(before.results[name]?.value) !== JSON.stringify(next.results[name].value),
  );
}

/** Every version the conversation holds, in the order they were made. */
export function versionsOf(messages: ChatMsg[]): ResultsVersion[] {
  return messages.flatMap((m) => (m.version ? [m.version] : []));
}

/** Where the exchange that made message `i` begins: the person's message before it. */
function exchangeStart(messages: ChatMsg[], i: number): number {
  let start = i;
  while (start > 0 && messages[start].role !== "user") start -= 1;
  return start;
}

/** The messages of the last question and what answered it. */
export function lastExchange(messages: ChatMsg[]): ChatMsg[] {
  return messages.length === 0 ? [] : messages.slice(exchangeStart(messages, messages.length - 1));
}

/** The question a version answered, and the plan followed for it. */
export function madeFor(
  messages: ChatMsg[],
  version: ResultsVersion,
): { question: string; plan: ChatPlan | undefined } | null {
  const i = messages.findIndex((m) => m.version === version);
  if (i === -1) return null;
  const start = exchangeStart(messages, i);
  const plan = messages.slice(start, i + 1).find((m) => m.plan)?.plan;
  return { question: messages[start].text, plan };
}

/** A name of the contract as a person reads it: `revenue_drivers`, Revenue drivers. */
export function readable(name: string): string {
  const words = name.replaceAll("_", " ");
  // naming-ok: the words of a heading on the page, not a name a client uses
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** Whether a value has been given. */
export const given = (value: AgentValue | undefined): boolean =>
  value !== undefined &&
  value !== null &&
  value !== "" &&
  !(Array.isArray(value) && value.length === 0);

/** The question with the further values it takes, each on a line of its own. */
export function questionWith(
  question: string,
  ask: AgentAskValue[],
  values: Record<string, AgentValue>,
): string {
  const lines = ask
    .filter((v) => given(values[v.name]))
    .map((v) => {
      const value = values[v.name];
      return `${v.name}: ${Array.isArray(value) ? value.join(", ") : String(value)}`;
    });
  return [question.trim(), ...lines].join("\n");
}

/** The address MCP clients reach the agent at; null where the MCP server is off. */
export function mcpAddressOf(
  server: { enabled: boolean; url?: string | null },
  agent: string,
): string | null {
  return server.enabled && server.url ? `${server.url}/agents/${agent}` : null;
}

/** The way to an agent's form: on the Commands page, open to be edited (REQ-2478). */
export const editAgent = (name: string) => ({
  to: detailHref("commands", commandId("agent", name)),
  state: { editAgent: name },
});

/** The way to the form of an agent that is not made yet. */
export const NEW_AGENT = { to: "/commands", state: { newAgent: true } };

/** The way to the form of an agent that starts as a copy of `name`. */
export const copyAgent = (name: string) => ({ to: "/commands", state: { copyAgent: name } });

/** An agent's title and purpose: the shipped one's in the reader's language, any other's as its
 *  owners wrote them. */
export function titled(t: TFunction, offer: AgentOffer): { title: string; purpose: string | null } {
  return offer.shipped
    ? { title: t("nlPage.title"), purpose: t("nlPage.subtitle") }
    : { title: readable(offer.name), purpose: offer.purpose };
}
