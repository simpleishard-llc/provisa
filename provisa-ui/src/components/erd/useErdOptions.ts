// Copyright (c) 2026 Kenneth Stott
// Canary: 3e8b5d10-7f2c-4a96-8c1e-5b0d9a6f2e47
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The ERD's view options -- what its toolbar sets -- as one value, kept across sessions: the one
// place a saved layout reads them from and writes them back to. REQ-2459 (amended 2026-12-24, ONE
// ERD SHOWN IN MANY PLACES): each place opens on its own defaults, and what a user changes in one is
// remembered for that place only.

import { useCallback, useEffect, useState } from "react";
import { getStored, setStored } from "../../lib/browserStorage";
import { useIncludeChoice } from "../provisa-graph/useIncludeChoice";
import type { ColumnDetail } from "./erd-model";

/** Where the ERD is shown. */
export type ErdPlace = "tables" | "views" | "relationships" | "schema" | "entities";

/** REQ-2459: what it draws: every table, or each entity as one box for the tables that are it. */
export type ErdMode = "tables" | "entities";

export interface ErdOptions {
  view: ErdMode;
  columnDetail: ColumnDetail;
  edgeRouting: "bezier" | "taxi";
  /** The grid step in pixels; 0 for none. */
  gridSnap: number;
  showOrphans: boolean;
}

const NAMES = ["view", "columnDetail", "edgeRouting", "gridSnap", "showOrphans"] as const;

/** What an option is kept under for `place`. */
export const erdOptionKey = (place: ErdPlace, option: keyof ErdOptions): string =>
  `erd.${place}.${option}`;

/** What a place opens on before its user changes anything (REQ-2459): the entity map is entities
 * and the lines between them, with no columns; everywhere else is every table with its keys. */
const OPENS_ON: Record<ErdPlace, Pick<ErdOptions, "view" | "columnDetail">> = {
  tables: { view: "tables", columnDetail: "key" },
  views: { view: "tables", columnDetail: "key" },
  relationships: { view: "tables", columnDetail: "key" },
  schema: { view: "tables", columnDetail: "key" },
  entities: { view: "entities", columnDetail: "none" },
};

/** The view a place opens in. */
export const erdOpensIn = (place: ErdPlace): ErdMode => OPENS_ON[place].view;

export function readErdOptions(place: ErdPlace): ErdOptions {
  const kept = (option: keyof ErdOptions) => getStored(erdOptionKey(place, option));
  return {
    view: (kept("view") as ErdMode | null) ?? OPENS_ON[place].view,
    columnDetail: (kept("columnDetail") as ColumnDetail | null) ?? OPENS_ON[place].columnDetail,
    edgeRouting: (kept("edgeRouting") as "bezier" | "taxi" | null) ?? "bezier",
    gridSnap: parseInt(kept("gridSnap") ?? "0", 10),
    showOrphans: kept("showOrphans") !== "false",
  };
}

export function writeErdOptions(place: ErdPlace, options: ErdOptions): void {
  for (const option of NAMES) setStored(erdOptionKey(place, option), String(options[option]));
}

/** Whether the ERD draws parameterized tables: its own choice, kept per browser apart from the other
 * graphs' (REQ-2174, maintainer 2026-12-21), and for `place` only (REQ-2459). */
export const useErdParameterized = (place: ErdPlace) =>
  useIncludeChoice(
    `graph.erd.${place}.includeParameterized`,
    `provisa:erd-include-parameterized-${place}`,
  );

/** The place's options, and a change to some of them, kept as it is made. */
export function useErdOptions(
  place: ErdPlace,
): [ErdOptions, (change: Partial<ErdOptions>) => void] {
  const [options, setOptions] = useState(() => readErdOptions(place));
  useEffect(() => writeErdOptions(place, options), [place, options]);
  const change = useCallback(
    (part: Partial<ErdOptions>) => setOptions((before) => ({ ...before, ...part })),
    [],
  );
  return [options, change];
}
