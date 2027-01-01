// Copyright (c) 2026 SimpleIsHard LLC
// Canary: c27e881a-1a00-4486-b811-d055c7a4cd6e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281, A GENERATED VIEW'S SQL IS NOT EDITED: the Query section names what generated the SQL,
// linked to where it is changed, and the Explorer opens the SQL with no view to save it back onto.

import { describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router-dom";
import { render, screen } from "../../../test-utils/render";
import "../../../i18n";
import type { RegisteredTable } from "../../../types/admin";
import { SqlExplorerButton } from "../../../components/SqlExplorerButton";
import { QueryRead } from "../TableSectionsRead";
import { definitionEdited } from "../generatedView";

vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({
    capabilities: ["glossary_read", "query_development", "table_registration"],
  }),
}));

type From = RegisteredTable["generatedFrom"];

function view(generatedFrom: From): RegisteredTable {
  return {
    id: 3,
    sourceId: "__derived__",
    schemaName: "views",
    tableName: "party1",
    domainId: "pet-store",
    alias: null,
    enableAggregates: false,
    enableGroupBy: false,
    writeOps: [],
    watermarkColumn: null,
    viewSql: "SELECT hub_key FROM entities.party",
    viewSqlWithheld: null,
    generatedFrom,
    columns: [],
  } as unknown as RegisteredTable;
}

function Handed() {
  const state = useLocation().state as { sql: string; viewTable?: RegisteredTable } | null;
  return (
    <output data-testid="handed">{state && `${state.sql}|${state.viewTable?.id ?? "none"}`}</output>
  );
}

describe("a generated view", () => {
  it("names the entity its SQL is generated from", () => {
    render(<QueryRead table={view({ kind: "entity", entity: "party" })} />);
    const from = screen.getByTestId("table-read-generated-from");
    expect(from).toHaveTextContent("party");
    expect(from.querySelector("a")?.getAttribute("href")).toContain("entity=party");
  });

  it.each([
    ["entities", "The org's entities"],
    ["library", "The reference library"],
    ["metrics", "Its metrics and dimensions"],
  ] as const)("says its SQL is generated from the %s", (kind, words) => {
    render(<QueryRead table={view({ kind, entity: null })} />);
    expect(screen.getByTestId("table-read-generated-from")).toHaveTextContent(words);
  });

  it("says nothing of the kind on a view of one's own", () => {
    render(<QueryRead table={view(null)} />);
    expect(screen.queryByTestId("table-read-generated-from")).not.toBeInTheDocument();
  });

  it.each([
    [{ kind: "entity", entity: "party" } as From, "none"],
    [null, "3"],
  ])("opens in the Explorer, %j, to be saved back onto view %s", async (from, onto) => {
    const table = view(from);
    render(
      <>
        <SqlExplorerButton sql={table.viewSql} viewTable={table} data-testid="open">
          Open
        </SqlExplorerButton>
        <Handed />
      </>,
    );
    await userEvent.click(screen.getByTestId("open"));
    expect(screen.getByTestId("handed")).toHaveTextContent(`${table.viewSql}|${onto}`);
  });

  it("has its definition edited on the view only when composed of metrics", () => {
    expect(definitionEdited(view(null))).toBe(true);
    expect(definitionEdited(view({ kind: "metrics", entity: null }))).toBe(true);
    expect(definitionEdited(view({ kind: "entity", entity: "party" }))).toBe(false);
    expect(definitionEdited(view({ kind: "library", entity: null }))).toBe(false);
  });
});
