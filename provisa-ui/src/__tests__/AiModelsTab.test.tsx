// Copyright (c) 2026 Kenneth Stott
// Canary: 67464879-2052-4866-ba5b-572ab38c24a3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, fireEvent, within } from "../test-utils/render";
import { AiModelsTab } from "../components/admin/AiModelsTab";

const toast = vi.hoisted(() => ({ notifySuccess: vi.fn() }));
vi.mock("../lib/notifySuccess", () => toast);
import type { AiModelsState } from "../api/aiModels";

vi.mock("../api/aiModels", () => ({
  fetchAiModels: vi.fn(),
  fetchVendorModels: vi.fn(),
  fetchModelLimits: vi.fn(),
  setAiModels: vi.fn(),
  LLM_VENDORS: [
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
  ],
  JEV_KEY: "jev",
}));

import { fetchAiModels, fetchModelLimits, fetchVendorModels, setAiModels } from "../api/aiModels";
import type { ModelLimits } from "../api/aiModels";
const mockFetch = vi.mocked(fetchAiModels);
const mockLimits = vi.mocked(fetchModelLimits);
const mockVendorModels = vi.mocked(fetchVendorModels);
const mockSet = vi.mocked(setAiModels);

// REQ-464: a model's limits as the server describes them.
function limits(
  vendor: string,
  model: string,
  input: number,
  output: number,
  source: ModelLimits["source"],
  base: [number, number, "known" | "default"] = [
    input,
    output,
    source === "default" ? "default" : "known",
  ],
): ModelLimits {
  return {
    vendor,
    model,
    input_tokens: input,
    output_tokens: output,
    source,
    base_input_tokens: base[0],
    base_output_tokens: base[1],
    base_source: base[2],
  };
}

const KNOWN_LIMITS: AiModelsState["model_limits"] = {
  anthropic: {
    "claude-haiku-4-5-20251001": limits(
      "anthropic",
      "claude-haiku-4-5-20251001",
      200000,
      64000,
      "known",
    ),
    "claude-opus-4-6": limits("anthropic", "claude-opus-4-6", 1000000, 128000, "known"),
    "claude-opus-4-8": limits("anthropic", "claude-opus-4-8", 1000000, 128000, "known"),
  },
};

function state(overrides: Partial<AiModelsState> = {}): AiModelsState {
  return {
    ai_models: {
      table_description: "claude-haiku-4-5-20251001",
      column_description: "claude-haiku-4-5-20251001",
      relationship_inference: "claude-haiku-4-5-20251001",
      sql_generation: "claude-opus-4-6",
      table_selection: "claude-haiku-4-5-20251001",
      mcp_chat: "claude-opus-4-8",
      glossary_term_finding: "",
      library_pdf_structure: "",
    },
    vector_models: [
      {
        id: "text-embedding-3-small",
        provider: "openai",
        dimensions: 1536,
        api_key_env: "OPENAI_API_KEY",
        base_url: null,
        enabled: true,
        version: null,
        batch_texts: null,
        batch_tokens: null,
        concurrent_requests: 4,
        price_per_million_tokens: null,
      },
    ],
    ai_endpoints: [],
    model_limits: KNOWN_LIMITS,
    nl: { rate_limit: 60 },
    library: { pdf_structure_by_model: false },
    api_keys_set: { anthropic: false },
    deployment_keys: true,
    restart_required_note: "AI model settings take effect after a service restart.",
    ...overrides,
  };
}

