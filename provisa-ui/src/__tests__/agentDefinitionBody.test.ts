// Copyright (c) 2026 Kenneth Stott
// Canary: 29c2ced5-aff7-4394-b436-c595a92a0aa6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: an agent read from the server is sent back as the server takes it: the body names
// neither the agent, its addresses nor what is known of its calls, and holds all else.

import { afterEach, expect, it, vi } from "vitest";
import { previewAgentPage, saveAgentDefinition, type AgentDefinition } from "../api/agents";

const READ: AgentDefinition = {
  name: "sales_desk",
  uri: "provisa://acme/sales/agents/sales_desk",
  mcpAddress: "https://acme/mcp/agents/sales_desk",
  domainId: "sales",
  roles: ["analyst"],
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
  hints: { deterministic: null, idempotent: true, reversible: null, reachesOutside: null },
  known: { usesModel: true, usualSeconds: 12, usualCostUsd: 0.04 },
  sites: ["https://app.example.com"],
  plan: [{ name: "answer", does: "model" }],
};

afterEach(() => vi.unstubAllGlobals());

it.each([
  ["saved", saveAgentDefinition],
  ["previewed", previewAgentPage],
])(
  "a definition %s is sent without its name, its addresses and what is known of it",
  async (_what, send) => {
    const fetched = vi.fn(async (_url: string, _init: RequestInit) => new Response("{}"));
    vi.stubGlobal("fetch", fetched);
    await send(READ);
    const body = JSON.parse(fetched.mock.calls[0][1].body as string);
    const { name: _name, uri: _uri, mcpAddress: _mcp, known: _known, ...rest } = READ;
    expect(body).toEqual(rest);
  },
);
