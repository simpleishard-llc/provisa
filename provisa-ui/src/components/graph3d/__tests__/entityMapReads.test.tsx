// Copyright (c) 2026 Kenneth Stott
// Canary: ea867a0a-0dc1-4898-b007-df03aabda5fe
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-23): the entity map waits for the table relationships between its
// entities, and says so when they cannot be read; it is never drawn without them.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, render, screen } from "../../../test-utils/render";

const api = vi.hoisted(() => ({ fetchStatingRelationships: vi.fn() }));
vi.mock("../../../api/entityGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityGraph")>()),
  ...api,
}));
vi.mock("../useOntology", async (importOriginal) => {
  const all = {
    nodes: [{ id: "term:1", type: "term", label: "pet", entity: "resolved" }],
    edges: [],
  };
  return {
    ...(await importOriginal<typeof import("../useOntology")>()),
    useOntology: () => ({
      read: { all, error: null, done: true },
      drawn: all,
      query: () => ({ all }),
    }),
  };
});
vi.mock("../useFocusCatalog", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../useFocusCatalog")>()),
  useFocusCatalog: () => ({ options: [], error: null }),
}));
vi.mock("../GraphExplorer", () => ({
  GraphExplorer: ({ entityMap }: { entityMap: { name: string }[] | null }) => (
    <div data-testid="explorer">{entityMap === null ? "no map" : entityMap.map((l) => l.name)}</div>
  ),
}));

import { EntityMap } from "../OntologyGraph";

const show = () =>
  render(
    <EntityMap
      focus={null}
      entity={null}
      asked={0}
      onEntity={() => undefined}
      recordsOf={() => null}
    />,
  );

beforeEach(() => vi.clearAllMocks());

describe("the entity map's relationships", () => {
  it("waits for them, then draws them", async () => {
    let answer: (r: unknown) => void = () => undefined;
    api.fetchStatingRelationships.mockReturnValue(new Promise((done) => (answer = done)));
    show();
    expect(await screen.findByTestId("entity-map-loading")).toBeInTheDocument();
    expect(screen.queryByTestId("explorer")).toBeNull();
    await act(async () =>
      answer({
        relationships: [
          { edge_type: "LITTERMATE", from_entity: "pet", to_entity: "pet", hierarchical: false },
        ],
        hidden_count: 0,
      }),
    );
    expect(await screen.findByTestId("explorer")).toHaveTextContent("LITTERMATE");
  });

  it("says they cannot be read", async () => {
    api.fetchStatingRelationships.mockRejectedValue(new Error("refused"));
    show();
    expect(await screen.findByTestId("entity-map-error")).toHaveTextContent("refused");
    expect(screen.queryByTestId("explorer")).toBeNull();
  });
});
