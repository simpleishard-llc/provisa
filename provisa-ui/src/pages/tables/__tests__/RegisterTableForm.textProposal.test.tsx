// Copyright (c) 2026 Kenneth Stott
// Canary: e3c7b749-5bb6-4ce4-a312-fc8494c52e95
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282 (amended 2026-12-12, A DATABASE'S PROSE COLUMNS ARE TICKED AT REGISTRATION): the form
// shows the text columns a sample reads as prose, ticked, and those that just missed, unticked,
// each with its reason; offers the key and the last-modified time the sample suggests; and sends
// what the person left as ColumnInput.tags.

import { beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen, waitFor, within } from "../../../test-utils/render";
import type { ColumnMetadata, TextColumnProposal, TextProposal } from "../../../api/admin";
import type { RegisteredTable } from "../../../types/admin";
import type { FileGlobPreview } from "../useFileGlobPreview";

vi.mock("../../../context/DomainFilterContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../context/DomainFilterContext")>()),
  useDomainFilter: () => ({ ensureDomainChecked: vi.fn() }),
}));

vi.mock("../../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useAdminQueries")>()),
  useAvailableSchemas: () => ({ schemas: ["public"], loading: false }),
  useAvailableTables: (_source: string | null, schema: string | null) => ({
    tables: schema ? ["tickets", "calls"].map((name) => ({ name, comment: null })) : [],
    loading: false,
  }),
}));

const col = (name: string, dataType = "text", isPrimaryKey = false): ColumnMetadata => ({
  name,
  dataType,
  comment: null,
  nativeFilterType: null,
  isPrimaryKey,
});
const columns = {
  tickets: [
    col("id", "integer", true),
    col("body"),
    col("title"),
    col("status"),
    col("owner_email"),
    col("changed_at", "timestamp"),
  ],
  calls: [col("call_id", "integer"), col("transcript", "varchar(4000)")],
} as Record<string, ColumnMetadata[]>;
vi.mock("../../../hooks/useAvailableColumnsMetadataLazy", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useAvailableColumnsMetadataLazy")>()),
  useReadColumns: () => readColumns,
}));
const readColumns = async (_source: string, _schema: string, table: string) => columns[table];

const readTextProposal = vi.fn();
vi.mock("../../../hooks/useReadTextProposal", () => ({
  useReadTextProposal: () => readTextProposal,
}));

// REQ-2282 (ESTIMATE): what embedding the ticked columns takes; its own tests read it in words.
const readEstimate = vi.fn();
vi.mock("../../../hooks/useReadEmbeddingEstimate", () => ({
  useReadEmbeddingEstimate: () => readEstimate,
}));

const registerTables = vi.fn();
vi.mock("../../../hooks/useTableQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useTableQueries")>()),
  useRegisterTables: () => ({ registerTables, loading: false }),
}));

vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  fetchTableUniqueConstraints: vi.fn().mockResolvedValue([]),
}));

const combined: FileGlobPreview = {
  glob: "{calls,tickets}.csv",
  files: [
    { file: "calls.csv", table: "calls" },
    { file: "tickets.csv", table: "tickets" },
  ],
  sharedColumns: ["call_id", "transcript"],
  differing: [],
  extraFiles: [],
  unmatchedTables: [],
  referenceTable: "calls",
};
vi.mock("../useFileGlobPreview", () => ({
  useFileGlobPreview: (sourceId: string | null) => ({
    preview: sourceId ? combined : null,
    checking: false,
    error: null,
  }),
}));

// The table's class term reads the meta domain as the user: its own tests (termGrounding) hold it.
vi.mock("../TableClassTerm", () => ({ TableClassTerm: () => <span>class term</span> }));

const { RegisterTableForm } = await import("../RegisterTableForm");
const { TableEditForm } = await import("../TableEditForm");
const { draftFromRegistration } = await import("../draftTable");
const { registrationInput } = await import("../useCreateTable");

