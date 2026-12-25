// Copyright (c) 2026 Kenneth Stott
// Canary: f43187c5-1882-400f-8a62-016b1b67039b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 rule 2 (amended 2026-12-03, THE KIND DECIDES THE TERM EDGE): the term edge list shows
// the edges table relationships' kinds propose, marked Proposed, each with a Confirm action for a
// curator that confirms it as proposed (no type is picked). A confirmed edge is shown plainly; a
// reader who may not curate sees the mark and no action. A PART_OF or RELATED_TO edge from a term
// to itself is listed once. A curator may reject a proposal instead; a rejected edge is listed only
// under Rejected, where a curator restores it to a proposal.

import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../../test-utils/render";
import i18n from "../../../i18n";
import type { GlossaryEdge, GlossaryRejectedEdge, GlossaryTermDetail } from "../../../api/glossary";
import { GlossaryRelationships } from "../GlossaryRelationships";

const t = i18n.getFixedT("en");

const edge = (over: Partial<GlossaryEdge>): GlossaryEdge => ({
  term_id: 2,
  rel_type: "PART_OF",
  alias: null,
  status: "confirmed",
  name: "order",
  domains: ["sales"],
  ...over,
});

const detail = (
  edges_out: GlossaryEdge[],
  edges_in: GlossaryEdge[] = [],
  edges_rejected: GlossaryRejectedEdge[] = [],
) =>
  ({
    id: 1,
    name: "order line",
    domains: ["sales"],
    edges_out,
    edges_in,
    uncovered: [],
    table_relationships: [],
    edges_rejected,
  }) as unknown as GlossaryTermDetail;

type Move = (from: number, to: number, rel: GlossaryEdge["rel_type"]) => Promise<void>;

const view = (
  shown: GlossaryTermDetail,
  confirmGlossaryEdge?: Move,
  more: { rejectGlossaryEdge?: Move; restoreGlossaryEdge?: Move } = {},
) => (
  <GlossaryRelationships
    detail={shown}
    canEdit={false}
    relEditMode={false}
    relTypeOptions={[]}
    otherTermOptions={[]}
    edgeTermId={null}
    setEdgeTermId={() => undefined}
    edgeRelType={null}
    setEdgeRelType={() => undefined}
    edgeFlipped={false}
    setEdgeFlipped={() => undefined}
    navigateToTerm={vi.fn()}
    act={async (fn) => fn()}
    relLabel={(_o, relType) => relType}
    t={t}
    retypeGlossaryEdge={vi.fn()}
    removeGlossaryEdge={vi.fn()}
    addGlossaryEdge={vi.fn()}
    confirmGlossaryEdge={confirmGlossaryEdge}
    rejectGlossaryEdge={more.rejectGlossaryEdge}
    restoreGlossaryEdge={more.restoreGlossaryEdge}
  />
);

