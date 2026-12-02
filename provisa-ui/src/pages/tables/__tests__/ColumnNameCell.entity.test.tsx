// Copyright (c) 2026 Kenneth Stott
// Canary: 32e1b9d0-7201-4f56-853c-582f32ee51ee
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2281: a column tagged entity:<name> shows the entity it feeds beside its name.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { Table } from "@mantine/core";
import { render, screen } from "../../../test-utils/render";
import "../../../i18n";
import type { RegisteredTable, TableColumn } from "../../../types/admin";

const fetchEntityColumns = vi.hoisted(() => vi.fn());
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  fetchEntityColumns,
}));

import { ColumnNameCell } from "../ColumnNameCell";
import { clearEntityColumnsCache } from "../entityColumns";

const table = { id: 5, enableAggregates: false, enableGroupBy: false } as RegisteredTable;
const column = (columnName: string) => ({ columnName }) as TableColumn;

function cell(name: string) {
  return render(
    <Table>
      <Table.Tbody>
        <Table.Tr>
          <ColumnNameCell table={table} c={column(name)} />
        </Table.Tr>
      </Table.Tbody>
    </Table>,
  );
}

beforeEach(() => {
  clearEntityColumnsCache();
  fetchEntityColumns.mockReset();
});

describe("a column feeding an entity", () => {
  it("shows the entity beside its name", async () => {
    fetchEntityColumns.mockResolvedValue({ "5": { email: ["party"] } });
    cell("email");
    expect(await screen.findByTestId("column-entity-email")).toHaveTextContent("party");
    expect(screen.getByTestId("column-entity-link-email-party")).toHaveAttribute(
      "href",
      "/context/entities?entity=party",
    );
  });

  it("links each of several entities a column grounds", async () => {
    fetchEntityColumns.mockResolvedValue({ "5": { email: ["party", "contact"] } });
    cell("email");
    const party = await screen.findByTestId("column-entity-link-email-party");
    expect(party).toHaveAttribute("href", "/context/entities?entity=party");
    expect(party).toHaveTextContent("party");
    const contact = screen.getByTestId("column-entity-link-email-contact");
    expect(contact).toHaveAttribute("href", "/context/entities?entity=contact");
  });

  it("shows nothing on a column that feeds none", async () => {
    fetchEntityColumns.mockResolvedValue({ "5": { email: ["party"] } });
    cell("id");
    await vi.waitFor(() => expect(fetchEntityColumns).toHaveBeenCalled());
    expect(screen.queryByTestId("column-entity-id")).not.toBeInTheDocument();
  });

  it("asks the server once for every column on the page", async () => {
    fetchEntityColumns.mockResolvedValue({ "5": { email: ["party"] } });
    cell("email");
    cell("id");
    await screen.findByTestId("column-entity-email");
    expect(fetchEntityColumns).toHaveBeenCalledTimes(1);
  });
});