const judged = (name: string, over: Partial<TextColumnProposal>): TextColumnProposal => ({
  name,
  prose: false,
  reason: "few_words",
  values: 100,
  words: 1,
  different: 1,
  found: null,
  ...over,
});
const sampled = (over: Partial<TextProposal>): TextProposal => ({
  status: "sampled",
  error: null,
  columns: [],
  key: ["id"],
  suggestedKey: null,
  updatesFollowed: true,
  suggestedTimestamp: null,
  ...over,
});
const TICKETS = sampled({
  updatesFollowed: false,
  suggestedTimestamp: "changed_at",
  columns: [
    judged("body", { prose: true, reason: "prose", words: 42.5, different: 0.98 }),
    judged("title", { words: 4, different: 0.9 }),
    judged("status", { words: 1, different: 0.04 }),
    judged("owner_email", { reason: "sensitive", found: "email", words: 1 }),
  ],
});
const CALLS = sampled({
  key: [],
  suggestedKey: "call_id",
  columns: [judged("transcript", { prose: true, reason: "prose", words: 300, different: 1 })],
});
let answers: Record<string, TextProposal>;

beforeEach(() => {
  answers = { tickets: TICKETS, calls: CALLS };
  readTextProposal
    .mockReset()
    .mockImplementation(async (_source: string, _schema: string, table: string) => answers[table]);
  readEstimate.mockReset().mockResolvedValue({
    status: "counted",
    columns: [
      { name: "body", texts: 900, tokens: 90_000 },
      { name: "title", texts: 1000, tokens: 2000 },
    ],
    bound: null,
    perSecond: 100,
    rateMeasured: false,
    pricePerMillionTokens: null,
    model: "m",
    service: "openai",
    serviceHost: null,
  });
  registerTables
    .mockReset()
    .mockResolvedValue([
      { tableName: "tickets", result: { success: true, message: "", params: { id: 11 } } },
    ]);
});

async function picked(tables: string[], type = "postgresql") {
  const user = userEvent.setup();
  render(
    <RegisterTableForm
      sources={[{ id: "pg", type, cacheTtl: 300, allowedDomains: [] } as never]}
      domainHints={["support"]}
      domainAccess={["*"]}
      checkedDomains={new Set<string>()}
      domainsEnabled={true}
      tables={[]}
      roles={[{ id: "admin" } as never]}
      suggestTableAlias={async (name: string) => name}
      onContinue={vi.fn()}
      onCancel={() => {}}
      onProductsRegistered={vi.fn()}
      onRegisteredMany={vi.fn()}
      setError={vi.fn()}
      initialSourceId="pg"
    />,
  );
  const field = () => screen.getByRole("combobox", { name: "Tables" });
  await waitFor(() => expect(field()).not.toBeDisabled());
  await user.click(field());
  for (const name of tables) {
    const option = () => screen.getByRole("option", { name: new RegExp(`^${name}`), hidden: true });
    await waitFor(() => expect(option()).not.toHaveAttribute("data-combobox-disabled"));
    await user.click(option());
  }
  await user.keyboard("{Escape}");
  return user;
}

const tick = (name: RegExp) => screen.getByRole("checkbox", { name });
const registered = async (user: ReturnType<typeof userEvent.setup>) => {
  await user.click(screen.getByTestId("register-many-tables-submit"));
  await waitFor(() => expect(registerTables).toHaveBeenCalledTimes(1));
  return registerTables.mock.calls[0][0].map(
    (input: { columns: { name: string; tags?: string[]; isPrimaryKey: boolean }[] }) =>
      Object.fromEntries(input.columns.map((c) => [c.name, c])),
  );
};

