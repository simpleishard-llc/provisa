// Copyright (c) 2026 Kenneth Stott
// Canary: 8d2c6e41-0b7a-4f39-95e8-c1a4d7f30b62
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2262: the relationship review's per-row edit dialog sets a candidate's name and cardinality
// before it is accepted. REQ-2192: a candidate naming no columns has them supplied here.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderWithProviders } from "../../../test-utils/render";
import { ProposalEditDialog } from "../ProposalEditDialog";
import { ProposalsTable } from "../ProposalsTable";
import type { RunProposal } from "../../../api/admin";
import type { RowEdit, RunProposalsState } from "../useRunProposals";

const proposal: RunProposal = {
  id: 7,
  run_id: 1,
  kind: "semantics",
  source_table_id: 10,
  source_column: "customer_id",
  target_table_id: 20,
  target_column: "id",
  cardinality: "many-to-one",
  score: 0.9,
  key_match: null,
  likely_coincidence: false,
  measured: false,
  measure: null,
  check: "not_checked",
  confidence: 0.8,
  scored: null,
  reasoning: "ids match",
  suggested_name: "orders-customers",
  reason: null,
  answer: null,
  decidable: true,
  acceptable: true,
  reduced_information: false,
  admitted_on_key_values: false,
  needs_columns: false,
  dimension: null,
  via: null,
};

describe("ProposalEditDialog", () => {
  it("saves only what was changed", () => {
    const onSave = vi.fn();
    renderWithProviders(
      <ProposalEditDialog
        name="orders-customers"
        cardinality="many-to-one"
        columns={null}
        tables={[]}
        ends={[]}
        edit={undefined}
        onSave={onSave}
        onClose={() => {}}
      />,
    );
    fireEvent.change(screen.getByTestId("proposal-edit-name"), { target: { value: "my-rel" } });
    fireEvent.click(screen.getByTestId("proposal-edit-save"));
    expect(onSave).toHaveBeenCalledWith({ name: "my-rel" });
  });

  it("saves nothing, dropping an edit, when both fields are as the run had them", () => {
    const onSave = vi.fn();
    renderWithProviders(
      <ProposalEditDialog
        name="orders-customers"
        cardinality="many-to-one"
        columns={null}
        tables={[]}
        ends={[]}
        edit={{ name: "x" }}
        onSave={onSave}
        onClose={() => {}}
      />,
    );
    fireEvent.change(screen.getByTestId("proposal-edit-name"), {
      target: { value: "orders-customers" },
    });
    fireEvent.click(screen.getByTestId("proposal-edit-save"));
    expect(onSave).toHaveBeenCalledWith(null);
  });

  it("offers no cardinality where accepting fixes it", () => {
    renderWithProviders(
      <ProposalEditDialog
        name="d"
        cardinality={null}
        columns={null}
        tables={[]}
        ends={[]}
        edit={undefined}
        onSave={() => {}}
        onClose={() => {}}
      />,
    );
    expect(screen.queryByTestId("proposal-edit-cardinality")).toBeNull();
  });

  it("cannot save an empty name: Save marks the name instead (REQ-1968)", () => {
    const onSave = vi.fn();
    renderWithProviders(
      <ProposalEditDialog
        name="a"
        cardinality="many-to-one"
        columns={null}
        tables={[]}
        ends={[]}
        edit={undefined}
        onSave={onSave}
        onClose={() => {}}
      />,
    );
    fireEvent.change(screen.getByTestId("proposal-edit-name"), { target: { value: " " } });
    expect(screen.getByTestId("proposal-edit-save")).toBeEnabled();
    fireEvent.click(screen.getByTestId("proposal-edit-save"));
    expect(onSave).not.toHaveBeenCalled();
    expect(screen.getByTestId("proposal-edit-name")).toHaveAttribute("aria-invalid", "true");
  });
});

describe("a row's Edit action", () => {
  const state: RunProposalsState = {
    proposals: [proposal],
    shown: [proposal],
    scoreFilter: null,
    setScoreFilter: () => {},
    threshold: 0.7,
    keptAt: 0.7,
    setThreshold: () => {},
    accept: new Set(),
    edits: new Map([[7, { cardinality: "one-to-many" }]]),
    setEdit: vi.fn(),
    notAgain: new Set(),
    toggleAccept: () => {},
    toggleNotAgain: () => {},
    toggleAcceptAll: () => {},
    apply: async () => {},
    applying: false,
    failures: [],
    applied: null,
    error: "",
  };

  it("opens the dialog and the row shows the edited cardinality", async () => {
    renderWithProviders(
      <ProposalsTable
        state={state}
        tableDomainById={{ 10: "sales", 20: "sales" }}
        tableNameById={{ 10: "orders", 20: "customers" }}
        tableColumnsById={{ 10: ["id", "customer_id"], 20: ["id", "name"] }}
        tables={[]}
        newRun={null}
      />,
    );
    expect(screen.getByTestId("proposal-cardinality-7")).toHaveTextContent("one-to-many");
    // REQ-2277 rule 13: the row's actions are in its menu.
    fireEvent.click(screen.getByTestId("proposal-menu-7"));
    fireEvent.click(await screen.findByTestId("proposal-edit-7"));
    expect(screen.getByTestId("proposal-edit-name")).toBeInTheDocument();
  });
});