describe("AiModelsTab", () => {
  beforeEach(() => {
    mockFetch.mockReset();
    mockSet.mockReset();
    toast.notifySuccess.mockReset();
    mockVendorModels.mockReset();
    mockVendorModels.mockResolvedValue([]);
    mockLimits.mockReset();
    mockLimits.mockImplementation(async (vendor, model) =>
      limits(vendor, model, 32000, 4096, "default"),
    );
  });

  it("renders the model-role fields with loaded values", async () => {
    mockFetch.mockResolvedValue(state());
    render(<AiModelsTab />);

    await waitFor(() => expect(screen.getByTestId("ai-model-sql_generation")).toBeInTheDocument());
    expect(screen.getByTestId("ai-model-sql_generation")).toHaveValue("claude-opus-4-6");
    expect(screen.getByTestId("ai-model-table_description")).toHaveValue(
      "claude-haiku-4-5-20251001",
    );
  });

  it("saves edited values via setAiModels", async () => {
    mockFetch.mockResolvedValue(state());
    mockSet.mockResolvedValue({
      success: true,
      updated: ["ai_models.sql_generation"],
      restart_required: true,
    });
    render(<AiModelsTab />);

    await waitFor(() => expect(screen.getByTestId("ai-model-sql_generation")).toBeInTheDocument());

    fireEvent.change(screen.getByTestId("ai-model-sql_generation"), {
      target: { value: "claude-opus-4-8" },
    });
    fireEvent.click(screen.getByTestId("ai-models-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    const arg = mockSet.mock.calls[0][0];
    expect(arg.ai_models?.sql_generation).toBe("claude-opus-4-8");
    expect(arg.nl).toEqual({ rate_limit: 60 });
    expect(arg.vector_models?.[0].id).toBe("text-embedding-3-small");
    // REQ-2386: a save that needs a restart says so inline, as a warning, and is not a toast.
    expect(await screen.findByText("Saved. Restart the service to apply.")).toBeInTheDocument();
    expect(toast.notifySuccess).not.toHaveBeenCalled();
  });

  // REQ-2389 (amended 2026-12-19): the org setting that lets the model named for reading PDFs
  // read the structure of the PDFs the rules find none in.
  it("shows the PDF-reading model with its setting, and saves the setting turned on", async () => {
    mockFetch.mockResolvedValue(state());
    mockSet.mockResolvedValue({ success: true, updated: [], restart_required: false });
    render(<AiModelsTab />);

    const setting = await screen.findByTestId("ai-models-library-pdf-structure");
    expect(screen.getByTestId("ai-model-library_pdf_structure")).toHaveValue("");
    expect(setting).not.toBeChecked();
    fireEvent.click(setting);
    fireEvent.click(screen.getByTestId("ai-models-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet.mock.calls[0][0].library).toEqual({ pdf_structure_by_model: true });
  });

  it("saves a vector model's stated version", async () => {
    // REQ-2002: the version recorded with every use of the model, where its provider reports none.
    mockFetch.mockResolvedValue(state());
    mockSet.mockResolvedValue({
      success: true,
      updated: ["vector_models"],
      restart_required: true,
    });
    render(<AiModelsTab />);

    const version = await screen.findByRole("textbox", { name: "Version" });
    fireEvent.change(version, { target: { value: "2024-01" } });
    fireEvent.click(screen.getByTestId("ai-models-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet.mock.calls[0][0].vector_models?.[0].version).toBe("2024-01");
  });

  it("saves what one request to a vector model may hold and how many run at a time", async () => {
    // REQ-2282: an empty limit is the service's own (null).
    mockFetch.mockResolvedValue(state());
    mockSet.mockResolvedValue({
      success: true,
      updated: ["vector_models"],
      restart_required: false,
    });
    render(<AiModelsTab />);

    const texts = await screen.findByRole("textbox", { name: "Texts per request" });
    expect(texts).toHaveValue("");
    expect(texts).toHaveAttribute("placeholder", "service limit");
    const atOnce = screen.getByRole("textbox", { name: "Requests at a time" });
    expect(atOnce).toHaveValue("4");
    fireEvent.change(texts, { target: { value: "32" } });
    fireEvent.change(atOnce, { target: { value: "8" } });
    fireEvent.click(screen.getByTestId("ai-models-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet.mock.calls[0][0].vector_models?.[0]).toMatchObject({
      batch_texts: 32,
      batch_tokens: null,
      concurrent_requests: 8,
    });
  });

  it("saves a vector model's price, and none when it is cleared", async () => {
    // REQ-2282 (ESTIMATE): the price the registration form costs a first run at; none, no cost.
    mockFetch.mockResolvedValue(state());
    mockSet.mockResolvedValue({
      success: true,
      updated: ["vector_models"],
      restart_required: false,
    });
    render(<AiModelsTab />);

    const price = await screen.findByRole("textbox", { name: "Price (USD per million tokens)" });
    expect(price).toHaveValue("");
    expect(price).toHaveAttribute("placeholder", "none");
    fireEvent.change(price, { target: { value: "$0.02" } });
    fireEvent.click(screen.getByTestId("ai-models-save"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet.mock.calls[0][0].vector_models?.[0].price_per_million_tokens).toBe(0.02);

    fireEvent.change(price, { target: { value: "" } });
    fireEvent.click(screen.getByTestId("ai-models-save"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(2));
    expect(mockSet.mock.calls[1][0].vector_models?.[0].price_per_million_tokens).toBeNull();
  });

  it("changing a role vendor away from anthropic saves the full vendor/model object", async () => {
    mockFetch.mockResolvedValue(state());
    mockSet.mockResolvedValue({
      success: true,
      updated: ["ai_models.table_selection"],
      restart_required: true,
    });
    render(<AiModelsTab />);

    await waitFor(() =>
      expect(screen.getByTestId("ai-model-table_selection-vendor")).toBeInTheDocument(),
    );

    fireEvent.change(screen.getByTestId("ai-model-table_selection-vendor"), {
      target: { value: "ollama" },
    });
    fireEvent.change(screen.getByTestId("ai-model-table_selection"), {
      target: { value: "llama3" },
    });
    fireEvent.click(screen.getByTestId("ai-models-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    const arg = mockSet.mock.calls[0][0];
    expect(arg.ai_models?.table_selection).toEqual({ vendor: "ollama", model: "llama3" });
    // Untouched roles still round-trip as plain strings.
    expect(arg.ai_models?.sql_generation).toBe("claude-opus-4-6");
  });

  it('shows "no key set" status and omits api_keys when the field is untouched', async () => {
    mockFetch.mockResolvedValue(state({ api_keys_set: { anthropic: false } }));
    mockSet.mockResolvedValue({ success: true, updated: [], restart_required: false });
    render(<AiModelsTab />);

    await waitFor(() =>
      expect(screen.getByTestId("ai-models-anthropic-key-status")).toBeInTheDocument(),
    );
    expect(screen.getByTestId("ai-models-anthropic-key-status")).toHaveTextContent("No key set");
    expect(screen.queryByTestId("ai-models-anthropic-key-clear")).not.toBeInTheDocument();

    fireEvent.click(screen.getByTestId("ai-models-save"));
    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet.mock.calls[0][0].api_keys).toBeUndefined();
    // REQ-2386: a save that needs no restart is confirmed by a toast, not inline text.
    await waitFor(() => expect(toast.notifySuccess).toHaveBeenCalledWith("Saved."));
    expect(screen.queryByText("Saved.")).toBeNull();
  });

  it("says the deployment default is used only where the deployment's keys are", async () => {
    mockFetch.mockResolvedValue(state({ api_keys_set: { anthropic: false, jev: false } }));
    const { unmount } = render(<AiModelsTab />);
    await waitFor(() =>
      expect(screen.getByTestId("ai-models-anthropic-key-status")).toHaveTextContent(
        "No key set. Using the deployment default.",
      ),
    );
    expect(screen.getByTestId("ai-models-keys-panel")).toHaveTextContent(
      "the deployment's default key is used",
    );
    unmount();

    // A server of many organizations: a vendor with no key set is not called (REQ-1395).
    mockFetch.mockResolvedValue(
      state({ api_keys_set: { anthropic: false, jev: false }, deployment_keys: false }),
    );
    render(<AiModelsTab />);
    await waitFor(() =>
      expect(screen.getByTestId("ai-models-anthropic-key-status")).toBeInTheDocument(),
    );
    expect(screen.getByTestId("ai-models-anthropic-key-status").textContent).toBe("No key set.");
    expect(screen.getByTestId("ai-models-jev-key-status").textContent).toBe("No key set.");
    expect(screen.getByTestId("ai-models-keys-panel")).toHaveTextContent(
      "A vendor with no key set is not used.",
    );
    expect(screen.getByTestId("ai-models-keys-panel")).not.toHaveTextContent("deployment");
    expect(screen.getByTestId("ai-models-jev-panel")).not.toHaveTextContent("deployment");
  });

  it("sends api_keys.anthropic when a new key is entered", async () => {
    mockFetch.mockResolvedValue(state({ api_keys_set: { anthropic: false } }));
    mockSet.mockResolvedValue({
      success: true,
      updated: ["api_keys.anthropic"],
      restart_required: false,
    });
    render(<AiModelsTab />);

    await waitFor(() =>
      expect(screen.getByTestId("ai-models-anthropic-key-input")).toBeInTheDocument(),
    );
    fireEvent.change(screen.getByTestId("ai-models-anthropic-key-input"), {
      target: { value: "sk-ant-new-key" },
    });
    fireEvent.click(screen.getByTestId("ai-models-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet.mock.calls[0][0].api_keys?.anthropic).toBe("sk-ant-new-key");
  });

  it('shows "key is set" status with a clear option, and clearing sends an empty key', async () => {
    mockFetch.mockResolvedValue(state({ api_keys_set: { anthropic: true } }));
    mockSet.mockResolvedValue({
      success: true,
      updated: ["api_keys.anthropic"],
      restart_required: false,
    });
    render(<AiModelsTab />);

    await waitFor(() =>
      expect(screen.getByTestId("ai-models-anthropic-key-status")).toBeInTheDocument(),
    );
    expect(screen.getByTestId("ai-models-anthropic-key-status")).toHaveTextContent("Key is set");

    fireEvent.click(screen.getByTestId("ai-models-anthropic-key-clear"));
    fireEvent.click(screen.getByTestId("ai-models-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet.mock.calls[0][0].api_keys?.anthropic).toBe("");
  });

  it("sends api_keys.jev when a Jev key is entered", async () => {
    mockFetch.mockResolvedValue(state({ api_keys_set: { anthropic: false, jev: false } }));
    mockSet.mockResolvedValue({
      success: true,
      updated: ["api_keys.jev"],
      restart_required: false,
    });
    render(<AiModelsTab />);

    await waitFor(() => expect(screen.getByTestId("ai-models-jev-key-input")).toBeInTheDocument());
    expect(screen.getByTestId("ai-models-jev-key-status")).toHaveTextContent("No key set");
    fireEvent.change(screen.getByTestId("ai-models-jev-key-input"), {
      target: { value: "ts_org_key" },
    });
    fireEvent.click(screen.getByTestId("ai-models-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet.mock.calls[0][0].api_keys?.jev).toBe("ts_org_key");
  });

  it("shows Jev key-set status with a clear option, and clearing sends an empty key", async () => {
    mockFetch.mockResolvedValue(state({ api_keys_set: { anthropic: false, jev: true } }));
    mockSet.mockResolvedValue({
      success: true,
      updated: ["api_keys.jev"],
      restart_required: false,
    });
    render(<AiModelsTab />);

    await waitFor(() => expect(screen.getByTestId("ai-models-jev-key-status")).toBeInTheDocument());
    expect(screen.getByTestId("ai-models-jev-key-status")).toHaveTextContent("Key is set");

    fireEvent.click(screen.getByTestId("ai-models-jev-key-clear"));
    fireEvent.click(screen.getByTestId("ai-models-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet.mock.calls[0][0].api_keys?.jev).toBe("");
  });

  it("offers the vendor's live model list as the model field's options, once per vendor", async () => {
    mockFetch.mockResolvedValue(state());
    mockVendorModels.mockResolvedValue(["claude-haiku-4-5-20251001", "claude-opus-4-6"]);
    render(<AiModelsTab />);

    await waitFor(() => expect(mockVendorModels).toHaveBeenCalledWith("anthropic"));
    // All five roles name anthropic, so its catalog is fetched once, not five times.
    expect(mockVendorModels).toHaveBeenCalledTimes(1);

    // Mantine filters the dropdown by the current input value, so clear it before opening.
    const input = screen.getByTestId("ai-model-sql_generation");
    fireEvent.change(input, { target: { value: "" } });
    fireEvent.click(input);
    // floating-ui hides the detached dropdown in jsdom (all rects are 0), so scope by the
    // input's aria-controls listbox and query with hidden: true.
    await waitFor(() => {
      if (!input.getAttribute("aria-controls")) throw new Error("dropdown not open");
    });
    const listbox = document.getElementById(input.getAttribute("aria-controls") as string);
    expect(
      within(listbox as HTMLElement)
        .getAllByRole("option", { hidden: true })
        .map((o) => o.textContent),
    ).toEqual(["claude-haiku-4-5-20251001", "claude-opus-4-6"]);
  });

  it("switching a role vendor loads that vendor's catalog", async () => {
    mockFetch.mockResolvedValue(state());
    mockVendorModels.mockResolvedValue([]);
    render(<AiModelsTab />);

    await waitFor(() => expect(mockVendorModels).toHaveBeenCalledWith("anthropic"));
    fireEvent.change(screen.getByTestId("ai-model-table_selection-vendor"), {
      target: { value: "openai" },
    });
    await waitFor(() => expect(mockVendorModels).toHaveBeenCalledWith("openai"));
  });

  it("a vendor whose listing fails leaves the model field typeable and states why", async () => {
    mockFetch.mockResolvedValue(state());
    mockVendorModels.mockRejectedValue(
      new Error("set an API key for anthropic to list its models"),
    );
    render(<AiModelsTab />);

    // One note under each of the eight tasks' model fields (REQ-2389 added reading PDFs).
    await waitFor(() => expect(screen.getAllByText(/set an API key for anthropic/).length).toBe(8));
    fireEvent.change(screen.getByTestId("ai-model-sql_generation"), {
      target: { value: "some-custom-model" },
    });
    expect(screen.getByTestId("ai-model-sql_generation")).toHaveValue("some-custom-model");
  });

  describe("model limits", () => {
    it("prefills each assigned model's published limits", async () => {
      mockFetch.mockResolvedValue(state());
      render(<AiModelsTab />);

      const input = await screen.findByTestId("ai-model-sql_generation-input-limit");
      expect(input).toHaveValue("1,000,000");
      expect(screen.getByTestId("ai-model-sql_generation-output-limit")).toHaveValue("128,000");
      expect(screen.getByTestId("ai-model-table_selection-input-limit")).toHaveValue("200,000");
      expect(screen.getByTestId("ai-model-table_selection-output-limit")).toHaveValue("64,000");
      expect(screen.queryByText(/no published figure is known/)).not.toBeInTheDocument();
      // A task with no model shows no limits.
      expect(screen.queryByTestId("ai-model-glossary_term_finding-input-limit")).toBeNull();
    });

    it("marks the default pair of a model with no published figure", async () => {
      mockFetch.mockResolvedValue(
        state({
          ai_models: {
            ...state().ai_models,
            sql_generation: { vendor: "ollama", model: "llama3:8b" },
          },
          model_limits: {
            ...KNOWN_LIMITS,
            ollama: { "llama3:8b": limits("ollama", "llama3:8b", 32000, 4096, "default") },
          },
        }),
      );
      render(<AiModelsTab />);

      const input = await screen.findByTestId("ai-model-sql_generation-input-limit");
      expect(input).toHaveValue("32,000");
      expect(screen.getByTestId("ai-model-sql_generation-output-limit")).toHaveValue("4,096");
      expect(
        screen.getAllByText("Default: no published figure is known for this model."),
      ).toHaveLength(1);
    });

    it("saves an edited limit as the org's own figures for that model", async () => {
      mockFetch.mockResolvedValue(state());
      mockSet.mockResolvedValue({ success: true, updated: [], restart_required: false });
      render(<AiModelsTab />);

      const input = await screen.findByTestId("ai-model-sql_generation-input-limit");
      fireEvent.change(input, { target: { value: "500000" } });
      expect(screen.getByTestId("ai-model-sql_generation-limits-reset")).toHaveTextContent(
        "Use published limits",
      );
      fireEvent.click(screen.getByTestId("ai-models-save"));

      await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
      expect(mockSet.mock.calls[0][0].model_limits).toEqual({
        anthropic: { "claude-opus-4-6": { input_tokens: 500000, output_tokens: 128000 } },
      });
    });

    it("refuses to save an emptied limit and says which model", async () => {
      mockFetch.mockResolvedValue(state());
      render(<AiModelsTab />);

      const output = await screen.findByTestId("ai-model-sql_generation-output-limit");
      fireEvent.change(output, { target: { value: "" } });
      fireEvent.click(screen.getByTestId("ai-models-save"));

      expect(
        await screen.findByText(
          "Enter both limits for claude-opus-4-6 as whole numbers above zero.",
        ),
      ).toBeInTheDocument();
      expect(mockSet).not.toHaveBeenCalled();
    });

    it("returns an overridden model to its published limits", async () => {
      mockFetch.mockResolvedValue(
        state({
          model_limits: {
            anthropic: {
              ...KNOWN_LIMITS.anthropic,
              "claude-opus-4-6": limits("anthropic", "claude-opus-4-6", 50000, 2000, "override", [
                1000000,
                128000,
                "known",
              ]),
            },
          },
        }),
      );
      mockSet.mockResolvedValue({ success: true, updated: [], restart_required: false });
      render(<AiModelsTab />);

      const input = await screen.findByTestId("ai-model-sql_generation-input-limit");
      expect(input).toHaveValue("50,000");
      fireEvent.click(screen.getByTestId("ai-model-sql_generation-limits-reset"));
      expect(input).toHaveValue("1,000,000");
      expect(screen.getByTestId("ai-model-sql_generation-output-limit")).toHaveValue("128,000");
      expect(screen.queryByTestId("ai-model-sql_generation-limits-reset")).toBeNull();
      fireEvent.click(screen.getByTestId("ai-models-save"));

      await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
      expect(mockSet.mock.calls[0][0].model_limits).toEqual({
        anthropic: { "claude-opus-4-6": null },
      });
    });

    it("an overridden unknown model returns to the default pair", async () => {
      mockFetch.mockResolvedValue(
        state({
          ai_models: {
            ...state().ai_models,
            sql_generation: { vendor: "ollama", model: "llama3:8b" },
          },
          model_limits: {
            ...KNOWN_LIMITS,
            ollama: {
              "llama3:8b": limits("ollama", "llama3:8b", 8192, 2048, "override", [
                32000,
                4096,
                "default",
              ]),
            },
          },
        }),
      );
      render(<AiModelsTab />);

      const reset = await screen.findByTestId("ai-model-sql_generation-limits-reset");
      expect(reset).toHaveTextContent("Use default limits");
      fireEvent.click(reset);
      expect(screen.getByTestId("ai-model-sql_generation-input-limit")).toHaveValue("32,000");
      expect(
        screen.getByText("Default: no published figure is known for this model."),
      ).toBeInTheDocument();
    });

    it("looks up the limits of a model newly given to a task", async () => {
      mockFetch.mockResolvedValue(state());
      mockLimits.mockResolvedValue(limits("openai", "gpt-4.1", 1047576, 32768, "known"));
      render(<AiModelsTab />);

      await screen.findByTestId("ai-model-sql_generation-input-limit");
      fireEvent.change(screen.getByTestId("ai-model-sql_generation-vendor"), {
        target: { value: "openai" },
      });
      fireEvent.change(screen.getByTestId("ai-model-sql_generation"), {
        target: { value: "gpt-4.1" },
      });

      await waitFor(() =>
        expect(screen.getByTestId("ai-model-sql_generation-input-limit")).toHaveValue("1,047,576"),
      );
      expect(mockLimits).toHaveBeenCalledWith("openai", "gpt-4.1");
      expect(mockLimits).not.toHaveBeenCalledWith("anthropic", "claude-opus-4-6");
    });
  });
});
