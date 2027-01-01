// Copyright (c) 2026 Kenneth Stott
// Canary: 5b0e93c7-1a46-4d28-9f31-8c72d05ae4b6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, within, waitFor, fireEvent } from "../test-utils/render";
import { ImportTab } from "../components/admin/ImportTab";
import { TextProposals } from "../components/admin/TextProposals";
import { expectFilterFindsEveryCell } from "../test-utils/listFilter";
import type { ImportPreview, ImportTextProposal } from "../api/importer";
import type { ProseReason } from "../api/admin";

vi.mock("../api/importer", async () => {
  const actual = await vi.importActual<typeof import("../api/importer")>("../api/importer");
  return {
    ...actual,
    previewImport: vi.fn(),
    applyImport: vi.fn(),
    fileToBase64: vi.fn(async () => "Zm9v"),
  };
});

vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useDomains: () => ({
    domains: [{ id: "sales" }, { id: "music" }],
    loading: false,
    refetch: vi.fn(),
  }),
}));

import { previewImport, applyImport } from "../api/importer";
const mockPreview = vi.mocked(previewImport);
const mockApply = vi.mocked(applyImport);

function preview(overrides: Partial<ImportPreview> = {}): ImportPreview {
  return {
    flavor: "hasura_v2",
    config_yaml: "sources:\n  - id: pg1\n",
    warnings: [{ category: "query_collections", message: "not converted", source_path: "" }],
    summary: {
      sources: 1,
      domains: 2,
      tables: 7,
      columns: 42,
      roles: 3,
      relationships: 4,
      rls_rules: 5,
      source_ids: ["pg1"],
      domain_ids: ["default", "sales"],
      role_ids: ["admin", "customer", "anon"],
    },
    discovered_domains: ["public"],
    ...overrides,
  };
}

/** One text column of a sampled table, and why it is ticked or not. */
const column = (
  name: string,
  ticked: boolean,
  reason: ProseReason,
  words: number,
  different: number,
) => ({
  name,
  prose: ticked,
  ticked,
  reason,
  values: 30,
  words,
  different,
  found: null,
});
/** A sampled table's proposal, naming no column. */
const proposal = {
  status: "sampled" as const,
  error: null,
  columns: [],
  key: ["id"],
  suggested_key: null,
  updates_followed: false,
  suggested_timestamp: null,
};

/** Put a file on the hidden input FileButton renders, the way a picker would. */
function pickFile(name = "metadata.yaml") {
  const input = document.querySelector('input[type="file"]') as HTMLInputElement;
  const file = new File(["version: 3"], name, { type: "application/yaml" });
  Object.defineProperty(input, "files", { value: [file], configurable: true });
  fireEvent.change(input);
}

/** Choose what is being migrated from, which the tab asks before the file. */
async function chooseType(name: string) {
  fireEvent.click(screen.getByRole("combobox", { name: "Migration type" }));
  fireEvent.click(await screen.findByRole("option", { name }));
}