describe("proposed term edges", () => {
  it("marks a proposed edge and confirms it as proposed", async () => {
    const confirm = vi.fn().mockResolvedValue(undefined);
    render(
      view(
        detail(
          [edge({ status: "proposed" })],
          [edge({ term_id: 3, name: "status", rel_type: "VALID_VALUE_OF", status: "proposed" })],
        ),
        confirm,
      ),
    );
    expect(screen.getByTestId("glossary-edge-out-proposed-2-PART_OF")).toHaveTextContent(
      "Proposed",
    );
    fireEvent.click(screen.getByTestId("glossary-edge-out-confirm-2-PART_OF"));
    await waitFor(() => expect(confirm).toHaveBeenCalledWith(1, 2, "PART_OF"));
    // An incoming proposal is confirmed from its own from term.
    fireEvent.click(screen.getByTestId("glossary-edge-in-confirm-3-VALID_VALUE_OF"));
    await waitFor(() => expect(confirm).toHaveBeenCalledWith(3, 1, "VALID_VALUE_OF"));
  });

  it("shows a confirmed edge without a mark or an action", () => {
    render(view(detail([edge({})]), vi.fn(), { rejectGlossaryEdge: vi.fn() }));
    expect(screen.queryByTestId("glossary-edge-out-proposed-2-PART_OF")).toBeNull();
    expect(screen.queryByTestId("glossary-edge-out-confirm-2-PART_OF")).toBeNull();
    expect(screen.queryByTestId("glossary-edge-out-reject-2-PART_OF")).toBeNull();
  });

  it("offers no Confirm or Reject to a reader who may not curate", () => {
    render(view(detail([edge({ status: "proposed" })])));
    expect(screen.getByTestId("glossary-edge-out-proposed-2-PART_OF")).toBeInTheDocument();
    expect(screen.queryByTestId("glossary-edge-out-confirm-2-PART_OF")).toBeNull();
    expect(screen.queryByTestId("glossary-edge-out-reject-2-PART_OF")).toBeNull();
  });

  it("rejects a proposed edge from its own from term, beside Confirm", async () => {
    const reject = vi.fn().mockResolvedValue(undefined);
    render(
      view(
        detail(
          [edge({ status: "proposed" })],
          [edge({ term_id: 3, name: "status", rel_type: "VALID_VALUE_OF", status: "proposed" })],
        ),
        vi.fn(),
        { rejectGlossaryEdge: reject },
      ),
    );
    expect(screen.getByTestId("glossary-edge-out-reject-2-PART_OF")).toHaveTextContent("Reject");
    fireEvent.click(screen.getByTestId("glossary-edge-out-reject-2-PART_OF"));
    await waitFor(() => expect(reject).toHaveBeenCalledWith(1, 2, "PART_OF"));
    fireEvent.click(screen.getByTestId("glossary-edge-in-reject-3-VALID_VALUE_OF"));
    await waitFor(() => expect(reject).toHaveBeenCalledWith(3, 1, "VALID_VALUE_OF"));
  });

  it("lists rejected edges only under Rejected, each restorable by a curator", async () => {
    const restore = vi.fn().mockResolvedValue(undefined);
    const rejected: GlossaryRejectedEdge[] = [
      { ...edge({ status: "rejected" }), direction: "out" },
      {
        ...edge({ term_id: 3, name: "status", rel_type: "VALID_VALUE_OF", status: "rejected" }),
        direction: "in",
      },
    ];
    render(view(detail([], [], rejected), vi.fn(), { restoreGlossaryEdge: restore }));
    expect(screen.queryByTestId("glossary-edge-out-2-PART_OF")).toBeNull();
    expect(screen.getByTestId("glossary-edges-rejected")).toHaveTextContent("Rejected");
    expect(screen.getByTestId("glossary-edge-rejected-out-2-PART_OF")).toHaveTextContent(
      "order line",
    );
    fireEvent.click(screen.getByTestId("glossary-edge-restore-out-2-PART_OF"));
    await waitFor(() => expect(restore).toHaveBeenCalledWith(1, 2, "PART_OF"));
    fireEvent.click(screen.getByTestId("glossary-edge-restore-in-3-VALID_VALUE_OF"));
    await waitFor(() => expect(restore).toHaveBeenCalledWith(3, 1, "VALID_VALUE_OF"));
  });

  it("shows rejected edges without Restore to a reader who may not curate", () => {
    const rejected: GlossaryRejectedEdge[] = [
      { ...edge({ status: "rejected" }), direction: "out" },
    ];
    render(view(detail([], [], rejected)));
    expect(screen.getByTestId("glossary-edge-rejected-out-2-PART_OF")).toBeInTheDocument();
    expect(screen.queryByTestId("glossary-edge-restore-out-2-PART_OF")).toBeNull();
  });

  it("lists an edge from the term to itself once", () => {
    const self = edge({ term_id: 1, name: "order line", rel_type: "RELATED_TO" });
    render(view(detail([self], [self])));
    expect(screen.getByTestId("glossary-edge-out-1-RELATED_TO")).toBeInTheDocument();
    expect(screen.queryByTestId("glossary-edge-in-1-RELATED_TO")).toBeNull();
  });
});
