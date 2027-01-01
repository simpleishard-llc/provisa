// Copyright (c) 2026 Kenneth Stott
// Canary: ab4a5d7a-5969-4ada-b866-0bdc2583083e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// @provisa/agent-react (REQ-2468): an agent of Provisa's in a React application. AgentChat draws the
// whole chat; useAgentChat holds the conversation and draws nothing. The rest is what Provisa's own
// chat is made of, and the format they speak (docs/embedded-agents.md).

export { AgentChat, type AgentChatProps } from "./AgentChat.js";
export {
  useAgentChat,
  type AgentAccess,
  type AgentChatOptions,
  type AgentChatSession,
  type OfferedAgent,
} from "./useAgentChat.js";
export { DEFAULT_LABELS, type AgentChatLabels } from "./labels.js";
export { TemplateView, type TemplateViewProps } from "./TemplateView.js";
export type { GetToken, ProvisaAddress } from "./transport.js";
export * from "./format.js";
export * from "./useConversation.js";
export {
  ANSWER_LIMIT,
  answered,
  askChoice,
  changeTitle,
  type ChoiceAnswer,
  type ChoiceMode,
  type ClientToolResult,
  type ConfirmRequest,
  type PresentChoiceRequest,
} from "./clientTools.js";
export { usePersonRequests, type AnswerWords, type PersonAsks } from "./usePersonRequests.js";
export { useQueue } from "./useQueue.js";