describe("the natural language columns a sample proposes", () => {
  it("are ticked with their reason, and one that just missed is unticked with its own", async () => {
    const user = await picked(["tickets"]);
    await waitFor(() => expect(tick(/^body/)).toBeChecked());
    expect(readTextProposal.mock.calls).toEqual([["pg", "public", "tickets"]]);
    expect(tick(/^body/)).toHaveAccessibleName(
      "body: 42.5 words on average, 98% of its values differ",
    );
    expect(tick(/^title/)).not.toBeChecked();
    expect(tick(/^title/)).toHaveAccessibleName("title: only 4 words on average");
    // Nowhere near prose: not listed.
    expect(screen.queryByRole("checkbox", { name: /^status/ })).toBeNull();
    expect(screen.queryByRole("checkbox", { name: /^owner_email/ })).toBeNull();
    const [sent] = await registered(user);
    expect(sent.body.tags).toEqual(["natural_language"]);
    expect(sent.title.tags).toBeUndefined();
    expect(sent.changed_at.tags).toBeUndefined();
  });

  it("are registered as the person left them", async () => {
    const user = await picked(["tickets"]);
    await waitFor(() => expect(tick(/^body/)).toBeChecked());
    await user.click(tick(/^body/));
    await user.click(tick(/^title/));
    const [sent] = await registered(user);
    expect(sent.body.tags).toBeUndefined();
    expect(sent.title.tags).toEqual(["natural_language"]);
  });

  it("never include a sensitive column", async () => {
    answers.tickets = sampled({
      columns: [judged("body", { reason: "sensitive", found: "health", words: 20 })],
    });
    await picked(["tickets"]);
    await waitFor(() => expect(tick(/^body/)).toBeDisabled());
    expect(tick(/^body/)).not.toBeChecked();
    expect(tick(/^body/)).toHaveAccessibleName(/classified as sensitive \(health\)/);
  });

  it("offer the suggested last-modified time where updates are not guaranteed", async () => {
    const user = await picked(["tickets"]);
    await waitFor(() => expect(tick(/^Use changed_at/)).not.toBeChecked());
    expect(screen.getByTestId("register-prose-updates-tickets")).toHaveTextContent(
      "Updates are not guaranteed to be found",
    );
    await user.click(tick(/^Use changed_at/));
    expect(screen.queryByTestId("register-prose-updates-tickets")).toBeNull();
    const [sent] = await registered(user);
    expect(sent.changed_at.tags).toEqual(["nl_timestamp"]);
  });

  it("say nothing of updates where no column is ticked, and send no tag then", async () => {
    const user = await picked(["tickets"]);
    await waitFor(() => expect(tick(/^Use changed_at/)).toBeInTheDocument());
    await user.click(tick(/^Use changed_at/));
    await user.click(tick(/^body/));
    expect(screen.queryByRole("checkbox", { name: /^Use changed_at/ })).toBeNull();
    const [sent] = await registered(user);
    expect(Object.values(sent).filter((c) => (c as { tags?: string[] }).tags)).toEqual([]);
  });

  it("wait for a key, which the sample suggests and the person confirms", async () => {
    const user = await picked(["calls"]);
    await waitFor(() => expect(tick(/^transcript/)).toBeDisabled());
    expect(tick(/^transcript/)).not.toBeChecked();
    expect(screen.getByTestId("register-prose-table-calls")).toHaveTextContent("no primary key");
    await user.click(tick(/^Use call_id as the primary key/));
    expect(tick(/^transcript/)).toBeChecked();
    expect(tick(/^transcript/)).toBeEnabled();
    const [sent] = await registered(user);
    expect(sent.call_id.isPrimaryKey).toBe(true);
    expect(sent.transcript.tags).toEqual(["natural_language"]);
  });

  it("are not tagged on a table left without a key", async () => {
    const user = await picked(["calls"]);
    await waitFor(() => expect(tick(/^transcript/)).toBeDisabled());
    const [sent] = await registered(user);
    expect(sent.call_id.isPrimaryKey).toBe(false);
    expect(sent.transcript.tags).toBeUndefined();
  });

  it.each([
    [{ status: "failed", error: "permission denied" } as const, "permission denied"],
    [{ status: "not_read" } as const, "this source gives no sample"],
  ])("are the person's choice where the sample is %o", async (over, said) => {
    answers.tickets = sampled({ ...over, key: [] });
    const user = await picked(["tickets"]);
    const field = await screen.findByTestId("register-prose-columns");
    expect(screen.getByText(new RegExp(said))).toBeInTheDocument();
    await user.click(within(field).getByRole("combobox"));
    const option = (name: string) => screen.queryByRole("option", { name, hidden: true });
    expect(option("tickets.id")).toBeNull();
    await user.click(option("tickets.title") as HTMLElement);
    await user.keyboard("{Escape}");
    const [sent] = await registered(user);
    expect(sent.title.tags).toEqual(["natural_language"]);
    expect(sent.body.tags).toBeUndefined();
  });

  it("are waited for when Register is pressed while a sample is read", async () => {
    let answer = (_: TextProposal) => {};
    readTextProposal.mockReturnValue(new Promise<TextProposal>((r) => (answer = r)));
    const user = await picked(["tickets"]);
    expect(await screen.findByTestId("register-prose-reading")).toBeInTheDocument();
    await user.click(screen.getByTestId("register-many-tables-submit"));
    expect(registerTables).not.toHaveBeenCalled();
    answer(TICKETS);
    await waitFor(() => expect(registerTables).toHaveBeenCalledTimes(1));
    expect(registerTables.mock.calls[0][0][0].columns[1]).toMatchObject({
      name: "body",
      tags: ["natural_language"],
    });
    expect(screen.queryByTestId("register-prose-reading")).toBeNull();
  });

  it("are kept apart by table", async () => {
    const user = await picked(["tickets", "calls"]);
    await waitFor(() => expect(tick(/^body/)).toBeChecked());
    await user.click(await screen.findByRole("checkbox", { name: /^Use call_id/ }));
    await user.click(tick(/^body/));
    const sent = await registered(user);
    const tagged = sent.flatMap((columns: Record<string, { name: string; tags?: string[] }>) =>
      Object.values(columns).filter((c) => c.tags),
    );
    expect(tagged.map((c: { name: string }) => c.name)).toEqual(["transcript"]);
  });

  it("are estimated for the table they are read from, and the sums follow the ticks", async () => {
    const user = await picked(["tickets"]);
    const texts = () => screen.getByTestId("register-embed-estimate-tickets-texts");
    await waitFor(() => expect(texts()).toHaveTextContent("Texts to embed: 900"));
    expect(readEstimate.mock.calls).toEqual([["pg", "public", "tickets", ["body", "title"]]]);
    await user.click(tick(/^title/));
    expect(texts()).toHaveTextContent("Texts to embed: 1,900");
    expect(readEstimate).toHaveBeenCalledTimes(1);
  });

  it("of files combined into one table are one file's, with no key suggested", async () => {
    const user = await picked(["tickets", "calls"], "files");
    await waitFor(() => expect(tick(/^body/)).toBeChecked());
    await user.click(screen.getByText("Combine into one table"));
    expect(screen.queryByRole("checkbox", { name: /^body/ })).toBeNull();
    expect(tick(/^transcript/)).toBeDisabled();
    expect(screen.queryByRole("checkbox", { name: /^Use call_id/ })).toBeNull();
    expect(screen.getByTestId("register-prose-table-calls")).toHaveTextContent(
      "The sample suggests none",
    );
    // A table over several files is not counted file by file: no estimate is shown for it.
    expect(screen.queryByTestId("register-embed-estimate-calls")).toBeNull();
  });
});

