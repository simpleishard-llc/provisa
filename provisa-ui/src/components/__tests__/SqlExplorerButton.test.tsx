// Copyright (c) 2026 Kenneth Stott
// Canary: 373fa293-8a92-4ddd-a52b-460ea411f536
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277: the shared SQL Explorer button hands the field's SQL (and its view, when it edits
// one) to the Explorer; with neither it opens the Explorer as it is.

import { beforeEach, describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, waitFor } from "../../test-utils/render";
import type { RegisteredTable } from "../../types/admin";

const navigate = vi.fn();
vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => navigate,
}));

import { SqlExplorerButton } from "../SqlExplorerButton";

const VIEW = { id: 4, tableName: "v", viewSql: "select 2" } as unknown as RegisteredTable;

beforeEach(() => navigate.mockClear());

describe("SqlExplorerButton", () => {
  it("hands the SQL typed so far to the Explorer", () => {
    render(
      <SqlExplorerButton sql="select 1" data-testid="go">
        Open
      </SqlExplorerButton>,
    );
    fireEvent.click(screen.getByTestId("go"));
    expect(navigate).toHaveBeenCalledWith("/sql", {
      state: { sql: "select 1", viewTable: undefined },
    });
  });

  it("opens the Explorer as it is when there is no SQL and no view", () => {
    render(
      <SqlExplorerButton sql="  " data-testid="go">
        Open
      </SqlExplorerButton>,
    );
    fireEvent.click(screen.getByTestId("go"));
    expect(navigate).toHaveBeenCalledWith("/sql");
  });

  it("hands a view, read on the press when it is passed as a read", async () => {
    const read = vi.fn(async () => VIEW);
    render(
      <SqlExplorerButton sql="select 2" viewTable={read} data-testid="go">
        Edit
      </SqlExplorerButton>,
    );
    fireEvent.click(screen.getByTestId("go"));
    await waitFor(() =>
      expect(navigate).toHaveBeenCalledWith("/sql", {
        state: { sql: "select 2", viewTable: VIEW },
      }),
    );
    expect(read).toHaveBeenCalledTimes(1);
  });
});
