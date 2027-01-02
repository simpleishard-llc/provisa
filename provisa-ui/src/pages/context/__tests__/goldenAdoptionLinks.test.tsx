// Copyright (c) 2026 Kenneth Stott
// Canary: 5f0c2d1e-83a7-4b69-9d14-e6b7c0a92f38
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2252 (amended 2026-11-22): a table's links appear as soon as it is registered, without a
// reload. Adopting golden records registers a table over REST, after the ontology pages read what
// the role is served: the table's panel then offered Cypher alone, whose schema only the panel
// reads. Everything between the form and the panel is real; only the server's answers are given.

import { afterEach, beforeEach, expect, it, vi } from "vitest";
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({
    capabilities: ["chat", "query_development", "table_registration"],
    role: { id: "steward" },
  }),
}));
import userEvent from "@testing-library/user-event";
import { render, screen, waitFor } from "../../../test-utils/render";
import type { EntityDetail } from "../../../api/entities";
import type { RegisteredTable, Source } from "../../../types/admin";
import { metaReader } from "../../../api/metaGraph";
import { IdentityRead } from "../../tables/TableSectionsRead";
import { GoldenRecordsSection } from "../GoldenRecordsSection";

const ROLE = "steward";
const BUILT = "2026-12-12T09:00:00+00:00";
const PET = {
  name: "pet",
  scan: { state: "built", refreshed_at: BUILT, built_at: BUILT, domains: [], error: null },
} as unknown as EntityDetail;
const GOLDEN_PET = {
  id: 7,
  sourceId: "__derived__",
  schemaName: "views",
  tableName: "golden_pet",
  domainId: "crm",
  alias: null,
  gqlNamingConvention: null,
  rootFields: { selectByPk: null, selectAggregate: null },
  description: null,
  draft: false,
  region: null,
  apiEndpoint: null,
  columns: [],
} as unknown as RegisteredTable;

let adopted: Record<string, unknown> | null = null;

const introspection = () => ({
  __schema: {
    queryType: { name: "Query" },
    types: [
      {
        name: "Query",
        fields: adopted
          ? [
              {
                name: "crm__goldenPet",
                type: {
                  kind: "LIST",
                  name: null,
                  ofType: { kind: "OBJECT", name: "CrmGoldenPet" },
                },
              },
            ]
          : [],
      },
      ...(adopted
        ? [
            {
              name: "CrmGoldenPet",
              fields: [{ name: "hubKey", type: { kind: "SCALAR", name: "String" } }],
            },
          ]
        : []),
    ],
  },
});

const graphSchema = () => ({
  node_labels: adopted
    ? [{ table_id: 7, label: "GoldenPet", properties: [], native_filter_columns: [] }]
    : [],
  relationship_types: [],
  root_fields: adopted
    ? [{ domain_id: "crm", table_name: "golden_pet", graphql_field: "crm__goldenPet" }]
    : [],
});

const golden = () => ({
  views: adopted
    ? [
        {
          table_id: 7,
          domain_id: "crm",
          table_name: "golden_pet",
          made_by: "ann",
          made_at: BUILT,
          refresh_interval: 300,
          relationships: [],
          kept: [],
          kept_hidden: 0,
        },
      ]
    : [],
  hidden_count: 0,
  domains: ["crm"],
  request_domains: [],
  built: true,
});

function answer(url: string, init?: RequestInit): Response {
  const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });
  if (url.endsWith("/admin/entities/pet/golden")) {
    if (init?.method !== "POST") return json(golden());
    adopted = JSON.parse(String(init.body)) as Record<string, unknown>;
    return json({ entity: "pet", domain_id: "crm", table_name: "golden_pet", request: null });
  }
  if (url.endsWith("/admin/entities/pet/golden/tags?domain_id=crm")) return json({ tags: [] });
  if (url === "/data/graphql") return json({ data: introspection() });
  if (url === "/data/graph-schema") return json(graphSchema());
  return new Response("not served here", { status: 404 });
}

beforeEach(() => {
  adopted = null;
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string, init?: RequestInit) => Promise.resolve(answer(String(url), init))),
  );
});
afterEach(() => vi.unstubAllGlobals());

it("links a golden record table adopted a moment before on every surface it is served", async () => {
  // An ontology page has read what the role is served, before the table is made.
  expect((await metaReader(ROLE)).roots.size).toBe(0);
  const section = render(<GoldenRecordsSection entity={PET} />);
  await userEvent.click(await screen.findByTestId("entity-golden-adopt"));
  const name = await screen.findByTestId("golden-name");
  await userEvent.clear(name);
  await userEvent.type(name, "golden_pet");
  await userEvent.click(screen.getByTestId("golden-save"));
  await waitFor(() =>
    expect(adopted).toEqual({
      domain_id: "crm",
      table_name: "golden_pet",
      refresh_interval: 300,
      declined_tags: [],
    }),
  );
  await screen.findByTestId("entity-golden-7");
  section.unmount();

  render(
    <IdentityRead
      table={GOLDEN_PET}
      source={{ id: "__derived__", type: "postgresql" } as Source}
      actingRole={ROLE}
    />,
  );
  for (const surface of ["cypher", "sql", "graphql", "rest", "grpc", "jsonapi", "mcp"])
    expect(await screen.findByTestId(`table-identity-query-${surface}`)).toBeInTheDocument();
});
