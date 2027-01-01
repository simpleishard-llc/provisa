// Copyright (c) 2026 Kenneth Stott
// Canary: 088b373d-6dd5-42da-bf40-804407e5f53f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The AI Models tab in every shipped language: a language that groups digits with a point (de, es,
// it, nl, pt) once crashed the tab with "Decimal separator can't be same as thousand separator".
// Typing, pasting and saving a number gives the same value in every language.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { act, fireEvent, render, screen, waitFor } from "../test-utils/render";
import i18n, { supportedLngs } from "../i18n";
import { AiModelsTab } from "../components/admin/AiModelsTab";
import type { AiModelsState } from "../api/aiModels";

vi.mock("../lib/notifySuccess", () => ({ notifySuccess: vi.fn() }));
vi.mock("../api/aiModels", () => ({
  fetchAiModels: vi.fn(),
  fetchVendorModels: vi.fn(),
  fetchModelLimits: vi.fn(),
  setAiModels: vi.fn(),
  LLM_VENDORS: ["anthropic", "openai"],
  JEV_KEY: "jev",
}));

import { fetchAiModels, fetchModelLimits, fetchVendorModels, setAiModels } from "../api/aiModels";
const mockFetch = vi.mocked(fetchAiModels);
const mockLimits = vi.mocked(fetchModelLimits);
const mockVendorModels = vi.mocked(fetchVendorModels);
const mockSet = vi.mocked(setAiModels);

const OPUS = {
  vendor: "anthropic",
  model: "claude-opus-4-6",
  input_tokens: 1000000,
  output_tokens: 128000,
  source: "known" as const,
  base_input_tokens: 1000000,
  base_output_tokens: 128000,
  base_source: "known" as const,
};

function state(): AiModelsState {
  return {
    ai_models: {
      table_description: "",
      column_description: "",
      relationship_inference: "",
      sql_generation: "claude-opus-4-6",
      table_selection: "",
      mcp_chat: "",
      glossary_term_finding: "",
      library_pdf_structure: "",
    },
    vector_models: [
      {
        id: "text-embedding-3-small",
        provider: "openai",
        dimensions: 1536,
        api_key_env: null,
        base_url: null,
        enabled: true,
        version: null,
        batch_texts: 20000,
        batch_tokens: null,
        concurrent_requests: 4,
        price_per_million_tokens: 0.02,
      },
    ],
    ai_endpoints: [],
    model_limits: { anthropic: { "claude-opus-4-6": OPUS } },
    nl: { rate_limit: 60 },
    library: { pdf_structure_by_model: false },
    api_keys_set: { anthropic: false },
    deployment_keys: true,
    restart_required_note: "",
  };
}

/** ``n`` written as ``language`` writes it, with ``digits`` fraction digits. */
function written(language: string, n: number, digits = 0): string {
  return new Intl.NumberFormat(language, {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  }).format(n);
}

describe.each([...supportedLngs])("AiModelsTab in %s", (language) => {
  beforeEach(async () => {
    mockFetch.mockReset();
    mockFetch.mockResolvedValue(state());
    mockSet.mockReset();
    mockSet.mockResolvedValue({ success: true, updated: [], restart_required: false });
    mockVendorModels.mockReset();
    mockVendorModels.mockResolvedValue([]);
    mockLimits.mockReset();
    mockLimits.mockResolvedValue(OPUS);
    await act(async () => void (await i18n.changeLanguage(language)));
  });

  afterEach(async () => {
    await act(async () => void (await i18n.changeLanguage("en")));
  });

  it("shows a model's limits and a vector model's figures as the language writes them", async () => {
    render(<AiModelsTab />);

    const input = await screen.findByTestId("ai-model-sql_generation-input-limit");
    expect(input).toHaveValue(written(language, 1000000));
    expect(screen.getByTestId("ai-model-sql_generation-output-limit")).toHaveValue(
      written(language, 128000),
    );
    expect(screen.getByTestId("ai-models-vector-0-batch-texts")).toHaveValue(
      written(language, 20000),
    );
    expect(screen.getByTestId("ai-models-vector-0-price")).toHaveValue(
      `$${written(language, 0.02, 2)}`,
    );
  });

  /** Saves the tab and returns what it sent. */
  async function saved() {
    fireEvent.click(screen.getByTestId("ai-models-save"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    return mockSet.mock.calls[0][0];
  }

  it("saves figures typed key by key, separators included, as the same numbers", async () => {
    const user = userEvent.setup();
    render(<AiModelsTab />);

    const input = await screen.findByTestId("ai-model-sql_generation-input-limit");
    await user.clear(input);
    await user.type(input, written(language, 500000));
    expect(input).toHaveValue(written(language, 500000));
    const price = screen.getByTestId("ai-models-vector-0-price");
    await user.clear(price);
    await user.type(price, written(language, 12345.5, 1));
    expect(price).toHaveValue(`$${written(language, 12345.5, 1)}`);

    const sent = await saved();
    expect(sent.model_limits).toEqual({
      anthropic: { "claude-opus-4-6": { input_tokens: 500000, output_tokens: 128000 } },
    });
    expect(sent.vector_models?.[0].price_per_million_tokens).toBe(12345.5);
  });

  it("saves a small price typed key by key, its zeros after the decimal kept", async () => {
    const user = userEvent.setup();
    render(<AiModelsTab />);

    const price = await screen.findByTestId("ai-models-vector-0-price");
    await user.clear(price);
    await user.type(price, written(language, 0.05, 2));
    expect(price).toHaveValue(`$${written(language, 0.05, 2)}`);

    expect((await saved()).vector_models?.[0].price_per_million_tokens).toBe(0.05);
  });

  it("saves pasted figures as the same numbers", async () => {
    const user = userEvent.setup();
    render(<AiModelsTab />);

    const texts = await screen.findByTestId("ai-models-vector-0-batch-texts");
    await user.clear(texts);
    await user.paste(written(language, 32000));
    expect(texts).toHaveValue(written(language, 32000));
    const price = screen.getByTestId("ai-models-vector-0-price");
    await user.clear(price);
    await user.paste(written(language, 12345.5, 1));
    expect(price).toHaveValue(`$${written(language, 12345.5, 1)}`);

    expect((await saved()).vector_models?.[0]).toMatchObject({
      batch_texts: 32000,
      price_per_million_tokens: 12345.5,
    });
  });

  it("saves a limit and a price set whole as the same numbers", async () => {
    render(<AiModelsTab />);

    const input = await screen.findByTestId("ai-model-sql_generation-input-limit");
    fireEvent.change(input, { target: { value: written(language, 500000) } });
    fireEvent.change(screen.getByTestId("ai-models-vector-0-batch-texts"), {
      target: { value: written(language, 32000) },
    });
    fireEvent.change(screen.getByTestId("ai-models-vector-0-price"), {
      target: { value: `$${written(language, 12345.5, 1)}` },
    });
    fireEvent.click(screen.getByTestId("ai-models-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    const sent = mockSet.mock.calls[0][0];
    expect(sent.model_limits).toEqual({
      anthropic: { "claude-opus-4-6": { input_tokens: 500000, output_tokens: 128000 } },
    });
    expect(sent.vector_models?.[0]).toMatchObject({
      batch_texts: 32000,
      price_per_million_tokens: 12345.5,
    });
  });
});
