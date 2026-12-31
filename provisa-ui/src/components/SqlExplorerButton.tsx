// Copyright (c) 2026 Kenneth Stott
// Canary: 963249b1-5e9c-4e49-80a0-f6087e2064e0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (one visual language as shared components): the one button that takes a SQL field's
// statement to the SQL Explorer, where it is built and run. Handed a registered view, the
// Explorer offers "Update view", which saves the statement back onto that view
// (pages/sql/SqlEditorPanel.tsx). Every admin form's SQL field uses this button
// (components/form/__tests__/sqlFieldGuard.test.ts).

import type { ReactNode } from "react";
import { Button } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { useNavigate } from "react-router-dom";
import type { RegisteredTable } from "../types/admin";
import { Tip } from "./Tip";

interface SqlExplorerButtonProps {
  /** The statement the Explorer opens with, in a new tab. Null or empty, with no view: the
   * Explorer opens as it is. */
  sql: string | null;
  /** The registered view the statement defines; the Explorer then offers to save it back. Its
   * whole row, since the save writes the row back entire: a page that lists only part of each
   * row passes the read of the full one, made on the press. */
  viewTable?: RegisteredTable | (() => Promise<RegisteredTable>);
  /** The button's hover text. */
  tip?: string;
  children: ReactNode;
  "data-testid": string;
}

export function SqlExplorerButton({
  sql,
  viewTable,
  tip,
  children,
  "data-testid": testId,
}: SqlExplorerButtonProps) {
  const navigate = useNavigate();
  const handOff = (sql !== null && sql.trim() !== "") || viewTable !== undefined;

  const open = async () => {
    if (!handOff) {
      navigate("/sql");
      return;
    }
    try {
      const view = typeof viewTable === "function" ? await viewTable() : viewTable;
      // REQ-2281: a generated view's SQL is changed at what generated it, so it opens to be read
      // and run, with no view to save it back onto.
      navigate("/sql", { state: { sql, viewTable: view?.generatedFrom ? undefined : view } });
    } catch (e) {
      notifications.show({ color: "red", message: e instanceof Error ? e.message : String(e) });
    }
  };

  const button = (
    <Button
      data-testid={testId}
      onClick={(e) => {
        // Inside a clickable row or panel head, the press is the button's alone.
        e.stopPropagation();
        void open();
      }}
    >
      {children}
    </Button>
  );
  return tip ? <Tip text={tip}>{button}</Tip> : button;
}
