// Copyright (c) 2026 Kenneth Stott
// Canary: 9c6d4487-b881-4f15-b783-0d0d5d426ed9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282: PUT /admin/config answers what each table the upload registered first proposes for its
// text, and the configuration file section lists it as the import page does.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";

vi.mock("../../../api/admin", async (orig) => ({
  ...(await orig<typeof import("../../../api/admin")>()),
  fetchSettings: vi.fn(),
  fetchConfigDiff: vi.fn(),
}));
// The diff is a code editor; the section only needs the edited text it hands back.
vi.mock("../ConfigDiffView", () => ({
  ConfigDiffView: ({ onCurrentChange }: { onCurrentChange: (yaml: string) => void }) => (
    <button onClick={() => onCurrentChange("tables: [edited]")}>edit</button>
  ),
}));

import { fetchConfigDiff, fetchSettings, type PlatformSettings } from "../../../api/admin";
import { ConfigFileSection } from "../settingsCards";

const tickets = {
  source_id: "pg1",
  schema_name: "public",
  table_name: "tickets",
  proposal: {
    status: "sampled",
    error: null,
    columns: [
      {
        name: "notes",
        prose: true,
        ticked: true,
        reason: "prose",
        values: 30,
        words: 12,
        different: 0.97,
        found: null,
      },
    ],
    key: ["id"],
    suggested_key: null,
    updates_followed: false,
    suggested_timestamp: null,
  },
};
const applied = (text_proposals: unknown[]) => ({
  success: true,
  message: "Config uploaded and applied",
  text_proposals,
});

const put = vi.fn();
const answer = (body: unknown) => put.mockResolvedValueOnce(Response.json(body));

async function pickFile() {
  await screen.findByTestId("config-file-section");
  const input = document.querySelector('input[type="file"]') as HTMLInputElement;
  const file = new File(["tables: []"], "provisa.yaml", { type: "application/yaml" });
  Object.defineProperty(input, "files", { value: [file], configurable: true });
  fireEvent.change(input);
}

describe("the proposals of a configuration upload", () => {
  beforeEach(() => {
    put.mockReset();
    vi.stubGlobal("fetch", put);
    vi.mocked(fetchSettings).mockResolvedValue({
      features: { deployment_settings: true, live_config_export: true },
    } as PlatformSettings);
    vi.mocked(fetchConfigDiff).mockResolvedValue({ original: "a: 1", current: "a: 2" });
  });
  afterEach(() => vi.unstubAllGlobals());

  const expectTickets = async () => {
    const list = await screen.findByTestId("import-text-proposals-list");
    const row = within(list).getByTestId("import-text-proposal-pg1.public.tickets");
    expect(within(row).getByText("notes")).toBeInTheDocument();
    expect(
      within(row).getByText("12 words on average, 97% of its values differ"),
    ).toBeInTheDocument();
  };

  it("are listed after a file is uploaded", async () => {
    answer(applied([tickets]));
    render(<ConfigFileSection />);
    await pickFile();
    await expectTickets();
    expect(put).toHaveBeenCalledWith(
      expect.stringContaining("/admin/config"),
      expect.objectContaining({ method: "PUT", body: "tables: []" }),
    );
  });

  it("are listed after the edited configuration is applied", async () => {
    answer(applied([tickets]));
    render(<ConfigFileSection />);
    fireEvent.click(await screen.findByRole("button", { name: "View / Diff" }));
    fireEvent.click(await screen.findByRole("button", { name: "edit" }));
    fireEvent.click(screen.getByRole("button", { name: "Apply Revised" }));
    await expectTickets();
    expect(put.mock.calls[0][1].body).toBe("tables: [edited]");
  });

  it("are not listed when the upload registered no table first", async () => {
    answer(applied([]));
    render(<ConfigFileSection />);
    await pickFile();
    expect(await screen.findByText("Config uploaded and applied")).toBeInTheDocument();
    expect(screen.queryByTestId("import-text-proposals")).toBeNull();
  });

  it("of an earlier upload are gone once a later one is refused", async () => {
    answer(applied([tickets]));
    render(<ConfigFileSection />);
    await pickFile();
    await expectTickets();
    answer({ success: false, message: "the include cannot be read" });
    await pickFile();
    expect(await screen.findByText("the include cannot be read")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByTestId("import-text-proposals")).toBeNull());
  });
});
