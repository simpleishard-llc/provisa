// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 7c4d2a96-1e8b-4f35-b0a7-6d3e9c5f2b18
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-03, AN ENTITY IS A PROPERTY OF ITS TERM): the term detail page has an
// Entity tab editing the term's entity block. Asserted here: a term that is no entity shows its own
// sections alone, with no tabs; a term that is an entity shows Term and Entity tabs; the Entity tab
// reads the entity and shows its panel, and Edit puts the entity's edit form in its place, which
// saves the same block, confirms it with a toast (REQ-2386) and reads it again.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { EntityDetail } from "../../../api/entities";

const api = vi.hoisted(() => ({ fetchEntity: vi.fn() }));
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  ...api,
}));

const toast = vi.hoisted(() => ({ notifySuccess: vi.fn() }));
vi.mock("../../../lib/notifySuccess", () => toast);

vi.mock("../../../pages/context/EntityPanel", () => ({
  EntityPanel: ({ entity, onEdit }: { entity: EntityDetail; onEdit: () => void }) => (
    <div data-testid={`panel-${entity.name}`}>
      <button onClick={onEdit}>edit</button>
    </div>
  ),
}));
vi.mock("../../../pages/context/GoldenRecordsSection", () => ({
  GoldenRecordsSection: ({ entity }: { entity: EntityDetail }) => (
    <div data-testid={`golden-${entity.name}`} />
  ),
}));
vi.mock("../../../pages/context/EntityEditForm", () => ({
  EntityEditForm: ({
    entity,
    onSaved,
  }: {
    entity: EntityDetail;
    onSaved: (requested: number) => Promise<void>;
  }) => (
    <div data-testid={`form-${entity.name}`}>
      <button onClick={() => void onSaved(0)}>save</button>
    </div>
  ),
}));

import { TermDetailTabs } from "../TermEntityTab";

const PARTY = { name: "party", term_id: 7, kind: "resolved" } as EntityDetail;

beforeEach(() => {
  vi.clearAllMocks();
  api.fetchEntity.mockResolvedValue(PARTY);
});

describe("TermDetailTabs", () => {
  it("shows a term that is no entity alone, with no tabs", () => {
    render(
      <TermDetailTabs entity={null}>
        <p data-testid="term-sections">sections</p>
      </TermDetailTabs>,
    );
    expect(screen.getByTestId("term-sections")).toBeInTheDocument();
    expect(screen.queryByTestId("term-detail-tabs")).toBeNull();
    expect(api.fetchEntity).not.toHaveBeenCalled();
  });

  it("edits the term's entity block on its Entity tab", async () => {
    const user = userEvent.setup();
    render(
      <TermDetailTabs entity="party">
        <p data-testid="term-sections">sections</p>
      </TermDetailTabs>,
    );
    expect(screen.getByTestId("term-sections")).toBeInTheDocument();
    await user.click(screen.getByTestId("term-detail-tab-entity"));
    expect(await screen.findByTestId("panel-party")).toBeInTheDocument();
    expect(screen.getByTestId("golden-party")).toBeInTheDocument();
    expect(api.fetchEntity).toHaveBeenCalledWith("party");
    expect(screen.queryByTestId("term-sections")).toBeNull();

    await user.click(screen.getByText("edit"));
    expect(screen.getByTestId("form-party")).toBeInTheDocument();
    await user.click(screen.getByText("save"));
    expect(await screen.findByTestId("panel-party")).toBeInTheDocument();
    // REQ-2386: the save is confirmed by a toast, not an inline banner.
    expect(toast.notifySuccess).toHaveBeenCalledWith("Saved.");
    expect(screen.queryByTestId("term-entity-tab-saved")).toBeNull();
    expect(api.fetchEntity).toHaveBeenCalledTimes(2);
  });
});
