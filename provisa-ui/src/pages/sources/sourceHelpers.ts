// Copyright (c) 2026 Kenneth Stott
// Canary: 86e72a1f-03dd-4ba8-9f2f-fe62ce15723b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { SourceReach, SourceTypeReach } from "../../api/admin";
import { BACKEND_TYPE, BRAND_CARRIER, SOURCE_TYPES, TYPE_ALIAS } from "./constants";

export function getCategory(type: string) {
  return SOURCE_TYPES.find((s) => s.value === type)?.category ?? "RDBMS";
}

/** The picker type a type is registered through: a brand's carrier (REQ-1923), else itself. */
export const carrierOf = (uiValue: string) => BRAND_CARRIER[uiValue] ?? uiValue;

export const backendType = (uiValue: string) =>
  TYPE_ALIAS[carrierOf(uiValue)] ?? carrierOf(uiValue);

/** The brand a source row records (federation_hints.brand, REQ-1923), or null for a plain source. */
export function sourceBrand(federationHintsJson: string | null | undefined): string | null {
  if (!federationHintsJson) return null;
  const brand = (JSON.parse(federationHintsJson) as Record<string, unknown>).brand;
  return typeof brand === "string" && brand in BRAND_CARRIER ? brand : null;
}

/** "kaggle" for a files source staged from a Kaggle dataset (REQ-1780): KaggleFormSection
 * records the dataset it came from (kaggle_owner, kaggle_ref) so it can be staged again. It is
 * not a brand carrier (its form searches Kaggle; an edit of the source is the files form). */
function kaggleOrigin(federationHintsJson: string | null | undefined): "kaggle" | null {
  if (!federationHintsJson) return null;
  const hints = JSON.parse(federationHintsJson) as Record<string, unknown>;
  return typeof hints.kaggle_owner === "string" && typeof hints.kaggle_ref === "string"
    ? "kaggle"
    : null;
}

/** The type a source is shown as: its brand when it has one, Kaggle for a source staged from a
 * Kaggle dataset, else its own type. */
export function sourceTypeLabel(type: string, federationHintsJson: string | null | undefined) {
  const shown = shownSourceType(type, federationHintsJson);
  return SOURCE_TYPES.find((st) => st.value === shown)?.label ?? type;
}

/** The type value a source is shown as (its brand, Kaggle, else its own type), by which its logo
 * and category are looked up. */
export function shownSourceType(type: string, federationHintsJson: string | null | undefined) {
  return sourceBrand(federationHintsJson) ?? kaggleOrigin(federationHintsJson) ?? uiType(type);
}

/** A source type as the type picker offers it: its name, then the hosted services that are that
 * type (``managed``), so someone looking for their provider finds it. */
export function pickerTypeLabel(st: (typeof SOURCE_TYPES)[number]): string {
  return "managed" in st ? `${st.label} (${st.managed})` : st.label;
}

const REVERSE_TYPE_ALIAS: Record<string, string> = Object.fromEntries(
  Object.entries(TYPE_ALIAS).map(([uiValue, backendValue]) => [backendValue, uiValue]),
);
export const uiType = (backendValue: string) => REVERSE_TYPE_ALIAS[backendValue] ?? backendValue;

export type ReachTag = "live" | "liveDev" | "liveDevIdentity" | "push" | "pull" | "unreachable";
export interface ReachInfo {
  /** The type's reach label on the current engine; null before the reach is read. */
  tag: ReachTag | null;
  /** Every reach but unreachable is selectable on the current engine. */
  selectable: boolean;
  /** Engine labels that read this type LIVE — the hint for a type unreachable on the current engine. */
  liveEngines: string[];
}

const TAG_OF: Record<SourceTypeReach, ReachTag> = {
  live: "live",
  live_dev: "liveDev",
  live_dev_identity: "liveDevIdentity",
  push: "push",
  pull: "pull",
};

// REQ-2492: label a picker entry by the reach the server computes for its type on the engine
// serving the org (source_type_reach): LIVE (read in place, always current; LIVE in dev mode for a
// code type whose built sources land, REQ-2267), PUSH (written by its own process), PULL (a copy
// Provisa refreshes), or unreachable here, with the engines that read it LIVE (REQ-947). An entry
// is read as the type it registers (BACKEND_TYPE): a brand as its carrier, Kaggle as files.
export function reachInfoFor(uiValue: string, reach: SourceReach | null): ReachInfo {
  if (!reach) return { tag: null, selectable: true, liveEngines: [] };
  const t = BACKEND_TYPE[uiValue];
  const liveEngines = reach.engines
    .filter((e) => e.source_type_reach[t] === "live")
    .map((e) => e.label);
  const here = reach.engines.find((e) => e.key === reach.engine)?.source_type_reach[t];
  if (here) return { tag: TAG_OF[here], selectable: true, liveEngines };
  return { tag: "unreachable", selectable: false, liveEngines };
}

export function reachSuffix(info: ReachInfo): string {
  if (info.tag === null) return "";
  if (info.tag === "live") return " · LIVE";
  if (info.tag === "liveDev" || info.tag === "liveDevIdentity") return " · LIVE in dev mode";
  if (info.tag === "push") return " · PUSH";
  if (info.tag === "pull") return " · PULL";
  return info.liveEngines.length ? ` · LIVE w/ ${info.liveEngines.join(", ")}` : " · unreachable";
}

/** REQ-2492: a form switched to a pushed type keeps none of the replica and freshness settings
 * another type's form held: a pushed type is offered none, so none is saved with it hidden. */
export function withoutFreshness<
  F extends {
    replicate: number | null;
    loadProtected: boolean;
    offPeakWindow: string;
    sentinelPath: string;
    freshnessGate: boolean;
  },
>(form: F): F {
  return {
    ...form,
    replicate: null,
    loadProtected: false,
    offPeakWindow: "",
    sentinelPath: "",
    freshnessGate: false,
  };
}

export function getDefaultPort(type: string) {
  return SOURCE_TYPES.find((s) => s.value === type)?.defaultPort ?? 5432;
}

export const parseFilesPath = (fullPath: string): { transport: string; path: string } => {
  for (const t of [
    "ftp://",
    "sftp://",
    "s3a://",
    "s3://",
    "http://",
    "https://",
    "sharepoint://",
    "onedrive://",
    "gdrive://",
  ]) {
    if (fullPath.startsWith(t)) return { transport: t, path: fullPath.slice(t.length) };
  }
  return { transport: "file://", path: fullPath };
};
