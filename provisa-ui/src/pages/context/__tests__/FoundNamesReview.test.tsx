// Copyright (c) 2026 Kenneth Stott
// Canary: 5e8ad5f9-b9f4-4fbe-90f7-498ceac99cdf
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282: the Entities page's Found names tab lists the names found in scanned text, those waiting
// for review first; a steward approves or rejects the rows selected.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, within } from "../../../test-utils/render";
import { expectFilterFindsEveryCell } from "../../../test-utils/listFilter";
import userEvent from "@testing-library/user-event";
import type { FoundName, FoundNames } from "../../../api/entityText";

const api = vi.hoisted(() => ({
  fetchFoundNames: vi.fn(),
  decideFoundNames: vi.fn(),
  chooseTypeEntity: vi.fn(),
}));
vi.mock("../../../api/entityText", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityText")>()),
  ...api,
}));
const toast = vi.hoisted(() => ({ notifySuccess: vi.fn() }));
vi.mock("../../../lib/notifySuccess", () => toast);

const picker = vi.hoisted(() => ({ findHubRows: vi.fn() }));
vi.mock("../../../api/entityInstances", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityInstances")>()),
  ...picker,
}));

import { FoundNamesReview } from "../FoundNamesReview";

const name = (display_value: string, entity: string, more: Partial<FoundName>): FoundName => ({
  entity,
  norm_value: display_value.toLowerCase(),
  display_value,
  confidence: 0.85,
  mentions: 3,
  examples: [display_value],
  approved: false,
  rejected: false,
  alias_of: null,
  resolved_to: [],
  ...more,
});

const FOUND: FoundNames = {
  can_decide: true,
  choices: {
    text_organization: { own: null, against: [], expected: { decision: "keep" } },
    text_law: { own: null, against: [], expected: { decision: "keep" } },
    text_person: {
      own: null,
      against: [
        { entity: "vet", open: true },
        { entity: "employee", open: false },
        { entity: "customer", open: true },
      ],
      expected: null,
    },
  },
  undecided: [],
  hidden_count: 2,
  values: [
    name("Cat 2", "text_organization", { approved: true }),
    name("Data Act", "text_law", { rejected: true }),
    name("Ada Lovelace", "text_person", { examples: ["Ada Lovelace", "ada lovelace"] }),
  ],
};

const pick = async (n: number) =>
  userEvent.click(within(await screen.findByTestId(`found-names-item-${n}`)).getByRole("checkbox"));

beforeEach(() => {
  vi.clearAllMocks();
  api.fetchFoundNames.mockResolvedValue(FOUND);
  api.decideFoundNames.mockResolvedValue({ decided: 1 });
});

const onSettings = vi.fn();

