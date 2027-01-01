// Copyright (c) 2026 Kenneth Stott
// Canary: 7b4d2c81-3e9f-4a06-8c15-9d2b6e4f8a71
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The chat's conversation (@provisa/agent-react, useConversation) as Provisa's own UI holds it: sent
// as the signed-in person in the navbar's role, organization and environment, with the UI's own tools.

import { useTranslation } from "react-i18next";
import {
  useConversation,
  type ActingAs,
  type ChatMsg,
  type ClientToolRefusal,
  type PersonAsks,
  type ResultsVersion,
} from "../../packages/agent-react/src/index";
import { executeClientTool, type ClientToolContext } from "../mcp/clientTools";
import { useViewDomainsRead } from "../lib/viewDomains";
import { selectedEnv } from "../lib/authFetch";
import { getStored } from "../lib/browserStorage";

export {
  ATTACHMENT_ACCEPT,
  MAX_ATTACHMENTS,
  MAX_ATTACHMENT_BYTES,
  artifactFromEvent,
  fileToBase64,
  lastAskedIndex,
  withToolEnded,
} from "../../packages/agent-react/src/index";
export type {
  AgentEstimate,
  AgentImage,
  AgentResultValue,
  ArtifactEvent,
  ChatArtifact,
  ChatAttachment,
  ChatError,
  ChatMsg,
  ChatPlan,
  ChatPlanStep,
  ClientToolRefusal,
  MadeDetail,
  ResultsVersion,
  TemplateArtifact,
  ToolEvent,
  ToolRows,
} from "../../packages/agent-react/src/index";

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** The agent a chat is with. Its server keeps nothing between requests, so each says what the
 *  results show at that moment. */
export interface ChatAgent {
  name: string;
  /** The domains the person chose for the question; undefined, every domain of the agent. */
  domains: () => string[] | undefined;
  showing: () => ResultsVersion | null;
  onResults: (version: ResultsVersion) => void;
  /** The page values its filters are set to now; undefined for a page that has none. */
  values?: () => Record<string, unknown> | undefined;
}

/** What the next request acts as. A request naming no environment is served prod (REQ-1487). */
function actingNow(role: string): ActingAs {
  return {
    role,
    organization: getStored("provisa_org", { global: true }),
    environment: selectedEnv() ?? "prod",
  };
}

/** The conversation of Polly's panel, or of the page of `agent` (REQ-2465). */
export function useMcpChat(
  roleId: string,
  toolCtx: Omit<ClientToolContext, keyof PersonAsks> & { refuse: ClientToolRefusal },
  currentRoute?: string,
  // REQ-1820: told of every tool the server ran, so that a page showing what one changed reads it
  // again.
  onServerToolResult?: (name: string, isError: boolean) => void,
  /** REQ-2465: the agent the chat is with; none, it is Polly's. */
  agent?: ChatAgent,
  /** The conversation it goes on from. */
  begun: ChatMsg[] = [],
) {
  const { t } = useTranslation();
  // REQ-2253: the chat works only within the navbar's selected domains; null sends none. They are
  // taken as a turn is sent: where the domain mode could not be read, that failure is the turn's.
  const readViewDomains = useViewDomainsRead();
  return useConversation(
    {
      request: (path, init) =>
        fetch(`${API_BASE}${path}`, {
          ...init,
          headers: { ...init.headers, "x-provisa-role": roleId },
        }),
      acting: () => actingNow(roleId),
      about: () => {
        // An agent has domains of its own, and its person's choice of them; the navbar's are Polly's.
        const viewDomains = agent ? agent.domains() : readViewDomains();
        const domains = viewDomains ? [...viewDomains] : undefined;
        return agent
          ? { agent: agent.name, showing: agent.showing()?.now, values: agent.values?.(), domains }
          : { current_route: currentRoute, domains };
      },
      runClientTool: async (name, input, asks, ask) => {
        // REQ-2436: a tool the turn's inline ask may not run is refused, never run.
        const refused = toolCtx.refuse(name, ask);
        if (refused !== null) return { success: false, message: refused };
        return executeClientTool(name, input, { ...toolCtx, ...asks });
      },
      words: {
        confirmed: t("chatPanel.confirmed"),
        cancelled: t("chatPanel.cancelled"),
        choiceClosed: t("chatPanel.choiceClosed"),
        choiceNone: "(none selected)",
        yes: t("chatPanel.yes"),
        no: t("chatPanel.no"),
      },
      onAsked: () => toolCtx.refusals.asked(),
      onToolResult: onServerToolResult,
      onResults: agent?.onResults,
    },
    begun,
  );
}
