// Copyright (c) 2026 Kenneth Stott
// Canary: 8f3b6d25-1c7a-4e90-b4d8-6a2e9c5f7013
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1923 (amended 2026-12-12): the natural_language tags a mail source supplies for a message's
// subject and body show in the registration form, and one removed there is not sent.

import { beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen, waitFor, within } from "../../../test-utils/render";
import type { ColumnMetadata } from "../../../api/admin";

vi.mock("../../../context/DomainFilterContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../context/DomainFilterContext")>()),
  useDomainFilter: () => ({ ensureDomainChecked: vi.fn() }),
}));

vi.mock("../../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useAdminQueries")>()),
  useAvailableSchemas: () => ({ schemas: ["default"], loading: false }),
  useAvailableTables: (_source: string | null, schema: string | null) => ({
    tables: schema
      ? ["messages", "folders"].map((name) => ({
          name,
          comment: null,
          pagingKind: null,
          pagination: null,
        }))
      : [],
    loading: false,
  }),
}));

const text = (name: string, suppliedTags: string[] = []): ColumnMetadata => ({
  name,
  dataType: "text",
  comment: null,
  nativeFilterType: null,
  isPrimaryKey: name === "id",
  suppliedTags,
});
const COLUMNS: Record<string, ColumnMetadata[]> = {
  messages: [
    text("id"),
    text("subject", ["natural_language"]),
    text("body_text", ["natural_language"]),
    text("body_html"),
  ],
  folders: [text("id"), text("name")],
};

vi.mock("../../../hooks/useAvailableColumnsMetadataLazy", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useAvailableColumnsMetadataLazy")>()),
  useReadColumns: () => readColumns,
}));
const readColumns = async (_source: string, _schema: string, table: string) => COLUMNS[table];

const registerTables = vi.fn();
vi.mock("../../../hooks/useTableQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useTableQueries")>()),
  useRegisterTables: () => ({ registerTables, loading: false }),
}));

vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  fetchTableUniqueConstraints: vi.fn().mockResolvedValue([]),
}));

const { RegisterTableForm } = await import("../RegisterTableForm");

beforeEach(() => {
  registerTables
    .mockReset()
    .mockResolvedValue([
      { tableName: "messages", result: { success: true, message: "", params: { id: 11 } } },
    ]);
});

async function picked(...tables: string[]) {
  const user = userEvent.setup();
  render(
    <RegisterTableForm
      sources={[{ id: "mail", type: "microsoft_365", cacheTtl: 300, allowedDomains: [] } as never]}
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
      initialSourceId="mail"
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

const prose = () => screen.getByTestId("register-prose-columns");
const sent = () =>
  Object.fromEntries(
    registerTables.mock.calls[0][0][0].columns.map(
      (c: { name: string; suppliedTags?: string[] }) => [c.name, c.suppliedTags],
    ),
  );

describe("the natural language columns of a table being registered", () => {
  it("are shown as their source supplies them, and registered so", async () => {
    const user = await picked("messages");
    expect(within(prose()).getByText("messages.subject")).toBeInTheDocument();
    expect(within(prose()).getByText("messages.body_text")).toBeInTheDocument();
    expect(within(prose()).queryByText("messages.body_html")).toBeNull();
    await user.click(screen.getByTestId("register-many-tables-submit"));
    await waitFor(() => expect(registerTables).toHaveBeenCalledTimes(1));
    expect(sent()).toEqual({
      id: undefined,
      subject: ["natural_language"],
      body_text: ["natural_language"],
      body_html: undefined,
    });
  });

  it("leave out one removed before saving", async () => {
    const user = await picked("messages");
    await user.click(within(prose()).getByRole("combobox"));
    // The last one picked goes.
    await user.keyboard("{Backspace}");
    await waitFor(() =>
      expect(within(prose()).queryAllByText("messages.subject")).not.toHaveLength(0),
    );
    await user.click(screen.getByTestId("register-many-tables-submit"));
    await waitFor(() => expect(registerTables).toHaveBeenCalledTimes(1));
    expect(sent()).toMatchObject({ subject: ["natural_language"], body_text: [] });
    expect(registerTables.mock.calls[0][0][0].columns[2]).not.toHaveProperty("declinedTags");
  });

  it("are absent for a table whose source supplies none", async () => {
    await picked("folders");
    expect(screen.getByTestId("register-many-tables-submit")).toHaveTextContent("Register 1 table");
    expect(screen.queryByTestId("register-prose-columns")).toBeNull();
  });
});