describe("FoundNamesReview", () => {
  it("narrows by status and by name, counting each, and selects only what is shown", async () => {
    render(<FoundNamesReview onSettings={onSettings} />);
    await pick(0);
    expect(screen.getByTestId("found-names-counts")).toHaveTextContent("Waiting");
    await userEvent.click(within(screen.getByTestId("found-names-counts")).getByText(/^Waiting/));
    expect(screen.getByTestId("found-names-item-2")).toBeInTheDocument();
    expect(screen.queryByTestId("found-names-item-0")).toBeNull();
    expect(screen.queryByTestId("found-names-bulk")).toBeNull();
    await userEvent.type(screen.getByPlaceholderText("Filter names"), "zzz");
    await userEvent.click(await screen.findByTestId("found-names-empty-action"));
    expect(await screen.findByTestId("found-names-item-0")).toBeInTheDocument();
  });

  it("finds each name by every text its row shows", async () => {
    api.fetchFoundNames.mockResolvedValue({
      ...FOUND,
      choices: {
        ...FOUND.choices,
        text_person: {
          own: null,
          against: [{ entity: "vet", open: true }],
          expected: { decision: "add", entities: ["vet"] },
        },
      },
    });
    render(<FoundNamesReview onSettings={onSettings} />);
    await screen.findByTestId("found-names-item-0");
    await expectFilterFindsEveryCell(screen.getByTestId("found-names-filter"), () =>
      screen.getByTestId("found-names-table"),
    );
  });

  it("offers the scan settings while no name is found", async () => {
    api.fetchFoundNames.mockResolvedValue({ ...FOUND, values: [] });
    render(<FoundNamesReview onSettings={onSettings} />);
    await userEvent.click(await screen.findByTestId("found-names-empty-action"));
    expect(onSettings).toHaveBeenCalled();
  });

  it("counts the names by state above the list, and a state chosen narrows it (REQ-2277 rule 12)", async () => {
    render(<FoundNamesReview onSettings={onSettings} />);
    const counts = await screen.findByTestId("found-names-counts");
    expect(within(counts).getByTestId("found-names-counts-total")).toHaveTextContent("3");
    expect(within(counts).getByTestId("found-names-counts-waiting")).toHaveTextContent("1");
    await userEvent.click(within(counts).getByText("Rejected"));
    await waitFor(() =>
      expect(screen.getAllByTestId(/^found-names-state-/).map((c) => c.textContent)).toEqual([
        "Rejected",
      ]),
    );
  });

  it("the filter box narrows the list to the names it matches", async () => {
    render(<FoundNamesReview onSettings={onSettings} />);
    await userEvent.type(await screen.findByTestId("found-names-filter"), "lovelace");
    await waitFor(() => expect(screen.queryByTestId("found-names-item-0")).toBeNull());
    expect(screen.getByTestId("found-names-item-2")).toHaveTextContent("Ada Lovelace");
  });

  it("lists every found name with its status, those waiting first", async () => {
    render(<FoundNamesReview onSettings={onSettings} />);
    const waiting = await screen.findByTestId("found-names-item-2");
    expect(waiting).toHaveTextContent("Ada Lovelace");
    expect(waiting).toHaveTextContent("Person");
    expect(waiting).toHaveTextContent("85%");
    expect(screen.getAllByTestId(/^found-names-state-/).map((cell) => cell.textContent)).toEqual([
      "Waiting",
      "Added",
      "Rejected",
    ]);
    expect(screen.getByTestId("found-names-hidden")).toHaveTextContent("2");
    expect(screen.queryByTestId("found-names-bulk")).toBeNull();
  });

  // REQ-1940: a categorical column groups.
  it("groups the names by type and by what they resolve to", async () => {
    render(<FoundNamesReview onSettings={onSettings} />);
    await userEvent.click(await screen.findByTestId("found-names-group-type"));
    const table = screen.getByTestId("found-names-table");
    expect(within(table).getByText(/Type: Organization/)).toBeInTheDocument();
    expect(within(table).getByText(/Type: Person/)).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("found-names-group-type"));
    await userEvent.click(screen.getByTestId("found-names-group-resolved"));
    expect(within(table).queryByText(/Type: /)).toBeNull();
    expect(within(table).getByText(/Resolves to: Organization/)).toBeInTheDocument();
  });

  it("keeps the names selected as their type and reads the list again", async () => {
    render(<FoundNamesReview onSettings={onSettings} />);
    await pick(2);
    // Its type resolves against several entities, one open: nothing is suggested.
    expect(screen.queryByTestId("found-names-accept")).toBeNull();
    await userEvent.click(screen.getByTestId("found-names-keep"));
    await waitFor(() =>
      expect(api.decideFoundNames).toHaveBeenCalledWith(
        [{ entity: "text_person", norm_value: "ada lovelace" }],
        { decision: "keep" },
      ),
    );
    await waitFor(() => expect(api.fetchFoundNames).toHaveBeenCalledTimes(2));
    expect(toast.notifySuccess).toHaveBeenCalledWith("Names decided: 1.");
  });

  it("suggests the one open entity of a type and accepts it", async () => {
    api.fetchFoundNames.mockResolvedValue({
      ...FOUND,
      choices: {
        ...FOUND.choices,
        text_person: {
          own: null,
          against: [{ entity: "vet", open: true }],
          expected: { decision: "add", entities: ["vet"] },
        },
      },
    });
    render(<FoundNamesReview onSettings={onSettings} />);
    expect(await screen.findByTestId("found-names-resolved-2")).toHaveTextContent("Suggested: vet");
    await pick(2);
    await userEvent.click(screen.getByTestId("found-names-accept"));
    await waitFor(() =>
      expect(api.decideFoundNames).toHaveBeenCalledWith(
        [{ entity: "text_person", norm_value: "ada lovelace" }],
        { decision: "add", entities: ["vet"] },
      ),
    );
  });

  it("adds a name to several open entities, never a closed one", async () => {
    render(<FoundNamesReview onSettings={onSettings} />);
    await pick(2);
    await userEvent.click(screen.getByTestId("found-names-add"));
    expect(screen.getByTestId("found-names-apply")).toBeDisabled();
    await userEvent.click(screen.getByTestId("found-names-add-entities"));
    expect(screen.queryByRole("option", { name: "employee", hidden: true })).toBeNull();
    await userEvent.click(await screen.findByRole("option", { name: "vet", hidden: true }));
    await userEvent.click(await screen.findByRole("option", { name: "customer", hidden: true }));
    await userEvent.click(screen.getByTestId("found-names-apply"));
    await waitFor(() =>
      expect(api.decideFoundNames).toHaveBeenCalledWith(
        [{ entity: "text_person", norm_value: "ada lovelace" }],
        { decision: "add", entities: ["vet", "customer"] },
      ),
    );
  });

  it("makes a name an alias of an entity's row, a closed entity's too", async () => {
    picker.findHubRows.mockResolvedValue({
      rows: [{ entity: "employee", key: "k1", name: "Ada King" }],
      more: false,
    });
    render(<FoundNamesReview onSettings={onSettings} />);
    await pick(2);
    await userEvent.click(screen.getByTestId("found-names-alias"));
    await userEvent.click(screen.getByTestId("found-names-alias-entity"));
    await userEvent.click(await screen.findByRole("option", { name: "employee", hidden: true }));
    await userEvent.click(screen.getByTestId("found-names-alias-row"));
    await userEvent.click(await screen.findByRole("option", { name: "Ada King", hidden: true }));
    await userEvent.click(screen.getByTestId("found-names-apply"));
    await waitFor(() =>
      expect(api.decideFoundNames).toHaveBeenCalledWith(
        [{ entity: "text_person", norm_value: "ada lovelace" }],
        { decision: "alias", entity: "employee", canonical: "Ada King" },
      ),
    );
  });

  it("makes a name an alias of another kept as the same type", async () => {
    api.fetchFoundNames.mockResolvedValue({
      ...FOUND,
      values: [
        name("Cat 2", "text_organization", { approved: true }),
        name("Category 2", "text_organization", {}),
      ],
    });
    render(<FoundNamesReview onSettings={onSettings} />);
    await pick(1);
    await userEvent.click(screen.getByTestId("found-names-alias"));
    await userEvent.click(screen.getByTestId("found-names-alias-name"));
    await userEvent.click(await screen.findByRole("option", { name: "Cat 2", hidden: true }));
    await userEvent.click(screen.getByTestId("found-names-apply"));
    await waitFor(() =>
      expect(api.decideFoundNames).toHaveBeenCalledWith(
        [{ entity: "text_organization", norm_value: "category 2" }],
        { decision: "alias", entity: "text_organization", canonical: "cat 2" },
      ),
    );
  });

  it("says what each decided name resolves to", async () => {
    api.fetchFoundNames.mockResolvedValue({
      ...FOUND,
      values: [
        name("Ada", "text_person", {
          resolved_to: [{ entity: "vet" }, { entity: "employee", canonical: "Ada King" }],
        }),
        name("Cat 2", "text_organization", { approved: true }),
        name("Category 2", "text_organization", { approved: true, alias_of: "cat 2" }),
      ],
    });
    render(<FoundNamesReview onSettings={onSettings} />);
    expect(await screen.findByTestId("found-names-resolved-0")).toHaveTextContent(
      "vet, employee (alias of Ada King)",
    );
    expect(screen.getByTestId("found-names-state-0")).toHaveTextContent("Added");
    expect(screen.getByTestId("found-names-resolved-1")).toHaveTextContent(/^Organization$/);
    expect(screen.getByTestId("found-names-resolved-2")).toHaveTextContent(
      "Organization (alias of Cat 2)",
    );
  });

  it("names the entity a type's names are records of", async () => {
    api.fetchFoundNames.mockResolvedValue({
      ...FOUND,
      choices: {
        ...FOUND.choices,
        text_organization: { own: "organization", against: [], expected: { decision: "keep" } },
      },
    });
    render(<FoundNamesReview onSettings={onSettings} />);
    expect(await screen.findByTestId("found-names-resolved-0")).toHaveTextContent(/^organization$/);
  });

  // REQ-2282 (amended 2026-12-27, NAME ALREADY TAKEN)
  const TAKEN: FoundNames = {
    ...FOUND,
    choices: { text_place: { own: null, against: [], expected: { decision: "keep" } } },
    undecided: [
      {
        type: "place",
        entity: "text_place",
        name: "place",
        separate: "place (from text)",
        terms: [
          { term_id: 7, name: "place", domains: ["*"], is_entity: false, open: true },
          { term_id: 8, name: "place", domains: ["crm"], is_entity: true, open: false },
        ],
      },
    ],
    values: [name("US", "text_place", {})],
  };

  it("offers the existing terms or a separate one, never a closed entity's, and no name of the type is kept first", async () => {
    api.fetchFoundNames.mockResolvedValue(TAKEN);
    api.chooseTypeEntity.mockResolvedValue({ entity: "place" });
    render(<FoundNamesReview onSettings={onSettings} />);
    await pick(0);
    expect(screen.queryByTestId("found-names-accept")).toBeNull();
    expect(screen.getByTestId("found-names-resolved-0")).toHaveTextContent(/^$/);
    expect(screen.getByTestId("found-names-keep")).toBeDisabled();
    // REQ-1968: Save is never disabled by a missing field; its press marks the field and focuses it.
    const term = screen.getByTestId("found-names-choice-term-place");
    expect(term).toBeRequired();
    expect(screen.queryByText("Required")).toBeNull();
    await userEvent.click(screen.getByTestId("found-names-choice-save-place"));
    expect(await screen.findByText("Required")).toBeInTheDocument();
    expect(term).toHaveFocus();
    expect(api.chooseTypeEntity).not.toHaveBeenCalled();
    await userEvent.click(term);
    const closed = await screen.findByRole("option", { name: "place (crm), closed", hidden: true });
    expect(closed).toHaveAttribute("data-combobox-disabled", "true");
    await userEvent.click(
      screen.getByRole("option", { name: "place (Whole organization)", hidden: true }),
    );
    await userEvent.click(screen.getByTestId("found-names-choice-save-place"));
    await waitFor(() => expect(api.chooseTypeEntity).toHaveBeenCalledWith("text_place", 7));
    await waitFor(() => expect(api.fetchFoundNames).toHaveBeenCalledTimes(2));
  });

  it("makes a separate term where that is chosen", async () => {
    api.fetchFoundNames.mockResolvedValue(TAKEN);
    api.chooseTypeEntity.mockResolvedValue({ entity: "place (from text)" });
    render(<FoundNamesReview onSettings={onSettings} />);
    await userEvent.click(await screen.findByTestId("found-names-choice-term-place"));
    await userEvent.click(
      await screen.findByRole("option", { name: "New term: place (from text)", hidden: true }),
    );
    await userEvent.click(screen.getByTestId("found-names-choice-save-place"));
    await waitFor(() => expect(api.chooseTypeEntity).toHaveBeenCalledWith("text_place", null));
  });

  it("rejects a name the scan added at once", async () => {
    render(<FoundNamesReview onSettings={onSettings} />);
    await pick(0);
    await userEvent.click(screen.getByTestId("found-names-reject"));
    await waitFor(() =>
      expect(api.decideFoundNames).toHaveBeenCalledWith(
        [{ entity: "text_organization", norm_value: "cat 2" }],
        { decision: "reject" },
      ),
    );
  });

  it("shows why a decision was refused and keeps the selection", async () => {
    api.decideFoundNames.mockRejectedValue(new Error("No found value"));
    render(<FoundNamesReview onSettings={onSettings} />);
    await pick(2);
    await userEvent.click(screen.getByTestId("found-names-keep"));
    expect(await screen.findByTestId("found-names-problem")).toHaveTextContent("No found value");
    expect(screen.getByTestId("found-names-bulk")).toBeInTheDocument();
  });

  it("tells a reader who is no steward that stewards decide", async () => {
    api.fetchFoundNames.mockResolvedValue({
      can_decide: false,
      choices: {},
      undecided: [],
      hidden_count: 3,
      values: [],
    });
    render(<FoundNamesReview onSettings={onSettings} />);
    expect(await screen.findByTestId("found-names-readonly")).toBeInTheDocument();
    expect(screen.queryByTestId("found-names-table")).toBeNull();
  });
});