// REQ-2192: a candidate naming its two tables and no columns (an OData navigation property with
// no referential constraint) has its columns supplied by the steward before it is accepted.
describe("a candidate naming no columns", () => {
  const unpaired: RunProposal = {
    ...proposal,
    id: 9,
    kind: "foreign_keys",
    source_column: null,
    target_column: null,
    score: 1,
    confidence: 1,
    suggested_name: "Orders_Customer",
    needs_columns: true,
  };
  const choices = {
    source: { table: "orders", columns: ["id", "customer_id"] },
    target: { table: "customers", columns: ["id", "name"] },
  };

  it("is saved only once the steward has chosen both columns", async () => {
    const user = userEvent.setup();
    const onSave = vi.fn();
    renderWithProviders(
      <ProposalEditDialog
        name="Orders_Customer"
        cardinality="many-to-one"
        columns={choices}
        tables={[]}
        ends={[]}
        edit={undefined}
        onSave={onSave}
        onClose={() => {}}
      />,
    );
    fireEvent.click(screen.getByTestId("proposal-edit-save"));
    expect(onSave).not.toHaveBeenCalled();
    await user.click(screen.getByTestId("proposal-edit-source-column"));
    await user.click(await screen.findByRole("option", { name: "customer_id", hidden: true }));
    fireEvent.click(screen.getByTestId("proposal-edit-save"));
    expect(onSave).not.toHaveBeenCalled();
    await user.click(screen.getByTestId("proposal-edit-target-column"));
    await user.click(await screen.findByRole("option", { name: "name", hidden: true }));
    fireEvent.click(screen.getByTestId("proposal-edit-save"));
    expect(onSave).toHaveBeenCalledWith({ source_column: "customer_id", target_column: "name" });
  });

  function stateWith(edits: Map<number, RowEdit>, toggleAccept = vi.fn()): RunProposalsState {
    return {
      proposals: [unpaired],
      shown: [unpaired],
      scoreFilter: null,
      setScoreFilter: () => {},
      threshold: 0.7,
      keptAt: 0.7,
      setThreshold: () => {},
      accept: new Set(),
      edits,
      setEdit: vi.fn(),
      notAgain: new Set(),
      toggleAccept,
      toggleNotAgain: () => {},
      toggleAcceptAll: () => {},
      apply: async () => {},
      applying: false,
      failures: [],
      applied: null,
      error: "",
    };
  }

  const table = (state: RunProposalsState) =>
    renderWithProviders(
      <ProposalsTable
        state={state}
        tableDomainById={{ 10: "sales", 20: "sales" }}
        tableNameById={{ 10: "orders", 20: "customers" }}
        tableColumnsById={{ 10: ["id", "customer_id"], 20: ["id", "name"] }}
        tables={[]}
        newRun={null}
      />,
    );

  it("lists its tables, says its columns are needed, and cannot be ticked until they are", () => {
    table(stateWith(new Map()));
    const row = screen.getByTestId("proposal-9");
    expect(row).toHaveTextContent("sales.orders");
    expect(row).toHaveTextContent("sales.customers");
    expect(row).toHaveTextContent("choose them in Edit");
    expect(screen.queryByTestId("list-select-9")).toBeNull();
  });

  it("offers each table's columns in its edit dialog and ticks it once they are supplied", async () => {
    const user = userEvent.setup();
    const state = stateWith(new Map());
    table(state);
    // REQ-2277 rule 13: the row's actions are in its menu.
    fireEvent.click(screen.getByTestId("proposal-menu-9"));
    fireEvent.click(await screen.findByTestId("proposal-edit-9"));
    expect(screen.getByTestId("proposal-edit-name")).toHaveValue("Orders_Customer");
    await user.click(screen.getByTestId("proposal-edit-source-column"));
    await user.click(await screen.findByRole("option", { name: "customer_id", hidden: true }));
    await user.click(screen.getByTestId("proposal-edit-target-column"));
    await user.click(await screen.findByRole("option", { name: "name", hidden: true }));
    fireEvent.click(screen.getByTestId("proposal-edit-save"));
    expect(state.setEdit).toHaveBeenCalledWith(9, {
      source_column: "customer_id",
      target_column: "name",
    });
    expect(state.toggleAccept).toHaveBeenCalledWith(9);
  });

  it("shows the supplied columns and can be ticked", () => {
    table(stateWith(new Map([[9, { source_column: "customer_id", target_column: "id" }]])));
    const row = screen.getByTestId("proposal-9");
    expect(row).toHaveTextContent("sales.orders.customer_id");
    expect(row).toHaveTextContent("sales.customers.id");
    expect(row).not.toHaveTextContent("choose them in Edit");
    expect(screen.getByTestId("list-select-9")).toBeInTheDocument();
  });
});
