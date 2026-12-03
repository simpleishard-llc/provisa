// Copyright (c) 2026 Kenneth Stott
// Canary: 8d3f6a21-9c47-4e15-b0a8-5e2c7d1f4b96
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2281 (amended 2026-12-01): the Entities page's Review tab, in relationship discovery's layout.
// Asserted here: the waiting relationships by score with the thresholds line, each scored with its
// signals or saying why it is not (a failed guess, no type connecting its entities); the guess
// preselected as its type; a steward accepting the rows selected in one step with the types
// chosen, and rejecting them only with a reason; an automatic application undone and a rejection
// reopened; a reader without the right deciding nothing; the Settings thresholds saved by an org
// administrator as fractions.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { EdgeReview, EdgeReviewItem } from "../../../api/entityGraph";

const auth = vi.hoisted(() => ({ capabilities: ["glossary_read"], role: { id: "steward" } }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));

const api = vi.hoisted(() => ({
  fetchEdgeReview: vi.fn(),
  acceptEdgeTypes: vi.fn(),
  rejectEdgeRelationships: vi.fn(),
  undoEdgeType: vi.fn(),
  reopenEdgeRelationship: vi.fn(),
  fetchEdgeThresholds: vi.fn(),
  saveEdgeThresholds: vi.fn(),
}));
vi.mock("../../../api/entityGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityGraph")>()),
  ...api,
}));

import { EdgeThresholdsForm, EntityEdgeReview } from "../EntityEdgeReview";

function item(id: string, over: Partial<EdgeReviewItem> = {}): EdgeReviewItem {
  return {
    relationship_id: id,
    alias: null,
    domain_id: "gleif",
    table_id: 3,
    table_name: "level2",
    source_column: id,
    target_table_id: 4,
    target_table_name: "level1",
    target_column: "lei",
    cardinality: "many-to-one",
    relation_kind_confirmed: false,
    row_entity: "lei",
    end_entity: "lei",
    options: ["PARENT_OF", "CHILD_OF"],
    own_type: `BELONGS_TO_${id.toUpperCase()}`,
    own_inverse: `INVERSE_OF_BELONGS_TO_${id.toUpperCase()}`,
    own_name: `BELONGS_TO_${id.toUpperCase()}`,
    state: "review",
    edge_type: null,
    guess: "CHILD_OF",
    confidence: 0.95,
    guess_error: null,
    signals: {
      confidence: 0.95,
      domain_fit: 1,
      shape_fit: 0.25,
      resolution: null,
      agreement: null,
    },
    score: 0.62,
    auto_undone: false,
    reason: null,
    ...over,
  };
}

function review(over: Partial<EdgeReview> = {}): EdgeReview {
  return {
    items: [
      item("parent"),
      item("owner", { score: 0.8, guess: "PARENT_OF" }),
      item("failed", { score: null, signals: null, guess: null, guess_error: "no key" }),
      item("region", {
        end_entity: "region",
        options: [],
        state: "conflict",
        own_type: null,
        own_inverse: null,
        guess: null,
        score: null,
        signals: null,
      }),
    ],
    applied: [item("auto", { state: "auto", edge_type: "CHILD_OF", score: 0.95 })],
    rejected: [item("gone", { state: "rejected", reason: "wrong" })],
    typed: [],
    hidden_count: 1,
    thresholds: { auto_threshold: 0.9, floor: 0.3, can_edit: false },
    types: [],
    can_decide: true,
    ...over,
  };
}

const SCAN = {
  state: "built" as const,
  refreshed_at: null,
  built_at: null,
  domains: [],
  error: null,
};

beforeEach(() => {
  vi.clearAllMocks();
  api.fetchEdgeReview.mockResolvedValue(review());
  api.acceptEdgeTypes.mockResolvedValue({ accepted: [], scan: SCAN });
  api.rejectEdgeRelationships.mockResolvedValue({ rejected: [], scan: SCAN });
  api.undoEdgeType.mockResolvedValue({ undone: "auto", scan: SCAN });
  api.reopenEdgeRelationship.mockResolvedValue({ reopened: "gone", scan: SCAN });
});