describe("the natural language columns of a table registered on its own", () => {
  const registration = {
    input: {
      sourceId: "pg",
      domainId: "support",
      schemaName: "public",
      tableName: "calls",
      columns: [
        { name: "call_id", dataType: "integer", visibleTo: ["admin"] },
        {
          name: "transcript",
          dataType: "text",
          visibleTo: ["admin"],
          tags: ["natural_language"],
        },
      ],
    },
    pagination: null,
    pagingKind: null,
    pagingCeilingRows: null,
    rowRules: [],
    textProposal: CALLS,
  };
  const sent = (table: RegisteredTable) =>
    registrationInput(table, registration, null).columns as Record<string, unknown>[];

  it("are shown with the key it lacks, and sent once it has one", async () => {
    const draft = draftFromRegistration(registration);
    expect(sent(draft)[1].tags).toBeUndefined();
    const setEditingTable = vi.fn();
    render(
      <TableEditForm
        relationships={[]}
        section="columns"
        onSectionChange={vi.fn()}
        savedProfilerId={null}
        domainChoices={[]}
        editingTable={draft}
        savedTable={null}
        setEditingTable={setEditingTable}
        editingColumnTypes={{}}
        cacheTtlEdits={{}}
        setCacheTtlEdits={vi.fn()}
        sources={[]}
        roles={[{ id: "admin" } as never]}
        dataProducts={[]}
        settings={null}
        saving={false}
        generateTableDescription={vi.fn()}
        generateColumnDescription={vi.fn()}
        cancelEditing={vi.fn()}
        handleSaveEdit={vi.fn()}
        updateEditCol={vi.fn()}
        textProposal={CALLS}
      />,
    );
    expect(tick(/^transcript/)).toBeDisabled();
    await userEvent.click(tick(/^Use call_id as the primary key/));
    const keyed = setEditingTable.mock.calls[0][0] as RegisteredTable;
    expect(sent(keyed)).toMatchObject([
      { name: "call_id", isPrimaryKey: true },
      { name: "transcript", tags: ["natural_language"] },
    ]);
  });
});
