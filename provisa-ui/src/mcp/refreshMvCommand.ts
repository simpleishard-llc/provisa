// Copyright (c) 2026 Kenneth Stott
// Canary: e78b0e5b-e106-4466-be32-8f5c2ddc4290
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { runSql } from "../api/admin";
import { sqlTypedLiteral } from "../components/commands/commandQueries";
import type { ClientToolResult } from "./clientTools";

/** REQ-1008: Polly's refresh_mv, once the person has confirmed it, runs the system command
 *  provisa.refresh_mv as the acting role: the change every surface makes, refused to a role the
 *  command is not granted to and run under the role's own rights. */
export async function refreshMvCommand(mvId: string, role: string): Promise<ClientToolResult> {
  const result = await runSql(
    `SELECT * FROM provisa.refresh_mv(${sqlTypedLiteral("text", mvId)})`,
    role,
  );
  if (result.error !== undefined) return { success: false, message: result.error };
  const [row] = result.rows;
  if (row === undefined) return { success: false, message: "provisa.refresh_mv answered no row." };
  return { success: row.success === true, message: String(row.message) };
}
