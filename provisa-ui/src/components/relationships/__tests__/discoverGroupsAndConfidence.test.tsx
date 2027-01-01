// Copyright (c) 2026 Kenneth Stott
// Canary: 5b8e1f37-9c2a-4d06-a7e4-3f91c6b2d8a0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-413: a date or timestamp is never a key candidate, so the dialog names only the four
// compared type groups the server sends (provisa/discovery/columns.py GROUPS), in every locale;
// and a run's result heads the model's own rating "Confidence", beside the final Score and Key match.

import { describe, it, expect } from "vitest";
import { fireEvent, screen, within } from "@testing-library/react";
import { renderWithProviders } from "../../../test-utils/render";
import { GROUP_ORDER } from "../discoveryResult";
import { ProposalsTable } from "../ProposalsTable";
import type { RunProposal } from "../../../api/admin";
import type { RunProposalsState } from "../useRunProposals";

const GROUPS = ["whole_number", "decimal", "text", "uuid"];

const catalogs = import.meta.glob<{ discoverDialog: { group: Record<string, string> } }>(
  "../../../i18n/locales/*/discoverDialog.json",
  { eager: true, import: "default" },
);

describe("discover type groups", () => {
  it("are the four compared groups, in the server's order", () => {
    expect(GROUP_ORDER).toEqual(GROUPS);
  });

  it("are named for exactly those groups in every locale", () => {
    const locales = Object.keys(catalogs);
    expect(locales).toHaveLength(13);
    for (const path of locales) {
      expect(Object.keys(catalogs[path].discoverDialog.group).sort(), path).toEqual(
        [...GROUPS].sort(),
      );
    }
  });
});