describe("ImportTab", () => {
  beforeEach(() => {
    mockPreview.mockReset();
    mockApply.mockReset();
    mockPreview.mockResolvedValue(preview());
    mockApply.mockResolvedValue({ summary: preview().summary, text_proposals: [] });
  });

  // REQ-1483: a migration is from one product, chosen first; the tab lists the ones it converts.
  it("lists the migration types and takes no file until one is chosen", async () => {
    render(<ImportTab />);
    const choose = screen.getByRole("button", { name: "Choose file" });
    expect(choose).toBeDisabled();
    const picker = screen.getByRole("combobox", { name: "Migration type" });
    expect(picker).toHaveValue("");
    // The type comes before the file in reading order.
    expect(picker.compareDocumentPosition(choose)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);

    fireEvent.click(picker);
    const options = await screen.findAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual(["Hasura v2", "Hasura DDN"]);
    fireEvent.click(options[1]);
    expect(screen.getByRole("button", { name: "Choose file" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Convert and preview" })).toBeDisabled();
  });

  it.each([
    ["Hasura v2", "hasura_v2"],
    ["Hasura DDN", "ddn"],
  ])("converts the upload as the chosen type: %s", async (name, flavor) => {
    render(<ImportTab />);
    await chooseType(name);
    pickFile();
    fireEvent.click(screen.getByRole("button", { name: "Convert and preview" }));
    await waitFor(() => expect(mockPreview).toHaveBeenCalledTimes(1));
    expect(mockPreview.mock.calls[0][0].flavor).toBe(flavor);
    expect(await screen.findByText("What this migration produces")).toBeInTheDocument();
  });

  // REQ-1483: the conversion is a guess in places, so what it produced is shown before anything
  // is written — counts, warnings and the config itself.
  it("shows the summary and warnings after converting", async () => {
    render(<ImportTab />);
    await chooseType("Hasura v2");
    pickFile();
    fireEvent.click(screen.getByRole("button", { name: "Convert and preview" }));

    await waitFor(() => expect(screen.getByText("Tables")).toBeInTheDocument());
    expect(screen.getByText("7")).toBeInTheDocument();
    expect(screen.getByText("query_collections")).toBeInTheDocument();
    expect(screen.getByText(/Redo by hand \(1\)/)).toBeInTheDocument();
  });

  // REQ-417: the report says what each object became -- carried as it is, mapped to a better
  // Provisa feature (and why), or left to redo by hand (and what to do).
  it("shows what was carried, what was mapped and why, and what to redo", async () => {
    mockPreview.mockResolvedValue(
      preview({
        carried: [
          { category: "relationships", item: "orders.items", detail: "approved relationship" },
        ],
        mapped: [
          { category: "actions", item: "refund_order", detail: "a mutation command calling it" },
        ],
      }),
    );
    render(<ImportTab />);
    await chooseType("Hasura v2");
    pickFile();
    fireEvent.click(screen.getByRole("button", { name: "Convert and preview" }));

    const carried = await screen.findByTestId("import-carried");
    expect(within(carried).getByText(/Carried as it is \(1\)/)).toBeInTheDocument();
    expect(within(carried).getByText("orders.items")).toBeInTheDocument();
    const mapped = screen.getByTestId("import-mapped");
    expect(within(mapped).getByText("a mutation command calling it")).toBeInTheDocument();
    const redo = screen.getByTestId("import-warnings");
    expect(within(redo).getByText("not converted")).toBeInTheDocument();
    // No warning names where it arose: no column of blanks.
    expect(within(redo).queryByText("Location")).toBeNull();
  });

  // The apply step is the approval: nothing reaches the org from the preview call itself.
  it("does not apply until the administrator applies", async () => {
    render(<ImportTab />);
    await chooseType("Hasura v2");
    pickFile();
    fireEvent.click(screen.getByRole("button", { name: "Convert and preview" }));
    await waitFor(() => expect(screen.getByText("Tables")).toBeInTheDocument());
    expect(mockApply).not.toHaveBeenCalled();
  });

  // What is applied is what was reviewed — including edits made in the preview textarea.
  it("applies the edited YAML, not the server's original", async () => {
    render(<ImportTab />);
    await chooseType("Hasura v2");
    pickFile();
    fireEvent.click(screen.getByRole("button", { name: "Convert and preview" }));
    await waitFor(() => expect(screen.getByText("Tables")).toBeInTheDocument());

    const editor = screen.getByLabelText("Generated configuration");
    fireEvent.change(editor, { target: { value: "sources:\n  - id: edited\n" } });
    fireEvent.click(screen.getByRole("button", { name: "Apply to this organization" }));

    await waitFor(() => expect(mockApply).toHaveBeenCalled());
    expect(mockApply).toHaveBeenCalledWith("sources:\n  - id: edited\n");
  });

  // REQ-1919: an import is always a merge; there is nothing to opt into that removes.
  it("offers no way to replace what the organization already has", async () => {
    render(<ImportTab />);
    await chooseType("Hasura v2");
    pickFile();
    fireEvent.click(screen.getByRole("button", { name: "Convert and preview" }));
    await waitFor(() => expect(screen.getByText("Tables")).toBeInTheDocument());

    expect(screen.queryByRole("checkbox")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Apply to this organization" }));
    await waitFor(() => expect(mockApply).toHaveBeenCalled());
    expect(mockApply.mock.calls[0]).toHaveLength(1);
  });

  // The names to map are the ones the upload turned out to carry, so the mapping appears with the
  // conversion result and re-runs the conversion — the first pass sends no mapping at all.
  it("maps a discovered name and converts again", async () => {
    render(<ImportTab />);
    await chooseType("Hasura v2");
    pickFile();
    fireEvent.click(screen.getByRole("button", { name: "Convert and preview" }));
    await waitFor(() => expect(screen.getByText("Tables")).toBeInTheDocument());
    expect(mockPreview.mock.calls[0][0].domain_map).toEqual({});

    fireEvent.change(screen.getByTestId("import-domain-public"), { target: { value: "sales" } });
    fireEvent.click(screen.getByTestId("import-reconvert"));

    await waitFor(() => expect(mockPreview).toHaveBeenCalledTimes(2));
    expect(mockPreview.mock.calls[1][0].domain_map).toEqual({ public: "sales" });
  });

  // A name left as it arrived is not a rename, so it is not sent as one.
  it("sends no mapping for an unchanged name", async () => {
    render(<ImportTab />);
    await chooseType("Hasura v2");
    pickFile();
    fireEvent.click(screen.getByRole("button", { name: "Convert and preview" }));
    await waitFor(() => expect(screen.getByText("Tables")).toBeInTheDocument());

    fireEvent.click(screen.getByTestId("import-reconvert"));
    await waitFor(() => expect(mockPreview).toHaveBeenCalledTimes(2));
    expect(mockPreview.mock.calls[1][0].domain_map).toEqual({});
  });

  it("reports a conversion failure instead of showing a summary", async () => {
    mockPreview.mockRejectedValue(new Error("Import preview failed (400)"));
    render(<ImportTab />);
    await chooseType("Hasura v2");
    pickFile();
    fireEvent.click(screen.getByRole("button", { name: "Convert and preview" }));

    await waitFor(() => expect(screen.getByText(/Import preview failed/)).toBeInTheDocument());
    expect(screen.queryByText("Tables")).not.toBeInTheDocument();
  });
});

// REQ-1687: the connection is the administrator's to supply, and a domain is picked from the
// org's own or typed as a new one; both travel on the next conversion.
describe("ImportTab — connections and domain picker (REQ-1687)", () => {
  beforeEach(() => {
    mockPreview.mockReset();
    mockPreview.mockResolvedValue(
      preview({
        discovered_domains: ["public", "countries"],
        discovered_sources: [
          {
            id: "default",
            type: "postgresql",
            host: "localhost",
            port: 5432,
            database: "d",
            username: "postgres",
          },
        ],
      }),
    );
  });

  it("seeds a connection row per discovered source and sends what was changed", async () => {
    render(<ImportTab />);
    await chooseType("Hasura v2");
    pickFile();
    fireEvent.click(screen.getByRole("button", { name: "Convert and preview" }));
    await waitFor(() =>
      expect(screen.getByTestId("import-source-host-default")).toBeInTheDocument(),
    );
    expect((screen.getByTestId("import-source-host-default") as HTMLInputElement).value).toBe(
      "localhost",
    );
    fireEvent.change(screen.getByTestId("import-source-port-default"), {
      target: { value: "62953" },
    });
    fireEvent.change(screen.getByTestId("import-source-password-default"), {
      target: { value: "s3cret" },
    });
    fireEvent.click(screen.getByTestId("import-reconvert"));
    await waitFor(() => expect(mockPreview).toHaveBeenCalledTimes(2));
    expect(mockPreview.mock.calls[1][0].source_overrides).toEqual({
      default: {
        host: "localhost",
        port: 62953,
        database: "d",
        username: "postgres",
        password: "s3cret",
      },
    });
  });

  it("lists remote schemas in the domain map and flags a name that is not an existing domain", async () => {
    render(<ImportTab />);
    await chooseType("Hasura v2");
    pickFile();
    fireEvent.click(screen.getByRole("button", { name: "Convert and preview" }));
    await waitFor(() => expect(screen.getByTestId("import-domain-countries")).toBeInTheDocument());
    expect(screen.getByTestId("import-domain-new-countries")).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("import-domain-public"), { target: { value: "music" } });
    expect(screen.queryByTestId("import-domain-new-public")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("import-reconvert"));
    await waitFor(() => expect(mockPreview).toHaveBeenCalledTimes(2));
    expect(mockPreview.mock.calls[1][0].domain_map).toEqual({ public: "music" });
  });

  // REQ-2282: an apply is answered what each table it registered first proposes for its text,
  // listed as every list is; nothing is tagged by it.
  it("lists the text proposal of each table the apply registered", async () => {
    mockApply.mockResolvedValue({
      summary: preview().summary,
      text_proposals: [
        {
          source_id: "pg1",
          schema_name: "public",
          table_name: "tickets",
          proposal: {
            ...proposal,
            columns: [
              column("notes", true, "prose", 12, 0.97),
              column("status", false, "few_words", 1, 0.1),
            ],
          },
        },
        {
          source_id: "mongo",
          schema_name: "d",
          table_name: "calls",
          proposal: { ...proposal, status: "failed" as const, error: "the server is gone" },
        },
      ],
    });
    render(<ImportTab />);
    await chooseType("Hasura v2");
    pickFile();
    fireEvent.click(screen.getByRole("button", { name: "Convert and preview" }));
    await waitFor(() => expect(screen.getByText("Tables")).toBeInTheDocument());
    expect(screen.queryByTestId("import-text-proposals")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Apply to this organization" }));

    const list = await screen.findByTestId("import-text-proposals-list");
    expect(list.closest("[data-list-table]")).not.toBeNull();
    const tickets = within(list).getByTestId("import-text-proposal-pg1.public.tickets");
    expect(within(tickets).getByText("notes")).toBeInTheDocument();
    expect(
      within(tickets).getByText("12 words on average, 97% of its values differ"),
    ).toBeInTheDocument();
    expect(within(tickets).queryByText("status")).toBeNull();
    const calls = within(list).getByTestId("import-text-proposal-mongo.d.calls");
    expect(
      within(calls).getByText("The sample could not be read: the server is gone"),
    ).toBeInTheDocument();

    // REQ-2277 rule 12: the list's count strip on its filter's line, counting the tables shown.
    expect(screen.getByTestId("import-text-proposals-counts-total")).toHaveTextContent("2");
    fireEvent.change(screen.getByTestId("import-text-proposals-filter"), {
      target: { value: "tickets" },
    });
    expect(screen.getByTestId("import-text-proposals-counts-total")).toHaveTextContent("1");
    expect(within(list).queryByTestId("import-text-proposal-mongo.d.calls")).toBeNull();
  });

  // Every answer a row can show: its columns and why, no column, no key, or why it was not sampled.
  it("the proposals' filter finds a table by every text its row shows", async () => {
    const table = (
      table_name: string,
      said: Partial<ImportTextProposal["proposal"]>,
    ): ImportTextProposal => ({
      source_id: "pg1",
      schema_name: "public",
      table_name,
      proposal: { ...proposal, ...said },
    });
    const proposals = [
      table("tickets", {
        columns: [
          column("notes", true, "prose", 12, 0.97),
          column("remarks", true, "prose_by_name", 5, 0.8),
          column("status", false, "few_words", 1, 0.1),
        ],
      }),
      table("codes", { columns: [column("code", false, "few_words", 1, 0.1)] }),
      table("events", { key: [], suggested_key: "event_ref" }),
      table("lines", { key: [] }),
      table("calls", { status: "failed", error: "the server is gone" }),
      table("topics", { status: "not_read" }),
      table("pages", { status: "source_declares" }),
    ];
    render(<TextProposals proposals={proposals} />);

    const filter = screen.getByTestId("import-text-proposals-filter");
    await expectFilterFindsEveryCell(filter, () =>
      screen.getByTestId("import-text-proposals-list"),
    );

    // A column that is not proposed is not shown, so it finds nothing.
    fireEvent.change(filter, { target: { value: "status" } });
    expect(screen.queryByTestId("import-text-proposal-pg1.public.tickets")).toBeNull();
  });
});
