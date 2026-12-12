// Copyright (c) 2026 Kenneth Stott
// Canary: 887757c7-6193-4616-8e7b-57d6ca12dcb3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2357: the AI describe of a table and of a column asks within the domains selected in the
// navbar filter, whether the table is saved or being registered. Every domain checked asks for no
// narrowing (null). A table outside the selection is refused by the server, and the table editor
// says so.

import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";
import { GraphQLError } from "graphql";
import { renderHook } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MockedProvider } from "@apollo/client/testing/react";
import type { MockedResponse } from "@apollo/client/testing";
import { render, screen } from "../test-utils/render";

const filter = {
  domains: ["sales", "hr"],
  checkedDomains: new Set<string>(["sales"]),
  domainsEnabled: true,
};
vi.mock("../context/DomainFilterContext", () => ({ useDomainFilter: () => filter }));
vi.mock("../pages/tables/TableClassTerm", () => ({ TableClassTerm: () => <span>class</span> }));

import {
  GenerateColumnDescription,
  GenerateTableDescription,
  GenerateUnregisteredColumnDescription,
  GenerateUnregisteredTableDescription,
} from "../hooks/admin.graphql";
import {
  useGenerateColumnDescription,
  useGenerateTableDescription,
} from "../hooks/useAdminQueries";
import { useDescribeUnregistered } from "../hooks/useDescribeUnregistered";
import { TableEditForm } from "../pages/tables/TableEditForm";
import { draftFromRegistration } from "../pages/tables/draftTable";

const UNREGISTERED = {
  sourceId: "pg",
  domainId: "sales",
  schemaName: "public",
  tableName: "orders",
  columns: ["id", "amount"],
};

/** A hook over a server that answers only the request named. */
function hookAnswering<T>(hook: () => T, mock: MockedResponse): T {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <MockedProvider mocks={[mock]}>{children}</MockedProvider>
  );
  return renderHook(hook, { wrapper }).result.current;
}

beforeEach(() => {
  filter.checkedDomains = new Set(["sales"]);
});

describe("the AI describe asks within the selected domains", () => {
  it.each([
    ["the selection", ["sales"], ["sales"]],
    ["no narrowing when every domain is checked", ["sales", "hr"], null],
  ])("a saved table: %s", async (_, checked, domains) => {
    filter.checkedDomains = new Set(checked);
    const { generateTableDescription } = hookAnswering(useGenerateTableDescription, {
      request: { query: GenerateTableDescription, variables: { tableId: "4", domains } },
      result: { data: { generateTableDescription: "Orders placed." } },
    });
    expect(await generateTableDescription(4)).toBe("Orders placed.");
  });

  it("a saved table's column", async () => {
    const { generateColumnDescription } = hookAnswering(useGenerateColumnDescription, {
      request: {
        query: GenerateColumnDescription,
        variables: { tableId: "4", columnName: "amount", domains: ["sales"] },
      },
      result: { data: { generateColumnDescription: "What was paid." } },
    });
    expect(await generateColumnDescription(4, "amount")).toBe("What was paid.");
  });

  it("a table being registered, with the domain it goes to", async () => {
    const { describeTable } = hookAnswering(useDescribeUnregistered, {
      request: {
        query: GenerateUnregisteredTableDescription,
        variables: { ...UNREGISTERED, domains: ["sales"] },
      },
      result: { data: { generateTableDescription: "Orders placed." } },
    });
    expect(await describeTable(UNREGISTERED)).toBe("Orders placed.");
  });

  it("a column of a table being registered", async () => {
    const { describeColumn } = hookAnswering(useDescribeUnregistered, {
      request: {
        query: GenerateUnregisteredColumnDescription,
        variables: { ...UNREGISTERED, columnName: "amount", domains: ["sales"] },
      },
      result: { data: { generateColumnDescription: "What was paid." } },
    });
    expect(await describeColumn(UNREGISTERED, "amount")).toBe("What was paid.");
  });
});

const REFUSED =
  "Table 'orders' is in domain 'hr', outside the domains selected in the domain filter";

describe("a table outside the selected domains", () => {
  it("is refused to the caller, not answered as empty", async () => {
    const { generateTableDescription } = hookAnswering(useGenerateTableDescription, {
      request: { query: GenerateTableDescription, variables: { tableId: "4", domains: ["sales"] } },
      result: { errors: [new GraphQLError(REFUSED)] },
    });
    await expect(generateTableDescription(4)).rejects.toThrow(REFUSED);
  });

  it.each(["identity", "columns"] as const)(
    "has the table editor say why on %s, its description left as it was",
    async (section) => {
      const draft = draftFromRegistration({
        input: {
          ...UNREGISTERED,
          alias: "orders",
          description: "",
          discover: false,
          columns: [{ name: "id", dataType: "integer", visibleTo: [], scope: "domain" }],
        },
        pagination: null,
        pagingKind: null,
        pagingCeilingRows: null,
        rowRules: [],
      });
      const saved = { ...draft, id: 4 };
      const setEditingTable = vi.fn();
      const updateEditCol = vi.fn();
      const refuse = vi.fn().mockRejectedValue(new Error(REFUSED));
      render(
        <TableEditForm
          relationships={[]}
          section={section}
          onSectionChange={vi.fn()}
          savedProfilerId={null}
          domainChoices={[]}
          editingTable={saved}
          savedTable={saved}
          setEditingTable={setEditingTable}
          editingColumnTypes={{}}
          cacheTtlEdits={{}}
          setCacheTtlEdits={vi.fn()}
          sources={[]}
          roles={[]}
          dataProducts={[]}
          settings={null}
          saving={false}
          generateTableDescription={refuse}
          generateColumnDescription={refuse}
          cancelEditing={vi.fn()}
          handleSaveEdit={vi.fn()}
          updateEditCol={updateEditCol}
        />,
      );
      await userEvent.setup().click(screen.getAllByTestId("description-field-generate")[0]);
      expect(await screen.findByText(REFUSED)).toBeInTheDocument();
      expect(setEditingTable).not.toHaveBeenCalled();
      expect(updateEditCol).not.toHaveBeenCalled();
    },
  );
});
