// Copyright (c) 2026 Kenneth Stott
// Canary: 7d44a256-d6b6-4909-b6fd-e9e6b735c5ff
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465 (amended 2026-12-24): "agent" means one thing, an agent defined in Provisa. The glossary
// and Context Health label is "Visible to AI", and a program that connects from outside is an AI
// client or MCP client, in every language. The keys below are the texts that once said agent for
// either; a text about Provisa's own agents is not among them.

import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { join, resolve } from "node:path";

const LOCALES = resolve(__dirname, "../locales");

const VISIBLE_TO_AI: Record<string, string> = {
  en: "Visible to AI",
  de: "Für KI sichtbar",
  es: "Visibles para la IA",
  fr: "Visibles par l'IA",
  he: "גלויים ל-AI",
  hi: "AI को दिखाई देने वाले",
  it: "Visibili all'IA",
  ja: "AI に見える",
  nl: "Zichtbaar voor AI",
  pt: "Visíveis para a IA",
  ru: "Видимые ИИ",
  zh: "AI 可见",
  "zh-HK": "AI 可見",
};

// How each language writes "agent" for a program.
const LATIN = /\bagent(s|e|en|es|i)?\b/i;
const AGENT: Record<string, RegExp> = {
  he: /סוכן|סוכנ/,
  hi: /एजेंट/,
  ja: /エージェント/,
  ru: /агент/i,
  zh: /智能体|代理/,
  "zh-HK": /智能體|代理/,
};

// A person who works in customer support, whose job title some languages also write with "agent".
const SUPPORT_AGENT = /support agent|agente de soporte|agent de support|सपोर्ट एजेंट/gi;

const TOUR_STEPS = [
  "step12",
  "step20",
  "stepRelsAgents",
  "bankingScenario",
  "bankingRecap",
  "bankingAgent",
  "bankingChange",
  "agentdataScenario",
  "agentdataSupportAsks",
  "agentdataExplain",
  "agentdataOutOfReach",
  "agentdataAnalystRole",
  "agentdataAnalystAsks",
  "agentdataConnect",
  "affirmationExplore",
  "affirmationExplain",
];

// Per namespace, the paths whose text (or every text under them) is about AI or an AI client.
const TEXTS: Record<string, string[]> = {
  glossaryTab: ["glossaryTab"],
  contextHealth: ["contextHealth"],
  serverErrors: ["serverErrors.glossary.finding.approved_not_grounded"],
  mcpServerTab: ["mcpServerTab"],
  mcpExplore: ["mcpExplore"],
  referenceLibrary: ["referenceLibrary"],
  relationshipsPage: ["relationshipsPage"],
  pageCommands: ["pageCommands"],
  dataProductOffers: ["dataProductOffers.consumerKind_agent"],
  tour: [
    ...TOUR_STEPS.map((step) => `tour.steps.${step}`),
    "tour.demos.banking",
    "tour.demos.agentdata",
  ],
};

function texts(node: unknown, path: string): [string, string][] {
  if (typeof node === "string") return [[path, node]];
  return Object.entries(node as Record<string, unknown>).flatMap(([key, value]) =>
    texts(value, `${path}.${key}`),
  );
}

function under(lng: string, ns: string, path: string): unknown {
  const catalog: unknown = JSON.parse(readFileSync(join(LOCALES, lng, `${ns}.json`), "utf8"));
  return path.split(".").reduce((node, key) => {
    const next = (node as Record<string, unknown>)[key];
    if (next === undefined) throw new Error(`${lng}/${ns}.json has no ${path}`);
    return next;
  }, catalog);
}

describe.each(Object.keys(VISIBLE_TO_AI))("%s: agent means only an agent of Provisa", (lng) => {
  it("labels the glossary filter and the Context Health count Visible to AI", () => {
    expect(under(lng, "glossaryTab", "glossaryTab.agentVisibleOnly")).toBe(VISIBLE_TO_AI[lng]);
    expect(under(lng, "contextHealth", "contextHealth.termsAgentVisible")).toBe(VISIBLE_TO_AI[lng]);
  });

  it("does not call AI, or a client that connects, an agent", () => {
    const word = AGENT[lng] ?? LATIN;
    const saysAgent = Object.entries(TEXTS).flatMap(([ns, paths]) =>
      paths
        .flatMap((path) => texts(under(lng, ns, path), path))
        .filter(([, text]) => word.test(text.replace(SUPPORT_AGENT, "")))
        .map(([path]) => `${ns}.json::${path}`),
    );
    expect(saysAgent).toEqual([]);
  });
});
