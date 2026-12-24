// Copyright (c) 2026 Kenneth Stott
// Canary: 7d463a50-95a0-42c3-9582-a30f207a4d33
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459 (amended 2026-12-24): the detail panel of the entity map and of the ontology graph lists an
// entity's columns in two groups, its sources by their role and what refers to it, never IS; and no
// link it draws leads to the address already shown -- on the map the entity's own row leads to the
// entity's panel, on the ontology graph to the map.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { useLocation } from "react-router-dom";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import { ENTITIES, PETS } from "./petEntityFixture";

const api = vi.hoisted(() => ({ fetchEntities: vi.fn() }));
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  ...api,
}));
vi.mock("../LaneStage", () => ({ LaneStage: () => <div data-testid="x-lanes" /> }));

import { GraphExplorer } from "../GraphExplorer";
import { ONTOLOGY_SCOPE } from "../graphModel";

const Address = () => {
  const { pathname, search } = useLocation();
  return <output data-testid="address">{pathname + search}</output>;
};

const open = async (map: boolean, selected: string, address: string) => {
  const view = render(
    <>
      <Address />
      <GraphExplorer
        data={PETS}
        scope={ONTOLOGY_SCOPE}
        preset="ontology"
        focus="term:1"
        selected={selected}
        depth={2}
        settingsKey={{ kind: map ? "map" : "ontology", subject: null }}
        exportName="x"
        entityMap={map ? [] : null}
        opensFlat
        testId="x"
      />
    </>,
    { initialEntries: [address] },
  );
  await screen.findByTestId("x-lanes");
  await screen.findByTestId("x-detail");
  return view;
};

const rows = (group: string) =>
  [...screen.getByTestId(`x-group-${group}`).querySelectorAll(".p3d-row")].map((r) =>
    r.textContent?.replace(/\u00a0|\u200b/g, " ").trim(),
  );

beforeEach(() => {
  window.localStorage.clear();
  api.fetchEntities.mockReset().mockResolvedValue({ can_create: false, entities: ENTITIES });
});

describe.each([
  ["the entity map", true, "/context/entities?tab=map&focus=pet"],
  ["the ontology graph", false, "/context/ontology"],
])("%s's panel", (_name, map, address) => {
  it("lists an entity's sources by role, then what refers to it, never IS", async () => {
    await open(map, "term:1", address);
    await waitFor(() => expect(screen.getByTestId("x-group-sources")).toBeInTheDocument());
    expect(rows("sources").sort()).toEqual([
      "→ breedAttribute",
      "→ microchipIdentifier",
      "→ nameName",
    ]);
    expect(rows("references").sort()).toEqual(["→ mother_idREFERS TO", "→ pet_idREFERS TO"]);
    expect(screen.getByTestId("x-group-sources")).toHaveTextContent("Sources");
    expect(screen.getByTestId("x-group-references")).toHaveTextContent("Refers to this entity");
    expect(within(screen.getByTestId("x-detail")).queryByText("IS")).toBeNull();
  });

  it("says the same of a column picked itself", async () => {
    await open(map, "c:20:pet_id", address);
    expect(await screen.findByText("REFERS TO")).toBeInTheDocument();
    expect(within(screen.getByTestId("x-detail")).queryByText("IS")).toBeNull();
  });

  it("says why the tables are not told apart when the sources cannot be read", async () => {
    api.fetchEntities.mockRejectedValue(new Error("No access to domain"));
    await open(map, "term:1", address);
    expect(await screen.findByTestId("x-sources-error")).toHaveTextContent("No access to domain");
    expect(screen.queryByTestId("x-group-references")).toBeNull();
  });
});

const canonical = (href: string) => {
  const at = new URL(href, "http://x");
  at.searchParams.sort();
  return `${at.pathname}?${at.searchParams}`;
};

describe("the panel's links", () => {
  const PICKED = ["term:1", "term:3", "t:10", "c:10:microchip"];
  const PLACES: [boolean, string][] = [
    [true, "/context/entities?tab=map"],
    [true, "/context/entities?tab=map&focus=pet"],
    // Picking an entity on the map names it in the address.
    [true, "/context/entities?tab=map&focus=pet&of=pet"],
    [false, "/context/ontology"],
    // A term's own graph, expanded over its page, and a table's or column's over theirs.
    [false, "/context/ontology?term=1"],
    [false, "/tables?table=10"],
  ];
  it.each(PLACES.flatMap(([map, at]) => PICKED.map((id) => [at, id, map] as const)))(
    "at %s, of %s, never lead to the address shown",
    async (at, id, map) => {
      await open(map, id, at);
      const links = [...screen.getByTestId("x-detail").querySelectorAll("a[href]")].map(
        (a) => a.getAttribute("href") as string,
      );
      expect(links.length).toBeGreaterThan(0);
      for (const href of links) {
        expect(canonical(href)).not.toBe(canonical(at));
        // On the map no link leads to the map, whatever the address says beside it.
        if (map) expect(href).not.toContain("tab=map");
      }
    },
  );

  it("open the entity's own panel from the map", async () => {
    await open(true, "term:1", "/context/entities?tab=map&focus=pet&of=pet");
    fireEvent.click(screen.getByTestId("x-facts-entity"));
    expect(screen.getByTestId("address")).toHaveTextContent("/context/entities?entity=pet");
  });

  it("open the map on the entity from the ontology graph", async () => {
    await open(false, "term:1", "/context/ontology");
    fireEvent.click(screen.getByTestId("x-facts-entity"));
    expect(screen.getByTestId("address")).toHaveTextContent("/context/entities?tab=map&focus=pet");
  });
});
