// Copyright (c) 2026 Kenneth Stott
// Canary: 30a28c4f-0e34-48da-aaaf-affdaffbe903
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { requestFailed } from "../i18n/serverMessage";

const API_BASE = import.meta.env.VITE_API_BASE || "";

// --- AI models / vector models / NL rate limit (REQ-464, REQ-419, REQ-500, REQ-370) ---

/** The model-role assignments. Each value is a model-name string (full dict form is
 *  returned verbatim by the API but edited as a string in the UI). */
export interface AiModelAssignments {
  table_description: string | Record<string, unknown>;
  column_description: string | Record<string, unknown>;
  relationship_inference: string | Record<string, unknown>;
  sql_generation: string | Record<string, unknown>;
  table_selection: string | Record<string, unknown>;
  // REQ-1794: the model behind the right-hand chat assistant panel (provisa/api/mcp/chat.py).
  mcp_chat: string | Record<string, unknown>;
  // REQ-2179: the model a document scan asks; it has no default, and a scan is refused until set.
  glossary_term_finding: string | Record<string, unknown>;
  // REQ-2389: the model that reads an unstructured PDF's layout into its reading profile, while
  // the library setting below is on; no default, and with none set the rules read the PDF.
  library_pdf_structure: string | Record<string, unknown>;
}

// REQ-2389: whether the model named for library_pdf_structure reads the structure of the PDFs
// the rules find none in.
export interface LibraryModelSetting {
  pdf_structure_by_model: boolean;
}

export interface VectorModel {
  id: string;
  provider: string;
  dimensions: number;
  api_key_env: string | null;
  base_url: string | null;
  enabled: boolean;
  // REQ-2002: the model's version as the operator states it; a provider that reports one
  // (Ollama, a local HuggingFace model) gives that instead in every audit record.
  version: string | null;
  // REQ-2282: the most texts and tokens one request to the model's service may hold (null: the
  // provider's own limit), and how many requests run at a time.
  batch_texts: number | null;
  batch_tokens: number | null;
  concurrent_requests: number;
  // REQ-2282 (ESTIMATE): USD a million input tokens (null: no price, and the registration form
  // shows no cost).
  price_per_million_tokens: number | null;
}

// REQ-1790: a custom LLM endpoint reached over the OpenAI or Anthropic wire protocol — lets a
// role assignment's `vendor` name a self-hosted or third-party gateway (LiteLLM, OpenRouter, an
// internal proxy) that isn't one of LLM_VENDORS.
export interface AiEndpoint {
  id: string;
  style: "openai" | "anthropic";
  base_url: string;
  api_key_env: string | null;
  enabled: boolean;
}

// REQ-1398: aisuite vendors that take a plain api_key — mirrors
// provisa.core.org_secrets.LLM_VENDORS. Any operation's ai_models.<op>.vendor may name one of
// these (or a keyless local vendor like ollama, which needs no entry here).
export const LLM_VENDORS = [
  "anthropic",
  "openai",
  "cohere",
  "groq",
  "mistral",
  "xai",
  "deepseek",
  "together",
  "fireworks",
  "nebius",
  "sambanova",
  "inception",
] as const;
export type LlmVendor = (typeof LLM_VENDORS)[number];

// Jev (TypeSafe AI) is not an aisuite chat vendor — no model assignment, just a credential —
// so it is kept out of LLM_VENDORS but rendered through the same api_keys/api_keys_set map
// (mirrors provisa.core.org_secrets.JEV_SECRET_KEY).
export const JEV_KEY = "jev" as const;

// REQ-464: a model's limits in tokens — the most it reads in one request (input) and the longest
// answer it writes (output) — and where they come from: the org's own figure ("override"), the
// vendor's published one ("known"), or the default pair for a model Provisa has no figure for.
export type ModelLimitsSource = "override" | "known" | "default";

export interface ModelLimits {
  vendor: string;
  model: string;
  input_tokens: number;
  output_tokens: number;
  source: ModelLimitsSource;
  // What clearing an override returns to: the published figure, else the default pair.
  base_input_tokens: number;
  base_output_tokens: number;
  base_source: "known" | "default";
}

/** An org's own limits for one model; null in an update clears them. */
export interface ModelLimitsOverride {
  input_tokens: number;
  output_tokens: number;
}

export interface AiModelsState {
  ai_models: AiModelAssignments;
  // REQ-464: each assigned model's limits, by vendor then model id.
  model_limits: Record<string, Record<string, ModelLimits>>;
  vector_models: VectorModel[];
  ai_endpoints: AiEndpoint[];
  nl: { rate_limit: number | null };
  library: LibraryModelSetting;
  // REQ-1395, REQ-1398: which vendors the org has set its own key for. Keys themselves are
  // never returned.
  api_keys_set: Record<string, boolean>;
  // REQ-1395: whether a vendor with no key set is called with the deployment's own. False on a
  // server of many organizations, where such a vendor is not called.
  deployment_keys: boolean;
  restart_required_note: string;
}

export interface AiModelsUpdate {
  // REQ-1398: a role may be a bare model-name string (vendor implicitly anthropic) or a full
  // {vendor, model, fallback?} object — the same two forms AiModelsState.ai_models accepts.
  ai_models?: Partial<Record<keyof AiModelAssignments, string | Record<string, unknown>>>;
  vector_models?: VectorModel[];
  ai_endpoints?: AiEndpoint[];
  nl?: { rate_limit: number | null };
  library?: LibraryModelSetting;
  // REQ-464: per vendor and model, the org's own limits to set, or null to clear them; a model
  // not named keeps what it has.
  model_limits?: Record<string, Record<string, ModelLimitsOverride | null>>;
  // REQ-1395, REQ-1398: per-vendor keys to set/replace/clear. A non-empty string sets/replaces;
  // an empty string clears; a vendor omitted from the map is left unchanged.
  api_keys?: Record<string, string>;
}

export async function fetchAiModels(): Promise<AiModelsState> {
  const resp = await fetch(`${API_BASE}/admin/ai-models`);
  if (!resp.ok) throw new Error(requestFailed("AI models fetch", resp.status));
  return resp.json();
}

/** The model names a vendor currently serves, read live from the vendor's list-models API
 *  (REQ-1409). Throws when the vendor publishes no such API, has no key set, or rejects the call —
 *  the picker then stays a plain typed field rather than showing an empty list. */
export async function fetchVendorModels(vendor: string): Promise<string[]> {
  const resp = await fetch(
    `${API_BASE}/admin/ai-models/vendors/${encodeURIComponent(vendor)}/models`,
  );
  if (!resp.ok) throw new Error(requestFailed("vendor model listing", resp.status));
  const body: { vendor: string; models: string[] } = await resp.json();
  return body.models;
}

/** One vendor/model's limits, whether or not a task is assigned to it (REQ-464). */
export async function fetchModelLimits(vendor: string, model: string): Promise<ModelLimits> {
  const query = new URLSearchParams({ vendor, model });
  const resp = await fetch(`${API_BASE}/admin/ai-models/limits?${query}`);
  if (!resp.ok) throw new Error(requestFailed("model limits fetch", resp.status));
  return resp.json();
}

export async function setAiModels(
  body: AiModelsUpdate,
): Promise<{ success: boolean; updated: string[]; restart_required: boolean }> {
  const resp = await fetch(`${API_BASE}/admin/ai-models`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!resp.ok) throw new Error(requestFailed("AI models update", resp.status));
  return resp.json();
}
