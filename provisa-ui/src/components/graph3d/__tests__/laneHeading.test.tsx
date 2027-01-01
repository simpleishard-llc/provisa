// Copyright (c) 2026 Kenneth Stott
// Canary: 85bde2db-5c47-491a-adaf-3216b8db0a57
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459: the Sources heading names the entity its tables feed, which need not be the term in
// focus: a term that is no entity itself has them told apart for the entity drawn beside it.

import { expect, it, vi } from "vitest";
import { render, screen } from "../../../test-utils/render";
import type { LanesOptions } from "../../provisa-graph/lanes";
import { sourcesByEntity } from "../entitySources";
import type { GraphData } from "../graphModel";
import { laneDiagram } from "../laneDiagram";
import { LaneStage } from "../LaneStage";
import { ENTITIES, PETS } from "./petEntityFixture";

vi.mock("../../provisa-graph/ProvisaGraph", () => ({
  ProvisaGraph: ({ lanes }: { lanes: LanesOptions }) => (
    <ul>
      {(lanes.sections ?? []).map((s) => (
        <li key={s.id}>{s.title}</li>
      ))}
    </ul>
  ),
}));

const SOURCES = sourcesByEntity(ENTITIES);
/** The pets graph where only the pet is an entity. */
const ONE: GraphData = {
  ...PETS,
  nodes: PETS.nodes.map((n) => (n.id === "term:2" ? { ...n, entity: undefined } : n)),
};

const headings = (data: GraphData, focus: string[]) => {
  render(
    <LaneStage
      diagram={laneDiagram(data, data, new Set(), { sources: SOURCES, focus })}
      sources={SOURCES}
      selected={null}
      setSelected={() => undefined}
      hover={null}
      setHover={() => undefined}
      onMore={() => undefined}
      command={null}
      exportName="x"
      testId="x"
    />,
  );
  return screen.getAllByRole("listitem").map((li) => li.textContent);
};

it("names the entity in focus", () => {
  expect(headings(PETS, ["term:1"])).toContain("Sources of pet");
});

it("names the entity drawn beside a term that is none itself", () => {
  expect(headings(ONE, ["term:3"])).toContain("Sources of pet");
});

it("names none while the tables are told apart for several", () => {
  const drawn = headings(PETS, []);
  expect(drawn).toContain("Sources");
  expect(drawn).toContain("Refers to an entity");
});
