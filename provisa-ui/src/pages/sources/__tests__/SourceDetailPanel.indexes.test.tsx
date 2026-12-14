// Copyright (c) 2026 Kenneth Stott
// Canary: 5c3ce638-a504-4b5d-8a96-f56a261d95cd
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2404: a source whose indexes could not be read says so, with the reason.

import { describe, it, expect, vi } from "vitest";
import { render, screen } from "../../../test-utils/render";
import type { Source } from "../../../types/admin";

vi.mock("../../../hooks/useAdminQueries", () => ({
  useRefreshKaggleSource: () => ({ refreshKaggleSource: vi.fn(), loading: false }),
}));

import { SourceDetailPanel } from "../SourceDetailPanel";

function panel(indexesUnread: string | null) {
  const s = { id: "warehouse", type: "postgresql", indexesUnread } as unknown as Source;
  render(
    <SourceDetailPanel
      s={s}
      fields={null}
      onEdit={vi.fn()}
      onDuplicate={vi.fn()}
      onNavigate={vi.fn()}
      onDelete={vi.fn()}
      onWithdraw={vi.fn()}
      onPutBack={vi.fn()}
      putBackRegions={null}
    />,
  );
}

describe("SourceDetailPanel indexes", () => {
  it("gives the reason its indexes could not be read", () => {
    panel("permission denied for table pg_index");
    expect(screen.getByTestId("source-detail-indexes-unread")).toHaveTextContent(
      "Its indexes could not be read, so nested lists are read as if its tables had none: permission denied for table pg_index",
    );
  });

  it("says nothing where they were read", () => {
    panel(null);
    expect(screen.queryByTestId("source-detail-indexes-unread")).toBeNull();
  });
});
