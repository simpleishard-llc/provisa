// Copyright (c) 2026 Kenneth Stott
// Canary: 3e8c5a17-b2d4-4f69-8071-9ac6e4d2b850
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2281 rule 12: the Entities page's Alias review tab lists each suggested alias with its score
// and the canonical name it would stand for; a steward accepts or declines the rows selected, and
// nothing is applied before that.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { AliasReview } from "../../../api/entities";

const auth = vi.hoisted(() => ({ capabilities: ["glossary_read"], role: { id: "analyst" } }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));

const api = vi.hoisted(() => ({
  fetchAliasReview: vi.fn(),
  acceptAliases: vi.fn(),
  declineAliases: vi.fn(),
}));
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  ...api,
}));
const toast = vi.hoisted(() => ({ notifySuccess: vi.fn() }));
vi.mock("../../../lib/notifySuccess", () => toast);

import { EntityAliasReview } from "../EntityAliasReview";

const at = (kind: "fuzzy" | "column", column_name: string) => ({
  kind,
  domain_id: "crm",
  table_name: "customers",
  column_name,
});

const REVIEW: AliasReview = {
  can_decide: true,
  suggestions: [
    {
      entity: "party",
      alias: "Acme Wigdets",
      score: 0.84,
      options: [
        { canonical: "Acme Widgets", score: 0.84, signals: { match: 0.84 } },
        { canonical: "Acme Wickets", score: 0.5, signals: { match: 0.5 } },
      ],
      seen: [at("fuzzy", "name")],
    },
    {
      entity: "party",
      alias: "Acmee",
      score: 0.7,
      options: [{ canonical: "Acme", score: 0.7, signals: { similarity: 0.8, confidence: 0.61 } }],
      seen: [{ kind: "mention", domain_id: null, table_name: null, column_name: null }],
    },
  ],
  hidden_count: 2,
};

const pick = async (n: number) =>
  userEvent.click(
    within(await screen.findByTestId(`entity-alias-review-item-${n}`)).getByRole("checkbox"),
  );

beforeEach(() => {
  vi.clearAllMocks();
  api.fetchAliasReview.mockResolvedValue(REVIEW);
  api.acceptAliases.mockResolvedValue({ accepted: 1 });
  api.declineAliases.mockResolvedValue({ declined: 1 });
});

describe("EntityAliasReview", () => {
  it("lists each suggestion with its score, its signals and where the name was seen", async () => {
    render(<EntityAliasReview />);
    const row = await screen.findByTestId("entity-alias-review-item-0");
    expect(within(row).getByText("Acme Wigdets")).toBeInTheDocument();
    expect(screen.getByTestId("entity-alias-review-score-0")).toHaveTextContent("84%");
    expect(screen.getByTestId("entity-alias-review-seen-0")).toHaveTextContent(
      "crm.customers.name (near match)",
    );
    expect(screen.getByTestId("entity-alias-review-score-1")).toHaveAttribute(
      "title",
      "Name similarity: 80%, Model confidence: 61%",
    );
    expect(screen.getByTestId("entity-alias-review-seen-1")).toHaveTextContent("Scanned text");
    expect(screen.getByTestId("entity-alias-review-canonical-1")).toHaveTextContent("Acme");
    expect(screen.getByTestId("entity-alias-review-hidden")).toHaveTextContent(
      "Hidden from your role: 2",
    );
    // Nothing is decided by reading.
    expect(screen.queryByTestId("entity-alias-review-bulk")).toBeNull();
    expect(api.acceptAliases).not.toHaveBeenCalled();
  });

  it("accepts the rows selected as aliases of the canonical name picked", async () => {
    render(<EntityAliasReview />);
    await pick(0);
    const select = within(screen.getByTestId("entity-alias-review-canonical-0")).getByRole(
      "textbox",
    );
    expect(select).toHaveValue("Acme Widgets (84%)");
    await userEvent.click(select);
    await userEvent.click(await screen.findByText("Acme Wickets (50%)"));
    await userEvent.click(screen.getByTestId("entity-alias-review-accept"));
    await waitFor(() =>
      expect(api.acceptAliases).toHaveBeenCalledWith([
        { entity: "party", alias: "Acme Wigdets", canonical: "Acme Wickets" },
      ]),
    );
    expect(toast.notifySuccess).toHaveBeenCalledWith("Aliases added: 1.");
    expect(api.fetchAliasReview).toHaveBeenCalledTimes(2);
  });

  it("declines the rows selected only with a reason", async () => {
    render(<EntityAliasReview />);
    await pick(1);
    await userEvent.click(screen.getByTestId("entity-alias-review-decline"));
    expect(api.declineAliases).not.toHaveBeenCalled();
    await userEvent.type(screen.getByTestId("entity-alias-review-reason"), "another firm");
    await userEvent.click(screen.getByTestId("entity-alias-review-decline"));
    await waitFor(() =>
      expect(api.declineAliases).toHaveBeenCalledWith(
        [{ entity: "party", alias: "Acmee" }],
        "another firm",
      ),
    );
  });

  it("shows why a decision was refused and keeps the selection", async () => {
    api.acceptAliases.mockRejectedValue(new Error("'Acme' is itself an alias"));
    render(<EntityAliasReview />);
    await pick(1);
    await userEvent.click(screen.getByTestId("entity-alias-review-accept"));
    expect(await screen.findByTestId("entity-alias-review-problem")).toHaveTextContent(
      "'Acme' is itself an alias",
    );
    expect(screen.getByTestId("entity-alias-review-bulk")).toBeInTheDocument();
  });

  it("tells a reader who is no steward that the stewards decide", async () => {
    api.fetchAliasReview.mockResolvedValue({ can_decide: false, suggestions: [], hidden_count: 0 });
    render(<EntityAliasReview />);
    expect(await screen.findByTestId("entity-alias-review-readonly")).toHaveTextContent(
      "Stewards of the Entities domain decide alias suggestions.",
    );
    expect(screen.queryByTestId("entity-alias-review-table")).toBeNull();
  });
});
