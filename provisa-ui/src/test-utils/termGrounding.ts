// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 56e51f28-1567-4892-82b2-8c093654141e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { TermGrounding } from "../api/entities";

/** A grounding as the server answers it: crm.customers.email, an identifier, neither its table nor
 * its column aliased. */
export const grounding = (over: Partial<TermGrounding>): TermGrounding => ({
  term_id: 7,
  term_name: "party",
  domain_id: "crm",
  table_id: 1,
  table_name: "customers",
  column_name: "email",
  alias: null,
  column_alias: null,
  data_type: "varchar",
  integer: false,
  text: true,
  value_kind: false,
  key: false,
  role: "identifier",
  key_space: "email_address",
  separator: null,
  text_array: false,
  suggested: { role: "identifier", key_space: "email_address" },
  source: true,
  not_a_source: null,
  attribute: false,
  references: null,
  ...over,
});