const proposal: RunProposal = {
  id: 1,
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
  suggested_name: null,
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

const state: RunProposalsState = {
  proposals: [proposal],
  shown: [proposal],
  scoreFilter: null,
  setScoreFilter: () => {},
  threshold: 0.7,
  keptAt: 0.7,
  setThreshold: () => {},
  accept: new Set(),
  notAgain: new Set(),
  toggleAccept: () => {},
  edits: new Map(),
  setEdit: () => {},
  toggleNotAgain: () => {},
  toggleAcceptAll: () => {},
  apply: async () => {},
  applying: false,
  failures: [],
  applied: null,
  error: "",
};

describe("proposals table", () => {
  it("heads Score, Key match, the model's rating Confidence and Jev, in that order", () => {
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
    const headers = within(screen.getByTestId("discover-proposals"))
      .getAllByRole("columnheader")
      .map((h) => h.textContent?.trim() ?? "");
    const score = headers.findIndex((h) => h.startsWith("Score"));
    // REQ-413 (amended 2026-11-28): the Score, then the three numbers it combines.
    expect(headers[score + 1]).toMatch(/^Key match/);
    expect(headers[score + 2]).toMatch(/^Confidence/);
    expect(headers[score + 3]).toMatch(/^Jev/);
    expect(headers.some((h) => h.startsWith("Model"))).toBe(false);
  });
});

describe("a junction suggestion", () => {
  // REQ-1586: a discovery run that finds both legs of a junction proposes the combined
  // relationship as one suggestion. Its row says what it is: the Rel type cell names the junction
  // without hovering, and Measured names the two legs and the rule that found them, and reads the
  // stored one-to-many (VIA_CARDINALITY) as each source row reaching many targets through it.
  const junction: RunProposal = {
    ...proposal,
    kind: "key_names",
    source_column: "id",
    target_column: "name",
    cardinality: "one-to-many",
    score: null,
    confidence: 1,
    reasoning: null,
    via: { table_id: 30, source_column: "employee_id", target_column: "breed_name" },
  };
  const render = (p: RunProposal) =>
    renderWithProviders(
      <ProposalsTable
        state={{ ...state, proposals: [p], shown: [p] }}
        tableDomainById={{ 10: "shelter", 20: "shelter", 30: "shelter" }}
        tableNameById={{ 10: "employees", 20: "animal_breeds", 30: "assignments" }}
        tableColumnsById={{ 10: ["id"], 20: ["name"], 30: ["employee_id", "breed_name"] }}
        tables={[]}
        newRun={null}
      />,
    );

  it("names the junction in its Rel type cell, visible without hovering", () => {
    render(junction);
    expect(screen.getByTestId("proposal-rel-type-1")).toHaveTextContent(/^jct\s*assignments$/);
  });

  it("names its two legs and their rule in Measured, not the single-pair rule", () => {
    render(junction);
    const measured = screen.getByTestId("proposal-measure-1");
    expect(measured).toHaveTextContent(
      "Two name matches through assignments: employee_id -> employees.id, " +
        "breed_name -> animal_breeds.name.",
    );
    expect(measured).not.toHaveTextContent("Produced by a matching key name and type");
  });

  it("names the rule of junctions found from declared foreign keys", () => {
    render({ ...junction, kind: "foreign_keys" });
    expect(screen.getByTestId("proposal-measure-1")).toHaveTextContent(
      "Two declared foreign keys through assignments: employee_id -> employees.id, " +
        "breed_name -> animal_breeds.name.",
    );
  });

  it("keeps its stored cardinality, read as each source row reaching many targets", () => {
    render(junction);
    expect(screen.getByTestId("proposal-cardinality-1")).toHaveTextContent(/^one-to-many$/);
    expect(screen.getByTestId("proposal-measure-1")).toHaveTextContent(
      "Each employees row reaches many animal_breeds rows through assignments.",
    );
  });

  it("names no junction on an ordinary suggestion", () => {
    render(proposal);
    expect(screen.getByTestId("proposal-rel-type-1")).toHaveTextContent(/^fk$/);
    expect(screen.getByTestId("proposal-measure-1")).not.toHaveTextContent(/through/i);
  });
});

describe("the Rel type column", () => {
  // REQ-1586 (amended 2026-11-22): each row names the relationship accepting it makes -- fk (a
  // direct foreign key), jct (through a junction) or dim (through a shared dimension) -- in a
  // column the list sorts and filters as any other.
  const junction: RunProposal = {
    ...proposal,
    id: 2,
    via: { table_id: 30, source_column: "order_id", target_column: "customer_id" },
  };
  const dimension: RunProposal = {
    ...proposal,
    id: 3,
    source_column: "hood",
    target_column: "hood",
    cardinality: "many-to-many",
    dimension: { name: "neighborhood", reused: false },
  };
  const rows = [proposal, junction, dimension];
  const show = () =>
    renderWithProviders(
      <ProposalsTable
        state={{ ...state, proposals: rows, shown: rows }}
        tableDomainById={{ 10: "sales", 20: "sales", 30: "sales" }}
        tableNameById={{ 10: "orders", 20: "customers", 30: "order_customers" }}
        tableColumnsById={{ 10: ["id"], 20: ["id"], 30: ["order_id", "customer_id"] }}
        tables={[]}
        newRun={null}
      />,
    );

  it("heads a column Rel type the list sorts and filters", () => {
    show();
    expect(screen.getByTestId("discover-proposals-sort-rel_type")).toHaveTextContent("Rel type");
    const head = screen.getByTestId("discover-proposals-sort-rel_type").closest("th");
    expect(within(head as HTMLElement).getByRole("button", { name: /filter/i })).toBeTruthy();
  });

  it("names each row fk, jct or dim, the tip spelling it out", async () => {
    show();
    expect(screen.getByTestId("proposal-rel-type-1")).toHaveTextContent(/^fk$/);
    expect(screen.getByTestId("proposal-rel-type-2")).toHaveTextContent(/^jct\s*order_customers$/);
    expect(screen.getByTestId("proposal-rel-type-3")).toHaveTextContent(/^dim$/);
    fireEvent.mouseEnter(within(screen.getByTestId("proposal-rel-type-2")).getByText("jct"));
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "Through junction order_customers",
    );
  });

  it("tips a dimension row with the dimension's name", async () => {
    show();
    fireEvent.mouseEnter(within(screen.getByTestId("proposal-rel-type-3")).getByText("dim"));
    expect(await screen.findByRole("tooltip")).toHaveTextContent(
      "Through shared dimension neighborhood",
    );
  });
});
