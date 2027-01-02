// Copyright (c) 2026 Kenneth Stott
// Canary: 689c1812-e4d6-41d7-8aed-137b58964e27
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2136: a graph's answer to the link it is open at (useGraphLink): what the link names that the
// graph does not hold, and, once it stands as the link says, what it shows.

import { useEffect, useState } from "react";
import { chosenNow } from "../../pages/tables/profile3d/graphSettings";
import { FILTER_PARAMS, GRAPH_PARAM, type Refused } from "./graphLink";
import type { ArrivedLink, ShownState } from "./useGraphLink";

/** What a graph's filters choose among. */
export interface LinkChoices {
  domains: readonly string[];
  /** Null where they are not read: past the budget only the domains are. */
  edgeTypes: readonly string[] | null;
  tags: readonly string[] | null;
  sensitivities: readonly string[] | null;
  /** The terms and products, by node id. */
  focus: readonly string[];
  /** The term or product the graph is of, null for none; and whether it was read. */
  home: string | null;
  homeRead: boolean;
  /** Layered is asked for, and a cycle leaves only Force. */
  noLayers: boolean;
}

/** What ``link`` names and ``state`` still has that is not among ``choices``. */
function missingOf(
  { settings, focus }: ArrivedLink["link"],
  state: ShownState,
  choices: LinkChoices,
): Refused[] {
  const lacks = (
    param: string,
    named: readonly string[] | null | undefined,
    now: readonly string[] | null,
    among: readonly string[] | null,
  ): Refused[] =>
    (among === null ? [] : (named ?? []))
      .filter((v) => (now ?? []).includes(v) && !among?.includes(v))
      .map((value) => ({ param, value }));
  const has = state.settings;
  return [
    ...(choices.home === null || choices.homeRead
      ? []
      : [{ param: GRAPH_PARAM, value: choices.home }]),
    ...lacks(FILTER_PARAMS.domains, settings.domains, has.domains, choices.domains),
    ...lacks(FILTER_PARAMS.edgeTypes, settings.edgeTypes, has.edgeTypes, choices.edgeTypes),
    ...lacks(FILTER_PARAMS.tags, settings.tags, has.tags, choices.tags),
    ...lacks(
      FILTER_PARAMS.sensitivities,
      settings.sensitivities,
      has.sensitivities,
      choices.sensitivities,
    ),
    ...lacks(FILTER_PARAMS.focus, focus, state.focus, [
      ...(choices.home === null ? [] : [choices.home]),
      ...choices.focus,
    ]),
    ...(settings.layout === "layered" && choices.noLayers
      ? [{ param: FILTER_PARAMS.layout, value: "layered" }]
      : []),
  ];
}

/** ``state`` without what the graph has lost: a remembered choice it no longer has is no part of
 * it, and Layered where a cycle leaves only Force is Force. */
function standing(state: ShownState, choices: LinkChoices): ShownState {
  const now = <T extends string[] | null>(kept: T, among: readonly string[] | null): T =>
    kept === null || among === null ? kept : (chosenNow(kept, among) as T);
  const { settings } = state;
  return {
    ...state,
    settings: {
      ...settings,
      domains: now(settings.domains, choices.domains),
      edgeTypes: now(settings.edgeTypes, choices.edgeTypes),
      tags: now(settings.tags, choices.tags),
      sensitivities: now(settings.sensitivities, choices.sensitivities),
      layout: choices.noLayers ? "force" : settings.layout,
    },
  };
}

/** Answers ``link``, and says what it names that is not here. It is judged once, when everything the
 * graph is chosen from is read (``settled``), and until the reader changes the choice; from there a
 * choice the graph loses is only dropped. */
export function useLinkAnswer(
  link: ArrivedLink | undefined,
  settled: boolean,
  state: ShownState,
  choices: LinkChoices,
): Refused[] {
  const [judged, setJudged] = useState(0);
  const judging = link !== undefined && judged !== link.seq;
  const missing = judging && settled ? missingOf(link.link, state, choices) : [];
  const stands = link !== undefined && (!judging || (settled && missing.length === 0));
  const text = stands ? JSON.stringify(standing(state, choices)) : null;
  const seq = link?.seq;
  const onShown = link?.onShown;
  useEffect(() => {
    if (text === null || seq === undefined || onShown === undefined) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the link stands from here
    setJudged(seq);
    onShown(seq, JSON.parse(text) as ShownState);
  }, [text, seq, onShown]);
  return missing;
}