describe("EntityEdgeReview", () => {
  it("lists the waiting relationships by score with the thresholds and why one is unscored", async () => {
    render(<EntityEdgeReview />);
    await screen.findByTestId("entity-review-item-parent");
    expect(screen.getByTestId("entity-review-thresholds").textContent).toContain("90%");
    expect(screen.getByTestId("entity-review-thresholds").textContent).toContain("30%");
    const rows = within(screen.getByTestId("entity-review-table"))
      .getAllByTestId(/^entity-review-item-/)
      .map((r) => r.getAttribute("data-testid"));
    expect(rows.slice(0, 2)).toEqual(["entity-review-item-owner", "entity-review-item-parent"]);
    const score = screen.getByTestId("entity-review-score-parent");
    expect(score.textContent).toBe("62%");
    expect(score.getAttribute("title")).toContain("25%");
    expect(screen.getByTestId("entity-review-error-failed").textContent).toContain("no key");
    // REQ-2371 (amended 2026-12-02): each row shows its own name, the name its edges carry until
    // it is unified; an own name a type relating other entities holds says it yields no edges.
    expect(screen.getByTestId("entity-review-own-parent").textContent).toBe("BELONGS_TO_PARENT");
    expect(screen.getByTestId("entity-review-conflict-region")).toBeInTheDocument();
    expect(screen.getByTestId("entity-review-add-type-region")).toBeInTheDocument();
    expect(screen.getByTestId("entity-review-type-parent")).toHaveValue("CHILD_OF");
    expect(screen.getByTestId("entity-review-hidden").textContent).toContain("1");
  });

  it("accepts the rows selected in one step with the types chosen", async () => {
    render(<EntityEdgeReview />);
    const parent = await screen.findByTestId("entity-review-item-parent");
    const owner = screen.getByTestId("entity-review-item-owner");
    await userEvent.click(within(parent).getByRole("checkbox"));
    await userEvent.click(within(owner).getByRole("checkbox"));
    await userEvent.click(screen.getByTestId("entity-review-accept"));
    expect(api.acceptEdgeTypes).toHaveBeenCalledWith({ parent: "CHILD_OF", owner: "PARENT_OF" });
    expect(api.fetchEdgeReview).toHaveBeenCalledTimes(2);
  });

  it("rejects the rows selected only with a reason", async () => {
    render(<EntityEdgeReview />);
    const parent = await screen.findByTestId("entity-review-item-parent");
    await userEvent.click(within(parent).getByRole("checkbox"));
    await userEvent.click(screen.getByTestId("entity-review-reject"));
    expect(api.rejectEdgeRelationships).not.toHaveBeenCalled();
    await userEvent.type(screen.getByTestId("entity-review-reason"), "not a hierarchy");
    await userEvent.click(screen.getByTestId("entity-review-reject"));
    expect(api.rejectEdgeRelationships).toHaveBeenCalledWith(["parent"], "not a hierarchy");
  });

  it("undoes an automatic application and reopens a rejection", async () => {
    render(<EntityEdgeReview />);
    await userEvent.click(await screen.findByTestId("entity-review-undo-auto"));
    expect(api.undoEdgeType).toHaveBeenCalledWith("auto");
    await userEvent.click(await screen.findByTestId("entity-review-reopen-gone"));
    expect(api.reopenEdgeRelationship).toHaveBeenCalledWith("gone");
  });

  it("decides nothing for a reader without the steward's right", async () => {
    api.fetchEdgeReview.mockResolvedValue(review({ can_decide: false }));
    render(<EntityEdgeReview />);
    const parent = await screen.findByTestId("entity-review-item-parent");
    expect(within(parent).queryByRole("checkbox")).toBeNull();
    expect(screen.getByTestId("entity-review-type-parent")).toBeDisabled();
    expect(screen.queryByTestId("entity-review-undo-auto")).toBeNull();
    expect(screen.queryByTestId("entity-review-reopen-gone")).toBeNull();
  });
});

describe("EdgeThresholdsForm", () => {
  it("saves the thresholds as fractions for an org administrator", async () => {
    api.fetchEdgeThresholds.mockResolvedValue({ auto_threshold: 0.9, floor: 0.3, can_edit: true });
    api.saveEdgeThresholds.mockResolvedValue({ auto_threshold: 0.8, floor: 0.2, can_edit: true });
    render(<EdgeThresholdsForm />);
    const auto = await screen.findByTestId("entity-thresholds-auto");
    expect(auto).toHaveValue("90%");
    await userEvent.clear(auto);
    await userEvent.type(auto, "80");
    const floor = screen.getByTestId("entity-thresholds-floor");
    await userEvent.clear(floor);
    await userEvent.type(floor, "20");
    await userEvent.click(screen.getByTestId("entity-thresholds-save"));
    expect(api.saveEdgeThresholds).toHaveBeenCalledWith({ auto_threshold: 0.8, floor: 0.2 });
    expect(await screen.findByTestId("entity-thresholds-saved")).toBeInTheDocument();
  });
});
