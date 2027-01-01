// Copyright (c) 2026 Kenneth Stott
// Canary: dcf83099-36b4-4b35-bf7a-e1115db141b8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The entity "party" as the Entities page's test reads it: its row in the list, its detail with a
// confirmed identifier, a name and an undecided column, and the relationship that states an edge of it.

import type { EntityDetail, EntitySummary } from "../api/entities";
import type { StatingRelationship } from "../api/entityGraph";
import { grounding } from "./termGrounding";

export const SCAN = {
  state: "built" as const,
  refreshed_at: "2026-11-30 10:00:00",
  built_at: "2026-11-30 10:00:00",
  domains: ["crm"],
  error: null,
};

export const PARTY: EntitySummary = {
  name: "party",
  term_id: 7,
  hub_table_id: -1007,
  text_type: null,
  definition_generated: false,
  kind: "resolved",
  definition: "Someone we deal with",
  normalization: {},
  canonical: [],
  closed: false,
  disclosure: "count",
  survivorship: "most_complete",
  fuzzy_threshold: null,
  name_frequency_threshold: null,
  blocking_keys: null,
  block_size_limit: 1000,
  hub_size_limit: 1000,
  owner: "steward@acme",
  created_at: "2026-11-30T10:00:00Z",
  domains: ["crm"],
  sources: [
    {
      domain_id: "crm",
      table_id: 1,
      table_name: "customers",
      column_name: "email",
      term_id: 7,
      role: "identifier",
      key_space: "email_address",
      survivorship: null,
      separator: null,
    },
  ],
  hidden_sources: 1,
  scan: SCAN,
};

export const EMAIL = grounding({});
export const NAME = grounding({
  column_name: "full_name",
  role: "name",
  key_space: null,
  suggested: { role: "name", key_space: null },
});
export const PENDING = grounding({
  table_id: 2,
  table_name: "accounts",
  domain_id: "billing",
  column_name: "holder",
  role: null,
  key_space: null,
  suggested: { role: "name", key_space: null },
  source: false,
  not_a_source: "role_unconfirmed",
});

export const detail = (canEdit: boolean): EntityDetail => ({
  ...PARTY,
  canonical: [
    { table_id: 1, column_name: "full_name" },
    { table_id: 1, column_name: "email" },
  ],
  can_edit: canEdit,
  // REQ-2281 (amended 2026-12-07): derived from the term, never a grounding's role.
  attributes: [
    {
      attribute: "nickname",
      survivorship: "most_complete",
      columns: [
        {
          domain_id: "crm",
          table_id: 1,
          table_name: "customers",
          column_name: "nick",
          alias: null,
          column_alias: null,
          term_id: 7,
        },
      ],
      hidden_columns: 0,
    },
  ],
  groundings: [EMAIL, NAME, PENDING],
  hidden_groundings: 1,
  kinds: [{ id: "email_address", label: "Email address", numeric: false }],
  aliases: [{ alias: "noreply@x.com", canonical: null, negative: true, reason: "system" }],
  alias_lists: [],
  exclusions: [
    {
      id: 3,
      hub_key: "k1",
      reason: "another Bob",
      excluded_by: "steward@acme",
      reversed: false,
      reversal_reason: null,
      domain_id: null,
      hidden: true,
    },
  ],
});

export const UNALIASED = { alias: null, column_alias: null };
export const STAFF: StatingRelationship = {
  id: "rel-9",
  relationship_id: "rel-9",
  table_id: 21,
  table_name: "staff",
  domain_id: "hr",
  source_column: "employer_id",
  target_table_id: 20,
  target_table_name: "companies",
  target_column: "id",
  alias: null,
  column_alias: null,
  target_alias: "employers",
  target_column_alias: null,
  edge_type: "EMPLOYS",
  from_entity: "company",
  to_entity: "party",
  hierarchical: false,
  origin: "relationship",
  row_entity: "party",
  end_entity: "company",
};
